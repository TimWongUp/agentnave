"""Shapes of the MCP tool replies; the server fills them, the published output schemas show them."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, NotRequired, TypedDict

from pydantic import BaseModel, Field

from agentnave.bots import BotConfig
from agentnave.host import HostName, HostSource
from agentnave.member_expand import (
    AnyModelFlag,
    ProviderAccount,
    ProviderEntry,
    ProviderModelRow,
    SeatDetail,
)
from agentnave.member_summary import (
    AvailableProviders,
    ColdStartDiscovery,
    CompactMeetingStatus,
    CompactOrchestrationStatus,
    CompactReviewSlotStatus,
)
from agentnave.members import Mode, PermissionTier, ProviderName
from agentnave.native_prompts import PromptPayload
from agentnave.orchestration_roles import (
    CustomSeatDifficulty,
    ReviewSettingsStatus,
    ReviewSlot,
    StrictModel,
)
from agentnave.review_depth import ReviewDepthPayload
from agentnave.review_family import ReviewFamily
from agentnave.seat_fallbacks import SeatFallback
from agentnave.store import Unavailable
from agentnave.transport.artifacts import FileConflict
from agentnave.transport.sections import Section, SectionLocation


class ProviderDetails(BaseModel):
    provider: ProviderName
    permitted: bool  # start_agent; host exclusions apply
    show_permitted: bool  # run_round seats; discussion member limits apply
    supported_options: str
    any_model: AnyModelFlag | None = Field(default=None, exclude_if=lambda v: v is None)
    # What the CLI lists itself and the App allows, id to display name: every model a seat may
    # name, where `members` holds only those the App saved settings for.
    selectable_models: dict[str, str] = Field(
        default_factory=dict[str, str], exclude_if=lambda value: not value
    )


class BotSummary(BaseModel):
    id: str
    name: str | None = Field(default=None, exclude_if=lambda v: v is None)
    description: str

    @classmethod
    def from_config(cls, bot: BotConfig) -> BotSummary:
        name = bot.name if bot.name and bot.name != bot.id else None
        return cls(
            id=bot.id,
            name=name,
            description=bot.description,
        )


class MemberListPayload(StrictModel):
    """Four-mode MCP reply for list_members (overview, seat, single provider, all providers)."""

    configured: bool | None = Field(default=None, exclude_if=lambda v: v is None)
    error: str | None = Field(default=None, exclude_if=lambda v: v is None)
    host: HostName | None = Field(default=None, exclude_if=lambda v: v is None)
    host_source: HostSource | None = Field(default=None, exclude_if=lambda v: v is None)
    restricted: list[Mode] | None = Field(default=None, exclude_if=lambda v: not v)
    # Default overview: AvailableProviders; provider="all": merged per-provider dict.
    providers: AvailableProviders | dict[ProviderName, ProviderEntry] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    discovery: ColdStartDiscovery | None = Field(default=None, exclude_if=lambda v: v is None)
    provider_errors: dict[ProviderName, str] | None = Field(
        default=None, exclude_if=lambda v: not v
    )
    # Single-provider expansion fields (omitted in overview, seat, and provider="all").
    provider_details: ProviderDetails | None = Field(default=None, exclude_if=lambda v: v is None)
    available_modes: list[Mode] | None = Field(default=None, exclude_if=lambda v: v is None)
    installed: Literal[False] | None = Field(default=None, exclude_if=lambda v: v is None)
    login_verified: Literal[False] | None = Field(default=None, exclude_if=lambda v: v is None)
    permission: PermissionTier | None = Field(default=None, exclude_if=lambda v: v is None)
    members: list[ProviderModelRow] | None = Field(default=None, exclude_if=lambda v: v is None)
    accounts: list[ProviderAccount] | None = Field(default=None, exclude_if=lambda v: not v)
    cooldowns: list[str] | None = Field(default=None, exclude_if=lambda v: not v)
    # Single-seat expansion (only when `seat` is passed).
    seat: SeatDetail | None = Field(default=None, exclude_if=lambda v: v is None)
    # Overview-only sections.
    review: dict[ReviewSlot, CompactReviewSlotStatus] | None = Field(
        default=None, exclude_if=lambda v: not v
    )
    review_error: str | None = Field(default=None, exclude_if=lambda v: v is None)
    review_settings: ReviewSettingsStatus | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    orchestration: CompactOrchestrationStatus | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    orchestration_error: str | None = Field(default=None, exclude_if=lambda v: v is None)
    meeting: CompactMeetingStatus | None = Field(default=None, exclude_if=lambda v: v is None)
    permissions_error: str | None = Field(default=None, exclude_if=lambda v: v is None)
    accounts_error: str | None = Field(default=None, exclude_if=lambda v: v is None)
    frozen: list[str] | None = Field(default=None, exclude_if=lambda v: not v)
    bots: list[BotSummary] | None = Field(default=None, exclude_if=lambda v: not v)
    bots_error: str | None = Field(default=None, exclude_if=lambda v: v is None)


class FreezePayload(TypedDict):
    frozen: str  # what no longer receives new work
    until: str


class ClearCooldownPayload(TypedDict):
    cleared: bool  # nothing the clear covers is still stopped
    # User freezes left on this CLI: a wider one, or another account's or model's.
    still_frozen: NotRequired[list[str]]


class SeatCandidatePayload(TypedDict):
    seat: NotRequired[str]  # absent for a specialist, which runs on its own seat
    role: str
    bot: NotRequired[str]
    bot_name: NotRequired[str]
    provider: NotRequired[ProviderName]
    account: NotRequired[str]
    account_kind: NotRequired[Literal["clean"]]
    difficulty: NotRequired[CustomSeatDifficulty]
    probability: NotRequired[float]
    native: NotRequired[bool]


class SeatRecommendationPayload(TypedDict):
    seat: NotRequired[str]  # absent for a specialist, which runs on its own seat
    role: str
    bot: NotRequired[str]
    bot_name: NotRequired[str]
    provider: NotRequired[ProviderName]
    account: NotRequired[str]
    account_kind: NotRequired[Literal["clean"]]
    difficulty: NotRequired[CustomSeatDifficulty]
    confidence: NotRequired[float]
    native: NotRequired[bool]  # the host's own CLI: dispatch with its built-in subagent
    model: NotRequired[str]  # a native seat's or specialist's saved model
    effort: NotRequired[str]  # a native seat's or specialist's saved effort, when set
    fast: NotRequired[bool]  # set when the specialist runs its model in fast mode
    decision_model_called: bool
    # the choice first, at most three; empty when only the review depth was asked for;
    # omitted on successful running start_agent receipts (ADR-0117 2026-12-26 revision)
    candidates: NotRequired[list[SeatCandidatePayload]]
    note: NotRequired[str]
    review: NotRequired[ReviewDepthPayload]  # the depth of a change; no seat was chosen
    next: NotRequired[str]


class InvocationErrorPayload(TypedDict):
    code: str
    message: str


# Replies carry the projected identity: handle and model_source only (see mcp_projection).
type ReplyIdentity = Mapping[str, object]


class ActivityPayload(TypedDict):
    kind: str
    state: NotRequired[str]
    tool_name: NotRequired[str]
    age_ms: NotRequired[int]


class TaskIsolationPayload(TypedDict):
    id: str
    path: str
    cwd: str
    branch: str
    base_oid: NotRequired[str]


class TaskIsolationSummaryPayload(TypedDict):
    id: str
    path: str
    branch: str
    summary_status: Literal["complete", "no_baseline", "error"]
    nested_repos: NotRequired[list[str]]  # their contents were not checked
    head_oid: NotRequired[str]
    actual_branch: NotRequired[str]
    diff_base_oid: NotRequired[str]
    diff_shortstat: NotRequired[str]
    task_changed_files: NotRequired[list[str]]
    truncated: NotRequired[bool]
    uncommitted: NotRequired[bool]
    auto_released: NotRequired[bool]
    error: NotRequired[str]


class TokenUsagePayload(TypedDict):
    input_tokens: NotRequired[int]
    output_tokens: NotRequired[int]
    cached_input_tokens: NotRequired[int]
    reasoning_output_tokens: NotRequired[int]
    total_tokens: NotRequired[int]
    cost_usd: NotRequired[float]


class ObservedFactsPayload(TypedDict):
    """Server-measured delivery facts (bounded scalars), separated from self-reported output."""

    status: NotRequired[Literal["succeeded", "failed", "blocked", "cancelled"]]
    elapsed_ms: NotRequired[int]
    usage: NotRequired[TokenUsagePayload]
    diff_shortstat: NotRequired[str]
    changed_file_count: NotRequired[int]
    uncommitted_changes: NotRequired[bool]


class DeliveryFields(TypedDict):
    delivered: NotRequired[Literal["full", "head", "index"]]
    content_sha: NotRequired[str]
    head_source: NotRequired[Literal["author", "derived"]]
    card: NotRequired[dict[str, str]]
    toc: NotRequired[list[SectionReference] | list[SectionLocation]]
    omitted_sections: NotRequired[list[str]]
    total_chars: NotRequired[int]
    total_lines: NotRequired[int]
    capture_incomplete: NotRequired[bool]


class WaitAttachmentFields(TypedDict):
    attachment_path: NotRequired[str]
    conclusion: NotRequired[str]
    summary_source: NotRequired[Literal["derived"]]
    output_note: NotRequired[str]


class SectionReference(Section):
    ref: NotRequired[str]


class InvocationFields(DeliveryFields):
    """What a reply says about a CLI run; each field appears only when it applies."""

    swarm: NotRequired[dict[str, object]]

    identity: NotRequired[ReplyIdentity]
    elapsed_ms: NotRequired[int]
    provider: NotRequired[str]
    bot: NotRequired[str]
    account: NotRequired[str]  # a named account's id; the default account has none
    account_kind: NotRequired[Literal["clean"]]
    model: NotRequired[str]
    effort: NotRequired[str]
    fast: NotRequired[bool]  # the fast option as passed; absent leaves the CLI's own setting
    defaults_applied: NotRequired[list[str]]
    isolation: NotRequired[TaskIsolationPayload | TaskIsolationSummaryPayload]
    activity: NotRequired[ActivityPayload]
    error: NotRequired[InvocationErrorPayload]
    output: NotRequired[str]
    prompts: NotRequired[list[PromptPayload]]
    worker_asks: NotRequired[list[dict[str, object]]]
    latest_milestone: NotRequired[dict[str, object]]
    voided_queue: NotRequired[list[dict[str, object]]]
    queued_continuation: NotRequired[dict[str, object]]
    queue_depth: NotRequired[int]
    supports_steer: NotRequired[bool]
    output_age_ms: NotRequired[int]
    progress_heads: NotRequired[list[str]]
    progress_age_ms: NotRequired[int]
    # A running task whose reply is written and that waits on background work (ADR-0114 §4).
    only_background: NotRequired[bool]
    background_tasks: NotRequired[list[str]]
    background_waiting_ms: NotRequired[int]
    background_reply: NotRequired[str]  # masked, bounded preview; include_output only
    session_id: NotRequired[str]
    message_id: NotRequired[str]  # terminal saved task, referencable by forward
    usage: NotRequired[TokenUsagePayload]
    facts: NotRequired[ObservedFactsPayload]
    warnings: NotRequired[list[str]]


class InvocationPayload(InvocationFields, WaitAttachmentFields):
    title: NotRequired[str]
    swarm_role: NotRequired[Literal["sub_boss"]]  # name it again when resuming a group leader
    part: NotRequired[int]
    parts: NotRequired[int]
    invocation_id: str
    status: Literal["running", "succeeded", "failed", "blocked", "cancelled"]
    reason: NotRequired[
        Literal[
            "started",
            "wait_elapsed",
            "execution_blocked",
            "prompt_pending",
            "worker_ask_pending",
            "finished",
        ]
    ]


class UnreceivedPayload(TypedDict):
    id: str
    kind: Literal["task", "round"]
    # a task's end status or execution_blocked; a round's finished, failed, cancelled,
    # review_needed, execution_blocked or seat_lost
    status: str
    error: NotRequired[
        InvocationErrorPayload
    ]  # the oldest unread blocker of a running task or seat, or a lost seat's error


class TaskStartPayload(InvocationFields):
    """One dispatch's receipt: a started task, or a seat native to this host that started nothing."""

    notice: NotRequired[str]
    invocation_id: NotRequired[str]  # absent when nothing started
    status: Literal["running", "succeeded", "failed", "blocked", "cancelled", "not_started"]
    reason: Literal[
        "started",
        "wait_elapsed",
        "execution_blocked",
        "prompt_pending",
        "worker_ask_pending",
        "finished",
        "native_seat",
    ]
    seat: NotRequired[str]  # the seat or review role that is native to this host
    message: NotRequired[str]  # what to do instead of waiting, for a native seat
    native_dispatch: NotRequired[dict[str, object]]  # structured native subagent tool/args
    conversation_id: NotRequired[str]  # absent when nothing started
    access: NotRequired[str | None]  # the declared tier; recorded only, never enforced
    seat_fallback: NotRequired[SeatFallback]
    review_family: NotRequired[ReviewFamily]  # a new review: reviewer against implementers
    unreleased_isolation_count: NotRequired[int]
    unreceived: NotRequired[list[UnreceivedPayload]]
    next: NotRequired[str]  # what to call before ending the turn while ends wait (ADR-0064)
    wait: NotRequired[WaitPayload]  # the wait this dispatch ran when asked to
    # seat="auto": which seat the decision model chose, with its confidence and candidates
    recommendation: NotRequired[SeatRecommendationPayload]


class NotStartedPayload(TypedDict):
    """A batch dispatch item that started nothing: why, and the seat chosen for it when one was."""

    status: Literal["not_started"]
    error: InvocationErrorPayload
    recommendation: NotRequired[SeatRecommendationPayload]


class BatchStartPayload(TypedDict):
    notice: NotRequired[str]
    results: list[TaskStartPayload | NotStartedPayload]  # in the order of the tasks given
    unreceived: NotRequired[list[UnreceivedPayload]]
    next: NotRequired[str]  # only when something started
    wait: NotRequired[WaitPayload]  # with wait=true, once every task started


class InvocationListItem(TypedDict):
    swarm: NotRequired[dict[str, object]]
    invocation_id: str
    provider: str
    cwd: str
    status: Literal["running", "succeeded", "failed", "blocked", "cancelled"]
    elapsed_ms: int
    events_seen: bool
    phase: NotRequired[Literal["preparing", "running", "stopping"]]
    session_id: NotRequired[str]
    result_read: NotRequired[bool]
    error: NotRequired[InvocationErrorPayload]


class UpdateBlockerPayload(TypedDict):
    kind: str
    count: int
    summary: str
    action: str


class InvocationListPayload(TypedDict):
    invocations: list[InvocationListItem]
    restart_safe: bool
    bots_version: int
    blockers: NotRequired[list[UpdateBlockerPayload]]


class GroupSeatPayload(TypedDict):
    identity: NotRequired[ReplyIdentity]
    id: str
    bot: NotRequired[str]
    provider: str
    account: NotRequired[str]
    cwd: str
    model: NotRequired[str | None]
    effort: NotRequired[str | None]
    fast: NotRequired[bool]
    role: NotRequired[str | None]
    access: NotRequired[str | None]
    defaults_applied: NotRequired[list[str]]
    seat_fallback: NotRequired[SeatFallback]


class SeatRunPayload(DeliveryFields, WaitAttachmentFields):
    identity: NotRequired[ReplyIdentity]
    seat_id: str
    status: Literal[
        "pending",
        "running",
        "succeeded",
        "failed",
        "blocked",
        "cancelled",
        "not_started",
        "pending_review",
        "private",
    ]
    invocation_id: NotRequired[str]
    warnings: NotRequired[list[str]]
    activity: NotRequired[ActivityPayload]
    error: NotRequired[InvocationErrorPayload]
    output: NotRequired[str]
    prompts: NotRequired[list[PromptPayload]]
    output_age_ms: NotRequired[int]
    progress_heads: NotRequired[list[str]]
    progress_age_ms: NotRequired[int]
    output_returned: NotRequired[bool]
    skipped: NotRequired[bool]
    message_id: NotRequired[str]
    session_id: NotRequired[str]
    usage: NotRequired[TokenUsagePayload]


class CommittedEntryPayload(TypedDict):
    identity: NotRequired[ReplyIdentity]
    message_id: str
    kind: Literal["task", "answer", "absent", "forward", "host", "bot_offer"]
    round: int
    seat: NotRequired[str]


class RoundPayload(TypedDict):
    round_id: str
    group_id: str
    round: int
    order: Literal["parallel", "serial"]
    status: Literal["running", "finished", "failed", "cancelled"]
    reason: str
    elapsed_ms: NotRequired[int]
    seats: list[SeatRunPayload]
    entries: list[CommittedEntryPayload]
    error: NotRequired[str]


class FollowUpPayload(TypedDict):
    id: str  # invocation_id, round_id or isolated directory id
    kind: Literal["task", "round", "isolation"]
    status: str  # a task's failed/blocked, a round's failed/seat_lost, or the directory's state
    message_id: NotRequired[str]  # a task's saved message, for read_conversation
    session_id: NotRequired[str]  # a task's native session, to resume it
    group_id: NotRequired[str]  # a round's meeting
    seats: NotRequired[list[str]]  # a round's failed or blocked seats
    path: NotRequired[str]  # an isolated directory's path
    branch: NotRequired[str]


class ScoreCountsPayload(TypedDict):
    keep: int
    drop: int
    review: int


class ScoreTopItemPayload(TypedDict):
    id: str
    score: float
    object: dict[str, str]
    verdict: Literal["keep", "drop", "review"]


class ScoreTaskPayload(TypedDict):
    score_id: str
    status: Literal["running", "finished", "cancelled", "interrupted", "error"]
    reason: Literal["started", "wait_elapsed", "finished"]
    source: dict[str, str]
    total: int
    completed: int
    counts: ScoreCountsPayload
    errors: int
    results_path: str
    status_path: str
    elapsed_ms: NotRequired[int]
    error: NotRequired[str]
    top: NotRequired[list[ScoreTopItemPayload]]
    top_note: NotRequired[str]
    next: NotRequired[str]


class WaitPayload(TypedDict):
    notice: NotRequired[str]
    remaining: NotRequired[int]
    reason: Literal["ready", "wait_elapsed", "nothing_pending", "already_waiting"]
    pending_ids: list[str]
    all_finished: bool
    updates: list[InvocationPayload]
    rounds: list[RoundPayload]
    scores: NotRequired[list[ScoreTaskPayload]]
    # include_output=false received finished results: they are not returned again; how to read them.
    omitted_note: NotRequired[str]
    # Only when all_finished closes an inbox wait: ends delivered by earlier waits that still need
    # the boss, and isolated directories still unreleased. Each item is listed once.
    follow_up: NotRequired[list[FollowUpPayload]]
    follow_up_omitted: NotRequired[int]  # still queued; listed by the next closing wait
    next: NotRequired[str]
    seq: NotRequired[int]
    cursor: NotRequired[str]
    cursor_lifetime: NotRequired[str]
    transport_items: NotRequired[list[dict[str, object]]]
    file_conflicts: NotRequired[list[FileConflict]]
    file_conflicts_total: NotRequired[int]


class CancelPayload(TypedDict):
    invocation: NotRequired[InvocationPayload]
    round: NotRequired[RoundPayload]
    score: NotRequired[ScoreTaskPayload]


class ShowRunPayload(TypedDict):
    group_id: str
    members: NotRequired[list[GroupSeatPayload]]  # only when this call opened the meeting
    entries: NotRequired[list[CommittedEntryPayload]]  # a host remark posted without seats
    round: NotRequired[RoundPayload]
    unreceived: NotRequired[list[UnreceivedPayload]]
    warnings: NotRequired[list[str]]
    next: NotRequired[str]
    wait: NotRequired[WaitPayload]


class InterruptedFields(TypedDict):
    """Present only on work cut short by its host closing, never on a cancelled one."""

    interrupted_reason: NotRequired[Literal["host_closed"]]
    session_id: NotRequired[str]  # resumes the work from the supervisor chat that owns it


class ConversationSummary(InterruptedFields):
    isolation_id: NotRequired[str]  # the interrupted task's directory, while it still exists
    isolation_path: NotRequired[str]
    isolation_branch: NotRequired[str]
    conversation_id: str
    title: str
    kind: Literal["show", "task"]
    writable: bool
    created: str
    updated: str


class WorkspaceSummary(TypedDict):
    workspace_id: NotRequired[str]  # absent for conversations saved without a boss
    title: str
    host: NotRequired[str]
    mine: bool
    updated: str
    conversation_count: int
    latest: ConversationSummary  # its most recent conversation of the asked kind


class ListPayload(TypedDict):
    scope: Literal["mine", "all"]
    invocations: list[InvocationListItem]
    invocations_omitted: NotRequired[int]
    conversations: NotRequired[list[ConversationSummary]]  # scope="mine"
    workspaces: NotRequired[list[WorkspaceSummary]]  # scope="all"
    total: int
    unavailable: list[Unavailable]


class IsolatedDirItemPayload(InterruptedFields):
    id: str
    path: str
    cwd: str
    branch: str
    base_oid: str
    state: Literal["creating", "ready", "deleting", "needs_attention", "collapsed"]
    in_use: bool
    created_at: str
    own_workspace: bool
    attention: NotRequired[str]


class IsolatedDirsPayload(TypedDict):
    items: NotRequired[list[IsolatedDirItemPayload]]
    id: NotRequired[str]
    status: NotRequired[
        Literal["deleted", "confirmation_required", "blocked", "needs_attention", "not_found"]
    ]
    head_oid: NotRequired[str]
    uncommitted: NotRequired[bool]
    unique_commits: NotRequired[bool]
    confirmation: NotRequired[str]
    nested_repos: NotRequired[list[str]]  # their contents were not checked
    reason: NotRequired[str]
