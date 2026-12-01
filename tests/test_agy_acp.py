"""Exercise agy ACP dispatch with a fake executable and the real service supervisor."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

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
    monkeypatch.setenv("FAKE_AGY_CASE", "auth-error")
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
