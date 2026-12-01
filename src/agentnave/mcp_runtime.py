"""Agent-only STDIO MCP server for local CLI subagents."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import time
from collections import Counter
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal, cast, get_args

from mcp.server import MCPServer
from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, InputRequiredResult, TextContent
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from agentnave import __version__, provider_health
from agentnave.adapters import get_adapter
from agentnave.conversations import (
    CommittedEntry,
    Conversations,
    ForwardError,
)
from agentnave.core import InvocationManager, InvocationUpdate, WorkerAskNotice
from agentnave.decision_seats import custom_seats
from agentnave.group import Round
from agentnave.host import detect_host, host_session_id
from agentnave.inbox_events import InboxTracker, collect_inbox_state
from agentnave.inbox_snapshot import InboxSnapshot
from agentnave.isolated import ChangeSummary
from agentnave.manager_identity import SESSION_ID_DESCRIPTIONS, session_id_hint
from agentnave.mcp_payloads import (
    ActivityPayload,
    CommittedEntryPayload,
    InvocationPayload,
    RoundPayload,
    SeatRunPayload,
    TaskIsolationSummaryPayload,
    UnreceivedPayload,
)
from agentnave.mcp_projection import without_empty_fields
from agentnave.mcp_wait_tasks import WaitTasksExtension, WaitTaskStore, wait_tasks_active
from agentnave.members import (
    AdapterOptionsError,
    CapacityError,
    MemberFileError,
    PermissionFileError,
    ProviderExcludedError,
    ProviderName,
    SettingsFileError,
    data_root,
    medium_role_groups,
    orchestration_decision,
    orchestration_mode,
    role_seat,
    visible_role_groups,
)
from agentnave.models import (
    ACCOUNT_ID,
    RETIRED_PROVIDERS,
    Host,
    InvocationError,
    InvocationRequest,
    InvocationResult,
    ProviderOption,
)
from agentnave.naming import MemberIdentity
from agentnave.native_prompts import NativePrompt
from agentnave.orchestration_roles import (
    AUTO_SEAT,
    IMAGE_KIND,
    MeetingSeatChoice,
    role_catalog,
    seat_role,
)
from agentnave.retention import Retention
from agentnave.store import Review
from agentnave.t3 import (
    T3_CHILD_REFUSED_TOOLS,
    T3_INACTIVE_CHILD_NOTE,
    T3Mode,
    current_t3_mode,
    t3_child_refusal,
)
from agentnave.t3_mcp import (
    T3_HIDDEN_DISPATCH_TOOLS,
    T3_LIST_MEMBERS_TOOL,
    T3_MAIN_SKILL,
    T3_RECOMMEND_SEAT_TOOL,
    run_t3_tool,
    t3_dispatch_refusal,
    t3_main_instructions,
    t3_state_for_host,
    t3_tool_definition,
)
from agentnave.t3_seats import T3OrchestrationMode
from agentnave.t3_seats import t3_active_mode as _t3_active_mode
from agentnave.transport.packer import Snapshots
from agentnave.wait_guidance import (
    BLOCKING_WAIT_AGAIN,
    CLAUDE_LONG_WAIT_AGAIN,
    CLAUDE_LONG_WAIT_NEXT,
    CLAUDE_SHORT_WAIT_AGAIN,
    CLAUDE_SHORT_WAIT_NEXT,
    CODEX_WAIT_AGAIN,
    CODEX_WAIT_NEXT,
    LONG_WAIT_SECONDS,
    LONG_WAIT_SENTENCE,
    TASK_ALREADY_WAITING,
    WAIT_AGAIN,
    WAIT_NEXT,
    WAIT_SECONDS,
    build_wait_guidance,
    claude_background_disabled,
    long_wait_enabled_for_host,
    watch_host_cli_supported,
)

type ManagerModel = Annotated[
    str | None,
    Field(
        min_length=1,
        max_length=200,
        description=(
            "Boss model override; normally omit; pass a trusted host-stated model only on "
            "unavailable-model warnings, never CLI defaults or a subagent model (metadata only; "
            "do not redispatch)."
        ),
    ),
]

TITLE_WIDTH = 48
_TITLE_WIDE_RANGES = cast(
    list[list[int]], json.loads(Path(__file__).with_name("title-width.json").read_text())
)


def _short_title(title: str | None) -> str | None:
    """Keep titles to one short line: wide (CJK) characters take two columns, others one."""
    if title is None:
        return None
    width = sum(
        2 if any(low <= ord(c) <= high for low, high in _TITLE_WIDE_RANGES) else 1 for c in title
    )
    if width > TITLE_WIDTH:
        raise ValueError(
            f"title is {width} columns wide; keep it within {TITLE_WIDTH} "
            "(about 24 CJK characters or 48 Latin letters)"
        )
    return title


HOST = detect_host()

type ManagerSessionId = Annotated[
    str | None,
    Field(
        min_length=1,
        max_length=200,
        description=SESSION_ID_DESCRIPTIONS.get(
            HOST.name or "", "Boss chat ID from host context; see MCP instructions."
        ),
    ),
]


def _read_excluded_providers() -> frozenset[str]:
    excluded = frozenset(
        name.strip().lower()
        for name in os.environ.get("AGENTNAVE_EXCLUDED_PROVIDERS", "").split(",")
        if name.strip()
    )
    # A retired CLI left in an old entry excludes nothing and is no mistake (ADR-0119).
    excluded -= RETIRED_PROVIDERS
    unknown = excluded.difference(get_args(ProviderName.__value__))
    if unknown:
        raise ValueError("Unknown AGENTNAVE_EXCLUDED_PROVIDERS: " + ", ".join(sorted(unknown)))
    host_provider = HOST.provider
    return excluded if host_provider is None else excluded | {host_provider}


INBOX_WAIT_SLICE_SECONDS = 2.0


def long_wait_enabled() -> bool:
    """1500s waits only where Claude Code backgrounds long calls: its terminal session
    with background tasks enabled (ADR-0082, ADR-0114).
    """
    return long_wait_enabled_for_host(HOST)


def t3_active_mode() -> T3OrchestrationMode | None:
    """Active T3 orchestration mode for this connection, or None."""
    return _t3_active_mode(HOST)


def wait_guidance(
    *,
    again: bool = False,
    ctx: Context[Runtime] | None = None,
    boss_key: str | None = None,
) -> str:
    started_at = (
        ctx.request_context.lifespan_context.inbox_snapshot.started_at if ctx is not None else 0.0
    )
    return build_wait_guidance(
        HOST,
        root=data_root(),
        pid=os.getpid(),
        started_at=started_at,
        boss_key=boss_key,
        again=again,
        watch_supported=watch_host_cli_supported,
        # The command's quoting is only known to survive POSIX shells (ADR-0121).
        t3_main=current_t3_mode(HOST) == "main" and sys.platform != "win32",
        tasks=wait_tasks_active(),
    )


def already_waiting_next() -> str:
    """next for a wait refused because an earlier blocking inbox wait holds the inbox."""
    return TASK_ALREADY_WAITING if wait_tasks_active() else ALREADY_WAITING


ALREADY_WAITING = (
    "An earlier blocking inbox wait for this chat is still running (in the background or an "
    "earlier exec cell) and returns its results to that call: collect them there and do not "
    "start another blocking wait. To check progress or collect ready results without blocking, "
    "call wait(wait_seconds=0); if that call was abandoned, read results it already took with "
    "read_conversation."
)
# A seat the host's own CLI owns starts nothing, so a dispatch receipt must not send the boss to wait.
NATIVE_SEAT_NEXT = (
    "Nothing was started, so there is nothing to wait for: run this seat with the host's "
    "built-in subagent."
)
_CLAUDE_FAMILY_ALIASES = ("opus", "sonnet", "haiku", "fable")


def _claude_exact_family_alias(model: str) -> str | None:
    normalized = model.strip().lower()
    if normalized.endswith("[1m]"):
        normalized = normalized[:-4]
    return normalized if normalized in _CLAUDE_FAMILY_ALIASES else None


def _claude_family_alias(model: str) -> str | None:
    return next((alias for alias in _CLAUDE_FAMILY_ALIASES if alias in model.lower()), None)


def _claude_native_seat_guidance(model: str | None, effort: str | None) -> str:
    effort_note = f", effort={effort}" if effort else "; omit effort"
    normalized = model.strip().lower() if model else ""
    if not normalized:
        return (
            "Dispatch it with Claude Code's Agent tool (check live schema; family aliases: "
            f"opus, sonnet, haiku, fable){effort_note}. If the alias is rejected, treat this "
            "seat as unavailable."
        )
    exact_alias = _claude_exact_family_alias(normalized)
    if exact_alias is not None:
        return (
            f"Dispatch it with Claude Code's Agent tool (check live schema) using model={exact_alias}"
            f"{effort_note}. If the alias is rejected, treat this seat as unavailable."
        )
    if "[1m]" in normalized:
        return (
            "Claude Code's Agent tool only accepts family aliases (opus, sonnet, haiku, fable), "
            f"which may point to another version than '{model}': treat this seat as unavailable "
            "(do not drop [1m] or auto-substitute) and follow fallback rules."
        )
    alias = _claude_family_alias(normalized)
    if alias is None:
        return (
            "Claude Code's Agent tool only accepts family aliases (opus, sonnet, haiku, fable); "
            f"'{model}' cannot be mapped to a family alias, so unless the live schema accepts "
            f"'{model}' directly{effort_note}, treat this seat as unavailable and follow fallback rules."
        )
    mapping = f"model={alias} (mapped from {model}; saving this seat authorizes the family alias)"
    return (
        f"Dispatch it with Claude Code's Agent tool (check live schema) using {mapping}"
        f"{effort_note}. If the alias is rejected, treat this seat as unavailable."
    )


def _codex_native_seat_guidance(model: str | None, effort: str | None) -> str:
    args = f"model={model}" if model else "the seat's model"
    if effort:
        args += f", reasoning_effort={effort}"
        effort_rule = ""
    else:
        effort_rule = "; omit reasoning_effort (do not invent one)"
    return (
        f"Dispatch it with Codex's spawn_agent tool (check live schema) passing {args}"
        f"{effort_rule}. If the model or reasoning_effort is unsupported, treat this seat as "
        "unavailable and follow fallback rules instead of using the host default."
    )


def _antigravity_native_seat_guidance(model: str | None, effort: str | None) -> str:
    if effort:
        return (
            "Antigravity's invoke_subagent only accepts model=inherit/flash_lite/flash/pro "
            f"without reasoning effort, so seat effort={effort} cannot be passed (do not map to "
            "flash/pro). Treat this seat as unavailable, follow fallback rules, and tell the "
            "user they can switch this host's same-CLI setting to launch via AgentNave in the App."
        )
    model_label = model or "the seat's model"
    return (
        "Antigravity's invoke_subagent only accepts model=inherit/flash_lite/flash/pro without "
        f'model IDs or effort: pass model="inherit" ONLY if {model_label} is your exact current '
        f"model; otherwise treat this seat as unavailable (do not map {model_label} to "
        "flash/pro), follow fallback rules, and tell the user they can switch this host's "
        "same-CLI setting to launch via AgentNave in the App."
    )


def _default_native_seat_guidance(model: str | None, effort: str | None) -> str:
    settings = ", ".join(
        f"{name} {value}" for name, value in (("model", model), ("effort", effort)) if value
    )
    return "Dispatch it with the host's built-in subagent" + (
        f" using {settings}." if settings else "."
    )


_NATIVE_SEAT_GUIDANCE: dict[str, Callable[[str | None, str | None], str]] = {
    "claude": _claude_native_seat_guidance,
    "codex": _codex_native_seat_guidance,
    "antigravity": _antigravity_native_seat_guidance,
}


def native_seat_guidance(host: Host, model: str | None, effort: str | None) -> str:
    """Return built-in subagent invocation and model-mapping guidance for the boss host."""
    builder = _NATIVE_SEAT_GUIDANCE.get(host.name or "", _default_native_seat_guidance)
    return builder(model, effort)


EXCLUDED_PROVIDERS = _read_excluded_providers()


def task_excluded_providers() -> frozenset[str]:
    """The host's own CLI follows the App's host_cli choice; an explicit exclusion of it is a
    leftover of the manual setup and does not override that choice (ADR-0096)."""
    from agentnave.host_choice import host_cli_mode

    if HOST.provider and host_cli_mode(HOST) == "launch":
        return EXCLUDED_PROVIDERS - {HOST.provider}
    return EXCLUDED_PROVIDERS


_STARTUP_EXCLUDED = task_excluded_providers()
PROVIDER_SELECTION = (
    "Providers permitted by this host configuration: "
    + (
        ", ".join(
            name for name in get_args(ProviderName.__value__) if name not in _STARTUP_EXCLUDED
        )
        or "none"
    )
    + ". Excluded providers: "
    + (", ".join(sorted(_STARTUP_EXCLUDED)) or "none")
    + ". Host defaults or App settings decide whether private tasks launch the host's own CLI; environment exclusions apply to other providers only. Meetings follow discussion member limits without host exclusions."
)
ACCESS = (
    "Declared read/write access shown in App (read adds a prompt note, not native permissions); "
    "seats supply defaults, explicit wins, never inherited on resume."
)
DISPATCH_WAIT = (
    f"true waits up to {WAIT_SECONDS}s like wait(ids=[this handle], wait_seconds={WAIT_SECONDS}) and returns it in wait; only for a single "
    "dispatch whose result this turn needs, not parallel dispatches."
)
PROVIDER_OPTIONS: dict[ProviderName, str] = {
    provider: get_adapter(provider).options_description
    for provider in get_args(ProviderName.__value__)
}


class GroupSeatSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
    provider: ProviderName
    account: str | None = Field(
        default=None,
        pattern=ACCOUNT_ID,
        description=(
            "Named account id of the CLI from list_members(accounts); only claude takes one; "
            "omitted is the default account. A seat keeps its account for the whole meeting."
        ),
    )
    fallbacks: list[MeetingSeatChoice] = Field(
        default_factory=list[MeetingSeatChoice],
        max_length=3,
        description=(
            "Ordered fallback CLI/account choices used only when opening this meeting if the "
            "primary choice is unavailable (disabled, uninstalled, cooling down, missing account "
            "or at its concurrency limit); ignored when provider_options sets model."
        ),
    )
    provider_options: dict[str, ProviderOption] = Field(
        default_factory=lambda: {},
        description=("CLI options; omitted keys use discussion member defaults."),
    )
    cwd: str | None = Field(
        default=None,
        description="Absolute directory for this seat; defaults to the group cwd.",
    )
    role: str | None = Field(
        default=None,
        description=(
            "Desk label: 1–40 trimmed characters, no controls/newlines; blank/omitted means none."
        ),
    )
    access: Literal["read", "write"] | None = Field(default=None, description=ACCESS)

    @model_validator(mode="after")
    def unique_choices(self) -> GroupSeatSpec:
        choices = [(self.provider, self.account), *(choice.key() for choice in self.fallbacks)]
        if len(choices) != len(set(choices)):
            raise ValueError(
                "meeting seat choices must have unique provider and account combinations"
            )
        return self


class Runtime:
    def __init__(self) -> None:
        self.transport_snapshots = Snapshots()
        self.manager = InvocationManager()
        self.conversations = Conversations(self.manager, data_root(), host=HOST)
        self.retention = Retention(data_root())
        self.active_inbox_waits: set[str | None] = set()
        self.active_waits: Counter[str | None] = Counter()
        self.cancelling: set[str] = set()
        self.inbox_snapshot = InboxSnapshot(data_root(), os.getpid())
        self.inbox_tracker = InboxTracker()
        self.wait_tasks = WaitTaskStore()
        self._inbox_scheduled: asyncio.Handle | None = None
        self._inbox_closed = False
        self.manager.on_inbox_change = self.schedule_inbox
        self.conversations.on_inbox_change = self.schedule_inbox
        self.refresh_inbox()

    def schedule_inbox(self) -> None:
        if self._inbox_closed or self._inbox_scheduled is not None:
            return
        self._inbox_scheduled = asyncio.get_running_loop().call_soon(self.refresh_inbox)

    def _waiting_workspaces(self) -> set[str | None]:
        return self.active_inbox_waits | {
            ws for ws, count in self.active_waits.items() if count > 0
        }

    def _publish_inbox(
        self,
        *,
        delivered_bosses: set[str] | None = None,
        delivered_review_keys: set[str] | None = None,
    ) -> None:
        if self._inbox_scheduled is not None:
            self._inbox_scheduled.cancel()
            self._inbox_scheduled = None
        if self._inbox_closed:
            return
        try:
            states = collect_inbox_state(
                self.conversations, self._waiting_workspaces(), self.cancelling
            )
            bosses = (
                self.inbox_tracker.mark_delivered(states, delivered_bosses, delivered_review_keys)
                if delivered_bosses
                else self.inbox_tracker.project(states)
            )
            self.inbox_snapshot.publish(bosses)
        except (OSError, ValueError, KeyError):
            logging.getLogger(__name__).warning("Could not publish inbox state", exc_info=True)

    def refresh_inbox(self) -> None:
        self._publish_inbox()
        self.wait_tasks.notify()

    def mark_inbox_delivered(
        self, bosses: set[str], delivered_review_keys: set[str] | None = None
    ) -> None:
        self._publish_inbox(delivered_bosses=bosses, delivered_review_keys=delivered_review_keys)

    def close_inbox(self) -> None:
        self._inbox_closed = True
        if self._inbox_scheduled is not None:
            self._inbox_scheduled.cancel()
        try:
            self.inbox_snapshot.close()
        except OSError:
            logging.getLogger(__name__).warning("Could not remove inbox state", exc_info=True)


def remove_spawn_requests(root: Path) -> None:
    """Remove the App terminal task requests this service wrote before ADR-0139."""
    directory = root / "spawn-requests"
    if directory.is_symlink():
        directory.unlink()
    elif directory.exists():
        shutil.rmtree(directory)


@asynccontextmanager
async def _lifespan(_server: MCPServer[Runtime]) -> AsyncGenerator[Runtime]:
    runtime = Runtime()
    try:
        await asyncio.to_thread(runtime.conversations.isolated.recover)
    except (OSError, ValueError):
        logging.getLogger(__name__).warning("Isolated directory recovery failed", exc_info=True)
    try:
        await asyncio.to_thread(remove_spawn_requests, data_root())
    except OSError:
        logging.getLogger(__name__).warning("Could not remove spawn-requests", exc_info=True)
    try:
        yield runtime
    finally:
        runtime.wait_tasks.close()
        runtime.close_inbox()
        try:
            await runtime.retention.close()
            await runtime.conversations.shutdown()
        finally:
            try:
                await runtime.manager.shutdown()
            finally:
                await runtime.conversations.close()


# The relay's idle probe: callable by name, never listed to agents.
_HIDDEN_TOOLS = frozenset({"list_invocations"})
# start_agent seat='auto' while the user's own seats are effective.
AUTO_SEAT_NOTE = (
    "seat='auto' (with access and cwd): the decision model picks one of your own seats from "
    "the prompt and the service starts it in this call. The prompt is sent to an external "
    "decision model, only its beginning and end when long: leave out secrets. access=read "
    "with isolation (an investigation that may turn into implementation in the same thread) "
    "is chosen among write seats and stays read-only."
)
AUTO_IMAGE_SEAT_NOTE = (
    "For image generation (kind=image seats in the catalog), also use seat='auto' and "
    "access='write', state image generation and style at the start of prompt, and specify "
    "the output path; do not substitute another seat if no image seat exists."
)
START_AGENTS_IMAGE_SEAT_NOTE = (
    "For image generation tasks (kind=image seats in the catalog), set access='write', "
    "state image generation and style at the start of prompt, and specify the output path; "
    "do not substitute another seat if no image seat exists."
)
# Published only while the user's own seat catalog is effective for this boss; called while
# off, they answer with the reason instead.
_CUSTOM_SEAT_TOOLS = frozenset({"recommend_seat", "start_agents"})
# Definitions that exist only for the custom catalog; the off-state schemas must not show them.
_CUSTOM_SEAT_DEFINITIONS = (
    "CustomSeatStatus",
    "CustomSeatDifficulty",
    "SeatRecommendationPayload",
    "SeatCandidatePayload",
)
# Tools that save history or mutate workspace resources under the boss chat.
_CHAT_TOOLS = frozenset(
    {
        "start_agent",
        "start_agents",
        "run_round",
        "isolated_dirs",
        "send_to_agent",
        "workspace_board",
    }
)


def _check_arguments(name: str, arguments: dict[str, Any], schema: dict[str, Any]) -> None:
    """Reject what the schema does not name instead of silently dropping it.

    Every problem is reported at once, so one retry is enough.
    """
    accepted = schema.get("properties", {})
    problems: list[str] = []
    unknown = sorted(set(arguments) - set(accepted))
    if unknown:
        hint = (
            " CLI settings such as model and effort go inside provider_options."
            if "provider_options" in accepted
            else ""
        )
        problems.append(
            f"Unknown argument(s) for {name}: {', '.join(unknown)}. "
            f"Accepted: {', '.join(accepted)}.{hint}"
        )
    needs_chat = name in _CHAT_TOOLS or (
        name == "wait" and arguments.get("ids") is None and arguments.get("cursor") is None
    )
    if (
        needs_chat
        and arguments.get("manager_session_id") is None
        and not (host_session_id(HOST) or "").strip()
    ):
        problems.append(f"{name} needs manager_session_id. " + session_id_hint(HOST))
    if problems:
        unchanged = (
            "Nothing was received."
            if name == "wait"
            else "Nothing was changed."
            if name == "isolated_dirs"
            else "Nothing was started."
        )
        raise ToolError(" ".join(problems) + f" {unchanged} Correct and retry.")


def _filter_role_schema(
    schema: Any,
    groups: frozenset[str],
    image_enabled: bool,
    custom_ids: list[str] | None = None,
    medium: frozenset[str] = frozenset(),
) -> None:
    """Publish only visible ordinary seats wherever the wire contract references them.

    custom_ids is the user's own catalog while it is effective: its seats join the seat enum.
    medium names the visible groups whose optional medium seat is bound.
    """
    if not isinstance(schema, dict):
        if isinstance(schema, list):
            for item in cast(list[Any], schema):
                _filter_role_schema(item, groups, image_enabled, custom_ids, medium)
        return
    schema = cast(dict[str, Any], schema)
    values: Any = schema.get("enum")
    if isinstance(values, list):
        filtered = [
            value
            for value in cast(list[Any], values)
            if not isinstance(value, str)
            or (
                (definition := seat_role(value)) is None
                or definition.group in groups
                and (not value.endswith("-medium") or definition.group in medium)
            )
            and (value != "image-generator" or image_enabled)
        ]
        if custom_ids and any(
            isinstance(value, str) and (seat_role(value) is not None or value == "image-generator")
            for value in cast(list[Any], values)
        ):
            filtered.extend(custom_ids)
        if filtered:
            schema["enum"] = filtered
        else:
            # JSON Schema forbids an empty enum. Keep an unreachable definition valid.
            schema.pop("enum")
            schema["not"] = {}
    if schema.get("title") == "OrchestrationStatus":
        properties = schema.get("properties", {})
        for role in role_catalog():
            if role.group not in groups:
                properties.pop(role.group, None)
        if not image_enabled:
            properties.pop("image_generation", None)
        if custom_ids is None:
            properties.pop("custom_seats", None)
        # Clients may have cached this schema before switches changed.
        schema["additionalProperties"] = True
    for value in schema.values():
        _filter_role_schema(value, groups, image_enabled, custom_ids, medium)


def _describe_auto_seat(schema: dict[str, Any], *, has_image: bool) -> None:
    """With the user's own seats, start_agent also takes seat='auto'; say what it sends out."""
    seat = schema.get("properties", {}).get("seat")
    if isinstance(seat, dict):
        seat = cast(dict[str, Any], seat)
        note = f"{AUTO_SEAT_NOTE} {AUTO_IMAGE_SEAT_NOTE}" if has_image else AUTO_SEAT_NOTE
        seat["description"] = f"{seat.get('description', '')} {note}".strip()


def _describe_start_agents_image_seat(schema: dict[str, Any]) -> None:
    """With image seats in the decision catalog, explain how start_agents tasks request one."""
    tasks = schema.get("properties", {}).get("tasks")
    if isinstance(tasks, dict):
        tasks = cast(dict[str, Any], tasks)
        tasks["description"] = (
            f"{tasks.get('description', '')} {START_AGENTS_IMAGE_SEAT_NOTE}".strip()
        )


def _drop_custom_seat_output(schema: Any) -> None:
    """Without the catalog, reply schemas show nothing of the recommendation."""
    if isinstance(schema, list):
        for item in cast(list[Any], schema):
            _drop_custom_seat_output(item)
    elif isinstance(schema, dict):
        schema = cast(dict[str, Any], schema)
        schema.get("properties", {}).pop("recommendation", None)
        for name in _CUSTOM_SEAT_DEFINITIONS:
            schema.get("$defs", {}).pop(name, None)
        for value in schema.values():
            _drop_custom_seat_output(value)


def _restrict_wait_windows(schema: dict[str, Any]) -> None:
    """Publish only the windows this host honors: no 1500, and no sentence offering it."""
    wait_seconds = cast(dict[str, Any], schema["properties"]["wait_seconds"])
    for branch in cast(list[dict[str, Any]], wait_seconds.get("anyOf", [])):
        values = branch.get("enum")
        if isinstance(values, list):
            branch["enum"] = [value for value in cast(list[Any], values) if value != 1500]
    description = cast(str, wait_seconds["description"])
    wait_seconds["description"] = description.replace(LONG_WAIT_SENTENCE, "")


def _validation_error(exc: ValidationError) -> str:
    """Format Pydantic argument errors as plain sentences without raw validation dumps."""
    messages: list[str] = []
    for item in exc.errors(include_url=False):
        field = ".".join(str(part) for part in item["loc"])
        msg = item["msg"].removeprefix("Value error, ").replace(" after validation", "")
        ctx = item.get("ctx") or {}
        value = item.get("input")
        if item["type"] in ("string_too_short", "string_too_long") and isinstance(value, str):
            msg = f"{msg}, got {len(value)}"
        elif (
            item["type"] in ("greater_than_equal", "less_than_equal")
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        ):
            msg = f"{msg}, got {value}"
        elif item["type"] in ("too_short", "too_long") and "actual_length" in ctx:
            msg = msg.replace(f", not {ctx['actual_length']}", f", got {ctx['actual_length']}")
        if field and not msg.startswith((f"{field} ", f"{field}:")):
            head = msg[0].lower() + msg[1:] if len(msg) > 1 and not msg[1].isupper() else msg
            msg = f"{field}: {head}" if head else field
        messages.append(msg.rstrip(".") + ".")
    return " ".join(messages)


class _Server(MCPServer[Runtime]):
    async def list_tools(self) -> list[Any]:
        t3_doc, t3_preset, t3_error = t3_state_for_host(HOST)
        image_enabled = role_seat("image-generator", HOST) is not None
        groups = visible_role_groups(HOST)
        medium = medium_role_groups(HOST)
        # The mode decides what is published, not whether the file can be read: with a broken file the
        # tools stay and answer config_error, as list_members reports the file.
        decision = orchestration_decision(HOST)
        meetings_only = orchestration_mode(HOST) == "meetings"
        custom = custom_seats(HOST)
        custom_ids = list(custom) if custom is not None else [] if decision else None
        has_image = bool(custom and any(seat.kind == IMAGE_KIND for seat in custom.values()))
        # "auto" lets start_agent choose; only the arguments name it, not the saved history.
        input_ids = None if custom_ids is None else [*custom_ids, AUTO_SEAT]
        published: list[Any] = []
        for tool in await super().list_tools():
            if tool.name in _HIDDEN_TOOLS:
                continue
            if meetings_only and tool.name == "send_to_agent":
                continue
            if t3_doc is not None and t3_preset is not None:
                if tool.name in T3_HIDDEN_DISPATCH_TOOLS:
                    continue
                if tool.name == "recommend_seat":
                    published.append(t3_tool_definition(T3_RECOMMEND_SEAT_TOOL, t3_preset, t3_doc))
                    continue
                if tool.name == "list_members":
                    published.append(t3_tool_definition(T3_LIST_MEMBERS_TOOL, t3_preset))
                    continue
            elif tool.name in _CUSTOM_SEAT_TOOLS and not decision:
                if not (t3_error is not None and tool.name == "recommend_seat"):
                    continue
            schema = json.loads(json.dumps(tool.input_schema))
            schema["additionalProperties"] = False
            output = json.loads(json.dumps(tool.output_schema))
            _filter_role_schema(schema, groups, image_enabled, input_ids, medium)
            if decision and tool.name == "start_agent":
                _describe_auto_seat(schema, has_image=has_image)
            if decision and has_image and tool.name == "start_agents":
                _describe_start_agents_image_seat(schema)
            if tool.name == "wait" and not long_wait_enabled():
                _restrict_wait_windows(schema)
            if (
                not groups
                and not image_enabled
                and not custom_ids
                and not (decision and custom is None)
            ):
                seat_prop = schema.get("properties", {}).get("seat")
                if tool.name == "start_agent" and isinstance(seat_prop, dict):
                    branches = cast(dict[str, Any], seat_prop).get("anyOf")
                    if isinstance(branches, list):
                        cast(dict[str, Any], seat_prop)["anyOf"] = [
                            b
                            for b in cast(list[Any], branches)
                            if b != {"$ref": "#/$defs/OrchestrationRole"}
                        ]
                    schema.get("$defs", {}).pop("OrchestrationRole", None)
                else:
                    schema.get("properties", {}).pop("seat", None)
            if output:
                _filter_role_schema(output, groups, image_enabled, custom_ids, medium)
                if custom_ids is None:
                    _drop_custom_seat_output(output)
            published.append(
                tool.model_copy(update={"input_schema": schema, "output_schema": output})
            )
        return published

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Runtime, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        if current_t3_mode(HOST) == "child" and (
            name in T3_CHILD_REFUSED_TOOLS
            or (name == "workspace_board" and arguments.get("action") not in ("list", "get"))
        ):
            raise ToolError(t3_child_refusal(name))
        t3_doc, _t3_preset, t3_error = t3_state_for_host(HOST)
        if t3_error is not None:
            if name == "recommend_seat":
                raise ToolError(f"config_error: {t3_error}")
            if name in T3_HIDDEN_DISPATCH_TOOLS:
                raise ToolError(str(t3_error))
        if t3_doc is not None and name in T3_HIDDEN_DISPATCH_TOOLS:
            raise ToolError(t3_dispatch_refusal(name, arguments))
        if t3_doc is not None and name in ("recommend_seat", "list_members"):
            t3_tool = T3_RECOMMEND_SEAT_TOOL if name == "recommend_seat" else T3_LIST_MEMBERS_TOOL
            ctx = (
                context
                if context is not None
                else Context(mcp_server=self, subscriptions=self._subscriptions)
            )
            try:
                result = await run_t3_tool(t3_tool, arguments, ctx, _check_arguments)
            except ToolError as exc:
                if isinstance(exc.__cause__, ValidationError):
                    raise ToolError(_validation_error(exc.__cause__)) from exc.__cause__
                raise
        else:
            tool = self._tool_manager.get_tool(name)
            if tool is not None:
                _check_arguments(name, arguments, tool.parameters)
            try:
                result = await super().call_tool(name, arguments, context)
            except ToolError as exc:
                if isinstance(exc.__cause__, ValidationError):
                    raise ToolError(_validation_error(exc.__cause__)) from exc.__cause__
                raise
        if (
            isinstance(result, CallToolResult)
            and not result.is_error
            and result.structured_content is not None
        ):
            projected = without_empty_fields(result.structured_content)
            text = json.dumps(projected, ensure_ascii=False, separators=(",", ":"))
            result = result.model_copy(
                update={
                    "structured_content": projected,
                    "content": [TextContent(type="text", text=text)],
                }
            )
        return result


def build_mcp_instructions(
    host: Host,
    provider_selection: str = PROVIDER_SELECTION,
    *,
    t3_mode: T3Mode = "none",
    t3_preset: T3OrchestrationMode | None = None,
) -> str:
    """Build concise MCP instructions scoped to authorization, identity, and Skill loading."""
    t3_active = t3_mode in ("main", "child") and t3_preset is not None
    auth_sentence = (
        "Authorization comes only from the host's global rules (AgentNave 编排偏好) or explicit "
        "user instruction in this chat; available tools do not authorize dispatching, parallel "
        "writes, or meetings. "
    )
    skill_sentence = (
        T3_MAIN_SKILL
        if t3_active
        else (
            "Ordinary private dispatches (starting/resuming a few tasks, collecting results, "
            "verifying) follow tool descriptions and receipt next without reading a Skill first; "
            "load agentnave-manager (or agentnave-meeting when only that is installed) only for "
            "meetings, reviews, handover, parallel write tasks, pipeline/multi-task workflows, "
            "receipt errors, or not_started receipts, or when the global rules lack the AgentNave "
            "block but list_members reports orchestration enabled. "
        )
    )
    base = (
        "AgentNave runs local CLI subagents and saves history. "
        "History survives restart; processes do not; invocation handles expire after 7 days. "
        "Native CLI permissions are the security boundary; isolation is not a sandbox. "
        + auth_sentence
        + skill_sentence
        + "Never add CLI permission flags yourself; permission options come only from App "
        "tiers/defaults or explicit user request in this turn. "
        "manager_session_id: read this chat's native ID before start_agent/run_round/"
        "answer_prompt/isolated_dirs/handover release or claim; reuse it per chat, new chat "
        "new ID. "
        + session_id_hint(host)
        + "Never use a CLI name, project path, MCP connection ID, or subagent session_id; "
        "prefer explicit IDs over env injection (which may go stale after chat switches). "
        + provider_selection
    )
    if t3_active:
        assert t3_preset is not None
        return t3_main_instructions(t3_preset) + base
    if t3_mode in ("main", "child"):
        return T3_INACTIVE_CHILD_NOTE + base
    return base


mcp = _Server(
    "AgentNave",
    version=__version__,
    instructions=build_mcp_instructions(
        HOST,
        PROVIDER_SELECTION,
        t3_mode=current_t3_mode(HOST),
        t3_preset=t3_active_mode(),
    ),
    lifespan=_lifespan,
    extensions=[WaitTasksExtension()],
)


def _manager(ctx: Context[Runtime]) -> InvocationManager:
    return ctx.request_context.lifespan_context.manager


def _conversations(ctx: Context[Runtime]) -> Conversations:
    return ctx.request_context.lifespan_context.conversations


def _active_inbox_waits(ctx: Context[Runtime]) -> set[str | None]:
    return ctx.request_context.lifespan_context.active_inbox_waits


def _active_waits(ctx: Context[Runtime]) -> Counter[str | None]:
    return ctx.request_context.lifespan_context.active_waits


def _rejected(exc: Exception) -> ToolError:
    return ToolError(f"{exc}. Correct the request and retry.")


def started_payload(
    invocation_id: str, request: InvocationRequest, defaults_applied: list[str] | None = None
) -> InvocationPayload:
    payload: InvocationPayload = {
        "invocation_id": invocation_id,
        "status": "running",
        "reason": "started",
        "provider": request.provider,
        "defaults_applied": defaults_applied or [],
    }
    if "effort" in request.provider_options:
        payload["effort"] = str(request.provider_options["effort"])
    if "model" in request.provider_options:
        payload["model"] = str(request.provider_options["model"])
    if request.account is not None:
        payload["account"] = request.account
    return payload


def invocation_request_error(provider: ProviderName, exc: ValueError) -> ToolError:
    if isinstance(
        exc,
        (
            MemberFileError,
            PermissionFileError,
            SettingsFileError,
            CapacityError,
        ),
    ):
        return ToolError(str(exc))
    if isinstance(exc, ProviderExcludedError):
        return ToolError(str(exc) + ". " + PROVIDER_SELECTION)
    if isinstance(exc, ForwardError):
        return ToolError(f"{exc}. Correct the arguments and retry.")
    supported = (
        f" Supported {provider} options: model, effort, {PROVIDER_OPTIONS[provider]}."
        if isinstance(exc, AdapterOptionsError)
        else ""
    )
    return ToolError(
        f"Invalid invocation request: {exc}.{supported} Correct the arguments and retry."
    )


def finished_payload(invocation_id: str, result: InvocationResult) -> InvocationPayload:
    payload: InvocationPayload = {
        "invocation_id": invocation_id,
        "status": result.status.value,
        "reason": "finished",
        "elapsed_ms": result.duration_ms,
    }
    if result.output:
        payload["output"] = result.output
    if result.capture_incomplete:
        payload["capture_incomplete"] = True
    if result.progress_heads:
        payload["progress_heads"] = list(result.progress_heads)
    if result.session_id:
        payload["session_id"] = result.session_id
    if result.reported_model:
        payload["model"] = result.reported_model
    if result.error:
        payload["error"] = {"code": result.error.code, "message": result.error.message}
    if result.warnings:
        payload["warnings"] = list(result.warnings)
    return payload


def _isolation_summary_payload(summary: ChangeSummary) -> TaskIsolationSummaryPayload:
    payload: TaskIsolationSummaryPayload = {
        "id": summary.id,
        "path": summary.path,
        "branch": summary.branch,
        "summary_status": summary.summary_status,
    }
    if summary.summary_status != "error":
        if summary.summary_status == "complete":
            payload["changed_files_from_base"] = list(summary.changed_files_from_base)
        if summary.head_oid is not None:
            payload["head_oid"] = summary.head_oid
        if summary.actual_branch is not None:
            payload["actual_branch"] = summary.actual_branch
        if summary.truncated:
            payload["truncated"] = True
        if summary.uncommitted is not None:
            payload["uncommitted"] = summary.uncommitted
        if summary.nested_repos:
            payload["nested_repos"] = list(summary.nested_repos)
    elif summary.error is not None:
        payload["error"] = summary.error
    if summary.auto_released:
        payload["auto_released"] = True
    return payload


def _pending_worker_asks(
    conversations: Conversations,
    invocation_id: str,
    *,
    leading: WorkerAskNotice | None = None,
    mark_notified: bool = False,
) -> list[dict[str, object]]:
    """Read pending worker asks without ever letting mail.db failures block wait() (V7)."""
    asks: list[dict[str, object]] = [leading.payload()] if leading is not None else []
    seen: set[str] = {leading.ask_id} if leading is not None else set()
    if leading is None and not (
        conversations.collab.sidecar.has_binding(invocation_id)
        or conversations.collab.mail_db.exists()
    ):
        return asks
    try:
        pending = conversations.collab.mail_db.pending_asks(invocation_id)
        for item in pending:
            if item.id in seen:
                continue
            asks.append(
                {
                    "ask_id": item.id,
                    "question": item.payload.get("question", ""),
                    **({"context": item.payload["context"]} if "context" in item.payload else {}),
                    "created_at": item.created_at,
                    "content_source": item.content_source,
                }
            )
        if mark_notified and asks:
            conversations.collab.sidecar.mark_asks_notified_async([str(a["ask_id"]) for a in asks])
    except Exception:
        logging.getLogger(__name__).warning(
            "mail.db unavailable while reading pending asks for %s; continuing wait",
            invocation_id,
            exc_info=True,
        )
    return asks


def update_payload(
    manager: InvocationManager,
    conversations: Conversations,
    invocation_id: str,
    update: InvocationUpdate | None,
    *,
    include_running_output: bool = True,
    include_progress: bool = True,
) -> InvocationPayload:
    """Final result, or a running snapshot that reports the given blocker."""
    if isinstance(update, InvocationResult):
        response = finished_payload(invocation_id, update)
        if extra_warnings := conversations.settlement_warnings.get(invocation_id):
            existing = response.get("warnings")
            response["warnings"] = (
                [*existing, *extra_warnings] if existing else list(extra_warnings)
            )
        if identity := conversations.task_identity(invocation_id, update):
            response["identity"] = identity
        message_id = conversations.task_message_id(invocation_id)
        if message_id is not None:
            response["message_id"] = message_id
        if iso_summary := conversations.isolation_summaries.get(invocation_id):
            response["isolation"] = _isolation_summary_payload(iso_summary)
        if milestone := conversations.collab.sidecar.latest_milestone(invocation_id):
            response["latest_milestone"] = milestone
        if voided := conversations.collab.queue.take_voided(invocation_id):
            response["voided_queue"] = voided
        if continuation := conversations.collab.continuations.pop(invocation_id, None):
            response["queued_continuation"] = continuation
        return response
    snapshot = manager.snapshot(invocation_id)
    response: InvocationPayload = {
        "invocation_id": invocation_id,
        "status": "running",
        "reason": "prompt_pending"
        if isinstance(update, NativePrompt)
        else "worker_ask_pending"
        if isinstance(update, WorkerAskNotice)
        else "execution_blocked"
        if update is not None
        else "wait_elapsed",
        "elapsed_ms": snapshot.elapsed_ms,
    }
    if identity := conversations.task_identity(invocation_id):
        response["identity"] = identity
    if milestone := conversations.collab.sidecar.latest_milestone(invocation_id):
        response["latest_milestone"] = milestone
    if depth := conversations.collab.queue.pending_count(invocation_id):
        response["queue_depth"] = depth
    activity = snapshot.last_activity
    if activity is not None:
        summary: ActivityPayload = {"kind": activity.kind}
        if activity.state:
            summary["state"] = activity.state
        if activity.tool_name:
            summary["tool_name"] = activity.tool_name
        if snapshot.last_activity_age_ms is not None:
            summary["age_ms"] = snapshot.last_activity_age_ms
        response["activity"] = summary
    if include_progress and (include_running_output or isinstance(update, InvocationError)):
        heads, age = manager.public_progress(invocation_id)
        if heads:
            response["progress_heads"] = heads
        if age is not None:
            response["progress_age_ms"] = age
        latest, _ = manager.recent_output(invocation_id)
        if include_running_output and heads and latest == heads[-1] and age is not None:
            response["output"] = latest
            response["output_age_ms"] = age
    if isinstance(update, NativePrompt):
        others = manager.pending_prompts(invocation_id)
        response["prompts"] = [update.payload()] + [
            prompt.payload() for prompt in others if prompt.prompt_id != update.prompt_id
        ]
    elif isinstance(update, WorkerAskNotice):
        response["worker_asks"] = _pending_worker_asks(
            conversations, invocation_id, leading=update, mark_notified=True
        )
    else:
        if update is not None:
            response["error"] = {"code": update.code, "message": update.message}
        if pending := manager.pending_prompts(invocation_id):
            response["prompts"] = [prompt.payload() for prompt in pending]
        if asks := _pending_worker_asks(conversations, invocation_id):
            response["worker_asks"] = asks
    return response


def _unknown_handle(handle: str) -> ToolError:
    return ToolError(
        f"Unknown or expired id {handle}. Use an invocation_id from start_agent or a round_id "
        "from run_round of this MCP server session; invocation handles expire seven days after "
        "completion, and saved rounds of earlier servers are read with read_conversation."
    )


def _unreceived(
    conversations: Conversations, manager_session_id: str | None
) -> list[UnreceivedPayload]:
    """Ended tasks and rounds whose end no wait or cancel has returned yet, and running work
    with a blocker or lost seat no wait has returned. A dispatch reply lists them so a boss busy with other
    work still learns of them; wait receives them."""
    tasks, rounds = conversations.inbox(manager_session_id)
    ended = {
        listing.invocation_id: listing.status.value
        for listing in conversations.manager.list_invocations()
        if listing.status is not None
    }
    found: list[UnreceivedPayload] = []
    for handle in tasks:
        if handle in ended:
            found.append({"id": handle, "kind": "task", "status": ended[handle]})
        elif any(not p.notified for p in conversations.manager.pending_prompts(handle)):
            found.append({"id": handle, "kind": "task", "status": "prompt_pending"})
        elif conversations.manager.has_unread_worker_asks(handle):
            found.append({"id": handle, "kind": "task", "status": "worker_ask_pending"})
        elif blockers := conversations.manager.unread_blockers(handle):
            found.append(
                {
                    "id": handle,
                    "kind": "task",
                    "status": "execution_blocked",
                    "error": {
                        "code": blockers[0],
                        "message": "CLI reported an execution blocker; wait returns it."
                        + provider_health.blocker_hint(blockers[0]),
                    },
                }
            )
    for handle in rounds:
        round_ = conversations.round(handle)
        if "pending" in conversations.reviews.get(handle, {}).values():
            found.append({"id": handle, "kind": "round", "status": "review_needed"})
        elif round_.finished:
            status = "failed" if round_.error else "cancelled" if round_.cancelling else "finished"
            found.append({"id": handle, "kind": "round", "status": status})
        elif any(
            p.status == "pending" and p.prompt_id not in run.reported_prompts
            for run in round_.runs
            if run.status == "running"
            for p in run.prompts
        ):
            found.append({"id": handle, "kind": "round", "status": "prompt_pending"})
        elif blocked := [
            run.blockers[-1]
            for run in round_.runs
            if run.status == "running" and run.reported_blockers < len(run.blockers)
        ]:
            found.append(
                {
                    "id": handle,
                    "kind": "round",
                    "status": "execution_blocked",
                    "error": {"code": blocked[0].code, "message": blocked[0].message},
                }
            )
        elif lost := round_.unreported_lost():
            item: UnreceivedPayload = {"id": handle, "kind": "round", "status": "seat_lost"}
            error = lost[0].result.error if lost[0].result else lost[0].launch_error
            if error is not None:
                item["error"] = {"code": error.code, "message": error.message}
            found.append(item)
    return found


def _committed_payload(entries: list[CommittedEntry]) -> list[CommittedEntryPayload]:
    committed: list[CommittedEntryPayload] = []
    for entry in entries:
        item: CommittedEntryPayload = {
            "message_id": entry.message_id,
            "kind": entry.kind,
            "round": entry.round,
        }
        if entry.identity is not None:
            item["identity"] = entry.identity
        if entry.seat is not None:
            item["seat"] = entry.seat
        committed.append(item)
    return committed


def round_payload(
    round_: Round,
    manager: InvocationManager,
    reason: str,
    *,
    include_output: bool = True,
    include_running_output: bool = True,
    deliver: bool = True,
    defer_output_return: bool = False,
    reviews: dict[str, Review | None] | None = None,
    entries: list[CommittedEntry] | None = None,
    identities: dict[str, MemberIdentity] | None = None,
) -> RoundPayload:
    seats: list[SeatRunPayload] = []
    for run in round_.runs:
        seat: SeatRunPayload = {"seat_id": run.seat_id, "status": run.status}
        if run.identity is not None:
            seat["identity"] = run.identity
        if identities is not None and run.seat_id in identities:
            seat["identity"] = identities[run.seat_id]
        if run.invocation_id is not None:
            seat["invocation_id"] = run.invocation_id
        result = run.result
        if result is not None:
            if run.output_returned:
                seat["output_returned"] = True
            elif deliver and include_output and result.output:
                # Each answer reaches the boss once per round; later payloads only mark it.
                # A wait_elapsed snapshot holds it back until the round is delivered.
                seat["output"] = result.output
                if not defer_output_return:
                    run.output_returned = True
            if result.capture_incomplete:
                seat["capture_incomplete"] = True
            if include_output and result.progress_heads:
                seat["progress_heads"] = list(result.progress_heads)
            if result.session_id:
                seat["session_id"] = result.session_id
            if result.error:
                seat["error"] = {"code": result.error.code, "message": result.error.message}
            if result.warnings:
                seat["warnings"] = list(result.warnings)
        elif run.launch_error is not None:
            seat["error"] = {"code": run.launch_error.code, "message": run.launch_error.message}
        elif run.status == "running" and run.invocation_id is not None:
            if run.prompts:
                seat["prompts"] = [p.payload() for p in run.prompts if p.status == "pending"]
            snapshot = manager.snapshot(run.invocation_id)
            activity = snapshot.last_activity
            if activity is not None:
                summary: ActivityPayload = {"kind": activity.kind}
                if activity.state:
                    summary["state"] = activity.state
                if activity.tool_name:
                    summary["tool_name"] = activity.tool_name
                if snapshot.last_activity_age_ms is not None:
                    summary["age_ms"] = snapshot.last_activity_age_ms
                seat["activity"] = summary
            if include_output and (include_running_output or run.blockers):
                heads, age = manager.public_progress(run.invocation_id)
                if heads:
                    seat["progress_heads"] = heads
                if age is not None:
                    seat["progress_age_ms"] = age
                latest, _ = manager.recent_output(run.invocation_id)
                if include_running_output and heads and latest == heads[-1] and age is not None:
                    seat["output"] = latest
                    seat["output_age_ms"] = age
            if run.blockers:
                latest = run.blockers[-1]
                seat["error"] = {"code": latest.code, "message": latest.message}
        if run.transport_warnings:
            seat["warnings"] = [*seat.get("warnings", []), *run.transport_warnings]
        seats.append(seat)
    finished = round_.finished
    payload: RoundPayload = {
        "round_id": round_.id,
        "group_id": round_.group.id,
        "round": round_.number,
        "order": round_.order,
        "status": ("failed" if round_.error else "cancelled" if round_.cancelling else "finished")
        if finished
        else "running",
        "reason": "finished" if finished else reason,
        "elapsed_ms": round(
            (
                (round_.finished_at if round_.finished_at is not None else time.monotonic())
                - round_.started_at
            )
            * 1000
        ),
        "seats": seats,
        "entries": _committed_payload(entries or []),
    }
    if round_.error is not None:
        payload["error"] = round_.error
    if reviews is not None:
        for seat in seats:
            review = reviews.get(seat["seat_id"])
            if review == "pending":
                seat["status"] = "pending_review"
            elif review == "private":
                seat["status"] = "private"
    if not defer_output_return:
        round_.release_delivered_outputs()
    return payload


def _review_map(conversations: Conversations, round_: Round) -> dict[str, Review | None]:
    reviews = conversations.reviews.get(round_.id)
    if reviews is not None:
        return reviews
    return {
        seat.seat_id: seat.review
        for saved in conversations.records[round_.group.id].state.rounds
        if saved.id == round_.id
        for seat in saved.seats
    }


__all__ = [
    "_short_title",
    "_read_excluded_providers",
    "GroupSeatSpec",
    "Runtime",
    "_lifespan",
    "_check_arguments",
    "_Server",
    "_manager",
    "_conversations",
    "_active_inbox_waits",
    "_active_waits",
    "_rejected",
    "started_payload",
    "invocation_request_error",
    "finished_payload",
    "update_payload",
    "_unknown_handle",
    "_unreceived",
    "_committed_payload",
    "round_payload",
    "_review_map",
    "TITLE_WIDTH",
    "_TITLE_WIDE_RANGES",
    "HOST",
    "LONG_WAIT_SENTENCE",
    "long_wait_enabled",
    "claude_background_disabled",
    "_restrict_wait_windows",
    "WAIT_AGAIN",
    "ALREADY_WAITING",
    "WAIT_NEXT",
    "CODEX_WAIT_NEXT",
    "CODEX_WAIT_AGAIN",
    "CLAUDE_LONG_WAIT_NEXT",
    "CLAUDE_LONG_WAIT_AGAIN",
    "CLAUDE_SHORT_WAIT_NEXT",
    "CLAUDE_SHORT_WAIT_AGAIN",
    "BLOCKING_WAIT_AGAIN",
    "NATIVE_SEAT_NEXT",
    "native_seat_guidance",
    "build_mcp_instructions",
    "WAIT_SECONDS",
    "LONG_WAIT_SECONDS",
    "INBOX_WAIT_SLICE_SECONDS",
    "EXCLUDED_PROVIDERS",
    "PROVIDER_SELECTION",
    "ACCESS",
    "DISPATCH_WAIT",
    "_HIDDEN_TOOLS",
    "_CHAT_TOOLS",
    "mcp",
]
