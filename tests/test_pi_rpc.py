"""Exercise Pi RPC dispatch and live steer with a fake `pi --mode rpc` and the real supervisor."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agentnave.adapters.pi import PiAdapter
from agentnave.core import TASK_SEPARATOR, InvocationManager, SteerRejectedError
from agentnave.models import InvocationRequest, InvocationResult, InvocationStatus
from agentnave.pi_rpc import Turn

_FAKE_PI = r"""
import json, os, queue, signal, sys, threading, time

case = os.environ.get("FAKE_PI_CASE", "normal")
marker = os.environ.get("FAKE_PI_MARKER", "")
log = os.environ.get("FAKE_PI_LOG", "")
if case == "cancel":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # record what the helper sends on stop
if "--session" in sys.argv and case == "foreign":
    sys.stderr.write("Session found in different project: /elsewhere\n")
    sys.stdin.readline()
    sys.stderr.write("Fork this session into current directory? [y/N] Aborted.\n")
    sys.exit(1)

inbox = queue.Queue()

def reader():
    for raw in sys.stdin:
        if log:
            with open(log, "a") as handle:
                handle.write(raw)
        if raw.strip():
            inbox.put(json.loads(raw))
    inbox.put(None)

threading.Thread(target=reader, daemon=True).start()

def out(**record):
    print(json.dumps(record), flush=True)

def respond(command, rid, success=True, **extra):
    out(type="response", id=rid, command=command, success=success, **extra)

def mark(text):
    if marker:
        with open(marker, "w") as handle:
            handle.write(text)

def sync():
    # Round-trip through pi_rpc so prior stdout events (prompt response, compaction_start)
    # are processed before the test sees the marker and sends a steer on stdin.
    out(type="extension_ui_request", id="sync", method="confirm", title="sync")
    take("extension_ui_response")

def state(rid, streaming=False):
    respond("get_state", rid, data={"sessionId": "pi-session-1", "isStreaming": streaming,
            "isCompacting": False, "pendingMessageCount": 0})

def take(expect):
    while True:
        item = inbox.get(timeout=5)
        if item is None:
            sys.exit(0)
        if item["type"] == "get_state" and expect != "get_state":
            state(item.get("id"))
            continue
        assert item["type"] == expect, item
        return item

def reply(text, stop="stop"):
    out(type="message_start", message={"role": "assistant", "content": []})
    out(type="message_update", assistantMessageEvent={"type": "text_delta", "delta": text})
    out(type="message_end", message={"role": "assistant", "model": "fake-model",
        "content": [{"type": "text", "text": text}], "stopReason": stop})

def settle():
    out(type="agent_end", messages=[])
    out(type="agent_settled", aborted=False)

def read_user(text):
    out(type="message_start", message={"role": "user", "content": [{"type": "text", "text": text}]})

if case == "slow":
    time.sleep(1.0)
state(take("get_state")["id"])
first = take("prompt")
assert first.get("streamingBehavior") == "steer"
if case == "handled":
    respond("prompt", first["id"], data={"disposition": "handled"})
    take("get_state")  # the settle probe: never reached when the helper exits first
    sys.exit(0)
respond("prompt", first["id"], data={"disposition": "started"})
out(type="agent_start")
if case in ("normal", "slow", "foreign"):
    out(type="extension_ui_request", id="ui-1", method="select", title="Allow?", options=["a"])
    answer = take("extension_ui_response")
    out(type="extension_ui_request", id="ui-2", method="notify", message="hi")
    reply("dialog:" + ("cancelled" if answer.get("cancelled") else "answered"))
    settle()
elif case in ("steer", "reject", "cancel"):
    out(type="tool_execution_start", toolCallId="t1", toolName="bash", args={})
    sync()
    mark("tool")
    steer = take("prompt")
    if case == "reject":
        respond("prompt", steer["id"], success=False, error="Pi refused this steer")
        out(type="tool_execution_end", toolCallId="t1", toolName="bash", isError=False)
        reply("original")
        settle()
    elif case == "cancel":
        respond("prompt", steer["id"], data={"disposition": "queued"})
        mark("queued")
        while (item := inbox.get(timeout=10)) is not None:
            if item["type"] == "abort":
                respond("abort", item.get("id"))
                sys.exit(0)
    else:
        respond("prompt", steer["id"], data={"disposition": "queued"})
        out(type="tool_execution_end", toolCallId="t1", toolName="bash", isError=False)
        read_user(steer["message"])
        reply("steered:" + steer["message"])
        settle()
elif case == "started":
    reply("first")
    settle()
    probe = take("get_state")  # hold the settle probe until the steer arrives behind it
    mark("settled")
    steer = take("prompt")
    state(probe["id"])
    respond("prompt", steer["id"], data={"disposition": "started"})
    out(type="agent_start")
    read_user(steer["message"])
    reply("second:" + steer["message"])
    settle()
elif case in ("compaction", "compaction-race"):
    out(type="tool_execution_start", toolCallId="t1", toolName="bash", args={})
    if case == "compaction":
        out(type="compaction_start", reason="threshold")
        sync()
        mark("compacting")
        try:
            early = inbox.get(timeout=1.5)
        except queue.Empty:
            early = None
        assert early is None, ("sent while compacting", early)
    else:
        sync()
        mark("tool")
        raced = take("prompt")
        out(type="compaction_start", reason="threshold")
        respond("prompt", raced["id"], success=False,
                error="Cannot submit a prompt while compaction is in progress. Wait and retry.")
        time.sleep(0.3)
    out(type="compaction_end", reason="threshold", aborted=False)
    steer = take("prompt")
    respond("prompt", steer["id"], data={"disposition": "queued"})
    out(type="tool_execution_end", toolCallId="t1", toolName="bash", isError=False)
    read_user(steer["message"])
    reply("after-compaction:" + steer["message"])
    settle()
while (item := inbox.get(timeout=10)) is not None:
    if item["type"] == "get_state":
        state(item.get("id"))
"""


@pytest.fixture
def fake_pi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    program = tmp_path / ("pi.py" if os.name == "nt" else "pi")
    program.write_text(f"#!{sys.executable}\n" + _FAKE_PI, encoding="utf-8")
    program.chmod(0o755)
    executable = program
    if os.name == "nt":
        executable = tmp_path / "pi.cmd"
        executable.write_text(f'@"{sys.executable}" -X utf8 "{program}" %*\r\n', encoding="utf-8")

    def resolve(_adapter: PiAdapter) -> str:
        return str(executable)

    monkeypatch.setattr(PiAdapter, "executable_path", resolve)
    marker = tmp_path / "marker"
    monkeypatch.setenv("FAKE_PI_MARKER", str(marker))
    return marker


async def _finished(manager: InvocationManager, invocation: str) -> InvocationResult:
    result = await manager.wait(invocation, 10)
    assert result is not None
    return result


async def _marked(marker: Path, text: str) -> None:
    async with asyncio.timeout(5):
        while not marker.exists() or marker.read_text() != text:
            await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_turn_answers_dialogs_and_keeps_print_mode_parsing(
    fake_pi: Path, tmp_path: Path
) -> None:
    manager = InvocationManager()
    try:
        inv = manager.start(InvocationRequest("pi", "go", tmp_path))
        assert manager.supports_steer(inv) is True
        result = await _finished(manager, inv)
        assert result.status is InvocationStatus.SUCCEEDED, result.error
        assert result.output == "dialog:cancelled"
        assert result.session_id == "pi-session-1"
        assert manager.restart_safe() is True
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_rpc_slash_task_is_literal_on_first_and_resumed_turns(
    fake_pi: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "rpc.jsonl"
    monkeypatch.setenv("FAKE_PI_LOG", str(log))
    manager = InvocationManager()
    task = "/review src/main.py"
    try:
        for index, (text, read_only) in enumerate(
            [
                (task, True),
                (task, True),
                ("apply edits", False),
                (task, False),
                ("ordinary text", False),
            ]
        ):
            request = InvocationRequest(
                "pi",
                text,
                tmp_path,
                session_id="pi-session-1" if index else None,
                read_only=read_only,
            )
            invocation = manager.start(request)
            result = await _finished(manager, invocation)
            assert (
                result.status is InvocationStatus.SUCCEEDED and result.session_id == "pi-session-1"
            )
            assert manager.request_of(invocation) == request
        frames = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        first, resumed, changed, bare, plain = [
            f["message"] for f in frames if f["type"] == "prompt"
        ]
        for message in (first, resumed):
            assert not message.strip().startswith("/")
            assert message.startswith("[AgentNave]\n" + task + TASK_SEPARATOR)
            assert "read-only" in message.lower()
        assert "leave files unchanged" in first and "No delegation" in first
        assert "No delegation" not in resumed and "Still read-only" in resumed
        assert changed.startswith("apply edits" + TASK_SEPARATOR)
        assert bare == "[AgentNave]\n" + task
        assert plain == "ordinary text"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_steer_is_accepted_when_pi_queues_it(
    fake_pi: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_PI_CASE", "steer")
    manager = InvocationManager()
    try:
        inv = manager.start(InvocationRequest("pi", "go", tmp_path))
        await _marked(fake_pi, "tool")
        ack = await manager.steer(inv, "pivot now")
        assert ack["delivery_status"] == "delivered_to_runtime"
        assert str(ack.get("provider_ref", "")).startswith("agentnave-steer-")
        result = await _finished(manager, inv)
        assert result.status is InvocationStatus.SUCCEEDED, result.error
        assert result.output == "steered:pivot now"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_rejected_steer_leaves_the_turn_running(
    fake_pi: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_PI_CASE", "reject")
    manager = InvocationManager()
    try:
        inv = manager.start(InvocationRequest("pi", "go", tmp_path))
        await _marked(fake_pi, "tool")
        with pytest.raises(SteerRejectedError, match="Pi refused this steer"):
            await manager.steer(inv, "pivot now")
        result = await _finished(manager, inv)
        assert result.status is InvocationStatus.SUCCEEDED and result.output == "original"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_steer_after_settle_that_starts_a_run_is_waited_for(
    fake_pi: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_PI_CASE", "started")
    manager = InvocationManager()
    try:
        inv = manager.start(InvocationRequest("pi", "go", tmp_path))
        await _marked(fake_pi, "settled")
        ack = await manager.steer(inv, "one more")
        assert ack["delivery_status"] == "delivered_to_runtime"
        result = await _finished(manager, inv)
        assert result.status is InvocationStatus.SUCCEEDED, result.error
        assert result.output == "second:one more"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["compaction", "compaction-race"])
async def test_steer_is_held_until_compaction_ends(
    fake_pi: Path, tmp_path: Path, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_PI_CASE", case)
    manager = InvocationManager()
    try:
        inv = manager.start(InvocationRequest("pi", "go", tmp_path))
        await _marked(fake_pi, "compacting" if case == "compaction" else "tool")
        ack = await manager.steer(inv, "after it")
        assert ack["delivery_status"] == "delivered_to_runtime"
        result = await _finished(manager, inv)
        assert result.status is InvocationStatus.SUCCEEDED, result.error
        assert result.output == "after-compaction:after it"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="Windows stops the tree through its Job Object")
async def test_cancel_clears_pi_queue_before_abort(
    fake_pi: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "pi-stdin.log"
    monkeypatch.setenv("FAKE_PI_CASE", "cancel")
    monkeypatch.setenv("FAKE_PI_LOG", str(log))
    manager = InvocationManager()
    try:
        inv = manager.start(InvocationRequest("pi", "go", tmp_path))
        await _marked(fake_pi, "tool")
        await manager.steer(inv, "queued one")
        await _marked(fake_pi, "queued")
        result = await manager.cancel(inv)
        assert result.status is InvocationStatus.CANCELLED
        sent = [json.loads(line)["type"] for line in log.read_text().splitlines() if line]
        assert sent[-2:] == ["clear_queue", "abort"]
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_consumed_prompt_settles_without_agent_settled(
    fake_pi: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_PI_CASE", "handled")
    manager = InvocationManager()
    try:
        inv = manager.start(InvocationRequest("pi", "/handled", tmp_path))
        result = await _finished(manager, inv)
        assert result.status is InvocationStatus.FAILED
        assert result.session_id == "pi-session-1"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_foreign_session_is_declined_and_reported(
    fake_pi: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_PI_CASE", "foreign")
    manager = InvocationManager()
    try:
        inv = manager.start(InvocationRequest("pi", "go", tmp_path, session_id="pi-session-1"))
        result = await _finished(manager, inv)
        assert result.status is InvocationStatus.FAILED
        assert result.error is not None and "/elsewhere" in result.error.message
    finally:
        await manager.shutdown()


def test_helper_rejects_stale_empty_and_early_steers(fake_pi: Path, tmp_path: Path) -> None:
    prepared = PiAdapter().prepare(InvocationRequest("pi", "go", tmp_path))
    adapter = PiAdapter()
    steers = b"".join(
        adapter.encode_steer(text, steer_id=steer_id, turn_seq=seq)
        for steer_id, text, seq in (("early", "x", 1), ("stale", "x", 2), ("empty", " ", 1))
    )
    assert prepared.stdin is not None
    completed = subprocess.run(
        prepared.argv,
        input=prepared.stdin + steers,
        capture_output=True,
        cwd=tmp_path,
        env={**os.environ, "FAKE_PI_CASE": "slow"},
        timeout=20,
        check=False,
    )
    events = [json.loads(line) for line in completed.stdout.splitlines() if line.strip()]
    acks = {
        event["steer_id"]: event["reason"]
        for event in events
        if event.get("type") == "agentnave_steer_ack"
    }
    assert acks == {
        "early": "no active turn to steer",
        "stale": "stale turn sequence",
        "empty": "empty steer message",
    }
    assert completed.returncode == 0
    assert adapter.parse(0, completed.stdout, completed.stderr).output == "dialog:cancelled"


def test_pi_timeline_public_fields_and_usage() -> None:
    adapter = PiAdapter()
    events: list[dict[str, object]] = [
        {
            "type": "message_update",
            "assistantMessageEvent": {"type": "thinking_start", "thinking": "private"},
        },
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": " "}},
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "reply"}],
                "usage": {"input": 2, "output": 3, "totalTokens": 5},
            },
        },
        {
            "type": "tool_execution_start",
            "toolCallId": "c",
            "toolName": "read",
            "args": {"file": "private"},
        },
        {"type": "tool_execution_end", "toolCallId": "c", "isError": True, "result": "private"},
    ]
    updates = [u for e in events for u in adapter.timeline(e, adapter.activity(e))]
    assert [u.kind for u in updates] == [
        "thinking",
        "assistant",
        "assistant",
        "usage",
        "tool",
        "tool",
    ]
    assert updates[1].data["text"] == " " and updates[3].data["total_tokens"] == 5
    assert updates[-1].state == "failed" and updates[-1].item_id == updates[-2].item_id
    assert "private" not in repr(updates)


def test_turn_rejects_steer_once_it_has_ended() -> None:
    sent: list[dict[str, object]] = []
    emitted: list[dict[str, object]] = []

    class Pipe:
        def send(self, record: dict[str, object]) -> None:
            sent.append(record)

    import agentnave.pi_rpc as helper

    original = helper.emit
    helper.emit = emitted.append
    try:
        turn = Turn(Pipe())  # pyright: ignore[reportArgumentType]
        turn.started = turn.finished = True
        turn.steer({"type": "agentnave_steer", "steer_id": "late", "turn_seq": 1, "message": "x"})
    finally:
        helper.emit = original
    assert sent == []
    assert emitted == [
        {
            "type": "agentnave_steer_ack",
            "steer_id": "late",
            "status": "rejected",
            "reason": "turn already ended",
        }
    ]


def test_idle_probe_from_before_a_new_run_does_not_end_the_turn() -> None:
    sent: list[dict[str, object]] = []

    class Pipe:
        def send(self, record: dict[str, object]) -> None:
            sent.append(record)

    turn = Turn(Pipe())  # pyright: ignore[reportArgumentType]
    turn.started = True
    turn.event({"type": "agent_settled"})
    turn.probe(time.monotonic())
    probe = turn.probe_id
    assert probe is not None
    turn.event({"type": "agent_start"})
    turn.event(
        {
            "type": "response",
            "id": probe,
            "success": True,
            "data": {"isStreaming": False, "pendingMessageCount": 0},
        }
    )
    assert turn.finished is False
