"""Generic ACP initialization, session opening, and configuration.

ACP handshake and option selection adapted from T3 Code (MIT, LICENSE-t3code.txt).
"""

from __future__ import annotations

import re
from collections.abc import Callable

from agentnave import __version__
from agentnave.acp_core.connection import (
    Connection,
    Message,
    RpcError,
    obj,
    objects,
)

TURN_OPTIONS = ("model", "effort", "mode")
_DEFAULT_CAPABILITIES: Message = {
    "fs": {"readTextFile": False, "writeTextFile": False},
    "terminal": False,
    "elicitation": {"form": {}},
}


def initialize(
    connection: Connection,
    *,
    client_name: str = "agentnave",
    client_version: str = __version__,
    capabilities: Message | None = None,
    validate_agent_info: Callable[[Message], None] | None = None,
    on_stdin: Callable[[Message], bool] | None = None,
    label: str = "ACP",
) -> Message:
    initialized = connection.call(
        "initialize",
        {
            "protocolVersion": 1,
            "clientInfo": {"name": client_name, "version": client_version},
            "clientCapabilities": dict(
                _DEFAULT_CAPABILITIES if capabilities is None else capabilities
            ),
        },
        connection.reject,
        on_stdin=on_stdin,
    )
    negotiated = initialized.get("protocolVersion")
    if type(negotiated) is not int or negotiated != 1:
        raise ValueError(f"{label} did not negotiate ACP protocol version 1")
    if validate_agent_info is not None:
        validate_agent_info(initialized)
    return initialized


def open_session(
    connection: Connection,
    cwd: str,
    session_id: str | None = None,
    *,
    mcp_servers: list[Message] | None = None,
    resume_method: str = "session/load",
    validate_agent_info: Callable[[Message], None] | None = None,
    map_rpc_error: Callable[[RpcError], Exception | None] | None = None,
    capabilities: Message | None = None,
    on_stdin: Callable[[Message], bool] | None = None,
    label: str = "ACP",
) -> tuple[str, Message]:
    initialize(
        connection,
        capabilities=capabilities,
        validate_agent_info=validate_agent_info,
        on_stdin=on_stdin,
        label=label,
    )
    params: Message = {"cwd": cwd, "mcpServers": list(mcp_servers) if mcp_servers else []}
    try:
        if session_id is None:
            session = connection.call("session/new", params, connection.reject, on_stdin=on_stdin)
            session_id = session.get("sessionId")
        else:
            session = connection.call(
                resume_method,
                {**params, "sessionId": session_id},
                connection.reject,
                on_stdin=on_stdin,
                allow_null=resume_method == "session/load",
            )
    except RpcError as exc:
        if map_rpc_error is not None:
            mapped = map_rpc_error(exc)
            if mapped is not None:
                raise mapped from exc
        raise
    if not isinstance(session_id, str) or not re.fullmatch(r"[\w-]{1,128}", session_id, re.ASCII):
        raise ValueError(f"{label} returned no valid native session ID")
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


def current_model_effort(
    session: Message, *, combine_effort_suffix: bool = False
) -> tuple[str | None, str | None]:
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
        if combine_effort_suffix:
            if not isinstance(native, str) or native != family:
                return full, effort
            return family, None
        return family, effort
    return family, None


def current_model(session: Message, *, combine_effort_suffix: bool = False) -> str | None:
    return current_model_effort(session, combine_effort_suffix=combine_effort_suffix)[0]


def _available(session: Message, key: str) -> list[str]:
    if key == "mode" and not _config(session, key):
        return [
            str(item["id"])
            for item in objects(obj(session.get("modes")).get("availableModes"))
            if "id" in item
        ]
    values = [
        str(item["value"])
        for item in objects(_config(session, key).get("options"))
        if item.get("value") not in (None, "")
    ]
    if key != "model":
        return values
    # agy can list effort-specific IDs in models and family IDs in configOptions.
    options = objects(obj(session.get("models")).get("availableModels"))
    slugs = [slug for item in options if isinstance(slug := item.get("modelId"), str) and slug]
    return list(dict.fromkeys([*slugs, *values]))


def _model_error(label: str, wanted: str, available: list[str], detail: str) -> ValueError:
    if available and wanted not in available:
        return ValueError(
            f"{label} model {wanted!r} is unavailable. Available: {', '.join(available)}"
        )
    if not available:
        return ValueError(
            f"{label} session initialization returned no available model list. "
            f"Cannot confirm requested model {wanted!r}. {detail}. "
            "This does not mean the model was removed. Retry or check CLI startup and sign-in."
        )
    return ValueError(f"{label}: ACP did not confirm setting model {wanted!r}. {detail}")


def _selected(
    session: Message, key: str, wanted: str, *, combine_effort_suffix: bool = False
) -> bool:
    if key == "model":
        return wanted in (
            current_model(session, combine_effort_suffix=combine_effort_suffix),
            _value(session, "model"),
        )
    return _value(session, key) == wanted


def _set_config(
    connection: Connection,
    sid: str,
    session: Message,
    key: str,
    wanted: str,
    *,
    on_stdin: Callable[[Message], bool] | None = None,
    label: str = "ACP",
    unavailable_hint: str = "not reported",
    combine_effort_suffix: bool = False,
) -> None:
    entry = _config(session, key)
    if key != "model" and _selected(
        session, key, wanted, combine_effort_suffix=combine_effort_suffix
    ):
        return
    available = _available(session, key)
    invalid = f"{label} {key} {wanted!r} is unavailable. Available: {', '.join(available) or unavailable_hint}"
    try:
        if key == "mode" and not entry:
            if available and wanted not in available:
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
        if key == "model":
            raise _model_error(
                label, wanted, available, f"ACP rejected the setting (-32602): {exc.detail}"
            ) from exc
        raise ValueError(invalid) from exc
    if not _selected(changed, key, wanted, combine_effort_suffix=combine_effort_suffix):
        if key == "model":
            selected = current_model(changed, combine_effort_suffix=combine_effort_suffix)
            raise _model_error(
                label,
                wanted,
                list(dict.fromkeys([*_available(changed, key), *available])),
                f"Current model: {selected or 'not reported'}",
            )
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
    label: str = "ACP",
    unavailable_hint: str = "not reported",
    combine_effort_suffix: bool = False,
) -> None:
    for key, field in (("model", "model"), ("effort", "thought_level"), ("mode", "mode")):
        if isinstance(value := turn.get(key), str):
            _set_config(
                connection,
                sid,
                session,
                field,
                value,
                on_stdin=on_stdin,
                label=label,
                unavailable_hint=unavailable_hint,
                combine_effort_suffix=combine_effort_suffix,
            )
