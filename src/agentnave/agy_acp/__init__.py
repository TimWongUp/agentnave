"""One or more turns over the native agy ACP stdio connection (ADR-0141)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass, field

from agentnave.agy_acp.background import (
    QUIET_SECONDS,
    SPONTANEOUS_REPLY_SILENCE_SECONDS,
    WAKE_GRACE_SECONDS,
    Work,
)
from agentnave.agy_acp.connection import AuthenticationError, Connection, Message, obj, response
from agentnave.agy_acp.native import NativeTurn
from agentnave.agy_acp.outcome import failure
from agentnave.agy_acp.prompts import Prompts
from agentnave.agy_acp.protocol import TURN_OPTIONS, configure, current_model, open_session
from agentnave.native_prompts import mask_secrets

_REPLY_LIMIT = 8 << 20
_IDLE_LIVE_UPDATES = frozenset(
    {"agent_message_chunk", "agent_thought_chunk", "tool_call", "tool_call_update"}
)


def emit(event: Message) -> None:
    sys.stdout.buffer.write(json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def _step(kind: str, **values: object) -> None:
    emit({"event": "step_update", "step_update": {"step_type": kind, **values}})


@dataclass
class Turn:
    sid: str
    connection: Connection
    native: NativeTurn
    fallback_model: str | None
    work: Work = field(init=False)
    prompts: Prompts = field(init=False)
    _reply: list[str] = field(default_factory=list[str])
    _last_reply: str = ""
    _size: int = 0
    _reasoning: bool = False
    _waiting_state: tuple[bool, frozenset[str]] = (False, frozenset())

    def __post_init__(self) -> None:
        self.work = Work(self.native)
        self.prompts = Prompts(self.connection, emit)

    @property
    def waiting(self) -> bool:
        return self._waiting_state[0]

    @property
    def reply(self) -> str:
        return "".join(self._reply).strip() or self._last_reply

    def message(self, message: Message) -> bool:
        method, params = message.get("method"), obj(message.get("params"))
        if method and "id" in message:
            key = obj(params.get("toolCall")).get("toolCallId")
            tool = self.work.tools.get(key) if isinstance(key, str) else None
            name = tool.name if tool else str(obj(params.get("toolCall")).get("kind") or "tool")
            self.prompts.ask(message, self.sid, name, tool.raw_input if tool else None)
            return True
        if method != "session/update" or params.get("sessionId") != self.sid:
            return False
        return self.update(obj(params.get("update")))

    def update(self, update: Message) -> bool:
        kind = update.get("sessionUpdate")
        if kind in ("agent_message_chunk", "agent_thought_chunk"):
            if self.work.at_boundary and self._reply:
                self._last_reply = self.reply
                self._reply.clear()
            self.work.at_boundary = False
            if kind == "agent_thought_chunk":
                if not self._reasoning:
                    _step("thinking", state="ACTIVE")
                self._reasoning = True
            else:
                self._reasoning = False
                if isinstance(text := obj(update.get("content")).get("text"), str) and text:
                    self._size += len(text)
                    if self._size > _REPLY_LIMIT:
                        raise ValueError("Antigravity ACP reply exceeded its output limit")
                    self._reply.append(text)
                    _step("agent_response", state="ACTIVE", text_delta=text)
            return True
        if kind in ("tool_call", "tool_call_update") and (tracked := self.work.update_tool(update)):
            key, tool = tracked
            if kind == "tool_call" and self._reply:
                self._last_reply = self.reply
                self._reply.clear()
            if kind == "tool_call":
                self.work.at_boundary = False
            self._reasoning = False
            _step("tool", step_index=key, tool_name=tool.name, state=tool.status)
            return True
        if kind == "usage_update":
            self.work.at_boundary = True
            return True
        return False

    def background(self, tasks: set[str], wake: bool) -> None:
        waiting = (
            (bool(tasks) or wake)
            and self.work.only_background(tasks)
            and not self.prompts.pending
            and bool(self.reply)
        )
        state = waiting, frozenset(tasks if waiting else ())
        if state != self._waiting_state:
            self._waiting_state = state
            emit(
                {
                    "event": "agentnave_background_tasks",
                    "conversation_id": self.sid,
                    "waiting": waiting,
                    "only_background": waiting,
                    "task_ids": sorted(state[1]),
                    "reply": self.reply[: 512 * 1024] if waiting else None,
                    "model": (self.native.model() or self.fallback_model) if waiting else None,
                }
            )

    def result(
        self, status: str, error: str | None = None, *, warnings: tuple[str, ...] = ()
    ) -> Message:
        return {
            "event": "result",
            "result": {
                "conversation_id": self.sid,
                "status": status,
                "error": error,
                "response": self.reply,
                "warnings": warnings,
                "model": self.native.model() or self.fallback_model,
            },
        }


def run_turn(turn: Turn, prompt: str) -> Message:
    conn = turn.connection
    # Discard any stray frames queued from the previous turn before starting this one.
    conn.drain_agy(conn.reject)
    request_id = conn.request(
        "session/prompt", {"sessionId": turn.sid, "prompt": [{"type": "text", "text": prompt}]}
    )
    stopped: float | None = None
    quiet = time.monotonic()
    previous_wake = False
    had_post_tasks = False
    wake_grace_until: float | None = None
    queued_reply = False
    waking_reply = False
    while True:
        frame = conn.frame()
        now = time.monotonic()
        if frame is not None:
            source, message = frame
            if message is None:
                raise RuntimeError("Antigravity ACP input closed during the turn")
            if source == "stdin":
                turn.prompts.answer(message)
            elif "method" not in message and message.get("id") == request_id:
                stop = response("session/prompt", message).get("stopReason")
                error = turn.native.steps.last_error() if turn.native.steps is not None else None
                if outcome := failure(stop, error):
                    return turn.result(*outcome)
                stopped = quiet = now
                turn.work.at_boundary = True
            elif turn.message(message):
                quiet = now
                kind = obj(obj(message.get("params")).get("update")).get("sessionUpdate")
                if kind == "usage_update":
                    waking_reply = queued_reply = False
                    wake_grace_until = None
                elif stopped is not None and kind in ("agent_thought_chunk", "agent_message_chunk"):
                    waking_reply = True
                    queued_reply = False
                    wake_grace_until = None
        if stopped is None and not turn.work.at_boundary and not turn.waiting:
            continue
        tasks, wake = turn.work.task_state(now)
        if wake and not previous_wake:
            queued_reply = True
        previous_wake = wake
        if stopped is not None:
            if tasks:
                had_post_tasks = True
                wake_grace_until = None
            elif had_post_tasks and not waking_reply and wake_grace_until is None:
                had_post_tasks = False
                wake_grace_until = now + WAKE_GRACE_SECONDS
            if (
                waking_reply
                and not tasks
                and not turn.prompts.pending
                and now - quiet >= SPONTANEOUS_REPLY_SILENCE_SECONDS
            ):
                waking_reply = False
        awaiting_wake = wake_grace_until is not None and now < wake_grace_until
        turn.background(tasks, wake or queued_reply or awaiting_wake)
        if stopped is None:
            continue
        if tasks or wake or queued_reply or awaiting_wake or turn.prompts.pending:
            quiet = now
        if not waking_reply and now - quiet >= QUIET_SECONDS:
            error = turn.native.steps.last_error() if turn.native.steps is not None else None
            if outcome := failure("end_turn", error):
                return turn.result(*outcome)
            if not turn.reply:
                return turn.result("FAILED", "Antigravity ended without a reply")
            return turn.result("SUCCESS")


def _read_first_turn() -> Message:
    line = sys.stdin.buffer.readline()
    if not line:
        raise ValueError("Antigravity ACP requires a turn")
    return obj(json.loads(line))


def _check_turn(turn: Message, allowed: frozenset[str]) -> None:
    for key in ("prompt", "cwd"):
        if not isinstance(turn.get(key), str):
            raise ValueError(f"Antigravity ACP turn requires {key}")
    if frozenset(key for key in TURN_OPTIONS if isinstance(turn.get(key), str)) != allowed:
        raise ValueError("Antigravity ACP turn options differ from the launch signature")


def _next_turn(connection: Connection) -> Message | None:
    while (frame := connection.frame()) is None or frame[0] != "stdin":
        # Between turns, the bridge never writes events to its stdout. Unexpected requests
        # still get a protocol reply so the agent cannot stall; stray live updates mean
        # leftover background work woke the session, so abandon the warm process.
        if frame is None or frame[1] is None:
            continue
        message = frame[1]
        update = obj(obj(message.get("params")).get("update")).get("sessionUpdate")
        if message.get("method") == "session/update" and update in _IDLE_LIVE_UPDATES:
            return None
        connection.reject(message)
    return frame[1]


def serve(command: list[str], allowed: frozenset[str], keep_alive: bool) -> int:
    data = _read_first_turn()
    _check_turn(data, allowed)
    connection = Connection(command, data["cwd"])
    sid, session = data.get("session_id"), None
    turn = None
    try:
        while data is not None:
            _check_turn(data, allowed)
            if session is None:
                sid, session = open_session(connection, data["cwd"], sid)
            if data.get("session_id") not in (None, sid):
                raise ValueError("Antigravity ACP helper serves only its original session")
            assert isinstance(sid, str)
            emit({"event": "init", "conversation_id": sid})
            configure(connection, sid, session, data)
            turn = Turn(sid, connection, NativeTurn.before(sid), current_model(session))
            result = run_turn(turn, data["prompt"])
            turn.prompts.close()
            okay = obj(result["result"])["status"] == "SUCCESS"
            has_daemon = any(
                tool.kind == "execute" and obj(tool.raw_input).get("IsDaemon") is True
                for tool in turn.work.tools.values()
            )
            if not (keep_alive and okay and not has_daemon):
                connection.close()
                emit(result)
                return int(not okay)
            emit(result)
            turn = None
            data = None
            data = _next_turn(connection)
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        message = mask_secrets(str(exc))[:16000]
        status = "BLOCKED" if isinstance(exc, AuthenticationError) else "FAILED"
        connection.close()
        if turn is not None:
            turn.prompts.close()
            emit(turn.result(status, message))
        elif data is not None:
            emit(
                {
                    "event": "result",
                    "result": {"status": status, "error": message, "conversation_id": sid},
                }
            )
        return 1
    finally:
        if connection.process.poll() is None:
            connection.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--one-shot", action="store_true")
    modes.add_argument("--keep-alive", action="store_true")
    parser.add_argument("--turn-option", action="append", choices=TURN_OPTIONS, default=[])
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("provide the agy command after --")
    try:
        status = serve(command, frozenset(args.turn_option), args.keep_alive)
    except (OSError, ValueError, RuntimeError) as exc:
        emit({"event": "result", "result": {"status": "FAILED", "error": mask_secrets(str(exc))}})
        status = 1
    # The reader for the supervisor's stdin can still be blocked inside its buffered read.
    os._exit(status)
