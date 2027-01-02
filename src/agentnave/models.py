"""Stable request and result contracts: one provider invocation, and the round orders."""

from __future__ import annotations

import math
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Literal

# What an account id looks like; the App creates them and never reuses one (see accounts.py).
ACCOUNT_ID = r"^[a-z0-9][a-z0-9-]{0,31}$"
# The App's name for the default account, so no named account may take it. Pydantic's regex
# engine has no look-ahead, so it is refused beside the pattern rather than in it.
RESERVED_ACCOUNT_ID = "default"

type HostName = Literal[
    "codex",
    "claude",
    "codebuddy",
    "workbuddy",
    "grok",
    "antigravity",
    "pi",
    "deepseek",
    "hermes",
    "opencode",
    "zcode",
]
# Hosts no longer connected or detected; saved history may still name them.
# CLIs the service no longer runs (ADR-0119); history keeps their name, App files drop them.
RETIRED_PROVIDERS = frozenset({"devin"})


def retired_provider_error(provider: str) -> ValueError:
    return ValueError(
        f"CLI '{provider}' is no longer supported: its saved threads stay readable but cannot be "
        "resumed. Start a new thread with another CLI and hand the work over."
    )


type RetiredHostName = Literal["gemini", "devin"]
type HostSource = Literal["env", "parent", "unknown"]


@dataclass(frozen=True)
class Host:
    name: HostName | None = None
    source: HostSource = "unknown"
    app_id: str | None = None

    @property
    def provider(self) -> str | None:
        if self.name == "workbuddy":
            return "codebuddy"
        if self.name == "hermes":
            return None
        return self.name


type ProviderOption = bool | int | float | str
type RoundOrder = Literal["parallel", "serial"]


# Error code of a run the service stopped because its host closed or the service itself was
# shutting down, unlike "cancelled", which someone asked for. The status is CANCELLED for both.
HOST_CLOSED = "host_closed"


class InvocationStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


class InvocationPhase(StrEnum):
    PREPARING = "preparing"
    RUNNING = "running"
    STOPPING = "stopping"


def validate_invocation_inputs(
    provider: str,
    prompt: str,
    cwd: Path,
    session_id: str | None = None,
    *,
    require_cwd_dir: bool = True,
) -> tuple[str, Path]:
    """Validate invocation inputs; callers that rebuild missing worktrees defer require_cwd_dir."""
    normalized_provider = provider.strip().lower()
    if not cwd.is_absolute():
        raise ValueError("cwd must be an absolute path")
    try:
        resolved_cwd = cwd.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"cwd cannot be resolved: {cwd} ({exc})") from exc
    if not normalized_provider:
        raise ValueError("provider must not be empty")
    if not prompt.strip():
        raise ValueError("prompt must not be empty")
    if require_cwd_dir and not resolved_cwd.is_dir():
        raise ValueError(f"cwd is not a directory: {resolved_cwd}")
    if session_id is not None and not session_id.strip():
        raise ValueError("session_id must not be empty")
    if session_id is not None and (
        session_id.startswith("-")
        or any(ord(character) < 32 or ord(character) == 127 for character in session_id)
    ):
        raise ValueError("session_id contains unsafe characters")
    return normalized_provider, resolved_cwd


@dataclass(frozen=True, slots=True)
class BotMcpBridgeSpec:
    """Per-task local stdio MCP bridge descriptor (ADR-0162); carries no secrets."""

    bot_id: str
    data_dir: Path
    fingerprint: str
    server_name: str = "agentnave-lib"

    def bridge_command(self) -> tuple[str, tuple[str, ...]]:
        """Executable and arguments for launching the per-task local stdio MCP bridge."""
        return (
            sys.executable,
            (
                "-I",
                "-m",
                "agentnave.mcp_bridge",
                "--data-dir",
                str(self.data_dir),
                "--bot",
                self.bot_id,
            ),
        )


@dataclass(frozen=True, slots=True)
class InvocationRequest:
    provider: str
    prompt: str
    cwd: Path
    session_id: str | None = None
    provider_options: Mapping[str, ProviderOption] = field(default_factory=lambda: {})
    read_only: bool = False  # Instruction + Git warnings. No native permission change.
    extra_instructions: str | None = None  # Appended after the shared instructions.
    # A registered named account of the provider; None runs the default account (ADR-0108).
    account: str | None = None
    bot_context: str | None = None
    # A turn the user started in a Bot room; every other run is a task handed out (ADR-0152).
    user_direct: bool = False
    meeting: bool = False  # A meeting seat turn; excludes task-only instructions.
    dispatch_role: str | None = None  # Identity change invalidates ordinary dispatch notes.
    swarm_role: Literal["worker", "sub_boss"] | None = (
        None  # Task-scoped swarm authority (ADR-0160).
    )
    worker_channel: str | None = None  # Current turn only, never inherited by a queued turn.
    context_data: str = ""  # Labelled forwarding data, separate from the brief.
    mcp_bridge: BotMcpBridgeSpec | None = None  # Per-task local stdio MCP bridge (ADR-0162).
    # What the adapter's launch_probe() returned for this one launch; None: prepare asks itself.
    launch_probe: object = None

    def __post_init__(self) -> None:
        provider, cwd = validate_invocation_inputs(
            self.provider, self.prompt, self.cwd, self.session_id
        )
        if self.account is not None and not re.fullmatch(ACCOUNT_ID, self.account):
            raise ValueError("account must be an account id")
        object.__setattr__(self, "provider", provider)
        object.__setattr__(self, "cwd", cwd)
        object.__setattr__(self, "provider_options", MappingProxyType(dict(self.provider_options)))


@dataclass(frozen=True, slots=True)
class InvocationError:
    code: str
    message: str
    details: str | None = None


@dataclass(frozen=True, slots=True)
class ProviderActivity:
    """One observed provider event, not an inferred view of all active work."""

    kind: str
    event_type: str
    state: str | None = None
    tool_name: str | None = None
    message: str | None = None
    tool_call_id: str | None = None
    message_delta: bool = False
    blocking_error: str | None = None
    public_output: str | None = None


@dataclass(frozen=True, slots=True)
class InvocationSnapshot:
    phase: InvocationPhase
    elapsed_ms: int
    last_event_age_ms: int | None
    last_activity: ProviderActivity | None = None
    last_activity_age_ms: int | None = None


@dataclass(frozen=True, slots=True)
class InvocationListing:
    """Metadata of one retained invocation; never its prompt or output."""

    invocation_id: str
    provider: str
    cwd: Path
    elapsed_ms: int
    events_seen: bool
    phase: InvocationPhase | None = None
    status: InvocationStatus | None = None
    session_id: str | None = None
    result_read: bool = False
    error: InvocationError | None = None
    read_only: bool = False


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Observed token usage and cost reported by a provider CLI; omitted when all fields are None.

    Values follow each provider's native reporting semantics without cross-provider conversion
    (e.g., Codex `input_tokens` includes cached tokens; Claude `input_tokens` excludes cache reads).
    """

    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    reasoning_output_tokens: int | None = None
    total_tokens: int | None = None
    cost_usd: float | None = None

    def to_dict(self) -> dict[str, int | float]:
        data: dict[str, int | float] = {}
        if self.input_tokens is not None:
            data["input_tokens"] = self.input_tokens
        if self.output_tokens is not None:
            data["output_tokens"] = self.output_tokens
        if self.cached_input_tokens is not None:
            data["cached_input_tokens"] = self.cached_input_tokens
        if self.reasoning_output_tokens is not None:
            data["reasoning_output_tokens"] = self.reasoning_output_tokens
        if self.total_tokens is not None:
            data["total_tokens"] = self.total_tokens
        if self.cost_usd is not None:
            data["cost_usd"] = self.cost_usd
        return data


def _non_negative_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _non_negative_float(value: object) -> float | None:
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    ):
        return float(value)
    return None


def token_usage(
    *,
    input_tokens: object = None,
    output_tokens: object = None,
    cached_input_tokens: object = None,
    reasoning_output_tokens: object = None,
    total_tokens: object = None,
    cost_usd: object = None,
) -> TokenUsage | None:
    """Build a TokenUsage from observed provider fields, returning None when nothing valid exists."""
    usage = TokenUsage(
        input_tokens=_non_negative_int(input_tokens),
        output_tokens=_non_negative_int(output_tokens),
        cached_input_tokens=_non_negative_int(cached_input_tokens),
        reasoning_output_tokens=_non_negative_int(reasoning_output_tokens),
        total_tokens=_non_negative_int(total_tokens),
        cost_usd=_non_negative_float(cost_usd),
    )
    return usage if usage.to_dict() else None


@dataclass(frozen=True, slots=True)
class InvocationResult:
    status: InvocationStatus
    provider: str
    output: str
    session_id: str | None
    duration_ms: int
    error: InvocationError | None = None
    reported_model: str | None = None
    # Problems in a run the CLI still reported as finished, such as denied tool calls.
    warnings: tuple[str, ...] = ()
    capture_incomplete: bool = False
    progress_heads: tuple[str, ...] = ()
    never_started: bool = False  # The provider process certainly never ran.
    usage: TokenUsage | None = None
