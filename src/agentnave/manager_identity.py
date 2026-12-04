"""Actionable diagnostics for a boss identity that cannot name its native model."""

from agentnave.group import Entry
from agentnave.host import Host
from agentnave.store import EntryRecord, TaskRecord

# Where each host's shell exposes the chat's native session ID.
_SESSION_ID_SHELL_ENV = {
    "claude": "CLAUDE_CODE_SESSION_ID",
    "codex": "CODEX_THREAD_ID",
    "antigravity": "ANTIGRAVITY_CONVERSATION_ID",
    "codebuddy": "CODEBUDDY_SESSION_ID",
    "workbuddy": "CODEBUDDY_SESSION_ID",
    "grok": "GROK_SESSION_ID",
    "pi": "PI_SESSION_ID",
    "deepseek": "DSH_SESSION_ID",
    "hermes": "HERMES_SESSION_ID",
}


def session_id_description(host: Host) -> str:
    """The manager_session_id field description, for hosts that do not show MCP instructions."""
    variable = _SESSION_ID_SHELL_ENV.get(host.name or "")
    return f"Boss chat ID: this chat's {variable or 'native session ID'}."


def session_id_instructions(host: Host) -> str:
    """Tell the boss which native ID to cache for this chat."""
    variable = _SESSION_ID_SHELL_ENV.get(host.name or "")
    origin = f"the shell's {variable}" if variable else "the host's native session ID"
    timing = (
        "At the start of each chat, in the same turn as your first AgentNave tool_search,"
        if host.name == "codex"
        else "At the start of each chat,"
    )
    return f"{timing} read {origin} once and reuse it as manager_session_id."


def session_id_hint(host: Host) -> str:
    variable = _SESSION_ID_SHELL_ENV.get(host.name or "")
    if variable is not None:
        return (
            f"Read {variable} in this chat's shell (PowerShell: $env:{variable}; "
            f"POSIX: printenv {variable}) and pass that exact value. "
            "Do not generate a replacement UUID or use a subagent session_id. "
            "Only generate a UUID if the host exposes no native chat ID; a failed shell "
            "command does not establish that the ID is unavailable. "
        )
    known = ", ".join(sorted(set(_SESSION_ID_SHELL_ENV.values())))
    return (
        "Read this chat's native session ID from the host context or shell first "
        f"(hosts expose one of: {known}); "
        "only if the host exposes none, generate one UUID once and reuse it for this chat. "
    )


def model_warnings(
    host: Host,
    message: Entry | EntryRecord | TaskRecord,
    chat: str | None = None,
    warned: set[str] | None = None,
) -> list[str]:
    """Say once per boss chat that its model is unknown; repeating it on every reply is noise.

    `warned` is the server's record of chats already told; without it every call warns.
    """
    if message.manager_reported_model or message.manager_model:
        return []
    if chat is not None and warned is not None:
        if chat in warned:
            return []
        warned.add(chat)
    variable = _SESSION_ID_SHELL_ENV.get(host.name or "")
    hint = (
        f"read {variable} in the shell"
        if variable is not None
        else "read this chat's native session ID"
    )
    return [
        f"Boss model unknown: {hint} and pass it as manager_session_id, or pass "
        "manager_model. Do not repeat this call; wait for work already started."
    ]
