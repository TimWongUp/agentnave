"""Keep an Antigravity invocation open for command, schedule and subagent wakeups.

Background tool and child tracking adapted from T3 Code's AntigravityProtocol.ts
and AntigravityChildWork.ts. Copyright (c) 2026 T3 Tools Inc. Licensed under MIT.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from agentnave.acp_core.connection import Message, obj
from agentnave.acp_core.outcome import Tool as _CoreTool
from agentnave.agy_acp.native import NativeTurn

QUIET_SECONDS = 0.6
WAKE_GRACE_SECONDS = 5.0
SPONTANEOUS_REPLY_SILENCE_SECONDS = 120.0
_DISK_POLL_SECONDS = 0.2
_ACTIVE = {"pending", "in_progress"}
_SCHEDULE_NAMES = {"schedule", "run schedule", "running schedule"}
_CHILD_NAMES = {"invoke_subagent", "start_subagent"}


def tool_outlives_prompt(tool: _CoreTool) -> bool:
    if tool.status not in _ACTIVE:
        return False
    if tool.name in _SCHEDULE_NAMES or tool.name in _CHILD_NAMES:
        return True
    return tool.kind == "execute" and obj(tool.raw_input).get("IsDaemon") is not True


@dataclass
class Tool(_CoreTool):
    def outlives_prompt(self) -> bool:
        return tool_outlives_prompt(self)


@dataclass
class Work:
    native: NativeTurn
    tools: dict[str, _CoreTool] = field(default_factory=dict[str, _CoreTool])
    children: set[str] = field(default_factory=set[str])
    at_boundary: bool = False
    _poll_at: float = 0
    _native_tasks: set[str] = field(default_factory=set[str])
    _native_wake: bool = False

    def record_tool(self, key: str, tool: _CoreTool) -> None:
        self.tools[key] = tool
        if tool.name in _CHILD_NAMES:
            if tool.status == "failed":
                self.children.discard(key)
            else:
                self.children.add(key)

    def update_tool(self, update: Message) -> tuple[str, _CoreTool] | None:
        key = update.get("toolCallId")
        if not isinstance(key, str) or not key:
            return None
        tool = self.tools.setdefault(key, Tool())
        tool.update(update)
        self.record_tool(key, tool)
        return key, tool

    def task_state(self, now: float) -> tuple[set[str], bool]:
        if now >= self._poll_at:
            self._native_tasks, self._native_wake = self.native.background(self.children)
            self._poll_at = now + _DISK_POLL_SECONDS
        tasks = {key for key, tool in self.tools.items() if tool_outlives_prompt(tool)}
        return tasks | self._native_tasks, self._native_wake

    def only_background(self, tasks: set[str], *, at_boundary: bool | None = None) -> bool:
        boundary = self.at_boundary if at_boundary is None else at_boundary
        return boundary and all(
            tool.status not in _ACTIVE
            or key in tasks
            or (tool.kind == "execute" and obj(tool.raw_input).get("IsDaemon") is True)
            for key, tool in self.tools.items()
        )
