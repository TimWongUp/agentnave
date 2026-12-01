"""Layer-2 controlled collaboration tests (ADR-0143)."""

from __future__ import annotations

import ast
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentnave import adapters
from agentnave.adapters.base import AdapterHooks, ParsedProviderResult, PreparedCommand
from agentnave.collab.board import (
    MAX_FACT_VALUE_BYTES,
    confirm_fact,
    handover_board_overview,
    list_board,
    mount_confirmed_facts,
    propose_fact,
    transition_fact,
)
from agentnave.collab.dropbox import (
    MAIL_DIR_NAME,
    cleanup_invocation_dropbox,
    ensure_dropbox_dir,
    remove_worktree_mail_dir,
)
from agentnave.collab.mail_db import MAIL_DB_NAME, MAIL_SCHEMA_VERSION, MailDB
from agentnave.collab.queue import MAX_QUEUE_PER_TASK, TurnQueue
from agentnave.collab.sidecar import (
    ENV_DROPBOX,
    ENV_ENDPOINT,
    ENV_TOKEN,
    MAX_MILESTONES_PER_INVOCATION,
    MAX_NOTES_PER_INVOCATION,
    MAX_PENDING_ASKS_PER_INVOCATION,
    AllowedRef,
    SidecarError,
    WorkerBinding,
    WorkerSidecar,
    build_allowed_refs,
)
from agentnave.collab.worker_cli import call_channel
from agentnave.conversations import Conversations
from agentnave.core import (
    InvocationManager,
    SteerBlockedByPromptError,
)
from agentnave.models import InvocationRequest, InvocationStatus
from agentnave.native_prompts import NativePrompt, mask_secrets


def test_worker_cli_imports_only_stdlib() -> None:
    path = Path(__file__).resolve().parent.parent / "src" / "agentnave" / "collab" / "worker_cli.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("agentnave")
        elif isinstance(node, ast.ImportFrom):
            assert node.module is None or not node.module.startswith("agentnave")


def test_all_builtin_adapters_declare_supports_steer_false(tmp_path: Path) -> None:
    for name in ("claude", "codex", "deepseek", "grok", "pi", "zcode", "codebuddy", "antigravity"):
        adapter = adapters.get_adapter(name)
        req = InvocationRequest(provider=name, prompt="hello", cwd=tmp_path)
        assert adapter.supports_steer(req) is False


def test_mail_db_schema_and_cleanup(tmp_path: Path) -> None:
    db = MailDB(tmp_path)
    assert not db.exists()
    assert db.list_facts("ws1") == []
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

    db.insert_fact(
        workspace_id="ws1",
        fact_key="api_version",
        value="v2",
        evidence_ref="c1:t:1",
        proposed_by="boss",
    )
    assert db.delete_conversations(["c1"]) == 1
    assert db.list_notes(workspace_id="ws1") == []
    assert len(db.list_facts("ws1")) == 1
    assert db.delete_orphan_workspaces(["ws_other"], min_age_seconds=0) == 1
    assert db.list_facts("ws1") == []

    import sqlite3

    with sqlite3.connect(tmp_path / MAIL_DB_NAME) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == MAIL_SCHEMA_VERSION


def test_workspace_board_tiers_conflicts_mounting_and_handover(tmp_path: Path) -> None:
    db = MailDB(tmp_path)
    p1 = propose_fact(
        db,
        workspace_id="ws1",
        fact_key="port",
        value="8080",
        evidence_ref="c1:t:1",
        proposed_by="boss1",
    )
    f1_id = str(p1["fact"]["id"])  # type: ignore[index]
    p2 = propose_fact(
        db,
        workspace_id="ws1",
        fact_key="port",
        value="9090",
        evidence_ref="c1:t:2",
        proposed_by="boss1",
    )
    # Conflict is retained rather than silently overwritten.
    assert "conflicts" in p2
    assert len(p2["conflicts"]) == 1  # type: ignore[arg-type]

    # Value size limit enforced.
    with pytest.raises(ValueError, match="UTF-8 bytes"):
        propose_fact(
            db,
            workspace_id="ws1",
            fact_key="huge",
            value="x" * (MAX_FACT_VALUE_BYTES + 1),
            evidence_ref="c1:t:3",
            proposed_by="boss1",
        )

    confirmed = confirm_fact(db, workspace_id="ws1", fact_id=f1_id, confirmed_by="boss1")
    assert confirmed["fact"]["status"] == "confirmed"  # type: ignore[index]

    block, warnings = mount_confirmed_facts(db, workspace_id="ws1", board_keys=["*"])
    assert warnings == []
    assert block is not None
    assert "content_source=workspace_board" in block
    assert "8080" in block
    assert "9090" not in block

    overview = handover_board_overview(db, "ws1")
    assert overview is not None
    assert overview["confirmed_count"] == 1
    assert overview["conflict_count"] == 1

    f2_id = str(p2["fact"]["id"])  # type: ignore[index]
    rejected = transition_fact(db, workspace_id="ws1", fact_id=f2_id, action="reject")
    assert rejected["fact"]["status"] == "rejected"  # type: ignore[index]
    board = list_board(db, workspace_id="ws1")
    assert board["conflicts"] == []

    inv = transition_fact(db, workspace_id="ws1", fact_id=f1_id, action="invalidate")
    assert inv["fact"]["status"] == "invalidated"  # type: ignore[index]
    deleted = transition_fact(db, workspace_id="ws1", fact_id=f1_id, action="delete")
    assert deleted["deleted"] is True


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
        token = env[ENV_TOKEN]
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

    # Worktree mail dir cleanup removes empty container without touching non-empty siblings.
    (wt / MAIL_DIR_NAME).mkdir(parents=True)
    remove_worktree_mail_dir(wt)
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

    def encode_steer(self, message: str) -> bytes:
        return (json.dumps({"type": "steer", "message": message}) + "\n").encode("utf-8")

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


@pytest.mark.asyncio
async def test_steer_supported_and_blocked_by_pending_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "steer_echo.py"
    script.write_text(
        "import sys\n"
        "for line in sys.stdin:\n"
        "    if '\"steer\"' in line:\n"
        "        print(f'got:{line.strip()}', flush=True)\n"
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
        # Unsupported steer with fallback='error' raises.
        with pytest.raises(ValueError, match="does not declare live steer support"):
            await conv.collab.send_to_agent(
                invocation_id=started.invocation_id,
                mode="steer",
                manager_session_id="boss-chat-1",
                message="turn2",
                fallback="error",
            )
        # Unsupported steer with fallback='queue' queues cleanly and marks restart_safe=False.
        queued = await conv.collab.send_to_agent(
            invocation_id=started.invocation_id,
            mode="steer",
            manager_session_id="boss-chat-1",
            message="turn2",
            fallback="queue",
        )
        assert queued["delivery_status"] == "queued"
        assert queued["fallback_used"] == "queue"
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


def test_worker_cli_subprocess_help() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "agentnave.collab.worker_cli", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    for cmd in ("ask", "milestone", "note", "fetch-ref"):
        assert cmd in proc.stdout
    for forbidden in ("start_agent", "run_round", "handover", "cancel"):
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
        tool_names = [tool.name for tool in (await client.list_tools(cache_mode="refresh")).tools]
        assert "send_to_agent" not in tool_names
        assert "workspace_board" in tool_names

        # Child thread is refused send_to_agent and workspace_board writes, but may list.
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

        res_write = await client.call_tool(
            "workspace_board",
            {
                "action": "propose",
                "manager_session_id": "chat-1",
                "fact_key": "k",
                "value": "v",
                "evidence_ref": "ref:1",
            },
        )
        assert res_write.is_error and "delegated child thread" in str(res_write.content)

        res_list = await client.call_tool(
            "workspace_board",
            {"action": "list", "manager_session_id": "chat-1"},
        )
        assert not res_list.is_error


def test_retention_cleans_orphan_mail_db_workspaces(tmp_path: Path) -> None:
    import sqlite3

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
    mail.insert_fact(
        workspace_id="live-ws",
        fact_key="keep",
        value="alive",
        evidence_ref="live-conv:t:1",
        proposed_by="boss",
    )
    # V8: Fresh conversation-less workspace facts must NOT be deleted by retention.
    mail.insert_fact(
        workspace_id="fresh-board-ws",
        fact_key="draft",
        value="keep-me",
        evidence_ref="manual:1",
        proposed_by="boss",
    )
    mail.insert_mail(
        workspace_id="dead-ws",
        conversation_id="dead-conv",
        invocation_id="dead-inv",
        kind="note",
        payload={"body": "old"},
    )
    mail.insert_fact(
        workspace_id="dead-ws",
        fact_key="k",
        value="v",
        evidence_ref="dead-conv:t:1",
        proposed_by="boss",
    )
    # Backdate dead-ws rows past the 24h protection window.
    with sqlite3.connect(tmp_path / MAIL_DB_NAME) as conn:
        conn.execute(
            "UPDATE mail_messages SET updated_at = '2020-01-01T00:00:00+00:00' WHERE workspace_id = 'dead-ws'"
        )
        conn.execute(
            "UPDATE workspace_facts SET updated_at = '2020-01-01T00:00:00+00:00' WHERE workspace_id = 'dead-ws'"
        )
        conn.commit()
    cleanup(tmp_path)
    assert mail.list_notes(workspace_id="dead-ws") == []
    assert mail.list_facts("dead-ws") == []
    assert len(mail.list_facts("live-ws")) == 1
    assert len(mail.list_facts("fresh-board-ws")) == 1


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


def test_board_mount_zero_entries_returns_formatted_warning(tmp_path: Path) -> None:
    """Low-risk #3: when budget fits zero facts, return formatted warning sentence, not bare keys."""
    db = MailDB(tmp_path)
    p = propose_fact(
        db,
        workspace_id="ws1",
        fact_key="big_key",
        value="a" * 500,
        evidence_ref="c1:t:1",
        proposed_by="boss",
    )
    confirm_fact(db, workspace_id="ws1", fact_id=str(p["fact"]["id"]), confirmed_by="boss")  # type: ignore[index]
    block, warnings = mount_confirmed_facts(db, workspace_id="ws1", board_keys=["*"], max_bytes=10)
    assert block is None
    assert len(warnings) == 1
    assert warnings[0].startswith("workspace_board mount omitted keys over budget:")
    assert "big_key" in warnings[0]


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
        token = env[ENV_TOKEN]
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

    # V2: Symlinked outbox must refuse writing outside managed parent.
    (drop_b / "outbox").rmdir()
    (drop_b / "outbox").symlink_to(outside)
    assert write_dropbox_response(drop_b, parent_b, "req1", b"{}") is False
    assert not (outside / "req1.json").exists()
    assert claim_dropbox_requests(drop_b, parent_b, max_bytes=1024) == []
    assert secret_file.read_text(encoding="utf-8") == "untouched"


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
                    "token": env1[ENV_TOKEN],
                    "payload": {"action": "ask", "question": "wait?", "timeout_seconds": 30},
                }
            ),
            encoding="utf-8",
        )
        (drop2 / "inbox" / "ms1.json").write_text(
            json.dumps(
                {
                    "invocation_id": "inv-a2",
                    "token": env2[ENV_TOKEN],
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
                env2[ENV_TOKEN],
                {"action": "milestone", "phase": f"p{idx}", "summary": "s"},
            )
        with pytest.raises(SidecarError) as exc_ms:
            await sidecar.dispatch_action(
                "inv-a2", env2[ENV_TOKEN], {"action": "milestone", "phase": "over", "summary": "s"}
            )
        assert exc_ms.value.code == "quota_exceeded"

        # V11: Pending ask concurrency quota (3) enforced.
        for idx in range(MAX_PENDING_ASKS_PER_INVOCATION):
            await sidecar.dispatch_action(
                "inv-a2",
                env2[ENV_TOKEN],
                {"action": "ask", "question": f"q{idx}", "wait_reply": False},
            )
        with pytest.raises(SidecarError) as exc_ask:
            await sidecar.dispatch_action(
                "inv-a2",
                env2[ENV_TOKEN],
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
        "tok = os.environ.get('AGENTNAVE_WORKER_TOKEN', '')\n"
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
        token = env[ENV_TOKEN]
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
async def test_m5_bind_conversation_updates_workspace_after_handover(tmp_path: Path) -> None:
    """M5: bind_conversation updates workspace_id to the actual ws_new allocated after handover."""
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
            "inv-m5", env[ENV_TOKEN], {"action": "note", "body": "bound to ws-new"}
        )
        assert res["ok"] is True
        assert len(db.list_notes(workspace_id="ws-new")) == 1
        assert db.list_notes(workspace_id="ws-old") == []
    finally:
        await sidecar.close()
