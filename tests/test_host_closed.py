"""Host closing versus user cancel, early session saving, and what a new chat sees of it."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fake_cli import CLAUDE_OVER_PRINT, write_fake_cli
from mcp import Client

from agentnave.adapters import get_adapter
from agentnave.adapters.base import PreparedCommand
from agentnave.conversations import Conversations
from agentnave.core import InvocationManager
from agentnave.db import Database
from agentnave.host import Host
from agentnave.isolated import IsolatedListItem
from agentnave.mcp_isolated import isolated_item_payloads
from agentnave.mcp_server import mcp
from agentnave.models import InvocationRequest, InvocationResult, InvocationStatus
from agentnave.store import Conversation, Record, TaskRecord, interrupted_reason

type Row = tuple[str, str | None, dict[str, Any]]

# Names its session first, then runs until stopped when asked to HOLD.
_FAKE_CLAUDE = """
import json, sys, time
prompt = sys.stdin.buffer.read().decode('utf-8')
session = next((a.split('=', 1)[1] for a in sys.argv if a.startswith('--resume=')), None)
session = session or 'native-' + prompt.split()[1]
print(json.dumps({'type': 'system', 'subtype': 'init', 'session_id': session}), flush=True)
if 'HOLD' in prompt:
    time.sleep(60)
if prompt.startswith('DROP'):
    print(json.dumps({'type': 'result', 'is_error': True, 'errors': 'x', 'session_id': None}))
    sys.exit(1)
print(json.dumps({'type': 'result', 'result': 'done', 'session_id': session,
                  'num_turns': 1, 'is_error': False}))
"""


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from agentnave import mcp_runtime

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_fake_cli(bin_dir, "claude", _FAKE_CLAUDE)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("AGENTNAVE_HOST", raising=False)
    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    root = tmp_path / "data"
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    return root


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    (path / "a.txt").write_text("a\n", encoding="utf-8")
    git = ["git", "-c", "commit.gpgsign=false", "-c", "user.name=T", "-c", "user.email=t@e.com"]
    for args in (["init", "-b", "main"], ["add", "."], ["commit", "-m", "initial"]):
        subprocess.run([*git, *args], cwd=path, check=True, capture_output=True)
    return path


async def _call(client: Client, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    return cast(dict[str, Any], result.structured_content)


async def _start(client: Client, cwd: Path, prompt: str, **task: object) -> dict[str, Any]:
    return await _call(
        client,
        "start_agent",
        {
            "tasks": [{"role": "check", "provider": "claude", "prompt": prompt, **task}],
            "cwd": str(cwd),
            "manager_session_id": "chat-1",
        },
    )


def _rows(root: Path) -> dict[str, Row]:
    """The tasks as another process reads them from disk, by the word naming each."""
    if not (root / "agentnave.db").is_file():
        return {}
    connection = sqlite3.connect(root / "agentnave.db")
    try:
        rows = connection.execute("SELECT status, session_id, body FROM tasks ORDER BY position")
        found = [(status, session, json.loads(body)) for status, session, body in rows]
    finally:
        connection.close()
    return {row[2]["prompt"].split()[1]: row for row in found}


async def _until(ready: Callable[[], bool]) -> None:
    async with asyncio.timeout(20):
        while not ready():
            await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_host_close_is_told_from_cancel_and_recoverable_in_a_new_server(
    data_root: Path, repo: Path
) -> None:
    async with Client(mcp) as client:
        started = await _start(client, repo, "HOLD closed", isolation={})
        stopped = await _start(client, repo.parent, "HOLD stopped")
        await _until(
            lambda: (
                {row[1] for row in _rows(data_root).values()} == {"native-closed", "native-stopped"}
            )
        )
        assert {row[0] for row in _rows(data_root).values()} == {"running"}
        payload = await _call(client, "cancel", {"id": stopped["invocation_id"]})
        assert payload["invocation"]["error"]["code"] == "cancelled"

    rows = _rows(data_root)
    status, session, body = rows["closed"]
    assert (status, session) == ("cancelled", "native-closed")
    assert body["error"].startswith("host_closed: ") and "session_id" in body["error"]
    assert interrupted_reason(status, body["error"]) == "host_closed"
    status, session, body = rows["stopped"]
    assert (status, session) == ("cancelled", "native-stopped")
    assert body["error"] == "cancelled: invocation was cancelled"
    assert interrupted_reason(status, body["error"]) is None

    isolation = started["isolation"]
    clues = {
        "interrupted_reason": "host_closed",
        "session_id": "native-closed",
        "isolation_id": isolation["id"],
        "isolation_path": isolation["path"],
        "isolation_branch": isolation["branch"],
    }
    mine = {"manager_session_id": "chat-1"}
    async with Client(mcp) as client:

        async def listed(**arguments: object) -> dict[str, dict[str, Any]]:
            page = await _call(client, "list", {**mine, **arguments})
            return {item["conversation_id"]: item for item in page["conversations"]}

        async def worktree(**arguments: object) -> dict[str, Any]:
            page = await _call(client, "isolated_dirs", {"action": "list", **mine, **arguments})
            return page["items"][0]

        conversations = await listed()
        closed = conversations[started["conversation_id"]]
        assert clues.items() <= closed.items()
        assert not clues.keys() & conversations[stopped["conversation_id"]].keys()

        async def read(conversation_id: str) -> dict[str, Any]:
            data = await _call(
                client, "read_conversation", {"conversation_id": conversation_id, **mine}
            )
            return data["tasks"][-1]

        assert clues.items() <= (await read(started["conversation_id"])).items()
        assert "interrupted_reason" not in await read(stopped["conversation_id"])

        for item in (await worktree(), await worktree(cwd=str(repo))):
            assert item["id"] == isolation["id"] and item["in_use"] is False
            assert item["interrupted_reason"] == "host_closed"
            assert item["session_id"] == "native-closed"
        # Another chat sees why the directory was left, not whose session to resume.
        foreign = await worktree(cwd=str(repo), manager_session_id="chat-2")
        assert foreign["interrupted_reason"] == "host_closed" and "session_id" not in foreign
        page = await _call(client, "list", {"scope": "all", "manager_session_id": "chat-2"})
        latest = [item["latest"] for item in page["workspaces"]]
        assert all("session_id" not in item for item in latest)

        await _call(client, "handoff", {"release": True, **mine})
        waiting = await _call(client, "handoff", {"manager_session_id": "chat-2"})
        assert waiting["waiting"][0]["interrupted"] == 1
        claimed = await _call(
            client,
            "handoff",
            {
                "workspace_id": waiting["waiting"][0]["workspace_id"],
                "manager_session_id": "chat-2",
            },
        )
        handed = {item["conversation_id"]: item for item in claimed["conversations"]}
        assert clues.items() <= handed[started["conversation_id"]].items()
        assert not clues.keys() & handed[stopped["conversation_id"]].keys()
        assert claimed["isolated_dirs"][0]["session_id"] == "native-closed"

        # Resuming the saved session continues the same conversation and settles the clues.
        resumed = await _call(
            client,
            "start_agent",
            {
                "tasks": [
                    {
                        "provider": "claude",
                        "prompt": "go on",
                        "session_id": "native-closed",
                    }
                ],
                "cwd": isolation["path"],
                **mine,
            },
        )
        assert resumed["conversation_id"] == started["conversation_id"]
        ended = await _call(client, "wait", {"ids": [resumed["invocation_id"]], **mine})
        assert ended["updates"][0]["status"] == "succeeded"
        assert not clues.keys() & (await listed())[started["conversation_id"]].keys()
        assert "interrupted_reason" not in await worktree()


@pytest.mark.asyncio
async def test_a_task_cut_short_by_the_host_closing_resumes_at_its_effort(
    data_root: Path, tmp_path: Path
) -> None:
    def write_defaults(effort: str | None) -> None:
        entry: dict[str, object] = {"model": effort and "opus", "effort": effort, "efforts": {}}
        document = {"version": 1, "clis": {"claude": entry}}
        (data_root / "cli-defaults.json").write_text(json.dumps(document), encoding="utf-8")

    data_root.mkdir()
    write_defaults("xhigh")
    async with Client(mcp) as client:
        started = await _start(client, tmp_path, "HOLD effort")
        assert started["effort"] == "xhigh" and "model" not in started
        await _until(lambda: _rows(data_root)["effort"][1] is not None)

    # A new server, once the App no longer knows the level the CLI runs at.
    write_defaults(None)
    async with Client(mcp) as client:
        resumed = await _start(client, tmp_path, "go on", session_id="native-effort")
        assert resumed["effort"] == "xhigh" and "model" not in resumed
        assert resumed["defaults_applied"] == ["effort (session_id history)"]
        await _call(client, "wait", {"ids": [resumed["invocation_id"]]})


@pytest.mark.asyncio
async def test_session_saved_while_running_survives_a_crash(
    data_root: Path, tmp_path: Path
) -> None:
    crashed = tmp_path / "crashed"
    crashed.mkdir()
    async with Client(mcp) as client:
        started = await _start(client, tmp_path, "HOLD crash")
        await _until(lambda: _rows(data_root)["crash"][1] is not None)
        # The disk as a killed service leaves it: the run never settled.
        source = sqlite3.connect(data_root / "agentnave.db")
        target = sqlite3.connect(crashed / "agentnave.db")
        source.backup(target)
        source.close()
        target.close()
        await _call(client, "cancel", {"id": started["invocation_id"]})

    assert _rows(crashed)["crash"][:2] == ("running", "native-crash")
    studio = Conversations(InvocationManager(), crashed)
    try:
        assert len(studio.recover_orphaned_tasks()) == 1
    finally:
        await studio.close()
    status, session, body = _rows(crashed)["crash"]
    assert (status, session) == ("interrupted", "native-crash")
    assert body["error"].startswith("server_restarted; ")


def test_stdio_eof_saves_host_closed(data_root: Path, tmp_path: Path) -> None:
    """The real path: the host closes the service's stdin while a task runs."""
    code = (
        "from agentnave import mcp_runtime, mcp_server\n"
        "from agentnave.host import Host\n"
        "mcp_runtime.HOST, mcp_runtime.EXCLUDED_PROVIDERS = Host(), frozenset()\n"
        "mcp_server.main()\n"
    )
    server = subprocess.Popen(
        [sys.executable, "-c", CLAUDE_OVER_PRINT + code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    assert server.stdin is not None and server.stdout is not None
    task = {"role": "check", "provider": "claude", "prompt": "HOLD eof"}
    messages: list[dict[str, object]] = [
        {
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        },
        {"method": "notifications/initialized"},
        {
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "start_agent",
                "arguments": {
                    "tasks": [task],
                    "cwd": str(tmp_path),
                    "manager_session_id": "chat-1",
                },
            },
        },
    ]
    try:
        for message in messages:
            server.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
            server.stdin.flush()
            if "id" in message:
                while json.loads(server.stdout.readline()).get("id") != message["id"]:
                    pass
        asyncio.run(_until(lambda: _rows(data_root)["eof"][1] is not None))
        server.stdin.close()
        server.wait(20)
    finally:
        server.kill()
        server.wait()
        server.stdout.close()
    status, session, body = _rows(data_root)["eof"]
    assert (status, session) == ("cancelled", "native-eof")
    assert body["error"].startswith("host_closed: ")


@pytest.mark.asyncio
async def test_meeting_seats_stopped_by_the_host_closing_say_so(
    data_root: Path, tmp_path: Path
) -> None:
    async with Client(mcp) as client:
        opened = await _call(
            client,
            "run_round",
            {
                "title": "Meeting",
                "members": [{"id": name, "provider": "claude"} for name in ("a", "b")],
                "cwd": str(tmp_path),
                "manager_session_id": "chat-1",
            },
        )
        group_id = opened["group_id"]
        started = await _call(
            client,
            "run_round",
            {
                "group_id": group_id,
                "seats": ["a", "b"],
                "order": "parallel",
                "prompt": "HOLD meeting",
                "manager_session_id": "chat-1",
            },
        )
        assert started["round"]["status"] == "running"
    db = Database(data_root)
    try:
        round_ = db.load(group_id)[0].rounds[-1]
    finally:
        db.close()
    assert round_.status == "cancelled" and round_.error is None
    assert {seat.status for seat in round_.seats} == {"cancelled"}
    assert all((seat.error or "").startswith("host_closed: ") for seat in round_.seats)
    async with Client(mcp) as client:
        data = await _call(
            client,
            "read_conversation",
            {"conversation_id": group_id, "manager_session_id": "chat-1"},
        )
        assert data["latest_round"]["interrupted_reason"] == "host_closed"


def _streaming(cwd: Path, session: str, gate: Path) -> PreparedCommand:
    init = json.dumps({"type": "system", "subtype": "init", "session_id": session})
    end = json.dumps({"type": "result", "result": "ok", "session_id": session})
    code = (
        f"import pathlib,time\nprint({init!r}, flush=True)\nprint({init!r}, flush=True)\n"
        f"while not pathlib.Path({str(gate)!r}).exists(): time.sleep(0.01)\nprint({end!r})"
    )
    return PreparedCommand((sys.executable, "-c", code), cwd)


@pytest.mark.asyncio
async def test_running_session_is_reported_once_and_never_a_foreign_one(tmp_path: Path) -> None:
    manager = InvocationManager()
    saved: list[tuple[str, str | None]] = []
    owner_gate, other_gate = tmp_path / "owner", tmp_path / "other"

    def start(session: str, gate: Path, resume: str | None = None) -> str:
        return manager.start(
            InvocationRequest("claude", "work", tmp_path, resume),
            prepared=_streaming(tmp_path, session, gate),
            on_session_id=lambda run, session_id: saved.append((run, session_id)),
        )

    try:
        owner = start("shared", owner_gate)
        await _until(lambda: bool(saved))
        with pytest.raises(ValueError, match="already has an active invocation"):
            start("shared", owner_gate, "shared")
        other = start("shared", other_gate)
        hijacker = start("shared", other_gate, "mine")
        other_gate.touch()
        for run in (other, hijacker):
            result = await manager.wait(run, 20)
            assert result is not None and result.error is not None
            assert (result.error.code, result.session_id) == ("foreign_session", None)
        owner_gate.touch()
        result = await manager.wait(owner, 20)
        assert result is not None and result.status is InvocationStatus.SUCCEEDED
        assert result.session_id == "shared"
        assert saved == [(owner, "shared")]
        # A resumed session is saved already.
        assert await manager.wait(start("shared", owner_gate, "shared"), 20) is not None
        assert saved == [(owner, "shared")]
        assert manager.restart_safe()
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_a_reported_session_found_foreign_at_settlement_is_taken_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = InvocationManager()
    saved: list[str | None] = []
    gate = tmp_path / "gate"

    def overlapping(*_args: object) -> bool:
        return True

    try:
        run = manager.start(
            InvocationRequest("claude", "work", tmp_path),
            prepared=_streaming(tmp_path, "shared", gate),
            on_session_id=lambda _run, session_id: saved.append(session_id),
        )
        await _until(lambda: bool(saved))
        monkeypatch.setattr(manager, "_has_overlapping_session", overlapping)
        gate.touch()
        result = await manager.wait(run, 20)
        assert result is not None and result.session_id is None
        assert saved == ["shared", None]
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_a_cancel_already_under_way_keeps_its_cause_when_the_host_closes(
    tmp_path: Path,
) -> None:
    manager = InvocationManager()
    command = PreparedCommand((sys.executable, "-c", "import time; time.sleep(60)"), tmp_path)
    runs = [
        manager.start(InvocationRequest("claude", "work", tmp_path), prepared=command)
        for _ in range(2)
    ]
    cancelling = asyncio.create_task(manager.cancel(runs[0]))
    await asyncio.sleep(0)
    await manager.shutdown()
    results = [await cancelling, await manager.wait(runs[1])]
    codes = [cast(InvocationResult, result).error for result in results]
    assert [error and error.code for error in codes] == ["cancelled", "host_closed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [True, False])
async def test_host_closing_does_not_accept_a_reply_with_background_work_left(
    tmp_path: Path, named: bool
) -> None:
    manager = InvocationManager()
    reported: list[str | None] = []
    state = {
        "type": "agentnave_background_tasks",
        "waiting": True,
        "only_background": True,
        "task_ids": ["bg"],
        "reply": "written",
        **({"session_id": "native"} if named else {}),
    }
    code = f"import time; print({json.dumps(state)!r}, flush=True); time.sleep(60)"
    run = manager.start(
        InvocationRequest("claude", "work", tmp_path),
        prepared=PreparedCommand((sys.executable, "-c", code), tmp_path),
        on_session_id=lambda _run, session_id: reported.append(session_id),
    )
    await _until(lambda: manager._records[run].background_only)  # pyright: ignore[reportPrivateUsage]
    await manager.shutdown()
    result = await manager.wait(run)
    assert result is not None and result.error is not None
    assert (result.status, result.error.code) == (InvocationStatus.CANCELLED, "host_closed")
    assert (result.output, result.session_id) == ("written", "native" if named else None)


@pytest.mark.asyncio
async def test_a_session_only_named_for_the_launch_is_no_clue(tmp_path: Path) -> None:
    manager = InvocationManager()
    run = manager.start(
        InvocationRequest("grok", "work", tmp_path),
        prepared=PreparedCommand((sys.executable, "-c", ""), tmp_path, session_id="named"),
    )
    await manager.shutdown()
    result = await manager.wait(run)
    assert result is not None and result.never_started and result.session_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", [False, True])
async def test_a_session_its_cli_dropped_is_taken_back_even_if_that_save_fails(
    data_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: bool
) -> None:
    save = Database.save
    seen: list[str | None] = []

    def flaky(
        self: Database, old: Conversation | None, new: Conversation, view: bytes | None
    ) -> int:
        if new.tasks:
            seen.append(new.tasks[-1].session_id)
            if failing and seen[-1] is None and "native-x" in seen and seen.count(None) == 2:
                raise OSError("busy")
        return save(self, old, new, view)

    monkeypatch.setattr(Database, "save", flaky)
    studio = Conversations(InvocationManager(), data_root)
    try:
        studio.start_task(InvocationRequest("claude", "DROP x", tmp_path), None, None)
        await asyncio.gather(*studio.collectors)
        assert "native-x" in seen and seen[-2:] == [None, None]
        assert _rows(data_root)["x"][:2] == ("failed", None)
    finally:
        await studio.manager.shutdown()
        await studio.close()


@pytest.mark.asyncio
async def test_a_session_whose_save_failed_goes_out_with_the_next_save(
    data_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save = Database.save
    failed: list[bool] = []

    def fail_once(
        self: Database, old: Conversation | None, new: Conversation, view: bytes | None
    ) -> int:
        if not failed and new.tasks and new.tasks[-1].session_id:
            failed.append(True)
            raise OSError("busy")
        return save(self, old, new, view)

    monkeypatch.setattr(Database, "save", fail_once)
    studio = Conversations(InvocationManager(), data_root)
    try:
        started = studio.start_task(InvocationRequest("claude", "HOLD x", tmp_path), None, None)
        await _until(lambda: bool(failed))
        assert _rows(data_root)["x"][1] is None and not studio.restart_safe()
        studio._persist(studio.records[started.conversation_id])  # pyright: ignore[reportPrivateUsage]
        assert _rows(data_root)["x"][:2] == ("running", "native-x")
    finally:
        await studio.manager.shutdown()
        await studio.close()


@pytest.mark.asyncio
async def test_a_queued_turn_is_not_started_while_the_service_closes(
    data_root: Path, tmp_path: Path
) -> None:
    studio = Conversations(InvocationManager(), data_root)
    try:
        started = studio.start_task(
            InvocationRequest("claude", "quick x", tmp_path),
            None,
            None,
            manager_session_id="chat-1",
        )
        await studio.collab.send_to_agent(
            invocation_id=started.invocation_id,
            mode="queue",
            manager_session_id="chat-1",
            message="next y",
        )
        studio.manager.begin_shutdown()
        await asyncio.gather(*studio.collectors)
        assert studio.collab.queue.pending_count(started.invocation_id) == 0
        assert {key: row[0] for key, row in _rows(data_root).items()} == {"x": "succeeded"}
    finally:
        await studio.manager.shutdown()
        await studio.close()


def _save_task(db: Database, root: Path, name: str, workspace: str, **fields: object) -> None:
    task = TaskRecord.model_validate(
        {
            "id": name,
            "provider": "claude",
            "model": "",
            "cwd": str(root),
            "prompt": name,
            "session_id": f"native-{name}",
            "isolation_id": "wt-1",
            "isolation_path": str(root),
            **fields,
        }
    )
    state = Conversation(id=name, title=name, kind="task", manager_session=workspace, tasks=[task])
    Record.create(db, root / "locks", state).release()


def test_a_worktree_clue_follows_its_latest_task_and_that_tasks_workspace(tmp_path: Path) -> None:
    item = IsolatedListItem("wt-1", "/w", "/w", "b", "0", "ready", False, "2026")
    cut = {"status": "cancelled", "error": "host_closed: x"}
    db = Database(tmp_path)

    def clue(workspace: str) -> tuple[object, object]:
        conversations = cast(Conversations, SimpleNamespace(db=db))
        [payload] = isolated_item_payloads(conversations, [item], workspace)
        return payload.get("interrupted_reason"), payload.get("session_id")

    try:
        _save_task(db, tmp_path, "one", "s-a", time="2026-01-01T00:00:00+00:00", **cut)
        assert clue("s-a") == ("host_closed", "native-one")
        # Another chat worked in the same directory and was cut short: its session stays its own.
        _save_task(db, tmp_path, "two", "s-b", time="2026-01-02T00:00:00+00:00", **cut)
        assert clue("s-a") == ("host_closed", None)
        assert clue("s-b") == ("host_closed", "native-two")
        # Whoever finishes work there last settles the clue for everyone.
        _save_task(
            db, tmp_path, "three", "s-c", time="2026-01-03T00:00:00+00:00", status="succeeded"
        )
        assert clue("s-a") == clue("s-b") == (None, None)
    finally:
        db.close()


def test_damaged_isolation_fields_give_no_clue_instead_of_failing(tmp_path: Path) -> None:
    db = Database(tmp_path)
    try:
        _save_task(
            db,
            tmp_path,
            "one",
            "s-a",
            time="2026-01-01T00:00:00+00:00",
            status="cancelled",
            error="host_closed: x",
        )
        connection = sqlite3.connect(db.path)
        connection.execute(
            "UPDATE tasks SET body = json_set(body, '$.isolation_id', json('[1]'), "
            "'$.isolation_path', 7)"
        )
        connection.commit()
        connection.close()
        [row] = db.summaries()
        assert row.interrupted is not None
        assert (row.interrupted.isolation_id, row.interrupted.isolation_path) == (None, None)
        assert db.interrupted_isolations(["wt-1"]) == {}
    finally:
        db.close()


@pytest.mark.parametrize(
    ("provider", "event", "session"),
    [
        ("claude", {"type": "system", "session_id": "s"}, "s"),
        ("codebuddy", {"type": "system", "session_id": "s"}, "s"),
        ("claude", {"type": "system", "session_id": " "}, None),
        ("antigravity", {"event": "init", "conversation_id": "s"}, "s"),
        ("codex", {"type": "thread.started", "thread_id": "s"}, "s"),
        ("codex", {"type": "item.completed", "thread_id": "s"}, None),
        ("deepseek", {"type": "session", "sessionId": "s"}, "s"),
        ("pi", {"type": "session", "id": "s"}, "s"),
        ("pi", {"type": "message_end", "id": "s"}, None),
        ("zcode", {"type": "session", "session_id": "s"}, "s"),
        ("grok", {"type": "text", "data": "s"}, None),
    ],
)
def test_event_session_id_reads_each_native_stream(
    provider: str, event: dict[str, object], session: str | None
) -> None:
    assert get_adapter(provider).event_session_id(event) == session
