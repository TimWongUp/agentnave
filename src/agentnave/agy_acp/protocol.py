"""Antigravity ACP initialization and session configuration built on ``acp_core``."""

from __future__ import annotations

import re
from collections.abc import Callable

from agentnave.acp_core.connection import AuthenticationError, Connection, Message, RpcError, obj
from agentnave.acp_core.protocol import (
    TURN_OPTIONS,
)
from agentnave.acp_core.protocol import (
    configure as _core_configure,
)
from agentnave.acp_core.protocol import (
    current_model as _core_current_model,
)
from agentnave.acp_core.protocol import (
    current_model_effort as _core_current_model_effort,
)
from agentnave.acp_core.protocol import (
    open_session as _core_open_session,
)

_VERSION = re.compile(r"^(?:v|agy_acp_server_)?(\d+)\.(\d+)\.(\d+)")


def _validate_agy_version(initialized: Message) -> None:
    version = obj(initialized.get("agentInfo")).get("version")
    parts = _VERSION.match(str(version))
    if parts is None or tuple(map(int, parts.groups())) < (1, 5, 1):
        raise ValueError(
            f"AgentNave requires agy 1.5.1 or later, got {version!r}; update agy and retry"
        )


def _map_agy_rpc_error(exc: RpcError) -> Exception | None:
    if exc.code == -32000 or "no browser is available here" in exc.detail.lower():
        return AuthenticationError("Antigravity login required in the agy CLI")
    return None


def open_session(
    connection: Connection,
    cwd: str,
    session_id: str | None,
    *,
    mcp_servers: list[Message] | None = None,
    on_stdin: Callable[[Message], bool] | None = None,
) -> tuple[str, Message]:
    return _core_open_session(
        connection,
        cwd,
        session_id,
        mcp_servers=mcp_servers,
        resume_method="session/resume",
        validate_agent_info=_validate_agy_version,
        map_rpc_error=_map_agy_rpc_error,
        on_stdin=on_stdin,
        label="Antigravity",
    )


def current_model_effort(session: Message) -> tuple[str | None, str | None]:
    return _core_current_model_effort(session, combine_effort_suffix=True)


def current_model(session: Message) -> str | None:
    return _core_current_model(session, combine_effort_suffix=True)


def configure(
    connection: Connection,
    sid: str,
    session: Message,
    turn: Message,
    *,
    on_stdin: Callable[[Message], bool] | None = None,
) -> None:
    _core_configure(
        connection,
        sid,
        session,
        turn,
        on_stdin=on_stdin,
        label="Antigravity",
        unavailable_hint="not reported by agy",
        combine_effort_suffix=True,
    )


__all__ = [
    "TURN_OPTIONS",
    "configure",
    "current_model",
    "current_model_effort",
    "open_session",
]
