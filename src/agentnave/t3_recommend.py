"""T3 Code seat recommendation and candidate ordering (ADR-0121)."""

from __future__ import annotations

import random
import sys
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Annotated, Any, Literal, NotRequired, TypedDict, cast

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field

from agentnave import seat_picks, seat_recommendation, t3_seat_picks
from agentnave.adapters import get_adapter
from agentnave.adapters.base import listed_spelling
from agentnave.core import READ_ONLY_INSTRUCTIONS
from agentnave.decision_model import DecisionError
from agentnave.decision_seats import DecisionSeatsFileError, read_decision_seats
from agentnave.members import MemberFileError, ReviewRole, ReviewSlot
from agentnave.orchestration_roles import IMAGE_KIND, CustomSeatDifficulty, StrictModel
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
from agentnave.t3_cache import (
    InstanceAvailability,
    InstanceModels,
    format_utc,
    instance_models,
    probe_for,
)
from agentnave.t3_seats import (
    T3Candidate,
    T3Option,
    T3OrchestrationMode,
    T3Seat,
    T3SeatsFile,
    t3_seat_name,
)

MAX_T3_TASKS = 8

T3_CHILD_IDENTITY_SUFFIX = (
    "You are a T3 Code delegated child thread. Complete only your assigned task and report "
    "to the parent. Do not dispatch, hold meetings or hand over. Stay within the brief. "
    "If evidence is missing, report where you looked and finish what you can within scope."
)

T3_STAGED_NOTE = (
    "access=read staged investigation (may continue into implementation in the same child "
    "thread), so a non-image writable seat was chosen; this first turn stays read-only."
)

T3_STAGED_READ_ONLY_INSTRUCTIONS = (
    "This first turn is a read-only investigation: leave files unchanged and do not commit, "
    "push, send messages, or post comments until a follow-up message from the parent thread "
    "explicitly authorizes edits and their scope. Feel free to read files and run read-only "
    "commands and tests, including any caches and temporary files they create."
)

T3_IMAGE_BRIEF_SUFFIX = (
    "Generate the image with your own image tool or your native image-generation subagent; using "
    "that native subagent is allowed here. Never draw it with code or another substitute. Copy the "
    "finished file to the output path given above, keeping the real file extension, and report the "
    "final absolute path and pixel size. If you cannot generate images, say so and stop."
)

T3_RECOMMEND_NEXT = (
    "For each selected item, call delegate_task with its first target and clientRequestId verbatim. "
    "Append brief_suffix. Switch only if (1) T3 rejects the target or options and creates no task: "
    "reuse the same clientRequestId, or (2) the task ends with an explicit quota or usage limit: "
    "use a new clientRequestId once a failed write worktree is clean or safe to continue. "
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

T3_ALL_UNAVAILABLE_NEXT = (
    "Nothing was started and no item has a usable T3 candidate right now. Tell the user the "
    "reasons and earliest reset times; do not substitute built-in subagents or start_agent."
)


def new_rng() -> random.Random:
    """Random generator factory for candidate shuffling; tests may replace this."""
    return random.Random()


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
                "(review-main, review-quick, review-verify). Required in split/custom "
                "modes; optional in decision mode (skips decision model)."
            ),
        ),
    ] = None
    may_implement: Annotated[
        bool,
        Field(
            description=(
                "Only for access='read': set true when this investigation may continue into "
                "implementation in the same child thread, so selection picks a non-image writable "
                "seat while keeping this first turn read-only."
            ),
        ),
    ] = False


class T3CandidateStatus(StrictModel):
    instance: str
    model: str
    options: list[T3Option] = Field(default_factory=list[T3Option])
    available: bool
    reason: str | None = None
    resets_at: str | None = None


class T3SeatStatus(StrictModel):
    kind: str
    role: str
    description: str
    access: Literal["read", "write"]
    difficulty: CustomSeatDifficulty | None = None
    candidates: list[T3CandidateStatus] = Field(default_factory=list[T3CandidateStatus])
    available: Literal[False] | None = None
    reason: str | None = None


class T3ReviewRoleStatus(StrictModel):
    configured: bool = True
    source: Literal["review-slots.json", "t3-seats.json", "not_configured"] = "t3-seats.json"
    inherited_from: ReviewSlot | None = None
    derived_from: ReviewRole | None = None
    candidates: list[T3CandidateStatus] = Field(default_factory=list[T3CandidateStatus])
    available: Literal[False] | None = None
    reason: str | None = None


class T3TargetOptionPayload(TypedDict):
    id: str
    value: str


class T3TargetPayload(TypedDict):
    providerInstanceId: str
    model: str
    options: list[T3TargetOptionPayload]


class T3TargetCandidatePayload(TypedDict):
    target: T3TargetPayload


class T3RecommendItemPayload(TypedDict):
    task: str
    status: Literal["selected", "unavailable"]
    seat: NotRequired[str]
    role: NotRequired[str]
    difficulty: NotRequired[CustomSeatDifficulty]
    candidates: NotRequired[list[T3TargetCandidatePayload]]
    clientRequestId: NotRequired[str]
    brief_suffix: NotRequired[str]
    note: NotRequired[str]
    reason: NotRequired[str]
    earliest_reset_at: NotRequired[str]


class T3RecommendSeatPayload(TypedDict):
    results: NotRequired[list[T3RecommendItemPayload]]
    mode: NotRequired[T3OrchestrationMode]
    random_candidates: NotRequired[bool]
    seats: NotRequired[dict[str, T3SeatStatus]]
    review: NotRequired[dict[ReviewSlot, T3ReviewRoleStatus]]
    review_error: NotRequired[str]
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
    note: str | None = None
    staged: bool = False
    seats: tuple[_Considered, ...] = ()
    probabilities: Mapping[str, float] | None = None
    decider: tuple[str, str] | None = None


@dataclass(frozen=True)
class _Unavailable:
    reason: str
    earliest_reset: datetime | None = None
    seat_id: str | None = None
    role: str | None = None
    note: str | None = None
    seats: tuple[_Considered, ...] = ()


class _DecisionFailed(Exception):
    """The decision call failed for these pending items; the whole recommendation fails."""

    def __init__(
        self,
        code: str,
        message: str,
        pending: Sequence[tuple[int, T3RecommendTask, dict[str, tuple[T3Seat, _CandidateFilter]]]],
        decider: tuple[str, str] | None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.pending = pending
        self.decider = decider


def _decision_config() -> seat_recommendation.DecisionModelConfig:
    try:
        doc = read_decision_seats()
    except DecisionSeatsFileError as exc:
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
    used_first: set[tuple[str, str]],
    rng: random.Random | None = None,
) -> list[T3Candidate]:
    """Order usable candidates: keep saved order when off; shuffle and avoid first-slot duplicates when on."""
    ordered = list(candidates)
    if not randomize or not ordered:
        return ordered
    (rng or new_rng()).shuffle(ordered)
    fresh = next(
        (idx for idx, cand in enumerate(ordered) if (cand.instance, cand.model) not in used_first),
        None,
    )
    if fresh is not None and fresh > 0:
        ordered.insert(0, ordered.pop(fresh))
    used_first.add((ordered[0].instance, ordered[0].model))
    return ordered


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
    """Whether `seat` is a non-image writable task seat usable for a staged investigation."""
    return seat.access == "write" and seat.kind != IMAGE_KIND and bool(seat.candidates)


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
    mode: T3OrchestrationMode,
    t3_slots: Mapping[ReviewSlot, T3SlotConfig],
) -> ToolError:
    needed_kinds = list(dict.fromkeys((item.access, item.may_implement) for item in missing))
    buckets: list[str] = []
    for access, staged in needed_kinds:
        if staged:
            entries = [_seat_choice_label(seat) for seat in doc.seats if _is_staged_candidate(seat)]
            label = "access=read (may_implement=true, non-image writable seats)"
        else:
            entries = [
                _seat_choice_label(seat)
                for seat in doc.seats
                if seat.access == access and seat.candidates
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
        f"seat_required: In {mode} mode, pass explicit seat on every item (the decision model is "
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
            "may_implement=true; choose a non-image writable task seat instead."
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


def _resolve_explicit_seat(
    item: T3RecommendTask,
    doc: T3SeatsFile,
    seats_by_name: Mapping[str, T3Seat],
    seats_by_id: Mapping[str, T3Seat],
    load_t3_slots: Callable[[], dict[ReviewSlot, T3SlotConfig]],
    probe: Callable[[str, str], InstanceAvailability],
) -> _Selection | _Unavailable:
    assert item.seat is not None
    seat_name = item.seat
    if resolved_slot := resolve_review_slot_name(seat_name):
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
    staged = False
    if item.access == "read":
        if seat_def.kind == IMAGE_KIND:
            raise ToolError(
                f"Image generation seat {seat_name!r} requires access='write' and cannot be used "
                "for access='read' or may_implement investigations."
            )
        if item.may_implement and seat_def.access != "write":
            raise ToolError(
                f"T3 seat {seat_name!r} has access='read', not a writable seat required for "
                "may_implement=true; choose a non-image writable task seat instead."
            )
        staged = seat_def.access == "write"
    elif seat_def.access != item.access:
        raise ToolError(
            f"T3 seat {seat_name!r} has access={seat_def.access!r}, not {item.access!r}."
        )
    if not seat_def.candidates:
        same_access = [
            _seat_label(s)
            for s in doc.seats
            if (_is_staged_candidate(s) if staged else (s.access == item.access and s.candidates))
        ]
        access_label = "non-image writable" if staged else f"access={item.access}"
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
                    reason="No configured non-image writable T3 task seat is available. "
                    + T3_STAGED_NOTE
                ),
                (),
            )
    else:
        matching = [seat for seat in doc.seats if seat.access == access and seat.candidates]
        if not matching:
            return {}, _Unavailable(reason=f"No configured T3 task seat has access={access}."), ()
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
                "No non-image writable T3 seat has a usable candidate right now. Unavailable: "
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


def _decision_failure_error(
    code: str,
    message: str,
    pending: Sequence[tuple[int, T3RecommendTask, dict[str, tuple[T3Seat, _CandidateFilter]]]],
) -> ToolError:
    by_access: dict[str, list[str]] = {}
    for _, item, usable in pending:
        key = "write (may_implement)" if item.may_implement else item.access
        bucket = by_access.setdefault(key, [])
        for seat_name in usable:
            if seat_name not in bucket:
                bucket.append(seat_name)
    available_text = "; ".join(
        f"{access}=[{', '.join(names)}]" for access, names in by_access.items()
    )
    return ToolError(
        f"{code}: {message} Available usable seats: {available_text}. "
        "Retry recommend_seat with an explicit seat."
    )


async def _run_decision_batch(
    pending: Sequence[tuple[int, T3RecommendTask, dict[str, tuple[T3Seat, _CandidateFilter]]]],
    started: Callable[[tuple[str, str]], None],
) -> list[tuple[int, _Selection]]:
    """started: called with the decider right before the decision model is asked."""
    questions: list[seat_recommendation.SeatQuestion] = [
        (
            seat_recommendation.task_text(item.task, item.access, staged=item.may_implement),
            {
                seat_name: seat_recommendation.describe(seat)
                for seat_name, (seat, _) in usable.items()
            },
        )
        for _, item, usable in pending
    ]
    decider: tuple[str, str] | None = None
    try:
        config = _decision_config()
        decider = (config.provider, config.model)
        started(decider)
        answers = await seat_recommendation.decide_seats(config, questions, batch=True)
    except seat_recommendation.RecommendationError as exc:
        raise _DecisionFailed(exc.code, exc.message, pending, decider) from None
    chosen_list: list[tuple[int, _Selection]] = []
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
        seat_def, filtered = usable[answer.choice]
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
                    probabilities=answer.probabilities,
                    decider=decider,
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
    resolved: _Selection | _Unavailable,
    *,
    target_model: Callable[[T3Candidate], str],
    randomize: bool,
    used_first: set[tuple[str, str]],
    rng: random.Random,
) -> tuple[T3RecommendItemPayload, list[T3Candidate]]:
    summary = seat_picks.summarize(item.task)
    if isinstance(resolved, _Unavailable):
        payload: T3RecommendItemPayload = {
            "task": summary,
            "status": "unavailable",
            "reason": resolved.reason,
        }
        if resolved.seat_id is not None:
            payload["seat"] = resolved.seat_id
        if resolved.role is not None:
            payload["role"] = resolved.role
        if resolved.earliest_reset is not None:
            payload["earliest_reset_at"] = format_utc(resolved.earliest_reset)
        if resolved.note is not None:
            payload["note"] = resolved.note
        return payload, []
    image = resolved.kind == IMAGE_KIND
    # Image and review seats keep their saved order: a later candidate only stands in when an
    # earlier one is unusable (ADR-0093), so they are never shuffled and never reserve a first slot.
    ordered = (
        list(resolved.filtered.usable)
        if image or resolved.kind == "review"
        else order_candidates(
            resolved.filtered.usable, randomize=randomize, used_first=used_first, rng=rng
        )
    )
    candidates_payload: list[T3TargetCandidatePayload] = [
        {
            "target": {
                "providerInstanceId": cand.instance,
                "model": target_model(cand),
                "options": [{"id": opt.id, "value": opt.value} for opt in cand.options],
            }
        }
        for cand in ordered
    ]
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
    if item.access == "read":
        extra = T3_STAGED_READ_ONLY_INSTRUCTIONS if resolved.staged else READ_ONLY_INSTRUCTIONS
        payload["brief_suffix"] = f"{T3_CHILD_IDENTITY_SUFFIX} {extra}"
    elif image:
        payload["brief_suffix"] = f"{T3_CHILD_IDENTITY_SUFFIX} {T3_IMAGE_BRIEF_SUFFIX}"
    else:
        payload["brief_suffix"] = T3_CHILD_IDENTITY_SUFFIX
    notes: list[str] = []
    if resolved.note:
        notes.append(resolved.note)
    if resolved.filtered.excluded:
        notes.append(
            f"Skipped {len(resolved.filtered.excluded)} unavailable candidate(s): "
            + _format_exclusions(resolved.filtered.excluded)
            + "."
        )
    if notes:
        payload["note"] = " ".join(notes)
    return payload, ordered


async def recommend_t3_seats(
    tasks: Sequence[T3RecommendTask],
    doc: T3SeatsFile,
    *,
    mode: T3OrchestrationMode = "decision",
    probe_instance: Callable[[str, str], InstanceAvailability] | None = None,
    read_models: Callable[[str], InstanceModels | None] | None = None,
    rng: random.Random | None = None,
    host: str | None = None,
) -> T3RecommendSeatPayload:
    """Core T3 seat recommendation across 1-8 tasks."""
    for item in tasks:
        if item.may_implement and item.access != "read":
            raise ToolError(
                "may_implement=true is only valid with access='read' (use access='write' "
                "directly for immediate edits)."
            )
    t3_slots_cache: dict[ReviewSlot, T3SlotConfig] | None = None

    def load_t3_slots() -> dict[ReviewSlot, T3SlotConfig]:
        nonlocal t3_slots_cache
        if t3_slots_cache is None:
            t3_slots_cache = _t3_review_slots(doc)
        return t3_slots_cache

    if mode != "decision":
        missing = [item for item in tasks if item.seat is None]
        if missing:
            raise _seat_required_error(missing, doc, mode, _t3_review_slots_or_empty(doc))
    listings: dict[str, InstanceModels | None] = {}
    reader = instance_models if read_models is None else read_models

    def spelled(instance: str, model: str) -> str:
        if instance not in listings:
            listings[instance] = reader(instance)
        return _target_model(model, listings[instance])

    def target_model(candidate: T3Candidate) -> str:
        return spelled(candidate.instance, candidate.model)

    cache: dict[tuple[str, str], InstanceAvailability] = {}
    base_probe = probe_for() if probe_instance is None else probe_instance

    def probe(instance: str, model: str) -> InstanceAvailability:
        # Quota windows name the model as the instance lists it, like the target T3 receives.
        if (instance, model) not in cache:
            cache[instance, model] = base_probe(instance, spelled(instance, model))
        return cache[instance, model]

    seats_by_id = {seat.id: seat for seat in doc.seats}
    seats_by_name = {t3_seat_name(seat): seat for seat in doc.seats}
    resolved: list[_Selection | _Unavailable | None] = [None] * len(tasks)
    pending: list[tuple[int, T3RecommendTask, dict[str, tuple[T3Seat, _CandidateFilter]]]] = []
    considered: dict[int, tuple[_Considered, ...]] = {}
    for index, item in enumerate(tasks):
        if item.seat is not None:
            resolved[index] = _resolve_explicit_seat(
                item, doc, seats_by_name, seats_by_id, load_t3_slots, probe
            )
            continue
        staged = item.access == "read" and item.may_implement
        usable, unavailable, considered[index] = _auto_candidates_for_access(
            item.access, doc, probe, staged=staged
        )
        if unavailable is not None:
            resolved[index] = unavailable
        elif len(usable) == 1:
            public_name, (seat_def, filtered) = next(iter(usable.items()))
            single_note = (
                "Only one usable non-image writable seat is available; the decision model was not "
                f"called. {T3_STAGED_NOTE}"
                if staged
                else "Only one usable seat has this access; the decision model was not called."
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
            )
        else:
            pending.append((index, item, usable))
    pick_ids: dict[int, str] = {}
    if pending:

        def started(decider: tuple[str, str]) -> None:
            for index, item, _ in pending:
                pick_ids[index] = _record_start(
                    host, item, considered[index], decider, lambda c: listings.get(c.instance)
                )

        try:
            chosen_items = await _run_decision_batch(pending, started)
        except _DecisionFailed as exc:
            # The call fails as a whole: every pick that started ends, not only the one at fault.
            for index, item, _ in pending if pick_ids else exc.pending:
                _record_failure(
                    host,
                    item,
                    considered[index],
                    exc,
                    lambda c: listings.get(c.instance),
                    pick_ids.get(index),
                )
            raise _decision_failure_error(exc.code, exc.message, exc.pending) from None
        for index, chosen in chosen_items:
            resolved[index] = replace(chosen, seats=considered[index])
    effective_rng = new_rng() if rng is None else rng
    used_first: set[tuple[str, str]] = set()
    results: list[T3RecommendItemPayload] = []
    for index, (item, outcome) in enumerate(zip(tasks, resolved, strict=True)):
        outcome = cast(_Selection | _Unavailable, outcome)
        entry, ordered = _build_item_payload(
            item,
            outcome,
            target_model=target_model,
            randomize=doc.random_candidates,
            used_first=used_first,
            rng=effective_rng,
        )
        results.append(entry)
        _record(
            host, item, outcome, ordered, lambda c: listings.get(c.instance), pick_ids.get(index)
        )
    any_selected = any(entry["status"] == "selected" for entry in results)
    if not any_selected:
        next_text = T3_ALL_UNAVAILABLE_NEXT
    else:
        next_text = T3_RECOMMEND_NEXT
        any_staged = any(isinstance(outcome, _Selection) and outcome.staged for outcome in resolved)
        any_write = any(
            isinstance(outcome, _Selection) and item.access == "write"
            for item, outcome in zip(tasks, resolved, strict=True)
        )
        if any_staged:
            next_text += T3_STAGED_NEXT
        if any_write or any_staged:
            next_text += T3_WRITE_NEXT
    return {
        "results": results,
        "next": next_text,
    }


def _record(
    host: str | None,
    item: T3RecommendTask,
    outcome: _Selection | _Unavailable,
    ordered: Sequence[T3Candidate],
    listing: Callable[[T3Candidate], InstanceModels | None],
    pick_id: str | None,
) -> None:
    """One seat-pick line for this item (ADR-0150); pick_id ends its `running` line."""
    picked = outcome.seat_id if isinstance(outcome, _Selection) else None
    selection = outcome if isinstance(outcome, _Selection) else None
    seat_picks.append(
        host=host,
        mode="t3",
        access=item.access,
        task=item.task,
        decider=selection.decider if selection else None,
        outcome="picked" if picked is not None else "unavailable",
        seats=t3_seat_picks.seats(
            [(name, role, kind, f.candidates, f.excluded) for name, role, kind, f in outcome.seats],
            picked,
            ordered,
            selection.probabilities if selection else None,
            listing,
        ),
        picked=picked,
        pick_id=pick_id,
    )


def _record_start(
    host: str | None,
    item: T3RecommendTask,
    seats: Sequence[_Considered],
    decider: tuple[str, str],
    listing: Callable[[T3Candidate], InstanceModels | None],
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
        seats=t3_seat_picks.seats(considered, None, (), None, listing),
    )


def _record_failure(
    host: str | None,
    item: T3RecommendTask,
    seats: Sequence[_Considered],
    failed: _DecisionFailed,
    listing: Callable[[T3Candidate], InstanceModels | None],
    pick_id: str | None,
) -> None:
    considered = [(name, role, kind, f.candidates, f.excluded) for name, role, kind, f in seats]
    seat_picks.append(
        host=host,
        mode="t3",
        access=item.access,
        task=item.task,
        decider=failed.decider,
        outcome="failed",
        seats=t3_seat_picks.seats(considered, None, (), None, listing),
        error=(failed.code, failed.message),
        pick_id=pick_id,
    )


def _candidate_statuses(
    candidates: Sequence[T3Candidate], probe: Callable[[str, str], InstanceAvailability]
) -> tuple[list[T3CandidateStatus], Literal[False] | None, str | None]:
    if not candidates:
        return [], False, "no candidates configured"
    items: list[T3CandidateStatus] = []
    reasons: list[str] = []
    any_usable = False
    for cand in candidates:
        status = probe(cand.instance, cand.model)
        if status.available:
            any_usable = True
        else:
            reasons.append(f"{cand.instance}/{cand.model}: {status.reason or 'unavailable'}")
        items.append(
            T3CandidateStatus(
                instance=cand.instance,
                model=cand.model,
                options=list(cand.options),
                available=status.available,
                reason=status.reason,
                resets_at=format_utc(status.resets_at) if status.resets_at is not None else None,
            )
        )
    if any_usable:
        return items, None, None
    return items, False, "; ".join(reasons[:4])


def catalog_t3_seats(
    doc: T3SeatsFile,
    *,
    mode: T3OrchestrationMode,
    probe_instance: Callable[[str, str], InstanceAvailability] | None = None,
) -> T3RecommendSeatPayload:
    """Return configured T3 task seats and review roles without calling the decision model."""
    cache: dict[tuple[str, str], InstanceAvailability] = {}
    base_probe = probe_for() if probe_instance is None else probe_instance

    def probe(instance: str, model: str) -> InstanceAvailability:
        if (instance, model) not in cache:
            cache[instance, model] = base_probe(instance, model)
        return cache[instance, model]

    seat_statuses: dict[str, T3SeatStatus] = {}
    for seat in doc.seats:
        items, avail, reason = _candidate_statuses(seat.candidates, probe)
        seat_statuses[t3_seat_name(seat)] = T3SeatStatus(
            kind=seat.kind,
            role=seat.role,
            description=seat.description,
            access=seat.access,
            difficulty=seat.difficulty,
            candidates=items,
            available=avail,
            reason=reason,
        )
    review_statuses: dict[ReviewSlot, T3ReviewRoleStatus] = {}
    review_error: str | None = None
    try:
        t3_slots = resolve_t3_slots(doc)
    except MemberFileError as exc:
        review_error = str(exc)
    else:
        for slot in REVIEW_SLOTS:
            slot_cfg = t3_slots[slot]
            if not slot_cfg.candidates:
                review_statuses[slot] = T3ReviewRoleStatus(
                    configured=False,
                    source="not_configured",
                    inherited_from=slot_cfg.inherited_from,
                    candidates=[],
                    available=False,
                    reason=not_configured_message(slot, t3=True),
                )
            else:
                items, avail, reason = _candidate_statuses(slot_cfg.candidates, probe)
                review_statuses[slot] = T3ReviewRoleStatus(
                    configured=True,
                    source=slot_cfg.source,
                    inherited_from=slot_cfg.inherited_from,
                    derived_from=slot_cfg.derived_from,
                    candidates=items,
                    available=avail,
                    reason=reason,
                )
    payload: T3RecommendSeatPayload = {
        "mode": mode,
        "random_candidates": doc.random_candidates,
        "seats": seat_statuses,
        "review": review_statuses,
        "next": T3_CATALOG_NEXT,
    }
    if review_error is not None:
        payload["review_error"] = review_error
    return payload


def normalize_t3_recommend_args(arguments: dict[str, Any]) -> dict[str, Any]:
    """Accept legacy `{task, access[, seat][, may_implement][, manager_session_id]}` as a single-item tasks list in T3."""
    if "tasks" in arguments or not ("task" in arguments or "access" in arguments):
        return arguments
    if set(arguments) - {"task", "access", "seat", "may_implement", "manager_session_id"}:
        return arguments
    one: dict[str, Any] = {}
    for key in ("task", "access", "seat", "may_implement"):
        if key in arguments:
            one[key] = arguments[key]
    return {"tasks": [one]}
