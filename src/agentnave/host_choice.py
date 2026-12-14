"""Read the App's private-task policy for the calling host."""

from collections.abc import Callable
from typing import Literal

from agentnave.adapters import get_adapter
from agentnave.host import Host

_CLAUDE_FAMILY_ALIASES = ("opus", "sonnet", "haiku", "fable")

type NativeSeatSpec = tuple[dict[str, object] | None, str, str | None]


def _claude_exact_family_alias(model: str) -> str | None:
    normalized = model.strip().lower()
    if normalized.endswith("[1m]"):
        normalized = normalized[:-4]
    return normalized if normalized in _CLAUDE_FAMILY_ALIASES else None


def _claude_family_alias(model: str) -> str | None:
    return next((alias for alias in _CLAUDE_FAMILY_ALIASES if alias in model.lower()), None)


def _claude_native_seat_spec(model: str | None, effort: str | None) -> NativeSeatSpec:
    effort_note = f", effort={effort}" if effort else "; omit effort"
    normalized = model.strip().lower() if model else ""
    if not normalized:
        args: dict[str, object] = {"effort": effort} if effort else {}
        return (
            {"tool": "Agent", "args": args},
            "Dispatch it with Claude Code's Agent tool (check live schema; family aliases: "
            f"opus, sonnet, haiku, fable){effort_note}. If the alias is rejected, treat this "
            "seat as unavailable.",
            None,
        )
    exact_alias = _claude_exact_family_alias(normalized)
    if exact_alias is not None:
        args = {"model": exact_alias, **({"effort": effort} if effort else {})}
        return (
            {"tool": "Agent", "args": args},
            f"Dispatch it with Claude Code's Agent tool (check live schema) using model={exact_alias}"
            f"{effort_note}. If the alias is rejected, treat this seat as unavailable.",
            None,
        )
    if "[1m]" in normalized:
        return (
            None,
            "Claude Code's Agent tool only accepts family aliases (opus, sonnet, haiku, fable), "
            f"which may point to another version than '{model}': treat this seat as unavailable "
            "(do not drop [1m] or auto-substitute) and follow fallback rules.",
            f"Claude Code's Agent tool only accepts family aliases and cannot pass '{model}'",
        )
    alias = _claude_family_alias(normalized)
    if alias is None:
        return (
            None,
            "Claude Code's Agent tool only accepts family aliases (opus, sonnet, haiku, fable); "
            f"'{model}' cannot be mapped to a family alias, so unless the live schema accepts "
            f"'{model}' directly{effort_note}, treat this seat as unavailable and follow fallback rules.",
            None,
        )
    mapping = f"model={alias} (mapped from {model}; saving this seat authorizes the family alias)"
    args = {"model": alias, **({"effort": effort} if effort else {})}
    return (
        {"tool": "Agent", "args": args},
        f"Dispatch it with Claude Code's Agent tool (check live schema) using {mapping}"
        f"{effort_note}. If the alias is rejected, treat this seat as unavailable.",
        None,
    )


def _codex_native_seat_spec(model: str | None, effort: str | None) -> NativeSeatSpec:
    args_text = f"model={model}" if model else "the seat's model"
    args: dict[str, object] = {}
    if model:
        args["model"] = model
    if effort:
        args["reasoning_effort"] = effort
        args_text += f", reasoning_effort={effort}"
        effort_rule = ""
    else:
        effort_rule = "; omit reasoning_effort (do not invent one)"
    return (
        {"tool": "spawn_agent", "args": args},
        f"Dispatch it with Codex's spawn_agent tool (check live schema) passing {args_text}"
        f"{effort_rule}. If the model or reasoning_effort is unsupported, treat this seat as "
        "unavailable and follow fallback rules instead of using the host default.",
        None,
    )


def _antigravity_native_seat_spec(model: str | None, effort: str | None) -> NativeSeatSpec:
    if effort:
        return (
            None,
            "Antigravity's invoke_subagent only accepts model=inherit/flash_lite/flash/pro "
            f"without reasoning effort, so seat effort={effort} cannot be passed (do not map to "
            "flash/pro). Treat this seat as unavailable, follow fallback rules, and tell the "
            "user they can switch this host's same-CLI setting to launch via AgentNave in the App.",
            f"Antigravity's invoke_subagent cannot pass seat effort={effort}",
        )
    model_label = model or "the seat's model"
    dispatch: dict[str, object] = {"tool": "invoke_subagent", "args": {"model": "inherit"}}
    if model:
        dispatch["only_if_current_model"] = model
    return (
        dispatch,
        "Antigravity's invoke_subagent only accepts model=inherit/flash_lite/flash/pro without "
        f'model IDs or effort: pass model="inherit" ONLY if {model_label} is your exact current '
        f"model; otherwise treat this seat as unavailable (do not map {model_label} to "
        "flash/pro), follow fallback rules, and tell the user they can switch this host's "
        "same-CLI setting to launch via AgentNave in the App.",
        None,
    )


def _default_native_seat_spec(model: str | None, effort: str | None) -> NativeSeatSpec:
    settings = ", ".join(
        f"{name} {value}" for name, value in (("model", model), ("effort", effort)) if value
    )
    return (
        None,
        "Dispatch it with the host's built-in subagent"
        + (f" using {settings}." if settings else "."),
        None,
    )


_NATIVE_SEAT_SPEC: dict[str, Callable[[str | None, str | None], NativeSeatSpec]] = {
    "claude": _claude_native_seat_spec,
    "codex": _codex_native_seat_spec,
    "antigravity": _antigravity_native_seat_spec,
}


def native_seat_dispatch(host: Host, model: str | None, effort: str | None) -> NativeSeatSpec:
    """Return (structured dispatch params | None, guidance text, unmappable reason | None)."""
    builder = _NATIVE_SEAT_SPEC.get(host.name or "", _default_native_seat_spec)
    return builder(model, effort)


def native_seat_guidance(host: Host, model: str | None, effort: str | None) -> str:
    """Return built-in subagent invocation and model-mapping guidance for the boss host."""
    return native_seat_dispatch(host, model, effort)[1]


def default_host_cli_mode(host: Host) -> Literal["subagent", "launch"]:
    if not host.provider:
        return "subagent"
    return get_adapter(host.provider).default_host_cli_mode


def host_cli_mode(host: Host) -> Literal["subagent", "launch", "skip"]:
    from agentnave.members import (
        MemberFileError,
        _read_app_file,  # pyright: ignore[reportPrivateUsage]
    )
    from agentnave.orchestration_roles import OrchestrationFile

    default = default_host_cli_mode(host)
    try:
        roles = _read_app_file("orchestration.json", OrchestrationFile, MemberFileError)
    except MemberFileError:
        return "subagent"
    return roles.host_cli_mode(host) if roles is not None else default
