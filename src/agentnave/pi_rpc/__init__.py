"""One Pi turn over `pi --mode rpc`, with live steer (ADR-0148).

The helper forwards Pi's session events to stdout in the shape `--print --mode json` writes, so
the Pi adapter parses both alike. Steer queueing through `prompt` + `streamingBehavior="steer"`,
holding prompts while Pi compacts, probing `get_state` before settling, and clearing Pi's queue
before a stop are adapted from T3 Code's Pi adapter
(`packages/provider-pi/src/server/adapter.ts`). Copyright (c) 2026 T3 Tools Inc. Licensed under
MIT (LICENSE-t3code.txt).
"""

from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from contextlib import suppress
from dataclasses import dataclass, field
from types import FrameType
from typing import IO, Any, Literal, cast

from agentnave.dispatch_prompt import SLASH_GUARD
from agentnave.json_text import json_text
from agentnave.native_prompts import mask_secrets
from agentnave.windows_supervisor import popen_args

type Record = dict[str, Any]
type Source = Literal["pi", "stdin"]

# Pi rejects every prompt with this while it compacts, including one that raced the start.
_COMPACTING_REJECTION = "Cannot submit a prompt while compaction is in progress"
# Dialog requests block Pi until answered; the rest of extension UI expects no reply.
_DIALOGS = frozenset({"select", "confirm", "input", "editor"})
# Protocol plumbing the adapter never reads.
_INTERNAL = frozenset({"response", "extension_ui_request"})
_PROBE_RETRY_SECONDS = 1.0
_EXIT_SECONDS = 5.0
_TURN_SEQ = 1  # one process serves one turn


def _obj(value: object) -> Record:
    return cast(Record, value) if isinstance(value, dict) else {}


def _parse(line: bytes) -> Record:
    try:
        return _obj(json.loads(line))
    except (UnicodeError, ValueError):
        return {}


def emit(record: Record) -> None:
    sys.stdout.buffer.write(json_text(record).encode() + b"\n")
    sys.stdout.buffer.flush()


def _forward(line: bytes) -> None:
    sys.stdout.buffer.write(line.rstrip(b"\r\n") + b"\n")
    sys.stdout.buffer.flush()


def _ack(steer_id: str, status: Literal["accepted", "rejected"], detail: str | None = None) -> None:
    record: Record = {"type": "agentnave_steer_ack", "steer_id": steer_id, "status": status}
    if detail is not None:
        record["provider_ref" if status == "accepted" else "reason"] = detail
    emit(record)


def _read(
    stream: IO[bytes], source: Source, inbox: queue.Queue[tuple[Source, bytes | None]]
) -> None:
    with suppress(OSError, ValueError):
        while line := stream.readline():
            if line.strip():
                inbox.put((source, line))
    inbox.put((source, None))


class Pipe:
    """Pi's stdio plus the helper's own stdin, merged into one ordered inbox."""

    def __init__(self, command: list[str]) -> None:
        argv, executable = popen_args(command)
        # Pi's stderr stays the helper's, so its diagnostics reach the service unchanged.
        self.process = subprocess.Popen(
            argv, executable=executable, stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        assert self.process.stdin is not None and self.process.stdout is not None
        self.inbox: queue.Queue[tuple[Source, bytes | None]] = queue.Queue()
        self._outbox: queue.Queue[bytes | threading.Event | None] = queue.Queue()
        self._writer = threading.Thread(target=self._write, args=(self.process.stdin,), daemon=True)
        self._writer.start()
        for stream, source in ((self.process.stdout, "pi"), (sys.stdin.buffer, "stdin")):
            threading.Thread(target=_read, args=(stream, source, self.inbox), daemon=True).start()

    def _write(self, stream: IO[bytes]) -> None:
        try:
            while (payload := self._outbox.get()) is not None:
                if isinstance(payload, threading.Event):
                    payload.set()
                    continue
                stream.write(payload)
                stream.flush()
        except OSError:
            pass
        finally:
            with suppress(OSError):
                stream.close()

    def send(self, record: Record) -> None:
        self._outbox.put(json.dumps(record, ensure_ascii=False).encode() + b"\n")

    def flush(self, timeout: float = 2.0) -> bool:
        done = threading.Event()
        self._outbox.put(done)
        return done.wait(timeout) and self._writer.is_alive()

    def close(self) -> None:
        """Close Pi's stdin, which asks it to shut down, and kill it if it lingers."""
        self._outbox.put(None)
        try:
            self.process.wait(timeout=_EXIT_SECONDS)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()


@dataclass
class _Prompt:
    request_id: str
    text: str
    steer_id: str | None = None  # None for the turn's own prompt


@dataclass
class Turn:
    pipe: Pipe
    counter: int = 0
    started: bool = False
    finished: bool = False
    failure: str | None = None
    compacting: bool = False
    held: list[_Prompt] = field(default_factory=list[_Prompt])
    rejected_held: int = 0
    pending: dict[str, _Prompt] = field(default_factory=dict[str, _Prompt])
    settling: bool = False
    probe_id: str | None = None
    probe_at: float = 0.0

    def _next_id(self, kind: str) -> str:
        self.counter += 1
        return f"agentnave-{kind}-{self.counter}"

    def _send_prompt(self, prompt: _Prompt) -> None:
        if self.compacting:
            self.held.append(prompt)
            return
        # `steer` queues during a run and starts one when Pi is idle, in one atomic step.
        self.pipe.send(
            {
                "id": prompt.request_id,
                "type": "prompt",
                "message": prompt.text,
                "streamingBehavior": "steer",
            }
        )
        self.pending[prompt.request_id] = prompt

    def start(self, text: str) -> None:
        # RPC prompt() expands /templates and extension commands before model input.
        # A visible line survives trimming and keeps the entire task and note literal.
        if text.lstrip().startswith("/"):
            text = SLASH_GUARD + text
        self._send_prompt(_Prompt(self._next_id("prompt"), text))

    def steer(self, record: Record) -> None:
        steer_id = record.get("steer_id")
        if not isinstance(steer_id, str) or not steer_id:
            return
        text = record.get("message")
        seq = record.get("turn_seq")
        if not isinstance(text, str) or not text.strip():
            _ack(steer_id, "rejected", "empty steer message")
        elif type(seq) is not int or seq != _TURN_SEQ:
            _ack(steer_id, "rejected", "stale turn sequence")
        elif not self.started:
            _ack(steer_id, "rejected", "no active turn to steer")
        elif self.finished or self.failure is not None:
            _ack(steer_id, "rejected", "turn already ended")
        else:
            self._send_prompt(_Prompt(self._next_id("steer"), text, steer_id))
            if not self.compacting and not self.pipe.flush():
                raise RuntimeError("Pi RPC stdin failed")

    def event(self, record: Record) -> None:
        kind = record.get("type")
        if kind == "response":
            self._response(record)
        elif kind == "extension_ui_request":
            # Print mode answers dialogs with no UI; cancelling gives the extension the same value.
            if record.get("method") in _DIALOGS and isinstance(record.get("id"), str):
                self.pipe.send(
                    {"type": "extension_ui_response", "id": record["id"], "cancelled": True}
                )
        elif kind == "compaction_start":
            self.compacting = True
            self.probe_id = None  # an idle probe sent before this is stale
        elif kind == "compaction_end":
            self.compacting = False
            self.rejected_held = 0
            held, self.held = self.held, []
            for prompt in held:
                self._send_prompt(prompt)
            self.probe_at = 0.0
        elif kind == "agent_start":
            self.settling = False
            self.probe_id = None
        elif kind == "agent_settled":
            self.settling = True
            self.probe_at = 0.0

    def _response(self, record: Record) -> None:
        rid = record.get("id")
        if rid is not None and rid == self.probe_id:
            self.probe_id = None
            state = _obj(record.get("data"))
            idle = (
                record.get("success") is True
                and state.get("isStreaming") is not True
                and state.get("isCompacting") is not True
                and not state.get("pendingMessageCount")
            )
            if (
                idle
                and self.settling
                and not self.pending
                and not self.held
                and not self.compacting
            ):
                self.finished = True
            else:
                self.probe_at = time.monotonic() + _PROBE_RETRY_SECONDS
            return
        prompt = self.pending.pop(rid, None) if isinstance(rid, str) else None
        if prompt is None:
            return
        if record.get("success") is not True:
            error = str(record.get("error") or "Pi rejected the prompt")
            if self.compacting and error.startswith(_COMPACTING_REJECTION):
                # Sent before compaction_start was seen; it precedes everything held since.
                self.held.insert(self.rejected_held, prompt)
                self.rejected_held += 1
            elif prompt.steer_id is not None:
                # A rejected steer refuses only that message; the turn keeps running.
                _ack(prompt.steer_id, "rejected", mask_secrets(error)[:500])
            else:
                self.failure = mask_secrets(error)[:16000]
            return
        disposition = _obj(record.get("data")).get("disposition")
        if prompt.steer_id is not None:
            _ack(prompt.steer_id, "accepted", prompt.request_id)
        else:
            self.started = True
        if disposition == "started":
            self.settling = False  # a run is on its way and ends with its own agent_settled
            self.probe_id = None
        elif disposition == "handled" and (prompt.steer_id is None or self.settling):
            # Input an extension consumed may start no run and emit no agent_settled.
            self.settling = True
        self.probe_at = 0.0

    def probe(self, now: float) -> None:
        if (
            self.settling
            and self.probe_id is None
            and not self.pending
            and not self.held
            and not self.compacting
            and now >= self.probe_at
        ):
            self.probe_id = self._next_id("state")
            self.pipe.send({"id": self.probe_id, "type": "get_state"})


def _wait_for_session(pipe: Pipe, turn: Turn) -> str | None:
    """Ask Pi for its state before anything else; it doubles as the answer to the fork question
    Pi asks on stdin for another directory's session, which it then declines."""
    pipe.send({"id": "agentnave-state-0", "type": "get_state"})
    while True:
        source, line = pipe.inbox.get()
        if line is None:
            if source == "pi":
                return None
            continue
        record = _parse(line)
        if source == "stdin":
            if record.get("type") == "agentnave_steer":
                turn.steer(record)  # rejected: the turn has not started
            continue
        if record.get("type") == "response" and record.get("id") == "agentnave-state-0":
            if record.get("success") is not True:
                raise RuntimeError(str(record.get("error") or "Pi get_state failed"))
            session_id = _obj(record.get("data")).get("sessionId")
            if not isinstance(session_id, str) or not session_id:
                raise RuntimeError("Pi reported no session ID")
            return session_id
        if record.get("type") not in _INTERNAL:
            _forward(line)


def _reject_unread_steers(pipe: Pipe) -> None:
    while True:
        try:
            source, line = pipe.inbox.get_nowait()
        except queue.Empty:
            return
        if source == "stdin" and line is not None:
            record = _parse(line)
            if record.get("type") == "agentnave_steer" and isinstance(
                steer_id := record.get("steer_id"), str
            ):
                _ack(steer_id, "rejected", "turn already ended")


def run(pipe: Pipe, prompt: str) -> int:
    turn = Turn(pipe)
    session_id = _wait_for_session(pipe, turn)
    if session_id is None:
        pipe.process.wait()
        return pipe.process.returncode or 1
    emit({"type": "session", "id": session_id})
    turn.start(prompt)
    while not turn.finished and turn.failure is None:
        turn.probe(time.monotonic())
        try:
            source, line = pipe.inbox.get(timeout=0.2)
        except queue.Empty:
            continue
        if line is None:
            if source == "stdin":
                continue
            for held in turn.held:
                if held.steer_id is not None:
                    _ack(held.steer_id, "rejected", "turn ended before Pi finished compacting")
            pipe.process.wait()
            sys.stderr.write("pi exited before the turn settled\n")
            return pipe.process.returncode or 1
        record = _parse(line)
        if source == "stdin":
            if record.get("type") == "agentnave_steer":
                turn.steer(record)
            continue
        turn.event(record)
        if record.get("type") not in _INTERNAL:
            _forward(line)
    _reject_unread_steers(pipe)
    if turn.failure is not None:
        sys.stderr.write(turn.failure + "\n")
        return 1
    return 0


def _stop(pipe: Pipe) -> None:
    """Clear queued steers before aborting: an abort lets Pi start messages left queued."""
    pipe.send({"id": "agentnave-clear", "type": "clear_queue"})
    pipe.send({"id": "agentnave-abort", "type": "abort"})
    pipe.flush(0.5)
    try:
        pipe.process.wait(timeout=1.0)
    except subprocess.TimeoutExpired:
        pipe.process.kill()


def main() -> None:
    command = sys.argv[1:]
    command = command[1:] if command[:1] == ["--"] else command
    if not command:
        sys.stderr.write("usage: python -m agentnave.pi_rpc -- pi --mode rpc [options]\n")
        os._exit(2)
    status = 1
    try:
        first = sys.stdin.buffer.readline()
        prompt = _obj(json.loads(first) if first.strip() else None).get("prompt")
        if not isinstance(prompt, str):
            raise ValueError("Pi RPC helper requires a prompt")
        pipe = Pipe(command)

        def terminate(_signum: int, _frame: FrameType | None) -> None:
            _stop(pipe)
            sys.stdout.flush()
            os._exit(143)

        signal.signal(signal.SIGTERM, terminate)
        try:
            status = run(pipe, prompt)
        finally:
            if pipe.process.poll() is None:
                pipe.close()
    except (OSError, ValueError, RuntimeError) as exc:
        sys.stderr.write(mask_secrets(str(exc))[:16000] + "\n")
    sys.stdout.flush()
    sys.stderr.flush()
    # The reader for the service's stdin can still be blocked inside its buffered read.
    os._exit(status)
