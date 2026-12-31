"""Thin Antigravity ACP helper layer built on ``agentnave.acp_core`` (ADR-0141).

Concurrent session/prompt live-steer handoff adapted from T3 Code (MIT,
LICENSE-t3code.txt).
"""

from __future__ import annotations

import argparse
import os
import time
from dataclasses import dataclass
from typing import cast

from agentnave.acp_core.connection import Message, obj
from agentnave.acp_core.outcome import Tool
from agentnave.acp_core.runner import (
    SteerState,
    check_turn,
    emit,
    next_turn,
    reject_startup_steer,
    run_turn,
)
from agentnave.acp_core.runner import Turn as _CoreTurn
from agentnave.acp_core.runner import serve as _core_serve
from agentnave.agy_acp.background import (
    QUIET_SECONDS,
    SPONTANEOUS_REPLY_SILENCE_SECONDS,
    WAKE_GRACE_SECONDS,
    Work,
)
from agentnave.agy_acp.connection import Connection
from agentnave.agy_acp.native import NativeTurn
from agentnave.agy_acp.outcome import failure
from agentnave.agy_acp.protocol import (
    TURN_OPTIONS,
    configure,
    current_model_effort,
    open_session,
)
from agentnave.native_prompts import mask_secrets


@dataclass
class _AgyTurnHooks:
    native: NativeTurn
    work: Work
    label: str = "Antigravity"
    quiet_seconds: float = QUIET_SECONDS
    wake_grace_seconds: float = WAKE_GRACE_SECONDS
    spontaneous_reply_silence_seconds: float = SPONTANEOUS_REPLY_SILENCE_SECONDS
    usage_marks_boundary: bool = True

    def on_tool_update(self, key: str, tool: Tool) -> None:
        self.work.record_tool(key, tool)

    def task_state(self, now: float, tools: dict[str, Tool]) -> tuple[set[str], bool]:
        self.work.tools = tools
        return self.work.task_state(now)

    def only_background(self, tasks: set[str], tools: dict[str, Tool], at_boundary: bool) -> bool:
        self.work.tools = tools
        self.work.at_boundary = at_boundary
        return self.work.only_background(tasks, at_boundary=at_boundary)

    def native_model(self) -> str | None:
        return self.native.model()

    def last_error(self) -> str | None:
        return self.native.steps.last_error() if self.native.steps is not None else None

    def classify_failure(self, stop: object, error: str | None) -> tuple[str, str] | None:
        return failure(stop, error)

    def has_daemon(self, tools: dict[str, Tool]) -> bool:
        return any(
            tool.kind == "execute" and obj(tool.raw_input).get("IsDaemon") is True
            for tool in tools.values()
        )


def _dynamic_emit(event: Message) -> None:
    emit(event)


class Turn(_CoreTurn):
    def __init__(
        self,
        sid: str,
        connection: Connection,
        native: NativeTurn,
        fallback_model: str | None,
        fallback_effort: str | None = None,
    ) -> None:
        self.native = native
        self.work = Work(native)
        hooks = _AgyTurnHooks(native=native, work=self.work)
        super().__init__(
            sid=sid,
            connection=connection,
            fallback_model=fallback_model,
            fallback_effort=fallback_effort,
            hooks=hooks,
            permission_policy="ask",
            emit_fn=_dynamic_emit,
            tools=self.work.tools,
        )


class _SteerState(SteerState):
    def __init__(self, turn_seq: int, latest_request_id: int) -> None:
        super().__init__(
            turn_seq=turn_seq,
            latest_request_id=latest_request_id,
            emit_fn=_dynamic_emit,
        )


def _reject_startup_steer(message: Message) -> bool:
    return reject_startup_steer(message, emit_fn=_dynamic_emit)


def _check_turn(turn: Message, allowed: frozenset[str]) -> None:
    check_turn(turn, allowed, label="Antigravity ACP", strict_options=True)


def _next_turn(connection: Connection) -> Message | None:
    return next_turn(connection)


def serve(command: list[str], allowed: frozenset[str], keep_alive: bool) -> int:
    return _core_serve(
        command,
        allowed,
        keep_alive,
        label="Antigravity ACP",
        connection_factory=Connection,
        open_session_fn=open_session,
        configure_fn=configure,
        current_model_effort_fn=current_model_effort,
        turn_factory=lambda sid, conn, model, effort: Turn(
            sid,
            cast(Connection, conn),
            NativeTurn.before(sid),
            model,
            effort,
        ),
        run_turn_fn=run_turn,
        emit_fn=_dynamic_emit,
        on_startup_stdin=_reject_startup_steer,
    )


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


__all__ = [
    "Turn",
    "_SteerState",
    "_check_turn",
    "_next_turn",
    "_reject_startup_steer",
    "emit",
    "main",
    "run_turn",
    "serve",
    "time",
]
