"""One or more turns over the native agy ACP stdio connection (ADR-0141).

Concurrent session/prompt live-steer handoff adapted from T3 Code (MIT,
LICENSE-t3code.txt).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Literal, cast

from agentnave.agy_acp.background import (
    QUIET_SECONDS,
    SPONTANEOUS_REPLY_SILENCE_SECONDS,
    WAKE_GRACE_SECONDS,
    Work,
)
from agentnave.agy_acp.connection import (
    AuthenticationError,
    Connection,
    Message,
    RpcError,
    obj,
    response,
)
from agentnave.agy_acp.native import NativeTurn
from agentnave.agy_acp.outcome import failure
from agentnave.agy_acp.prompts import Prompts
from agentnave.agy_acp.protocol import (
    TURN_OPTIONS,
    configure,
    current_model_effort,
    open_session,
)
from agentnave.json_text import json_text
from agentnave.native_prompts import mask_secrets

_REPLY_LIMIT = 8 << 20
_IDLE_LIVE_UPDATES = frozenset(
    {"agent_message_chunk", "agent_thought_chunk", "tool_call", "tool_call_update"}
)


def emit(event: Message) -> None:
    sys.stdout.buffer.write(json_text(event).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def _step(kind: str, **values: object) -> None:
    emit({"event": "step_update", "step_update": {"step_type": kind, **values}})


@dataclass
class Turn:
    sid: str
    connection: Connection
    native: NativeTurn
    fallback_model: str | None
    fallback_effort: str | None = None
    work: Work = field(init=False)
    prompts: Prompts = field(init=False)
    _reply: list[str] = field(default_factory=list[str])
    _last_reply: str = ""
    _size: int = 0
    _reasoning: bool = False
    _waiting_state: tuple[bool, frozenset[str]] = (False, frozenset())
    _usage: dict[str, int | float] | None = None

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
            category = {
                "execute": "command",
                "read": "read",
                "edit": "write",
                "search": "search",
            }.get(tool.kind, "tool")
            _step("tool", step_index=key, tool_name=tool.name, state=tool.status, category=category)
            return True
        if kind == "usage_update":
            self.work.at_boundary = True
            raw_usage = obj(update.get("usage")) or update
            parsed_usage: dict[str, int | float] = {}
            for dst, keys in (
                ("input_tokens", ("input_tokens", "inputTokens")),
                ("output_tokens", ("output_tokens", "outputTokens")),
                ("cached_input_tokens", ("cached_input_tokens", "cachedInputTokens")),
                ("reasoning_output_tokens", ("reasoning_output_tokens", "reasoningOutputTokens")),
                ("total_tokens", ("total_tokens", "totalTokens")),
            ):
                for key in keys:
                    val = raw_usage.get(key)
                    if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                        parsed_usage[dst] = val
                        break
            for key in ("cost_usd", "costUSD"):
                val = raw_usage.get(key)
                if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
                    parsed_usage["cost_usd"] = float(val)
                    break
            if parsed_usage:
                self._usage = parsed_usage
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
        native_model = self.native.model()
        model = native_model or self.fallback_model
        payload: Message = {
            "conversation_id": self.sid,
            "status": status,
            "error": error,
            "response": self.reply,
            "warnings": warnings,
            "model": model,
        }
        if self.fallback_effort and (native_model is None or native_model == self.fallback_model):
            payload["effort"] = self.fallback_effort
        if self._usage:
            payload["usage"] = dict(self._usage)
        return {
            "event": "result",
            "result": payload,
        }


def _emit_steer_ack(
    steer_id: str,
    status: Literal["accepted", "rejected"],
    *,
    reason: str | None = None,
    provider_ref: str | None = None,
) -> None:
    event: Message = {"type": "agentnave_steer_ack", "steer_id": steer_id, "status": status}
    if reason is not None:
        event["reason"] = reason
    if provider_ref is not None:
        event["provider_ref"] = provider_ref
    emit(event)


def _reject_startup_steer(message: Message) -> bool:
    kind = message.get("type")
    if kind == "agentnave_steer":
        steer_id = message.get("steer_id")
        if isinstance(steer_id, str) and steer_id:
            _emit_steer_ack(steer_id, "rejected", reason="no active turn to steer")
        return True
    return kind == "agentnave_answer"


@dataclass
class _SteerState:
    turn_seq: int
    latest_request_id: int
    superseded_ids: set[int] = field(default_factory=set[int])
    pending_handoffs: dict[int, tuple[str, int]] = field(default_factory=dict[int, tuple[str, int]])
    pending_by_new: dict[int, tuple[str, int]] = field(default_factory=dict[int, tuple[str, int]])
    awaiting_liveness: dict[int, str] = field(default_factory=dict[int, str])
    waiting_suppressed: bool = False

    def handle(
        self,
        turn: Turn,
        message: Message,
        *,
        stopped: float | None,
        background_active: bool,
    ) -> bool:
        steer_id = message.get("steer_id")
        if not isinstance(steer_id, str) or not steer_id:
            return False
        text = message.get("message")
        if not isinstance(text, str) or not text.strip():
            _emit_steer_ack(steer_id, "rejected", reason="empty steer message")
            return False
        seq = message.get("turn_seq")
        if type(seq) is not int or seq != self.turn_seq:
            _emit_steer_ack(steer_id, "rejected", reason="stale turn sequence")
            return False
        if turn.prompts.pending:
            _emit_steer_ack(steer_id, "rejected", reason="native prompt pending")
            return False
        if stopped is not None and not background_active:
            _emit_steer_ack(steer_id, "rejected", reason="turn already ended")
            return False
        new_id = turn.connection.request(
            "session/prompt",
            {"sessionId": turn.sid, "prompt": [{"type": "text", "text": text}]},
        )
        if not turn.connection.flush_writes():
            raise RuntimeError("Antigravity ACP stdin failed")
        if stopped is None:
            old_id = self.latest_request_id
            self.superseded_ids.add(old_id)
            self.pending_handoffs[old_id] = (steer_id, new_id)
            self.pending_by_new[new_id] = (steer_id, old_id)
            self.latest_request_id = new_id
            if turn.waiting:
                self.waiting_suppressed = True
                turn.background(set(), False)
        else:
            self.latest_request_id = new_id
            self.waiting_suppressed = True
            turn.background(set(), False)
            _emit_steer_ack(steer_id, "accepted", provider_ref=str(new_id))
        return True

    def on_update(self) -> None:
        if not self.awaiting_liveness:
            return
        for new_id, steer_id in list(self.awaiting_liveness.items()):
            _emit_steer_ack(steer_id, "accepted", provider_ref=str(new_id))
        self.awaiting_liveness.clear()

    def on_response(self, message: Message) -> Literal["ignored", "latest", "other"]:
        rid = message.get("id")
        if not isinstance(rid, int):
            return "other"
        if rid in self.superseded_ids:
            self.superseded_ids.discard(rid)
            self.pending_by_new.pop(rid, None)
            if (handoff := self.pending_handoffs.pop(rid, None)) is not None:
                steer_id, new_id = handoff
                self.pending_by_new.pop(new_id, None)
                if "error" not in message and isinstance(message.get("result"), dict):
                    _emit_steer_ack(steer_id, "accepted", provider_ref=str(new_id))
                else:
                    self.awaiting_liveness[new_id] = steer_id
            return "ignored"
        if rid != self.latest_request_id:
            return "other"
        if "error" in message and rid in self.pending_by_new:
            steer_id, old_id = self.pending_by_new.pop(rid)
            self.pending_handoffs.pop(old_id, None)
            self.superseded_ids.discard(old_id)
            self.latest_request_id = old_id
            err = RpcError("session/prompt", obj(message["error"]))
            _emit_steer_ack(steer_id, "rejected", reason=err.detail)
            return "ignored"
        if "error" not in message and isinstance(message.get("result"), dict):
            for steer_id, new_id in list(self.pending_handoffs.values()):
                _emit_steer_ack(steer_id, "accepted", provider_ref=str(new_id))
            self.pending_handoffs.clear()
            self.pending_by_new.clear()
            self.on_update()
        self.waiting_suppressed = False
        return "latest"


def _finish_stopped_turn(turn: Turn) -> Message:
    error = turn.native.steps.last_error() if turn.native.steps is not None else None
    if outcome := failure("end_turn", error):
        return turn.result(*outcome)
    if not turn.reply:
        return turn.result("FAILED", "Antigravity ended without a reply")
    return turn.result("SUCCESS")


def run_turn(turn: Turn, prompt: str, *, turn_seq: int = 1) -> Message:
    conn = turn.connection
    # Discard any stray frames queued from the previous turn before starting this one.
    conn.drain_agy(conn.reject)
    request_id = conn.request(
        "session/prompt", {"sessionId": turn.sid, "prompt": [{"type": "text", "text": prompt}]}
    )
    steer = _SteerState(turn_seq=turn_seq, latest_request_id=request_id)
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
                if message.get("type") == "agentnave_steer":
                    bg_active = stopped is not None and bool(
                        any(turn.work.task_state(now))
                        or queued_reply
                        or (wake_grace_until is not None and now < wake_grace_until)
                        or waking_reply
                    )
                    if steer.handle(turn, message, stopped=stopped, background_active=bg_active):
                        stopped = wake_grace_until = None
                        quiet = now
                        had_post_tasks = queued_reply = waking_reply = False
                else:
                    turn.prompts.answer(message)
            elif "method" not in message:
                if steer.on_response(message) == "latest":
                    stop = response("session/prompt", message).get("stopReason")
                    error = (
                        turn.native.steps.last_error() if turn.native.steps is not None else None
                    )
                    if outcome := failure(stop, error):
                        return turn.result(*outcome)
                    stopped = quiet = now
                    turn.work.at_boundary = True
            elif turn.message(message):
                steer.on_update()
                quiet = now
                kind = obj(obj(message.get("params")).get("update")).get("sessionUpdate")
                if kind == "usage_update":
                    if not steer.pending_handoffs:
                        steer.waiting_suppressed = False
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
        turn.background(
            set() if steer.waiting_suppressed else tasks,
            False if steer.waiting_suppressed else (wake or queued_reply or awaiting_wake),
        )
        if stopped is None:
            continue
        if tasks or wake or queued_reply or awaiting_wake or turn.prompts.pending:
            quiet = now
        if not waking_reply and now - quiet >= QUIET_SECONDS:
            return _finish_stopped_turn(turn)


def _read_first_turn() -> Message:
    line = sys.stdin.buffer.readline()
    if not line:
        raise ValueError("Antigravity ACP requires a turn")
    return obj(json.loads(line))


def _turn_mcp_servers(turn: Message) -> list[Message]:
    raw = turn.get("mcp_servers")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("Antigravity ACP mcp_servers must be a list of objects")
    items = cast(list[object], raw)
    if not all(isinstance(item, dict) for item in items):
        raise ValueError("Antigravity ACP mcp_servers must be a list of objects")
    return [obj(item) for item in items]


def _check_turn(turn: Message, allowed: frozenset[str]) -> None:
    for key in ("prompt", "cwd"):
        if not isinstance(turn.get(key), str):
            raise ValueError(f"Antigravity ACP turn requires {key}")
    if frozenset(key for key in TURN_OPTIONS if isinstance(turn.get(key), str)) != allowed:
        raise ValueError("Antigravity ACP turn options differ from the launch signature")
    _turn_mcp_servers(turn)


def _next_turn(connection: Connection) -> Message | None:
    while True:
        # Between turns, the bridge never writes events to its stdout. Unexpected requests
        # still get a protocol reply so the agent cannot stall; stray live updates mean
        # leftover background work woke the session, so abandon the warm process.
        frame = connection.frame()
        if frame is None:
            continue
        source, message = frame
        if source == "stdin":
            if message is None:
                return None
            if message.get("type") in ("agentnave_steer", "agentnave_answer"):
                continue
            return message
        if message is None:
            continue
        update = obj(obj(message.get("params")).get("update")).get("sessionUpdate")
        if message.get("method") == "session/update" and update in _IDLE_LIVE_UPDATES:
            return None
        connection.reject(message)


def serve(command: list[str], allowed: frozenset[str], keep_alive: bool) -> int:
    data = _read_first_turn()
    _check_turn(data, allowed)
    connection = Connection(command, data["cwd"])
    sid, session = data.get("session_id"), None
    initial_mcps = _turn_mcp_servers(data)
    turn = None
    turn_seq = 0
    try:
        while data is not None:
            _check_turn(data, allowed)
            if _turn_mcp_servers(data) != initial_mcps:
                raise ValueError("Antigravity ACP helper serves only its original MCP servers")
            turn_seq += 1
            if session is None:
                sid, session = open_session(
                    connection,
                    data["cwd"],
                    sid,
                    mcp_servers=initial_mcps,
                    on_stdin=_reject_startup_steer,
                )
            if data.get("session_id") not in (None, sid):
                raise ValueError("Antigravity ACP helper serves only its original session")
            assert isinstance(sid, str)
            emit({"event": "init", "conversation_id": sid})
            configure(connection, sid, session, data, on_stdin=_reject_startup_steer)
            confirmed_model, confirmed_effort = current_model_effort(session)
            if confirmed_model:
                model_event: Message = {
                    "event": "session_model",
                    "conversation_id": sid,
                    "model": confirmed_model,
                }
                if confirmed_effort:
                    model_event["effort"] = confirmed_effort
                emit(model_event)
            turn = Turn(
                sid,
                connection,
                NativeTurn.before(sid),
                confirmed_model,
                confirmed_effort,
            )
            result = run_turn(turn, data["prompt"], turn_seq=turn_seq)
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
