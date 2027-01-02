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
from fake_cli import fake_cli_launcher, write_fake_cli

from agentnave import provider_health
from agentnave.adapters.antigravity import AntigravityAdapter
from agentnave.agy_acp.native import NativeTurn, Steps
from agentnave.agy_acp.protocol import current_model, current_model_effort
from agentnave.core import InvocationManager
from agentnave.models import InvocationError, InvocationRequest, InvocationResult, InvocationStatus
from agentnave.native_prompts import NativePrompt
from agentnave.timeline import Update
from agentnave.usage_probe import run_usage_query


@pytest.fixture
def acp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_agy: str) -> Path:
    executable = fake_cli_launcher(write_fake_cli(tmp_path, "agy", fake_agy))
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
            if "model" in options:
                assert (
                    "model 'unknown' is unavailable. Available: gemini-example-low"
                    in bad.error.message
                )
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_long_permission_input_is_marked_as_cut(
    acp: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_agy: str
) -> None:
    raw = '{"token": "safe-fake-secret"}'
    assert raw in fake_agy
    long = '{"token": "safe-fake-secret", "command": "x" * 300000}'
    write_fake_cli(tmp_path, "agy", fake_agy.replace(raw, long))
    monkeypatch.setenv("FAKE_AGY_CASE", "permissions")
    manager = InvocationManager()
    try:
        invocation = manager.start(InvocationRequest("antigravity", "go", tmp_path))
        permission = await manager.wait_for_update(invocation, 5)
        assert isinstance(permission, NativePrompt)
        cut = permission.payload().get("tool_input_truncated")
        whole = len('{"token": "****", "command": ""}') + 300000
        assert cut and cut["shown_chars"] == len(permission.tool_input) == 4000
        assert cut["total_chars"] == whole and "unavailable" in cut.get("note", "")
        assert len(permission.full_input) == 200_000
        assert "safe-fake-secret" not in permission.full_input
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
        observations: list[Update] = []
        manager.observe_timeline(invocation, lambda update, _: observations.append(update))
        permission = await manager.wait_for_update(invocation, 5)
        assert isinstance(permission, NativePrompt) and permission.kind == "permission"
        assert "safe-fake-secret" not in permission.tool_input
        assert any(u.data.get("phase") == "waiting_answer" for u in observations)
        assert "safe-fake-secret" not in repr(observations)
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
@pytest.mark.skipif(os.name == "nt", reason="agy clean-account HOME is supported on POSIX")
async def test_clean_account_reads_native_turn_from_its_home(
    acp: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    full_options: dict[str, str | bool],
) -> None:
    clean = tmp_path / "clean-home"
    database = clean / ".gemini/antigravity-cli/conversations/agy-1.db"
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
                        "id": "clean-agy",
                        "provider": "antigravity",
                        "label": "Clean",
                        "dir": str(clean),
                        "managed": True,
                        "kind": "clean",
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
            account="clean-agy",
        )
        first = await finished(manager, manager.start(request))
        assert first.status is InvocationStatus.BLOCKED and first.error
        assert "quotaResetDelay:12m" in first.error.message
        assert first.session_id == "agy-1"
        assert not acp.exists()
        assert os.environ["HOME"] == str(acp.parent.parent)
    finally:
        await manager.shutdown()


_FAKE_STEER_AGY = r"""
import json, os, queue, sys, threading, time

case = os.environ.get("FAKE_AGY_STEER_CASE", "double")
sid = "agy-steer-1"
inbox = queue.Queue()
values = {"model": "gemini-example", "thought_level": "low", "mode": "default"}

def reader():
    for raw in sys.stdin:
        if raw.strip():
            inbox.put(json.loads(raw))
    inbox.put(None)

threading.Thread(target=reader, daemon=True).start()

def send(**body):
    print(json.dumps({"jsonrpc": "2.0", **body}), flush=True)

def update(_update_kind, **body):
    send(method="session/update", params={"sessionId": sid, "update": {"sessionUpdate": _update_kind, **body}})

def text(value):
    update("agent_message_chunk", content={"type": "text", "text": value})

def config():
    return [
        {"id": "model", "category": "model", "currentValue": values["model"],
         "options": [{"value": "gemini-example"}]},
        {"id": "thought_level", "currentValue": values["thought_level"],
         "options": [{"value": "low"}]},
        {"id": "mode", "category": "mode", "currentValue": values["mode"],
         "options": [{"value": "default"}]},
    ]

def prompt_text(params):
    return "".join(block.get("text", "") for block in params.get("prompt", []))

turn = 0
while (req := inbox.get()) is not None:
    method, rid, params = req.get("method"), req.get("id"), req.get("params", {})
    if method == "initialize":
        send(id=rid, result={"protocolVersion": 1, "agentInfo": {"version": "1.5.26"}})
    elif method in ("session/new", "session/resume"):
        send(id=rid, result={"sessionId": sid, "configOptions": config(),
             "models": {"availableModels": [{"modelId": "gemini-example-low"}]}})
    elif method == "session/set_config_option":
        key, val = params["configId"], params["value"]
        if key == "model" and val.endswith("-low"):
            values.update(model=val.removesuffix("-low"), thought_level="low")
        else:
            values[key] = val
        send(id=rid, result={"configOptions": config()})
    elif method == "session/prompt":
        turn += 1
        body = prompt_text(params)
        if case == "double":
            update("tool_call", toolCallId="cmd-1", kind="execute", title="run_command",
                   status="in_progress", rawInput={"IsDaemon": False})
            steer1 = inbox.get(timeout=5)
            assert steer1["method"] == "session/prompt"
            send(id=rid, result={"stopReason": "end_turn"})
            steer2 = inbox.get(timeout=5)
            assert steer2["method"] == "session/prompt"
            send(id=steer1["id"], result={"stopReason": "end_turn"})
            update("tool_call_update", toolCallId="cmd-1", status="completed")
            text("FINAL:" + prompt_text(steer2["params"]))
            update("usage_update")
            send(id=steer2["id"], result={"stopReason": "end_turn"})
        elif case == "mid-reply":
            text("first answer part 1")
            steer = inbox.get(timeout=5)
            assert steer["method"] == "session/prompt"
            send(id=rid, result={"stopReason": "end_turn"})
            text(" part 2")
            update("usage_update")
            text("steered:" + prompt_text(steer["params"]))
            update("usage_update")
            send(id=steer["id"], result={"stopReason": "end_turn"})
        elif case == "permission-then-steer":
            send(id="perm-1", method="session/request_permission", params={
                "sessionId": sid,
                "toolCall": {"toolCallId": "tool-1", "kind": "execute", "rawInput": {"cmd": "echo"}},
                "options": [{"kind": "allow_once", "optionId": "once"}],
            })
            answer = inbox.get(timeout=5)
            assert answer["id"] == "perm-1"
            update("tool_call", toolCallId="tool-1", kind="execute", title="run_command",
                   status="in_progress", rawInput={"IsDaemon": False})
            steer = inbox.get(timeout=5)
            assert steer["method"] == "session/prompt"
            send(id=rid, result={"stopReason": "end_turn"})
            update("tool_call_update", toolCallId="tool-1", status="completed")
            text("AFTER_PERM:" + prompt_text(steer["params"]))
            update("usage_update")
            send(id=steer["id"], result={"stopReason": "end_turn"})
        elif case == "background-wait":
            update("tool_call", toolCallId="bg-1", kind="execute", title="run_command",
                   status="in_progress", rawInput={"IsDaemon": False})
            text("waiting-bg")
            update("usage_update")
            send(id=rid, result={"stopReason": "end_turn"})
            steer = inbox.get(timeout=5)
            assert steer["method"] == "session/prompt"
            update("tool_call_update", toolCallId="bg-1", status="completed")
            text("BG_STEER:" + prompt_text(steer["params"]))
            update("usage_update")
            send(id=steer["id"], result={"stopReason": "end_turn"})
        elif case == "warm-turns":
            if turn == 1:
                text(json.dumps({"pid": os.getpid(), "turn": 1, "body": body}))
                update("usage_update")
                send(id=rid, result={"stopReason": "end_turn"})
            else:
                update("tool_call", toolCallId="t2", kind="execute", title="run_command",
                       status="in_progress", rawInput={"IsDaemon": False})
                steer = inbox.get(timeout=5)
                assert steer["method"] == "session/prompt"
                send(id=rid, result={"stopReason": "end_turn"})
                update("tool_call_update", toolCallId="t2", status="completed")
                text(json.dumps({"pid": os.getpid(), "turn": 2, "steered": prompt_text(steer["params"])}))
                update("usage_update")
                send(id=steer["id"], result={"stopReason": "end_turn"})
    else:
        send(id=rid, error={"code": -32601, "message": "Method not found"})
"""


def _install_fake_steer_agy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    executable = fake_cli_launcher(write_fake_cli(tmp_path, "agy", _FAKE_STEER_AGY))
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("GEMINI_HOME", raising=False)

    def resolve(_self: AntigravityAdapter) -> str:
        return str(executable)

    monkeypatch.setattr(AntigravityAdapter, "executable_path", resolve)


@pytest.mark.asyncio
async def test_live_steer_handoff_and_rapid_double_steer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_steer_agy(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_AGY_STEER_CASE", "double")
    manager = InvocationManager()
    try:
        inv = manager.start(InvocationRequest("antigravity", "initial", tmp_path))
        assert manager.supports_steer(inv) is True
        async with asyncio.timeout(5):
            while manager.snapshot(inv).last_activity is None:
                await asyncio.sleep(0.02)
        ack1 = await manager.steer(inv, "steer one")
        assert ack1["delivery_status"] == "delivered_to_runtime"
        assert isinstance(ack1.get("provider_ref"), str) and ack1["provider_ref"]
        ack2 = await manager.steer(inv, "steer two")
        assert ack2["delivery_status"] == "delivered_to_runtime"
        assert ack2["provider_ref"] != ack1["provider_ref"]
        result = await finished(manager, inv)
        assert result.status is InvocationStatus.SUCCEEDED
        assert result.output == "FINAL:steer two"
        assert manager.restart_safe() is True
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_live_steer_mid_reply_preserves_usage_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_steer_agy(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_AGY_STEER_CASE", "mid-reply")
    manager = InvocationManager()
    try:
        inv = manager.start(InvocationRequest("antigravity", "initial", tmp_path))
        async with asyncio.timeout(5):
            while manager.snapshot(inv).last_activity is None:
                await asyncio.sleep(0.02)
        ack = await manager.steer(inv, "pivot now")
        assert ack["delivery_status"] == "delivered_to_runtime"
        result = await finished(manager, inv)
        assert result.status is InvocationStatus.SUCCEEDED
        assert result.output == "steered:pivot now"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_live_steer_blocked_by_pending_permission_prompt_and_allowed_after_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.core import SteerBlockedByPromptError

    _install_fake_steer_agy(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_AGY_STEER_CASE", "permission-then-steer")
    manager = InvocationManager()
    try:
        inv = manager.start(InvocationRequest("antigravity", "initial", tmp_path))
        prompt = await manager.wait_for_update(inv, 5)
        assert isinstance(prompt, NativePrompt) and prompt.kind == "permission"
        with pytest.raises(SteerBlockedByPromptError):
            await manager.steer(inv, "should be blocked")
        await manager.answer_prompt(inv, prompt.prompt_id, decision="allow")
        async with asyncio.timeout(5):
            while manager.snapshot(inv).last_activity is None:
                await asyncio.sleep(0.02)
        ack = await manager.steer(inv, "now steer")
        assert ack["delivery_status"] == "delivered_to_runtime"
        result = await finished(manager, inv)
        assert result.status is InvocationStatus.SUCCEEDED
        assert result.output == "AFTER_PERM:now steer"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_live_steer_during_background_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_steer_agy(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_AGY_STEER_CASE", "background-wait")
    manager = InvocationManager()
    manager.background_wait_reminder_seconds = 0.05
    try:
        inv = manager.start(InvocationRequest("antigravity", "initial", tmp_path))
        reminder = await manager.wait_for_update(inv, 4)
        assert isinstance(reminder, InvocationError) and reminder.code == "background_tasks_pending"
        ack = await manager.steer(inv, "continue with bg")
        assert ack["delivery_status"] == "delivered_to_runtime"
        result = await finished(manager, inv)
        assert result.status is InvocationStatus.SUCCEEDED
        assert result.output == "BG_STEER:continue with bg"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_live_steer_warm_pool_turn_seq_and_late_frame_discard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    full_options: dict[str, str | bool],
) -> None:
    _install_fake_steer_agy(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_AGY_STEER_CASE", "warm-turns")
    manager = InvocationManager()
    try:
        req1 = InvocationRequest("antigravity", "turn1", tmp_path, provider_options=full_options)
        first = await finished(manager, manager.start(req1))
        assert first.status is InvocationStatus.SUCCEEDED and first.session_id == "agy-steer-1"
        pid1 = json.loads(first.output)["pid"]

        # Inject a late steer and late answer while the warm agy_acp process sits in _next_turn.
        entry = next(
            iter(manager._pool._entries.values())  # pyright: ignore[reportPrivateUsage]
        )
        stdin = entry.kept.supervised.process.stdin
        assert stdin is not None
        late_steer = AntigravityAdapter().encode_steer("late", steer_id="late-1", turn_seq=1)
        late_answer = (
            json.dumps({"type": "agentnave_answer", "prompt_id": "p-late"}) + "\n"
        ).encode()
        stdin.write(late_steer + late_answer)
        await stdin.drain()
        await asyncio.sleep(0.1)

        req2 = InvocationRequest(
            "antigravity",
            "turn2",
            tmp_path,
            session_id=first.session_id,
            provider_options=full_options,
        )
        inv2 = manager.start(req2)
        async with asyncio.timeout(5):
            while manager.snapshot(inv2).last_activity is None:
                await asyncio.sleep(0.02)
        ack = await manager.steer(inv2, "warm steer")
        assert ack["delivery_status"] == "delivered_to_runtime"
        second = await finished(manager, inv2)
        assert second.status is InvocationStatus.SUCCEEDED
        payload = json.loads(second.output)
        assert payload["pid"] == pid1
        assert payload["steered"] == "warm steer"
    finally:
        await manager.shutdown()


def test_agy_acp_steer_helper_edge_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import queue as stdlib_queue
    import threading
    from collections.abc import Callable

    from agentnave import agy_acp
    from agentnave.agy_acp.connection import Connection, Message

    emitted: list[dict[str, object]] = []
    monkeypatch.setattr(agy_acp, "emit", emitted.append)

    # 1. Post-turn quiet tail rejects steer without sending a second session/prompt;
    #    stale turn_seq and pending prompts also reject cleanly.
    real_frame = Connection.frame
    sent_requests: list[tuple[str, dict[str, object]]] = []
    conn = object.__new__(Connection)
    now = 100.0

    def fake_monotonic() -> float:
        return now

    def fake_drain(_self: Connection, _fn: Callable[[Message], None]) -> list[Message | None]:
        return []

    def fake_flush(_self: Connection, timeout: float = 2.0) -> bool:
        return True

    monkeypatch.setattr(agy_acp.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(Connection, "drain_agy", fake_drain)
    monkeypatch.setattr(Connection, "flush_writes", fake_flush)

    def fake_request(_self: Connection, method: str, params: dict[str, object]) -> int:
        sent_requests.append((method, params))
        return len(sent_requests)

    frames: list[tuple[str, dict[str, object]] | None] = [
        # Stale turn_seq while running
        (
            "stdin",
            {"type": "agentnave_steer", "steer_id": "s-stale", "turn_seq": 99, "message": "x"},
        ),
        # Prompt #1 emits reply and ends normally
        (
            "agy",
            {
                "method": "session/update",
                "params": {
                    "sessionId": "agy-edge",
                    "update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "done"}},
                },
            },
        ),
        ("agy", {"id": 1, "result": {"stopReason": "end_turn"}}),
        # Steer arriving during post-turn QUIET_SECONDS with no background work
        (
            "stdin",
            {"type": "agentnave_steer", "steer_id": "s-ended", "turn_seq": 2, "message": "late"},
        ),
    ]
    step = 0

    def fake_frame(
        _self: Connection, _timeout: float = 0.2
    ) -> tuple[str, dict[str, object]] | None:
        nonlocal now, step
        step += 1
        if step <= len(frames):
            now += 0.1
            return frames[step - 1]
        now += 1.0
        return None

    monkeypatch.setattr(Connection, "request", fake_request)
    monkeypatch.setattr(Connection, "frame", fake_frame)
    turn = agy_acp.Turn("agy-edge", conn, NativeTurn.before("agy-edge"), "gemini")
    result = agy_acp.run_turn(turn, "go", turn_seq=2)
    assert result["result"]["status"] == "SUCCESS"
    assert len(sent_requests) == 1  # Never sent a second session/prompt!
    acks = [e for e in emitted if e.get("type") == "agentnave_steer_ack"]
    assert acks == [
        {
            "type": "agentnave_steer_ack",
            "steer_id": "s-stale",
            "status": "rejected",
            "reason": "stale turn sequence",
        },
        {
            "type": "agentnave_steer_ack",
            "steer_id": "s-ended",
            "status": "rejected",
            "reason": "turn already ended",
        },
    ]

    # 2. Helper-level native prompt pending guard + immediate RPC error rollback +
    #    superseded old_id error leaving new_id to confirm on liveness update.
    emitted.clear()
    sent_requests.clear()
    state = agy_acp._SteerState(  # pyright: ignore[reportPrivateUsage]
        turn_seq=1, latest_request_id=5
    )

    def noop_reply(_m: Message) -> Message:
        return {}

    turn.prompts.pending["p-1"] = ("req-p", noop_reply)
    assert not state.handle(
        turn,
        {"type": "agentnave_steer", "steer_id": "s-prompt", "turn_seq": 1, "message": "wait"},
        stopped=None,
        background_active=False,
    )
    assert emitted == [
        {
            "type": "agentnave_steer_ack",
            "steer_id": "s-prompt",
            "status": "rejected",
            "reason": "native prompt pending",
        }
    ]
    turn.prompts.pending.clear()

    emitted.clear()

    def req_six(_s: Connection, _m: str, _p: Message) -> int:
        return 6

    monkeypatch.setattr(Connection, "request", req_six)
    assert state.handle(
        turn,
        {"type": "agentnave_steer", "steer_id": "s-busy", "turn_seq": 1, "message": "try"},
        stopped=None,
        background_active=False,
    )
    assert state.latest_request_id == 6
    assert state.on_response({"id": 6, "error": {"code": -32000, "message": "busy"}}) == "ignored"
    assert state.latest_request_id == 5
    assert emitted[-1] == {
        "type": "agentnave_steer_ack",
        "steer_id": "s-busy",
        "status": "rejected",
        "reason": "busy",
    }

    # Superseded old_id error -> new_id confirms on update
    emitted.clear()

    def req_seven(_s: Connection, _m: str, _p: Message) -> int:
        return 7

    monkeypatch.setattr(Connection, "request", req_seven)
    assert state.handle(
        turn,
        {"type": "agentnave_steer", "steer_id": "s-live", "turn_seq": 1, "message": "try2"},
        stopped=None,
        background_active=False,
    )
    assert (
        state.on_response({"id": 5, "error": {"code": -32001, "message": "old failed"}})
        == "ignored"
    )
    assert emitted == []
    state.on_update()
    assert emitted == [
        {
            "type": "agentnave_steer_ack",
            "steer_id": "s-live",
            "status": "accepted",
            "provider_ref": "7",
        }
    ]

    # 3. Startup Connection.call rejects steers without dropping buffered non-steer stdin frames.
    emitted.clear()
    call_conn = object.__new__(Connection)
    call_conn.inbox = stdlib_queue.Queue()
    call_conn.inbox.put(
        (
            "stdin",
            {"type": "agentnave_steer", "steer_id": "s-boot", "turn_seq": 1, "message": "early"},
        )
    )
    call_conn.inbox.put(("stdin", {"prompt": "queued-next", "cwd": str(tmp_path)}))
    call_conn.inbox.put(("agy", {"id": 9, "result": {"ok": True}}))
    call_conn._closing = threading.Event()  # pyright: ignore[reportPrivateUsage]
    call_conn._write_error = None  # pyright: ignore[reportPrivateUsage]

    def req_nine(_s: Connection, _m: str, _p: Message) -> int:
        return 9

    def noop_incoming(_m: Message) -> None:
        return None

    monkeypatch.setattr(Connection, "request", req_nine)
    monkeypatch.setattr(Connection, "frame", real_frame)
    res = call_conn.call(
        "initialize",
        {},
        noop_incoming,
        on_stdin=agy_acp._reject_startup_steer,  # pyright: ignore[reportPrivateUsage]
    )
    assert res == {"ok": True}
    assert emitted == [
        {
            "type": "agentnave_steer_ack",
            "steer_id": "s-boot",
            "status": "rejected",
            "reason": "no active turn to steer",
        }
    ]
    assert call_conn.inbox.get_nowait() == (
        "stdin",
        {"prompt": "queued-next", "cwd": str(tmp_path)},
    )


def test_outcome_json_quota_reset_time() -> None:
    from agentnave.agy_acp.outcome import failure, reset_at

    json_err = (
        '{"error": {"code": 429, "details": [{"reason": "QUOTA_EXHAUSTED", '
        '"metadata": {"quotaResetTimeStamp": "2026-12-08T18:30:00Z"}}]}}'
    )
    outcome = failure("end_turn", json_err)
    assert outcome is not None and outcome[0] == "BLOCKED" and "QUOTA_EXHAUSTED" in outcome[1]
    ts = reset_at(json_err, datetime(2026, 12, 8, 12, 0, tzinfo=UTC))
    assert ts == datetime(2026, 12, 8, 18, 30, tzinfo=UTC)


_FAKE_PROGRESS_AGY = r"""
import json, sys

def send(**message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)

def update(update_type, **fields):
    send(method="session/update", params={"sessionId": "agy-progress",
         "update": {"sessionUpdate": update_type, **fields}})

assert sys.argv[1] == "acp", sys.argv
for line in sys.stdin:
    req = json.loads(line)
    method, params, rid = req["method"], req["params"], req["id"]
    if method == "initialize":
        send(id=rid, result={"protocolVersion": 1, "agentInfo": {"version": "agy_acp_server_1.5.21"}})
    elif method == "session/new":
        send(id=rid, result={"sessionId": "agy-progress", "configOptions": [],
             "models": {"availableModels": [{"modelId": "gemini-example-low"}]}})
    elif method == "session/prompt":
        prompt_text = "".join(block.get("text", "") for block in params["prompt"])
        assert "每完成一个阶段或换方向时，在调用工具前用一句话说明刚得到什么、接下来做什么。" in prompt_text, prompt_text
        update("agent_thought_chunk", content={"type": "text", "text": "PRIVATE_THOUGHT_1"})
        update("agent_message_chunk", content={"type": "text", "text": "已看完配置，接下来检查适配器。"})
        update("tool_call", toolCallId="t1", kind="read", title="read_file", status="in_progress")
        update("tool_call_update", toolCallId="t1", status="completed")
        update("agent_message_chunk", content={"type": "text", "text": "适配器逻辑确认无误，接下来运行测试。"})
        update("tool_call", toolCallId="t2", kind="execute", title="run_command", status="in_progress")
        update("tool_call_update", toolCallId="t2", status="completed")
        update("agent_thought_chunk", content={"type": "text", "text": "PRIVATE_THOUGHT_2"})
        update("agent_message_chunk", content={"type": "text", "text": "最终结论：检查通过。"})
        update("usage_update")
        send(id=rid, result={"stopReason": "end_turn"})
    else:
        send(id=rid, error={"code": -32601, "message": "Method not found"})
"""


@pytest.mark.asyncio
async def test_progress_text_before_tools_is_isolated_from_final_reply_and_thinking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = fake_cli_launcher(write_fake_cli(tmp_path, "agy", _FAKE_PROGRESS_AGY))
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("GEMINI_HOME", raising=False)

    def resolve(_self: AntigravityAdapter) -> str:
        return str(executable)

    monkeypatch.setattr(AntigravityAdapter, "executable_path", resolve)
    manager = InvocationManager()
    try:
        invocation = manager.start(InvocationRequest("antigravity", "检查适配器实现", tmp_path))
        observations: list[Update] = []
        manager.observe_timeline(invocation, lambda update, _: observations.append(update))
        result = await finished(manager, invocation)
        assert result.status is InvocationStatus.SUCCEEDED
        assert result.output == "最终结论：检查通过。"
        assert "已看完配置" not in result.output
        assert "适配器逻辑确认无误" not in result.output
        assert "PRIVATE_THOUGHT" not in result.output

        assistant_texts = [u.data.get("text") for u in observations if u.kind == "assistant"]
        assert assistant_texts == [
            "已看完配置，接下来检查适配器。",
            "适配器逻辑确认无误，接下来运行测试。",
            "最终结论：检查通过。",
        ]
        thinking_updates = [u for u in observations if u.kind == "thinking"]
        assert thinking_updates and all(u.data == {} for u in thinking_updates)
        assert "PRIVATE_THOUGHT" not in repr(observations)
        tool_names = [u.data.get("name") for u in observations if u.kind == "tool"]
        assert "read_file" in tool_names and "run_command" in tool_names
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_meeting_seat_excludes_antigravity_progress_instruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.group import Groups, GroupSeat
    from agentnave.isolated.manager import IsolatedDirs

    captured: list[InvocationRequest] = []
    manager = InvocationManager()
    real_prepare = manager.prepare

    def record_start(request: InvocationRequest, **_: object) -> str:
        captured.append(request)
        prepared = real_prepare(request)
        assert prepared.stdin is not None
        prompt = json.loads(prepared.stdin.decode("utf-8"))["prompt"]
        assert f"`{tmp_path}`" in prompt
        assert "每完成一个阶段或换方向时" not in prompt
        assert "After finishing a phase or changing direction" not in prompt
        return "inv-meeting-1"

    monkeypatch.setattr(manager, "start", record_start)
    groups = Groups(manager, IsolatedDirs())
    seat = GroupSeat(id="agy-seat", provider="antigravity", cwd=tmp_path, provider_options={})
    group = groups.open(tmp_path, [seat])
    round_ = groups.run(group.id, ["agy-seat"], "parallel", "讨论方案", {})
    try:
        assert round_.runs[0].invocation_id == "inv-meeting-1"
        assert len(captured) == 1
        assert captured[0].meeting is True and captured[0].user_direct is False
    finally:
        if round_.task is not None:
            round_.task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await round_.task
        await manager.shutdown()


def test_agy_protocol_current_model_effort_distinguishes_leveled_and_unleveled_slugs() -> None:
    leveled = {
        "models": {
            "currentModelId": "gemini-4-neon-high",
            "availableModels": [{"modelId": "gemini-4-neon-high"}],
        },
        "configOptions": [
            {"id": "model", "category": "model", "currentValue": "gemini-4-neon"},
            {"id": "thought_level", "category": "thought_level", "currentValue": "high"},
        ],
    }
    assert current_model_effort(leveled) == ("gemini-4-neon-high", "high")
    assert current_model(leveled) == "gemini-4-neon-high"

    unleveled = {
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
    assert current_model_effort(unleveled) == ("gemini-pro-orchestrator-neon", None)


_LIVE_MODEL_AGY_SCRIPT = r"""
import json, os, sys, time
from pathlib import Path

gate = Path(os.environ["AGY_TEST_GATE"])
model_gate = Path(os.environ["AGY_MODEL_GATE"])

def send(msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()

for raw in sys.stdin:
    if not raw.strip():
        continue
    req = json.loads(raw)
    method = req.get("method")
    rid = req.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": 1,
            "agentInfo": {"name": "agy", "version": "1.6.0"},
        }})
    elif method == "session/new":
        deadline = time.monotonic() + 10
        while not model_gate.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "sessionId": "agy-live-1",
            "models": {
                "currentModelId": "gemini-4-neon-high",
                "availableModels": [{"modelId": "gemini-4-neon-high"}],
            },
            "configOptions": [
                {"id": "model", "category": "model", "currentValue": "gemini-4-neon"},
                {"id": "thought_level", "category": "thought_level", "currentValue": "high"},
            ],
        }})
    elif method == "session/prompt":
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "agy-live-1",
            "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}},
        }})
        deadline = time.monotonic() + 15
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.03)
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
"""


@pytest.mark.asyncio
async def test_antigravity_direct_dispatch_syncs_session_model_to_office_and_timeline_before_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time
    from typing import Any, cast

    from mcp import Client

    from agentnave import mcp_runtime, mcp_server
    from agentnave.adapters.base import AdapterHooks
    from agentnave.conversations import Conversations
    from agentnave.host import Host
    from agentnave.store import Record

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    work = tmp_path / "repo"
    work.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    gate = tmp_path / "finish.gate"
    model_gate = tmp_path / "model.gate"

    agy_exe = fake_cli_launcher(write_fake_cli(tmp_path, "agy", _LIVE_MODEL_AGY_SCRIPT))
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("AGY_TEST_GATE", str(gate))
    monkeypatch.setenv("AGY_MODEL_GATE", str(model_gate))
    monkeypatch.delenv("GEMINI_HOME", raising=False)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())

    def _agy_exe(_self: AntigravityAdapter) -> str:
        return str(agy_exe)

    def _is_installed(_self: AdapterHooks) -> bool:
        return True

    monkeypatch.setattr(AntigravityAdapter, "executable_path", _agy_exe)
    monkeypatch.setattr(AdapterHooks, "is_installed", _is_installed)

    save_calls: list[str] = []
    orig_save = Record.save

    def spy_save(self: Record) -> None:
        save_calls.append(self.state.tasks[-1].reported_model or "" if self.state.tasks else "")
        orig_save(self)

    monkeypatch.setattr(Record, "save", spy_save)

    async with Client(mcp_server.mcp) as client:
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "provider": "antigravity",
                        "prompt": "check live model sync",
                        "role": "回归验证",
                    }
                ],
                "cwd": str(work),
                "title": "AGY 实测任务",
                "manager_session_id": "boss-agy-1",
                "wait": False,
            },
        )
        assert not started.is_error
        assert "ui" not in (started.meta or {})
        payload = cast(dict[str, Any], started.structured_content)
        inv_id = str(payload["invocation_id"])
        conv_id = str(payload["conversation_id"])
        assert payload["identity"]["model_source"] == "unknown"

        # Unauthorized cross-workspace read_conversation must fail BEFORE sync_live_models runs.
        sync_called = 0
        orig_sync = Conversations.sync_live_models

        def spy_sync(self: Conversations, record: Record) -> bool:
            nonlocal sync_called
            sync_called += 1
            return orig_sync(self, record)

        monkeypatch.setattr(Conversations, "sync_live_models", spy_sync)
        denied_tl = await client.call_tool(
            "read_conversation",
            {"conversation_id": conv_id, "manager_session_id": "boss-OTHER"},
        )
        assert denied_tl.is_error
        assert sync_called == 0
        monkeypatch.setattr(Conversations, "sync_live_models", orig_sync)

        tl_before = cast(
            dict[str, Any],
            (
                await client.call_tool(
                    "read_conversation",
                    {"conversation_id": conv_id, "manager_session_id": "boss-agy-1"},
                )
            ).structured_content,
        )
        assert tl_before["tasks"][0]["identity"]["model_source"] == "unknown"

        model_gate.write_text("go", encoding="utf-8")
        deadline = time.monotonic() + 10
        mid_task: dict[str, Any] = {}
        while time.monotonic() < deadline:
            tl_mid = cast(
                dict[str, Any],
                (
                    await client.call_tool(
                        "read_conversation",
                        {"conversation_id": conv_id, "manager_session_id": "boss-agy-1"},
                    )
                ).structured_content,
            )
            mid_task = tl_mid["tasks"][0]
            if mid_task.get("model") == "gemini-4-neon-high":
                break
            await asyncio.sleep(0.05)

        assert mid_task["status"] == "running"
        assert mid_task["model"] == "gemini-4-neon-high"
        assert mid_task["identity"]["model_source"] == "native"
        assert "未记录模型" not in mid_task["identity"]["handle"]
        assert "Model not recorded" not in mid_task["identity"]["handle"]

        # Repeated reads must NOT trigger duplicate SQLite saves for the same model.
        saves_after_confirm = len(save_calls)
        await client.call_tool(
            "read_conversation",
            {"conversation_id": conv_id, "manager_session_id": "boss-agy-1"},
        )
        assert len(save_calls) == saves_after_confirm

        gate.write_text("done", encoding="utf-8")
        waited = cast(
            dict[str, Any],
            (
                await client.call_tool(
                    "wait",
                    {"ids": [inv_id], "manager_session_id": "boss-agy-1"},
                )
            ).structured_content,
        )
        assert len(waited["updates"]) == 1
        assert waited["updates"][0]["invocation_id"] == inv_id
        assert waited["updates"][0]["status"] == "succeeded"
