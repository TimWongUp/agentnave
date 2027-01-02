"""T3 Code seat recommendation and candidate ordering (ADR-0121)."""

from __future__ import annotations

import asyncio
import sys
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Annotated, Any, Literal, NotRequired, TypedDict, cast

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field

from agentnave import seat_picks, seat_recommendation, t3_seat_picks
from agentnave.adapters import get_adapter
from agentnave.adapters.base import listed_spelling
from agentnave.bots import (
    STEWARD_BOT_ID,
    BotConfig,
    list_discoverable_bots,
    resolve_bot_identifier,
)
from agentnave.decision_model import DecisionError
from agentnave.dispatch_prompt import (
    READ_ONLY_INSTRUCTIONS,
    READ_ONLY_ZH,
    TASK_SEPARATOR,
    chinese_task,
)
from agentnave.extensions import disabled_message, extension_enabled, offered_bots
from agentnave.host import Host
from agentnave.mcp_payloads import BotSummary
from agentnave.members import (
    MemberFileError,
    ReviewRole,
    ReviewSlot,
    auto_specialists_enabled,
)
from agentnave.orchestration_roles import IMAGE_KIND, CustomSeatDifficulty, StrictModel
from agentnave.review_depth import (
    REVIEW_WAIVED_NEXT,
    ReviewBrief,
    ReviewDepthPayload,
    decide_depth,
)
from agentnave.review_family import (
    MAX_IMPLEMENTERS,
    Implementer,
    Relation,
    ReviewFamily,
    families,
    family_first,
    relation_to,
    review_family,
)
from agentnave.review_settings import prefer_different_family, review_settings_status
from agentnave.review_slots import (
    REVIEW_SLOTS,
    T3SlotConfig,
    inheritance_note,
    legacy_alias_warning,
    not_configured_message,
    resolve_review_slot_name,
    resolve_t3_slots,
    review_slot_definition,
)
from agentnave.seat_fallbacks import LEAD_EXPLORER_NOTE, weighted_order
from agentnave.seat_recommendation import SpecialistOption, specialist_options, specialist_pick
from agentnave.seats import DecisionModelFileError, read_decision_model, read_seats
from agentnave.t3_cache import (
    InstanceAvailability,
    InstanceModels,
    format_utc,
    instance_models,
    probe_for,
)
from agentnave.t3_seats import (
    T3Candidate,
    T3OrchestrationMode,
    T3Seat,
    T3SeatsFile,
    t3_seat_name,
)

MAX_T3_TASKS = 8

T3_CHILD_IDENTITY_SUFFIX = (
    TASK_SEPARATOR + "T3 Code worker\n"
    "Stay within the brief. No delegation, meetings, handoff or shared memory writes. Stop and report to the parent "
    "only for decisions, missing authority or unapproved hard-to-undo actions."
)
T3_CHILD_ZH = (
    TASK_SEPARATOR
    + "T3 员工\n只做交办任务，不再派发、开会、交接或写用户共享记忆。需父线程决策、另行授权或拟做未获授权且难撤回的操作时，停下向父线程报告。"
)

T3_SUB_BOSS_SUFFIX = (
    TASK_SEPARATOR + "T3 Code team lead\n"
    "Own team delivery under the supervisor's brief, settings and access cap. Implement if allowed or "
    "use recommend_seat for workers, fresh read-only reviewers (delegate_task) or local specialists (start_bot). "
    "Check your work, return results (for changes, add the candidate SHA and 'pending confirmation, "
    "unreviewed') and end the turn. Dispatch reviewers only after the supervisor "
    "confirms the candidate and requests review. Fix issues, recheck and deliver the review record "
    "(agn-manager/references/collab.md). "
    "Escalate disputes, blockers and permission needs. No sub_boss, image, remote, meetings, handoff, "
    "scoring, access escalation or shared memory writes. Settle all specialists via "
    "wait/answer_prompt/cancel before ending your turn."
)
T3_SUB_BOSS_ZH = (
    TASK_SEPARATOR + "T3 组长\n按主管简报和权限负责整组交付。按编排设置自行实现或经 recommend_seat "
    "派直属员工、只读新会话评审者（delegate_task）或本机专业员工（start_bot）。"
    "自查后交回成果（有改动时附候选提交号并注明「待确认，未评审」），结束本轮。主管确认候选并要求评审后，"
    "才派评审，负责整改、复核并交付评审记录（见 agn-manager/references/collab.md）。"
    "重大分歧、阻塞或需授权时上报。禁嵌套 sub_boss、生图、跨机、开会、交接、打分、增权或写用户共享记忆。"
    "结束本轮前经 wait/answer_prompt/cancel 收齐全部专业员工。"
)

T3_REMOTE_PEER_BOSS_SUFFIX = (
    TASK_SEPARATOR + "T3 Code remote supervisor\n"
    "You are the target machine's supervisor for this brief. Within the assigned scope and "
    "access limit, you may use local T3 seats, local specialists, review slots, and authorized "
    "meetings on this machine. Work only on this machine; if another machine is needed, report "
    "back to the caller instead of dispatching cross-machine. Do not write shared user memory "
    "or call handoff, and do not assume authority to merge, release, push, or send externally "
    "unless explicitly authorized in the brief."
)
T3_REMOTE_PEER_BOSS_ZH = (
    TASK_SEPARATOR
    + "T3 跨机主管\n你是目标机负责本任务的主管。在交办范围与读写上限内，可使用本机工位、专业员工、评审槽位及授权内会议。"
    "只做目标机本地工作，如需另一台机器配合请回报发起方，不要反向跨机派发。"
    "禁止擅自写用户共享记忆，禁止调用 handoff；除非简报明确授权，不自动获得合并、发版、推送或对外发送授权。"
)

T3_STAGED_NOTE = (
    "access=read staged investigation (may continue into implementation in the same child "
    "thread), so a non-image seat was chosen; this first turn stays read-only."
)

T3_STAGED_READ_ONLY_INSTRUCTIONS = (
    "First turn: "
    + READ_ONLY_INSTRUCTIONS
    + " Stay read-only until the parent explicitly authorizes edits and their scope in a follow-up."
)
T3_STAGED_ZH = "首轮" + READ_ONLY_ZH + "直到父线程续接明确授权修改及范围，才可动手。"

T3_IMAGE_BRIEF_SUFFIX = (
    "Use only your image tool or, as an exception, native image subagent. No code or other substitutes. "
    "Save to the requested path with the real extension. Report absolute path and pixel size. "
    "If unavailable, stop and report."
)
T3_IMAGE_ZH = "仅用自带生图工具，例外允许原生生图子代理。不可用代码或其他方式替代。按指定路径保存并保留真实扩展名，报告绝对路径和像素尺寸。无法生图时停下报告。"

T3_RECOMMEND_NEXT = (
    "For each selected item, call delegate_task with its first target and clientRequestId verbatim. "
    "Append item or top-level brief_suffix verbatim after the brief, keeping the separator. "
    "Switch only if (1) T3 rejects target/options and creates no task: "
    "reuse the same clientRequestId, or (2) the task ends on explicit quota or usage limit: "
    "use a new clientRequestId once a failed write worktree is clean or safe. "
    "Report the candidate used or the blockage."
)

T3_STAGED_NEXT = (
    " For staged read->write item(s): start the first delegate_task with "
    'isolation: "worktree" by default (omit only outside a git repo, when depending on '
    "uncommitted edits, or when the user asks to edit in place) and do not use "
    'interactionMode: "plan"; after the plan is confirmed, continue in the same '
    'childThreadId via t3_thread_send(mode="queue") (not mode="auto", no freshContext) '
    "and track its returned new taskId."
)

T3_WRITE_NEXT = (
    ' Use isolation="worktree" for a writer, except outside Git, when it needs uncommitted '
    "edits, when asked to edit in place, or when it is the sole writer in its target worktree "
    '("shared"). After it finishes, use t3_thread_read(childThreadId) to find the branch and '
    "worktree, verify and integrate the changes. Leave dirty or unmerged directories and report "
    "the path. Clean up per user or T3 rules, without --force or unasked t3_worktree_handoff."
)

T3_REMOTE_PEER_BOSS_NEXT = (
    "For each remote item (no local candidates), pick a target from the target machine's "
    "orchestrator_capabilities(environmentId) model list (user-named model first, then "
    "favorite: true, then a model suited to the task), and call delegate_task with explicit "
    "environmentId, providerInstanceId, model, and the returned clientRequestId verbatim. "
    "Append item or top-level brief_suffix verbatim after the brief, keeping the separator. For "
    'remote writes or tasks needing isolation, pass isolation="worktree" as needed. For '
    "may_implement=true, pass it on the first delegate_task, because the follow-up edits run in "
    'the same thread and directory; do not use interactionMode: "plan". The remote '
    "worktree starts from the target environment's default branch and cannot see unpushed local "
    "commits. If an older peer rejects cross-machine worktree isolation, stop and report the "
    "blockage; never fall back to writing in the shared directory. Local rules on "
    "switching candidates and shared mode do not apply to remote items. Remote tasks run "
    "as the target environment's supervisor with no local seat fallback; report the model used "
    "or the blockage."
)


T3_REVIEW_DEPTH_NEXT = (
    "For each review item, call recommend_seat again with one task per returned slot "
    "(seat=<slot>, access=read, implementers=[...]), and put `record` in the review record."
)


def antigravity_delegate_next(platform: str | None = None) -> str:
    """Platform-specific Antigravity delegation hint: direct when listed, else stdin ACP bridge."""
    effective_platform = sys.platform if platform is None else platform
    lead = (
        " Antigravity: call delegate_task directly if listed. If absent or explicitly disabled "
        "with no task created, bridge once with the same clientRequestId. "
    )
    if effective_platform == "win32":
        return (
            lead
            + "pipe the JSON via PowerShell stdin to T3's ACP terminal bridge (escape non-ASCII "
            "characters as \\uXXXX): "
            '\'{"task":"...","target":...,"clientRequestId":"..."}\' | & $env:T3_ACP_MCP_CALL '
            "delegate_task -"
        )
    return (
        lead + "Pass JSON on stdin (escape newlines as \\n, or use `- < payload.json`):\n"
        'ELECTRON_RUN_AS_NODE=1 "$T3_ACP_MCP_NODE" '
        '${T3_ACP_MCP_ENTRYPOINT:+"$T3_ACP_MCP_ENTRYPOINT"} '
        "acp-mcp-call delegate_task - <<'T3_JSON'\n"
        '{"task":"...","target":...,"clientRequestId":"..."}\n'
        "T3_JSON"
    )


T3_CATALOG_NEXT = (
    "Nothing was started. Choose the T3 seat(s) or review slot(s) "
    "(review-main, review-quick, review-verify) you need from this catalog and "
    "call recommend_seat with tasks to get ordered delegate_task targets."
)

T3_CHILD_CATALOG_NEXT = (
    "Nothing was started. Call recommend_seat with an ordinary task seat, a local specialist "
    "or an explicit review slot (read-only, no may_implement). No image, remote or nested sub_boss."
)

T3_ALL_UNAVAILABLE_NEXT = (
    "Nothing was started and no item has a usable T3 candidate right now. Tell the user the "
    "reasons and earliest reset times; do not substitute built-in subagents or start_agent."
)

T3_SPECIALIST_NEXT = (
    "For each specialist item (with `start_bot`), call `start_bot` with its `start_bot` fields "
    "verbatim (plus `prompt` and `cwd`), and track it via `wait`. Never send a specialist item "
    "to T3's `delegate_task`, and never send a T3 target item to `start_bot`."
)

T3_CHILD_SPECIALIST_NEXT = (
    "For each specialist item (with `start_bot`), call `start_bot` with its `start_bot` fields "
    "verbatim (plus `prompt` and `cwd`), and collect/settle every started specialist via `wait` "
    "(and `answer_prompt`/`cancel` if needed) before ending your current turn. Never send a "
    "specialist item to T3's `delegate_task`, and never send a T3 target item to `start_bot`."
)


class T3RecommendTask(BaseModel):
    """One task item submitted to T3 recommend_seat."""

    model_config = ConfigDict(extra="forbid")

    task: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "Short task summary or prompt used to pick a seat (omit secrets; clipped to head "
                "and tail when long). Put the full brief in delegate_task."
            ),
        ),
    ]
    access: Annotated[
        Literal["read", "write"],
        Field(description="Access needed: read for investigation/review, write for edits."),
    ]
    seat: Annotated[
        str | None,
        Field(
            min_length=1,
            description=(
                "T3 seat name from the catalog returned by recommend_seat(): fixed role name "
                "(e.g. worker-easy), custom seat id, or review slot "
                "(review-main, review-quick, review-verify). Required with picker=boss for local "
                "tasks when bot is omitted; optional with picker=decision. Not with bot or "
                "remote=true."
            ),
        ),
    ] = None
    bot: Annotated[
        str | None,
        Field(
            min_length=1,
            max_length=128,
            description=(
                "Optional local AGN specialist id or unique display name. Fixes the specialist "
                "identity and returns start_bot arguments (never a T3 delegate_task target); it "
                "runs only on its own saved seat."
            ),
        ),
    ] = None
    remote: Annotated[
        bool,
        Field(
            description=(
                "Set true when this task targets a remote machine. Skips local seats, specialists, "
                "and decision model (rejects seat, bot, and swarm_role) and returns "
                "clientRequestId, a supervisor brief_suffix, and target-machine model guidance."
            ),
        ),
    ] = False
    may_implement: Annotated[
        bool,
        Field(
            description=(
                "Only for access='read': set true when this investigation may continue into "
                "implementation in the same child thread, so selection picks a non-image "
                "seat while keeping this first turn read-only."
            ),
        ),
    ] = False
    swarm_role: Annotated[
        Literal["worker", "sub_boss"] | None,
        Field(
            description=(
                "Optional role for a local delegated T3 task ('worker' default, or 'sub_boss' "
                "from the T3 main thread only). A T3 team lead may recommend and dispatch direct "
                "tier-3 workers, read-only reviewers or local AGN specialists. Omit for remote=true (remote tasks "
                "always run as the target supervisor) and cannot combine with bot, review slot, or "
                "image seat."
            ),
        ),
    ] = None

    review: Annotated[
        ReviewBrief | None,
        Field(
            description=(
                "Judge only how deep a review this change needs (review_settings.auto_depth on); task is its "
                "title, access is read, other fields are omitted. Not when the user asked for a "
                "review or named its depth."
            ),
        ),
    ] = None
    implementers: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=256)]] | None,
        Field(
            max_length=MAX_IMPLEMENTERS,
            description=(
                "Review slot only: models that wrote the change (or start_bot task ids), so "
                "targets of another model family come first."
            ),
        ),
    ] = None


class T3UnavailableReason(StrictModel):
    reason: str
    resets_at: str | None = None


class T3SeatGroupEntry(StrictModel):
    kind: Literal["image"] | None = None
    role: str
    description: str | None = None
    access: Literal["read", "write"]
    seat: str | None = None
    seats: dict[CustomSeatDifficulty, str] | None = None
    available: Literal[False] | None = None
    reason: str | None = None
    resets_at: str | None = None
    unavailable: dict[CustomSeatDifficulty, T3UnavailableReason] | None = None


class T3ReviewUnavailable(StrictModel):
    slot: ReviewSlot
    available: Literal[False] = False
    reason: str
    resets_at: str | None = None


type T3ReviewCatalogItem = ReviewSlot | T3ReviewUnavailable


class T3TargetPayload(TypedDict):
    providerInstanceId: str
    model: str
    options: dict[str, str]


class T3TargetCandidatePayload(TypedDict):
    target: T3TargetPayload
    # Review slots: this target's model family against the implementers'.
    family_relation: NotRequired[Relation]


class T3SpecialistStartPayload(TypedDict):
    bot: str
    access: Literal["read", "write"]


class T3RecommendItemPayload(TypedDict):
    task: str
    status: Literal["selected", "unavailable", "review_depth"]
    bot: NotRequired[str]
    bot_name: NotRequired[str]
    seat: NotRequired[str]
    role: NotRequired[str]
    difficulty: NotRequired[CustomSeatDifficulty]
    candidates: NotRequired[list[T3TargetCandidatePayload]]
    start_bot: NotRequired[T3SpecialistStartPayload]
    clientRequestId: NotRequired[str]
    brief_suffix: NotRequired[str]
    note: NotRequired[str]
    reason: NotRequired[str]
    earliest_reset_at: NotRequired[str]
    review: NotRequired[ReviewDepthPayload]
    review_family: NotRequired[ReviewFamily]  # of the first target


class T3RecommendSeatPayload(TypedDict):
    results: NotRequired[list[T3RecommendItemPayload]]
    brief_suffix: NotRequired[str]
    picker: NotRequired[str]
    mode: NotRequired[T3OrchestrationMode]
    random_candidates: NotRequired[bool]
    seats: NotRequired[list[T3SeatGroupEntry]]
    review: NotRequired[list[T3ReviewCatalogItem]]
    review_error: NotRequired[str]
    review_settings: NotRequired[dict[str, object]]  # ReviewSettingsStatus
    bots: NotRequired[list[BotSummary]]
    bots_error: NotRequired[str]
    next: str


@dataclass(frozen=True)
class _CandidateFilter:
    usable: list[T3Candidate]
    excluded: list[tuple[T3Candidate, InstanceAvailability]]
    # Every candidate in its configured order, for the seat-pick record.
    candidates: tuple[T3Candidate, ...] = ()

    @property
    def earliest_reset(self) -> datetime | None:
        resets = [status.resets_at for _, status in self.excluded if status.resets_at is not None]
        return min(resets) if resets else None


# A seat the pick looked at, for the seat-pick record: public name, role, and its candidates.
# A seat a pick looked at: public name, role, kind and its candidates as filtered.
type _Considered = tuple[str, str, str, _CandidateFilter]


@dataclass(frozen=True)
class _Selection:
    seat_id: str
    role: str
    kind: str
    difficulty: CustomSeatDifficulty | None
    filtered: _CandidateFilter
    specialist_picks: tuple[seat_picks.PickSeat, ...] = ()
    note: str | None = None
    staged: bool = False
    seats: tuple[_Considered, ...] = ()
    probabilities: Mapping[str, float] | None = None
    decider: tuple[str, str] | None = None
    direction_difficulties: frozenset[CustomSeatDifficulty] | None = None


@dataclass(frozen=True)
class _SpecialistSelection:
    bot: BotConfig
    note: str | None = None
    seats: tuple[_Considered, ...] = ()
    specialist_picks: tuple[seat_picks.PickSeat, ...] = ()
    probabilities: Mapping[str, float] | None = None
    decider: tuple[str, str] | None = None


@dataclass(frozen=True)
class _Unavailable:
    reason: str
    probabilities: Mapping[str, float] | None = None
    decider: tuple[str, str] | None = None
    earliest_reset: datetime | None = None
    seat_id: str | None = None
    role: str | None = None
    bot_id: str | None = None
    bot_name: str | None = None
    note: str | None = None
    seats: tuple[_Considered, ...] = ()
    specialist_picks: tuple[seat_picks.PickSeat, ...] = ()


@dataclass(frozen=True, slots=True)
class _T3OptionEntry:
    seat: T3Seat
    filtered: _CandidateFilter


@dataclass(frozen=True, slots=True)
class _T3NoMatchEntry:
    reason: str
    earliest_reset: datetime | None = None


@dataclass(frozen=True)
class _RemotePeerBossSelection:
    staged: bool = False


@dataclass(frozen=True)
class _ReviewDepthOutcome:
    review: ReviewDepthPayload


type _JointOption = _T3OptionEntry | SpecialistOption | _T3NoMatchEntry
type _Outcome = (
    _Selection
    | _SpecialistSelection
    | _RemotePeerBossSelection
    | _ReviewDepthOutcome
    | _Unavailable
)


class _DecisionFailed(Exception):
    """The decision call failed for these pending items; the whole recommendation fails."""

    def __init__(
        self,
        code: str,
        message: str,
        pending: Sequence[tuple[int, T3RecommendTask, dict[str, _JointOption]]],
        decider: tuple[str, str] | None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.pending = pending
        self.decider = decider


def _decision_config() -> seat_recommendation.DecisionModelConfig:
    try:
        doc = read_decision_model()
    except DecisionModelFileError as exc:
        raise seat_recommendation.RecommendationError("config_error", str(exc)) from exc
    try:
        return seat_recommendation.decision_config(doc)
    except DecisionError as exc:
        raise seat_recommendation.RecommendationError(exc.code, exc.message) from exc


def _filter_candidates(
    candidates: Sequence[T3Candidate],
    probe: Callable[[str, str], InstanceAvailability],
) -> _CandidateFilter:
    usable: list[T3Candidate] = []
    excluded: list[tuple[T3Candidate, InstanceAvailability]] = []
    for candidate in candidates:
        status = probe(candidate.instance, candidate.model)
        if status.available:
            usable.append(candidate)
        else:
            excluded.append((candidate, status))
    return _CandidateFilter(usable=usable, excluded=excluded, candidates=tuple(candidates))


def _format_exclusions(excluded: Sequence[tuple[T3Candidate, InstanceAvailability]]) -> str:
    parts = [
        f"{cand.instance}/{cand.model}: {status.reason or 'unavailable'}"
        for cand, status in excluded[:4]
    ]
    return "; ".join(parts)


def order_candidates(
    candidates: Sequence[T3Candidate],
    *,
    randomize: bool,
    randrange: Callable[[int], int] | None = None,
) -> list[T3Candidate]:
    """Order usable candidates: saved order when off; when on, every candidate is drawn by weight
    without replacement, each item on its own (ADR-0093)."""
    if not randomize or len(candidates) < 2:
        return list(candidates)
    return weighted_order(candidates, [cand.weight for cand in candidates], randrange)


def _seat_label(seat: T3Seat) -> str:
    """A seat's public name with its role and difficulty, so a boss can match what the user said."""
    name = t3_seat_name(seat)
    parts = [part for part in (seat.role, seat.difficulty) if part]
    return f"{name} ({', '.join(parts)})"


def _seat_choice_label(seat: T3Seat) -> str:
    """A seat's public name with role, difficulty, and description for seat_required errors."""
    name = t3_seat_name(seat)
    meta = ", ".join(part for part in (seat.role, seat.difficulty) if part)
    return f"{name} ({meta}: {seat.description})" if meta else f"{name} ({seat.description})"


def _is_staged_candidate(seat: T3Seat) -> bool:
    """Whether `seat` is a non-image task seat usable for a staged investigation."""
    return seat.kind != IMAGE_KIND and bool(seat.candidates)


def _t3_review_slots(doc: T3SeatsFile) -> dict[ReviewSlot, T3SlotConfig]:
    try:
        return resolve_t3_slots(doc)
    except MemberFileError as exc:
        raise ToolError(f"config_error: {exc}") from None


def _t3_review_slots_or_empty(doc: T3SeatsFile) -> dict[ReviewSlot, T3SlotConfig]:
    try:
        return resolve_t3_slots(doc)
    except MemberFileError:
        return {}


def _seat_required_error(
    missing: Sequence[T3RecommendTask],
    doc: T3SeatsFile,
    t3_slots: Mapping[ReviewSlot, T3SlotConfig],
    *,
    child: bool = False,
) -> ToolError:
    needed_kinds = list(dict.fromkeys((item.access, item.may_implement) for item in missing))
    buckets: list[str] = []
    for access, staged in needed_kinds:
        if staged:
            entries = [_seat_choice_label(seat) for seat in doc.seats if _is_staged_candidate(seat)]
            label = "access=read (may_implement=true, non-image seats)"
        else:
            entries = [
                _seat_choice_label(seat)
                for seat in doc.seats
                if seat.candidates
                and ((not child and access == "write") or seat.kind != IMAGE_KIND)
            ]
            if access == "read":
                reviews = [
                    slot for slot in REVIEW_SLOTS if slot in t3_slots and t3_slots[slot].candidates
                ]
                if reviews:
                    entries.append(f"review slots: {', '.join(reviews)}")
            label = f"access={access}"
        buckets.append(f"{label}: {'; '.join(entries) if entries else 'none'}")
    return ToolError(
        f"seat_required: With picker=boss, pass explicit seat on every item (the decision model is "
        f"not used). Available T3 seats — {' | '.join(buckets)}."
    )


def _resolve_review_slot(
    item: T3RecommendTask,
    canonical_slot: ReviewSlot,
    legacy_role: ReviewRole | None,
    t3_slots: Mapping[ReviewSlot, T3SlotConfig],
    probe: Callable[[str, str], InstanceAvailability],
) -> _Selection | _Unavailable:
    if item.access != "read":
        raise ToolError(
            f"Review slot {canonical_slot!r} is read-only; pass access='read' instead of {item.access!r}."
        )
    if item.may_implement:
        raise ToolError(
            f"Review slot {canonical_slot!r} is read-only and cannot be used with "
            "may_implement=true; choose a non-image task seat instead."
        )
    slot_cfg = t3_slots[canonical_slot]
    if not slot_cfg.candidates:
        raise ToolError(not_configured_message(canonical_slot, t3=True))
    filtered = _filter_candidates(slot_cfg.candidates, probe)
    notes: list[str] = []
    if legacy_role is not None:
        notes.append(legacy_alias_warning(legacy_role, canonical_slot))
    if inh_note := inheritance_note(canonical_slot, slot_cfg.inherited_from, t3=True):
        notes.append(inh_note)
    note = " ".join(notes) or None
    slot_role = review_slot_definition(canonical_slot).name_zh
    if not filtered.usable:
        scope = (
            f"{canonical_slot!r} (inherited from {slot_cfg.inherited_from!r})"
            if slot_cfg.inherited_from is not None
            else f"{canonical_slot!r} (configured; no fallback to 'review-main')"
            if canonical_slot in ("review-quick", "review-verify")
            else f"{canonical_slot!r}"
        )
        return _Unavailable(
            reason=f"All candidates for review slot {scope} are unavailable: "
            + _format_exclusions(filtered.excluded),
            earliest_reset=filtered.earliest_reset,
            seat_id=canonical_slot,
            role=slot_role,
            note=note,
            seats=((canonical_slot, slot_role, "review", filtered),),
        )
    return _Selection(
        seat_id=canonical_slot,
        role=slot_role,
        kind="review",
        difficulty=None,
        filtered=filtered,
        note=note,
        seats=((canonical_slot, slot_role, "review", filtered),),
    )


def _validate_t3_task(item: T3RecommendTask, *, child: bool) -> None:
    if item.review is not None:
        others = [
            name
            for name in ("seat", "bot", "remote", "may_implement", "swarm_role", "implementers")
            if getattr(item, name)
        ]
        if item.access != "read" or others:
            raise ToolError(
                "review only judges a depth: pass it with task (the change title) and "
                "access='read' alone, then recommend each returned slot by seat."
            )
        return
    if item.implementers is not None and resolve_review_slot_name(item.seat) is None:
        raise ToolError("implementers needs a review slot as seat.")
    if item.may_implement and item.access != "read":
        raise ToolError(
            "may_implement=true is only valid with access='read' (use access='write' "
            "directly for immediate edits)."
        )
    if child:
        if item.swarm_role == "sub_boss":
            raise ToolError(
                "T3 delegated child threads cannot create another sub_boss; "
                "tier-3 workers cannot delegate."
            )
        if item.remote:
            raise ToolError("T3 delegated child threads cannot recommend or dispatch remote tasks.")
        return
    if item.remote:
        if item.bot is not None:
            raise ToolError(
                f"Specialist {item.bot!r} cannot run on a remote machine (remote=true); local "
                "specialists and local memory stay on this machine."
            )
        if item.swarm_role is not None:
            raise ToolError(
                "Remote tasks always run as the target environment's supervisor and do not "
                "accept swarm_role (including 'worker' or 'sub_boss'); omit swarm_role when "
                "remote=true."
            )
        if item.seat is not None:
            raise ToolError(
                f"Local seat {item.seat!r} cannot be combined with remote=true; remote tasks "
                "do not use local T3 seats or review slots—pick a model from the target "
                "machine's orchestrator_capabilities(environmentId) and omit seat."
            )
        return
    if item.swarm_role == "sub_boss" and item.bot is not None:
        raise ToolError(
            "Specialists cannot delegate or act as sub_boss; "
            "choose an ordinary non-image T3 task seat."
        )


def _resolve_explicit_seat(
    item: T3RecommendTask,
    doc: T3SeatsFile,
    seats_by_name: Mapping[str, T3Seat],
    seats_by_id: Mapping[str, T3Seat],
    load_t3_slots: Callable[[], dict[ReviewSlot, T3SlotConfig]],
    probe: Callable[[str, str], InstanceAvailability],
    *,
    child: bool = False,
) -> _Selection | _Unavailable:
    assert item.seat is not None
    seat_name = item.seat
    if resolved_slot := resolve_review_slot_name(seat_name):
        if child and resolved_slot[1] is not None:
            raise ToolError(f"Explicitly name the review slot {resolved_slot[0]!r}.")
        if item.swarm_role == "sub_boss":
            raise ToolError(
                "Review slots cannot act as sub_boss; choose an ordinary non-image T3 task seat."
            )
        canonical_slot, legacy_role = resolved_slot
        return _resolve_review_slot(item, canonical_slot, legacy_role, load_t3_slots(), probe)
    seat_def = seats_by_name.get(seat_name) or seats_by_id.get(seat_name)
    if seat_def is None:
        task_ids = [_seat_label(seat) for seat in doc.seats if seat.candidates]
        review_map = _t3_review_slots_or_empty(doc)
        review_ids = [
            slot for slot in REVIEW_SLOTS if slot in review_map and review_map[slot].candidates
        ]
        raise ToolError(
            f"Unknown T3 seat {seat_name!r}. Configured task seats: {', '.join(task_ids) or 'none'}; "
            f"review slots: {', '.join(review_ids) or 'none'}."
        )
    if child and seat_def.kind == IMAGE_KIND:
        raise ToolError("T3 delegated child threads cannot use image generation seats.")
    if item.swarm_role == "sub_boss" and seat_def.kind == IMAGE_KIND:
        raise ToolError(
            "Image seats cannot act as sub_boss; choose an ordinary non-image T3 task seat."
        )
    staged = item.may_implement
    if item.access == "read" and seat_def.kind == IMAGE_KIND:
        raise ToolError(
            f"Image generation seat {seat_name!r} requires access='write' and cannot be used "
            "for access='read' or may_implement investigations."
        )
    if not seat_def.candidates:
        same_access = [
            _seat_label(s)
            for s in doc.seats
            if s.candidates and (item.access == "write" or s.kind != IMAGE_KIND)
        ]
        access_label = "non-image" if staged else f"access={item.access}"
        raise ToolError(
            f"T3 seat {seat_name!r} has no configured candidates. Configured {access_label} "
            f"seats: {', '.join(same_access) or 'none'}."
        )
    public_name = t3_seat_name(seat_def)
    filtered = _filter_candidates(seat_def.candidates, probe)
    if not filtered.usable:
        return _Unavailable(
            reason=f"All candidates for seat {seat_name!r} are unavailable: "
            + _format_exclusions(filtered.excluded),
            earliest_reset=filtered.earliest_reset,
            seat_id=public_name,
            role=seat_def.role,
            seats=((public_name, seat_def.role, seat_def.kind, filtered),),
        )
    return _Selection(
        seat_id=public_name,
        role=seat_def.role,
        kind=seat_def.kind,
        difficulty=seat_def.difficulty,
        filtered=filtered,
        note=T3_STAGED_NOTE if staged else None,
        staged=staged,
        seats=((public_name, seat_def.role, seat_def.kind, filtered),),
    )


def _auto_candidates_for_access(
    access: Literal["read", "write"],
    doc: T3SeatsFile,
    probe: Callable[[str, str], InstanceAvailability],
    *,
    staged: bool = False,
    allow_images: bool = True,
) -> tuple[
    dict[str, tuple[T3Seat, _CandidateFilter]], _Unavailable | None, tuple[_Considered, ...]
]:
    """Usable seats, why there is none, and every seat looked at (for the seat-pick record)."""
    if staged:
        matching = [seat for seat in doc.seats if _is_staged_candidate(seat)]
        if not matching:
            return (
                {},
                _Unavailable(
                    reason="No configured non-image T3 task seat is available. " + T3_STAGED_NOTE
                ),
                (),
            )
    else:
        matching = [
            seat
            for seat in doc.seats
            if seat.candidates and ((allow_images and access == "write") or seat.kind != IMAGE_KIND)
        ]
        if not matching:
            return (
                {},
                _Unavailable(reason=f"No configured T3 seat can run this access={access} task."),
                (),
            )
    usable: dict[str, tuple[T3Seat, _CandidateFilter]] = {}
    excluded_notes: list[str] = []
    resets: list[datetime] = []
    considered: list[_Considered] = []
    for seat in matching:
        public_name = t3_seat_name(seat)
        filtered = _filter_candidates(seat.candidates, probe)
        considered.append((public_name, seat.role, seat.kind, filtered))
        if filtered.usable:
            usable[public_name] = (seat, filtered)
        else:
            excluded_notes.append(
                f"{public_name} ({seat.role}): {_format_exclusions(filtered.excluded)}"
            )
            if filtered.earliest_reset is not None:
                resets.append(filtered.earliest_reset)
    if not usable:
        if staged:
            reason = (
                "No non-image T3 seat has a usable candidate right now. Unavailable: "
                + "; ".join(excluded_notes[:5])
                + f". {T3_STAGED_NOTE}"
            )
        else:
            reason = (
                f"No access={access} T3 seat has a usable candidate right now. Unavailable: "
                + "; ".join(excluded_notes[:5])
            )
        unavailable = _Unavailable(
            reason=reason,
            earliest_reset=min(resets) if resets else None,
            seats=tuple(considered),
        )
        return {}, unavailable, tuple(considered)
    return usable, None, tuple(considered)


def _specialist_pick_rows(
    options: Mapping[str, _JointOption],
    picked_key: str | None,
    probabilities: Mapping[str, float] | None,
) -> tuple[seat_picks.PickSeat, ...]:
    return tuple(
        specialist_pick(key, opt, key == picked_key, probabilities)
        for key, opt in options.items()
        if isinstance(opt, SpecialistOption)
    )


def _blocked_specialist(opt: SpecialistOption) -> _Unavailable:
    return _Unavailable(
        reason=f"{opt.blocked_reason} T3 instances and seats cannot stand in for it.",
        bot_id=opt.bot.id,
        bot_name=opt.bot.name,
    )


def _resolve_explicit_specialist(
    item: T3RecommendTask, *, host_obj: Host, excluded: frozenset[str]
) -> _Outcome:
    """A task that names its specialist: only that specialist's own seat can run it."""
    assert item.bot is not None
    if item.seat is not None:
        raise ToolError(
            f"bot cannot be combined with seat; specialist {item.bot!r} runs only on the seat the "
            "user saved with it."
        )
    if not extension_enabled("specialists"):
        raise ToolError(disabled_message("specialists", f"Specialist {item.bot!r}"))
    try:
        bot = resolve_bot_identifier(item.bot)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    options = specialist_options([bot], host_obj, excluded)
    [(key, opt)] = options.items()
    if opt.target is None:
        return replace(
            _blocked_specialist(opt), specialist_picks=_specialist_pick_rows(options, None, None)
        )
    return _SpecialistSelection(
        bot=bot,
        note=T3_STAGED_NOTE if item.may_implement else None,
        specialist_picks=_specialist_pick_rows(options, key, None),
    )


def _decision_failure_error(
    code: str,
    message: str,
    pending: Sequence[tuple[int, T3RecommendTask, dict[str, _JointOption]]],
) -> ToolError:
    by_access: dict[str, list[str]] = {}
    for _, item, usable in pending:
        key = "read (may_implement)" if item.may_implement else item.access
        bucket = by_access.setdefault(key, [])
        for seat_name in usable:
            if seat_name != seat_recommendation.NO_SPECIALIST_MATCH_KEY and seat_name not in bucket:
                bucket.append(seat_name)
    available_text = "; ".join(
        f"{access}=[{', '.join(names)}]" for access, names in by_access.items()
    )
    return ToolError(
        f"{code}: {message} Available usable options: {available_text}. "
        "Retry recommend_seat with an explicit seat or bot."
    )


async def _run_decision_batch(
    pending: Sequence[tuple[int, T3RecommendTask, dict[str, _JointOption]]],
    started: Callable[[tuple[str, str]], None],
    batch: bool,
) -> list[tuple[int, _Outcome]]:
    """started: called with the decider right before the decision model is asked."""
    questions = [
        seat_recommendation.task_question(
            item.task,
            item.access,
            item.may_implement,
            {
                key: seat_recommendation.direction(opt.seat)
                if isinstance(opt, _T3OptionEntry)
                else seat_recommendation.specialist_direction(opt.bot)
                if isinstance(opt, SpecialistOption)
                else seat_recommendation.NO_MATCH
                for key, opt in usable.items()
            },
            index + 1 if batch else None,
            sub_boss=item.swarm_role == "sub_boss",
        )
        for index, item, usable in pending
    ]
    decider: tuple[str, str] | None = None
    try:
        config = _decision_config()
        decider = (config.provider, config.model)
        started(decider)
        answers = await seat_recommendation.decide_seats(config, questions)
    except seat_recommendation.RecommendationError as exc:
        raise _DecisionFailed(exc.code, exc.message, pending, decider) from None
    chosen_list: list[tuple[int, _Outcome]] = []
    for (index, item, usable), answer in zip(pending, answers, strict=True):
        if isinstance(answer, seat_recommendation.RecommendationError):
            raise _DecisionFailed(answer.code, answer.message, [(index, item, usable)], decider)
        if answer.choice not in usable:
            raise _DecisionFailed(
                "bad_response",
                "The decision model chose no listed seat.",
                [(index, item, usable)],
                decider,
            )
        picked_opt = usable[answer.choice]
        if isinstance(picked_opt, _T3NoMatchEntry):
            chosen_list.append(
                (
                    index,
                    _Unavailable(
                        reason=picked_opt.reason,
                        earliest_reset=picked_opt.earliest_reset,
                        probabilities=answer.probabilities,
                        decider=decider,
                        specialist_picks=_specialist_pick_rows(usable, None, answer.probabilities),
                    ),
                )
            )
            continue
        if isinstance(picked_opt, SpecialistOption):
            found: _Outcome = (
                _blocked_specialist(picked_opt)
                if picked_opt.target is None
                else _SpecialistSelection(
                    bot=picked_opt.bot, note=T3_STAGED_NOTE if item.may_implement else None
                )
            )
            chosen_list.append(
                (
                    index,
                    replace(
                        found,
                        specialist_picks=_specialist_pick_rows(
                            usable,
                            answer.choice if picked_opt.target is not None else None,
                            answer.probabilities,
                        ),
                        probabilities=answer.probabilities,
                        decider=decider,
                    ),
                )
            )
            continue
        seat_def, filtered = picked_opt.seat, picked_opt.filtered
        chosen_dir = seat_recommendation.direction(seat_def).key
        direction_difficulties: frozenset[CustomSeatDifficulty] = frozenset(
            opt.seat.difficulty
            for opt in usable.values()
            if isinstance(opt, _T3OptionEntry)
            and seat_recommendation.direction(opt.seat).key == chosen_dir
            and opt.seat.difficulty is not None
        )
        chosen_list.append(
            (
                index,
                _Selection(
                    seat_id=t3_seat_name(seat_def),
                    role=seat_def.role,
                    kind=seat_def.kind,
                    difficulty=seat_def.difficulty,
                    filtered=filtered,
                    note=T3_STAGED_NOTE if item.may_implement else None,
                    staged=item.may_implement,
                    specialist_picks=_specialist_pick_rows(usable, None, answer.probabilities),
                    probabilities=answer.probabilities,
                    decider=decider,
                    direction_difficulties=direction_difficulties,
                ),
            )
        )
    return chosen_list


def _target_model(model: str, listed: InstanceModels | None) -> str:
    """The saved model as the instance's own list spells it, so T3 accepts the target."""
    if listed is None:
        return model
    try:
        adapter = get_adapter(listed.driver)
    except ValueError:
        return model  # a driver AgentNave has no adapter for takes one spelling
    return listed_spelling(adapter, model, listed.slugs)


def _build_item_payload(
    item: T3RecommendTask,
    resolved: _Outcome,
    *,
    target_model: Callable[[T3Candidate], str],
    randomize: bool,
    randrange: Callable[[int], int] | None,
    implementers: Sequence[Implementer] = (),
    prefer_family: bool = True,
) -> tuple[T3RecommendItemPayload, list[T3Candidate]]:
    summary = seat_picks.summarize(item.task)
    if isinstance(resolved, _ReviewDepthOutcome):
        return {"task": summary, "status": "review_depth", "review": resolved.review}, []
    if isinstance(resolved, _Unavailable):
        payload: T3RecommendItemPayload = {
            "task": summary,
            "status": "unavailable",
            "reason": resolved.reason,
        }
        if resolved.bot_id is not None:
            payload["bot"] = resolved.bot_id
        if resolved.bot_name is not None:
            payload["bot_name"] = resolved.bot_name
        if resolved.seat_id is not None:
            payload["seat"] = resolved.seat_id
        if resolved.role is not None:
            payload["role"] = resolved.role
        if resolved.earliest_reset is not None:
            payload["earliest_reset_at"] = format_utc(resolved.earliest_reset)
        if resolved.note is not None:
            payload["note"] = resolved.note
        return payload, []
    if isinstance(resolved, _RemotePeerBossSelection):
        zh = chinese_task(item.task)
        suffix = T3_REMOTE_PEER_BOSS_ZH if zh else T3_REMOTE_PEER_BOSS_SUFFIX
        if item.access == "read":
            if resolved.staged:
                extra = T3_STAGED_ZH if zh else T3_STAGED_READ_ONLY_INSTRUCTIONS
            else:
                extra = READ_ONLY_ZH if zh else READ_ONLY_INSTRUCTIONS
            suffix += " " + extra
        payload = {
            "task": summary,
            "status": "selected",
            "clientRequestId": str(uuid.uuid4()),
            "brief_suffix": suffix,
        }
        return payload, []
    if isinstance(resolved, _SpecialistSelection):
        payload = {
            "task": summary,
            "status": "selected",
            "bot": resolved.bot.id,
            "role": resolved.bot.name or resolved.bot.id,
            "start_bot": {"bot": resolved.bot.id, "access": item.access},
        }
        if resolved.bot.name:
            payload["bot_name"] = resolved.bot.name
        if resolved.note:
            payload["note"] = resolved.note
        return payload, []
    image = resolved.kind == IMAGE_KIND
    review = resolved.kind == "review"
    # Image and review seats are never drawn: a later candidate only stands in when an earlier
    # one is unusable (ADR-0093). Reviewers of another family than the implementers' go first,
    # in the saved order within each group, unless the user turned that off (ADR-0172).
    avoid = families(implementers) if prefer_family else frozenset[str]()
    ordered = (
        family_first(resolved.filtered.usable, target_model, avoid)
        if image or review
        else order_candidates(resolved.filtered.usable, randomize=randomize, randrange=randrange)
    )
    candidates_payload: list[T3TargetCandidatePayload] = [
        {
            "target": {
                "providerInstanceId": cand.instance,
                "model": target_model(cand),
                "options": {opt.id: opt.value for opt in cand.options},
            }
        }
        for cand in ordered
    ]
    if review:
        for entry, cand in zip(candidates_payload, ordered, strict=True):
            entry["family_relation"] = relation_to(target_model(cand), implementers)
    payload = {
        "task": summary,
        "status": "selected",
        "seat": resolved.seat_id,
        "role": resolved.role,
        "candidates": candidates_payload,
        "clientRequestId": str(uuid.uuid4()),
    }
    if resolved.difficulty is not None:
        payload["difficulty"] = resolved.difficulty
    if review:
        payload["review_family"] = review_family(
            target_model(ordered[0]), implementers, prefer=prefer_family
        )
    zh = chinese_task(item.task)
    if item.swarm_role == "sub_boss":
        suffix = T3_SUB_BOSS_ZH if zh else T3_SUB_BOSS_SUFFIX
    else:
        suffix = T3_CHILD_ZH if zh else T3_CHILD_IDENTITY_SUFFIX
    if item.access == "read":
        if resolved.staged:
            extra = T3_STAGED_ZH if zh else T3_STAGED_READ_ONLY_INSTRUCTIONS
        else:
            extra = READ_ONLY_ZH if zh else READ_ONLY_INSTRUCTIONS
        suffix += " " + extra
    elif image:
        suffix += " " + (T3_IMAGE_ZH if zh else T3_IMAGE_BRIEF_SUFFIX)
    payload["brief_suffix"] = suffix
    notes: list[str] = []
    if resolved.note:
        notes.append(resolved.note)
    if (
        item.swarm_role == "sub_boss"
        and item.seat is None
        and (
            note := seat_recommendation.sub_boss_note(
                resolved.difficulty, resolved.direction_difficulties
            )
        )
    ):
        notes.append(note)
    if item.swarm_role == "sub_boss" and item.seat is None and resolved.kind == "explorer":
        notes.append(LEAD_EXPLORER_NOTE)
    if resolved.filtered.excluded:
        notes.append(
            f"Skipped {len(resolved.filtered.excluded)} unavailable candidate(s): "
            + _format_exclusions(resolved.filtered.excluded)
            + "."
        )
    if notes:
        payload["note"] = " ".join(notes)
    return payload, ordered


async def _implementers(
    names: Sequence[str],
    find: Callable[[Sequence[str]], Awaitable[list[Implementer]]] | None,
) -> list[Implementer]:
    if find is None:
        return [Implementer(name, "caller") for name in names]
    try:
        return await find(names)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


async def recommend_t3_seats(
    tasks: Sequence[T3RecommendTask],
    doc: T3SeatsFile,
    *,
    probe_instance: Callable[[str, str], InstanceAvailability] | None = None,
    read_models: Callable[[str], InstanceModels | None] | None = None,
    randrange: Callable[[int], int] | None = None,
    host_obj: Host | None = None,
    excluded: frozenset[str] = frozenset(),
    child: bool = False,
    find_implementers: Callable[[Sequence[str]], Awaitable[list[Implementer]]] | None = None,
) -> T3RecommendSeatPayload:
    """Core T3 seat recommendation across 1-8 tasks (jointly evaluates T3 seats & local specialists)."""
    for item in tasks:
        _validate_t3_task(item, child=child)
    effective_host = host_obj if host_obj is not None else Host(name=None, source="unknown")
    # Judging a review depth needs no seat table: its own switch decides, not the picker.
    has_local = any(not item.remote and item.review is None for item in tasks)
    if has_local:
        try:
            catalog = read_seats()
            decision = catalog.picker == "decision"
            discoverable_bots = list_discoverable_bots() if auto_specialists_enabled() else []
        except ValueError as exc:
            raise ToolError(f"config_error: {exc}") from None
        randomize = catalog.random_candidates
    else:
        decision = False
        discoverable_bots = []
        randomize = False

    t3_slots_cache: dict[ReviewSlot, T3SlotConfig] | None = None

    def load_t3_slots() -> dict[ReviewSlot, T3SlotConfig]:
        nonlocal t3_slots_cache
        if t3_slots_cache is None:
            t3_slots_cache = _t3_review_slots(doc)
        return t3_slots_cache

    if any(item.review is not None for item in tasks):
        try:
            seat_recommendation.check_review_depth(None)
        except seat_recommendation.RecommendationError as exc:
            raise ToolError(f"{exc.code}: {exc.message}") from None
    prefer_family = True
    if any(resolve_review_slot_name(item.seat) is not None for item in tasks):
        try:
            prefer_family = prefer_different_family()
        except MemberFileError as exc:
            raise ToolError(f"config_error: {exc}") from None
    if has_local and not decision:
        missing = [
            item
            for item in tasks
            if not item.remote
            and item.review is None
            and ((item.seat is None and item.bot is None) or item.seat == "auto")
        ]
        if missing:
            raise _seat_required_error(missing, doc, _t3_review_slots_or_empty(doc), child=child)
    listings: dict[str, InstanceModels | None] = {}
    reader = instance_models if read_models is None else read_models

    def spelled(instance: str, model: str) -> str:
        if instance not in listings:
            listings[instance] = reader(instance)
        return _target_model(model, listings[instance])

    def target_model(candidate: T3Candidate) -> str:
        return spelled(candidate.instance, candidate.model)

    cache: dict[tuple[str, str], InstanceAvailability] = {}
    base_probe: Callable[[str, str], InstanceAvailability] | None = (
        (probe_for() if probe_instance is None else probe_instance) if has_local else None
    )

    def probe(instance: str, model: str) -> InstanceAvailability:
        # Quota windows name the model as the instance lists it, like the target T3 receives.
        assert base_probe is not None
        if (instance, model) not in cache:
            cache[instance, model] = base_probe(instance, spelled(instance, model))
        return cache[instance, model]

    seats_by_id = {seat.id: seat for seat in doc.seats}
    seats_by_name = {t3_seat_name(seat): seat for seat in doc.seats}
    resolved: list[_Outcome | None] = [None] * len(tasks)
    pending: list[tuple[int, T3RecommendTask, dict[str, _JointOption]]] = []
    considered: dict[int, tuple[_Considered, ...]] = {}
    implementers: dict[int, list[Implementer]] = {}
    for index, item in enumerate(tasks):
        if item.implementers is not None:
            implementers[index] = await _implementers(item.implementers, find_implementers)
    depths = await asyncio.gather(
        *(decide_depth(item.task, item.review) for item in tasks if item.review is not None)
    )
    remaining_depths = iter(depths)
    for index, item in enumerate(tasks):
        if item.review is not None:
            resolved[index] = _ReviewDepthOutcome(next(remaining_depths))
            continue
        if item.remote:
            considered[index] = ()
            resolved[index] = _RemotePeerBossSelection(
                staged=item.access == "read" and item.may_implement
            )
            continue
        if item.bot is not None:
            considered[index] = ()
            resolved[index] = _resolve_explicit_specialist(
                item, host_obj=effective_host, excluded=excluded
            )
            continue
        if item.seat is not None:
            resolved[index] = _resolve_explicit_seat(
                item, doc, seats_by_name, seats_by_id, load_t3_slots, probe, child=child
            )
            continue
        staged = item.access == "read" and item.may_implement
        allow_images = not child and item.swarm_role != "sub_boss"
        usable_t3, unavailable_t3, considered[index] = _auto_candidates_for_access(
            item.access, doc, probe, staged=staged, allow_images=allow_images
        )
        spec_opts = (
            specialist_options(discoverable_bots, effective_host, excluded)
            if item.swarm_role != "sub_boss" and discoverable_bots
            else {}
        )
        if item.swarm_role == "sub_boss":
            eligible = seat_recommendation.sub_boss_seats(
                seats_by_name, worker_enabled=any(seat.kind == "worker" for seat in doc.seats)
            )
            usable_t3 = {name: pair for name, pair in usable_t3.items() if name in eligible}
            if not usable_t3:
                resets = [
                    filtered.earliest_reset
                    for name, _, _, filtered in considered[index]
                    if not filtered.usable
                    and filtered.earliest_reset is not None
                    and name in eligible
                ]
                reason = (
                    "No usable medium or hard T3 seat can be dispatched for sub_boss "
                    "(easy seats are excluded from automatic sub_boss selection)."
                )
                resolved[index] = _Unavailable(
                    reason=f"{reason} {T3_STAGED_NOTE}" if staged else reason,
                    earliest_reset=min(resets) if resets else None,
                    seats=considered[index],
                )
                continue
        elif not usable_t3 and not spec_opts:
            assert unavailable_t3 is not None
            resolved[index] = unavailable_t3
            continue
        joint: dict[str, _JointOption] = {
            seat_name: _T3OptionEntry(seat_def, filtered)
            for seat_name, (seat_def, filtered) in usable_t3.items()
        }
        if item.swarm_role == "sub_boss" and all(
            seat.kind == "custom" for seat, _ in usable_t3.values()
        ):
            reason = seat_recommendation.NO_LEAD_MATCH
            joint[seat_recommendation.NO_SPECIALIST_MATCH_KEY] = _T3NoMatchEntry(
                reason=f"{reason} {T3_STAGED_NOTE}" if staged else reason
            )
        joint.update(spec_opts)
        if spec_opts and not usable_t3:
            assert unavailable_t3 is not None
            joint[seat_recommendation.NO_SPECIALIST_MATCH_KEY] = _T3NoMatchEntry(
                reason=unavailable_t3.reason,
                earliest_reset=unavailable_t3.earliest_reset,
            )
        if len(joint) == 1:
            public_name, only_opt = next(iter(joint.items()))
            assert isinstance(only_opt, _T3OptionEntry)
            seat_def, filtered = only_opt.seat, only_opt.filtered
            single_note = (
                "Only one usable non-image seat is available; the decision model was not "
                f"called. {T3_STAGED_NOTE}"
                if staged
                else "Only one usable seat is available; the decision model was not called."
            )
            resolved[index] = _Selection(
                seat_id=public_name,
                role=seat_def.role,
                kind=seat_def.kind,
                difficulty=seat_def.difficulty,
                filtered=filtered,
                note=single_note,
                staged=staged,
                seats=considered[index],
                direction_difficulties=(
                    frozenset({seat_def.difficulty})
                    if seat_def.difficulty is not None
                    else frozenset()
                ),
            )
        else:
            pending.append((index, item, joint))
    pick_ids: dict[int, str] = {}
    if pending:

        def started(decider: tuple[str, str]) -> None:
            for index, item, usable in pending:
                pick_ids[index] = _record_start(
                    effective_host.name,
                    item,
                    considered[index],
                    decider,
                    lambda c: listings.get(c.instance),
                    extra_seats=_specialist_pick_rows(usable, None, None),
                )

        try:
            chosen_items = await _run_decision_batch(pending, started, len(tasks) > 1)
        except _DecisionFailed as exc:
            # The call fails as a whole: every pick that started ends, not only the one at fault.
            for index, item, usable in pending if pick_ids else exc.pending:
                _record_failure(
                    effective_host.name,
                    item,
                    considered[index],
                    exc,
                    lambda c: listings.get(c.instance),
                    pick_ids.get(index),
                    extra_seats=_specialist_pick_rows(usable, None, None),
                )
            raise _decision_failure_error(exc.code, exc.message, exc.pending) from None
        for index, chosen in chosen_items:
            resolved[index] = replace(chosen, seats=considered[index])
    results: list[T3RecommendItemPayload] = []
    for index, (item, outcome) in enumerate(zip(tasks, resolved, strict=True)):
        outcome = cast(_Outcome, outcome)
        entry, ordered = _build_item_payload(
            item,
            outcome,
            target_model=target_model,
            randomize=randomize,
            randrange=randrange,
            implementers=implementers.get(index, ()),
            prefer_family=prefer_family,
        )
        results.append(entry)
        if not isinstance(outcome, _RemotePeerBossSelection | _ReviewDepthOutcome):
            _record(
                effective_host.name,
                item,
                outcome,
                ordered,
                lambda c: listings.get(c.instance),
                pick_ids.get(index),
            )
    any_t3_selected = any("candidates" in entry for entry in results)
    any_remote_selected = any(isinstance(outcome, _RemotePeerBossSelection) for outcome in resolved)
    any_specialist_selected = any("start_bot" in entry for entry in results)
    depth_items = [entry["review"] for entry in results if "review" in entry]
    if not (any_t3_selected or any_remote_selected or any_specialist_selected or depth_items):
        next_text = T3_ALL_UNAVAILABLE_NEXT
    else:
        parts: list[str] = []
        if any_t3_selected:
            t3_part = T3_RECOMMEND_NEXT
            any_staged = any(
                isinstance(outcome, _Selection) and outcome.staged for outcome in resolved
            )
            any_write = any(
                isinstance(outcome, _Selection) and item.access == "write"
                for item, outcome in zip(tasks, resolved, strict=True)
            )
            if any_staged:
                t3_part += T3_STAGED_NEXT
            if any_write or any_staged:
                t3_part += T3_WRITE_NEXT
            parts.append(t3_part)
        if any_remote_selected:
            parts.append(T3_REMOTE_PEER_BOSS_NEXT)
        if any_specialist_selected:
            parts.append(T3_CHILD_SPECIALIST_NEXT if child else T3_SPECIALIST_NEXT)
        if any(found["depth"] != "waived" for found in depth_items):
            parts.append(T3_REVIEW_DEPTH_NEXT)
        if any(found["depth"] == "waived" for found in depth_items):
            parts.append(REVIEW_WAIVED_NEXT)
        next_text = " ".join(parts)
    distinct_suffixes = {entry["brief_suffix"] for entry in results if "brief_suffix" in entry}
    shared_suffix: str | None = None
    if len(distinct_suffixes) == 1 and not any_specialist_selected:
        shared_suffix = next(iter(distinct_suffixes))
        for entry in results:
            entry.pop("brief_suffix", None)
    payload: T3RecommendSeatPayload = {
        "results": results,
        "next": next_text,
    }
    if shared_suffix is not None:
        payload["brief_suffix"] = shared_suffix
    return payload


def _record(
    host: str | None,
    item: T3RecommendTask,
    outcome: _Selection | _SpecialistSelection | _Unavailable,
    ordered: Sequence[T3Candidate],
    listing: Callable[[T3Candidate], InstanceModels | None],
    pick_id: str | None,
) -> None:
    """One seat-pick line for this item (ADR-0150); pick_id ends its `running` line."""
    picked: str | None = None
    decider = outcome.decider
    probabilities = outcome.probabilities
    extra_seats = outcome.specialist_picks
    if isinstance(outcome, _Selection):
        picked = outcome.seat_id
    elif isinstance(outcome, _SpecialistSelection):
        picked = f"bot:{outcome.bot.id}"
    t3_seats = t3_seat_picks.seats(
        [(name, role, kind, f.candidates, f.excluded) for name, role, kind, f in outcome.seats],
        picked if isinstance(outcome, _Selection) else None,
        ordered,
        probabilities,
        listing,
    )
    seat_picks.append(
        host=host,
        mode="t3",
        access=item.access,
        task=item.task,
        decider=decider,
        outcome="picked" if picked is not None else "unavailable",
        seats=[*t3_seats, *extra_seats],
        picked=picked,
        pick_id=pick_id,
    )


def _record_start(
    host: str | None,
    item: T3RecommendTask,
    seats: Sequence[_Considered],
    decider: tuple[str, str],
    listing: Callable[[T3Candidate], InstanceModels | None],
    *,
    extra_seats: Sequence[seat_picks.PickSeat] = (),
) -> str:
    """The `running` line of an item the decision model is about to judge."""
    considered = [(name, role, kind, f.candidates, f.excluded) for name, role, kind, f in seats]
    return seat_picks.append(
        host=host,
        mode="t3",
        access=item.access,
        task=item.task,
        decider=decider,
        outcome="running",
        seats=[*t3_seat_picks.seats(considered, None, (), None, listing), *extra_seats],
    )


def _record_failure(
    host: str | None,
    item: T3RecommendTask,
    seats: Sequence[_Considered],
    failed: _DecisionFailed,
    listing: Callable[[T3Candidate], InstanceModels | None],
    pick_id: str | None,
    *,
    extra_seats: Sequence[seat_picks.PickSeat] = (),
) -> None:
    considered = [(name, role, kind, f.candidates, f.excluded) for name, role, kind, f in seats]
    seat_picks.append(
        host=host,
        mode="t3",
        access=item.access,
        task=item.task,
        decider=failed.decider,
        outcome="failed",
        seats=[*t3_seat_picks.seats(considered, None, (), None, listing), *extra_seats],
        error=(failed.code, failed.message),
        pick_id=pick_id,
    )


def _unavailable_reason(
    candidates: Sequence[T3Candidate], probe: Callable[[str, str], InstanceAvailability]
) -> T3UnavailableReason | None:
    if not candidates:
        return T3UnavailableReason(reason="no candidates configured")
    filtered = _filter_candidates(candidates, probe)
    if filtered.usable:
        return None
    return T3UnavailableReason(
        reason=_format_exclusions(filtered.excluded),
        resets_at=format_utc(filtered.earliest_reset)
        if filtered.earliest_reset is not None
        else None,
    )


def catalog_t3_seats(
    doc: T3SeatsFile,
    *,
    mode: T3OrchestrationMode,
    probe_instance: Callable[[str, str], InstanceAvailability] | None = None,
    child: bool = False,
) -> T3RecommendSeatPayload:
    """Return configured T3 task seats, review roles, and public specialist summaries."""
    try:
        catalog = read_seats()
    except MemberFileError as exc:
        raise ToolError(f"config_error: {exc}") from None
    cache: dict[tuple[str, str], InstanceAvailability] = {}
    base_probe = probe_for() if probe_instance is None else probe_instance

    def probe(instance: str, model: str) -> InstanceAvailability:
        if (instance, model) not in cache:
            cache[instance, model] = base_probe(instance, model)
        return cache[instance, model]

    grouped_entries: list[T3SeatGroupEntry] = []
    group_index: dict[tuple[str, str, str, Literal["read", "write"]], int] = {}
    for seat in doc.seats:
        if child and seat.kind == IMAGE_KIND:
            continue
        seat_name = t3_seat_name(seat)
        unavail = _unavailable_reason(seat.candidates, probe)
        desc = None if seat.description == seat.role else seat.description
        if seat.kind == IMAGE_KIND or seat.difficulty is None:
            grouped_entries.append(
                T3SeatGroupEntry(
                    kind="image" if seat.kind == IMAGE_KIND else None,
                    role=seat.role,
                    description=desc,
                    access=seat.access,
                    seat=seat_name,
                    available=False if unavail is not None else None,
                    reason=unavail.reason if unavail is not None else None,
                    resets_at=unavail.resets_at if unavail is not None else None,
                )
            )
            continue
        group_key = (seat.kind, seat.role, seat.description, seat.access)
        idx = group_index.get(group_key)
        if idx is None:
            entry = T3SeatGroupEntry(
                role=seat.role,
                description=desc,
                access=seat.access,
                seats={seat.difficulty: seat_name},
                unavailable={seat.difficulty: unavail} if unavail is not None else None,
            )
            group_index[group_key] = len(grouped_entries)
            grouped_entries.append(entry)
        else:
            existing = grouped_entries[idx]
            assert existing.seats is not None
            existing.seats[seat.difficulty] = seat_name
            if unavail is not None:
                if existing.unavailable is None:
                    existing.unavailable = {}
                existing.unavailable[seat.difficulty] = unavail

    review_items: list[T3ReviewCatalogItem] = []
    review_error: str | None = None
    try:
        t3_slots = resolve_t3_slots(doc)
    except MemberFileError as exc:
        review_error = str(exc)
    else:
        for slot in REVIEW_SLOTS:
            slot_cfg = t3_slots[slot]
            if not slot_cfg.candidates:
                review_items.append(
                    T3ReviewUnavailable(
                        slot=slot,
                        reason=not_configured_message(slot, t3=True),
                    )
                )
            else:
                unavail = _unavailable_reason(slot_cfg.candidates, probe)
                if unavail is None:
                    review_items.append(slot)
                else:
                    review_items.append(
                        T3ReviewUnavailable(
                            slot=slot,
                            reason=unavail.reason,
                            resets_at=unavail.resets_at,
                        )
                    )
    bots_doc, bots_error = offered_bots()
    listed_bots = [
        BotSummary.from_config(bot)
        for bot in (bots_doc.bots if bots_doc is not None else ())
        if bot.id != STEWARD_BOT_ID
    ]
    payload: T3RecommendSeatPayload = {
        "mode": mode,
        "picker": catalog.picker,
        "random_candidates": catalog.random_candidates,
        "seats": grouped_entries,
        "review_settings": review_settings_status().model_dump(exclude_none=True),
        "next": T3_CHILD_CATALOG_NEXT if child else T3_CATALOG_NEXT,
    }
    if review_items:
        payload["review"] = review_items
    if listed_bots:
        payload["bots"] = listed_bots
    if bots_error is not None:
        payload["bots_error"] = bots_error
    if review_error is not None:
        payload["review_error"] = review_error
    return payload


def normalize_t3_recommend_args(arguments: dict[str, Any]) -> dict[str, Any]:
    """Accept legacy `{task, access[, seat][, bot][, remote][, may_implement][, swarm_role][, review][, implementers][, manager_session_id]}` as a single-item tasks list in T3."""
    if "tasks" in arguments or not ("task" in arguments or "access" in arguments):
        return arguments
    if set(arguments) - {
        "task",
        "access",
        "seat",
        "bot",
        "remote",
        "may_implement",
        "swarm_role",
        "review",
        "implementers",
        "manager_session_id",
    }:
        return arguments
    one: dict[str, Any] = {}
    for key in (
        "task",
        "access",
        "seat",
        "bot",
        "remote",
        "may_implement",
        "swarm_role",
        "review",
        "implementers",
    ):
        if key in arguments:
            one[key] = arguments[key]
    normalized: dict[str, Any] = {"tasks": [one]}
    if "manager_session_id" in arguments:
        normalized["manager_session_id"] = arguments["manager_session_id"]
    return normalized
