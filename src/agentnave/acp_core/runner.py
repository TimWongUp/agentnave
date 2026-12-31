"""Reusable ACP session and turn loop with optional live steer and provider hooks.

Concurrent session/prompt live-steer handoff adapted from T3 Code (MIT,
LICENSE-t3code.txt).
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, Protocol, cast

from agentnave.acp_core.connection import (
    AuthenticationError,
    Connection,
    Message,
    RpcError,
    obj,
    response,
)
from agentnave.acp_core.outcome import Tool, classify_failure, extract_usage, tool_category
from agentnave.acp_core.prompts import Emit, PermissionPolicy, Prompts
from agentnave.acp_core.protocol import (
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


class TurnHooks(Protocol):
    label: str
    quiet_seconds: float
    wake_grace_seconds: float
    spontaneous_reply_silence_seconds: float
    usage_marks_boundary: bool

    def on_tool_update(self, key: str, tool: Tool) -> None: ...

    def task_state(self, now: float, tools: dict[str, Tool]) -> tuple[set[str], bool]: ...

    def only_background(
        self, tasks: set[str], tools: dict[str, Tool], at_boundary: bool
    ) -> bool: ...

    def native_model(self) -> str | None: ...

    def last_error(self) -> str | None: ...

    def classify_failure(self, stop: object, error: str | None) -> tuple[str, str] | None: ...

    def has_daemon(self, tools: dict[str, Tool]) -> bool: ...


class NullTurnHooks:
    """Zero-overhead default hooks for standard ACP servers."""

    label: str = "ACP"
    quiet_seconds: float = 0.0
    wake_grace_seconds: float = 0.0
    spontaneous_reply_silence_seconds: float = 0.0
    usage_marks_boundary: bool = False

    def on_tool_update(self, key: str, tool: Tool) -> None:
        return None

    def task_state(self, now: float, tools: dict[str, Tool]) -> tuple[set[str], bool]:
        return set(), False

    def only_background(self, tasks: set[str], tools: dict[str, Tool], at_boundary: bool) -> bool:
        return False

    def native_model(self) -> str | None:
        return None

    def last_error(self) -> str | None:
        return None

    def classify_failure(self, stop: object, error: str | None) -> tuple[str, str] | None:
        return classify_failure(stop, error, label=self.label)

    def has_daemon(self, tools: dict[str, Tool]) -> bool:
        return False


@dataclass
class Turn:
    sid: str
    connection: Connection
    fallback_model: str | None = None
    fallback_effort: str | None = None
    hooks: TurnHooks = field(default_factory=NullTurnHooks)
    permission_policy: PermissionPolicy = "ask"
    emit_fn: Emit = emit
    tools: dict[str, Tool] = field(default_factory=dict[str, Tool])
    at_boundary: bool = False
    prompts: Prompts = field(init=False)
    _reply: list[str] = field(default_factory=list[str])
    _last_reply: str = ""
    _size: int = 0
    _reasoning: bool = False
    _waiting_state: tuple[bool, frozenset[str]] = (False, frozenset())
    _usage: dict[str, int | float] | None = None

    def __post_init__(self) -> None:
        self.prompts = Prompts(
            self.connection,
            self.emit_fn,
            permission_policy=self.permission_policy,
        )

    def _step(self, kind: str, **values: object) -> None:
        self.emit_fn({"event": "step_update", "step_update": {"step_type": kind, **values}})

    @property
    def waiting(self) -> bool:
        return self._waiting_state[0]

    @property
    def reply(self) -> str:
        return "".join(self._reply).strip() or self._last_reply

    def update_tool(self, update: Message) -> tuple[str, Tool] | None:
        key = update.get("toolCallId")
        if not isinstance(key, str) or not key:
            return None
        tool = self.tools.setdefault(key, Tool())
        tool.update(update)
        self.hooks.on_tool_update(key, tool)
        return key, tool

    def message(self, message: Message) -> bool:
        method, params = message.get("method"), obj(message.get("params"))
        if method and "id" in message:
            key = obj(params.get("toolCall")).get("toolCallId")
            tool = self.tools.get(key) if isinstance(key, str) else None
            name = tool.name if tool else str(obj(params.get("toolCall")).get("kind") or "tool")
            self.prompts.ask(message, self.sid, name, tool.raw_input if tool else None)
            return True
        if method != "session/update" or params.get("sessionId") != self.sid:
            return False
        return self.update(obj(params.get("update")))

    def update(self, update: Message) -> bool:
        kind = update.get("sessionUpdate")
        if kind in ("agent_message_chunk", "agent_thought_chunk"):
            if self.at_boundary and self._reply:
                self._last_reply = self.reply
                self._reply.clear()
            self.at_boundary = False
            if kind == "agent_thought_chunk":
                if not self._reasoning:
                    self._step("thinking", state="ACTIVE")
                self._reasoning = True
            else:
                self._reasoning = False
                if isinstance(text := obj(update.get("content")).get("text"), str) and text:
                    self._size += len(text)
                    if self._size > _REPLY_LIMIT:
                        raise ValueError(f"{self.connection.label} reply exceeded its output limit")
                    self._reply.append(text)
                    self._step("agent_response", state="ACTIVE", text_delta=text)
            return True
        if kind in ("tool_call", "tool_call_update") and (tracked := self.update_tool(update)):
            key, tool = tracked
            if kind == "tool_call" and self._reply:
                self._last_reply = self.reply
                self._reply.clear()
            if kind == "tool_call":
                self.at_boundary = False
            self._reasoning = False
            self._step(
                "tool",
                step_index=key,
                tool_name=tool.name,
                state=tool.status,
                category=tool_category(tool.kind),
            )
            return True
        if kind == "usage_update":
            if self.hooks.usage_marks_boundary:
                self.at_boundary = True
            if parsed_usage := extract_usage(update):
                self._usage = parsed_usage
            return True
        return False

    def background(self, tasks: set[str], wake: bool) -> None:
        waiting = (
            (bool(tasks) or wake)
            and self.hooks.only_background(tasks, self.tools, self.at_boundary)
            and not self.prompts.pending
            and bool(self.reply)
        )
        state = waiting, frozenset(tasks if waiting else ())
        if state != self._waiting_state:
            self._waiting_state = state
            self.emit_fn(
                {
                    "event": "agentnave_background_tasks",
                    "conversation_id": self.sid,
                    "waiting": waiting,
                    "only_background": waiting,
                    "task_ids": sorted(state[1]),
                    "reply": self.reply[: 512 * 1024] if waiting else None,
                    "model": (self.hooks.native_model() or self.fallback_model)
                    if waiting
                    else None,
                }
            )

    def result(
        self, status: str, error: str | None = None, *, warnings: tuple[str, ...] = ()
    ) -> Message:
        native_model = self.hooks.native_model()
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


def emit_steer_ack(
    steer_id: str,
    status: Literal["accepted", "rejected"],
    *,
    reason: str | None = None,
    provider_ref: str | None = None,
    emit_fn: Emit = emit,
) -> None:
    event: Message = {"type": "agentnave_steer_ack", "steer_id": steer_id, "status": status}
    if reason is not None:
        event["reason"] = reason
    if provider_ref is not None:
        event["provider_ref"] = provider_ref
    emit_fn(event)


def reject_startup_steer(message: Message, *, emit_fn: Emit = emit) -> bool:
    kind = message.get("type")
    if kind == "agentnave_steer":
        steer_id = message.get("steer_id")
        if isinstance(steer_id, str) and steer_id:
            emit_steer_ack(steer_id, "rejected", reason="no active turn to steer", emit_fn=emit_fn)
        return True
    return kind == "agentnave_answer"


def cancel_turn(connection: Connection, sid: str) -> None:
    """Send a standard ACP ``session/cancel`` notification."""
    connection.send(method="session/cancel", params={"sessionId": sid})


@dataclass
class SteerState:
    turn_seq: int
    latest_request_id: int
    emit_fn: Emit = emit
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
        emit_fn = turn.emit_fn
        steer_id = message.get("steer_id")
        if not isinstance(steer_id, str) or not steer_id:
            return False
        text = message.get("message")
        if not isinstance(text, str) or not text.strip():
            emit_steer_ack(steer_id, "rejected", reason="empty steer message", emit_fn=emit_fn)
            return False
        seq = message.get("turn_seq")
        if type(seq) is not int or seq != self.turn_seq:
            emit_steer_ack(steer_id, "rejected", reason="stale turn sequence", emit_fn=emit_fn)
            return False
        if turn.prompts.pending:
            emit_steer_ack(steer_id, "rejected", reason="native prompt pending", emit_fn=emit_fn)
            return False
        if stopped is not None and not background_active:
            emit_steer_ack(steer_id, "rejected", reason="turn already ended", emit_fn=emit_fn)
            return False
        new_id = turn.connection.request(
            "session/prompt",
            {"sessionId": turn.sid, "prompt": [{"type": "text", "text": text}]},
        )
        if not turn.connection.flush_writes():
            raise RuntimeError(f"{turn.connection.label} stdin failed")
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
            emit_steer_ack(steer_id, "accepted", provider_ref=str(new_id), emit_fn=emit_fn)
        return True

    def on_update(self) -> None:
        if not self.awaiting_liveness:
            return
        for new_id, steer_id in list(self.awaiting_liveness.items()):
            emit_steer_ack(steer_id, "accepted", provider_ref=str(new_id), emit_fn=self.emit_fn)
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
                    emit_steer_ack(
                        steer_id, "accepted", provider_ref=str(new_id), emit_fn=self.emit_fn
                    )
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
            emit_steer_ack(steer_id, "rejected", reason=err.detail, emit_fn=self.emit_fn)
            return "ignored"
        if "error" not in message and isinstance(message.get("result"), dict):
            for steer_id, new_id in list(self.pending_handoffs.values()):
                emit_steer_ack(steer_id, "accepted", provider_ref=str(new_id), emit_fn=self.emit_fn)
            self.pending_handoffs.clear()
            self.pending_by_new.clear()
            self.on_update()
        self.waiting_suppressed = False
        return "latest"


def _finish_stopped_turn(turn: Turn) -> Message:
    error = turn.hooks.last_error()
    if outcome := turn.hooks.classify_failure("end_turn", error):
        return turn.result(*outcome)
    if not turn.reply:
        return turn.result("FAILED", f"{turn.hooks.label} ended without a reply")
    return turn.result("SUCCESS")


def run_turn(turn: Turn, prompt: str, *, turn_seq: int = 1) -> Message:
    conn = turn.connection
    # Discard any stray frames queued from the previous turn before starting this one.
    conn.drain_agent(conn.reject)
    request_id = conn.request(
        "session/prompt", {"sessionId": turn.sid, "prompt": [{"type": "text", "text": prompt}]}
    )
    steer = SteerState(turn_seq=turn_seq, latest_request_id=request_id, emit_fn=turn.emit_fn)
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
                if source == "stdin" and conn.ignore_stdin_eof:
                    conn.mark_stdin_eof()
                    turn.prompts.cancel_pending()
                    continue
                raise RuntimeError(f"{conn.label} input closed during the turn")
            if source == "stdin":
                kind = message.get("type")
                if kind == "agentnave_steer":
                    bg_active = stopped is not None and bool(
                        any(turn.hooks.task_state(now, turn.tools))
                        or queued_reply
                        or (wake_grace_until is not None and now < wake_grace_until)
                        or waking_reply
                    )
                    if steer.handle(turn, message, stopped=stopped, background_active=bg_active):
                        stopped = wake_grace_until = None
                        quiet = now
                        had_post_tasks = queued_reply = waking_reply = False
                elif kind == "agentnave_cancel":
                    turn.prompts.cancel_all()
                    cancel_turn(conn, turn.sid)
                else:
                    turn.prompts.answer(message)
            elif "method" not in message:
                if steer.on_response(message) == "latest":
                    prompt_result = response("session/prompt", message)
                    if parsed_usage := extract_usage(prompt_result):
                        merged_usage = dict(turn._usage) if turn._usage else {}  # pyright: ignore[reportPrivateUsage]
                        merged_usage.update(parsed_usage)
                        turn._usage = merged_usage  # pyright: ignore[reportPrivateUsage]
                    stop = prompt_result.get("stopReason")
                    error = turn.hooks.last_error()
                    if outcome := turn.hooks.classify_failure(stop, error):
                        return turn.result(*outcome)
                    stopped = quiet = now
                    turn.at_boundary = True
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
        if stopped is None and not turn.at_boundary and not turn.waiting:
            continue
        tasks, wake = turn.hooks.task_state(now, turn.tools)
        if wake and not previous_wake:
            queued_reply = True
        previous_wake = wake
        if stopped is not None:
            if tasks:
                had_post_tasks = True
                wake_grace_until = None
            elif had_post_tasks and not waking_reply and wake_grace_until is None:
                had_post_tasks = False
                wake_grace_until = now + turn.hooks.wake_grace_seconds
            if (
                waking_reply
                and not tasks
                and not turn.prompts.pending
                and now - quiet >= turn.hooks.spontaneous_reply_silence_seconds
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
        if not waking_reply and now - quiet >= turn.hooks.quiet_seconds:
            return _finish_stopped_turn(turn)


def read_first_turn(*, label: str = "ACP") -> Message:
    line = sys.stdin.buffer.readline()
    if not line:
        raise ValueError(f"{label} requires a turn")
    return obj(json.loads(line))


def turn_mcp_servers(turn: Message, *, label: str = "ACP") -> list[Message]:
    raw = turn.get("mcp_servers")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"{label} mcp_servers must be a list of objects")
    items = cast(list[object], raw)
    if not all(isinstance(item, dict) for item in items):
        raise ValueError(f"{label} mcp_servers must be a list of objects")
    return [obj(item) for item in items]


def check_turn(
    turn: Message,
    allowed: frozenset[str],
    *,
    label: str = "ACP",
    strict_options: bool = True,
) -> None:
    for key in ("prompt", "cwd"):
        if not isinstance(turn.get(key), str):
            raise ValueError(f"{label} turn requires {key}")
    present = frozenset(key for key in TURN_OPTIONS if isinstance(turn.get(key), str))
    if strict_options:
        if present != allowed:
            raise ValueError(f"{label} turn options differ from the launch signature")
    elif not present.issubset(allowed):
        raise ValueError(f"{label} turn options exceed the allowed options")
    turn_mcp_servers(turn, label=label)


def next_turn(connection: Connection) -> Message | None:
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
            if message.get("type") in ("agentnave_steer", "agentnave_answer", "agentnave_cancel"):
                continue
            return message
        if message is None:
            continue
        update = obj(obj(message.get("params")).get("update")).get("sessionUpdate")
        if message.get("method") == "session/update" and update in _IDLE_LIVE_UPDATES:
            return None
        connection.reject(message)


def serve(
    command: list[str],
    allowed: frozenset[str],
    keep_alive: bool,
    *,
    permission_policy: PermissionPolicy = "ask",
    resume_method: str = "session/load",
    strict_options: bool = True,
    label: str = "ACP",
    connection_factory: Callable[[list[str], str], Connection] | None = None,
    open_session_fn: Callable[..., tuple[str, Message]] | None = None,
    configure_fn: Callable[..., None] | None = None,
    current_model_effort_fn: Callable[[Message], tuple[str | None, str | None]] = (
        current_model_effort
    ),
    hooks_factory: Callable[[str], TurnHooks] | None = None,
    turn_factory: Callable[[str, Connection, str | None, str | None], Turn] | None = None,
    run_turn_fn: Callable[..., Message] = run_turn,
    emit_fn: Emit = emit,
    on_startup_stdin: Callable[[Message], bool] | None = None,
) -> int:
    data = read_first_turn(label=label)
    check_turn(data, allowed, label=label, strict_options=strict_options)

    def _default_connection(cmd: list[str], cwd: str) -> Connection:
        return Connection(cmd, cwd, label=label, ignore_stdin_eof=not keep_alive)

    conn_factory: Callable[[list[str], str], Connection] = connection_factory or _default_connection
    connection = conn_factory(command, data["cwd"])
    sid, session = data.get("session_id"), None
    initial_mcps = turn_mcp_servers(data, label=label)
    turn: Turn | None = None
    turn_seq = 0

    def _default_startup_stdin(msg: Message) -> bool:
        return reject_startup_steer(msg, emit_fn=emit_fn)

    startup_stdin: Callable[[Message], bool] = on_startup_stdin or _default_startup_stdin
    try:
        while data is not None:
            check_turn(data, allowed, label=label, strict_options=strict_options)
            if turn_mcp_servers(data, label=label) != initial_mcps:
                raise ValueError(f"{label} helper serves only its original MCP servers")
            turn_seq += 1
            if session is None:
                if open_session_fn is not None:
                    sid, session = open_session_fn(
                        connection,
                        data["cwd"],
                        sid,
                        mcp_servers=initial_mcps,
                        on_stdin=startup_stdin,
                    )
                else:
                    sid, session = open_session(
                        connection,
                        data["cwd"],
                        sid,
                        mcp_servers=initial_mcps,
                        resume_method=resume_method,
                        on_stdin=startup_stdin,
                        label=label,
                    )
            if data.get("session_id") not in (None, sid):
                raise ValueError(f"{label} helper serves only its original session")
            assert isinstance(sid, str)
            emit_fn({"event": "init", "conversation_id": sid})
            if configure_fn is not None:
                configure_fn(connection, sid, session, data, on_stdin=startup_stdin)
            else:
                configure(connection, sid, session, data, on_stdin=startup_stdin, label=label)
            confirmed_model, confirmed_effort = current_model_effort_fn(session)
            if confirmed_model:
                model_event: Message = {
                    "event": "session_model",
                    "conversation_id": sid,
                    "model": confirmed_model,
                }
                if confirmed_effort:
                    model_event["effort"] = confirmed_effort
                emit_fn(model_event)
            if turn_factory is not None:
                turn = turn_factory(sid, connection, confirmed_model, confirmed_effort)
            else:
                hooks = hooks_factory(sid) if hooks_factory is not None else NullTurnHooks()
                turn = Turn(
                    sid=sid,
                    connection=connection,
                    fallback_model=confirmed_model,
                    fallback_effort=confirmed_effort,
                    hooks=hooks,
                    permission_policy=permission_policy,
                    emit_fn=emit_fn,
                )
            result = run_turn_fn(turn, data["prompt"], turn_seq=turn_seq)
            turn.prompts.close()
            okay = obj(result["result"])["status"] == "SUCCESS"
            has_daemon = turn.hooks.has_daemon(turn.tools)
            if not (keep_alive and okay and not has_daemon):
                connection.close()
                emit_fn(result)
                return int(not okay)
            emit_fn(result)
            turn = None
            data = None
            data = next_turn(connection)
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        message = mask_secrets(str(exc))[:16000]
        status = "BLOCKED" if isinstance(exc, AuthenticationError) else "FAILED"
        connection.close()
        if turn is not None:
            turn.prompts.close()
            emit_fn(turn.result(status, message))
        elif data is not None:
            emit_fn(
                {
                    "event": "result",
                    "result": {"status": status, "error": message, "conversation_id": sid},
                }
            )
        return 1
    finally:
        if connection.process.poll() is None:
            connection.close()
