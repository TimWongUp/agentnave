"""Layer-2 controlled collaboration tests (ADR-0143)."""

from __future__ import annotations

import ast
import asyncio
import http.client
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from collections.abc import AsyncIterator
from contextlib import closing
from pathlib import Path
from typing import Literal, cast

import pytest
import pytest_asyncio
from fs_links import link_dir
from mcp_startup import client_after_startup

from agentnave import adapters
from agentnave.adapters.base import AdapterHooks, ParsedProviderResult, PreparedCommand
from agentnave.collab import worker_cli
from agentnave.collab.dropbox import (
    MAIL_DIR_NAME,
    cleanup_invocation_dropbox,
    ensure_dropbox_dir,
)
from agentnave.collab.mail_db import MAIL_DB_NAME, MAIL_SCHEMA_VERSION, MailDB, MailRecord
from agentnave.collab.queue import MAX_QUEUE_PER_TASK, TurnQueue
from agentnave.collab.sidecar import (
    ENV_AUTH,
    ENV_DROPBOX,
    ENV_ENDPOINT,
    MAX_MILESTONES_PER_INVOCATION,
    MAX_NOTES_PER_INVOCATION,
    MAX_PENDING_ASKS_PER_INVOCATION,
    AllowedRef,
    SidecarError,
    SwarmSpec,
    WorkerBinding,
    WorkerSidecar,
    build_allowed_refs,
)
from agentnave.collab.worker_cli import call_channel
from agentnave.conversations import Conversations
from agentnave.core import (
    InvocationManager,
    SteerBlockedByPromptError,
    SteerRejectedError,
    SteerUnsupportedError,
)
from agentnave.models import Host, InvocationRequest, InvocationResult, InvocationStatus
from agentnave.native_prompts import NativePrompt, encode_answer, mask_secrets
from agentnave.store import Conversation, TaskRecord


def _note_count(db: MailDB, workspace_id: str) -> int:
    with db._read_conn() as conn:  # pyright: ignore[reportPrivateUsage]
        if conn is None:
            return 0
        row = conn.execute(
            "SELECT COUNT(*) FROM mail_messages WHERE workspace_id = ? AND kind = 'note'",
            (workspace_id,),
        ).fetchone()
        return int(row[0]) if row is not None else 0


def test_pytest_isolates_inherited_worker_channel(tmp_path: Path) -> None:
    # Start pytest with a synthetic parent channel, using the suite's actual autouse fixtures.
    (tmp_path / "conftest.py").write_bytes(Path(__file__).with_name("conftest.py").read_bytes())
    probe = tmp_path / "test_channel.py"
    probe.write_text(
        """
import subprocess
import sys

def test_child(monkeypatch):
    check = '''
import os, sys
keys = {k for k in os.environ if k.startswith("AGENTNAVE_WORKER_")}
if len(sys.argv) == 1:
    assert not keys
else:
    assert keys == {"AGENTNAVE_WORKER_AUTH"}
    assert os.environ["AGENTNAVE_WORKER_AUTH"] == sys.argv[1]
'''
    child = [sys.executable, "-c", check]
    subprocess.run(child, check=True)
    monkeypatch.setenv("AGENTNAVE_WORKER_AUTH", "test-only")
    subprocess.run([*child, "test-only"], check=True)
    monkeypatch.undo()
    subprocess.run(child, check=True)
""",
        encoding="utf-8",
    )
    inherited = {
        f"AGENTNAVE_WORKER_{key}": "fake"
        for key in ("AUTH", "ENDPOINT", "DROPBOX", "PYTHON", "FUTURE")
    }
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--basetemp",
            str(tmp_path / "basetemp"),
            "-o",
            f"cache_dir={tmp_path / 'cache'}",
            str(probe),
        ],
        cwd=tmp_path,
        env={**os.environ, **inherited},
        check=True,
    )


def test_worker_cli_imports_only_stdlib() -> None:
    path = Path(__file__).resolve().parent.parent / "src" / "agentnave" / "collab" / "worker_cli.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("agentnave")
        elif isinstance(node, ast.ImportFrom):
            assert node.module is None or not node.module.startswith("agentnave")


@pytest.mark.claude_tui
def test_only_steer_capable_adapters_declare_supports_steer(tmp_path: Path) -> None:
    live = ("codex", "claude", "antigravity", "codebuddy", "pi")
    for name in ("claude", "codex", "deepseek", "grok", "pi", "zcode", "codebuddy", "antigravity"):
        adapter = adapters.get_adapter(name)
        req = InvocationRequest(provider=name, prompt="hello", cwd=tmp_path)
        assert adapter.supports_steer(req) is (name in live)


def test_mail_db_schema_and_cleanup(tmp_path: Path) -> None:
    db = MailDB(tmp_path)
    assert not db.exists()
    assert db.pending_asks("inv1") == []
    assert not db.exists()

    m1 = db.insert_mail(
        workspace_id="ws1",
        conversation_id="c1",
        invocation_id="inv1",
        kind="note",
        payload={"body": "secret token=sk-abcdefghijklmnopqrstuvwx"},
    )
    assert db.exists()
    assert "sk-abcdefghijklmnopqrstuvwx" not in str(m1.payload)
    assert m1.content_source == "peer_data"

    db.insert_mail(
        workspace_id="ws1",
        conversation_id="c2",
        invocation_id="inv2",
        kind="milestone",
        payload={"summary": "halfway"},
    )
    assert db.delete_conversations(["c1"]) == 1
    assert _note_count(db, "ws1") == 0
    assert db.latest_milestone("inv2") is not None
    assert db.delete_workspaces(["ws1"]) == 1
    assert db.latest_milestone("inv2") is None

    with sqlite3.connect(tmp_path / MAIL_DB_NAME) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == MAIL_SCHEMA_VERSION
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert "mail_messages" in tables
        assert "workspace_facts" in tables
        assert conn.execute("SELECT COUNT(*) FROM workspace_facts").fetchone()[0] == 0


def test_legacy_mail_db_with_workspace_facts_is_backward_compatible(tmp_path: Path) -> None:
    """Legacy mail.db containing workspace_facts remains readable, writable, and safely cleanable."""
    db_path = tmp_path / MAIL_DB_NAME
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            f"""
            PRAGMA user_version = {MAIL_SCHEMA_VERSION};
            CREATE TABLE mail_messages (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                invocation_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                content_source TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                reply_text TEXT,
                replied_by TEXT,
                notified INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE workspace_facts (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                fact_key TEXT NOT NULL,
                value TEXT NOT NULL,
                evidence_ref TEXT NOT NULL,
                status TEXT NOT NULL,
                proposed_by TEXT NOT NULL,
                confirmed_by TEXT,
                notes TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO workspace_facts VALUES
                ('f1','ws1','port','8080','c1:t:1','confirmed','boss','boss',NULL,'2026-12-01T00:00:00+00:00','2026-12-01T00:00:00+00:00'),
                ('f2','ws2','port','9090','c2:t:1','confirmed','boss','boss',NULL,'2026-12-01T00:00:00+00:00','2026-12-01T00:00:00+00:00');
            """
        )

    db = MailDB(tmp_path)
    ask = db.insert_mail(
        workspace_id="ws1",
        conversation_id="c1",
        invocation_id="inv1",
        kind="ask",
        status="pending",
        payload={"question": "continue?"},
    )
    assert len(db.pending_asks("inv1")) == 1
    replied = db.reply_ask(ask.id, "yes", "boss")
    assert replied.status == "replied"
    assert db.get_mail(ask.id) is not None

    # Workspace cleanup removes both mail_messages and legacy workspace_facts rows for ws1
    # without dropping the workspace_facts table or touching ws2.
    removed = db.delete_workspaces(["ws1"])
    assert removed == 2
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == MAIL_SCHEMA_VERSION
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert "workspace_facts" in tables
        remaining = conn.execute(
            "SELECT id, workspace_id FROM workspace_facts ORDER BY id"
        ).fetchall()
        assert remaining == [("f2", "ws2")]

    # Retention older_than protection still honors fresh legacy workspace_facts rows
    # even when mail_messages rows are stale, while pruning fully stale workspaces.
    from datetime import UTC, datetime, timedelta

    with sqlite3.connect(db_path) as conn:
        fresh_ts = datetime.now(UTC).isoformat()
        stale_ts = "2020-01-01T00:00:00+00:00"
        conn.execute(
            "INSERT INTO mail_messages VALUES "
            "('m-fresh','ws-fresh','cf','if','note','recorded','peer_data','{}',NULL,NULL,0,?,?),"
            "('m-stale','ws-stale','cs','is','note','recorded','peer_data','{}',NULL,NULL,0,?,?)",
            (stale_ts, stale_ts, stale_ts, stale_ts),
        )
        conn.execute(
            "INSERT INTO workspace_facts VALUES "
            "('f-fresh','ws-fresh','k','v','r','confirmed','boss','boss',NULL,?,?),"
            "('f-stale','ws-stale','k','v','r','confirmed','boss','boss',NULL,?,?)",
            (fresh_ts, fresh_ts, stale_ts, stale_ts),
        )
        conn.commit()

    cutoff = datetime.now(UTC) - timedelta(days=30)
    assert db.delete_workspaces(["ws-fresh", "ws-stale"], older_than=cutoff) == 2
    with sqlite3.connect(db_path) as conn:
        assert conn.execute(
            "SELECT workspace_id FROM mail_messages WHERE workspace_id IN ('ws-fresh', 'ws-stale')"
        ).fetchall() == [("ws-fresh",)]
        assert conn.execute(
            "SELECT workspace_id FROM workspace_facts WHERE workspace_id IN ('ws-fresh', 'ws-stale')"
        ).fetchall() == [("ws-fresh",)]

    # Even if workspace_facts table is absent in a manually trimmed DB, cleanup still succeeds.
    with sqlite3.connect(db_path) as conn:
        conn.execute("DROP TABLE workspace_facts")
        conn.commit()
    assert db.delete_workspaces(["ws-fresh"]) == 1


def test_turn_queue_bounds_restart_safe_and_voiding() -> None:
    q = TurnQueue()
    assert q.restart_safe() is True
    for i in range(MAX_QUEUE_PER_TASK):
        q.enqueue(
            invocation_id="inv1",
            workspace_id="ws1",
            manager_session_id="sess1",
            authorized_by="boss1",
            message=f"step {i}",
        )
    assert q.restart_safe() is False
    with pytest.raises(ValueError, match="already has"):
        q.enqueue(
            invocation_id="inv1",
            workspace_id="ws1",
            manager_session_id="sess1",
            authorized_by="boss1",
            message="overflow",
        )
    first = q.pop_next("inv1")
    assert first is not None and first.message == "step 0"
    voided = q.cancel_all("inv1", "prior_turn_failed")
    assert len(voided) == MAX_QUEUE_PER_TASK - 1
    assert all(item["reason"] == "prior_turn_failed" for item in voided)
    assert q.restart_safe() is True
    assert len(q.take_voided("inv1")) == MAX_QUEUE_PER_TASK - 1
    assert q.take_voided("inv1") == []

    # front=True places steer_restart ahead of existing queued turns while preserving order.
    q.enqueue(
        invocation_id="inv2",
        workspace_id="ws1",
        manager_session_id="sess1",
        authorized_by="boss1",
        message="queued-1",
    )
    q.enqueue(
        invocation_id="inv2",
        workspace_id="ws1",
        manager_session_id="sess1",
        authorized_by="boss1",
        message="queued-2",
    )
    head_item = q.enqueue(
        invocation_id="inv2",
        workspace_id="ws1",
        manager_session_id="sess1",
        authorized_by="boss1",
        message="urgent-restart",
        source="steer_restart",
        front=True,
    )
    assert q.peek_next("inv2") == head_item
    popped = [q.pop_next("inv2"), q.pop_next("inv2"), q.pop_next("inv2")]
    assert [item.message for item in popped if item is not None] == [
        "urgent-restart",
        "queued-1",
        "queued-2",
    ]
    q.cancel_all("inv2", "cleanup")
    assert q.restart_safe() is True


@pytest.mark.asyncio
async def test_lost_http_reply_replays_once_across_transports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = MailDB(tmp_path)
    calls: list[str] = []
    replies: list[dict[str, object]] = []
    send_http = worker_cli._send_http  # pyright: ignore[reportPrivateUsage]

    def lose_response(
        endpoint: str, token: str, payload: dict[str, object], timeout: float
    ) -> dict[str, object]:
        replies.append(send_http(endpoint, token, payload, timeout))
        if len(replies) == 2:
            raise http.client.IncompleteRead(b"{")
        raise TimeoutError

    async def execute(
        binding: WorkerBinding, action: str, payload: dict[str, object]
    ) -> dict[str, object]:
        assert "request_id" not in payload
        calls.append(action)
        return {"ok": True, "sequence": len(calls)}

    sidecar = WorkerSidecar(
        db, data_root=tmp_path, fetch_ref=lambda _b, _r, _a: {}, on_swarm_action=execute
    )
    try:
        env = await sidecar.register(
            invocation_id="lead",
            workspace_id="ws",
            conversation_id="thread",
            swarm=SwarmSpec(1, "lead", "thread", "read", tmp_path, False, Host()),
        )
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(worker_cli, "_send_http", lose_response)
        for action in ("dispatch", "dispatch", "cancel", "ask"):
            result = await asyncio.to_thread(
                call_channel, {"action": action, "question": "ok?", "wait_reply": False}, timeout=5
            )
            assert result == replies[-1]
        assert calls == ["dispatch", "dispatch", "cancel"]
        [ask] = db.pending_asks("lead")
        assert ask.id == replies[-1]["ask_id"]
        assert not sidecar.restart_safe()

        other = await sidecar.register(
            invocation_id="other", workspace_id="ws", conversation_id="thread"
        )
        with pytest.raises(SidecarError, match="Unknown ask"):
            await sidecar.dispatch_action(
                None, other[ENV_AUTH], {"action": "ask-status", "ask_id": ask.id}
            )
    finally:
        await sidecar.close()
    assert sidecar.restart_safe()


@pytest.mark.asyncio
async def test_first_ask_is_not_polled_before_mail_schema_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = MailDB(tmp_path)
    loop = asyncio.get_running_loop()
    creating = asyncio.Event()
    release = threading.Event()
    migrate = db._migrate  # pyright: ignore[reportPrivateUsage]

    def pause_migration(conn: sqlite3.Connection) -> None:
        loop.call_soon_threadsafe(creating.set)
        assert release.wait(timeout=5)
        migrate(conn)

    monkeypatch.setattr(db, "_migrate", pause_migration)
    sidecar = WorkerSidecar(db, data_root=tmp_path, fetch_ref=lambda _b, _r, _a: {})
    try:
        env = await sidecar.register(invocation_id="worker", workspace_id="ws", conversation_id="c")
        ask = asyncio.create_task(
            sidecar.dispatch_action(
                None, env[ENV_AUTH], {"action": "ask", "question": "which?", "wait_reply": False}
            )
        )
        try:
            await asyncio.wait_for(creating.wait(), 3)
            assert db.exists() and not sidecar.restart_safe()
            assert not sidecar.has_active_asks("worker")
        finally:
            release.set()
            receipt = await ask
        assert sidecar.has_active_asks("worker")
        assert [row.id for row in db.pending_asks("worker")] == [receipt["ask_id"]]
    finally:
        await sidecar.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("revoke", [False, True])
async def test_ask_completion_wins_same_tick_timeout(tmp_path: Path, revoke: bool) -> None:
    db = MailDB(tmp_path)
    delivered: list[bool] = []

    def finish(handle: str, ask: MailRecord) -> None:
        if revoke:
            sidecar.revoke(handle)
        else:
            db.reply_ask(ask.id, "blue", "boss")
            delivered.append(sidecar.deliver_ask_reply(handle, ask.id, "blue"))

    def on_ask(handle: str, ask: MailRecord) -> None:
        # Queue completion first, then let wait_for schedule its deadline for the
        # same loop iteration, before the waiting task can run again.
        asyncio.get_running_loop().call_soon(finish, handle, ask)

    sidecar = WorkerSidecar(db, data_root=tmp_path, fetch_ref=lambda _b, _r, _a: {}, on_ask=on_ask)
    try:
        env = await sidecar.register(invocation_id="worker", workspace_id="ws", conversation_id="c")
        result = await sidecar.dispatch_action(
            None, env[ENV_AUTH], {"action": "ask", "question": "which?", "timeout_seconds": 1e-15}
        )
        if revoke:
            assert result["status"] == "closed"
        else:
            assert delivered == [True]
            assert result["status"] == "replied" and result["reply"] == "blue"
        assert "timed_out" not in result
        assert sidecar.pending_ask_count("worker") == 0
    finally:
        await sidecar.close()


@pytest.mark.asyncio
async def test_shared_request_joins_pending_ask_and_expires_with_binding(tmp_path: Path) -> None:
    db = MailDB(tmp_path)
    notified = asyncio.Event()
    sidecar = WorkerSidecar(
        db,
        data_root=tmp_path,
        fetch_ref=lambda _b, _r, _a: {},
        on_ask=lambda _inv, _mail: notified.set(),
    )
    payload: dict[str, object] = {"action": "ask", "question": "which?", "request_id": "shared"}
    try:
        env = await sidecar.register(invocation_id="worker", workspace_id="ws", conversation_id="c")
        token = env[ENV_AUTH]
        first = asyncio.create_task(sidecar.dispatch_action(None, token, payload))
        await asyncio.wait_for(notified.wait(), 3)
        replay = asyncio.create_task(sidecar.dispatch_action(None, token, payload))
        await asyncio.sleep(0)
        assert not replay.done() and sidecar.pending_ask_count("worker") == 1
        with pytest.raises(SidecarError, match="different data"):
            await sidecar.dispatch_action(None, token, {**payload, "question": "other"})
        [ask] = db.pending_asks("worker")
        db.reply_ask(ask.id, "yes", "boss")
        assert sidecar.deliver_ask_reply("worker", ask.id, "yes")
        assert (
            await first
            == await replay
            == {"ok": True, "ask_id": ask.id, "status": "replied", "reply": "yes"}
        )
        assert sidecar.pending_ask_count("worker") == 0
        sidecar.revoke("worker")
        env = await sidecar.register(invocation_id="worker", workspace_id="ws", conversation_id="c")
        with pytest.raises(SidecarError, match="Unknown ask"):
            await sidecar.dispatch_action(
                None, env[ENV_AUTH], {"action": "ask-status", "ask_id": ask.id}
            )
        fresh = await sidecar.dispatch_action(None, env[ENV_AUTH], {**payload, "wait_reply": False})
        assert fresh["ask_id"] != ask.id
    finally:
        await sidecar.close()


@pytest.mark.asyncio
async def test_sidecar_http_dropbox_and_worker_cli_primitives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = MailDB(tmp_path)
    asks_seen: list[str] = []

    def fake_fetch(binding: WorkerBinding, ref: str, _allowed: AllowedRef) -> dict[str, object]:
        if ref == "c1:t:1":
            return {
                "message_id": "c1:t:1",
                "text": "authorized snippet",
                "content_source": "peer_data",
            }
        raise ValueError("ref not public")

    sidecar = WorkerSidecar(
        db,
        data_root=tmp_path,
        fetch_ref=fake_fetch,
        on_ask=lambda inv, rec: asks_seen.append(rec.id),
    )
    try:
        env = await sidecar.register(
            invocation_id="inv-1",
            workspace_id="ws-1",
            conversation_id="c1",
            authorized_refs={"c1:t:1"},
            isolated_root=None,
        )
        token = env[ENV_AUTH]
        # Ephemeral token must be masked by mask_secrets.
        assert token not in mask_secrets(f"leaked {token} value")

        # Milestone over HTTP via worker_cli.call_channel.
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        res_ms = await asyncio.to_thread(
            call_channel,
            {"action": "milestone", "phase": "plan", "summary": "done", "commit_oid": "abc1234"},
        )
        assert res_ms["ok"] is True
        latest = sidecar.latest_milestone("inv-1")
        assert latest is not None and latest["phase"] == "plan"

        # Note quota (max 5) and size bound.
        for idx in range(MAX_NOTES_PER_INVOCATION):
            r = await asyncio.to_thread(call_channel, {"action": "note", "body": f"note {idx}"})
            assert r["ok"] is True
        over = await asyncio.to_thread(call_channel, {"action": "note", "body": "sixth"})
        assert over["ok"] is False and over["code"] == "quota_exceeded"

        # Authorized fetch-ref succeeds; unauthorized ref is denied.
        ok_ref = await asyncio.to_thread(call_channel, {"action": "fetch-ref", "ref": "c1:t:1"})
        assert ok_ref["ok"] is True
        bad_ref = await asyncio.to_thread(call_channel, {"action": "fetch-ref", "ref": "c2:t:9"})
        assert bad_ref["ok"] is False and bad_ref["code"] == "ref_not_authorized"

        # Ask + reply handshake.
        async def reply_soon() -> None:
            for _ in range(50):
                if asks_seen:
                    ask_id = asks_seen[0]
                    db.reply_ask(ask_id, "use option A", "boss-1")
                    sidecar.deliver_ask_reply("inv-1", ask_id, "use option A")
                    return
                await asyncio.sleep(0.02)

        replier = asyncio.create_task(reply_soon())
        ask_res = await asyncio.to_thread(
            call_channel,
            {"action": "ask", "question": "A or B?", "wait_reply": True, "timeout_seconds": 5},
        )
        await replier
        assert ask_res["ok"] is True and ask_res["reply"] == "use option A"

        # Sandbox File-Drop fallback when loopback endpoint is unreachable.
        monkeypatch.setenv(ENV_ENDPOINT, "http://127.0.0.1:1/unreachable")
        drop_res = await asyncio.to_thread(
            call_channel,
            {"action": "milestone", "phase": "drop", "summary": "via dropbox"},
        )
        assert drop_res["ok"] is True
        latest2 = sidecar.latest_milestone("inv-1")
        assert latest2 is not None and latest2["phase"] == "drop"

        # Revoke invalidates token and cleans dropbox, while milestone stays persisted.
        dropbox_path = Path(env[ENV_DROPBOX])
        sidecar.revoke("inv-1")
        assert not dropbox_path.exists()
        with pytest.raises(SidecarError):
            await sidecar.dispatch_action(
                "inv-1", token, {"action": "milestone", "phase": "x", "summary": "y"}
            )
        assert db.latest_milestone("inv-1") is not None
    finally:
        await sidecar.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("file_drop", [False, True], ids=["http", "file-drop"])
async def test_worker_recall_memory_is_bound_to_its_token(
    tmp_path: Path, file_drop: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    settings = tmp_path / "settings.json"
    settings.write_text('{"version":1,"extensions":{"memory_dream":true}}')
    (tmp_path / "private" / "logs").mkdir(parents=True)
    (tmp_path / "private" / "logs" / "2026-10.md").write_text(
        "- [2026-10-01] [f-00000001] Bot 记忆 private\n", encoding="utf-8"
    )
    # The general memory root: lines carry no ID and come back with the file they are in.
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "preferences.md").write_text(
        "- [stated] Bot 记忆 shared [2026-10-02]\n", encoding="utf-8"
    )

    def fetch_ref(_binding: WorkerBinding, _ref: str, _allowed: AllowedRef) -> dict[str, object]:
        pytest.fail("recall-memory must not fetch workspace references")

    sidecar = WorkerSidecar(MailDB(tmp_path), data_root=tmp_path, fetch_ref=fetch_ref)
    try:
        ordinary_env = await sidecar.register(
            invocation_id="ordinary", workspace_id="ws", conversation_id="c1"
        )
        assert sidecar.restart_safe()
        bot_env = await sidecar.register(
            invocation_id="bot-inv",
            workspace_id="ws",
            conversation_id="c1",
            bot_memory=(tmp_path / "private", tmp_path / "shared"),
        )
        assert not sidecar.restart_safe()

        async def cli(
            binding_env: dict[str, str], *args: str
        ) -> tuple[int | None, dict[str, object]]:
            env = os.environ | binding_env
            if file_drop:
                env.pop(ENV_ENDPOINT)
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "agentnave.collab.worker_cli",
                "recall-memory",
                *args,
                env=env,
                stdout=asyncio.subprocess.PIPE,
            )
            raw, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
            return proc.returncode, json.loads(raw)

        code, denied = await cli(ordinary_env, "--query", "Bot 记忆")
        assert code == 1 and denied["code"] == "memory_not_authorized"
        code, found = await cli(bot_env, "--query", "bOt 记忆", "--limit", "1")
        assert code == 0 and found == {
            "ok": True,
            "content_source": "peer_data",
            "items": [
                {
                    "scope": "general",
                    "source": "stated",
                    "date": "2026-10-02",
                    "text": "Bot 记忆 shared",
                    "file": "preferences.md",
                }
            ],
        }
        # Turning the extension off closes the general range of a run already going.
        settings.write_text('{"version":1,"extensions":{"memory_dream":false}}')
        code, private_only = await cli(bot_env, "--query", "bOt 记忆")
        assert code == 0
        items = cast(list[dict[str, object]], private_only["items"])
        assert [item["scope"] for item in items] == ["private"]
        code, invalid = await cli(bot_env, "--query", "bot", "--limit", "0")
        assert code == 1 and invalid["code"] == "invalid_argument"
        with pytest.raises(SidecarError, match="only accepts query and limit"):
            await sidecar.dispatch_action(
                "bot-inv",
                bot_env[ENV_AUTH],
                {"action": "recall-memory", "query": "Bot", "bot_dir": str(tmp_path)},
            )
        sidecar.revoke("bot-inv", retain_spec=True)
        assert sidecar.restart_safe()
        spec = sidecar.take_channel_spec("bot-inv")
        assert spec is not None and spec.bot_memory is not None
        assert spec.bot_memory[:2] == (
            (tmp_path / "private").resolve(),
            (tmp_path / "shared").resolve(),
        )
        with pytest.raises(SidecarError, match="revoked"):
            await sidecar.dispatch_action(
                "bot-inv", bot_env[ENV_AUTH], {"action": "recall-memory", "query": "Bot"}
            )
    finally:
        await sidecar.close()


def test_dropbox_cleanup_handles_readonly_and_symlinks(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    dropbox, parent = ensure_dropbox_dir(
        data_root=tmp_path, invocation_id="inv-ro", isolated_root=wt
    )
    ro_file = dropbox / "inbox" / "ro.json"
    ro_file.write_text("{}", encoding="utf-8")
    os.chmod(ro_file, 0o444)
    cleanup_invocation_dropbox(dropbox, parent)
    assert not dropbox.exists()
    assert not (wt / MAIL_DIR_NAME).exists()


class _SteerFakeAdapter(AdapterHooks):
    name = "claude"

    def __init__(self, *, allow_steer: bool, script: Path) -> None:
        self._allow_steer = allow_steer
        self._script = script

    def option_args(self, request: InvocationRequest) -> tuple[str, ...]:
        return ()

    def supports_steer(self, request: InvocationRequest) -> bool:
        return self._allow_steer

    def encode_steer(self, message: str, *, steer_id: str, turn_seq: int) -> bytes:
        return adapters.get_adapter("codex").encode_steer(
            message, steer_id=steer_id, turn_seq=turn_seq
        )

    steer_ack_event = adapters.CodexAdapter.steer_ack_event

    def prepare(self, request: InvocationRequest) -> PreparedCommand:
        return PreparedCommand(
            argv=(sys.executable, str(self._script)),
            cwd=request.cwd,
            stdin=(request.prompt + "\n").encode("utf-8"),
            keep_stdin_open=self._allow_steer,
        )

    def parse(self, returncode: int, stdout: bytes, stderr: bytes) -> ParsedProviderResult:
        text = stdout.decode("utf-8", errors="replace").strip()
        return ParsedProviderResult(
            status=InvocationStatus.SUCCEEDED if returncode == 0 else InvocationStatus.FAILED,
            output=text,
            session_id="sess-steer-1",
        )


_STEER_SCRIPT = """\
import json, time, sys
from pathlib import Path

def wait_for(name):
    while not Path(name).exists():
        time.sleep(0.01)

for line in sys.stdin:
    if not line.startswith('{"type": "agentnave_steer",'):
        if 'queued turn' in line or 'send rejection' in line:
            print('continued', flush=True)
            break
        continue
    frame = json.loads(line)
    if frame["message"] == "finish without ACK":
        break
    wait_for("release-ack")
    is_rejected = frame["message"] == "send rejection"
    print(json.dumps({
        "type": "agentnave_steer_ack",
        "steer_id": frame["steer_id"],
        "status": "rejected" if is_rejected else "accepted",
        "reason": "no active turn to steer" if is_rejected else None,
        "provider_ref": None if is_rejected else "provider-turn",
    }), flush=True)
    if is_rejected or frame["message"] != "first concurrent steer":
        wait_for("finish")
        break
"""


@pytest_asyncio.fixture
async def live_steer_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[Conversations, str, str]]:
    script = tmp_path / "fake_steer.py"
    script.write_text(_STEER_SCRIPT, encoding="utf-8")
    fake = _SteerFakeAdapter(allow_steer=True, script=script)

    def get_fake(_name: str) -> _SteerFakeAdapter:
        return fake

    for module in ("core", "conversations", "members"):
        monkeypatch.setattr(f"agentnave.{module}.get_adapter", get_fake)
    manager = InvocationManager()
    conversations = Conversations(manager, tmp_path / "data")
    started = conversations.start_task(
        InvocationRequest("claude", "original task", tmp_path),
        "steer",
        None,
        manager_session_id="steer-owner",
        access="read",
    )
    try:
        async with asyncio.timeout(5):
            while manager.snapshot(started.invocation_id).phase.value != "running":
                await asyncio.sleep(0.01)
        yield conversations, started.invocation_id, started.conversation_id
    finally:
        await manager.shutdown()


async def _send_steer(
    conversations: Conversations, invocation_id: str, message: str
) -> dict[str, object]:
    return await conversations.collab.send_to_agent(
        invocation_id=invocation_id,
        manager_session_id="steer-owner",
        mode="steer",
        message=message,
        fallback="queue",
    )


def _saved_steers(conversations: Conversations, conversation_id: str) -> list[dict[str, object]]:
    return conversations.db.load(conversation_id)[0].tasks[0].steers


def _assert_tray_steers(
    conversations: Conversations, conversation_id: str, status: str, *entries: dict[str, object]
) -> int:
    with closing(sqlite3.connect(conversations.db.path)) as db:
        rev, body = db.execute(
            "SELECT rev, body FROM views WHERE conversation_id = ?", (conversation_id,)
        ).fetchone()
    (task,) = json.loads(body)["director"]["tasks"]
    assert task["status"] == status
    assert task["steers"] == list(entries)
    return rev


@pytest.mark.asyncio
@pytest.mark.parametrize("late_status", ["delivered_to_runtime", "rejected"])
async def test_steer_timeout_saves_unknown_and_late_ack_updates_one_entry(
    live_steer_task: tuple[Conversations, str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    late_status: str,
) -> None:
    conversations, invocation_id, conversation_id = live_steer_task
    steer = conversations.manager.steer

    async def short_steer(handle: str, message: str, *, task_id: str) -> dict[str, object]:
        return await steer(handle, message, task_id=task_id, timeout=0.02)

    monkeypatch.setattr(conversations.manager, "steer", short_steer)
    message = "send rejection" if late_status == "rejected" else "redirect without waiting"
    unknown = await _send_steer(conversations, invocation_id, message)
    assert unknown["delivery_status"] == "delivery_unknown"
    assert unknown["takes_effect"] == "unknown"
    assert unknown["auto_fallback"] is False and unknown["history_saved"] is True
    assert conversations.collab.queue.pending_count(invocation_id) == 0
    (entry,) = _saved_steers(conversations, conversation_id)
    assert (
        entry["delivery_status"] == "delivery_unknown" and entry["steer_id"] == unknown["steer_id"]
    )
    assert entry["message"] == message and entry["sent_at"]
    rev = _assert_tray_steers(conversations, conversation_id, "running", entry)
    (tmp_path / "release-ack").touch()
    async with asyncio.timeout(5):
        while _saved_steers(conversations, conversation_id)[0]["delivery_status"] != late_status:
            await asyncio.sleep(0.02)
    (updated,) = _saved_steers(conversations, conversation_id)
    assert updated["steer_id"] == entry["steer_id"]
    assert updated["sent_at"] == entry["sent_at"]
    assert _assert_tray_steers(conversations, conversation_id, "running", updated) > rev
    if late_status == "rejected":
        assert updated["reason"] == "no active turn to steer"
    else:
        assert updated["provider_ref"] == "provider-turn" and updated["accepted_at"]
    (tmp_path / "finish").touch()
    await asyncio.wait_for(conversations.manager.wait(invocation_id), 5)
    await conversations.wait_settled(invocation_id)
    _assert_tray_steers(conversations, conversation_id, "succeeded", updated)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["broken_pipe", "ended", "cancelled"])
async def test_steer_lost_transport_or_turn_saves_unknown_without_fallback(
    live_steer_task: tuple[Conversations, str, str],
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    conversations, invocation_id, conversation_id = live_steer_task
    manager = conversations.manager
    record = manager._records[invocation_id]  # pyright: ignore[reportPrivateUsage]
    assert record.process is not None and record.process.stdin is not None
    stdin = record.process.stdin
    written = asyncio.Event()
    drain = stdin.drain

    async def drain_frame() -> None:
        written.set()
        if case == "broken_pipe":
            raise BrokenPipeError()
        await drain()

    monkeypatch.setattr(stdin, "drain", drain_frame)
    steer = asyncio.create_task(
        _send_steer(
            conversations, invocation_id, "finish without ACK" if case == "ended" else "redirect"
        )
    )
    await asyncio.wait_for(written.wait(), 5)
    if case == "cancelled":
        await asyncio.wait_for(manager.cancel(invocation_id), 5)
    receipt = await asyncio.wait_for(steer, 2)
    assert receipt["delivery_status"] == "delivery_unknown" and receipt["auto_fallback"] is False
    assert receipt["history_saved"] is True
    assert conversations.collab.queue.pending_count(invocation_id) == 0
    (saved,) = _saved_steers(conversations, conversation_id)
    assert (saved["steer_id"], saved["delivery_status"]) == (
        receipt["steer_id"],
        "delivery_unknown",
    )


@pytest.mark.asyncio
async def test_steer_ack_survives_history_rollback_and_is_saved_at_settlement(
    live_steer_task: tuple[Conversations, str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversations, invocation_id, conversation_id = live_steer_task
    save = conversations.db.save

    def interrupted_save(old: Conversation | None, new: Conversation, view: bytes | None) -> int:
        if not (tmp_path / "finish").exists() and new.tasks[0].steers:
            raise OSError("injected SQLite failure")
        return save(old, new, view)

    monkeypatch.setattr(conversations.db, "save", interrupted_save)
    (tmp_path / "release-ack").touch()
    receipt = await _send_steer(conversations, invocation_id, "redirect")
    assert receipt["delivery_status"] == "delivered_to_runtime"
    assert receipt["history_saved"] is False and receipt["warnings"]
    assert conversations.records[conversation_id].state.tasks[0].steers == []
    assert _saved_steers(conversations, conversation_id) == []
    assert not conversations.restart_safe()
    (tmp_path / "finish").touch()
    await asyncio.wait_for(conversations.manager.wait(invocation_id), 5)
    await asyncio.wait_for(conversations.wait_settled(invocation_id), 5)
    (saved,) = _saved_steers(conversations, conversation_id)
    assert (saved["steer_id"], saved["delivery_status"]) == (
        receipt["steer_id"],
        "delivered_to_runtime",
    )
    assert conversations.restart_safe()


@pytest.mark.asyncio
async def test_steers_serialize_ack_waits_and_share_stdin_with_prompt_answers(
    live_steer_task: tuple[Conversations, str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversations, invocation_id, conversation_id = live_steer_task
    manager = conversations.manager
    record = manager._records[invocation_id]  # pyright: ignore[reportPrivateUsage]
    assert record.process is not None and record.process.stdin is not None
    stdin = record.process.stdin
    write, drain = stdin.write, stdin.drain
    writes: list[str] = []
    first_write, release_drain = asyncio.Event(), asyncio.Event()

    def observe_write(data: bytes) -> None:
        writes.append(json.loads(data)["type"])
        write(data)

    async def block_first_drain() -> None:
        if writes == ["agentnave_steer"]:
            first_write.set()
            await release_drain.wait()
        await drain()

    monkeypatch.setattr(stdin, "write", observe_write)
    monkeypatch.setattr(stdin, "drain", block_first_drain)
    first = asyncio.create_task(_send_steer(conversations, invocation_id, "first concurrent steer"))
    await asyncio.wait_for(first_write.wait(), 5)
    assert not manager.restart_safe()
    record.prompts.encode = encode_answer
    record.prompts.receive(NativePrompt("a" * 32, "permission", "Bash", "example"))
    answer = asyncio.create_task(manager.answer_prompt(invocation_id, "a" * 32, "deny"))
    second = asyncio.create_task(
        _send_steer(conversations, invocation_id, "second concurrent steer")
    )
    try:
        await asyncio.sleep(0)
        assert writes == ["agentnave_steer"] and not answer.done() and not second.done()
        release_drain.set()
        await asyncio.wait_for(answer, 5)
        assert writes == ["agentnave_steer", "agentnave_answer"] and not second.done()
        (tmp_path / "release-ack").touch()
        receipts = await asyncio.wait_for(asyncio.gather(first, second), 5)
        assert all(item["delivery_status"] == "delivered_to_runtime" for item in receipts)
        assert writes == ["agentnave_steer", "agentnave_answer", "agentnave_steer"]
        saved = _saved_steers(conversations, conversation_id)
        assert [item["steer_id"] for item in saved] == [item["steer_id"] for item in receipts]
        _assert_tray_steers(conversations, conversation_id, "running", *saved)
    finally:
        release_drain.set()
        (tmp_path / "release-ack").touch()
        (tmp_path / "finish").touch()


@pytest.mark.asyncio
async def test_rejected_steer_fallback_waits_for_settlement_barrier(
    live_steer_task: tuple[Conversations, str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversations, invocation_id, conversation_id = live_steer_task
    steer = conversations.manager.steer
    rejected, release = asyncio.Event(), asyncio.Event()

    async def delay_rejection(handle: str, message: str, *, task_id: str) -> dict[str, object]:
        try:
            return await steer(handle, message, task_id=task_id)
        except SteerRejectedError:
            rejected.set()
            await release.wait()
            raise

    monkeypatch.setattr(conversations.manager, "steer", delay_rejection)
    (tmp_path / "release-ack").touch()
    send = asyncio.create_task(_send_steer(conversations, invocation_id, "send rejection"))
    try:
        await asyncio.wait_for(rejected.wait(), 5)
        assert not conversations.collab.restart_safe()
        (tmp_path / "finish").touch()
        await asyncio.wait_for(conversations.manager.wait(invocation_id), 5)
        settled = asyncio.create_task(conversations.wait_settled(invocation_id))
        await asyncio.sleep(0)
        assert not settled.done()
        assert invocation_id not in conversations.collab.continuations
    finally:
        release.set()
    receipt = await asyncio.wait_for(send, 5)
    assert receipt["delivery_status"] == "queued"
    assert receipt["takes_effect"] == "next_turn"
    await asyncio.wait_for(settled, 5)
    assert _saved_steers(conversations, conversation_id) == []
    continuation = conversations.collab.continuations.pop(invocation_id)
    next_id = str(continuation["next_invocation_id"])
    result = await asyncio.wait_for(conversations.manager.wait(next_id), 5)
    assert result is not None and result.output == "continued"
    await asyncio.wait_for(conversations.wait_settled(next_id), 5)
    assert conversations.restart_safe()


def test_next_bot_turn_has_empty_steer_history(tmp_path: Path) -> None:
    previous = TaskRecord(
        id="first",
        provider="codex",
        model="default",
        cwd=str(tmp_path),
        prompt="first",
        time="2026-12-08",
        bot="alpha",
    )
    assert previous.steers == []
    previous.steers.append({"steer_id": "older"})
    continued = Conversations._next_turn_record(previous, "resumed", "session")  # pyright: ignore[reportPrivateUsage]
    assert continued.steers == [] and previous.steers == [{"steer_id": "older"}]


@pytest.mark.asyncio
async def test_steer_supported_and_blocked_by_pending_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "steer_echo.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    if 'agentnave_steer' in line:\n"
        "        steer = json.loads(line)\n"
        "        print(json.dumps({'type': 'agentnave_steer_ack', 'status': 'accepted', "
        "'steer_id': steer['steer_id'], 'provider_ref': 'test-turn'}), flush=True)\n"
        "        print('steered', flush=True)\n"
        "        break\n",
        encoding="utf-8",
    )
    fake = _SteerFakeAdapter(allow_steer=True, script=script)

    def _get_fake(_name: str) -> _SteerFakeAdapter:
        return fake

    monkeypatch.setattr("agentnave.core.get_adapter", _get_fake)

    manager = InvocationManager()
    inv_id = manager.start(InvocationRequest(provider="claude", prompt="start", cwd=tmp_path))
    try:
        # Wait briefly until process is RUNNING.
        for _ in range(50):
            if manager.snapshot(inv_id).phase.value == "running":
                break
            await asyncio.sleep(0.02)

        # Pending native prompt must block live steer.
        rec = manager._records[inv_id]  # pyright: ignore[reportPrivateUsage]
        rec.prompts.receive(NativePrompt("a" * 32, "permission", "Bash", "rm -rf"))
        with pytest.raises(SteerBlockedByPromptError):
            await manager.steer(inv_id, "redirect now")
        rec.prompts.prompts["a" * 32].status = "closed"

        audit = await manager.steer(inv_id, "use secret=sk-1234567890abcdef1234")
        assert audit["delivery_status"] == "delivered_to_runtime"
        assert "sk-1234567890abcdef1234" not in str(audit["message"])

        result = await manager.wait(inv_id, timeout_seconds=5)
        assert result is not None
        assert result.status == InvocationStatus.SUCCEEDED
        assert "steer" in result.output
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_steer_unsupported_and_queue_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "slow_ok.py"
    script.write_text(
        "import sys, time\n"
        "prompt = sys.stdin.read().strip()\n"
        "time.sleep(0.25)\n"
        "print(f'done:{prompt}', flush=True)\n",
        encoding="utf-8",
    )
    fake = _SteerFakeAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _SteerFakeAdapter:
        return fake

    monkeypatch.setattr("agentnave.core.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.conversations.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.members.get_adapter", _get_fake)

    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        started = conv.start_task(
            InvocationRequest(provider="claude", prompt="turn1", cwd=tmp_path),
            "test-ws",
            None,
            manager_session_id="boss-chat-1",
            access="read",
        )
        # Direct manager.steer still rejects adapters that do not support live steer.
        with pytest.raises(SteerUnsupportedError, match="does not declare live steer support"):
            await manager.steer(started.invocation_id, "turn2")

        # mode='queue' queues cleanly and marks restart_safe=False.
        queued = await conv.collab.send_to_agent(
            invocation_id=started.invocation_id,
            mode="queue",
            manager_session_id="boss-chat-1",
            message="turn2",
        )
        assert queued["delivery_status"] == "queued"
        assert queued["takes_effect"] == "next_turn"
        assert conv.restart_safe() is False

        # Wrong boss is refused.
        with pytest.raises(ValueError):
            await conv.collab.send_to_agent(
                invocation_id=started.invocation_id,
                mode="queue",
                manager_session_id="other-boss",
                message="hijack",
            )

        # Wait for turn1 to finish and auto-continue turn2.
        res1 = await manager.wait(started.invocation_id, timeout_seconds=5)
        assert res1 is not None and res1.status == InvocationStatus.SUCCEEDED
        for _ in range(50):
            if started.invocation_id in conv.collab.continuations:
                break
            await asyncio.sleep(0.05)
        assert started.invocation_id in conv.collab.continuations
        next_inv = str(conv.collab.continuations[started.invocation_id]["next_invocation_id"])
        res2 = await manager.wait(next_inv, timeout_seconds=5)
        assert res2 is not None and res2.status == InvocationStatus.SUCCEEDED
        assert "turn2" in res2.output
    finally:
        await manager.shutdown()
        await conv.close()


class _ConfigurableSessionAdapter(_SteerFakeAdapter):
    def __init__(
        self,
        *,
        allow_steer: bool,
        script: Path,
        session_id: str | None = "sess-steer-1",
    ) -> None:
        super().__init__(allow_steer=allow_steer, script=script)
        self._session_id = session_id
        self.prepared_requests: list[InvocationRequest] = []

    def prepare(self, request: InvocationRequest) -> PreparedCommand:
        self.prepared_requests.append(request)
        return super().prepare(request)

    def parse(self, returncode: int, stdout: bytes, stderr: bytes) -> ParsedProviderResult:
        text = stdout.decode("utf-8", errors="replace").strip()
        return ParsedProviderResult(
            status=InvocationStatus.SUCCEEDED if returncode == 0 else InvocationStatus.FAILED,
            output=text,
            session_id=self._session_id,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback_mode", ["error", "queue"])
async def test_steer_unsupported_stops_turn_restarts_before_queued_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fallback_mode: Literal["error", "queue"]
) -> None:
    gate = tmp_path / "release_turn1.txt"
    script = tmp_path / "restart_worker.py"
    script.write_text(
        "import pathlib, sys, time\n"
        "prompt = sys.stdin.read().strip()\n"
        f"gate = pathlib.Path({str(gate)!r})\n"
        "if 'turn1' in prompt:\n"
        "    while not gate.exists():\n"
        "        time.sleep(0.02)\n"
        "print(f'done:{prompt}', flush=True)\n",
        encoding="utf-8",
    )
    fake = _ConfigurableSessionAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _ConfigurableSessionAdapter:
        return fake

    for mod in ("core", "conversations", "members"):
        monkeypatch.setattr(f"agentnave.{mod}.get_adapter", _get_fake)

    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        started = conv.start_task(
            InvocationRequest(provider="claude", prompt="turn1", cwd=tmp_path),
            "restart-order",
            None,
            manager_session_id="boss-restart",
            access="read",
        )
        inv1 = started.invocation_id
        for _ in range(100):
            if manager.snapshot(inv1).phase.value == "running":
                break
            await asyncio.sleep(0.02)

        q1 = await conv.collab.send_to_agent(
            invocation_id=inv1,
            mode="queue",
            manager_session_id="boss-restart",
            message="queued-1",
        )
        q2 = await conv.collab.send_to_agent(
            invocation_id=inv1,
            mode="queue",
            manager_session_id="boss-restart",
            message="queued-2",
        )
        assert q1["queue_depth"] == 1 and q2["queue_depth"] == 2

        # Unsupported steer restarts immediately regardless of fallback='error'/'queue',
        # placing the steer message ahead of queued-1 and queued-2.
        receipt = await conv.collab.send_to_agent(
            invocation_id=inv1,
            mode="steer",
            manager_session_id="boss-restart",
            message="steer-redirect",
            fallback=fallback_mode,
        )
        assert receipt["delivery_status"] == "restarted"
        assert receipt["takes_effect"] == "restarted_turn"
        assert receipt["queue_id"]
        assert "wait" in str(receipt["next"]).lower()
        assert (
            receipt["next_invocation_id"] == conv.collab.continuations[inv1]["next_invocation_id"]
        )

        res1 = await manager.wait(inv1, timeout_seconds=5)
        assert res1 is not None and res1.status == InvocationStatus.CANCELLED
        # Boss still needs wait to collect the cancelled turn, so result_read stays False.
        listing1 = next(x for x in manager.list_invocations() if x.invocation_id == inv1)
        assert listing1.result_read is False

        cont1 = conv.collab.continuations[inv1]
        assert cont1["source"] == "steer_restart"
        assert cont1["queue_id"] == receipt["queue_id"]
        inv2 = str(cont1["next_invocation_id"])

        res2 = await manager.wait(inv2, timeout_seconds=5)
        await conv.wait_settled(inv2)
        assert res2 is not None and res2.status == InvocationStatus.SUCCEEDED
        assert "steer-redirect" in res2.output
        assert fake.prepared_requests[1].session_id == "sess-steer-1"

        inv3 = str(conv.collab.continuations[inv2]["next_invocation_id"])
        res3 = await manager.wait(inv3, timeout_seconds=5)
        await conv.wait_settled(inv3)
        assert res3 is not None and "queued-1" in res3.output

        inv4 = str(conv.collab.continuations[inv3]["next_invocation_id"])
        res4 = await manager.wait(inv4, timeout_seconds=5)
        await conv.wait_settled(inv4)
        assert res4 is not None and "queued-2" in res4.output
        assert conv.restart_safe() is True
    finally:
        await manager.shutdown()
        await conv.close()


@pytest.mark.asyncio
async def test_steer_unsupported_second_steer_during_restart_queues_without_second_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = tmp_path / "never_releases.txt"
    script = tmp_path / "hold_for_cancel.py"
    script.write_text(
        "import pathlib, sys, time\n"
        "prompt = sys.stdin.read().strip()\n"
        f"gate = pathlib.Path({str(gate)!r})\n"
        "if 'turn1' in prompt:\n"
        "    while not gate.exists():\n"
        "        time.sleep(0.02)\n"
        "print(f'done:{prompt}', flush=True)\n",
        encoding="utf-8",
    )
    fake = _ConfigurableSessionAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _ConfigurableSessionAdapter:
        return fake

    for mod in ("core", "conversations", "members"):
        monkeypatch.setattr(f"agentnave.{mod}.get_adapter", _get_fake)

    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        started = conv.start_task(
            InvocationRequest(provider="claude", prompt="turn1", cwd=tmp_path),
            "concurrent-restart",
            None,
            manager_session_id="boss-conc",
            access="read",
        )
        inv1 = started.invocation_id
        for _ in range(100):
            if manager.snapshot(inv1).phase.value == "running":
                break
            await asyncio.sleep(0.02)

        orig_cancel = manager.cancel
        cancel_entered = asyncio.Event()
        release_cancel = asyncio.Event()
        cancel_calls: list[str] = []

        async def gated_cancel(invocation_id: str, *, mark_read: bool = True) -> InvocationResult:
            cancel_calls.append(invocation_id)
            cancel_entered.set()
            await release_cancel.wait()
            return await orig_cancel(invocation_id, mark_read=mark_read)

        monkeypatch.setattr(manager, "cancel", gated_cancel)

        first = asyncio.create_task(
            conv.collab.send_to_agent(
                invocation_id=inv1,
                mode="steer",
                manager_session_id="boss-conc",
                message="restart-1",
            )
        )
        await asyncio.wait_for(cancel_entered.wait(), timeout=5)
        assert conv.restart_safe() is False

        second = await conv.collab.send_to_agent(
            invocation_id=inv1,
            mode="steer",
            manager_session_id="boss-conc",
            message="follow-up-2",
        )
        assert cancel_calls == [inv1]
        assert second["delivery_status"] == "queued"
        assert second["takes_effect"] == "next_turn"
        assert second["restart_in_progress"] is True
        assert "already in progress" in str(second["note"])

        release_cancel.set()
        first_receipt = await asyncio.wait_for(first, timeout=5)
        assert first_receipt["delivery_status"] == "restarted"
        assert cancel_calls == [inv1]

        inv2 = str(conv.collab.continuations[inv1]["next_invocation_id"])
        res2 = await manager.wait(inv2, timeout_seconds=5)
        await conv.wait_settled(inv2)
        assert res2 is not None and "restart-1" in res2.output

        inv3 = str(conv.collab.continuations[inv2]["next_invocation_id"])
        res3 = await manager.wait(inv3, timeout_seconds=5)
        await conv.wait_settled(inv3)
        assert res3 is not None and "follow-up-2" in res3.output
        assert conv.restart_safe() is True
    finally:
        await manager.shutdown()
        await conv.close()


@pytest.mark.asyncio
async def test_steer_unsupported_respects_prompt_and_awaiting_delegates_preconditions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = tmp_path / "done.txt"
    script = tmp_path / "blocked_worker.py"
    script.write_text(
        "import pathlib, sys, time\n"
        "prompt = sys.stdin.read().strip()\n"
        f"gate = pathlib.Path({str(gate)!r})\n"
        "while not gate.exists():\n"
        "    time.sleep(0.02)\n"
        "print(f'done:{prompt}', flush=True)\n",
        encoding="utf-8",
    )
    fake = _ConfigurableSessionAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _ConfigurableSessionAdapter:
        return fake

    for mod in ("core", "conversations", "members"):
        monkeypatch.setattr(f"agentnave.{mod}.get_adapter", _get_fake)

    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        started = conv.start_task(
            InvocationRequest(provider="claude", prompt="turn1", cwd=tmp_path),
            "preconditions",
            None,
            manager_session_id="boss-pre",
            access="read",
        )
        inv1 = started.invocation_id
        for _ in range(100):
            if manager.snapshot(inv1).phase.value == "running":
                break
            await asyncio.sleep(0.02)

        rec = manager._records[inv1]  # pyright: ignore[reportPrivateUsage]
        rec.prompts.receive(NativePrompt("p" * 32, "permission", "Bash", "rm -rf"))
        with pytest.raises(SteerBlockedByPromptError):
            await conv.collab.send_to_agent(
                invocation_id=inv1,
                mode="steer",
                manager_session_id="boss-pre",
                message="blocked by prompt",
                fallback="error",
            )
        assert inv1 in manager.active_ids()
        queued_prompt = await conv.collab.send_to_agent(
            invocation_id=inv1,
            mode="steer",
            manager_session_id="boss-pre",
            message="queued during prompt",
            fallback="queue",
        )
        assert queued_prompt["delivery_status"] == "queued"
        assert "pending" in str(queued_prompt["fallback_reason"]).lower()
        assert inv1 in manager.active_ids()
        conv.collab.queue.cancel_all(inv1, "test_cleanup")
        conv.collab.queue.take_voided(inv1)
        rec.prompts.prompts["p" * 32].status = "closed"

        # Normal cancel still voids non-steer_restart queue items.
        await conv.collab.send_to_agent(
            invocation_id=inv1,
            mode="queue",
            manager_session_id="boss-pre",
            message="queued before cancel",
        )
        await manager.cancel(inv1)
        await conv.wait_settled(inv1)
        voided = conv.collab.queue.take_voided(inv1)
        assert len(voided) == 1 and voided[0]["reason"] == "prior_turn_cancelled"
        assert conv.restart_safe() is True
    finally:
        await manager.shutdown()
        await conv.close()


@pytest.mark.asyncio
async def test_steer_unsupported_without_session_id_voids_and_reports_in_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import mcp_runtime
    from agentnave.host import Host

    gate = tmp_path / "done.txt"
    script = tmp_path / "no_session.py"
    script.write_text(
        "import pathlib, time\n"
        f"gate = pathlib.Path({str(gate)!r})\n"
        "while not gate.exists():\n"
        "    time.sleep(0.02)\n",
        encoding="utf-8",
    )
    fake = _ConfigurableSessionAdapter(allow_steer=False, script=script, session_id=None)

    def _get_fake(_name: str) -> _ConfigurableSessionAdapter:
        return fake

    for mod in ("core", "conversations", "members"):
        monkeypatch.setattr(f"agentnave.{mod}.get_adapter", _get_fake)
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AGENTNAVE_HOST_SESSION_ID", "boss-nosess")
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())

    async with client_after_startup() as client:
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": "turn1"}],
                "cwd": str(tmp_path),
            },
        )
        assert not started.is_error, started.content
        assert started.structured_content is not None
        inv1 = str(started.structured_content["invocation_id"])
        assert started.structured_content["supports_steer"] is False

        restarted = await client.call_tool(
            "send_to_agent",
            {"invocation_id": inv1, "mode": "steer", "message": "try restart"},
        )
        assert not restarted.is_error, restarted.content
        assert restarted.structured_content is not None
        assert restarted.structured_content["delivery_status"] == "voided"
        assert restarted.structured_content["reason"] == "no_resumable_session_id"

        waited = await client.call_tool("wait", {})
        assert not waited.is_error, waited.content
        assert waited.structured_content is not None
        (update,) = waited.structured_content["updates"]
        assert update["invocation_id"] == inv1
        assert update["status"] == "cancelled"
        assert [item["reason"] for item in update["voided_queue"]] == ["no_resumable_session_id"]

        listed = await client.call_tool("list_invocations", {})
        assert not listed.is_error and listed.structured_content is not None
        assert listed.structured_content["restart_safe"] is True


def test_worker_cli_subprocess_help() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "agentnave.collab.worker_cli", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    for cmd in ("ask", "milestone", "note", "fetch-ref", "dispatch", "answer-prompt", "cancel"):
        assert cmd in proc.stdout
    for forbidden in ("start_agent", "run_round", "handoff"):
        assert forbidden not in proc.stdout


@pytest.mark.asyncio
async def test_t3_dynamic_projection_and_child_board_write_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.client import Client

    from agentnave import mcp_runtime, t3
    from agentnave.host import Host
    from agentnave.mcp_server import mcp
    from agentnave.t3_seats import T3SeatsFile

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setattr(t3, "_cached_mode", "child")

    def _t3_state(_host: Host) -> tuple[T3SeatsFile, str, None]:
        return (T3SeatsFile(version=1, seats=[]), "decision", None)

    monkeypatch.setattr(mcp_runtime, "t3_state_for_host", _t3_state)

    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools(cache_mode="refresh")).tools}
        assert "send_to_agent" not in tools
        assert "start_agent" not in tools
        assert "workspace_board" not in tools
        assert tools["recommend_seat"].meta == {"anthropic/alwaysLoad": True}

        # Child thread is refused send_to_agent(mode="queue").
        res_send = await client.call_tool(
            "send_to_agent",
            {
                "invocation_id": "inv-1",
                "mode": "queue",
                "manager_session_id": "chat-1",
                "message": "hi",
            },
        )
        assert res_send.is_error and "delegated child thread" in str(res_send.content)


@pytest.mark.asyncio
async def test_board_keys_and_workspace_board_rejected_by_strict_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.client import Client

    from agentnave import mcp_runtime
    from agentnave.host import Host
    from agentnave.mcp_server import mcp

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AGENTNAVE_HOST_SESSION_ID", "strict-schema-chat")
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))

    async with Client(mcp) as client:
        tools = {tool.name for tool in (await client.list_tools(cache_mode="refresh")).tools}
        assert "workspace_board" not in tools

        res_start = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "role": "check",
                        "provider": "claude",
                        "prompt": "hi",
                        "board_keys": ["*"],
                    }
                ],
                "cwd": str(tmp_path),
            },
        )
        assert res_start.is_error
        assert "board_keys" in str(res_start.content)

        res_round = await client.call_tool(
            "run_round",
            {
                "title": "Strict Schema Check",
                "prompt": "hi",
                "board_keys": ["*"],
            },
        )
        assert res_round.is_error
        assert "board_keys" in str(res_round.content)


def test_retention_cleans_orphan_mail_db_workspaces(tmp_path: Path) -> None:
    from agentnave.db import Database
    from agentnave.retention import cleanup
    from agentnave.store import Conversation

    db = Database(tmp_path)
    db.register("live-ws", "boss-live", "claude", None, None)
    conv = Conversation(id="live-conv", title="Active", kind="task", manager_session="live-ws")
    db.save(
        None,
        conv,
        json.dumps({"summary": {"status": "idle", "updated": "2026-12-01T00:00:00Z"}}).encode(),
    )
    mail = MailDB(tmp_path)
    mail.insert_mail(
        workspace_id="live-ws",
        conversation_id="live-conv",
        invocation_id="live-inv",
        kind="note",
        payload={"body": "keep"},
    )
    # V8: Unregistered mail-only workspace must NOT be deleted even when >24h old.
    mail.insert_mail(
        workspace_id="mail-only-ws",
        conversation_id="mail-only-conv",
        invocation_id="mail-only-inv",
        kind="note",
        payload={"body": "keep-me"},
    )
    # Expired handoff workspace in agentnave.db SHOULD be cleaned from both DBs.
    db.register("expired-ws", "boss-exp", "claude", None, None)
    db.release("expired-ws", "boss-exp", "claude", None, "old handoff", "2020-01-01T00:00:00Z")
    with sqlite3.connect(tmp_path / "agentnave.db") as conn:
        conn.execute(
            "UPDATE workspaces SET released = '2020-01-01T00:00:00Z' WHERE id = 'expired-ws'"
        )
        conn.commit()
    mail.insert_mail(
        workspace_id="expired-ws",
        conversation_id="expired-conv",
        invocation_id="expired-inv",
        kind="note",
        payload={"body": "old"},
    )
    # Backdate mail-only-ws past 24h too to prove retention never blind-scans mail.db.
    with sqlite3.connect(tmp_path / MAIL_DB_NAME) as conn:
        conn.execute(
            "UPDATE mail_messages SET updated_at = '2020-01-01T00:00:00+00:00' WHERE workspace_id = 'mail-only-ws'"
        )
        conn.commit()
    cleanup(tmp_path)
    assert _note_count(mail, "expired-ws") == 0
    assert _note_count(mail, "live-ws") == 1
    assert _note_count(mail, "mail-only-ws") == 1


def test_worker_cli_runs_pure_stdlib_with_dash_S() -> None:
    """V12: python -S -m agentnave.collab.worker_cli must succeed without site-packages."""
    src_root = str(Path(__file__).resolve().parent.parent / "src")
    env = {**os.environ, "PYTHONPATH": src_root}
    proc = subprocess.run(
        [sys.executable, "-S", "-m", "agentnave.collab.worker_cli", "--help"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "fetch-ref" in proc.stdout


@pytest.mark.asyncio
async def test_v1_slice_forward_cannot_escalate_to_full_or_other_section(tmp_path: Path) -> None:
    """V1: Forwarding only #s1 or ForwardSliceSpec(sections=['s1'], max_chars=5) blocks full/s2."""
    from agentnave.transport.references import ForwardSliceSpec

    allowed = build_allowed_refs(
        authorized_refs=(),
        forwards=[ForwardSliceSpec(message_id="c1:t:1", sections=["s1"], max_chars=5)],
    )
    db = MailDB(tmp_path)

    def fetch_cb(binding: WorkerBinding, ref: str, rule: AllowedRef) -> dict[str, object]:
        text = "0123456789"
        if rule.max_chars is not None and len(text) > rule.max_chars:
            text = text[: rule.max_chars]
        return {"ref": ref, "text": text}

    sidecar = WorkerSidecar(db, data_root=tmp_path, fetch_ref=fetch_cb)
    try:
        env = await sidecar.register(
            invocation_id="inv-v1",
            workspace_id="ws1",
            conversation_id="c1",
            allowed_refs=allowed,
        )
        token = env[ENV_AUTH]
        # Full message denied.
        with pytest.raises(SidecarError) as exc_full:
            await sidecar.dispatch_action("inv-v1", token, {"action": "fetch-ref", "ref": "c1:t:1"})
        assert exc_full.value.code == "ref_not_authorized"
        # Different section denied.
        with pytest.raises(SidecarError) as exc_s2:
            await sidecar.dispatch_action(
                "inv-v1", token, {"action": "fetch-ref", "ref": "c1:t:1#s2"}
            )
        assert exc_s2.value.code == "ref_not_authorized"
        # Authorized section succeeds with max_chars applied.
        ok = await sidecar.dispatch_action(
            "inv-v1", token, {"action": "fetch-ref", "ref": "c1:t:1#s1"}
        )
        assert ok["ok"] is True
        assert ok["item"]["text"] == "01234"  # type: ignore[index]
    finally:
        await sidecar.close()


def test_v2_and_v3_dropbox_symlink_guard_and_concurrent_leases(tmp_path: Path) -> None:
    """V2 & V3: Reject symlinked containers and never delete a sibling lease's dropbox."""
    from agentnave.collab.dropbox import claim_dropbox_requests, write_dropbox_response

    wt = tmp_path / "wt"
    wt.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_file = outside / "keep.txt"
    secret_file.write_text("untouched", encoding="utf-8")

    # V3: Two concurrent invocations share <wt>/.agentnave-mail; cleaning inv-a preserves inv-b.
    drop_a, parent_a = ensure_dropbox_dir(
        data_root=tmp_path, invocation_id="inv-a", isolated_root=wt
    )
    drop_b, parent_b = ensure_dropbox_dir(
        data_root=tmp_path, invocation_id="inv-b", isolated_root=wt
    )
    assert parent_a == parent_b
    assert cleanup_invocation_dropbox(drop_a, parent_a) is True
    assert not drop_a.exists()
    assert drop_b.is_dir()

    # V2: Linked outbox must refuse writing outside managed parent.
    (drop_b / "outbox").rmdir()
    link_dir(drop_b / "outbox", outside)
    assert write_dropbox_response(drop_b, parent_b, "req1", b"{}") is False
    assert not (outside / "req1.json").exists()
    assert secret_file.read_text(encoding="utf-8") == "untouched"

    # A linked inbox must not hand out, or claim away, a request lying outside.
    drop_c, parent_c = ensure_dropbox_dir(
        data_root=tmp_path, invocation_id="inv-c", isolated_root=wt
    )
    request = json.dumps({"token": "t", "payload": {}})
    (drop_c / "inbox" / "req2.json").write_text(request, encoding="utf-8")
    assert [item[0] for item in claim_dropbox_requests(drop_c, parent_c, max_bytes=1024)] == [
        "req2"
    ]
    (outside / "req2.json").write_text(request, encoding="utf-8")
    shutil.rmtree(drop_c / "inbox")
    link_dir(drop_c / "inbox", outside)
    assert claim_dropbox_requests(drop_c, parent_c, max_bytes=1024) == []
    assert (outside / "req2.json").read_text(encoding="utf-8") == request


@pytest.mark.asyncio
async def test_v4_v5_v11_concurrent_dropbox_revoke_resilience_and_quotas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V4/M4 concurrent dropbox ask does not block another worker; V5 revoke resilience; V11 quotas."""
    db = MailDB(tmp_path)
    sidecar = WorkerSidecar(db, data_root=tmp_path, fetch_ref=lambda _b, _r, _a: {})
    try:
        env1 = await sidecar.register(
            invocation_id="inv-a1", workspace_id="ws1", conversation_id="c1"
        )
        env2 = await sidecar.register(
            invocation_id="inv-a2", workspace_id="ws1", conversation_id="c1"
        )

        # Put a blocking ask in inv-a1's dropbox and a milestone in inv-a2's dropbox.
        drop1 = Path(env1[ENV_DROPBOX])
        drop2 = Path(env2[ENV_DROPBOX])
        (drop1 / "inbox" / "ask1.json").write_text(
            json.dumps(
                {
                    "invocation_id": "inv-a1",
                    "token": env1[ENV_AUTH],
                    "payload": {"action": "ask", "question": "wait?", "timeout_seconds": 30},
                }
            ),
            encoding="utf-8",
        )
        (drop2 / "inbox" / "ms1.json").write_text(
            json.dumps(
                {
                    "invocation_id": "inv-a2",
                    "token": env2[ENV_AUTH],
                    "payload": {"action": "milestone", "phase": "p1", "summary": "fast"},
                }
            ),
            encoding="utf-8",
        )
        # inv-a2 must complete quickly while inv-a1's ask is still pending.
        reply2 = drop2 / "outbox" / "ms1.json"
        for _ in range(40):
            if reply2.is_file():
                break
            await asyncio.sleep(0.05)
        assert reply2.is_file()
        latest = sidecar.latest_milestone("inv-a2")
        assert latest is not None and latest["content_source"] == "peer_data"

        # V11: Milestone quota (20) enforced.
        for idx in range(MAX_MILESTONES_PER_INVOCATION - 1):
            await sidecar.dispatch_action(
                "inv-a2",
                env2[ENV_AUTH],
                {"action": "milestone", "phase": f"p{idx}", "summary": "s"},
            )
        with pytest.raises(SidecarError) as exc_ms:
            await sidecar.dispatch_action(
                "inv-a2", env2[ENV_AUTH], {"action": "milestone", "phase": "over", "summary": "s"}
            )
        assert exc_ms.value.code == "quota_exceeded"

        # V11: Pending ask concurrency quota (3) enforced.
        for idx in range(MAX_PENDING_ASKS_PER_INVOCATION):
            await sidecar.dispatch_action(
                "inv-a2",
                env2[ENV_AUTH],
                {"action": "ask", "question": f"q{idx}", "wait_reply": False},
            )
        with pytest.raises(SidecarError) as exc_ask:
            await sidecar.dispatch_action(
                "inv-a2",
                env2[ENV_AUTH],
                {"action": "ask", "question": "overflow", "wait_reply": False},
            )
        assert exc_ask.value.code == "quota_exceeded"

        # V5: Revoke still cleans dropbox and unregisters secret even if mail_db raises.
        def _boom(_inv_id: str) -> int:
            raise RuntimeError("db locked")

        monkeypatch.setattr(db, "close_pending_asks", _boom)
        sidecar.revoke("inv-a1")
        assert not drop1.exists()
    finally:
        await sidecar.close()


@pytest.mark.asyncio
async def test_v6_worker_token_masked_in_output_error_and_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V6: Private worker token printed by provider CLI is masked in output, error, and history."""
    script = tmp_path / "leak_token.py"
    script.write_text(
        "import os, sys\n"
        "tok = os.environ.get('AGENTNAVE_WORKER_AUTH', '')\n"
        "print(f'leaked:{tok}', flush=True)\n",
        encoding="utf-8",
    )
    fake = _SteerFakeAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _SteerFakeAdapter:
        return fake

    monkeypatch.setattr("agentnave.core.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.conversations.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.members.get_adapter", _get_fake)

    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        env = await conv.collab.register_worker_channel(
            invocation_id="inv-leak-1",
            workspace_id="ws-leak",
            conversation_id="",
        )
        token = env[ENV_AUTH]
        started = conv.start_task(
            InvocationRequest(provider="claude", prompt="run", cwd=tmp_path),
            "leak-test",
            None,
            manager_session_id="boss-leak",
            access="read",
            reserved_id="inv-leak-1",
            worker_channel_env=env,
        )
        res = await manager.wait(started.invocation_id, timeout_seconds=5)
        await conv.wait_settled(started.invocation_id)
        assert res is not None
        assert token not in res.output
        assert "****" in res.output
        saved = conv.records[started.conversation_id].state.tasks[-1]
        assert token not in (saved.output or "")
    finally:
        await manager.shutdown()
        await conv.close()


@pytest.mark.asyncio
async def test_v7_corrupted_mail_db_does_not_break_wait_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V7: A corrupted mail.db must never crash update_payload / wait for ordinary tasks."""
    from agentnave.mcp_runtime import update_payload

    script = tmp_path / "ok.py"
    script.write_text("print('all good', flush=True)\n", encoding="utf-8")
    fake = _SteerFakeAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _SteerFakeAdapter:
        return fake

    monkeypatch.setattr("agentnave.core.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.conversations.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.members.get_adapter", _get_fake)

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / MAIL_DB_NAME).write_bytes(b"not a valid sqlite database")

    manager = InvocationManager()
    conv = Conversations(manager, data_dir)
    try:
        started = conv.start_task(
            InvocationRequest(provider="claude", prompt="hi", cwd=tmp_path),
            "t",
            None,
            manager_session_id="boss-v7",
            access="read",
        )
        running_snap = update_payload(manager, conv, started.invocation_id, None)
        assert running_snap["status"] == "running"
        res = await manager.wait(started.invocation_id, timeout_seconds=5)
        await conv.wait_settled(started.invocation_id)
        assert res is not None
        finished = update_payload(manager, conv, started.invocation_id, res)
        assert finished["status"] == "succeeded"
        assert finished.get("output") == "all good"
    finally:
        await manager.shutdown()
        await conv.close()


@pytest.mark.asyncio
async def test_m1_and_m2_failed_continuation_voids_head_and_wait_settled_barrier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M1 & M2: When continuation fails, popped head AND remaining queue appear in voided_queue after wait_settled."""
    from agentnave.mcp_runtime import update_payload

    script = tmp_path / "fast.py"
    script.write_text("import time; time.sleep(0.15); print('ok', flush=True)\n", encoding="utf-8")
    fake = _SteerFakeAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _SteerFakeAdapter:
        return fake

    monkeypatch.setattr("agentnave.core.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.conversations.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.members.get_adapter", _get_fake)

    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        started = conv.start_task(
            InvocationRequest(provider="claude", prompt="turn1", cwd=tmp_path),
            "m1-test",
            None,
            manager_session_id="boss-m1",
            access="read",
        )
        await conv.collab.send_to_agent(
            invocation_id=started.invocation_id,
            mode="queue",
            manager_session_id="boss-m1",
            message="head-item",
        )
        await conv.collab.send_to_agent(
            invocation_id=started.invocation_id,
            mode="queue",
            manager_session_id="boss-m1",
            message="tail-item",
        )

        # Force continuation start_task to fail.
        def _fail_start(*_args: object, **_kwargs: object) -> object:
            raise RuntimeError("boom-resume")

        monkeypatch.setattr(conv, "start_task", _fail_start)
        res = await manager.wait(started.invocation_id, timeout_seconds=5)
        assert res is not None
        await conv.wait_settled(started.invocation_id)
        payload = update_payload(manager, conv, started.invocation_id, res)
        voided = payload.get("voided_queue")
        assert isinstance(voided, list) and len(voided) == 2
        assert voided[0]["preview"] == "head-item"
        assert voided[1]["preview"] == "tail-item"
        assert "boom-resume" in str(voided[0]["reason"])
    finally:
        await manager.shutdown()
        await conv.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["queue", "steer"])
async def test_a_freeze_voids_a_queued_turn_but_not_a_running_task_being_steered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: Literal["queue", "steer"]
) -> None:
    from datetime import UTC, datetime, timedelta

    from agentnave import provider_health
    from agentnave.mcp_runtime import update_payload

    gate = tmp_path / "gate"
    script = tmp_path / "worker.py"
    script.write_text(
        "import pathlib, sys, time\n"
        "prompt = sys.stdin.read()\n"
        f"while 'turn1' in prompt and not pathlib.Path({str(gate)!r}).exists():\n"
        "    time.sleep(0.02)\n"
        "print('done', flush=True)\n",
        encoding="utf-8",
    )
    fake = _ConfigurableSessionAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _ConfigurableSessionAdapter:
        return fake

    for mod in ("core", "conversations", "members"):
        monkeypatch.setattr(f"agentnave.{mod}.get_adapter", _get_fake)

    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        first = conv.start_task(
            InvocationRequest(provider="claude", prompt="turn1", cwd=tmp_path),
            "freeze",
            None,
            manager_session_id="boss",
            access="read",
        ).invocation_id
        for _ in range(500):
            if manager.snapshot(first).phase.value == "running":
                break
            await asyncio.sleep(0.02)
        provider_health.freeze(conv.root, "claude", datetime.now(UTC) + timedelta(minutes=5))
        receipt = await conv.collab.send_to_agent(
            invocation_id=first, mode=mode, manager_session_id="boss", message="turn2"
        )
        gate.touch()
        result = await manager.wait(first, timeout_seconds=15)
        assert result is not None
        await conv.wait_settled(first)
        payload = update_payload(manager, conv, first, result)
        if mode == "queue":
            voided = payload.get("voided_queue")
            assert isinstance(voided, list) and len(voided) == 1
            assert "frozen by the user until" in str(voided[0]["reason"])
            assert first not in conv.collab.continuations
        else:
            assert not payload.get("voided_queue")
            second = str(receipt["next_invocation_id"])
            assert await manager.wait(second, timeout_seconds=15) is not None
    finally:
        await manager.shutdown()
        await conv.close()


@pytest.mark.asyncio
async def test_m5_bind_conversation_updates_workspace_after_handoff(tmp_path: Path) -> None:
    """M5: bind_conversation updates workspace_id to the actual ws_new allocated after handoff."""
    db = MailDB(tmp_path)
    sidecar = WorkerSidecar(db, data_root=tmp_path, fetch_ref=lambda _b, _r, _a: {})
    try:
        env = await sidecar.register(
            invocation_id="inv-m5",
            workspace_id="ws-old",
            conversation_id="",
        )
        sidecar.bind_conversation("inv-m5", "conv-new", workspace_id="ws-new")
        res = await sidecar.dispatch_action(
            "inv-m5", env[ENV_AUTH], {"action": "note", "body": "bound to ws-new"}
        )
        assert res["ok"] is True
        assert _note_count(db, "ws-new") == 1
        assert _note_count(db, "ws-old") == 0
    finally:
        await sidecar.close()


@pytest.mark.asyncio
async def test_real_e2e_fetch_ref_against_real_conversations_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 1: fetch-ref runs against real Conversations/agentnave.db without sqlite thread error."""
    script = tmp_path / "emit_sections.py"
    script.write_text(
        "print('line1-aaaa\\nline2-bbbb\\nline3-cccc\\nline4-dddd', flush=True)\n",
        encoding="utf-8",
    )
    fake = _SteerFakeAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _SteerFakeAdapter:
        return fake

    monkeypatch.setattr("agentnave.core.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.conversations.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.members.get_adapter", _get_fake)

    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        started = conv.start_task(
            InvocationRequest(provider="claude", prompt="produce", cwd=tmp_path),
            "producer",
            None,
            manager_session_id="boss-e2e",
            access="read",
        )
        res = await manager.wait(started.invocation_id, timeout_seconds=5)
        assert res is not None
        await conv.wait_settled(started.invocation_id)
        sources = list(conv.db.public_sources(started.conversation_id))
        assert sources
        msg_id = sources[-1].message_id
        ws_id = conv.records[started.conversation_id].state.manager_session or "boss-e2e"
        allowed = build_allowed_refs(authorized_refs=(msg_id,), forwards=())
        env = await conv.collab.register_worker_channel(
            invocation_id="inv-reader",
            workspace_id=ws_id,
            conversation_id=started.conversation_id,
            allowed_refs=allowed,
        )
        # No mocked callback: goes through CollabService._fetch_authorized_ref -> real SQLite DB.
        reply = await conv.collab.sidecar.dispatch_action(
            "inv-reader",
            env[ENV_AUTH],
            {"action": "fetch-ref", "ref": msg_id},
        )
        assert reply["ok"] is True
        item = reply["item"]
        assert isinstance(item, dict)
        text = str(item["text"])  # type: ignore[index]
        assert "line1-aaaa" in text
        assert "line4-dddd" in text

        # Missing conversation vs out-of-workspace (and None owner) errors stay distinct on the worker path.
        from agentnave.collab.sidecar import SidecarError
        from agentnave.store import Conversation, TaskRecord

        for cid, owner in (("conv-foreign", "ws-foreign"), ("conv-orphan", None)):
            conv.db.save(
                None,
                Conversation(
                    id=cid,
                    kind="task",
                    title=cid,
                    created="2026-01-01T00:00:00Z",
                    manager_session=owner,
                    tasks=[
                        TaskRecord(
                            id=f"t-{cid}",
                            provider="claude",
                            model="sonnet",
                            cwd="/tmp",
                            time="2026-01-01T00:00:00Z",
                            prompt="p",
                            output="x",
                            status="succeeded",
                        )
                    ],
                ),
                None,
            )
        foreign_ref, orphan_ref = "conv-foreign:t:t-conv-foreign", "conv-orphan:t:t-conv-orphan"
        missing_env = await conv.collab.register_worker_channel(
            invocation_id="inv-reader-err",
            workspace_id=ws_id,
            conversation_id=started.conversation_id,
            allowed_refs=build_allowed_refs(
                authorized_refs=("conv-missing:t:1", foreign_ref, orphan_ref),
                forwards=(),
            ),
        )
        for bad_ref, pattern in (
            ("conv-missing:t:1", "Unknown or inaccessible message reference"),
            (foreign_ref, "outside this workspace"),
            (orphan_ref, "outside this workspace"),
        ):
            with pytest.raises(SidecarError, match=pattern):
                await conv.collab.sidecar.dispatch_action(
                    "inv-reader-err",
                    missing_env[ENV_AUTH],
                    {"action": "fetch-ref", "ref": bad_ref},
                )
    finally:
        await manager.shutdown()
        await conv.close()


@pytest.mark.asyncio
async def test_concurrent_wait_does_not_double_deliver_finished_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 3: Concurrent wait calls for the same task deliver it exactly once."""
    from types import SimpleNamespace
    from typing import Any, cast

    from agentnave.mcp_runtime import Runtime
    from agentnave.mcp_tasks import wait as mcp_wait

    script = tmp_path / "quick.py"
    script.write_text("import time; time.sleep(0.1); print('done', flush=True)\n", encoding="utf-8")
    fake = _SteerFakeAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _SteerFakeAdapter:
        return fake

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr("agentnave.core.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.conversations.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.members.get_adapter", _get_fake)

    rt = Runtime()
    ctx = cast(Any, SimpleNamespace(request_context=SimpleNamespace(lifespan_context=rt)))
    try:
        started = rt.conversations.start_task(
            InvocationRequest(provider="claude", prompt="go", cwd=tmp_path),
            "race-wait",
            None,
            manager_session_id="boss-race",
            access="read",
        )

        # Concurrent inbox wait + non-blocking wait_seconds=0 poll as the task finishes.
        async def _poll_when_ready() -> dict[str, Any]:
            await rt.manager.wait(started.invocation_id, timeout_seconds=5)
            return cast(
                dict[str, Any],
                await mcp_wait(
                    ids=None,
                    wait_seconds=0,
                    manager_session_id="boss-race",
                    ctx=ctx,
                ),
            )

        r1, r2 = await asyncio.gather(
            mcp_wait(ids=None, wait_seconds=None, manager_session_id="boss-race", ctx=ctx),
            _poll_when_ready(),
        )
        seen_ids: list[str] = []
        for resp in (cast(dict[str, Any], r1), r2):
            entries = resp.get("updates")
            if isinstance(entries, list):
                for raw in cast(list[object], entries):
                    if isinstance(raw, dict):
                        entry = cast(dict[str, object], raw)
                        if (
                            entry.get("invocation_id") == started.invocation_id
                            and entry.get("status") == "succeeded"
                        ):
                            seen_ids.append(str(entry["invocation_id"]))
        assert seen_ids == [started.invocation_id]
    finally:
        rt.wait_tasks.close()
        rt.close_inbox()
        await rt.retention.close()
        await rt.conversations.shutdown()
        await rt.manager.shutdown()
        await rt.conversations.close()


@pytest.mark.asyncio
async def test_v1_independent_slice_rules_and_line_range_max_chars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 4: Distinct ForwardSliceSpec rules never merge/widen, and line_range enforces max_chars first."""
    from agentnave.transport.references import ForwardSliceSpec

    # Part A: Two rules on the same message_id keep independent max_chars.
    allowed = build_allowed_refs(
        authorized_refs=(),
        forwards=[
            ForwardSliceSpec(message_id="c1:t:1", sections=["s1"], max_chars=5),
            ForwardSliceSpec(message_id="c1:t:1", sections=["s2"], max_chars=50),
        ],
    )
    assert len(allowed["c1:t:1"]) == 2
    db = MailDB(tmp_path / "mail_a")

    def fetch_cb(_b: WorkerBinding, ref: str, rule: AllowedRef) -> dict[str, object]:
        text = "0123456789abcdefghijklmnopqrstuvwxyz"
        if rule.max_chars is not None:
            text = text[: rule.max_chars]
        return {"ref": ref, "text": text}

    sidecar = WorkerSidecar(db, data_root=tmp_path / "mail_a", fetch_ref=fetch_cb)
    try:
        env = await sidecar.register(
            invocation_id="inv-split",
            workspace_id="ws1",
            conversation_id="c1",
            allowed_refs=allowed,
        )
        r_s1 = await sidecar.dispatch_action(
            "inv-split", env[ENV_AUTH], {"action": "fetch-ref", "ref": "c1:t:1#s1"}
        )
        r_s2 = await sidecar.dispatch_action(
            "inv-split", env[ENV_AUTH], {"action": "fetch-ref", "ref": "c1:t:1#s2"}
        )
        assert r_s1["item"]["text"] == "01234"  # type: ignore[index]
        assert len(str(r_s2["item"]["text"])) == 36  # type: ignore[index]
    finally:
        await sidecar.close()

    # Part B: line_range=(1, 4) with max_chars=12 must truncate before slicing sub-range #L3-4.
    script = tmp_path / "lines.py"
    script.write_text(
        "print('line1-aaaa\\nline2-bbbb\\nline3-cccc\\nline4-dddd', flush=True)\n",
        encoding="utf-8",
    )
    fake = _SteerFakeAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _SteerFakeAdapter:
        return fake

    monkeypatch.setattr("agentnave.core.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.conversations.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.members.get_adapter", _get_fake)

    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data_b")
    try:
        started = conv.start_task(
            InvocationRequest(provider="claude", prompt="lines", cwd=tmp_path),
            "lines",
            None,
            manager_session_id="boss-lr",
            access="read",
        )
        res = await manager.wait(started.invocation_id, timeout_seconds=5)
        assert res is not None
        await conv.wait_settled(started.invocation_id)
        sources = list(conv.db.public_sources(started.conversation_id))
        assert sources
        msg_id = sources[-1].message_id
        ws_id = conv.records[started.conversation_id].state.manager_session or "boss-lr"
        lr_allowed = build_allowed_refs(
            authorized_refs=(),
            forwards=[ForwardSliceSpec(message_id=msg_id, line_range=(1, 4), max_chars=12)],
        )
        env2 = await conv.collab.register_worker_channel(
            invocation_id="inv-lr",
            workspace_id=ws_id,
            conversation_id=started.conversation_id,
            allowed_refs=lr_allowed,
        )
        sub = await conv.collab.sidecar.dispatch_action(
            "inv-lr", env2[ENV_AUTH], {"action": "fetch-ref", "ref": f"{msg_id}#L3-4"}
        )
        assert sub["ok"] is True
        # First 12 chars of "line1-aaaa\nline2-bbbb\n..." end on line 2, so lines 3-4 are empty.
        assert sub["item"]["text"] == ""  # type: ignore[index]
    finally:
        await manager.shutdown()
        await conv.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO only")
def test_v4_posix_fifo_in_dropbox_skipped_without_blocking(tmp_path: Path) -> None:
    """Item 6: A POSIX FIFO placed in inbox/ is skipped non-blockingly while regular files proceed."""
    from agentnave.collab.dropbox import claim_dropbox_requests

    drop, parent = ensure_dropbox_dir(
        data_root=tmp_path, invocation_id="inv-fifo", isolated_root=None
    )
    fifo_path = drop / "inbox" / "00-evil.json"
    mkfifo = getattr(os, "mkfifo", None)
    assert callable(mkfifo)
    mkfifo(fifo_path)
    ok_path = drop / "inbox" / "01-good.json"
    ok_path.write_text('{"ok": true}', encoding="utf-8")

    claimed = claim_dropbox_requests(drop, parent, max_bytes=1024)
    assert len(claimed) == 1
    assert claimed[0][0] == "01-good"
    assert claimed[0][1] == b'{"ok": true}'


@pytest.mark.asyncio
async def test_v5_revoke_during_inflight_ask_closes_ask_and_rejects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 7: Revoking while insert_mail is in flight closes the inserted ask and raises 401."""
    db = MailDB(tmp_path)
    notified: list[str] = []
    sidecar = WorkerSidecar(
        db,
        data_root=tmp_path,
        fetch_ref=lambda _b, _r, _a: {},
        on_ask=lambda inv_id, rec: notified.append(f"{inv_id}:{rec.id}"),
    )
    try:
        env = await sidecar.register(
            invocation_id="inv-race-ask",
            workspace_id="ws-race",
            conversation_id="c-race",
        )
        orig_insert = db.insert_mail

        def _insert_and_revoke(**kwargs: object) -> object:
            row = orig_insert(**kwargs)  # type: ignore[arg-type]
            # Simulate boss revoking invocation right as insert_mail finishes.
            sidecar.revoke("inv-race-ask")
            return row

        monkeypatch.setattr(db, "insert_mail", _insert_and_revoke)
        with pytest.raises(SidecarError) as exc:
            await sidecar.dispatch_action(
                "inv-race-ask",
                env[ENV_AUTH],
                {"action": "ask", "question": "late?", "wait_reply": False},
            )
        assert exc.value.status == 401
        assert notified == []
        assert db.pending_asks("inv-race-ask") == []
    finally:
        await sidecar.close()


@pytest.mark.asyncio
async def test_v6_bg_cancel_reply_and_cross_boundary_progress_masking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 8: Mask private_secrets before 200-char progress truncation and on bg_cancel_reply."""
    from agentnave.models import ProviderActivity

    secret = "tok_0123456789abcdef0123456789abcdef"

    script = tmp_path / "hang.py"
    script.write_text("import time; time.sleep(10)\n", encoding="utf-8")
    fake = _SteerFakeAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _SteerFakeAdapter:
        return fake

    monkeypatch.setattr("agentnave.core.get_adapter", _get_fake)

    manager = InvocationManager()
    try:
        inv_id = manager.start(
            InvocationRequest(provider="claude", prompt="wait", cwd=tmp_path),
            extra_env={ENV_AUTH: secret},
        )
        record = manager._records[inv_id]  # pyright: ignore[reportPrivateUsage]
        # Place secret straddling the 200-char progress_heads boundary (starts at index 185).
        chunk = ("a" * 185) + secret + ("b" * 40)
        record._note_output(  # pyright: ignore[reportPrivateUsage]
            ProviderActivity(kind="message", event_type="assistant", public_output=chunk)
        )
        assert record.progress_heads
        assert "tok_01234567" not in record.progress_heads[-1]
        assert secret not in record.progress_heads[-1]
        assert secret not in record.output_tail
        assert "****" in record.progress_heads[-1]

        # Test bg_cancel_reply early return scrubs private_secrets before returning.
        record.background_only = True
        record.background_reply = f"cancelled with leaked {secret}"
        await asyncio.sleep(0.1)
        await manager.cancel(inv_id)
        res = await manager.wait(inv_id, timeout_seconds=5)
        assert res is not None
        assert secret not in res.output
        assert "****" in res.output
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_v11_concurrent_quota_reservation_prevents_overshoot(tmp_path: Path) -> None:
    """Item 12 (V11): Concurrent note and ask bursts strictly obey quotas without race overshoot."""
    db = MailDB(tmp_path)
    sidecar = WorkerSidecar(db, data_root=tmp_path, fetch_ref=lambda _b, _r, _a: {})
    try:
        env = await sidecar.register(
            invocation_id="inv-burst",
            workspace_id="ws-burst",
            conversation_id="c-burst",
        )
        token = env[ENV_AUTH]

        async def _try(payload: dict[str, object]) -> bool:
            try:
                await sidecar.dispatch_action("inv-burst", token, payload)
                return True
            except SidecarError as exc:
                assert exc.code == "quota_exceeded"
                return False

        note_results = await asyncio.gather(
            *[_try({"action": "note", "body": f"n{i}"}) for i in range(12)]
        )
        assert sum(note_results) == MAX_NOTES_PER_INVOCATION
        assert _note_count(db, "ws-burst") == MAX_NOTES_PER_INVOCATION

        ask_results = await asyncio.gather(
            *[_try({"action": "ask", "question": f"q{i}", "wait_reply": False}) for i in range(8)]
        )
        assert sum(ask_results) == MAX_PENDING_ASKS_PER_INVOCATION
        assert len(db.pending_asks("inv-burst")) == MAX_PENDING_ASKS_PER_INVOCATION
    finally:
        await sidecar.close()


def test_v8_retention_preserves_fresh_mail_for_empty_registered_workspace(tmp_path: Path) -> None:
    """V8: Pruning an empty pending=0 workspace row must not wipe fresh mail_messages."""
    from agentnave.db import Database
    from agentnave.retention import cleanup

    db = Database(tmp_path)
    mail = MailDB(tmp_path)

    # Case 1: Brand-new registered workspace (pending=0, 0 conversations) with fresh mail.
    db.register("fresh-empty-ws", "boss-fresh", "claude", None, None)
    mail.insert_mail(
        workspace_id="fresh-empty-ws",
        conversation_id="c-fresh",
        invocation_id="i-fresh",
        kind="note",
        payload={"body": "fresh"},
    )

    # Case 2: Old registered empty workspace whose mail is years old.
    db.register("stale-empty-ws", "boss-stale", "claude", None, None)
    mail.insert_mail(
        workspace_id="stale-empty-ws",
        conversation_id="c-stale",
        invocation_id="i-stale",
        kind="note",
        payload={"body": "old"},
    )
    with sqlite3.connect(tmp_path / MAIL_DB_NAME) as conn:
        conn.execute(
            "UPDATE mail_messages SET updated_at = '2020-01-01T00:00:00+00:00' "
            "WHERE workspace_id = 'stale-empty-ws'"
        )
        conn.commit()

    # With retention unset (keep forever), neither workspace's mail is deleted.
    cleanup(tmp_path)
    assert _note_count(mail, "fresh-empty-ws") == 1
    assert _note_count(mail, "stale-empty-ws") == 1

    # Re-register empty rows and configure 30-day retention: fresh stays, stale is pruned.
    db.register("fresh-empty-ws", "boss-fresh", "claude", None, None)
    db.register("stale-empty-ws", "boss-stale", "claude", None, None)
    (tmp_path / "settings.json").write_text(
        json.dumps({"version": 1, "history_retention_days": 30}), encoding="utf-8"
    )
    cleanup(tmp_path)
    assert _note_count(mail, "fresh-empty-ws") == 1
    assert _note_count(mail, "stale-empty-ws") == 0


@pytest.mark.asyncio
async def test_v5_revoke_cancels_inflight_dropbox_to_thread_without_zombie_ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V5: Cancelling a File-Drop ask mid-to_thread during revoke leaves zero pending asks."""
    import threading

    db = MailDB(tmp_path)
    sidecar = WorkerSidecar(db, data_root=tmp_path, fetch_ref=lambda _b, _r, _a: {})
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    orig_insert = db.insert_mail

    def _delayed_insert(**kwargs: object) -> object:
        entered.set()
        release.wait(timeout=5.0)
        try:
            return orig_insert(**kwargs)  # type: ignore[arg-type]
        finally:
            finished.set()

    monkeypatch.setattr(db, "insert_mail", _delayed_insert)
    try:
        env = await sidecar.register(
            invocation_id="inv-cancel-race",
            workspace_id="ws-cancel",
            conversation_id="c-cancel",
        )
        drop = Path(env[ENV_DROPBOX])
        (drop / "inbox" / "ask-race.json").write_text(
            json.dumps(
                {
                    "invocation_id": "inv-cancel-race",
                    "token": env[ENV_AUTH],
                    "payload": {"action": "ask", "question": "late?", "wait_reply": False},
                }
            ),
            encoding="utf-8",
        )
        # Wait until the worker thread enters insert_mail (before acquiring _write_lock).
        for _ in range(100):
            if entered.is_set():
                break
            await asyncio.sleep(0.02)
        assert entered.is_set()
        # Revoke cancels the File-Drop task AND triggers close_pending_asks while thread is paused.
        sidecar.revoke("inv-cancel-race")
        await asyncio.sleep(0.05)
        release.set()
        assert await asyncio.to_thread(finished.wait, 5.0)
        await sidecar.close()
        assert db.pending_asks("inv-cancel-race") == []
    finally:
        release.set()
        await sidecar.close()


@pytest.mark.asyncio
async def test_v6_two_chunk_streaming_progress_head_masks_straddling_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V6: A secret split across two streaming chunks spanning char 200 is scrubbed from progress_heads."""
    from agentnave.models import ProviderActivity

    secret = "tok_0123456789abcdef0123456789abcdef"
    split_at = 10
    first_half = secret[:split_at]
    second_half = secret[split_at:]

    script = tmp_path / "hang2.py"
    script.write_text("import time; time.sleep(10)\n", encoding="utf-8")
    fake = _SteerFakeAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _SteerFakeAdapter:
        return fake

    monkeypatch.setattr("agentnave.core.get_adapter", _get_fake)

    manager = InvocationManager()
    try:
        inv_id = manager.start(
            InvocationRequest(provider="claude", prompt="wait", cwd=tmp_path),
            extra_env={ENV_AUTH: secret},
        )
        record = manager._records[inv_id]  # pyright: ignore[reportPrivateUsage]
        chunk1 = ProviderActivity(
            kind="message",
            event_type="assistant",
            public_output=("a" * 190) + first_half,
            message_delta=True,
        )
        record._note_output(chunk1)  # pyright: ignore[reportPrivateUsage]
        record.last_activity = chunk1
        chunk2 = ProviderActivity(
            kind="message",
            event_type="assistant",
            public_output=second_half + " trailing",
            message_delta=True,
        )
        record._note_output(chunk2)  # pyright: ignore[reportPrivateUsage]
        assert len(record.progress_heads) == 1
        assert first_half not in record.progress_heads[-1]
        assert secret not in record.progress_heads[-1]
        assert "****" in record.progress_heads[-1]
        assert secret not in record.output_tail
        assert first_half not in record.output_tail
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_v7_mark_asks_notified_retries_after_transient_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V7: A transient DB failure in mark_asks_notified_async clears in-memory cache so retry persists."""
    db = MailDB(tmp_path)
    ask = db.insert_mail(
        workspace_id="ws-retry",
        conversation_id="c-retry",
        invocation_id="inv-retry",
        kind="ask",
        status="pending",
        payload={"question": "q?"},
    )
    sidecar = WorkerSidecar(db, data_root=tmp_path, fetch_ref=lambda _b, _r, _a: {})
    orig_mark = db.mark_asks_notified
    attempts = 0

    def _flaky_mark(ask_ids: object) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient lock")
        orig_mark(ask_ids)  # type: ignore[arg-type]

    monkeypatch.setattr(db, "mark_asks_notified", _flaky_mark)
    loop = asyncio.get_running_loop()
    try:
        sidecar.mark_asks_notified_async([ask.id])
        deadline = loop.time() + 5.0
        while (attempts < 1 or sidecar._bg_tasks) and loop.time() < deadline:  # pyright: ignore[reportPrivateUsage]
            await asyncio.sleep(0.01)
        first = db.get_mail(ask.id)
        assert first is not None and first.notified is False

        # Second attempt must not be suppressed by stale _notified_asks cache.
        sidecar.mark_asks_notified_async([ask.id])
        deadline = loop.time() + 5.0
        second = db.get_mail(ask.id)
        while (
            attempts < 2
            or sidecar._bg_tasks  # pyright: ignore[reportPrivateUsage]
            or second is None
            or not second.notified
        ) and loop.time() < deadline:
            await asyncio.sleep(0.01)
            second = db.get_mail(ask.id)
        assert second is not None and second.notified is True
        assert attempts == 2
    finally:
        await sidecar.close()


@pytest.mark.asyncio
async def test_worker_channel_instruction_quotes_service_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Worker channel injects unresolved sys.executable and quotes POSIX/Windows spaced paths safely."""
    from agentnave.collab.service import worker_channel_instruction, worker_cli_command
    from agentnave.collab.sidecar import ENV_PYTHON

    db = MailDB(tmp_path)
    sidecar = WorkerSidecar(db, data_root=tmp_path, fetch_ref=lambda _b, _r, _a: {})
    try:
        env = await sidecar.register(
            invocation_id="inv-py-path",
            workspace_id="ws-py",
            conversation_id="c-py",
        )
        assert env[ENV_PYTHON] == sys.executable
    finally:
        await sidecar.close()

    spaced = "/Users/tim/Library/Application Support/agentnave/service/1.17.0/bin/python"
    posix_cmd = worker_cli_command(spaced, windows=False)
    assert posix_cmd == f"'{spaced}' -m agentnave.collab.worker_cli"
    posix_inst = worker_channel_instruction(spaced, windows=False)
    assert posix_cmd in posix_inst
    assert "AGENTNAVE_WORKER_PYTHON" in posix_inst
    assert "`python -m" not in posix_inst
    restricted = worker_channel_instruction(spaced, windows=False, allow_ask=False, zh=True)
    assert "仅本轮" in restricted and "ask|" not in restricted
    assert f"{posix_cmd} <milestone|note|fetch-ref>" in restricted

    win_spaced = r"C:\Program Files\AgentNave\python.exe"
    assert (
        worker_cli_command(win_spaced, windows=True)
        == f'& "{win_spaced}" -m agentnave.collab.worker_cli'
    )
    win_inst = worker_channel_instruction(win_spaced, windows=True)
    assert f'`& "{win_spaced}" -m agentnave.collab.worker_cli' in win_inst
    assert f'`"{win_spaced}" -m agentnave.collab.worker_cli' in win_inst
    assert "AGENTNAVE_WORKER_PYTHON" in win_inst

    # Integration check on the real current platform (never mutating global os.name).
    script = tmp_path / "echo_ok.py"
    script.write_text("print('ok', flush=True)\n", encoding="utf-8")
    fake = _SteerFakeAdapter(allow_steer=False, script=script)
    captured_prompts: list[str] = []
    orig_prepare = fake.prepare

    def _capture_prepare(request: InvocationRequest) -> PreparedCommand:
        captured_prompts.append(request.prompt)
        return orig_prepare(request)

    def _get_fake(_name: str) -> _SteerFakeAdapter:
        return fake

    monkeypatch.setattr(fake, "prepare", _capture_prepare)
    monkeypatch.setattr("agentnave.core.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.conversations.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.members.get_adapter", _get_fake)

    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        started = conv.start_task(
            InvocationRequest(provider="claude", prompt="user-task", cwd=tmp_path),
            "py-path-check",
            None,
            manager_session_id="boss-py",
            access="read",
            worker_channel_env={ENV_PYTHON: sys.executable},
        )
        await manager.wait(started.invocation_id, timeout_seconds=5)
        await conv.wait_settled(started.invocation_id)
        assert captured_prompts
        assert worker_cli_command(sys.executable) in captured_prompts[0]
        saved = conv.records[started.conversation_id].state.tasks[-1]
        assert saved.prompt == "user-task"
    finally:
        await manager.shutdown()
        await conv.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell and cmd.exe check")
def test_worker_cli_command_executes_in_windows_powershell_and_cmd() -> None:
    """Verify the Windows instruction forms actually execute in PowerShell and cmd.exe."""
    from agentnave.collab.service import worker_cli_command

    ps_cmd = f"{worker_cli_command(sys.executable, windows=True)} --help"
    ps_proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ps_proc.returncode == 0, ps_proc.stderr
    assert "fetch-ref" in ps_proc.stdout

    cmd_line = f'"{sys.executable}" -m agentnave.collab.worker_cli --help'
    cmd_proc = subprocess.run(cmd_line, shell=True, capture_output=True, text=True, check=False)
    assert cmd_proc.returncode == 0, cmd_proc.stderr
    assert "fetch-ref" in cmd_proc.stdout


@pytest.mark.asyncio
async def test_cancelled_steer_after_write_persists_unknown_and_updates_on_late_ack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelling steer() after stdin.write still records delivery_unknown and accepts a late ACK."""
    seen_file = tmp_path / "steer_seen.txt"
    release_file = tmp_path / "release_ack.txt"
    script = tmp_path / "delayed_ack_worker.py"
    script.write_text(
        "import json, pathlib, sys, time\n"
        f"seen = pathlib.Path({str(seen_file)!r})\n"
        f"release = pathlib.Path({str(release_file)!r})\n"
        "for raw in sys.stdin:\n"
        '    if not raw.startswith(\'{"type": "agentnave_steer",\'):\n'
        "        continue\n"
        "    frame = json.loads(raw)\n"
        "    seen.write_text(frame['steer_id'], encoding='utf-8')\n"
        "    while not release.exists():\n"
        "        time.sleep(0.02)\n"
        "    print(json.dumps({\n"
        "        'type': 'agentnave_steer_ack',\n"
        "        'steer_id': frame['steer_id'],\n"
        "        'status': 'accepted',\n"
        "        'provider_ref': 'turn-ok-' + ('x' * 250),\n"
        "    }), flush=True)\n"
        "    print('steered-final', flush=True)\n"
        "    break\n",
        encoding="utf-8",
    )
    fake = _SteerFakeAdapter(allow_steer=True, script=script)

    def _get_fake(_name: str) -> _SteerFakeAdapter:
        return fake

    monkeypatch.setattr("agentnave.core.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.conversations.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.members.get_adapter", _get_fake)

    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        started = conv.start_task(
            InvocationRequest(provider="codex", prompt="init", cwd=tmp_path),
            "cancel-after-write",
            None,
            manager_session_id="boss-cancel",
            access="read",
        )
        inv_id = started.invocation_id
        for _ in range(100):
            if manager.snapshot(inv_id).phase.value == "running":
                break
            await asyncio.sleep(0.02)

        steer_task = asyncio.create_task(
            conv.collab.send_to_agent(
                invocation_id=inv_id,
                mode="steer",
                manager_session_id="boss-cancel",
                message="keep tracking after cancel",
            )
        )
        # The worker's write_text truncates before writing: wait for the content, not the file.
        for _ in range(100):
            if seen_file.exists() and seen_file.read_text(encoding="utf-8"):
                break
            await asyncio.sleep(0.02)
        steer_id = seen_file.read_text(encoding="utf-8")
        assert steer_id

        steer_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await steer_task

        rec = conv.records[started.conversation_id]
        assert len(rec.state.tasks[0].steers) == 1
        assert rec.state.tasks[0].steers[0]["steer_id"] == steer_id
        assert rec.state.tasks[0].steers[0]["delivery_status"] == "delivery_unknown"

        release_file.write_text("go", encoding="utf-8")
        res = await manager.wait(inv_id, timeout_seconds=5)
        await conv.wait_settled(inv_id)
        assert res is not None and res.status == InvocationStatus.SUCCEEDED
        saved_steer = rec.state.tasks[0].steers[0]
        assert saved_steer["steer_id"] == steer_id
        assert saved_steer["delivery_status"] == "delivered_to_runtime"
        assert len(str(saved_steer["provider_ref"])) == 200
    finally:
        await manager.shutdown()
        await conv.close()


@pytest.mark.asyncio
async def test_steer_fallback_queue_and_stdin_ready_and_forget_pending_steers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover V2 (STOPPING after terminal_event -> SteerRejectedError), M1 (stdin_ready wait),
    and M2/V4 (_forget purges _pending_steers for restart_safe)."""
    from agentnave.core import SteerRejectedError
    from agentnave.models import InvocationPhase

    script = tmp_path / "hold_worker.py"
    release_file = tmp_path / "hold_release.txt"
    script.write_text(
        "import pathlib, time\n"
        f"release = pathlib.Path({str(release_file)!r})\n"
        "while not release.exists():\n"
        "    time.sleep(0.02)\n"
        "print('done', flush=True)\n",
        encoding="utf-8",
    )
    fake = _SteerFakeAdapter(allow_steer=True, script=script)

    def _get_fake(_name: str) -> _SteerFakeAdapter:
        return fake

    monkeypatch.setattr("agentnave.core.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.conversations.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.members.get_adapter", _get_fake)

    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        started = conv.start_task(
            InvocationRequest(provider="codex", prompt="hold", cwd=tmp_path),
            "edge-checks",
            None,
            manager_session_id="boss-edge",
            access="read",
        )
        inv_id = started.invocation_id
        for _ in range(100):
            if manager.snapshot(inv_id).phase.value == "running":
                break
            await asyncio.sleep(0.02)

        record = manager._record(inv_id)  # pyright: ignore[reportPrivateUsage]
        # Wait for the initial prompt write to finish so it cannot race and re-set stdin_ready.
        await asyncio.wait_for(record.stdin_ready.wait(), timeout=5)
        # R2-1 scenario 1: even when _write_stdin holds stdin_lock past timeout, steer must
        # reject cleanly at timeout with zero writes instead of blocking on stdin_lock.
        record.stdin_ready.clear()
        hold_release = asyncio.Event()

        async def _hold_stdin_lock() -> None:
            async with record.stdin_lock:
                await hold_release.wait()

        holder = asyncio.create_task(_hold_stdin_lock())
        while not record.stdin_lock.locked():
            await asyncio.sleep(0.005)
        try:
            t0 = asyncio.get_running_loop().time()
            with pytest.raises(SteerRejectedError, match="has not started yet"):
                await manager.steer(inv_id, "too fast", timeout=0.05)
            elapsed = asyncio.get_running_loop().time() - t0
            assert elapsed < 0.25
            assert manager.steer_audit(inv_id) == []
        finally:
            hold_release.set()
            await holder
            record.stdin_ready.set()

        # V2: normal turn ended (terminal_event set) while phase already moved to STOPPING
        # must still raise SteerRejectedError so fallback='queue' can enqueue safely.
        record.terminal_event.set()
        record.phase = InvocationPhase.STOPPING
        queued = await conv.collab.send_to_agent(
            invocation_id=inv_id,
            mode="steer",
            manager_session_id="boss-edge",
            message="next turn please",
            fallback="queue",
        )
        assert queued["delivery_status"] == "queued"
        assert queued["fallback_used"] == "queue"
        conv.collab.queue.cancel_all(inv_id, "test_cleanup")

        release_file.write_text("go", encoding="utf-8")
        await manager.wait(inv_id, timeout_seconds=5)
        await conv.wait_settled(inv_id)

        # M2/V4: _forget() must clear orphaned _pending_steers so restart_safe() recovers.
        conv_record = conv.records[started.conversation_id]
        orig_save = conv_record.save
        monkeypatch.setattr(conv_record, "save", lambda: (_ for _ in ()).throw(OSError("disk")))
        saved = conv.save_steer(
            conv_record,
            conv_record.state.tasks[0].id,
            {
                "steer_id": "orphan-1",
                "sent_at": "2026-12-08T00:00:00+00:00",
                "message": "m",
                "delivery_status": "delivery_unknown",
            },
        )
        assert saved is False
        assert conv.restart_safe() is False
        monkeypatch.setattr(conv_record, "save", orig_save)
        conv._forget(started.conversation_id)  # pyright: ignore[reportPrivateUsage]
        assert conv.restart_safe() is True
    finally:
        await manager.shutdown()
        await conv.close()
        assert manager.on_late_steer_ack is None


@pytest.mark.asyncio
async def test_concurrent_steers_get_independent_timeouts_and_callback_error_preserves_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2-1 scenario 2: queued steer gets a fresh deadline after steer_lock; R2-2: callback error
    in _late_steer_ack never swallows CancelledError."""
    seen_file = tmp_path / "seen_count.txt"
    script = tmp_path / "two_steer_worker.py"
    script.write_text(
        "import json, pathlib, sys\n"
        f"seen = pathlib.Path({str(seen_file)!r})\n"
        "count = 0\n"
        "for raw in sys.stdin:\n"
        '    if not raw.startswith(\'{"type": "agentnave_steer",\'):\n'
        "        continue\n"
        "    frame = json.loads(raw)\n"
        "    count += 1\n"
        "    seen.write_text(str(count), encoding='utf-8')\n"
        "    if frame['message'] == 'second-fast':\n"
        "        print(json.dumps({\n"
        "            'type': 'agentnave_steer_ack',\n"
        "            'steer_id': frame['steer_id'],\n"
        "            'status': 'accepted',\n"
        "            'provider_ref': 'turn-2',\n"
        "        }), flush=True)\n"
        "    elif frame['message'] == 'finish':\n"
        "        print('ok', flush=True)\n"
        "        break\n",
        encoding="utf-8",
    )
    fake = _SteerFakeAdapter(allow_steer=True, script=script)

    def _get_fake(_name: str) -> _SteerFakeAdapter:
        return fake

    monkeypatch.setattr("agentnave.core.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.conversations.get_adapter", _get_fake)
    monkeypatch.setattr("agentnave.members.get_adapter", _get_fake)

    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        started = conv.start_task(
            InvocationRequest(provider="codex", prompt="init", cwd=tmp_path),
            "r2-concurrent",
            None,
            manager_session_id="boss-r2",
            access="read",
        )
        inv_id = started.invocation_id
        for _ in range(100):
            if manager.snapshot(inv_id).phase.value == "running":
                break
            await asyncio.sleep(0.02)

        # First steer exhausts 0.25s while holding steer_lock; second starts at +0.02s with a
        # 0.20s timeout so a pre-lock deadline would already be expired when it acquires the lock.
        first = asyncio.create_task(manager.steer(inv_id, "first-no-ack", timeout=0.25))
        await asyncio.sleep(0.02)
        second = asyncio.create_task(manager.steer(inv_id, "second-fast", timeout=0.20))
        res1, res2 = await asyncio.gather(first, second)
        assert res1["delivery_status"] == "delivery_unknown"
        assert res2["delivery_status"] == "delivered_to_runtime"
        assert res2["provider_ref"] == "turn-2"

        # R2-2: a broken on_late_steer_ack hook must never swallow CancelledError.
        def _boom(_inv: str, _entry: dict[str, object]) -> None:
            raise AssertionError("only the lock holder saves")

        manager.on_late_steer_ack = _boom
        third = asyncio.create_task(manager.steer(inv_id, "third-cancel", timeout=2.0))
        for _ in range(100):
            # The worker's write_text truncates before writing, so a read can find it empty.
            seen = seen_file.read_text(encoding="utf-8") if seen_file.exists() else ""
            if seen.isdigit() and int(seen) >= 3:
                break
            await asyncio.sleep(0.02)
        third.cancel()
        with pytest.raises(asyncio.CancelledError):
            await third
    finally:
        await manager.shutdown()
        await conv.close()
        assert manager.on_late_steer_ack is None


@pytest.mark.asyncio
async def test_steer_restart_receipt_survives_a_concurrent_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = tmp_path / "gate"
    script = tmp_path / "w.py"
    script.write_text(
        "import pathlib, sys, time\n"
        "prompt = sys.stdin.read().strip()\n"
        f"gate = pathlib.Path({str(gate)!r})\n"
        "if 'turn1' in prompt:\n"
        "    while not gate.exists():\n"
        "        time.sleep(0.02)\n"
        "print(f'done:{prompt}', flush=True)\n",
        encoding="utf-8",
    )
    fake = _ConfigurableSessionAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _ConfigurableSessionAdapter:
        return fake

    for mod in ("core", "conversations", "members"):
        monkeypatch.setattr(f"agentnave.{mod}.get_adapter", _get_fake)
    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        inv1 = conv.start_task(
            InvocationRequest(provider="claude", prompt="turn1", cwd=tmp_path),
            "concurrent-wait",
            None,
            manager_session_id="boss-cw",
            access="read",
        ).invocation_id
        for _ in range(100):
            if manager.snapshot(inv1).phase.value == "running":
                break
            await asyncio.sleep(0.02)
        popped: list[dict[str, object] | None] = []

        async def boss_wait() -> None:
            # The boss's wait settles first and consumes the continuation record.
            await manager.wait(inv1, timeout_seconds=10)
            await conv.wait_settled(inv1)
            popped.append(conv.collab.continuations.pop(inv1, None))

        waiter = asyncio.create_task(boss_wait())
        await asyncio.sleep(0.05)
        receipt = await conv.collab.send_to_agent(
            invocation_id=inv1, mode="steer", manager_session_id="boss-cw", message="redirect"
        )
        await waiter
        (taken,) = popped
        assert taken is not None and taken["queue_id"] == receipt["queue_id"]
        assert receipt["delivery_status"] == "restarted"
        assert receipt["next_invocation_id"] == taken["next_invocation_id"]
        assert conv.collab.restart_safe() or manager.active_ids()
    finally:
        await manager.shutdown()
        await conv.close()


@pytest.mark.asyncio
async def test_reply_unwaited_ask_steers_current_turn_without_queuing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = tmp_path / "gate"
    script = tmp_path / "steer_worker.py"
    script.write_text(
        "import pathlib, sys, time\n"
        f"gate = pathlib.Path({str(gate)!r})\n"
        "while not gate.exists():\n"
        "    time.sleep(0.02)\n"
        "print('done', flush=True)\n",
        encoding="utf-8",
    )
    fake = _ConfigurableSessionAdapter(allow_steer=True, script=script)
    steered_messages: list[str] = []

    def _get_fake(_name: str) -> _ConfigurableSessionAdapter:
        return fake

    for mod in ("core", "conversations", "members"):
        monkeypatch.setattr(f"agentnave.{mod}.get_adapter", _get_fake)
    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        started = conv.start_task(
            InvocationRequest(provider="claude", prompt="work", cwd=tmp_path),
            "reply-steer",
            None,
            manager_session_id="boss-rs",
            access="read",
        )
        inv_id = started.invocation_id
        for _ in range(100):
            if manager.snapshot(inv_id).phase.value == "running":
                break
            await asyncio.sleep(0.02)

        async def _fake_steer(
            invocation_id: str, message: str, *, task_id: str | None = None, timeout: float = 3.0
        ) -> dict[str, object]:
            steered_messages.append(message)
            return {
                "steer_id": "s-1",
                "task_id": task_id,
                "message": message,
                "sent_at": "2026-12-26T00:00:00Z",
                "accepted_at": "2026-12-26T00:00:01Z",
                "delivery_status": "delivered",
            }

        monkeypatch.setattr(manager, "steer", _fake_steer)
        ws_id = conv.require_workspace("boss-rs")
        assert ws_id is not None
        env = await conv.collab.sidecar.register(
            invocation_id=inv_id, workspace_id=ws_id, conversation_id=started.conversation_id
        )
        asked = await conv.collab.sidecar.dispatch_action(
            inv_id,
            env[ENV_AUTH],
            {"action": "ask", "question": "which color?", "wait_reply": False},
        )
        ask_id = str(asked["ask_id"])
        receipt = await conv.collab.send_to_agent(
            invocation_id=inv_id,
            mode="reply",
            manager_session_id="boss-rs",
            ask_id=ask_id,
            message="use blue",
        )
        assert receipt["mode"] == "reply"
        assert receipt["ask_id"] == ask_id
        assert receipt["delivery_status"] == "delivered"
        assert receipt["takes_effect"] == "current_turn"
        assert len(steered_messages) == 1
        assert "use blue" in steered_messages[0]
        assert ask_id in steered_messages[0]
        assert conv.collab.queue.pending_count(inv_id) == 0
        gate.touch()
        await manager.wait(inv_id, timeout_seconds=10)
        await conv.wait_settled(inv_id)
        assert conv.collab.continuations.get(inv_id) is None
    finally:
        gate.touch()
        await manager.shutdown()
        await conv.close()


@pytest.mark.asyncio
async def test_reply_unwaited_ask_queues_for_next_turn_when_steer_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = tmp_path / "gate"
    seen_prompts = tmp_path / "prompts.txt"
    script = tmp_path / "queue_worker.py"
    script.write_text(
        "import pathlib, sys, time\n"
        "prompt = sys.stdin.read().strip()\n"
        f"gate = pathlib.Path({str(gate)!r})\n"
        f"seen = pathlib.Path({str(seen_prompts)!r})\n"
        "with seen.open('a', encoding='utf-8') as f:\n"
        "    f.write(prompt + '\\n---\\n')\n"
        "if 'turn1' in prompt:\n"
        "    while not gate.exists():\n"
        "        time.sleep(0.02)\n"
        "print('done', flush=True)\n",
        encoding="utf-8",
    )
    fake = _ConfigurableSessionAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _ConfigurableSessionAdapter:
        return fake

    for mod in ("core", "conversations", "members"):
        monkeypatch.setattr(f"agentnave.{mod}.get_adapter", _get_fake)
    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        started = conv.start_task(
            InvocationRequest(provider="claude", prompt="turn1", cwd=tmp_path),
            "reply-queue",
            None,
            manager_session_id="boss-rq",
            access="read",
        )
        inv_id = started.invocation_id
        for _ in range(100):
            if manager.snapshot(inv_id).phase.value == "running":
                break
            await asyncio.sleep(0.02)
        ws_id = conv.require_workspace("boss-rq")
        assert ws_id is not None
        env = await conv.collab.sidecar.register(
            invocation_id=inv_id, workspace_id=ws_id, conversation_id=started.conversation_id
        )
        asked = await conv.collab.sidecar.dispatch_action(
            inv_id,
            env[ENV_AUTH],
            {"action": "ask", "question": "which color?", "wait_reply": False},
        )
        ask_id = str(asked["ask_id"])
        receipt = await conv.collab.send_to_agent(
            invocation_id=inv_id,
            mode="reply",
            manager_session_id="boss-rq",
            ask_id=ask_id,
            message="use green",
        )
        assert receipt["mode"] == "reply"
        assert receipt["ask_id"] == ask_id
        assert receipt["delivery_status"] == "queued"
        assert receipt["takes_effect"] == "next_turn"
        assert conv.collab.queue.pending_count(inv_id) == 1

        gate.touch()
        await manager.wait(inv_id, timeout_seconds=10)
        await conv.wait_settled(inv_id)
        cont = conv.collab.continuations.get(inv_id)
        assert cont is not None
        next_inv = str(cont["next_invocation_id"])
        await manager.wait(next_inv, timeout_seconds=10)
        await conv.wait_settled(next_inv)
        recorded = seen_prompts.read_text(encoding="utf-8")
        assert "use green" in recorded
        assert recorded.count("use green") == 1
    finally:
        gate.touch()
        await manager.shutdown()
        await conv.close()


@pytest.mark.asyncio
async def test_reply_unwaited_ask_read_via_ask_status_cancels_queued_duplicate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = tmp_path / "gate"
    script = tmp_path / "dedup_worker.py"
    script.write_text(
        "import pathlib, sys, time\n"
        f"gate = pathlib.Path({str(gate)!r})\n"
        "while not gate.exists():\n"
        "    time.sleep(0.02)\n"
        "print('done', flush=True)\n",
        encoding="utf-8",
    )
    fake = _ConfigurableSessionAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _ConfigurableSessionAdapter:
        return fake

    for mod in ("core", "conversations", "members"):
        monkeypatch.setattr(f"agentnave.{mod}.get_adapter", _get_fake)
    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    try:
        started = conv.start_task(
            InvocationRequest(provider="claude", prompt="turn1", cwd=tmp_path),
            "reply-dedup",
            None,
            manager_session_id="boss-rd",
            access="read",
        )
        inv_id = started.invocation_id
        for _ in range(100):
            if manager.snapshot(inv_id).phase.value == "running":
                break
            await asyncio.sleep(0.02)
        ws_id = conv.require_workspace("boss-rd")
        assert ws_id is not None
        env = await conv.collab.sidecar.register(
            invocation_id=inv_id, workspace_id=ws_id, conversation_id=started.conversation_id
        )
        asked = await conv.collab.sidecar.dispatch_action(
            inv_id,
            env[ENV_AUTH],
            {"action": "ask", "question": "which color?", "wait_reply": False},
        )
        ask_id = str(asked["ask_id"])
        receipt = await conv.collab.send_to_agent(
            invocation_id=inv_id,
            mode="reply",
            manager_session_id="boss-rd",
            ask_id=ask_id,
            message="use yellow",
        )
        assert receipt["delivery_status"] == "queued"
        assert conv.collab.queue.pending_count(inv_id) == 1

        # Worker retrieves the reply via ask-status before turn ends -> queued duplicate cancelled.
        polled = await conv.collab.sidecar.dispatch_action(
            inv_id, env[ENV_AUTH], {"action": "ask-status", "ask_id": ask_id}
        )
        assert polled["status"] == "replied"
        assert polled["reply"] == "use yellow"
        assert conv.collab.queue.pending_count(inv_id) == 0

        gate.touch()
        await manager.wait(inv_id, timeout_seconds=10)
        await conv.wait_settled(inv_id)
        assert conv.collab.continuations.get(inv_id) is None
    finally:
        gate.touch()
        await manager.shutdown()
        await conv.close()


@pytest.mark.asyncio
async def test_reply_during_restarting_steer_does_not_jump_ahead_of_steer_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 2 review regression: replying to a team lead while a restart-steer is in flight
    must append behind steer_restart instead of jumping to queue front."""
    from types import SimpleNamespace

    gate = tmp_path / "gate"
    script = tmp_path / "restart_lead.py"
    script.write_text(
        "import pathlib, sys, time\n"
        f"gate = pathlib.Path({str(gate)!r})\n"
        "while not gate.exists():\n"
        "    time.sleep(0.02)\n"
        "print('done', flush=True)\n",
        encoding="utf-8",
    )
    fake = _ConfigurableSessionAdapter(allow_steer=False, script=script)

    def _get_fake(_name: str) -> _ConfigurableSessionAdapter:
        return fake

    for mod in ("core", "conversations", "members"):
        monkeypatch.setattr(f"agentnave.{mod}.get_adapter", _get_fake)
    manager = InvocationManager()
    conv = Conversations(manager, tmp_path / "data")
    inv_id = ""
    try:
        started = conv.start_task(
            InvocationRequest(provider="claude", prompt="lead-turn1", cwd=tmp_path),
            "reply-during-restart",
            None,
            manager_session_id="boss-rr",
            access="read",
        )
        inv_id = started.invocation_id
        for _ in range(100):
            if manager.snapshot(inv_id).phase.value == "running":
                break
            await asyncio.sleep(0.02)
        ws_id = conv.require_workspace("boss-rr")
        assert ws_id is not None
        env = await conv.collab.sidecar.register(
            invocation_id=inv_id, workspace_id=ws_id, conversation_id=started.conversation_id
        )
        asked = await conv.collab.sidecar.dispatch_action(
            inv_id,
            env[ENV_AUTH],
            {"action": "ask", "question": "confirm?", "wait_reply": False},
        )
        ask_id = str(asked["ask_id"])
        # Simulate team lead with an active steer_restart at queue head.
        fake_group = SimpleNamespace(sleeping=False, guidance_ids=set())
        conv.collab.swarm.groups[inv_id] = fake_group  # type: ignore[assignment]
        conv.collab._restarting_steers.add(inv_id)  # pyright: ignore[reportPrivateUsage]
        steer_item = conv.collab.queue.enqueue(
            invocation_id=inv_id,
            workspace_id=ws_id,
            manager_session_id="boss-rr",
            authorized_by="boss-rr",
            message="redirect now",
            source="steer_restart",
            front=True,
        )
        receipt = await conv.collab.send_to_agent(
            invocation_id=inv_id,
            mode="reply",
            manager_session_id="boss-rr",
            ask_id=ask_id,
            message="answer during restart",
        )
        assert receipt["delivery_status"] == "queued"
        assert receipt["takes_effect"] == "next_turn"
        # steer_restart MUST remain at queue head, and reply MUST NOT enter guidance_ids.
        head = conv.collab.queue.peek_next(inv_id)
        assert head is not None and head.queue_id == steer_item.queue_id
        assert head.source == "steer_restart"
        assert not fake_group.guidance_ids
    finally:
        conv.collab._restarting_steers.discard(inv_id)  # pyright: ignore[reportPrivateUsage]
        conv.collab.swarm.groups.pop(inv_id, None)
        gate.touch()
        await manager.shutdown()
        await conv.close()
