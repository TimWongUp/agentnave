"""The Codex app-server bridge: one thread over turns, sent what `codex exec` sends."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from fake_cli import write_fake_cli

from agentnave.adapters import codex
from agentnave.adapters import codex_app_server as bridge
from agentnave.adapters.codex_app_server import cancelled_elicitation, warning
from agentnave.core import InvocationManager
from agentnave.models import InvocationRequest, InvocationResult, InvocationStatus, ProviderOption
from agentnave.timeline import Update

# A stand-in for `codex app-server`: logs what it is sent and answers like the real protocol. A
# started thread's approval and reviewer come from its --config overrides; a resumed thread's from
# thread/resume, else what the session saved (on-request, user). As in Codex 0.180, archiving moves
# the rollout file and unloads the thread, and an archived thread does not resume.
_APP_SERVER = """
import json, os, pathlib, sys, time
log = os.environ["FAKE_CODEX_LOG"]
def record(value):
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(value) + "\\n")
def out(value):
    sys.stdout.write(json.dumps(value) + "\\n")
    sys.stdout.flush()
record({"argv": sys.argv[1:], "pid": os.getpid(), "cwd": os.getcwd()})
settings = dict(arg.split("=", 1) for arg in sys.argv[2:] if "=" in arg)
thread, turns, pending = None, 0, None
home = pathlib.Path(os.environ["CODEX_HOME"])
def rollout(thread, archived):
    folder = home / ("archived_sessions" if archived else "sessions/2026/01/01")
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"rollout-1-{thread}.jsonl"
def fail(text, code=-32600):
    out({"id": message["id"], "error": {"code": code, "message": text}})
for line in sys.stdin:
    message = json.loads(line)
    record(message)
    method = message.get("method")
    if method == "initialize":
        if os.environ.get("FAKE_CODEX_FAIL_INIT") or os.path.exists(log + ".fail-init"):
            out({"id": message["id"], "error": {"code": -1, "message": "not signed in"}})
        else:
            out({"id": message["id"], "result": {}})
    elif method == "initialized" and os.environ.get("FAKE_CODEX_RULES_ERROR"):
        out({"method": "configWarning", "params": {
            "summary": "Error parsing rules; custom rules not applied.", "details": "bad.rules"}})
    elif method == "thread/start":
        thread = f"thread-{os.getpid()}"
        rollout(thread, False).touch()
        params = message["params"]
        approval = os.environ.get("FAKE_CODEX_ALLOWED_APPROVAL") or params.get(
            "approvalPolicy") or json.loads(settings.get("approval_policy", '"on-request"'))
        reviewer = os.environ.get("FAKE_CODEX_REVIEWER") or json.loads(
            settings.get("approvals_reviewer", '"user"'))
        out({"method": "thread/started", "params": {"thread": {"id": thread}}})
        out({"id": message["id"], "result": {"thread": {"id": thread},
             "model": params.get("model", "native-start"), "reasoningEffort": "high",
             "approvalPolicy": approval, "approvalsReviewer": reviewer}})
    elif method == "thread/resume":
        params = message["params"]
        if rollout(params["threadId"], True).exists():
            fail(f"session {params['threadId']} is archived. Run `codex unarchive "
                 f"{params['threadId']}` to unarchive it first.")
            continue
        if os.environ.get("FAKE_CODEX_FAIL_RESUME"):
            fail("cannot resume")
            continue
        thread = params["threadId"]
        if os.environ.get("FAKE_CODEX_BAD_RESUME"):
            out({"id": message["id"], "result": {}})
            continue
        out({"id": message["id"], "result": {"thread": {"id": thread},
             "model": params.get("model", "native-resume"), "reasoningEffort": None,
             "approvalPolicy": params.get("approvalPolicy", "on-request"),
             "approvalsReviewer": params.get("approvalsReviewer", "user")}})
    elif method == "thread/archive":
        if os.environ.get("FAKE_CODEX_EXIT_ARCHIVE"):
            break
        time.sleep(float(os.environ.get("FAKE_CODEX_SLOW_ARCHIVE", 0)))
        if os.environ.get("FAKE_CODEX_NO_ARCHIVE"):
            fail("unknown variant `thread/archive`")
        elif not os.environ.get("FAKE_CODEX_HANG_ARCHIVE"):
            target = message["params"]["threadId"]
            rollout(target, False).rename(rollout(target, True))
            thread = None
            out({"method": "thread/archived", "params": {"threadId": target}})
            out({"id": message["id"], "result": {}})
        if os.environ.get("FAKE_CODEX_EXIT_IDLE"):
            time.sleep(0.3)  # gone while idle, well after the turn ended
            break
    elif method == "thread/unarchive":
        target = message["params"]["threadId"]
        rollout(target, True).rename(rollout(target, False))
        out({"id": message["id"], "result": {"thread": {"id": target}}})
    elif method == "turn/start" and message["params"]["threadId"] != thread:
        fail("thread not found")
    elif method == "turn/start":
        turns += 1
        turn = f"turn-{turns}"
        pending = (turn, message["params"])
        started = {} if os.environ.get("FAKE_CODEX_NO_TURN_ID") else {"id": turn}
        out({"id": message["id"], "result": {"turn": started}})
        out({"method": "turn/started", "params": {"threadId": thread, "turn": {"id": turn}}})
        if not os.environ.get("FAKE_CODEX_STEER"):
            out({"id": "ask-1", "method": "item/commandExecution/requestApproval",
                 "params": {"threadId": thread, "turnId": turn, "itemId": "c1"}})
    elif method == "turn/steer":
        turn, _ = pending
        params = message["params"]
        assert params["threadId"] == thread and params["expectedTurnId"] == turn
        text = params["input"][0]["text"]
        for phase, reply in (("commentary", "working"), ("final_answer", text)):
            out({"method": "item/completed", "params": {
                "threadId": thread, "turnId": turn, "item": {
                    "type": "agentMessage", "id": phase, "phase": phase, "text": reply}}})
        # Deliver the notification first to exercise the bridge's ACK ordering barrier.
        out({"method": "turn/completed", "params": {
            "threadId": thread, "turn": {"id": turn, "status": "completed"}}})
        time.sleep(0.05)
        if text == "reject":
            out({"id": message["id"], "error": {
                "code": -32600, "message": "no active turn to steer"}})
        else:
            out({"id": message["id"], "result": {"turnId": turn}})
        pending = None
    elif "id" in message and "method" not in message and pending is not None:
        turn, params = pending
        base = {"threadId": thread, "turnId": turn}
        if os.environ.get("FAKE_CODEX_REROUTE"):
            for target in ({"toModel": "served"}, {"threadId": "child", "toModel": "child"},
                           {"turnId": "old", "toModel": "old"}, {"toModel": "<synthetic>"}):
                out({"method": "model/rerouted", "params": {**base, **target}})
        if os.environ.get("FAKE_CODEX_TIMELINE"):
            for target in ({"turnId": "stale"}, {"threadId": "elsewhere"}, {}):
                out({"method":"item/agentMessage/delta","params":{**base,**target,"itemId":"m1","delta":"partial"}})
            for item in ({"type":"reasoning","id":"think","text":"private"},
                         {"type":"mcpToolCall","id":"call","tool":"read","arguments":{"value":"private"}},
                         {"type":"fileChange","id":"file","changes":[{"path":"demo.py","kind":{"type":"update"},"diff":"private"}]}):
                out({"method":"item/completed", "params":{**base,"item":item}})
            out({"method":"thread/tokenUsage/updated","params":{**base,"tokenUsage":{"last":{"inputTokens":42}}}})
        command = {"type": "commandExecution", "id": "c1", "command": "ls",
                   "aggregatedOutput": "x" * 1000}
        out({"method": "item/started", "params": {**base, "item": {**command, "status": "inProgress"}}})
        out({"method": "item/completed", "params": {**base, "item": {**command, "status": "declined"}}})
        out({"method": "item/completed", "params": {"threadId": "subagent", "turnId": "t",
             "item": {"type": "agentMessage", "id": "m0", "text": "not this thread"}}})
        text = f"{os.getpid()}:{turns}:{params.get('model')}:{params.get('effort')}"
        out({"method": "item/completed", "params": {**base,
             "item": {"type": "agentMessage", "id": "m1", "text": text}}})
        out({"method": "turn/completed", "params": {"threadId": thread,
             "turn": {"id": turn, "status": os.environ.get("FAKE_CODEX_STATUS", "completed"),
                      "items": []}}})
        pending = None
        if os.environ.get("FAKE_CODEX_ORPHAN_STDOUT"):
            import subprocess
            subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"],
                             stdin=subprocess.DEVNULL)
            break  # gone, while what it started still holds its stdout
"""


@pytest.fixture
def fake_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_fake_cli(bin_dir, "codex", _APP_SERVER)
    monkeypatch.setattr(codex, "_DESKTOP_CODEX_PATHS", ())
    monkeypatch.setattr(codex, "_WINDOWS_DESKTOP_CODEX_PATHS", ())
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    (tmp_path / "codex-home").mkdir()  # appearing mid-run, it would count as a config change
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    log = tmp_path / "app-server.jsonl"
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    return log


def _logged(log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _sent(log: Path, method: str) -> list[dict[str, Any]]:
    return [
        cast(dict[str, Any], entry["params"])
        for entry in _logged(log)
        if entry.get("method") == method
    ]


async def _codex(
    manager: InvocationManager,
    tmp_path: Path,
    prompt: str,
    session_id: str | None = None,
    options: dict[str, ProviderOption] | None = None,
) -> InvocationResult:
    request = InvocationRequest(
        "codex",
        prompt,
        tmp_path,
        session_id=session_id,
        provider_options=options
        if options is not None
        else {"model": "gpt-test", "effort": "low", "approve_for_me": True},
    )
    result = await manager.wait(manager.start(request), 30)
    assert result is not None
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("keep_alive", [True, False])
async def test_codex_bridge_steer_ack_order_idle_and_one_shot(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keep_alive: bool
) -> None:
    monkeypatch.setenv("FAKE_CODEX_STEER", "1")
    adapter = codex.CodexAdapter()
    prepared = adapter.prepare(
        InvocationRequest("codex", "first", tmp_path, provider_options={"approve_for_me": True})
    )
    assert prepared.unkept is not None
    command = prepared if keep_alive else prepared.unkept
    assert command.keep_stdin_open
    assert ("--keep-alive" if keep_alive else "--one-shot") in command.argv
    process = await asyncio.create_subprocess_exec(
        *command.argv, cwd=tmp_path, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
    )
    stdin, stdout = process.stdin, process.stdout
    assert stdin is not None and stdout is not None and command.stdin is not None

    async def event() -> dict[str, Any]:
        line = await asyncio.wait_for(stdout.readline(), 5)
        assert line
        return json.loads(line)

    try:
        stdin.write(command.stdin)
        start = await event()
        assert start["type"] == "thread.started"
        assert (await event())["type"] == "turn.started"
        stdin.write(adapter.encode_steer("stale", steer_id="stale", turn_seq=2))
        assert await event() == {
            "type": "agentnave_steer_ack",
            "steer_id": "stale",
            "status": "rejected",
            "reason": "stale turn sequence",
        }
        text = "reject" if keep_alive else "steered final"
        stdin.write(adapter.encode_steer(text, steer_id="first", turn_seq=1))
        progress = (await event())["item"]
        assert (progress["text"], progress["phase"]) == ("working", "commentary")
        answer = (await event())["item"]
        assert (answer["text"], answer["phase"]) == (text, "final_answer")
        ack = await event()
        assert ack["type"] == "agentnave_steer_ack" and ack["steer_id"] == "first"
        if keep_alive:
            assert (ack["status"], ack["reason"]) == ("rejected", "no active turn to steer")
        else:
            assert (ack["status"], ack["provider_ref"]) == ("accepted", "turn-1")
        assert command.capture_line is not None
        assert command.capture_line(json.dumps(ack).encode()) == b""
        assert (await event())["type"] == "turn.completed"
        assert _sent(fake_codex, "turn/steer") == [
            {
                "threadId": start["thread_id"],
                "expectedTurnId": "turn-1",
                "input": [{"type": "text", "text": text, "text_elements": []}],
            }
        ]
        if keep_alive:
            stdin.write(adapter.encode_steer("idle", steer_id="idle", turn_seq=1))
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(stdout.read(1), 0.15)
            resumed = {"session_id": start["thread_id"], "cwd": str(tmp_path), "prompt": "second"}
            stdin.write(json.dumps(resumed).encode() + b"\n")
            assert (await event())["type"] == "thread.started"
            assert (await event())["type"] == "turn.started"
            stdin.write(adapter.encode_steer("second answer", steer_id="second", turn_seq=2))
            assert (await event())["item"]["text"] == "working"
            assert (await event())["item"]["text"] == "second answer"
            assert (await event())["provider_ref"] == "turn-2"
            assert (await event())["type"] == "turn.completed"
            stdin.close()
        assert await asyncio.wait_for(process.wait(), 5) == 0
        assert await stdout.read() == b""
    finally:
        stdin.close()
        if process.returncode is None:
            process.kill()
            await process.wait()


@pytest.mark.asyncio
@pytest.mark.parametrize("run_kind", ["warm", "config", "isolated", "cold_resume"])
async def test_codex_manager_steers_and_keeps_final_answer(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_kind: str
) -> None:
    monkeypatch.setenv("FAKE_CODEX_STEER", "1")
    manager = InvocationManager()
    request = InvocationRequest(
        "codex",
        "first",
        tmp_path,
        provider_options={} if run_kind == "config" else {"approve_for_me": True},
    )
    try:
        session_id = "thread-existing" if run_kind == "cold_resume" else None
        for seq in range(1, 3 if run_kind == "warm" else 2):
            invocation_id = manager.start(
                replace(request, session_id=session_id), isolated=run_kind == "isolated"
            )
            async with asyncio.timeout(15):
                while True:
                    snapshot = manager.snapshot(invocation_id)
                    if (
                        snapshot.last_activity is not None
                        and snapshot.last_activity.event_type == "turn.started"
                    ):
                        break
                    listing = next(
                        item
                        for item in manager.list_invocations()
                        if item.invocation_id == invocation_id
                    )
                    if listing.status is not None:
                        pytest.fail(
                            f"invocation ended before turn.started: "
                            f"status={listing.status}, error={listing.error}"
                        )
                    await asyncio.sleep(0.01)
            expected = "native-resume" if run_kind == "cold_resume" else "native-start"
            assert manager.reported_model(invocation_id) == expected
            ack = await manager.steer(invocation_id, f"final {seq}")
            assert ack["provider_ref"] == f"turn-{seq}"
            assert ack["delivery_status"] == "delivered_to_runtime"
            result = await manager.wait(invocation_id, 5)
            assert result is not None and result.status is InvocationStatus.SUCCEEDED
            assert result.output == f"final {seq}"
            assert result.reported_model == expected
            session_id = result.session_id
        assert len([item for item in _logged(fake_codex) if "argv" in item]) == 1
        for method in ("thread/start", "thread/resume", "turn/start"):
            assert all("model" not in p and "effort" not in p for p in _sent(fake_codex, method))
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_codex_reroute_only_changes_the_current_turn(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CODEX_REROUTE", "1")
    manager = InvocationManager()
    try:
        result = await _codex(manager, tmp_path, "reroute", options={})
        assert result.reported_model == "served"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_codex_warm_override_does_not_claim_the_original_thread_model(
    fake_codex: Path, tmp_path: Path
) -> None:
    manager = InvocationManager()
    try:
        first = await _codex(manager, tmp_path, "first")
        assert first.reported_model == "gpt-test"
        second = await _codex(
            manager,
            tmp_path,
            "second",
            first.session_id,
            {"model": "other", "effort": "high", "approve_for_me": True},
        )
        assert second.output == first.output.split(":")[0] + ":2:other:high"
        assert second.reported_model is None  # No rollout in this fixture.
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_codex_fast_is_sent_per_turn_and_a_resume_turns_it_on_or_off(
    fake_codex: Path, tmp_path: Path
) -> None:
    base: dict[str, ProviderOption] = {"model": "gpt-test", "approve_for_me": True}
    manager = InvocationManager()
    try:
        first = await _codex(manager, tmp_path, "plain", options=base)
        for fast in (True, False):
            await _codex(manager, tmp_path, "go", first.session_id, {**base, "fast": fast})
        await _codex(manager, tmp_path, "plain again", first.session_id, base)
    finally:
        await manager.shutdown()
    tiers = [turn.get("serviceTierForTurn", "absent") for turn in _sent(fake_codex, "turn/start")]
    assert tiers == ["absent", "priority", "default", "absent"]
    # Never the sticky field: it would stay with the thread after AgentNave's turn.
    assert '"serviceTier"' not in fake_codex.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_codex_observation_is_not_a_second_result(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CODEX_TIMELINE", "1")
    manager = InvocationManager()
    updates: list[Update] = []
    try:
        handle = manager.start(
            InvocationRequest("codex", "go", tmp_path, provider_options={"approve_for_me": True})
        )
        manager.observe_timeline(handle, lambda update, _: updates.append(update))
        result = await manager.wait(handle, 15)
        assert result and result.status == InvocationStatus.SUCCEEDED
        assert "partial" not in result.output and "partial" not in str(result.progress_heads)
        assert [u.data["text"] for u in updates if u.kind == "assistant"] == [
            "partial",
            result.output,
        ]
        assert "private" not in repr(updates)
        assert any(u.kind == "file" and u.data["path"] == "demo.py" for u in updates)
        assert any(u.kind == "usage" and u.data["input_tokens"] == 42 for u in updates)
        assert any(u.kind == "thinking" for u in updates)
        assert {u.data["category"] for u in updates if u.kind == "tool"} == {
            "mcp",
            "command",
            "file",
        }
        [init] = _sent(fake_codex, "initialize")
        excluded = init["capabilities"]["optOutNotificationMethods"]
        assert "item/agentMessage/delta" not in excluded
        assert {
            "item/commandExecution/outputDelta",
            "item/reasoning/textDelta",
            "turn/diff/updated",
        } <= set(excluded)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_codex_turns_share_one_app_server_thread(fake_codex: Path, tmp_path: Path) -> None:
    manager = InvocationManager()
    try:
        first = await _codex(manager, tmp_path, "first")
        assert first.status is InvocationStatus.SUCCEEDED, first
        pid, turn, model, effort = first.output.split(":")
        assert (turn, model, effort) == ("1", "gpt-test", "low")
        assert first.session_id == f"thread-{pid}"
        second = await _codex(manager, tmp_path, "second", first.session_id)
        assert second.status is InvocationStatus.SUCCEEDED, second
        assert second.output.split(":")[:2] == [pid, "2"]
        assert second.session_id == first.session_id
    finally:
        await manager.shutdown()

    logged = _logged(fake_codex)
    launches = [entry for entry in logged if "argv" in entry]
    # Started in the task's directory with the config overrides `codex exec --approve-for-me` adds.
    assert [(entry["argv"], entry["cwd"]) for entry in launches] == [
        (
            [
                "app-server",
                "--config",
                'approvals_reviewer="auto_review"',
                "--config",
                'approval_policy="on-request"',
                "--config",
                'sandbox_mode="workspace-write"',
            ],
            os.path.realpath(tmp_path),
        )
    ]
    methods = [entry.get("method") for entry in logged if "argv" not in entry]
    assert methods.count("initialize") == methods.count("thread/start") == 1
    assert methods.count("turn/start") == 2
    # As exec sends them: no cwd and no permissions on thread/start, which leaves them to the
    # config; every turn sends the cwd and the approval policy the thread resolved.
    (start,) = _sent(fake_codex, "thread/start")
    assert start == {
        "ephemeral": False,
        "historyMode": "paginated",
        "threadSource": "subagent",
        "model": "gpt-test",
    }
    turn_starts = _sent(fake_codex, "turn/start")
    for turn_start in turn_starts:
        assert set(turn_start) == {
            "threadId",
            "turnTrigger",
            "input",
            "cwd",
            "approvalPolicy",
            "model",
            "effort",
        }
        assert (turn_start["cwd"], turn_start["approvalPolicy"]) == (str(tmp_path), "on-request")
        assert turn_start["threadId"] == first.session_id
        (text_input,) = turn_start["input"]
        assert text_input["type"] == "text" and text_input["text_elements"] == []
    first_turn, second_turn = turn_starts
    body, note = cast(str, first_turn["input"][0]["text"]).split("\n\n---\nAgentNave · Worker\n")
    assert body == "first"
    assert "Stay within the task and existing permissions." in note
    assert "No delegation, meetings, handoff or AgentNave MCP." in note
    assert "Don't write to user shared memory." in note
    assert "No native question tools." in note
    assert second_turn["input"][0]["text"] == "second"
    # The approval request was refused, never approved.
    replies = [entry for entry in logged if entry.get("id") == "ask-1"]
    assert len(replies) == 2 and all("error" in reply for reply in replies)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("option", "reviewer", "thread", "approval"),
    [
        # exec asks for nothing unless the resolved reviewer is auto review.
        ("approve_for_me", "user", {}, "never"),
        # --dangerously-bypass-approvals-and-sandbox: exec's harness overrides; each turn sends
        # the policy the thread resolved them to, here what requirements allow.
        (
            "dangerously_bypass_approvals_and_sandbox",
            "auto_review",
            {"approvalPolicy": "never", "sandbox": "danger-full-access"},
            "on-request",
        ),
    ],
)
async def test_codex_threads_and_turns_carry_execs_permission_fields(
    fake_codex: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    option: str,
    reviewer: str,
    thread: dict[str, object],
    approval: str,
) -> None:
    monkeypatch.setenv("FAKE_CODEX_REVIEWER", reviewer)
    if option == "dangerously_bypass_approvals_and_sandbox":
        monkeypatch.setenv("FAKE_CODEX_ALLOWED_APPROVAL", "on-request")
    manager = InvocationManager()
    try:
        result = await _codex(manager, tmp_path, "work", options={option: True})
        assert result.status is InvocationStatus.SUCCEEDED, result
    finally:
        await manager.shutdown()
    (start,) = _sent(fake_codex, "thread/start")
    assert start == {
        "ephemeral": False,
        "historyMode": "paginated",
        "threadSource": "subagent",
        **thread,
    }
    (turn_start,) = _sent(fake_codex, "turn/start")
    assert "sandboxPolicy" not in turn_start and "approvalsReviewer" not in turn_start
    assert turn_start["approvalPolicy"] == approval


def _launches(log: Path) -> list[list[str]]:
    return [entry["argv"] for entry in _logged(log) if "argv" in entry]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "permissions", "argv"),
    [
        # Fixed permissions are sent again, replacing what the session saved.
        (
            {"model": "gpt-test", "approve_for_me": True},
            {
                "approvalPolicy": "on-request",
                "approvalsReviewer": "auto_review",
                "sandbox": "workspace-write",
            },
            [
                "app-server",
                "--config",
                'approvals_reviewer="auto_review"',
                "--config",
                'approval_policy="on-request"',
                "--config",
                'sandbox_mode="workspace-write"',
            ],
        ),
        (
            {"model": "gpt-test", "dangerously_bypass_approvals_and_sandbox": True},
            {"approvalPolicy": "never", "sandbox": "danger-full-access"},
            ["app-server"],
        ),
        # Otherwise the session keeps its saved permissions, but for a sandbox the caller set.
        ({"model": "gpt-test"}, {}, ["app-server"]),
        (
            {"model": "gpt-test", "sandbox": "read-only"},
            {"sandbox": "read-only"},
            ["app-server", "--config", 'sandbox_mode="read-only"'],
        ),
    ],
)
async def test_codex_resume_without_a_kept_process_resumes_on_a_new_app_server(
    fake_codex: Path,
    tmp_path: Path,
    options: dict[str, ProviderOption],
    permissions: dict[str, object],
    argv: list[str],
) -> None:
    manager = InvocationManager()
    try:
        result = await _codex(manager, tmp_path, "resume", "thread-earlier", options)
        assert result.status is InvocationStatus.SUCCEEDED, result
        assert result.session_id == "thread-earlier"
        assert result.output.split(":")[1:3] == ["1", "gpt-test"]
        # The process ends with the turn: the next resume starts another one.
        again = await _codex(manager, tmp_path, "again", "thread-earlier", options)
        assert again.status is InvocationStatus.SUCCEEDED, again
    finally:
        await manager.shutdown()
    assert _launches(fake_codex) == [argv, argv]
    assert "thread/start" not in [entry.get("method") for entry in _logged(fake_codex)]
    resumes = _sent(fake_codex, "thread/resume")
    assert resumes == 2 * [
        {"threadId": "thread-earlier", **permissions, "excludeTurns": True, "model": "gpt-test"}
    ]
    # As exec resume sends it: the thread keeps its saved cwd, and only auto review asks.
    approval = "on-request" if "approvalsReviewer" in permissions else "never"
    for turn_start in _sent(fake_codex, "turn/start"):
        assert "cwd" not in turn_start and turn_start["approvalPolicy"] == approval


@pytest.mark.asyncio
async def test_codex_unfixed_permissions_run_an_app_server_that_is_not_kept(
    fake_codex: Path, tmp_path: Path
) -> None:
    manager = InvocationManager()
    try:
        first = await _codex(manager, tmp_path, "first", options={"effort": "low"})
        assert first.status is InvocationStatus.SUCCEEDED, first
        second = await _codex(manager, tmp_path, "second", first.session_id, {"effort": "low"})
        assert second.status is InvocationStatus.SUCCEEDED, second
        assert second.session_id == first.session_id
        assert second.output.split(":")[0] != first.output.split(":")[0]
    finally:
        await manager.shutdown()
    assert _launches(fake_codex) == [["app-server"], ["app-server"]]
    # No permission fields: the app-server resolves them from its config layers.
    (start,) = _sent(fake_codex, "thread/start")
    assert start == {"ephemeral": False, "historyMode": "paginated", "threadSource": "subagent"}
    # Refused as archived, then sent again once the thread is unarchived.
    resumes = _sent(fake_codex, "thread/resume")
    assert resumes == 2 * [{"threadId": first.session_id, "excludeTurns": True}]
    first_turn, second_turn = _sent(fake_codex, "turn/start")
    assert first_turn["cwd"] == str(tmp_path) and "cwd" not in second_turn
    assert first_turn["approvalPolicy"] == second_turn["approvalPolicy"] == "never"


@pytest.mark.asyncio
async def test_codex_app_server_exiting_between_turns_is_not_reused(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CODEX_EXIT_IDLE", "1")
    manager = InvocationManager()
    try:
        first = await _codex(manager, tmp_path, "first")
        assert first.status is InvocationStatus.SUCCEEDED, first
        await asyncio.sleep(1.5)
        second = await _codex(manager, tmp_path, "second", first.session_id)
        assert second.status is InvocationStatus.SUCCEEDED, second
        assert second.output.split(":")[0] != first.output.split(":")[0]
    finally:
        await manager.shutdown()
    assert len(_launches(fake_codex)) == 2
    assert [resume["threadId"] for resume in _sent(fake_codex, "thread/resume")] == [
        first.session_id,
        first.session_id,
    ]


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="needs a directory it may not search"
)
async def test_codex_dispatch_runs_when_a_config_path_cannot_be_read(
    fake_codex: Path, tmp_path: Path
) -> None:
    git = tmp_path / ".git"
    git.mkdir()
    (git / "HEAD").write_text("ref")
    git.chmod(0)
    manager = InvocationManager()
    try:
        result = await _codex(manager, tmp_path, "work")
    finally:
        git.chmod(0o755)
        await manager.shutdown()
    assert result.status is InvocationStatus.SUCCEEDED, result


@pytest.mark.asyncio
async def test_codex_app_server_gone_with_its_stdout_held_is_not_reused(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CODEX_ORPHAN_STDOUT", "1")
    manager = InvocationManager()
    try:
        first = await _codex(manager, tmp_path, "first")
        assert first.status is InvocationStatus.SUCCEEDED, first
        await asyncio.sleep(2)
        second = await _codex(manager, tmp_path, "second", first.session_id)
    finally:
        await manager.shutdown()
    assert second.status is InvocationStatus.SUCCEEDED, second
    assert [resume["threadId"] for resume in _sent(fake_codex, "thread/resume")] == [
        first.session_id
    ]


@pytest.mark.asyncio
async def test_codex_rules_that_do_not_parse_fail_before_a_turn(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CODEX_RULES_ERROR", "1")
    manager = InvocationManager()
    try:
        result = await _codex(manager, tmp_path, "work")
    finally:
        await manager.shutdown()
    assert result.status is InvocationStatus.FAILED
    assert result.error is not None and "Error loading rules" in result.error.message
    assert not _sent(fake_codex, "turn/start")


@pytest.mark.asyncio
async def test_codex_isolated_run_does_not_keep_its_app_server(
    fake_codex: Path, tmp_path: Path
) -> None:
    manager = InvocationManager()
    request = InvocationRequest(
        "codex", "work", tmp_path, provider_options={"approve_for_me": True}
    )
    try:
        result = await manager.wait(manager.start(request, isolated=True), 30)
        assert result is not None and result.status is InvocationStatus.SUCCEEDED, result
        again = await _codex(
            manager, tmp_path, "again", result.session_id, {"approve_for_me": True}
        )
        assert again.status is InvocationStatus.SUCCEEDED, again
    finally:
        await manager.shutdown()
    assert [argv[0] for argv in _launches(fake_codex)] == ["app-server", "app-server"]
    assert [resume["threadId"] for resume in _sent(fake_codex, "thread/resume")] == [
        result.session_id,
        result.session_id,
    ]


@pytest.mark.asyncio
async def test_codex_turn_without_id_fails(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CODEX_NO_TURN_ID", "1")
    manager = InvocationManager()
    try:
        result = await _codex(manager, tmp_path, "first")
    finally:
        await manager.shutdown()
    assert result.status is InvocationStatus.FAILED
    assert result.error is not None and "no turn id" in result.error.message


@pytest.mark.asyncio
async def test_codex_handshake_failure_is_reported_not_retried(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CODEX_FAIL_INIT", "1")
    manager = InvocationManager()
    try:
        result = await _codex(manager, tmp_path, "first")
    finally:
        await manager.shutdown()
    assert result.status is InvocationStatus.FAILED
    assert result.error is not None
    assert "initialize failed: not signed in" in result.error.message
    assert len([entry for entry in _logged(fake_codex) if "argv" in entry]) == 1


@pytest.mark.parametrize("method", ["turn/start", "turn/steer"])
def test_missing_rpc_reply_times_out(method: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge, "STEER_TIMEOUT", 0.05)
    monkeypatch.setattr(bridge, "RPC_TIMEOUT", 0.1)
    connection = bridge.Connection([sys.executable, "-c", "import sys; sys.stdin.read()"])
    watchdog = threading.Timer(5, connection.process.kill)
    watchdog.start()
    try:
        with pytest.raises(TimeoutError, match=method):
            connection.request(method, {})
    finally:
        watchdog.cancel()
        connection.close()


@pytest.mark.parametrize("reply", ["late", "empty", "timeout"])
def test_end_turn_bounds_steer_without_false_ack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: str
) -> None:
    started, release = threading.Event(), threading.Event()
    workers: list[threading.Thread] = []
    events: list[dict[str, Any]] = []

    class FakeConnection(bridge.Connection):
        def __init__(self) -> None:
            pass

        def request(
            self, method: str, params: dict[str, Any], *, timeout: float | None = None
        ) -> dict[str, Any]:
            workers.append(threading.current_thread())
            started.set()
            if reply == "timeout":
                raise TimeoutError
            if reply == "empty":
                return {}
            release.wait(5)
            return {"turnId": "turn-1"}

    monkeypatch.setattr(bridge, "END_TURN_TIMEOUT", 0.05)
    monkeypatch.setattr(bridge, "emit", events.append)
    source = tmp_path / "input"
    source.write_bytes(b"{}\n")
    with source.open("rb") as stream:
        monkeypatch.setattr(sys, "stdin", stream)
        inputs = bridge.TurnInput()
        assert inputs.read_turn() == {}
        assert inputs.read_turn() is None
    inputs.set_target(FakeConnection(), "thread", "turn-1")
    inputs._steer({"turn_seq": 1, "steer_id": "s", "message": "hello"})  # pyright: ignore[reportPrivateUsage]
    assert started.wait(2)
    closer = threading.Thread(target=inputs.end_turn)
    closer.start()
    try:
        closer.join(1)
        assert not closer.is_alive()
    finally:
        release.set()
        workers[0].join(2)
    assert not workers[0].is_alive()
    assert events == []


def test_config_warnings_are_reported_as_exec_reports_them() -> None:
    config = {"method": "configWarning", "params": {"summary": "downgraded", "details": "why"}}
    assert warning(config, "t") == "downgraded (why)"
    assert warning({"method": "warning", "params": {"message": "m"}}, "t") == "m"
    assert (
        warning({"method": "warning", "params": {"threadId": "other", "message": "m"}}, "t") is None
    )


def test_elicitation_is_cancelled_as_non_interactive_for_tool_approvals() -> None:
    approval = {"mode": "form", "_meta": {"codex_approval_kind": "mcp_tool_call"}}
    assert cancelled_elicitation(approval) == {
        "action": "cancel",
        "content": None,
        "_meta": {"codex_approval_cancellation_reason": "non_interactive"},
    }
    assert cancelled_elicitation({"mode": "form"}) == {"action": "cancel", "content": None}


def test_codex_early_steer_bundled_with_turn_rejects_promptly(
    fake_codex: Path, tmp_path: Path
) -> None:
    """A steer frame arriving right behind the turn line must be explicitly rejected, not dropped."""
    import subprocess
    import sys

    from agentnave.adapters.codex import CodexAdapter

    bridge = Path(__file__).resolve().parents[1] / "src/agentnave/adapters/codex_app_server.py"
    turn = {"session_id": None, "cwd": str(tmp_path), "prompt": "work"}
    early_steer = {
        "type": "agentnave_steer",
        "steer_id": "early-1",
        "turn_seq": 1,
        "message": "too early",
    }
    payload = json.dumps(turn) + "\n" + json.dumps(early_steer) + "\n"
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            str(bridge),
            "--permissions",
            "bypass",
            "--one-shot",
            "--",
            CodexAdapter().executable_path(),
            "app-server",
        ],
        input=payload.encode("utf-8"),
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    events = [json.loads(line) for line in proc.stdout.decode("utf-8").splitlines() if line.strip()]
    acks = [ev for ev in events if ev.get("type") == "agentnave_steer_ack"]
    assert len(acks) == 1
    assert acks[0]["steer_id"] == "early-1"
    assert acks[0]["status"] == "rejected"
    assert events.index(acks[0]) < next(
        idx for idx, ev in enumerate(events) if ev.get("type") == "turn.completed"
    )


def _lifecycle(log: Path) -> list[str]:
    """The thread and turn requests sent, in order."""
    methods = [str(entry.get("method")) for entry in _logged(log)]
    return [method for method in methods if method.startswith(("thread/", "turn/"))]


def _rollouts(tmp_path: Path, folder: str) -> list[str]:
    return [path.name for path in (tmp_path / "codex-home" / folder).rglob("rollout-*")]


_APPROVE: dict[str, ProviderOption] = {"approve_for_me": True}


@pytest.mark.asyncio
async def test_codex_warm_turns_archive_the_thread_and_reload_it(
    fake_codex: Path, tmp_path: Path
) -> None:
    manager = InvocationManager()
    session_id = None
    try:
        for turn in ("1", "2", "3"):
            result = await _codex(manager, tmp_path, "go", session_id, _APPROVE)
            assert result.status is InvocationStatus.SUCCEEDED, result
            assert result.output.split(":")[1] == turn
            session_id = result.session_id
            # Already archived when the result is out, not when the kept process ends.
            assert _rollouts(tmp_path, "sessions") == []
            assert _rollouts(tmp_path, "archived_sessions") == [f"rollout-1-{session_id}.jsonl"]
    finally:
        await manager.shutdown()
    assert len(_launches(fake_codex)) == 1  # archiving did not make the kept process stale
    again = ["thread/unarchive", "thread/resume", "turn/start", "thread/archive"]
    assert _lifecycle(fake_codex) == [
        "thread/start",
        "turn/start",
        "thread/archive",
        *again,
        *again,
    ]
    for resume in _sent(fake_codex, "thread/resume"):
        assert resume == {
            "threadId": session_id,
            "approvalPolicy": "on-request",
            "approvalsReviewer": "auto_review",
            "sandbox": "workspace-write",
            "excludeTurns": True,
        }


@pytest.mark.asyncio
async def test_codex_cold_resume_unarchives_then_archives_again(
    fake_codex: Path, tmp_path: Path
) -> None:
    manager = InvocationManager()
    try:
        first = await _codex(manager, tmp_path, "first", options={})
        second = await _codex(manager, tmp_path, "second", first.session_id, {})
    finally:
        await manager.shutdown()
    assert second.status is InvocationStatus.SUCCEEDED, second
    assert second.session_id == first.session_id
    assert _lifecycle(fake_codex)[3:] == [
        "thread/resume",
        "thread/unarchive",
        "thread/resume",
        "turn/start",
        "thread/archive",
    ]
    assert _rollouts(tmp_path, "sessions") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("variable", "error"),
    [("FAKE_CODEX_FAIL_RESUME", "cannot resume"), ("FAKE_CODEX_BAD_RESUME", "no thread id")],
)
async def test_codex_failed_resume_after_unarchive_archives_again(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str, error: str
) -> None:
    manager = InvocationManager()
    try:
        first = await _codex(manager, tmp_path, "first", options={})
        monkeypatch.setenv(variable, "1")
        second = await _codex(manager, tmp_path, "second", first.session_id, {})
    finally:
        await manager.shutdown()
    assert second.status is InvocationStatus.FAILED
    assert second.error is not None and error in second.error.message
    assert _lifecycle(fake_codex)[-2:] == ["thread/resume", "thread/archive"]
    assert _rollouts(tmp_path, "sessions") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [{}, _APPROVE])
async def test_codex_never_archives_a_chat_found_unarchived(
    fake_codex: Path, tmp_path: Path, options: dict[str, ProviderOption]
) -> None:
    folder = tmp_path / "codex-home/sessions/2026/01/01"
    folder.mkdir(parents=True)
    (folder / "rollout-1-users-chat.jsonl").touch()
    manager = InvocationManager()
    try:
        for _ in range(2):
            result = await _codex(manager, tmp_path, "go", "users-chat", options)
            assert result.status is InvocationStatus.SUCCEEDED, result
    finally:
        await manager.shutdown()
    assert not {"thread/archive", "thread/unarchive"} & set(_lifecycle(fake_codex))
    assert _rollouts(tmp_path, "sessions") == ["rollout-1-users-chat.jsonl"]


@pytest.mark.asyncio
@pytest.mark.parametrize("variable", ["FAKE_CODEX_STATUS", "FAKE_CODEX_NO_TURN_ID"])
async def test_codex_failed_turn_still_archives_its_thread(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv(variable, "failed")
    manager = InvocationManager()
    try:
        result = await _codex(manager, tmp_path, "first")
    finally:
        await manager.shutdown()
    assert result.status is InvocationStatus.FAILED
    assert _lifecycle(fake_codex) == ["thread/start", "turn/start", "thread/archive"]
    assert _rollouts(tmp_path, "sessions") == []


@pytest.mark.asyncio
async def test_codex_without_thread_archive_still_completes_and_stays_warm(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CODEX_NO_ARCHIVE", "1")
    manager = InvocationManager()
    try:
        first = await _codex(manager, tmp_path, "first")
        second = await _codex(manager, tmp_path, "second", first.session_id)
    finally:
        await manager.shutdown()
    assert first.status is second.status is InvocationStatus.SUCCEEDED
    assert len(_launches(fake_codex)) == 1
    assert _lifecycle(fake_codex) == [
        "thread/start",
        *(["turn/start", "thread/archive"] * 2),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("variable", ["FAKE_CODEX_HANG_ARCHIVE", "FAKE_CODEX_EXIT_ARCHIVE"])
async def test_codex_app_server_lost_while_archiving_is_replaced_for_the_next_turn(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    """The result stands, and a resume right after it is not handed to a process on its way out."""
    script = tmp_path / "bridge" / "codex_app_server.py"
    script.parent.mkdir()
    script.write_text(
        "from agentnave.adapters import codex_app_server as bridge\n"
        "bridge.ARCHIVE_TIMEOUT = 0.5\n"
        "bridge.main()\n"
    )
    monkeypatch.setattr(codex, "__file__", str(script.with_name("codex.py")))
    monkeypatch.setenv(variable, "1")
    manager = InvocationManager()
    session_id = None
    try:
        for _ in range(3):
            result = await _codex(manager, tmp_path, "go", session_id)
            assert result.status is InvocationStatus.SUCCEEDED, result
            session_id = result.session_id
            assert len(manager._pool) == 1  # pyright: ignore[reportPrivateUsage]
    finally:
        await manager.shutdown()
    assert len(_launches(fake_codex)) == 3
    # Still AgentNave's own: each new app-server is asked to archive it again.
    again = ["thread/resume", "turn/start", "thread/archive"]
    assert _lifecycle(fake_codex) == [
        "thread/start",
        "turn/start",
        "thread/archive",
        *again,
        *again,
    ]


@pytest.mark.asyncio
async def test_codex_replacement_that_fails_to_initialize_is_sent_nothing_more(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CODEX_EXIT_ARCHIVE", "1")
    manager = InvocationManager()
    try:
        first = await _codex(manager, tmp_path, "first")
        Path(f"{fake_codex}.fail-init").touch()  # the kept bridge's environment is fixed
        second = await _codex(manager, tmp_path, "second", first.session_id)
    finally:
        await manager.shutdown()
    assert first.status is InvocationStatus.SUCCEEDED, first
    assert second.error is not None and "not signed in" in second.error.message
    assert len(_launches(fake_codex)) == 2
    assert _lifecycle(fake_codex) == ["thread/start", "turn/start", "thread/archive"]


def _bridge(*options: str) -> list[str]:
    script = str(Path(bridge.__file__))
    executable = codex.CodexAdapter().executable_path()
    argv = [sys.executable, "-I", script, "--permissions", "bypass", *options]
    return [*argv, "--", executable, "app-server"]


@pytest.mark.asyncio
async def test_codex_steer_arriving_while_archiving_is_rejected(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CODEX_SLOW_ARCHIVE", "1")
    process = await asyncio.create_subprocess_exec(
        *_bridge("--one-shot"), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
    )
    try:
        assert process.stdin is not None
        turn = {"session_id": None, "cwd": str(tmp_path), "prompt": "go"}
        process.stdin.write(json.dumps(turn).encode() + b"\n")
        async with asyncio.timeout(15):
            while not fake_codex.exists() or "thread/archive" not in fake_codex.read_text():
                await asyncio.sleep(0.01)
            process.stdin.write(
                codex.CodexAdapter().encode_steer("late", steer_id="late", turn_seq=1)
            )
            output, _ = await process.communicate()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    *_, ack, end = [json.loads(line) for line in output.splitlines()]
    assert (ack["type"], ack["status"]) == ("agentnave_steer_ack", "rejected")
    assert end["type"] == "turn.completed"


def test_nothing_follows_a_message_cut_off_while_it_was_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancel (SystemExit) in the middle of a long prompt leaves half a line in the pipe."""
    connection = bridge.Connection([sys.executable, "-c", "import sys; sys.stdin.read()"])
    written: list[bytes] = []

    class Pipe:
        def write(self, data: bytes) -> None:
            written.append(data[:5])
            raise SystemExit(143)

    stdin = connection.process.stdin
    try:
        with monkeypatch.context() as patch:
            patch.setattr(connection.process, "stdin", Pipe())
            with pytest.raises(SystemExit):
                connection.request("turn/start", {})
            connection.owned = "thread"
            assert bridge.archive_owned(connection) is False
            assert len(written) == 1
    finally:
        assert connection.process.stdin is stdin
        connection.close()


@pytest.mark.parametrize(
    ("message", "archived"),
    [
        ("session t-1 is archived. Run `codex unarchive t-1` to unarchive it first.", True),
        ("session t-1 is not archived", False),
        ("session t-2 is archived", False),
        ("cannot read /home/archived_sessions/t-1.jsonl", False),
    ],
)
def test_only_the_archived_thread_error_leads_to_unarchiving(message: str, archived: bool) -> None:
    sent: list[str] = []

    class FakeConnection(bridge.Connection):
        def __init__(self) -> None:
            self.owned = None

        def request(
            self, method: str, params: dict[str, Any], *, timeout: float | None = None
        ) -> dict[str, Any]:
            sent.append(method)
            if sent == ["thread/resume"]:
                raise bridge.RequestError(method, -32600, message)
            return {"thread": {"id": "t-1"}}

    connection = FakeConnection()
    turn = {"session_id": "t-1", "cwd": "", "prompt": ""}
    if archived:
        bridge.resume_thread(connection, turn, "bypass", None)
        assert sent == ["thread/resume", "thread/unarchive", "thread/resume"]
    else:
        with pytest.raises(bridge.RequestError):
            bridge.resume_thread(connection, turn, "bypass", None)
        assert sent == ["thread/resume"]
    assert connection.owned == ("t-1" if archived else None)


@pytest.mark.skipif(os.name != "posix", reason="Windows ends the Job Object without a signal")
@pytest.mark.parametrize("answers", [True, False])
def test_codex_cancelled_bridge_archives_while_the_app_server_answers(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answers: bool
) -> None:
    import subprocess

    monkeypatch.setenv("FAKE_CODEX_STEER", "1")  # the turn stays open
    if not answers:
        monkeypatch.setenv("FAKE_CODEX_HANG_ARCHIVE", "1")
    process = subprocess.Popen(_bridge(), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert process.stdin is not None and process.stdout is not None
        turn = {"session_id": None, "cwd": str(tmp_path), "prompt": "go"}
        process.stdin.write(json.dumps(turn).encode() + b"\n")
        process.stdin.flush()
        while b"turn.started" not in (line := process.stdout.readline()):
            assert line
        process.terminate()
        assert process.wait(4) == 143  # not ARCHIVE_TIMEOUT, nor close()'s five seconds
    finally:
        process.kill()
        process.communicate()
    assert _lifecycle(fake_codex) == ["thread/start", "turn/start", "thread/archive"]
    assert bool(_rollouts(tmp_path, "sessions")) is not answers
