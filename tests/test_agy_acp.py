"""Exercise agy ACP dispatch with a fake executable and the real service supervisor."""

from __future__ import annotations

import asyncio
import io
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentnave import provider_health
from agentnave.adapters.antigravity import AntigravityAdapter
from agentnave.agy_acp.native import NativeTurn, Steps
from agentnave.agy_acp.protocol import current_model
from agentnave.core import InvocationManager
from agentnave.models import InvocationError, InvocationRequest, InvocationResult, InvocationStatus
from agentnave.native_prompts import NativePrompt
from agentnave.usage_probe import run_usage_query


@pytest.fixture
def acp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_agy: str) -> Path:
    program = tmp_path / ("agy.py" if os.name == "nt" else "agy")
    program.write_text(f"#!{sys.executable}\n" + fake_agy, encoding="utf-8")
    program.chmod(0o755)
    executable = program
    if os.name == "nt":
        executable = tmp_path / "agy.cmd"
        executable.write_text(f'@"{sys.executable}" "{program}" %*\r\n', encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("GEMINI_HOME", raising=False)

    def resolve(_adapter: AntigravityAdapter) -> str:
        return str(executable)

    monkeypatch.setattr(AntigravityAdapter, "executable_path", resolve)
    return home / ".gemini" / "antigravity-cli"


@pytest.fixture
def full_options() -> dict[str, str | bool]:
    return {"model": "gemini-example-low", "dangerously_skip_permissions": True}


async def finished(manager: InvocationManager, invocation: str) -> InvocationResult:
    result = await manager.wait(invocation, 8)
    assert result is not None
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "status", "detail"),
    [
        ("old", InvocationStatus.FAILED, "requires agy 1.5.1"),
        ("auth-stdout", InvocationStatus.BLOCKED, "login required"),
        ("auth-error", InvocationStatus.BLOCKED, "login required"),
        ("no-reply", InvocationStatus.FAILED, "without a reply"),
    ],
)
async def test_version_and_auth_errors(
    acp: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: str,
    status: InvocationStatus,
    detail: str,
) -> None:
    monkeypatch.setenv("FAKE_AGY_CASE", case)
    manager = InvocationManager()
    try:
        result = await finished(
            manager, manager.start(InvocationRequest("antigravity", "go", tmp_path))
        )
        assert result.status is status and result.error and detail in result.error.message
        assert "(private)" not in result.error.message
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_cold_resume_sets_slug_effort_and_mode(acp: Path, tmp_path: Path) -> None:
    manager = InvocationManager()
    try:
        req = InvocationRequest(
            "antigravity",
            "go",
            tmp_path,
            session_id="agy-1",
            provider_options={"model": "gemini-example-low", "effort": "high", "mode": "auto"},
        )
        result = await finished(manager, manager.start(req))
        assert result.status is InvocationStatus.SUCCEEDED and result.session_id == "agy-1"
        assert json.loads(result.output)["options"] == {
            "model": "gemini-example",
            "thought_level": "high",
            "mode": "auto",
        }
        assert result.reported_model == "gemini-example-high"
        assert "do not replay" not in result.output
        for options in ({"model": "unknown"}, {"mode": "unknown"}):
            bad = await finished(
                manager,
                manager.start(
                    InvocationRequest(
                        "antigravity",
                        "go",
                        tmp_path,
                        provider_options=options,
                    )
                ),
            )
            assert bad.status is InvocationStatus.FAILED and bad.session_id == "agy-1"
            assert bad.error and "Available:" in bad.error.message
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_permission_interaction_and_form_are_answered(
    acp: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_CASE", "permissions")
    manager = InvocationManager()
    try:
        invocation = manager.start(InvocationRequest("antigravity", "go", tmp_path))
        permission = await manager.wait_for_update(invocation, 5)
        assert isinstance(permission, NativePrompt) and permission.kind == "permission"
        assert "safe-fake-secret" not in permission.tool_input
        await manager.answer_prompt(invocation, permission.prompt_id, decision="allow")
        choice = await manager.wait_for_update(invocation, 5)
        assert isinstance(choice, NativePrompt) and choice.kind == "question"
        assert choice.questions[0]["options"] == [{"value": "2", "label": "Blue"}]
        await manager.answer_prompt(invocation, choice.prompt_id, answers={"Pick one": "Blue"})
        form = await manager.wait_for_update(invocation, 5)
        assert isinstance(form, NativePrompt) and form.kind == "question"
        assert [item["question"] for item in form.questions] == ["Pick color", "Pick several"]
        await manager.answer_prompt(
            invocation,
            form.prompt_id,
            answers={
                "Pick color": "Blue",
                "Pick several": '["r", "b", "custom"]',
            },
        )
        deny = await manager.wait_for_update(invocation, 5)
        assert isinstance(deny, NativePrompt) and deny.kind == "permission"
        await manager.answer_prompt(invocation, deny.prompt_id, decision="deny")
        result = await finished(manager, invocation)
        assert result.status is InvocationStatus.SUCCEEDED
        assert json.loads(result.output) == [
            {"outcome": {"outcome": "selected", "optionId": "once"}},
            {"outcome": {"outcome": "selected", "optionId": "2"}},
            {"action": "accept", "content": {"q2": "2", "q10": ["r", "b"], "q10_other": "custom"}},
            {"outcome": {"outcome": "cancelled"}},
        ]
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["background-before", "background-post", "background-wake"])
@pytest.mark.parametrize("cancel", [False, True])
async def test_background_wait_can_finish_or_deliver_existing_reply(
    acp: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    cancel: bool,
) -> None:
    monkeypatch.setenv("FAKE_AGY_CASE", case)
    manager = InvocationManager()
    manager.background_wait_reminder_seconds = 0.05
    try:
        invocation = manager.start(InvocationRequest("antigravity", "go", tmp_path))
        reminder = await manager.wait_for_update(invocation, 4)
        assert isinstance(reminder, InvocationError) and reminder.code == "background_tasks_pending"
        if cancel:
            result = await asyncio.wait_for(manager.cancel(invocation), 5)
            assert result.output == "already written" and result.warnings
        else:
            result = await finished(manager, invocation)
            assert result.output == "woke up"
        assert result.status is InvocationStatus.SUCCEEDED
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_silent_sqlite_quota_failure_and_usage(
    acp: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_CASE", "sqlite-error")
    db = acp / "conversations" / "agy-1.db"
    db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(db)) as connection:
        connection.execute("CREATE TABLE steps(idx INTEGER PRIMARY KEY, step_type, step_payload)")
        connection.commit()
    manager = InvocationManager()
    manager.health_root = tmp_path / "data"
    now = datetime.now(UTC)
    try:
        result = await finished(
            manager, manager.start(InvocationRequest("antigravity", "go", tmp_path))
        )
        assert result.status is InvocationStatus.BLOCKED and result.error
        assert (
            "quota exhausted" in result.error.message
            and "quotaResetDelay:12m" in result.error.message
        )
        assert result.output == "upstream failure shown as text"
        health = provider_health.active(manager.health_root)["antigravity", None, None]
        assert "reset" in health
        reset = datetime.fromisoformat(health["reset"])
        assert now + timedelta(minutes=12) <= reset <= datetime.now(UTC) + timedelta(minutes=12)
        query = AntigravityAdapter().usage_query("gemini-example-low")
        assert query is not None
        assert await run_usage_query(query, datetime.now(UTC)) == datetime(
            2099, 1, 1, 0, 0, 3, tzinfo=UTC
        )
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["settings", "rollout", "isolated"])
async def test_warm_process_reuses_then_invalidates(
    acp: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    full_options: dict[str, str | bool],
    change: str,
) -> None:
    marker = tmp_path / "pids"
    monkeypatch.setenv("FAKE_AGY_TRACE", str(marker))
    manager = InvocationManager()
    opts = full_options
    try:

        def start(sid: str | None = None, *, isolated: bool = False) -> str:
            return manager.start(
                InvocationRequest(
                    "antigravity", "go", tmp_path, session_id=sid, provider_options=opts
                ),
                isolated=isolated,
            )

        a = await finished(manager, start())
        assert a.status is InvocationStatus.SUCCEEDED and a.session_id == "agy-1"
        b = await finished(manager, start(a.session_id))
        assert b.status is InvocationStatus.SUCCEEDED, b
        assert json.loads(b.output)["turn"] == 2
        assert len(marker.read_text().splitlines()) == 1
        if change == "settings":
            acp.mkdir(parents=True)
            (acp / "settings.json").write_text("{}")
        elif change == "rollout":
            (acp / "conversations").mkdir(parents=True)
            (acp / "conversations" / "agy-1.db-wal").write_bytes(b"new")
        c = await finished(manager, start(a.session_id, isolated=change == "isolated"))
        assert c.status is InvocationStatus.SUCCEEDED and json.loads(c.output)["turn"] == 1
        assert len(marker.read_text().splitlines()) == 2
    finally:
        await manager.shutdown()


def test_native_records_identify_this_turns_children_wakes_and_model(acp: Path) -> None:
    def write(sid: str, relative: str, value: object) -> None:
        path = acp / "brain" / sid / ".system_generated" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value) + "\n", encoding="utf-8")

    write("agy-1", "logs/transcript.jsonl", {"type": "PLANNER_RESPONSE", "model": "stale"})
    native = NativeTurn.before("agy-1")
    assert not native.model()
    write("agy-1", "subagents/child.json", {"conversationId": "child"})
    write(
        "child",
        "messages/launch.json",
        {
            "sender": "agy-1",
            "sourceMetadata": {
                "tool": {
                    "conversationId": "agy-1",
                    "toolCall": {
                        "name": "invoke_subagent",
                        "id": "current-call",
                    },
                }
            },
        },
    )
    assert native.background({"other-call"}) == (set(), False)
    assert native.background({"current-call"}) == ({"current-call"}, False)
    write("agy-1", "messages/reply.json", {"sender": "child", "priority": "MESSAGE_PRIORITY_HIGH"})
    assert native.background({"current-call"}) == (set(), True)
    write("agy-1", "messages/read.json", {"reply": True})
    with native.transcript.open("a", encoding="utf-8") as transcript:
        transcript.write('{"type":"USER_INPUT"}\n')
        transcript.write('{"type":"PLANNER_RESPONSE","model":"actual"}\n')
    assert native.background({"current-call"}) == (set(), False)
    assert native.model() == "actual"


def test_native_error_baseline_rejects_replaced_database(tmp_path: Path) -> None:
    def create(path: Path, error: str) -> None:
        with closing(sqlite3.connect(path)) as database:
            database.execute("CREATE TABLE steps(idx INTEGER PRIMARY KEY, step_type, step_payload)")
            database.execute("INSERT INTO steps VALUES (2, 17, ?)", (error,))
            database.commit()

    path = tmp_path / "conversation.db"
    create(path, "old error")
    steps = Steps.before(path)
    assert steps is not None and steps.last_error() is None
    substitute = tmp_path / "substitute.db"
    create(substitute, "unrelated error")
    substitute.replace(path)
    assert steps.last_error() is None


@pytest.mark.asyncio
async def test_resume_auth_error_is_blocked(
    acp: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("FAKE_AGY_CASE", "auth-32000")
    manager = InvocationManager()
    try:
        result = await finished(
            manager,
            manager.start(InvocationRequest("antigravity", "go", tmp_path, session_id="agy-1")),
        )
        assert result.status is InvocationStatus.BLOCKED
        assert result.error and "login required" in result.error.message
    finally:
        await manager.shutdown()


def test_current_model_keeps_unleveled_slug_when_listed() -> None:
    session = {
        "models": {
            "currentModelId": "gemini-4-neon-high",
            "availableModels": [
                {"modelId": "gemini-pro-orchestrator-neon"},
                {"modelId": "gemini-4-hydrogen-low"},
            ],
        },
        "configOptions": [
            {"id": "model", "category": "model", "currentValue": "gemini-pro-orchestrator-neon"},
            {"id": "thought_level", "category": "thought_level", "currentValue": "high"},
        ],
    }
    assert current_model(session) == "gemini-pro-orchestrator-neon"
    session["configOptions"] = [
        {"id": "model", "category": "model", "currentValue": "gemini-4-hydrogen"},
        {"id": "thought_level", "category": "thought_level", "currentValue": "low"},
    ]
    assert current_model(session) == "gemini-4-hydrogen-low"


@pytest.mark.asyncio
async def test_cancelled_stop_reason_maps_to_cancelled_status(
    acp: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("FAKE_AGY_CASE", "cancelled")
    manager = InvocationManager()
    try:
        result = await finished(
            manager, manager.start(InvocationRequest("antigravity", "go", tmp_path))
        )
        assert result.status is InvocationStatus.CANCELLED
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_delayed_post_end_turn_wakeup_is_not_truncated(
    acp: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    full_options: dict[str, str | bool],
) -> None:
    monkeypatch.setenv("FAKE_AGY_CASE", "background-delayed-wake")
    manager = InvocationManager()
    try:
        result = await finished(
            manager,
            manager.start(
                InvocationRequest("antigravity", "go", tmp_path, provider_options=full_options)
            ),
        )
        assert result.status is InvocationStatus.SUCCEEDED
        assert result.output == "woke up"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_stderr_secret_is_masked_in_error_details(
    acp: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("FAKE_AGY_CASE", "stderr-secret")
    manager = InvocationManager()
    try:
        result = await finished(
            manager, manager.start(InvocationRequest("antigravity", "go", tmp_path))
        )
        assert result.status is InvocationStatus.BLOCKED
        assert result.error and result.error.details
        assert "fake-secret-token-123456" not in result.error.details
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_idle_stray_text_does_not_contaminate_next_warm_turn(
    acp: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    full_options: dict[str, str | bool],
) -> None:
    monkeypatch.setenv("FAKE_AGY_CASE", "idle-leak")
    manager = InvocationManager()
    try:
        first = await finished(
            manager,
            manager.start(
                InvocationRequest("antigravity", "first", tmp_path, provider_options=full_options)
            ),
        )
        assert first.status is InvocationStatus.SUCCEEDED and first.output == "turn-1-reply"
        await asyncio.sleep(0.45)
        second = await finished(
            manager,
            manager.start(
                InvocationRequest(
                    "antigravity",
                    "second",
                    tmp_path,
                    session_id=first.session_id,
                    provider_options=full_options,
                )
            ),
        )
        assert second.output == "resumed-clean"
        assert second.status is InvocationStatus.SUCCEEDED
    finally:
        await manager.shutdown()


def test_drain_agy_discards_stale_frames_while_keeping_stdin() -> None:
    import queue

    from agentnave.agy_acp.connection import Connection, Frame

    conn = object.__new__(Connection)
    conn.inbox = queue.Queue()
    stale: Frame = (
        "agy",
        {
            "method": "session/update",
            "params": {
                "sessionId": "agy-1",
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "stale"},
                },
            },
        },
    )
    stdin_msg: Frame = ("stdin", {"type": "agentnave_answer", "prompt_id": "p1"})
    conn.inbox.put(stale)
    conn.inbox.put(stdin_msg)
    seen: list[object] = []
    conn.drain_agy(seen.append)
    assert len(seen) == 1
    assert conn.inbox.get_nowait() == stdin_msg
    assert conn.inbox.empty()


@pytest.mark.asyncio
async def test_request_burst_does_not_deadlock_connection(
    acp: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("FAKE_AGY_CASE", "request-burst")
    manager = InvocationManager()
    try:
        result = await finished(
            manager, manager.start(InvocationRequest("antigravity", "go", tmp_path))
        )
        assert result.status is InvocationStatus.SUCCEEDED and result.output == "burst-ok"
    finally:
        await manager.shutdown()


def test_preexisting_unread_inbox_message_does_not_trigger_wake(acp: Path) -> None:
    inbox = acp / "brain" / "agy-old" / ".system_generated" / "messages"
    inbox.mkdir(parents=True)
    (inbox / "old.json").write_text(
        json.dumps({"priority": "MESSAGE_PRIORITY_HIGH"}), encoding="utf-8"
    )
    native = NativeTurn.before("agy-old")
    assert native.background(set()) == (set(), False)
    (inbox / "new.json").write_text(
        json.dumps({"priority": "MESSAGE_PRIORITY_HIGH"}), encoding="utf-8"
    )
    assert native.background(set()) == (set(), True)


def test_steps_before_skips_wal_without_shm_without_creating_shm(tmp_path: Path) -> None:
    db_path = tmp_path / "conv.db"
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE steps(idx INTEGER PRIMARY KEY, step_type, step_payload)")
        db.execute("INSERT INTO steps VALUES (1, 15, 'ok')")
        db.commit()
    wal = tmp_path / "conv.db-wal"
    shm = tmp_path / "conv.db-shm"
    wal.write_bytes(b"fake-wal-present")
    shm.unlink(missing_ok=True)
    assert not shm.exists()
    assert Steps.before(db_path) is None
    assert not shm.exists()


def test_steps_before_reads_closed_wal_db_without_creating_sidecars(tmp_path: Path) -> None:
    db_path = tmp_path / "closed-wal.db"
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE steps(idx INTEGER PRIMARY KEY, step_type, step_payload)")
        db.execute("INSERT INTO steps VALUES (3, 15, 'ok')")
        db.commit()
    wal = tmp_path / "closed-wal.db-wal"
    shm = tmp_path / "closed-wal.db-shm"
    assert not wal.exists() and not shm.exists()
    steps = Steps.before(db_path)
    assert steps is not None and steps.index == 3
    assert not wal.exists() and not shm.exists()


def test_steps_before_skips_hot_rollback_journal(tmp_path: Path) -> None:
    import shutil

    live = tmp_path / "live.db"
    crashed = tmp_path / "crashed.db"
    with closing(sqlite3.connect(live)) as db:
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("CREATE TABLE steps(idx INTEGER PRIMARY KEY, step_type, step_payload)")
        db.execute("INSERT INTO steps VALUES (1, 15, 'committed')")
        db.commit()
        db.execute("PRAGMA cache_size=1")
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO steps VALUES (9, 15, ?)", ("x" * 20000,))
        shutil.copy2(live, crashed)
        shutil.copy2(tmp_path / "live.db-journal", tmp_path / "crashed.db-journal")
        db.rollback()
    assert (tmp_path / "crashed.db-journal").exists()
    assert Steps.before(crashed) is None


def test_native_inbox_wake_settles_without_usage_update(
    acp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import queue

    from agentnave import agy_acp
    from agentnave.agy_acp.background import SPONTANEOUS_REPLY_SILENCE_SECONDS
    from agentnave.agy_acp.connection import Connection, Frame

    conn = object.__new__(Connection)
    conn.inbox = queue.Queue()
    conn.counter = 0
    now = 100.0
    inbox_dir = acp / "brain" / "agy-wake" / ".system_generated" / "messages"
    inbox_dir.mkdir(parents=True)
    msg_file = inbox_dir / "m1.json"

    events: list[dict[str, object]] = []
    monkeypatch.setattr(agy_acp, "emit", events.append)
    monkeypatch.setattr(agy_acp.time, "monotonic", lambda: now)

    frames: list[Frame | None] = [
        ("agy", {"id": 1, "result": {"stopReason": "end_turn"}}),
        None,  # unread high-priority message noticed -> queued_reply = True
        (
            "agy",
            {
                "method": "session/update",
                "params": {
                    "sessionId": "agy-wake",
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": "wake-done"},
                    },
                },
            },
        ),
    ]
    step = 0

    def fake_request(_self: Connection, _method: str, _params: dict[str, object]) -> int:
        return 1

    def fake_frame(
        _self: Connection, _timeout: float = 0.2
    ) -> tuple[str, dict[str, object]] | None:
        nonlocal now, step
        step += 1
        if step == 1:
            msg_file.write_text(json.dumps({"priority": "MESSAGE_PRIORITY_HIGH"}), encoding="utf-8")
        elif step == 3:
            (inbox_dir / "read.json").write_text(json.dumps({"m1": True}), encoding="utf-8")
        if step <= len(frames):
            now += 0.3
            item = frames[step - 1]
            if item is None:
                return None
            return item[0], item[1]  # type: ignore[return-value]
        now += SPONTANEOUS_REPLY_SILENCE_SECONDS + 1.0
        assert step < 10, "turn stalled waiting on queued_reply"
        return None

    monkeypatch.setattr(Connection, "request", fake_request)
    monkeypatch.setattr(Connection, "frame", fake_frame)
    turn = agy_acp.Turn("agy-wake", conn, NativeTurn.before("agy-wake"), "gemini")
    result = agy_acp.run_turn(turn, "go")
    assert result["result"]["status"] == "SUCCESS"
    assert result["result"]["response"] == "wake-done"


def test_connection_fails_when_child_closes_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess
    from typing import Any

    from agentnave.agy_acp import connection as agy_connection

    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b"")))
    if os.name == "nt":
        real_popen = subprocess.Popen

        class _BrokenStdin:
            def write(self, _data: bytes) -> int:
                raise BrokenPipeError("pipe closed")

            def flush(self) -> None:
                pass

            def close(self) -> None:
                pass

        def fake_popen(*args: Any, **kwargs: Any) -> Any:
            proc: Any = real_popen(*args, **kwargs)
            if proc.stdin is not None:
                proc.stdin.close()
            proc.stdin = _BrokenStdin()
            return proc

        monkeypatch.setattr(agy_connection.subprocess, "Popen", fake_popen)
        script = "import json, time; print(json.dumps({'ready': True}), flush=True); time.sleep(5)"
    else:
        script = (
            "import json, os, time; "
            "os.close(0); "
            "print(json.dumps({'ready': True}), flush=True); "
            "time.sleep(5)"
        )
    conn = agy_connection.Connection([sys.executable, "-c", script], str(tmp_path))
    try:
        ready = conn.frame(timeout=3.0)
        while ready is not None and ready[0] == "stdin":
            ready = conn.frame(timeout=3.0)
        assert ready == ("agy", {"ready": True})
        conn.send(id=1, method="ping", params={})
        with pytest.raises(RuntimeError, match="Antigravity ACP stdin failed"):
            while conn.frame(timeout=3.0) is not None:
                pass
        with pytest.raises(RuntimeError, match="Antigravity ACP stdin failed"):
            conn.send(id=2, method="ping", params={})
    finally:
        conn.process.kill()
        conn.close()


def test_warm_pool_signature_tracks_env_and_gemini_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exe = tmp_path / "agy"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")

    def resolve(_self: AntigravityAdapter) -> str:
        return str(exe)

    monkeypatch.setattr(AntigravityAdapter, "executable_path", resolve)
    prepared = AntigravityAdapter().prepare(
        InvocationRequest(
            "antigravity", "go", tmp_path, provider_options={"dangerously_skip_permissions": True}
        )
    )
    assert prepared.launch_inputs is not None and prepared.session_state is not None
    home = tmp_path / "h1"
    base_env = {"HOME": str(home), "HTTPS_PROXY": "http://proxy-a:8080"}
    same_env = dict(base_env)
    proxy_env = {**base_env, "HTTPS_PROXY": "http://proxy-b:8080"}
    mixed_a = {"HOME": str(home), "HTTPS_PROXY": "http://a:8080", "https_proxy": "http://b:8080"}
    mixed_b = {"HOME": str(home), "HTTPS_PROXY": "http://b:8080", "https_proxy": "http://a:8080"}
    gemini_home = tmp_path / "custom-gemini"
    custom_env = {**base_env, "GEMINI_HOME": str(gemini_home)}

    assert prepared.launch_inputs(base_env) == prepared.launch_inputs(same_env)
    assert prepared.launch_inputs(base_env) != prepared.launch_inputs(proxy_env)
    assert prepared.launch_inputs(mixed_a) != prepared.launch_inputs(mixed_b)
    assert prepared.launch_inputs(base_env) != prepared.launch_inputs(custom_env)

    mcp_config = home / ".gemini" / "config" / "mcp_config.json"
    before_mcp = prepared.launch_inputs(base_env)
    mcp_config.parent.mkdir(parents=True)
    mcp_config.write_text("{}", encoding="utf-8")
    assert prepared.launch_inputs(base_env) != before_mcp

    conv = gemini_home / "antigravity-cli" / "conversations"
    conv.mkdir(parents=True)
    before = prepared.session_state(custom_env, "agy-9")
    (conv / "agy-9.db").write_bytes(b"v1")
    after = prepared.session_state(custom_env, "agy-9")
    assert before != after


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="agy bot HOME is supported on POSIX")
async def test_bot_reads_native_turn_from_its_home(
    acp: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    full_options: dict[str, str | bool],
) -> None:
    bot = tmp_path / "bot-home"
    database = bot / ".gemini/antigravity-cli/conversations/agy-1.db"
    database.parent.mkdir(parents=True)
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE steps(idx INTEGER PRIMARY KEY, step_type, step_payload)")
        connection.commit()
    monkeypatch.setenv("FAKE_AGY_CASE", "sqlite-error")
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GEMINI_HOME", str(tmp_path / "legacy-profile"))
    (tmp_path / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "bot-agy",
                        "provider": "antigravity",
                        "label": "Bot",
                        "dir": str(bot),
                        "managed": True,
                        "kind": "bot",
                    }
                ],
            }
        )
    )
    manager = InvocationManager()
    try:
        request = InvocationRequest(
            "antigravity",
            "go",
            tmp_path,
            provider_options=full_options,
            account="bot-agy",
            allow_bot_account=True,
        )
        first = await finished(manager, manager.start(request))
        assert first.status is InvocationStatus.BLOCKED and first.error
        assert "quotaResetDelay:12m" in first.error.message
        assert first.session_id == "agy-1"
        assert not acp.exists()
        assert os.environ["HOME"] == str(acp.parent.parent)
    finally:
        await manager.shutdown()
