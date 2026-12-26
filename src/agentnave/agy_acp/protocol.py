"""Antigravity ACP initialization and session configuration."""

from __future__ import annotations

import re
from collections.abc import Callable

from agentnave import __version__
from agentnave.agy_acp.connection import (
    AuthenticationError,
    Connection,
    Message,
    RpcError,
    obj,
    objects,
)

_VERSION = re.compile(r"^(?:v|agy_acp_server_)?(\d+)\.(\d+)\.(\d+)")
TURN_OPTIONS = ("model", "effort", "mode")


def open_session(
    connection: Connection,
    cwd: str,
    session_id: str | None,
    *,
    mcp_servers: list[Message] | None = None,
    on_stdin: Callable[[Message], bool] | None = None,
) -> tuple[str, Message]:
    initialized = connection.call(
        "initialize",
        {
            "protocolVersion": 1,
            "clientInfo": {"name": "agentnave", "version": __version__},
            "clientCapabilities": {
                "fs": {"readTextFile": False, "writeTextFile": False},
                "terminal": False,
                "elicitation": {"form": {}},
            },
        },
        connection.reject,
        on_stdin=on_stdin,
    )
    version = obj(initialized.get("agentInfo")).get("version")
    parts = _VERSION.match(str(version))
    negotiated = initialized.get("protocolVersion")
    if type(negotiated) is not int or negotiated != 1:
        raise ValueError("Antigravity did not negotiate ACP protocol version 1")
    if parts is None or tuple(map(int, parts.groups())) < (1, 5, 1):
        raise ValueError(
            f"AgentNave requires agy 1.5.1 or later, got {version!r}; update agy and retry"
        )

    params: Message = {"cwd": cwd, "mcpServers": list(mcp_servers) if mcp_servers else []}
    try:
        if session_id is None:
            session = connection.call("session/new", params, connection.reject, on_stdin=on_stdin)
            session_id = session.get("sessionId")
        else:
            session = connection.call(
                "session/resume",
                {**params, "sessionId": session_id},
                connection.reject,
                on_stdin=on_stdin,
            )
    except RpcError as exc:
        if exc.code == -32000 or "no browser is available here" in exc.detail.lower():
            raise AuthenticationError("Antigravity login required in the agy CLI") from exc
        raise
    if not isinstance(session_id, str) or not re.fullmatch(r"[\w-]{1,128}", session_id, re.ASCII):
        raise ValueError("Antigravity returned no valid native session ID")
    return session_id, session


def _config(session: Message, key: str) -> Message:
    entries = objects(session.get("configOptions"))
    empty: Message = {}
    return next(
        (entry for entry in entries if entry.get("category") == key),
        next((entry for entry in entries if entry.get("id") == key), empty),
    )


def _value(session: Message, key: str) -> str:
    value = _config(session, key).get("currentValue")
    return value if isinstance(value, str) else ""


def current_model_effort(session: Message) -> tuple[str | None, str | None]:
    """Return the confirmed (model_id, thought_level) from an ACP session payload."""
    family, effort = _value(session, "model"), _value(session, "thought_level")
    models = obj(session.get("models"))
    native = models.get("currentModelId")
    if not family:
        return (native if isinstance(native, str) else None), None
    if effort:
        if family.endswith("-" + effort):
            return family, effort
        full = f"{family}-{effort}"
        available = {
            item["modelId"]
            for item in objects(models.get("availableModels"))
            if isinstance(item.get("modelId"), str)
        }
        if available:
            if full in available:
                return full, effort
            if family in available:
                return family, None
        if not isinstance(native, str) or native != family:
            return full, effort
    return family, None


def current_model(session: Message) -> str | None:
    return current_model_effort(session)[0]


def _available(session: Message, key: str) -> str:
    if key == "model":
        options = objects(obj(session.get("models")).get("availableModels"))
        slugs = [item["modelId"] for item in options if isinstance(item.get("modelId"), str)]
        if slugs:
            return ", ".join(slugs)
    if key == "mode" and not _config(session, key):
        return ", ".join(
            str(item["id"])
            for item in objects(obj(session.get("modes")).get("availableModes"))
            if "id" in item
        )
    return ", ".join(
        str(item["value"])
        for item in objects(_config(session, key).get("options"))
        if "value" in item
    )


def _selected(session: Message, key: str, wanted: str) -> bool:
    if key == "model":
        return wanted in (current_model(session), _value(session, "model"))
    return _value(session, key) == wanted


def _set_config(
    connection: Connection,
    sid: str,
    session: Message,
    key: str,
    wanted: str,
    *,
    on_stdin: Callable[[Message], bool] | None = None,
) -> None:
    entry = _config(session, key)
    if key != "model" and _selected(session, key, wanted):
        return
    available = _available(session, key) or "not reported by agy"
    invalid = f"Antigravity {key} {wanted!r} is unavailable. Available: {available}"
    try:
        if key == "mode" and not entry:
            available_modes = {
                str(item["id"])
                for item in objects(obj(session.get("modes")).get("availableModes"))
                if "id" in item
            }
            if available_modes and wanted not in available_modes:
                raise ValueError(invalid)
            parameters = {"sessionId": sid, "modeId": wanted}
            result = connection.call(
                "session/set_mode", parameters, connection.reject, on_stdin=on_stdin
            )
            current = obj(result.get("modes")).get("currentModeId", result.get("currentModeId"))
            if current is not None and current != wanted:
                raise ValueError(invalid)
            session["modes"] = {**obj(session.get("modes")), "currentModeId": wanted}
            return
        changed = connection.call(
            "session/set_config_option",
            {"sessionId": sid, "configId": entry.get("id", key), "value": wanted},
            connection.reject,
            on_stdin=on_stdin,
        )
    except RpcError as exc:
        if exc.code != -32602:
            raise
        raise ValueError(invalid) from exc
    if not _selected(changed, key, wanted):
        raise ValueError(invalid)
    for field in ("configOptions", "models", "modes"):
        if field in changed:
            session[field] = changed[field]


def configure(
    connection: Connection,
    sid: str,
    session: Message,
    turn: Message,
    *,
    on_stdin: Callable[[Message], bool] | None = None,
) -> None:
    for key, field in (("model", "model"), ("effort", "thought_level"), ("mode", "mode")):
        if isinstance(value := turn.get(key), str):
            _set_config(connection, sid, session, field, value, on_stdin=on_stdin)
