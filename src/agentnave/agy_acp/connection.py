"""Antigravity ACP stdio transport built on ``agentnave.acp_core.connection``."""

from __future__ import annotations

import subprocess
from collections.abc import Callable

from agentnave.acp_core.connection import (
    LINE_LIMIT,
    AuthenticationError,
    Frame,
    Message,
    RpcError,
    Source,
    obj,
    objects,
    response,
)
from agentnave.acp_core.connection import Connection as _CoreConnection


def _detect_agy_auth(line: bytes) -> str | None:
    if b"open the following link to authenticate" in line.lower():
        return "Antigravity login required in the agy CLI"
    return None


class Connection(_CoreConnection):
    label: str = "Antigravity ACP"
    agent_source: Source = "agy"

    def __init__(self, command: list[str], cwd: str) -> None:
        super().__init__(
            command,
            cwd,
            label="Antigravity ACP",
            agent_source="agy",
            auth_error_detector=_detect_agy_auth,
        )

    def drain_agy(self, incoming: Callable[[Message], None]) -> None:
        super().drain_agent(incoming)

    def drain_agent(self, incoming: Callable[[Message], None]) -> None:
        self.drain_agy(incoming)


__all__ = [
    "AuthenticationError",
    "Connection",
    "Frame",
    "LINE_LIMIT",
    "Message",
    "RpcError",
    "Source",
    "obj",
    "objects",
    "response",
    "subprocess",
]
