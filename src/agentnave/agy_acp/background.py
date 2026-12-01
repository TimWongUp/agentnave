"""Keep an invocation open for command, schedule and subagent wakeups.

Background tool and child tracking adapted from T3 Code's AntigravityProtocol.ts
and AntigravityChildWork.ts. Copyright (c) 2026 T3 Tools Inc. Licensed under MIT.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from agentnave.agy_acp.connection import Message, obj
from agentnave.agy_acp.native import NativeTurn

QUIET_SECONDS = 0.6
WAKE_GRACE_SECONDS = 5.0
SPONTANEOUS_REPLY_SILENCE_SECONDS = 120.0
_DISK_POLL_SECONDS = 0.2
_ACTIVE = {"pending", "in_progress"}
_SCHEDULE_NAMES = {"schedule", "run schedule", "running schedule"}
_CHILD_NAMES = {"invoke_subagent", "start_subagent"}


def _tool_name(update: Message) -> str:
    for value in (
        obj(update.get("_meta")).get("toolName"),
        update.get("title"),
        update.get("kind"),
    ):
        if isinstance(value, str):
            name = value.lower().removeprefix("running ").removeprefix("run ").removesuffix("?")
            if re.fullmatch(r"[a-z_][a-z0-9_]{0,63}", name):
                return name
    return "tool"


@dataclass
class Tool:
    name: str = "tool"
    kind: str = ""
    status: str = ""
    raw_input: object = None

    def update(self, data: Message) -> None:
        if data.get("title") or data.get("_meta") or self.name == "tool":
            name = _tool_name(data)
            if name != "tool":
                self.name = name
        if isinstance(kind := data.get("kind"), str):
            self.kind = kind
        if isinstance(status := data.get("status"), str):
            self.status = status
        if data.get("rawInput") is not None:
            self.raw_input = data["rawInput"]

    def outlives_prompt(self) -> bool:
        if self.status not in _ACTIVE:
            return False
        if self.name in _SCHEDULE_NAMES or self.name in _CHILD_NAMES:
            return True
        return self.kind == "execute" and obj(self.raw_input).get("IsDaemon") is not True


@dataclass
class Work:
    native: NativeTurn
    tools: dict[str, Tool] = field(default_factory=dict[str, Tool])
    children: set[str] = field(default_factory=set[str])
    at_boundary: bool = False
    _poll_at: float = 0
    _native_tasks: set[str] = field(default_factory=set[str])
    _native_wake: bool = False

    def update_tool(self, update: Message) -> tuple[str, Tool] | None:
        key = update.get("toolCallId")
        if not isinstance(key, str) or not key:
            return None
        tool = self.tools.setdefault(key, Tool())
        tool.update(update)
        if tool.name in _CHILD_NAMES:
            if tool.status == "failed":
                self.children.discard(key)
            else:
                self.children.add(key)
        return key, tool

    def task_state(self, now: float) -> tuple[set[str], bool]:
        if now >= self._poll_at:
            self._native_tasks, self._native_wake = self.native.background(self.children)
            self._poll_at = now + _DISK_POLL_SECONDS
        tasks = {key for key, tool in self.tools.items() if tool.outlives_prompt()}
        return tasks | self._native_tasks, self._native_wake

    def only_background(self, tasks: set[str]) -> bool:
        return self.at_boundary and all(
            tool.status not in _ACTIVE
            or key in tasks
            or (tool.kind == "execute" and obj(tool.raw_input).get("IsDaemon") is True)
            for key, tool in self.tools.items()
        )
