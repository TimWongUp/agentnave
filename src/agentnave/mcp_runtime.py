"""Agent-only STDIO MCP server for local CLI subagents."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import shutil
import sys
import time
from collections import Counter
from collections.abc import AsyncGenerator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal, cast, get_args

from mcp.server import MCPServer
from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, InputRequiredResult, TextContent
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from agentnave import __version__, provider_health
from agentnave.adapters import get_adapter
from agentnave.adapters.base import fast_option
from agentnave.bots import STEWARD_BOT_ID, BotConfig, read_bots_safe
from agentnave.conversations import (
    CommittedEntry,
    Conversations,
    ForwardError,
)
from agentnave.core import InvocationManager, InvocationUpdate, WorkerAskNotice
from agentnave.extensions import (
    EXTENSION_TOOLS,
    Extension,
    disabled_message,
    enabled_extensions,
    extension_enabled,
)
from agentnave.group import Round
from agentnave.host import detect_host, host_session_id, tray_private_client
from agentnave.host_choice import (
    native_seat_dispatch as native_seat_dispatch,
)
from agentnave.inbox_events import InboxTracker, collect_inbox_state
from agentnave.inbox_snapshot import InboxSnapshot
from agentnave.isolated import ChangeSummary
from agentnave.manager_identity import (
    session_id_description,
    session_id_hint,
    session_id_instructions,
)
from agentnave.mcp_payloads import (
    ActivityPayload,
    CommittedEntryPayload,
    InvocationPayload,
    RoundPayload,
    SeatRunPayload,
    TaskIsolationSummaryPayload,
    TaskStartPayload,
    TokenUsagePayload,
    UnreceivedPayload,
)
from agentnave.mcp_projection import compact_json, without_empty_fields
from agentnave.mcp_tool_schema import (
    compact_input_schema,
    compact_run_round_schema,
    compact_start_agent_schema,
)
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
    orchestration_enabled,
    orchestration_mode,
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
    CUSTOM_KIND,
    IMAGE_KIND,
    IMAGE_SEAT_ID,
    MeetingSeatChoice,
    MeetingSeatPick,
    PinnedModel,
    dispatch_enabled,
    seat_role,
)
from agentnave.read_snapshot import scoped
from agentnave.retention import Retention
from agentnave.review_settings import safe_auto_depth
from agentnave.score_tasks import ScoreManager
from agentnave.seats import safe_seats
from agentnave.store import Review
from agentnave.t3 import (
    T3_CHILD_ACTIVE_TOOLS,
    T3_CHILD_REFUSED_TOOLS,
    T3_INACTIVE_CHILD_NOTE,
    T3Mode,
    current_t3_mode,
    t3_child_refusal,
    t3_child_session_id,
)
from agentnave.t3_mcp import (
    T3_HIDDEN_DISPATCH_TOOLS,
    T3_LIST_MEMBERS_TOOL,
    T3_RECOMMEND_SEAT_TOOL,
    run_t3_tool,
    t3_dispatch_refusal,
    t3_state_for_host,
    t3_tool_definition,
)
from agentnave.t3_seats import T3OrchestrationMode, t3_call_state
from agentnave.t3_seats import t3_active_mode as _t3_active_mode
from agentnave.transport.packer import Snapshots
from agentnave.wait_guidance import (
    CODEX_EXEC_HINT,
    LONG_WAIT_SECONDS,
    LONG_WAIT_SENTENCE,
    TASK_ALREADY_WAITING,
    WAIT_SECONDS,
    AgyWaitConfig,
    blocking_wait_again,
    build_wait_guidance,
    long_wait_enabled_for_host,
    read_agy_wait_config,
    wait_guidance_mode,
    watch_host_cli_supported,
)
from agentnave.wait_guidance import (
    uses_agy_background_wait as _uses_agy_background_wait,
)
from agentnave.wait_guidance import (
    uses_background_watch as _uses_background_watch,
)

type ManagerModel = Annotated[str | None, Field(min_length=1, max_length=200)]

TITLE_WIDTH = 48
_TITLE_WIDE_RANGES = cast(
    list[list[int]], json.loads(Path(__file__).with_name("title-width.json").read_text())
)


def _title_character_width(character: str) -> int:
    codepoint = ord(character)
    return 2 if any(low <= codepoint <= high for low, high in _TITLE_WIDE_RANGES) else 1


def _short_title(title: str | None) -> str | None:
    if title is None:
        return None
    width = sum(map(_title_character_width, title))
    if width > TITLE_WIDTH:
        raise ValueError(
            f"title is {width} columns wide; keep it within {TITLE_WIDTH} "
            "(about 24 CJK characters or 48 Latin letters)"
        )
    return title


def _title_from_prompt(prompt: str) -> str | None:
    lines = prompt.strip().splitlines()
    if not lines:
        return None
    first = lines[0].strip()
    width = 0
    for index, character in enumerate(first):
        width += _title_character_width(character)
        if width > TITLE_WIDTH:
            return first[:index].rstrip()
    return first


HOST = detect_host()

type ManagerSessionId = Annotated[
    str | None,
    Field(min_length=1, max_length=200, description=session_id_description(HOST)),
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
    """1500s waits only where the host reliably backgrounds long calls and allows the window
    (ADR-0082, ADR-0114).
    """
    return long_wait_enabled_for_host(
        HOST,
        watch_supported=watch_host_cli_supported,
        agy_config=read_agy_wait_config,
        t3_mode=current_t3_mode(HOST),
    )


def t3_active_mode() -> T3OrchestrationMode | None:
    """Active T3 orchestration mode for this connection, or None."""
    return _t3_active_mode(HOST)


def uses_background_watch() -> bool:
    """Whether this request uses a non-T3 background `inbox_watch` command (ADR-0114)."""
    return _uses_background_watch(
        HOST,
        t3_active=current_t3_mode(HOST) != "none",
        watch_supported=watch_host_cli_supported,
        tasks=wait_tasks_active(),
    )


def uses_agy_background_wait() -> bool:
    """Whether this connection backgrounds Antigravity MCP `wait` via config (ADR-0114)."""
    return _uses_agy_background_wait(
        HOST,
        t3_active=current_t3_mode(HOST) != "none",
        watch_supported=watch_host_cli_supported,
        agy_config=read_agy_wait_config,
    )


def wait_guidance(
    *,
    again: bool = False,
    ctx: Context[Runtime] | None = None,
    boss_key: str | None = None,
    session_key: str | None = None,
    gather: bool = False,
) -> str:
    started_at = (
        ctx.request_context.lifespan_context.inbox_snapshot.started_at if ctx is not None else 0.0
    )
    t3_mode = current_t3_mode(HOST)
    t3_main = t3_mode == "main" and sys.platform != "win32"
    tasks_active = wait_tasks_active()
    track_key = session_key if session_key is not None else boss_key
    short = False
    if ctx is not None and track_key is not None:
        tracker = ctx.request_context.lifespan_context.wait_guidance_state
        mode = wait_guidance_mode(
            HOST,
            watch_supported=watch_host_cli_supported,
            agy_config=read_agy_wait_config,
            t3_main=t3_main,
            t3_mode=t3_mode,
            tasks=tasks_active,
        )
        if again and tracker.has_full(track_key, mode):
            short = True
        else:
            tracker.mark_full(track_key, mode)
    return build_wait_guidance(
        HOST,
        root=data_root(),
        pid=os.getpid(),
        started_at=started_at,
        boss_key=boss_key,
        again=again,
        short=short,
        watch_supported=watch_host_cli_supported,
        agy_config=read_agy_wait_config,
        # The command's quoting is only known to survive POSIX shells (ADR-0121).
        t3_main=t3_main,
        t3_mode=t3_mode,
        tasks=tasks_active,
        gather=gather,
    )


def clear_wait_guidance(ctx: Context[Runtime], session_key: str | None) -> None:
    """Clear per-session full-guidance tracking once no pending waits remain for that session."""
    if session_key is not None:
        ctx.request_context.lifespan_context.wait_guidance_state.clear(session_key)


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
EXCLUDED_PROVIDERS = _read_excluded_providers()


def task_excluded_providers() -> frozenset[str]:
    """The host's own CLI follows the App's host_cli choice; an explicit exclusion of it is a
    leftover of the manual setup and does not override that choice (ADR-0096)."""
    from agentnave.host_choice import host_cli_mode

    if HOST.provider and host_cli_mode(HOST) == "launch":
        return EXCLUDED_PROVIDERS - {HOST.provider}
    return EXCLUDED_PROVIDERS


def provider_selection() -> str:
    """The CLIs a private task may use now; the App's choice can change while this server runs."""
    excluded = task_excluded_providers()
    permitted = [name for name in get_args(ProviderName.__value__) if name not in excluded]
    return (
        f"Providers permitted by this host configuration: {', '.join(permitted) or 'none'}. "
        f"Excluded providers: {', '.join(sorted(excluded)) or 'none'}. "
        "Host defaults or App settings decide whether private tasks launch the host's own CLI; "
        "environment exclusions apply to other providers only. Meetings follow discussion member "
        "limits without host exclusions."
    )


ACCESS = "read: prompt + post-run Git warnings, no OS sandbox."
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
            "Account id of the CLI from list_members(provider=...), a clean one included; "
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
        choices = [choice.key() for choice in [self.primary(), *self.fallbacks]]
        if len(choices) != len(set(choices)):
            raise ValueError(
                "meeting seat choices must have unique provider and account combinations"
            )
        return self

    def primary(self) -> MeetingSeatChoice:
        return MeetingSeatChoice(provider=self.provider, account=self.account)


class AppSeatSpec(GroupSeatSpec):
    """A seat opened from the App's meeting settings. Its pinned model is not a caller's option,
    so an unavailable one still moves on to the seat's fallbacks; never part of a tool schema."""

    pinned: PinnedModel | None = None

    def primary(self) -> MeetingSeatChoice:
        return MeetingSeatPick(provider=self.provider, account=self.account, pinned=self.pinned)


_MAX_TRACKED_GUIDANCE_SESSIONS = 256


class WaitGuidanceTracker:
    """Bounded per-connection dedup cache of boss sessions that already received full wait
    guidance for a wait mode (ADR-0117 2026-12-26 revision).

    Deliberately outside `restart_safe`: losing this cache on a relay hot-swap only causes at
    most one full guidance resend, matching the dedup-cache exemption in `architecture.md`.
    """

    def __init__(self) -> None:
        self._sent: dict[str, set[str]] = {}

    def has_full(self, session_key: str, mode: str) -> bool:
        return mode in self._sent.get(session_key, ())

    def mark_full(self, session_key: str, mode: str) -> None:
        if session_key not in self._sent and len(self._sent) >= _MAX_TRACKED_GUIDANCE_SESSIONS:
            self._sent.pop(next(iter(self._sent)))
        self._sent.setdefault(session_key, set()).add(mode)

    def clear(self, session_key: str | None) -> None:
        if session_key is not None:
            self._sent.pop(session_key, None)


class Runtime:
    def __init__(self) -> None:
        self.transport_snapshots = Snapshots()
        self.manager = InvocationManager()
        self.conversations = Conversations(self.manager, data_root(), host=HOST)
        self.retention = Retention(data_root(), auto_start=False)
        from agentnave.dream import DreamTracker

        self.scores = ScoreManager(data_root(), on_change=self.schedule_inbox)
        self.dreams = DreamTracker()
        self.wait_guidance_state = WaitGuidanceTracker()
        self.active_inbox_waits: set[str | None] = set()
        self.active_waits: Counter[str | None] = Counter()
        self.cancelling: set[str] = set()
        # Serializes each boss's write starts across auto isolation (shared with bot delegation).
        self.writer_starts = self.conversations.writer_locks
        self.inbox_snapshot = InboxSnapshot(data_root(), os.getpid())
        self.inbox_tracker = InboxTracker()
        self.wait_tasks = WaitTaskStore()
        self.inbox_watchers: set[asyncio.Event] = set()  # set on every inbox change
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
                self.conversations, self._waiting_workspaces(), self.cancelling, self.scores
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
        for changed in self.inbox_watchers:
            changed.set()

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
    if isinstance(_server, _Server):
        _server.published_extensions = enabled_extensions()
    runtime = Runtime()
    async with AsyncExitStack() as stack:
        stack.push_async_callback(runtime.conversations.close)
        stack.push_async_callback(runtime.manager.shutdown)
        stack.push_async_callback(runtime.conversations.shutdown)
        stack.push_async_callback(runtime.retention.close)
        stack.push_async_callback(runtime.scores.shutdown)
        stack.callback(runtime.close_inbox)
        stack.callback(runtime.wait_tasks.close)
        stack.callback(runtime.manager.begin_shutdown)  # runs first
        try:
            await asyncio.to_thread(runtime.conversations.isolated.recover)
        except (OSError, ValueError):
            logging.getLogger(__name__).warning("Isolated directory recovery failed", exc_info=True)
        try:
            await asyncio.to_thread(remove_spawn_requests, data_root())
        except OSError:
            logging.getLogger(__name__).warning("Could not remove spawn-requests", exc_info=True)
        try:
            await asyncio.to_thread(runtime.scores.recover_interrupted)
        except OSError:
            logging.getLogger(__name__).warning("Score interruption recovery failed", exc_info=True)
        try:
            runtime.conversations.recover_orphaned_tasks()
        except (OSError, ValueError):
            logging.getLogger(__name__).warning(
                "Orphaned task interruption recovery failed", exc_info=True
            )
        runtime.retention.start()
        yield runtime


# Internal tools callable by name (relay idle probe and tray-private Bot memory ops),
# never listed to agent hosts.
_TRAY_PRIVATE_TOOLS = frozenset({"bot_memory_action"})
_HIDDEN_TOOLS = frozenset({"list_invocations", *_TRAY_PRIVATE_TOOLS})
# Tools that save history or mutate workspace resources under the boss chat.
_CHAT_TOOLS = frozenset(
    {
        "start_agent",
        "start_bot",
        "run_round",
        "isolated_dirs",
        "send_to_agent",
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
    medium: frozenset[str] = frozenset(),
) -> None:
    """Publish only visible ordinary seats wherever the wire contract references them.

    medium names the visible groups whose optional medium seat is bound.
    """
    if not isinstance(schema, dict):
        if isinstance(schema, list):
            for item in cast(list[Any], schema):
                _filter_role_schema(item, groups, image_enabled, medium)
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
            and (value != IMAGE_SEAT_ID or image_enabled)
        ]
        if filtered:
            schema["enum"] = filtered
        else:
            # JSON Schema forbids an empty enum. Keep an unreachable definition valid.
            schema.pop("enum")
            schema["not"] = {}
    for value in schema.values():
        _filter_role_schema(value, groups, image_enabled, medium)


def _project_dispatch_seat(
    schema: dict[str, Any], *, decision: bool, custom: bool, fixed_seats: bool
) -> None:
    definition = schema["$defs"]["StartTask"]["properties"]
    if decision or custom:
        # Custom seat IDs can fill the host's entire schema budget. list_members owns the catalog.
        definition["seat"] = {"type": "string", "minLength": 1, "maxLength": 128}
        if not decision:
            definition["seat"]["description"] = (
                "Seat ID from list_members or review slot. picker=boss requires an explicit ID."
            )
    elif not fixed_seats:
        definition["seat"]["anyOf"].remove({"$ref": "#/$defs/OrchestrationRole"})


REVIEW_DEPTH_ONLY_DESC = (
    "Judge how deep a review a change needs, without starting anything; returns the review slots "
    "to dispatch. It does not pick ordinary seats (picker=boss): name one from list_members."
)


def _depth_only_schema(schema: dict[str, Any]) -> None:
    """With picker=boss, recommend_seat judges review depth and never picks a seat."""
    review = cast(dict[str, Any], schema["properties"]["review"])
    branches = cast(list[dict[str, Any]], review.pop("anyOf"))
    review.pop("default", None)
    review.update(next(branch for branch in branches if branch.get("type") != "null"))
    schema["required"] = [*schema["required"], "review"]


def _project_start_bot(schema: dict[str, Any], bots: list[BotConfig]) -> None:
    bot_prop = cast(dict[str, Any], schema["properties"]["bot"])
    bot_prop.pop("enum", None)
    catalog = "; ".join(
        f"{item.id} ({item.name}): {item.description}"
        if item.name and item.name != item.id
        else f"{item.id}: {item.description}"
        for item in bots
    )
    bot_prop["description"] = (
        f"Specialist stable id or unique display name to invoke. Configured bots: {catalog}."
    )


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


def configured_bots() -> list[BotConfig]:
    document, _error = read_bots_safe()
    return [
        item
        for item in (document.bots if document is not None else ())
        if item.id != STEWARD_BOT_ID
    ]


def bot_scoped_messaging() -> bool:
    return t3_call_state(HOST)[0] is not None


def meetings_only_refusal(tool: str, *, mode: str | None = None) -> str | None:
    """Refuse new specialist work in meetings-only mode (ADR-0153); settling stays allowed.

    New work is start_bot, a start_agent bot task, and send_to_agent queue/steer. Reply and
    cancel_queue still settle running tasks. T3 orchestration keeps its own routing.
    """
    if bot_scoped_messaging() or orchestration_mode(HOST) != "meetings":
        return None
    if tool == "start_bot":
        return (
            "Refused: start_bot is disabled in meetings-only mode (ADR-0153). "
            "Use run_round for meetings, list/read_conversation for history, or switch "
            "orchestration mode in the AgentNave App to dispatch specialists."
        )
    if tool == "start_agent":
        return (
            "start_agent cannot dispatch specialists in meetings-only mode (ADR-0153); "
            "switch orchestration mode in the AgentNave App to dispatch specialists"
        )
    if tool == "send_to_agent" and mode in ("queue", "steer"):
        return (
            f"Refused: send_to_agent mode={mode!r} is disabled in meetings-only mode (ADR-0153); "
            "use reply or cancel_queue to settle already-running tasks."
        )
    return None


def _pin_t3_child_arguments(name: str, arguments: dict[str, Any], tool: Any) -> dict[str, Any]:
    """Bind a T3 delegated child's workspace-scoped tool calls to its own T3CODE_THREAD_ID."""
    child_session = t3_child_session_id()
    if child_session is None and name in ("start_bot", "send_to_agent"):
        raise ToolError(t3_child_refusal(name))
    if (
        child_session is not None
        and tool is not None
        and "manager_session_id" in tool.parameters.get("properties", {})
    ):
        return {**arguments, "manager_session_id": child_session}
    return arguments


class _Server(MCPServer[Runtime]):
    published_extensions: frozenset[Extension] = frozenset()

    @scoped
    async def list_tools(self) -> list[Any]:
        t3_doc, t3_preset, t3_error = t3_state_for_host(HOST)
        bots = configured_bots() if "specialists" in self.published_extensions else []
        mode = orchestration_mode(HOST)
        enabled = dispatch_enabled(mode)
        catalog = safe_seats()
        cards = catalog.visible(HOST) if enabled else {}
        groups = frozenset(catalog.enabled_roles) if enabled else frozenset[str]()
        medium = frozenset(card.kind for card in cards.values() if card.difficulty == "medium")
        image_enabled = IMAGE_SEAT_ID in cards
        decision = enabled and catalog.picker == "decision"
        depth_only = mode != "meetings" and not decision and t3_error is None and safe_auto_depth()
        # An image card added after `image-generator` has a random id, as a custom card has.
        custom = any(
            card.kind == CUSTOM_KIND or (card.kind == IMAGE_KIND and card.id != IMAGE_SEAT_ID)
            for card in cards.values()
        )
        meetings_only = t3_doc is None and mode == "meetings"
        t3_bot_only = t3_doc is not None
        dispatch_entry = (
            "recommend_seat" if t3_preset is not None else "start_agent" if enabled else None
        )
        published: list[Any] = []
        for tool in await super().list_tools():
            name = tool.name
            if (
                extension := EXTENSION_TOOLS.get(name)
            ) and extension not in self.published_extensions:
                continue
            if name in _HIDDEN_TOOLS:
                continue
            if meetings_only and name == "start_bot":
                continue
            if not bots and (name == "start_bot" or (name == "send_to_agent" and t3_bot_only)):
                continue
            if t3_doc is not None and t3_preset is not None:
                if name in T3_HIDDEN_DISPATCH_TOOLS:
                    continue
                if name == "recommend_seat":
                    tool = t3_tool_definition(T3_RECOMMEND_SEAT_TOOL)
                elif name == "list_members":
                    tool = t3_tool_definition(T3_LIST_MEMBERS_TOOL)
            elif name == "recommend_seat" and not (decision or depth_only) and t3_error is None:
                continue
            schema = json.loads(json.dumps(tool.input_schema))
            schema["additionalProperties"] = False
            _filter_role_schema(schema, groups, image_enabled, medium)
            if name == "start_agent":
                _project_dispatch_seat(
                    schema,
                    decision=decision,
                    custom=custom,
                    fixed_seats=bool(groups or image_enabled),
                )
            elif name == "start_bot":
                _project_start_bot(schema, bots)
            elif name == "recommend_seat" and t3_doc is None and depth_only:
                _depth_only_schema(schema)
            if name == "wait":
                if not long_wait_enabled():
                    _restrict_wait_windows(schema)
                if (
                    HOST.name == "antigravity"
                    and current_t3_mode(HOST) == "none"
                    and watch_host_cli_supported("antigravity")
                    and read_agy_wait_config().background_always
                ):
                    wait_seconds = cast(dict[str, Any], schema["properties"]["wait_seconds"])
                    wait_seconds["description"] = (
                        cast(str, wait_seconds["description"])
                        + " On Antigravity, wait (including wait_seconds=0) runs in the background"
                        " and returns via notification."
                    )
            if (
                name in _CHAT_TOOLS
                and "manager_session_id" in schema.get("properties", {})
                and not (host_session_id(HOST) or "").strip()
            ):
                # The call is refused without it (_check_arguments), so the schema says so.
                required = schema.get("required", [])
                if "manager_session_id" not in required:
                    schema["required"] = [*required, "manager_session_id"]
            compacted = compact_input_schema(schema)
            if name == "start_agent":
                compacted = compact_start_agent_schema(compacted)
            elif name == "run_round":
                compacted = compact_run_round_schema(compacted)
            elif name == "list_members":
                seat_prop = compacted.get("properties", {}).get("seat")
                if isinstance(seat_prop, dict):
                    seat_dict = cast(dict[str, Any], seat_prop)
                    seat_dict.pop("minLength", None)
                    seat_dict.pop("maxLength", None)
            update: dict[str, Any] = {
                "input_schema": compacted,
                "output_schema": None,
            }
            if name == "recommend_seat" and t3_doc is None and depth_only:
                update["description"] = REVIEW_DEPTH_ONLY_DESC
            elif name == "send_to_agent" and t3_bot_only:
                update["description"] = (
                    "Send only to a running Bot in your workspace started via start_bot "
                    "or its queued continuation. " + (tool.description or "")
                )
            elif name == "send_to_agent" and meetings_only:
                update["description"] = (
                    "Meetings-only mode accepts only reply and cancel_queue to settle "
                    "already-running tasks. " + (tool.description or "")
                )
            # Python 3.13+ strips docstring indentation at compile time. Publish the same
            # description and byte count on 3.12, including mode-specific tool variants.
            if description := update.get("description", tool.description):
                update["description"] = inspect.cleandoc(description)
            if HOST.name == "claude" and name == dispatch_entry:
                update["meta"] = {**(tool.meta or {}), "anthropic/alwaysLoad": True}
            published.append(tool.model_copy(update=update))
        return published

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Runtime, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        is_t3_child = current_t3_mode(HOST) == "child"
        if is_t3_child and name in T3_CHILD_REFUSED_TOOLS:
            raise ToolError(t3_child_refusal(name))
        if name in _TRAY_PRIVATE_TOOLS and not tray_private_client():
            raise ToolError(
                f"Refused: {name} is reserved for the AgentNave App private STDIO client."
            )
        t3_doc, _t3_preset, t3_error = t3_call_state(HOST)
        if t3_error is not None:
            if name == "recommend_seat":
                raise ToolError(f"config_error: {t3_error}")
            if name in T3_HIDDEN_DISPATCH_TOOLS or name == "send_to_agent":
                raise ToolError(str(t3_error))
        if is_t3_child and (
            (t3_doc is None and name in T3_CHILD_ACTIVE_TOOLS)
            or (name == "send_to_agent" and arguments.get("mode") not in ("reply", "cancel_queue"))
        ):
            raise ToolError(t3_child_refusal(name))
        if (extension := EXTENSION_TOOLS.get(name)) and not extension_enabled(extension):
            if is_t3_child:
                _pin_t3_child_arguments(name, arguments, None)  # Its hard refusal comes first.
            raise ToolError(disabled_message(extension, name))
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
            effective_args = (
                _pin_t3_child_arguments(name, arguments, tool) if is_t3_child else arguments
            )
            if tool is not None:
                _check_arguments(name, effective_args, tool.parameters)
            try:
                result = await super().call_tool(name, effective_args, context)
            except ToolError as exc:
                if isinstance(exc.__cause__, ValidationError):
                    raise ToolError(_validation_error(exc.__cause__)) from exc.__cause__
                raise
        if (
            isinstance(result, CallToolResult)
            and not result.is_error
            and result.structured_content is not None
            and not (
                name == "bot_memory_action"
                and arguments.get("action")
                in ("dream_plan", "dream_run", "dream_adopt", "dream_dismiss", "dream_undo")
            )
        ):
            projected = without_empty_fields(result.structured_content)
            text = compact_json(projected)
            result = result.model_copy(
                update={
                    "structured_content": projected,
                    "content": [TextContent(type="text", text=text)],
                }
            )
        return result


# How this host receives results as ready (逐个收) vs gathered (整批等齐);
# the global rules say how to choose.
_AGY_DISPATCH_GUIDE = (
    " Receive as ready (逐个收): start_agent(wait=false), then wait and end your turn "
    "(Antigravity runs wait in the background and wakes you as any is ready). "
    "Gather batch (整批等齐): start_agent(wait=false), then wait(gather=true) and end your turn."
)
_WATCH_DISPATCH_GUIDE = (
    " Receive as ready (逐个收): start_agent(wait=false), then follow receipt `next` to run "
    "the background watch command and end your turn (do not call a blocking wait first). "
    "Gather batch (整批等齐): one start_agent(wait=true) to get the background watch command "
    "right away (--gather when only this batch is pending), or start_agent(wait=false) then "
    "wait(gather=true) when dispatching in steps."
)
# Requests of one desktop connection may or may not declare MCP Tasks; only receipts know (ADR-0131).
_CLAUDE_DESKTOP_WATCH_NOTE = (
    " When a receipt's `next` gives a background watch command, run that instead of calling wait."
)
_DEFAULT_DISPATCH_GUIDE = (
    " Receive as ready (逐个收): start_agent(wait=false), then wait (returns as any is ready). "
    "Gather batch (整批等齐): one start_agent(wait=true) to wait for this batch right away, "
    "or start_agent(wait=false) then wait(gather=true) when dispatching in steps or working first."
)


def build_mcp_instructions(
    host: Host,
    *,
    t3_mode: T3Mode = "none",
    t3_preset: T3OrchestrationMode | None = None,
    watch_supported: Callable[[str], bool] = watch_host_cli_supported,
    agy_config: Callable[[], AgyWaitConfig] = read_agy_wait_config,
) -> str:
    """Host-specific facts that are unavailable from tool schemas and receipts."""
    text = session_id_instructions(host)
    if t3_preset is not None and t3_mode in ("main", "child"):
        return text
    if t3_mode in ("main", "child"):
        text = T3_INACTIVE_CHILD_NOTE + text
    if orchestration_enabled(host):
        # Hosts run a non-read-only tool's calls in turn, so receiving as ready never waits
        # inline (ADR-0131); Antigravity only backgrounds `wait`, and verified watch hosts use
        # background `inbox_watch` commands (ADR-0114, ADR-0117 2026-12-15 revision).
        if _uses_agy_background_wait(
            host,
            t3_active=t3_mode != "none",
            watch_supported=watch_supported,
            agy_config=agy_config,
        ):
            text += _AGY_DISPATCH_GUIDE
        elif _uses_background_watch(
            host, t3_active=t3_mode != "none", watch_supported=watch_supported
        ):
            text += (
                _DEFAULT_DISPATCH_GUIDE + _CLAUDE_DESKTOP_WATCH_NOTE
                if host.name == "claude"
                else _WATCH_DISPATCH_GUIDE
            )
        else:
            text += _DEFAULT_DISPATCH_GUIDE
    if host.name == "codex" and t3_mode == "none":
        text += f" {CODEX_EXEC_HINT}"
    return text


mcp = _Server(
    "AgentNave",
    version=__version__,
    instructions=build_mcp_instructions(
        HOST,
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


def _scores(ctx: Context[Runtime]) -> ScoreManager:
    return ctx.request_context.lifespan_context.scores


def _active_inbox_waits(ctx: Context[Runtime]) -> set[str | None]:
    return ctx.request_context.lifespan_context.active_inbox_waits


def _active_waits(ctx: Context[Runtime]) -> Counter[str | None]:
    return ctx.request_context.lifespan_context.active_waits


def _rejected(exc: Exception) -> ToolError:
    return ToolError(f"{exc}. Correct the request and retry.")


def started_payload(
    invocation_id: str, request: InvocationRequest, defaults_applied: list[str] | None = None
) -> TaskStartPayload:
    payload: TaskStartPayload = {
        "invocation_id": invocation_id,
        "status": "running",
        "reason": "started",
        "provider": request.provider,
    }
    if defaults_applied:
        payload["defaults_applied"] = defaults_applied
    if "effort" in request.provider_options:
        payload["effort"] = str(request.provider_options["effort"])
    if (fast := fast_option(request)) is not None:
        payload["fast"] = fast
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
        return ToolError(f"{exc}. {provider_selection()}")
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


_COMPACT_PROGRESS_HEADS = 2
_COMPACT_PROGRESS_CHARS = 200
_WHITESPACE_RE = re.compile(r"\s+")


def _compact_progress_heads(
    heads: list[str],
    *,
    max_items: int = _COMPACT_PROGRESS_HEADS,
    max_chars: int = _COMPACT_PROGRESS_CHARS,
) -> list[str]:
    """Keep the most recent running progress heads compact by collapsing extra whitespace."""
    compact: list[str] = []
    for head in heads:
        cleaned = _WHITESPACE_RE.sub(" ", head).strip()
        if cleaned:
            compact.append(cleaned[:max_chars])
    return compact[-max_items:]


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
    if result.usage is not None and (usage := result.usage.to_dict()):
        payload["usage"] = cast(TokenUsagePayload, usage)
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
            payload["task_changed_files"] = list(summary.task_changed_files)
            if summary.diff_base_oid is not None:
                payload["diff_base_oid"] = summary.diff_base_oid
            if summary.diff_shortstat:
                payload["diff_shortstat"] = summary.diff_shortstat
        if summary.head_oid is not None:
            payload["head_oid"] = summary.head_oid
        if summary.actual_branch is not None:
            payload["actual_branch"] = summary.actual_branch
        if summary.task_changed_files_truncated:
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
    """Read pending worker asks owned by the active turn without letting mail.db failures block
    wait() (V7 / ADR-0146)."""
    sidecar = conversations.collab.sidecar
    asks: list[dict[str, object]] = []
    seen: set[str] = set()
    if leading is not None and sidecar.accepts_ask_reply(invocation_id, leading.ask_id):
        asks.append(leading.payload())
        seen.add(leading.ask_id)
    if not sidecar.has_active_asks(invocation_id):
        return asks
    try:
        pending = conversations.collab.mail_db.pending_asks(invocation_id)
        for item in pending:
            if item.id in seen or not sidecar.accepts_ask_reply(invocation_id, item.id):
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
        if swarm := conversations.collab.swarm.snapshot(invocation_id):
            response["swarm"] = swarm
        if extra_warnings := conversations.settlement_warnings.get(invocation_id):
            existing = response.get("warnings")
            response["warnings"] = (
                [*existing, *extra_warnings] if existing else list(extra_warnings)
            )
        if identity := conversations.task_identity(invocation_id, update):
            response["identity"] = identity
        if bot_id := conversations.task_bot(invocation_id):
            response["bot"] = bot_id
        if (fast := conversations.task_fast(invocation_id)) is not None:
            response["fast"] = fast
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
    worker_asks = (
        _pending_worker_asks(conversations, invocation_id, leading=update, mark_notified=True)
        if isinstance(update, WorkerAskNotice)
        else None
    )
    response: InvocationPayload = {
        "invocation_id": invocation_id,
        "status": "running",
        "reason": "prompt_pending"
        if isinstance(update, NativePrompt)
        else "worker_ask_pending"
        if worker_asks
        else "execution_blocked"
        if update is not None and not isinstance(update, WorkerAskNotice)
        else "wait_elapsed",
        "elapsed_ms": snapshot.elapsed_ms,
        "supports_steer": manager.supports_steer(invocation_id),
    }
    if swarm := conversations.collab.swarm.snapshot(invocation_id):
        response["swarm"] = swarm
    if identity := conversations.task_identity(invocation_id):
        response["identity"] = identity
    if include_progress and (
        milestone := conversations.collab.sidecar.latest_milestone(invocation_id)
    ):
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
        compact_heads = _compact_progress_heads(heads) if heads else []
        if compact_heads:
            response["progress_heads"] = compact_heads
        if age is not None:
            response["progress_age_ms"] = age
        latest, _ = manager.recent_output(invocation_id)
        if include_running_output and heads and latest == heads[-1] and age is not None:
            response["output"] = latest
            response["output_age_ms"] = age
    _add_background(response, manager, invocation_id, include_reply=include_progress)
    if isinstance(update, NativePrompt):
        others = manager.pending_prompts(invocation_id)
        response["prompts"] = [update.payload()] + [
            prompt.payload() for prompt in others if prompt.prompt_id != update.prompt_id
        ]
    elif isinstance(update, WorkerAskNotice):
        if worker_asks:
            response["worker_asks"] = worker_asks
    else:
        if update is not None:
            response["error"] = {"code": update.code, "message": update.message}
        if pending := manager.pending_prompts(invocation_id):
            response["prompts"] = [prompt.payload() for prompt in pending]
        if asks := _pending_worker_asks(conversations, invocation_id):
            response["worker_asks"] = asks
    return response


def _add_background(
    response: InvocationPayload,
    manager: InvocationManager,
    invocation_id: str,
    *,
    include_reply: bool,
) -> None:
    """Show that only background work remains, and the reply already written (ADR-0114 §4)."""
    status = manager.background_status(invocation_id)
    if status is None:
        return
    if status.only_background:
        response["only_background"] = True
    if status.task_ids:
        response["background_tasks"] = list(status.task_ids)
    if status.waiting_ms is not None:
        response["background_waiting_ms"] = status.waiting_ms
    if include_reply and status.reply_preview:
        response["background_reply"] = status.reply_preview


def _unknown_handle(handle: str) -> ToolError:
    return ToolError(
        f"Unknown or expired id {handle}. Use an invocation_id from start_agent, a round_id "
        "from run_round, or a score_id from score of this MCP server session; invocation handles "
        "expire seven days after completion, and saved rounds of earlier servers are read with "
        "read_conversation."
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
            task = None
            if (loc := conversations.task_invocations.get(handle)) is not None and (
                rec := conversations.records.get(loc[0])
            ) is not None:
                task = next((item for item in rec.state.tasks if item.id == loc[1]), None)
            found.append(
                {
                    "id": handle,
                    "kind": "task",
                    "status": "execution_blocked",
                    "error": {
                        "code": blockers[0],
                        "message": "CLI reported an execution blocker; wait returns it."
                        + provider_health.blocker_hint(
                            blockers[0],
                            root=conversations.root,
                            provider=task.provider if task is not None else None,
                            account=task.account if task is not None else None,
                            model=(task.model or None) if task is not None else None,
                        ),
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
        if run.skipped:
            seat["skipped"] = True
        result = run.result
        if result is not None:
            if run.skipped:
                pass
            elif run.output_returned:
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
            if result.usage is not None and (usage := result.usage.to_dict()):
                seat["usage"] = cast(TokenUsagePayload, usage)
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
                compact_heads = _compact_progress_heads(heads) if heads else []
                if compact_heads:
                    seat["progress_heads"] = compact_heads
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
    "_title_from_prompt",
    "_read_excluded_providers",
    "GroupSeatSpec",
    "Runtime",
    "_lifespan",
    "_check_arguments",
    "_Server",
    "_manager",
    "_conversations",
    "_pending_worker_asks",
    "_scores",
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
    "_restrict_wait_windows",
    "ALREADY_WAITING",
    "blocking_wait_again",
    "NATIVE_SEAT_NEXT",
    "native_seat_dispatch",
    "build_mcp_instructions",
    "WAIT_SECONDS",
    "LONG_WAIT_SECONDS",
    "INBOX_WAIT_SLICE_SECONDS",
    "EXCLUDED_PROVIDERS",
    "provider_selection",
    "ACCESS",
    "_HIDDEN_TOOLS",
    "_CHAT_TOOLS",
    "mcp",
]
