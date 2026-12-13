"""T3 Code MCP tool projections, instructions, refusals, and member listing (ADR-0121)."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Annotated, Any, cast

from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools import Tool
from mcp_types import Tool as MCPTool
from mcp_types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from agentnave.accounts import AccountListing
from agentnave.bots import STEWARD_BOT_ID, read_bots_safe
from agentnave.host import Host, HostName, HostSource
from agentnave.mcp_payloads import BotSummary, ProviderDetails
from agentnave.member_summary import MemberRow, project_members
from agentnave.members import (
    ListedMember,
    MemberFileError,
    Mode,
    PermissionTier,
    ProviderName,
    read_members,
)
from agentnave.members import list_members as read_member_list
from agentnave.orchestration_roles import MeetingStatus
from agentnave.read_snapshot import shared_reads
from agentnave.t3 import current_t3_mode
from agentnave.t3_recommend import (
    MAX_T3_TASKS,
    T3RecommendSeatPayload,
    T3RecommendTask,
    antigravity_delegate_next,
    catalog_t3_seats,
    normalize_t3_recommend_args,
    recommend_t3_seats,
)
from agentnave.t3_seats import (
    T3OrchestrationMode,
    T3SeatsFile,
    T3SeatsFileError,
    effective_t3_seats,
    t3_host_mode,
)

T3_HIDDEN_DISPATCH_TOOLS = frozenset({"start_agent"})

_RECOMMEND_DESC = (
    "Omit tasks to list this machine's T3 seats, review slots, and configured local specialists. "
    "Pass 1–8 tasks to resolve either T3 delegate_task targets or local AGN specialist start_bot "
    "arguments (mutually exclusive per item) without starting them. {selection} Pass bot (stable "
    "id or unique display name) to fix a local specialist; set remote=true for remote tasks "
    "(excludes local specialists); set may_implement on a read task to reserve a writable seat "
    "for a read-only first turn."
)

_LIST_MEMBERS_DESC = (
    "List AgentNave meeting members, accounts, and permissions. For T3 task seats and review "
    "slots, call recommend_seat without tasks."
)


def _recommend_description(mode: T3OrchestrationMode) -> str:
    selection = (
        "Omit seat/bot for joint decision-model selection across T3 seats and local specialists, "
        "or pass an explicit seat, review slot, or bot."
        if mode == "decision"
        else "Give a seat, review slot, or bot from the catalog for each task."
    )
    return _RECOMMEND_DESC.format(selection=selection)


class T3MemberListPayload(BaseModel):
    # Clients may have cached this schema before T3 switches or file health changed.
    model_config = ConfigDict(extra="allow", strict=True, allow_inf_nan=False)

    configured: bool
    error: str | None = None
    host: HostName | None = None
    host_source: HostSource
    restricted: list[Mode] = Field(default_factory=list[Mode])
    members: list[MemberRow]
    orchestration_error: str | None = None
    meeting: MeetingStatus | None = None
    permissions: dict[ProviderName, PermissionTier] = {}
    permissions_error: str | None = None
    accounts: list[AccountListing] = Field(default_factory=list[AccountListing])
    accounts_error: str | None = None
    bots: list[BotSummary] = Field(default_factory=list[BotSummary])
    bots_error: str | None = None
    provider_details: ProviderDetails | None = None


async def t3_recommend_seat(
    tasks: Annotated[list[T3RecommendTask] | None, Field(max_length=MAX_T3_TASKS)] = None,
) -> T3RecommendSeatPayload:
    """List T3 Code seats and local specialists, or resolve per-item delegate_task targets or
    start_bot arguments without starting anything."""
    from agentnave import mcp_runtime as runtime

    with shared_reads():  # one request: each App or T3 file is read once
        try:
            doc = effective_t3_seats(runtime.HOST)
        except (T3SeatsFileError, MemberFileError) as exc:
            raise ToolError(f"config_error: {exc}") from None
        mode = t3_host_mode(runtime.HOST)
        if doc is None or mode is None:
            raise ToolError("not_enabled: T3 orchestration is not active for this connection.")
        if not tasks:
            return catalog_t3_seats(doc, mode=mode)
        payload = await recommend_t3_seats(
            tasks,
            doc,
            mode=mode,
            host=runtime.HOST.name,
            host_obj=runtime.HOST,
            excluded=runtime.task_excluded_providers(),
        )
        if runtime.HOST.name == "antigravity" and any(
            item["status"] == "selected" and "candidates" in item
            for item in payload.get("results", ())
        ):
            payload["next"] += antigravity_delegate_next()
        return payload


def _discussion_only_members(members: Sequence[ListedMember]) -> list[ListedMember]:
    result: list[ListedMember] = []
    for member in members:
        if member.modes is not None and "discussion" not in member.modes:
            continue
        default: list[Mode] | None = (
            ["discussion"]
            if member.default is True
            or (isinstance(member.default, list) and "discussion" in member.default)
            else None
        )
        result.append(member.model_copy(update={"modes": ["discussion"], "default": default}))
    return result


async def t3_list_members(
    provider: Annotated[
        ProviderName | None,
        Field(
            description=(
                "Expand this CLI's meeting model rows and return its meeting status and "
                "supported options."
            )
        ),
    ] = None,
) -> T3MemberListPayload:
    """Read AgentNave meeting members, accounts, and permissions afresh."""
    from agentnave import mcp_runtime as runtime

    try:
        doc = effective_t3_seats(runtime.HOST)
        base = read_member_list(runtime.task_excluded_providers(), runtime.HOST)
    except (OSError, ValueError) as exc:
        raise ToolError(str(exc)) from exc
    mode = t3_host_mode(runtime.HOST)
    if doc is None or mode is None:
        raise ToolError("T3 orchestration is not active for this connection.")
    restricted: list[Mode] = ["task"]
    if "discussion" in base.restricted:
        restricted.append("discussion")
    provider_details: ProviderDetails | None = None
    if provider is not None:
        try:
            member_doc = read_members()
        except MemberFileError as exc:
            raise ToolError(str(exc)) from exc
        discussion = member_doc.modes.get("discussion") if member_doc is not None else None
        provider_details = ProviderDetails(
            provider=provider,
            permitted=False,
            show_permitted=discussion is None or provider in discussion,
            supported_options="model, effort, " + runtime.PROVIDER_OPTIONS[provider],
        )
    bots_doc, bots_error = read_bots_safe()
    listed_bots = [
        BotSummary.from_config(bot)
        for bot in (bots_doc.bots if bots_doc is not None else ())
        if bot.id != STEWARD_BOT_ID and (provider is None or bot.provider == provider)
    ]
    return T3MemberListPayload(
        configured=base.configured,
        error=base.error,
        host=base.host,
        host_source=base.host_source,
        restricted=restricted,
        members=project_members(_discussion_only_members(base.members), provider),
        orchestration_error=base.orchestration_error,
        meeting=base.meeting,
        permissions=base.permissions,
        permissions_error=base.permissions_error,
        accounts=base.accounts,
        accounts_error=base.accounts_error,
        bots=listed_bots,
        bots_error=bots_error,
        provider_details=provider_details,
    )


T3_RECOMMEND_SEAT_TOOL = Tool.from_function(
    t3_recommend_seat,
    name="recommend_seat",
    title="List or recommend T3 Code seats and targets",
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=False, open_world_hint=True
    ),
)

T3_LIST_MEMBERS_TOOL = Tool.from_function(
    t3_list_members,
    name="list_members",
    title="Read AgentNave meeting members",
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    ),
)


def t3_dispatch_refusal(tool_name: str, arguments: Mapping[str, Any]) -> str:
    """Guidance when a dispatch tool is called while T3 orchestration is active."""
    tasks = arguments.get("tasks")
    resuming = (
        tool_name == "start_agent"
        and isinstance(tasks, list)
        and any(
            isinstance(item, dict) and cast(dict[str, Any], item).get("session_id")
            for item in cast(list[Any], tasks)
        )
    )
    resume_note = (
        "To resume an earlier AgentNave private chat thread, use handover to transfer the "
        "workspace or continue that thread outside T3 Code (you can still read its history "
        "with list and read_conversation). "
    )
    lead = (
        f"Refused: {tool_name} is disabled in T3 Code main threads while T3 orchestration is "
        "enabled. "
    )
    if resuming:
        return (
            lead
            + resume_note
            + "For new tasks, call recommend_seat(tasks) and then T3's delegate_task."
        )
    return (
        lead + "Call recommend_seat(tasks) to pick T3 targets, then dispatch each item with T3's "
        "delegate_task. " + resume_note.strip()
    )


def t3_tool_definition(tool: Tool, mode: T3OrchestrationMode) -> MCPTool:
    """Build the published MCPTool representation for a T3-specific tool in the active mode."""
    schema = json.loads(json.dumps(tool.parameters))
    schema["additionalProperties"] = False
    if tool.name == "recommend_seat":
        description = _recommend_description(mode)
    elif tool.name == "list_members":
        description = _LIST_MEMBERS_DESC
    else:
        description = tool.description
    return MCPTool(
        name=tool.name,
        title=tool.title,
        description=description,
        input_schema=schema,
        annotations=tool.annotations,
        icons=tool.icons,
        _meta=tool.meta,
    )


def t3_state_for_host(
    host: Host,
) -> tuple[T3SeatsFile | None, T3OrchestrationMode | None, T3SeatsFileError | None]:
    """Return (active_doc, mode, file_error) for this connection without crashing list_tools."""
    if current_t3_mode(host) not in ("main", "child"):
        return None, None, None
    mode = t3_host_mode(host)
    if mode is None:
        return None, None, None
    try:
        doc = effective_t3_seats(host)
    except T3SeatsFileError as exc:
        return None, mode, exc
    return (doc, mode, None) if doc is not None else (None, None, None)


async def run_t3_tool(
    tool: Tool,
    arguments: dict[str, Any],
    context: Context[Any, Any],
    check_arguments: Callable[[str, dict[str, Any], dict[str, Any]], None],
) -> Any:
    """Validate and run a T3-specific Tool with the same argument check as standard tools."""
    effective_args = (
        normalize_t3_recommend_args(arguments) if tool.name == "recommend_seat" else arguments
    )
    check_arguments(tool.name, effective_args, tool.parameters)
    return await tool.run(effective_args, context, convert_result=True)
