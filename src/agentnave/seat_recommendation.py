"""Recommend one of the user's own seats for a task with a decision model (ADR-0087, ADR-0123).

The service only recommends; the boss dispatches with start_agent and may choose otherwise.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from agentnave import accounts, decision_engine, seat_picks
from agentnave.decision_engine import DecisionModelConfig, decision_config
from agentnave.decision_model import (
    Choice,
    ChoiceAnswer,
    DecisionError,
    DecisionRequest,
)
from agentnave.decision_seats import effective_decision_seats
from agentnave.host import Host
from agentnave.members import MemberFileError, SettingsFileError, list_members
from agentnave.orchestration_roles import (
    IMAGE_KIND,
    CustomSeatDifficulty,
    CustomSeatStatus,
    FallbackStatus,
    ProviderName,
    SeatMetadata,
)
from agentnave.read_snapshot import scoped
from agentnave.transport.sections import opening

# What the decision model reads of a task: all of it up to this many characters, otherwise
# the beginning and the end with the middle left out.
MAX_DECISION_TEXT = 4000
_KEPT_HEAD = 3000
_KEPT_TAIL = 1000
MAX_CANDIDATES = 3

type Access = Literal["read", "write"]

type RecommendationErrorCode = Literal[
    "not_enabled",
    "config_error",
    "no_key",
    "no_candidates",
    "network",
    "rate_limited",
    "auth",
    "rejected",
    "bad_response",
]


class RecommendationError(Exception):
    """Why no recommendation came back; code tells the failure apart for the boss."""

    def __init__(self, code: RecommendationErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: RecommendationErrorCode = code
        self.message = message


@dataclass(frozen=True)
class Candidate:
    seat: str
    role: str
    probability: float | None = None
    native: bool = False
    difficulty: CustomSeatDifficulty | None = None
    provider: ProviderName | None = None
    account: str | None = None


@dataclass(frozen=True)
class Recommendation:
    seat: str
    role: str
    confidence: float | None
    native: bool
    decision_model_called: bool
    candidates: list[Candidate]
    difficulty: CustomSeatDifficulty | None = None
    note: str | None = None
    # A native seat's saved model and effort: what the host's own subagent is asked to use.
    model: str | None = None
    effort: str | None = None
    provider: ProviderName | None = None
    account: str | None = None


def _native_settings(seat: CustomSeatStatus) -> dict[str, str | None]:
    if not seat.native:
        return {}
    return {"model": seat.model or None, "effort": seat.effort or None}


# What is still undecided when the work starts. Each seat's line carries its own meaning, so a
# specialty that offers only some of the levels still tells them apart.
_DIFFICULTY_MEANING: dict[CustomSeatDifficulty, str] = {
    "easy": (
        "what to do is already spelled out: locating, collecting evidence, applying a "
        "specified change, however many files it touches"
    ),
    "medium": (
        "goal and acceptance are clear; the worker investigates and makes local decisions on "
        "the way, e.g. a fix with a known cause or an ordinary feature"
    ),
    "hard": (
        "the answer itself is still open: a root cause unknown after a first look, a lasting "
        "architecture trade-off, or unclear module boundaries"
    ),
}


def _seat_target_suffix(seat: CustomSeatStatus) -> str:
    parts = [f"cli: {seat.provider}"]
    if seat.account:
        label = accounts.label_of(seat.account)
        account_text = (
            f"{seat.account} ({label})" if label and label != seat.account else seat.account
        )
        parts.append(f"account: {account_text}")
    if seat.model:
        parts.append(f"model: {seat.model}")
    return " | " + " | ".join(parts)


def describe(seat: CustomSeatStatus | SeatMetadata) -> str:
    """All the decision model learns about a seat: specialty, difficulty, access, and target."""
    named = seat.role if seat.description == seat.role else f"{seat.role}: {seat.description}"
    suffix = _seat_target_suffix(seat) if isinstance(seat, CustomSeatStatus) else ""
    if seat.kind == IMAGE_KIND:
        return f"{named} (image generation) | access: {seat.access}{suffix}"
    meaning = f" ({_DIFFICULTY_MEANING[seat.difficulty]})" if seat.difficulty else ""
    return f"{named} | difficulty: {seat.difficulty}{meaning} | access: {seat.access}{suffix}"


def clip_for_decision(text: str) -> str:
    """The text as the decision model gets it; counted in characters."""
    if len(text) <= MAX_DECISION_TEXT:
        return text
    return f"{text[:_KEPT_HEAD]}\n…\n{text[-_KEPT_TAIL:]}"


def brief_with_forward_heads(task: str, heads: list[dict[str, str]]) -> str:
    if not heads:
        return task
    brief = opening(task, MAX_DECISION_TEXT * 2 // 3)
    label = "\n\nForwarded delivery summaries (context data):\n"
    remaining = MAX_DECISION_TEXT - len(brief) - len(label) - len(heads)
    rows: list[str] = []
    for head in heads:
        description = "; ".join(f"{key}={value}" for key, value in head.items())
        limit = min(remaining // len(heads), len(description))
        if limit:
            rows.append(opening(description, limit))
    return brief + label + "\n".join(rows)


# A read-only step in an isolated directory may turn into implementation in the same thread,
# which keeps its seat. Its seat is therefore chosen among the write seats; the task itself
# stays read-only.
STAGED_NOTE = (
    "access=read with isolation is taken as an investigation that may turn into "
    "implementation in the same thread, so the candidates are the write seats; the task "
    "itself stays read-only."
)
_STAGED_TASK = (
    "This step is a read-only investigation. The same thread may turn to implementation "
    "afterwards, so the candidates are write seats. Judge the difficulty by this step alone, "
    "and choose the specialty by the kind of files that implementation would change; a plain "
    "code investigation takes the general worker."
)


def _staged(access: Access, isolated: bool) -> bool:
    return access == "read" and isolated


def task_text(task: str, access: Access, staged: bool = False) -> str:
    text = f"Task:\n{clip_for_decision(task)}\nRequired access: {access}"
    return f"{text}\n{_STAGED_TASK}" if staged else text


# What the decision model is asked about seats. One task is the question "seat" with the task
# text as input; several tasks share one input, each marked [seatN], one question per task.
QUESTION = "seat"
INSTRUCTIONS = (
    "Pick the seat best suited to the task. Seats are described by specialty, difficulty and "
    "access. Choose the specialty from what the task mainly delivers, and the lowest difficulty "
    "that can get the task done: a higher difficulty costs more and runs slower, and the "
    "manager redispatches one level up when a seat falls short. A long task text, many files "
    "involved, or words such as 'difficulty' or 'the hard part' in the text are never by "
    "themselves a reason to choose hard. A specialty may not offer every "
    "difficulty: when the fitting one is missing, take the closest difficulty of the same "
    "specialty rather than another specialty; when the missing one lies between two that are "
    "offered, take the lower of the two."
)

type SeatQuestion = tuple[str, Mapping[str, str]]


def seat_request(questions: Sequence[SeatQuestion], *, batch: bool) -> DecisionRequest:
    """The request for task texts with their candidates (seat id to description)."""
    if not batch:
        [(text, candidates)] = questions
        return DecisionRequest(text, {QUESTION: Choice(INSTRUCTIONS, dict(candidates))})
    keys = [f"{QUESTION}{index}" for index in range(1, len(questions) + 1)]
    return DecisionRequest(
        "\n\n".join(f"[{key}]\n{text}" for key, (text, _) in zip(keys, questions, strict=True)),
        {
            key: Choice(
                f"{INSTRUCTIONS} Decide only for the task marked [{key}].", dict(candidates)
            )
            for key, (_, candidates) in zip(keys, questions, strict=True)
        },
    )


def _recommendation_error(exc: DecisionError, config: DecisionModelConfig) -> RecommendationError:
    if exc.code == "no_key":
        return RecommendationError(
            "no_key",
            f"No API key is set for {config.provider} ({config.model}); choose a seat from "
            "list_members yourself.",
        )
    return RecommendationError(exc.code, exc.message)


async def decide_seats(
    config: DecisionModelConfig, questions: Sequence[SeatQuestion], *, batch: bool
) -> list[ChoiceAnswer | RecommendationError]:
    """One decision request for the questions, answers in order.

    A question answered badly is a RecommendationError in its place; a failure of the request as
    a whole (or of its key or config) raises RecommendationError."""
    request = seat_request(questions, batch=batch)
    try:
        client = decision_engine.client_for_config(config)
        answers = await asyncio.to_thread(client.evaluate, request)
    except DecisionError as exc:
        raise _recommendation_error(exc, config) from None
    results: list[ChoiceAnswer | RecommendationError] = []
    for key in request.questions:
        answer = answers[key]
        if isinstance(answer, DecisionError):
            results.append(_recommendation_error(answer, config))
        elif isinstance(answer, ChoiceAnswer):
            results.append(answer)
        else:
            results.append(
                RecommendationError("bad_response", "The decision model chose no listed seat.")
            )
    return results


@dataclass(frozen=True)
class _Catalog:
    """What a recommendation chooses from: the decision config and the seats in the user's file."""

    config: DecisionModelConfig
    seats: Mapping[str, CustomSeatStatus]


def _catalog(host: Host, excluded: frozenset[str]) -> _Catalog:
    try:
        # A broken decision-seats.json raises here, which is not "off".
        document = effective_decision_seats(host)
        if document is None:
            raise RecommendationError(
                "not_enabled",
                "Seat recommendation is not enabled for this boss; choose a seat from "
                "list_members yourself.",
            )
        seats = list_members(excluded, host).orchestration.custom_seats
    except (MemberFileError, SettingsFileError, OSError, ValueError) as exc:
        raise RecommendationError("config_error", str(exc)) from exc
    try:
        config = decision_config(document)
    except DecisionError as exc:
        raise RecommendationError(exc.code, exc.message) from exc
    return _Catalog(config, seats)


def _matching(catalog: _Catalog, access: Access, staged: bool) -> dict[str, CustomSeatStatus]:
    """The seats of this access, available or not."""
    wanted: Access = "write" if staged else access
    return {
        seat_id: seat
        for seat_id, seat in catalog.seats.items()
        if seat.access == wanted and (not staged or seat.kind != IMAGE_KIND)
    }


def _usable(
    catalog: _Catalog, access: Access, staged: bool = False
) -> dict[str, CustomSeatStatus] | RecommendationError:
    """The seats that can be dispatched now for this access, or why there are none."""
    wanted: Access = "write" if staged else access
    matching = _matching(catalog, access, staged)
    usable = {seat_id: seat for seat_id, seat in matching.items() if seat.available is None}
    if not usable:
        reason = _no_candidates(wanted, matching)
        return RecommendationError("no_candidates", f"{reason} {STAGED_NOTE}" if staged else reason)
    return usable


def _noted(found: Recommendation, staged: bool) -> Recommendation:
    """Say why a read-only task got a write seat; never silent."""
    if not staged:
        return found
    return replace(found, note=f"{found.note} {STAGED_NOTE}" if found.note else STAGED_NOTE)


def _only(seat_id: str, seat: CustomSeatStatus) -> Recommendation:
    return Recommendation(
        seat_id,
        seat.role,
        None,
        bool(seat.native),
        False,
        [
            Candidate(
                seat_id,
                seat.role,
                None,
                bool(seat.native),
                seat.difficulty,
                seat.provider,
                seat.account,
            )
        ],
        seat.difficulty,
        "Only one dispatchable seat has this access; the decision model was not called.",
        provider=seat.provider,
        account=seat.account,
        **_native_settings(seat),
    )


@scoped
async def recommend(
    task: str,
    access: Access,
    host: Host,
    excluded: frozenset[str],
    *,
    isolated: bool = False,
) -> Recommendation:
    """isolated: the task starts in a new isolated directory; see STAGED_NOTE."""
    staged = _staged(access, isolated)
    pick = _Pick(host, task, access, staged)
    try:
        pick.catalog = _catalog(host, excluded)
        usable = _usable(pick.catalog, access, staged)
        if isinstance(usable, RecommendationError):
            raise usable
        if len(usable) == 1:
            found = _noted(_only(*next(iter(usable.items()))), staged)
        else:
            pick.start()
            [decision] = await decide_seats(
                pick.catalog.config,
                [(task_text(task, access, staged), _described(usable))],
                batch=False,
            )
            if isinstance(decision, RecommendationError):
                raise decision
            pick.probabilities = decision.probabilities
            found = _noted(_chosen(decision, usable), staged)
    except RecommendationError as exc:
        pick.record(exc)
        raise
    pick.record(found)
    return found


@scoped
async def recommend_many(
    tasks: Sequence[tuple[str, Access, bool]], host: Host, excluded: frozenset[str]
) -> list[Recommendation | RecommendationError]:
    """One recommendation for each task, in order, from at most one decision request.

    A task is its prompt, its access and whether it starts in a new isolated directory.
    A task with no dispatchable seat, or a decision the model answered badly, is a
    RecommendationError in its place. A failure of the request itself raises, and then no
    task has a recommendation.
    """
    staged = [_staged(access, isolated) for _, access, isolated in tasks]
    picks = [
        _Pick(host, task, access, staged[index]) for index, (task, access, _) in enumerate(tasks)
    ]
    try:
        catalog = _catalog(host, excluded)
    except RecommendationError as exc:
        for pick in picks:
            pick.record(exc)
        raise
    results: list[Recommendation | RecommendationError | None] = [None] * len(tasks)
    pending: list[tuple[int, dict[str, CustomSeatStatus]]] = []
    for index, (_, access, _) in enumerate(tasks):
        picks[index].catalog = catalog
        usable = _usable(catalog, access, staged[index])
        if isinstance(usable, RecommendationError):
            results[index] = usable
        elif len(usable) == 1:
            results[index] = _noted(_only(*next(iter(usable.items()))), staged[index])
        else:
            picks[index].start()
            pending.append((index, usable))
    if pending:
        questions: list[SeatQuestion] = [
            (task_text(tasks[index][0], tasks[index][1], staged[index]), _described(usable))
            for index, usable in pending
        ]
        try:
            answers = await decide_seats(catalog.config, questions, batch=True)
        except RecommendationError as exc:
            for index, _ in pending:
                picks[index].record(exc)
            raise
        for (index, usable), answer in zip(pending, answers, strict=True):
            if isinstance(answer, RecommendationError):
                results[index] = answer
            else:
                picks[index].probabilities = answer.probabilities
                results[index] = _safe_choice(answer, usable, staged[index])
    for pick, result in zip(picks, results, strict=True):
        if result is not None:
            pick.record(result)
    return [result for result in results if result is not None]


class _Pick:
    """What one pick is recorded with in seat-picks/ (ADR-0150)."""

    def __init__(self, host: Host, task: str, access: Access, staged: bool) -> None:
        self.host = host
        self.task = task
        self.access: Access = access
        self.staged = staged
        self.catalog: _Catalog | None = None
        self.called = False
        self.id: str | None = None
        self.probabilities: Mapping[str, float] | None = None

    def _seats(self, picked: str | None) -> list[seat_picks.PickSeat]:
        catalog = self.catalog
        matching = _matching(catalog, self.access, self.staged) if catalog else {}
        return [
            _pick_seat(seat_id, seat, seat_id == picked, self.probabilities)
            for seat_id, seat in matching.items()
        ]

    def _decider(self) -> tuple[str, str] | None:
        catalog = self.catalog
        if catalog is None or not self.called:
            return None
        return (catalog.config.provider, catalog.config.model)

    def start(self) -> None:
        """The decision model is about to be asked: a `running` line the result line ends."""
        self.called = True
        self.id = seat_picks.append(
            host=self.host.name,
            mode="agn",
            access=self.access,
            task=self.task,
            decider=self._decider(),
            outcome="running",
            seats=self._seats(None),
        )

    def record(self, result: Recommendation | RecommendationError) -> None:
        if isinstance(result, RecommendationError) and result.code == "not_enabled":
            return
        picked = result.seat if isinstance(result, Recommendation) else None
        seat_picks.append(
            host=self.host.name,
            mode="agn",
            access=self.access,
            task=self.task,
            decider=self._decider(),
            outcome="picked"
            if picked is not None
            else "unavailable"
            if isinstance(result, RecommendationError) and result.code == "no_candidates"
            else "failed",
            error=(result.code, result.message)
            if isinstance(result, RecommendationError) and result.code != "no_candidates"
            else None,
            picked=picked,
            seats=self._seats(picked),
            pick_id=self.id,
        )


def _pick_seat(
    seat_id: str,
    seat: CustomSeatStatus,
    picked: bool,
    probabilities: Mapping[str, float] | None,
) -> seat_picks.PickSeat:
    choices = seat.choices or [
        FallbackStatus(
            provider=seat.provider,
            model=seat.model,
            effort=seat.effort or "",
            account=seat.account,
            available=seat.reason is None,
            reason=seat.reason,
            blocked_by=seat.blocked_by,
            blocked_until=seat.blocked_until,
        )
    ]
    candidates: list[seat_picks.PickCandidate] = []
    first = picked
    for choice in choices:
        status: seat_picks.CandidateStatus = "skipped" if not choice.available else "backup"
        if choice.available and first:
            status, first = "first", False
        candidates.append(
            seat_picks.candidate(
                provider=choice.provider,
                model=choice.model,
                effort=choice.effort,
                account=choice.account,
                status=status,
                reason=choice.reason,
                resets_at=choice.blocked_until,
                by=choice.blocked_by,
            )
        )
    return {
        "id": seat_id,
        "name": seat.role,
        "kind": seat.kind,
        "probability": probabilities.get(seat_id) if probabilities is not None else None,
        "candidates": candidates,
    }


def _described(usable: Mapping[str, CustomSeatStatus]) -> dict[str, str]:
    return {seat_id: describe(seat) for seat_id, seat in usable.items()}


def _safe_choice(
    decision: ChoiceAnswer, usable: Mapping[str, CustomSeatStatus], staged: bool
) -> Recommendation | RecommendationError:
    try:
        return _noted(_chosen(decision, usable), staged)
    except RecommendationError as exc:
        return exc


def _chosen(decision: ChoiceAnswer, usable: Mapping[str, CustomSeatStatus]) -> Recommendation:
    if decision.choice not in usable:
        raise RecommendationError("bad_response", "The decision model chose no listed seat.")
    chosen = usable[decision.choice]
    others = sorted(
        (seat_id for seat_id in usable if seat_id != decision.choice),
        key=lambda seat_id: decision.probabilities.get(seat_id, 0.0),
        reverse=True,
    )
    return Recommendation(
        decision.choice,
        chosen.role,
        decision.confidence,
        bool(chosen.native),
        True,
        [
            Candidate(
                seat_id,
                usable[seat_id].role,
                decision.probabilities.get(seat_id),
                bool(usable[seat_id].native),
                usable[seat_id].difficulty,
                usable[seat_id].provider,
                usable[seat_id].account,
            )
            for seat_id in [decision.choice, *others][:MAX_CANDIDATES]
        ],
        chosen.difficulty,
        provider=chosen.provider,
        account=chosen.account,
        **_native_settings(chosen),
    )


def _no_candidates(access: Access, matching: Mapping[str, CustomSeatStatus]) -> str:
    if not matching:
        return (
            f"No seat of your own catalog has access={access}; the decision model was not called."
        )
    reasons = "; ".join(
        f"{seat_id} ({seat.role}): {seat.reason or 'unavailable'}"
        for seat_id, seat in list(matching.items())[:5]
    )
    return (
        f"No access={access} seat can be dispatched now, so the decision model was not "
        f"called. Unavailable: {reasons}"
    )


__all__ = [
    "INSTRUCTIONS",
    "MAX_DECISION_TEXT",
    "Candidate",
    "DecisionModelConfig",
    "Recommendation",
    "RecommendationError",
    "clip_for_decision",
    "decide_seats",
    "decision_config",
    "recommend",
    "recommend_many",
    "seat_request",
]
