"""Recommend one of the user's own seats for a task with a decision model (ADR-0087, ADR-0123).

The service only recommends; the boss dispatches with start_agent and may choose otherwise.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from agentnave import accounts, decision_engine, seat_picks
from agentnave.bot_seats import (
    SpecialistSeatOption,
    SpecialistTarget,
    evaluate_legacy_binding,
    list_specialist_local_seats,
)
from agentnave.bots import BotConfig, list_discoverable_bots, resolve_bot_identifier
from agentnave.decision_engine import DecisionModelConfig, decision_config
from agentnave.decision_model import (
    MAX_OPTIONS,
    Choice,
    ChoiceAnswer,
    DecisionError,
    DecisionRequest,
)
from agentnave.host import Host
from agentnave.members import MemberFileError, SettingsFileError, data_root, list_members
from agentnave.orchestration_roles import (
    IMAGE_KIND,
    CustomSeatDifficulty,
    CustomSeatStatus,
    FallbackStatus,
    ProviderName,
    SeatMetadata,
)
from agentnave.read_snapshot import scoped
from agentnave.seats import read_decision_model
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
    bot: str | None = None
    bot_name: str | None = None
    account_kind: Literal["clean"] | None = None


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
    # A native seat's or specialist's saved model and effort.
    model: str | None = None
    effort: str | None = None
    provider: ProviderName | None = None
    account: str | None = None
    bot: str | None = None
    bot_name: str | None = None
    account_kind: Literal["clean"] | None = None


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
    "offered, take the lower of the two. Choose a specialty only when the task clearly fits "
    "its stated responsibilities. Otherwise choose the general seat at the same difficulty."
)

SPECIALIST_INSTRUCTIONS = (
    " Options marked `[specialist: ...]` dispatch a configured specialist; options marked "
    "`[normal seat (no specialist match)]` dispatch a normal seat without a specialist. "
    "Pick a specialist ONLY when the task clearly fits that specialist's stated role/description. "
    "Even if a specialist option notes it is currently blocked (no usable local seat), still pick "
    "it when the task clearly belongs to that specialist so the blockage is reported instead of "
    "silently falling back to a normal seat. When no specialist fits, pick the best normal seat "
    "(or the explicit no-specialist-match option)."
)

NO_SPECIALIST_MATCH_KEY = "none:no_match"

type SeatQuestion = tuple[str, Mapping[str, str]]


def _instructions_for(candidates: Mapping[str, str]) -> str:
    if any(key.startswith("bot:") or key == NO_SPECIALIST_MATCH_KEY for key in candidates):
        return INSTRUCTIONS + SPECIALIST_INSTRUCTIONS
    return INSTRUCTIONS


def seat_request(questions: Sequence[SeatQuestion], *, batch: bool) -> DecisionRequest:
    """The request for task texts with their candidates (seat id to description)."""
    if not batch:
        [(text, candidates)] = questions
        return DecisionRequest(
            text, {QUESTION: Choice(_instructions_for(candidates), dict(candidates))}
        )
    keys = [f"{QUESTION}{index}" for index in range(1, len(questions) + 1)]
    return DecisionRequest(
        "\n\n".join(f"[{key}]\n{text}" for key, (text, _) in zip(keys, questions, strict=True)),
        {
            key: Choice(
                f"{_instructions_for(candidates)} Decide only for the task marked [{key}].",
                dict(candidates),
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
    """What a recommendation chooses from: the decision config, seats, and specialists."""

    config: DecisionModelConfig
    seats: Mapping[str, CustomSeatStatus]
    bots: tuple[BotConfig, ...] = ()
    host: Host | None = None
    excluded: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class _NormalOption:
    seat_id: str
    seat: CustomSeatStatus


@dataclass(frozen=True, slots=True)
class _SpecialistOption:
    key: str
    bot: BotConfig
    seat_option: SpecialistSeatOption | None
    target: SpecialistTarget | None
    blocked_reason: str | None = None


@dataclass(frozen=True, slots=True)
class _NoMatchOption:
    reason: str


type _DecisionOption = _NormalOption | _SpecialistOption | _NoMatchOption


def _specialist_public_label(bot: BotConfig) -> str:
    if bot.name and bot.name != bot.id:
        return f"{bot.id} ({bot.name})"
    return bot.id


def _specialist_blocked_message(
    bot: BotConfig,
    access: Access,
    unavailable_seats: Sequence[SpecialistSeatOption],
    legacy_reason: str | None = None,
) -> str:
    label = _specialist_public_label(bot)
    if legacy_reason is not None:
        return (
            f"Specialist {label} matched, but its legacy binding is unavailable: {legacy_reason}. "
            "Configure or fix a local AGN seat or clean environment in the AgentNave App."
        )
    if unavailable_seats:
        details = "; ".join(
            f"{opt.seat_id}: {opt.reason or 'unavailable'}" for opt in unavailable_seats[:4]
        )
        return (
            f"Specialist {label} matched, but no local AGN access={access} seat has a usable clean "
            f"environment ({details}). Configure a local AGN seat and clean account in the "
            "AgentNave App."
        )
    return (
        f"Specialist {label} matched, but no local AGN access={access} seat is configured. "
        "Configure a local AGN seat in the AgentNave App."
    )


def _describe_option(option: _DecisionOption, *, has_specialists: bool) -> str:
    if isinstance(option, _NormalOption):
        base = describe(option.seat)
        return f"[normal seat (no specialist match)] {base}" if has_specialists else base
    if isinstance(option, _NoMatchOption):
        return (
            "No specialist matches this task (fall back to normal path; currently no normal "
            "seat is available)."
        )
    bot = option.bot
    label = _specialist_public_label(bot)
    if option.blocked_reason is not None or option.target is None:
        return (
            f"[specialist: {label} — {bot.description}] "
            "(currently blocked: no usable local seat; choose this if the task clearly belongs "
            "to this specialist so the blockage is reported)"
        )
    if option.seat_option is not None:
        seat_opt = option.seat_option
        diff = f" | difficulty: {seat_opt.difficulty}" if seat_opt.difficulty else ""
        return (
            f"[specialist: {label} — {bot.description}] on local seat {seat_opt.seat_id} "
            f"({seat_opt.role}{diff} | access: {seat_opt.access} | "
            f"cli: {option.target.provider} | model: {option.target.model})"
        )
    return (
        f"[specialist: {label} — {bot.description}] "
        f"(legacy binding | cli: {option.target.provider} | model: {option.target.model})"
    )


def _catalog(host: Host, excluded: frozenset[str]) -> _Catalog:
    try:
        members = list_members(excluded, host)
        if members.orchestration_error:
            raise MemberFileError(members.orchestration_error)
        status = members.orchestration
        if not status.enabled or status.picker != "decision":
            raise RecommendationError(
                "not_enabled",
                "Seat recommendation is not enabled for this boss; choose a seat from list_members yourself.",
            )
        seats = status.candidates()
        document = read_decision_model()
        bots = tuple(list_discoverable_bots())
    except (MemberFileError, SettingsFileError, OSError, ValueError) as exc:
        raise RecommendationError("config_error", str(exc)) from exc
    try:
        config = decision_config(document)
    except DecisionError as exc:
        raise RecommendationError(exc.code, exc.message) from exc
    return _Catalog(config, seats, bots=bots, host=host, excluded=excluded)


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
    """The normal seats that can be dispatched now for this access, or why there are none."""
    wanted: Access = "write" if staged else access
    matching = _matching(catalog, access, staged)
    usable = {seat_id: seat for seat_id, seat in matching.items() if seat.available is None}
    if not usable:
        reason = _no_candidates(wanted, matching)
        return RecommendationError("no_candidates", f"{reason} {STAGED_NOTE}" if staged else reason)
    return usable


def _specialist_options_for_bots(
    bots: Sequence[BotConfig],
    catalog: _Catalog,
    access: Access,
    staged: bool,
) -> dict[str, _SpecialistOption]:
    if not bots or catalog.host is None:
        return {}
    wanted: Access = "write" if staged else access
    root = data_root()
    usable_local, unavailable_local = list_specialist_local_seats(
        catalog.host,
        catalog.excluded,
        access=access,
        staged=staged,
        root=root,
    )
    options: dict[str, _SpecialistOption] = {}
    for bot in bots:
        if bot.legacy_binding() is not None:
            legacy_target, legacy_reason = evaluate_legacy_binding(
                bot, catalog.host, catalog.excluded, root=root
            )
            key = f"bot:{bot.id}"
            if legacy_target is not None:
                options[key] = _SpecialistOption(
                    key=key, bot=bot, seat_option=None, target=legacy_target
                )
            else:
                options[key] = _SpecialistOption(
                    key=key,
                    bot=bot,
                    seat_option=None,
                    target=None,
                    blocked_reason=_specialist_blocked_message(
                        bot, wanted, unavailable_local, legacy_reason=legacy_reason
                    ),
                )
            continue
        if usable_local:
            for seat_opt in usable_local:
                key = f"bot:{bot.id}@{seat_opt.seat_id}"
                options[key] = _SpecialistOption(
                    key=key, bot=bot, seat_option=seat_opt, target=seat_opt.target
                )
        else:
            key = f"bot:{bot.id}"
            options[key] = _SpecialistOption(
                key=key,
                bot=bot,
                seat_option=None,
                target=None,
                blocked_reason=_specialist_blocked_message(bot, wanted, unavailable_local),
            )
    return options


def _options_for_task(
    catalog: _Catalog,
    access: Access,
    staged: bool = False,
    *,
    named_bot: str | None = None,
) -> dict[str, _DecisionOption] | RecommendationError:
    """Build legal decision options for one task (normal seats and/or specialists)."""
    if named_bot is not None:
        try:
            bot = resolve_bot_identifier(named_bot)
        except ValueError as exc:
            return RecommendationError("config_error", str(exc))
        spec_opts = _specialist_options_for_bots([bot], catalog, access, staged)
        if len(spec_opts) > MAX_OPTIONS:
            return RecommendationError(
                "config_error",
                f"Too many seat options ({len(spec_opts)} > {MAX_OPTIONS}) for specialist {bot.id!r}.",
            )
        return dict(spec_opts)

    usable_or_err = _usable(catalog, access, staged)
    usable_normal = {} if isinstance(usable_or_err, RecommendationError) else usable_or_err
    spec_opts = _specialist_options_for_bots(catalog.bots, catalog, access, staged)

    if not usable_normal and not spec_opts:
        assert isinstance(usable_or_err, RecommendationError)
        return usable_or_err

    options: dict[str, _DecisionOption] = {}
    for seat_id, seat in usable_normal.items():
        options[seat_id] = _NormalOption(seat_id, seat)
    options.update(spec_opts)
    if spec_opts and not usable_normal:
        assert isinstance(usable_or_err, RecommendationError)
        options[NO_SPECIALIST_MATCH_KEY] = _NoMatchOption(usable_or_err.message)
    if len(options) > MAX_OPTIONS:
        return RecommendationError(
            "config_error",
            f"Too many combined specialist and seat options ({len(options)} > {MAX_OPTIONS}); "
            "reduce configured seats or pass bot/seat explicitly.",
        )
    return options


def _noted(found: Recommendation, staged: bool) -> Recommendation:
    """Say why a read-only task got a write seat; never silent."""
    if not staged:
        return found
    return replace(found, note=f"{found.note} {STAGED_NOTE}" if found.note else STAGED_NOTE)


def _candidate_from_option(option: _DecisionOption, probability: float | None) -> Candidate | None:
    if isinstance(option, _NormalOption):
        seat = option.seat
        return Candidate(
            option.seat_id,
            seat.role,
            probability,
            bool(seat.native),
            seat.difficulty,
            seat.provider,
            seat.account,
        )
    if isinstance(option, _SpecialistOption) and option.target is not None:
        role = (
            option.seat_option.role
            if option.seat_option is not None
            else (option.bot.name or option.bot.id)
        )
        return Candidate(
            option.target.seat or "",
            role,
            probability,
            False,
            option.seat_option.difficulty if option.seat_option is not None else None,
            option.target.provider,
            option.target.account,
            bot=option.bot.id,
            bot_name=option.bot.name,
            account_kind="clean",
        )
    return None


def _only(option: _DecisionOption) -> Recommendation:
    if isinstance(option, _NormalOption):
        seat_id, seat = option.seat_id, option.seat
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
            model=(seat.model or None) if seat.native else None,
            effort=(seat.effort or None) if seat.native else None,
        )
    if isinstance(option, _SpecialistOption):
        if option.blocked_reason is not None or option.target is None:
            raise RecommendationError(
                "no_candidates",
                option.blocked_reason or f"Specialist {option.bot.id!r} has no usable local seat.",
            )
        cand = _candidate_from_option(option, None)
        assert cand is not None
        role = (
            option.seat_option.role
            if option.seat_option is not None
            else (option.bot.name or option.bot.id)
        )
        return Recommendation(
            option.target.seat or "",
            role,
            None,
            False,
            False,
            [cand],
            option.seat_option.difficulty if option.seat_option is not None else None,
            "Only one dispatchable local choice exists for this specialist; the decision model was not called.",
            model=option.target.model,
            effort=option.target.effort,
            provider=option.target.provider,
            account=option.target.account,
            bot=option.bot.id,
            bot_name=option.bot.name,
            account_kind="clean",
        )
    raise RecommendationError("no_candidates", option.reason)


@scoped
async def recommend(
    task: str,
    access: Access,
    host: Host,
    excluded: frozenset[str],
    *,
    isolated: bool = False,
    bot: str | None = None,
) -> Recommendation:
    """isolated: the task starts in a new isolated directory; see STAGED_NOTE."""
    staged = _staged(access, isolated)
    pick = _Pick(host, task, access, staged)
    try:
        pick.catalog = _catalog(host, excluded)
        options = _options_for_task(pick.catalog, access, staged, named_bot=bot)
        if isinstance(options, RecommendationError):
            raise options
        pick.options = options
        if len(options) == 1:
            found = _noted(_only(next(iter(options.values()))), staged)
        else:
            pick.start()
            [decision] = await decide_seats(
                pick.catalog.config,
                [(task_text(task, access, staged), _described(options))],
                batch=False,
            )
            if isinstance(decision, RecommendationError):
                raise decision
            pick.probabilities = decision.probabilities
            found = _noted(_chosen(decision, options), staged)
    except RecommendationError as exc:
        pick.record(exc)
        raise
    pick.record(found)
    return found


type BatchTaskSpec = tuple[str, Access, bool] | tuple[str, Access, bool, str | None]


def _unpack_batch_task(spec: BatchTaskSpec) -> tuple[str, Access, bool, str | None]:
    if len(spec) == 3:
        return spec[0], spec[1], spec[2], None
    return spec[0], spec[1], spec[2], spec[3]


@scoped
async def recommend_many(
    tasks: Sequence[BatchTaskSpec], host: Host, excluded: frozenset[str]
) -> list[Recommendation | RecommendationError]:
    """One recommendation for each task, in order, from at most one decision request.

    A task is its prompt, its access, whether it starts in a new isolated directory, and an
    optional named specialist id/name. A task with no dispatchable seat, or a decision the model
    answered badly, is a RecommendationError in its place. A failure of the request itself raises,
    and then no task has a recommendation.
    """
    unpacked = [_unpack_batch_task(spec) for spec in tasks]
    staged = [_staged(access, isolated) for _, access, isolated, _ in unpacked]
    picks = [
        _Pick(host, task, access, staged[index])
        for index, (task, access, _, _) in enumerate(unpacked)
    ]
    try:
        catalog = _catalog(host, excluded)
    except RecommendationError as exc:
        for pick in picks:
            pick.record(exc)
        raise
    results: list[Recommendation | RecommendationError | None] = [None] * len(unpacked)
    pending: list[tuple[int, dict[str, _DecisionOption]]] = []
    for index, (_, access, _, named_bot) in enumerate(unpacked):
        picks[index].catalog = catalog
        options = _options_for_task(catalog, access, staged[index], named_bot=named_bot)
        if isinstance(options, RecommendationError):
            results[index] = options
        else:
            picks[index].options = options
            if len(options) == 1:
                try:
                    results[index] = _noted(_only(next(iter(options.values()))), staged[index])
                except RecommendationError as exc:
                    results[index] = exc
            else:
                picks[index].start()
                pending.append((index, options))
    if pending:
        questions: list[SeatQuestion] = [
            (task_text(unpacked[index][0], unpacked[index][1], staged[index]), _described(options))
            for index, options in pending
        ]
        try:
            answers = await decide_seats(catalog.config, questions, batch=True)
        except RecommendationError as exc:
            for index, _ in pending:
                picks[index].record(exc)
            raise
        for (index, options), answer in zip(pending, answers, strict=True):
            if isinstance(answer, RecommendationError):
                results[index] = answer
            else:
                picks[index].probabilities = answer.probabilities
                results[index] = _safe_choice(answer, options, staged[index])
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
        self.options: Mapping[str, _DecisionOption] | None = None
        self.called = False
        self.id: str | None = None
        self.probabilities: Mapping[str, float] | None = None

    def _seats(self, picked: str | None) -> list[seat_picks.PickSeat]:
        catalog = self.catalog
        matching = _matching(catalog, self.access, self.staged) if catalog else {}
        rows: list[seat_picks.PickSeat] = [
            _pick_seat(seat_id, seat, seat_id == picked, self.probabilities)
            for seat_id, seat in matching.items()
        ]
        if self.options:
            for key, opt in self.options.items():
                if isinstance(opt, _SpecialistOption):
                    rows.append(_pick_specialist_seat(opt, key == picked, self.probabilities))
        return rows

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
        picked: str | None = None
        if isinstance(result, Recommendation):
            if result.bot is not None:
                picked = f"bot:{result.bot}@{result.seat}" if result.seat else f"bot:{result.bot}"
            else:
                picked = result.seat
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


def _pick_specialist_seat(
    option: _SpecialistOption,
    picked: bool,
    probabilities: Mapping[str, float] | None,
) -> seat_picks.PickSeat:
    candidates: list[seat_picks.PickCandidate] = []
    if option.target is not None:
        candidates.append(
            seat_picks.candidate(
                provider=option.target.provider,
                model=option.target.model,
                effort=option.target.effort,
                account=option.target.account,
                status="first" if picked else "backup",
            )
        )
    else:
        candidates.append(
            seat_picks.candidate(
                provider=option.bot.provider,
                model=option.bot.model,
                account=option.bot.account,
                status="skipped",
                reason=option.blocked_reason or "unavailable",
            )
        )
    return {
        "id": option.key,
        "name": _specialist_public_label(option.bot),
        "kind": "specialist",
        "probability": probabilities.get(option.key) if probabilities is not None else None,
        "candidates": candidates,
    }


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


def _described(options: Mapping[str, _DecisionOption]) -> dict[str, str]:
    has_specialists = any(isinstance(opt, _SpecialistOption) for opt in options.values())
    return {
        key: _describe_option(opt, has_specialists=has_specialists) for key, opt in options.items()
    }


def _safe_choice(
    decision: ChoiceAnswer, options: Mapping[str, _DecisionOption], staged: bool
) -> Recommendation | RecommendationError:
    try:
        return _noted(_chosen(decision, options), staged)
    except RecommendationError as exc:
        return exc


def _chosen(decision: ChoiceAnswer, options: Mapping[str, _DecisionOption]) -> Recommendation:
    if decision.choice not in options:
        raise RecommendationError("bad_response", "The decision model chose no listed seat.")
    chosen = options[decision.choice]
    if isinstance(chosen, _NoMatchOption):
        raise RecommendationError("no_candidates", chosen.reason)
    if isinstance(chosen, _SpecialistOption) and (
        chosen.blocked_reason is not None or chosen.target is None
    ):
        raise RecommendationError(
            "no_candidates",
            chosen.blocked_reason or f"Specialist {chosen.bot.id!r} has no usable local seat.",
        )
    others = sorted(
        (key for key in options if key != decision.choice),
        key=lambda key: decision.probabilities.get(key, 0.0),
        reverse=True,
    )
    candidates: list[Candidate] = []
    for key in [decision.choice, *others]:
        cand = _candidate_from_option(options[key], decision.probabilities.get(key))
        if cand is not None:
            candidates.append(cand)
        if len(candidates) >= MAX_CANDIDATES:
            break

    if isinstance(chosen, _NormalOption):
        seat = chosen.seat
        return Recommendation(
            decision.choice,
            seat.role,
            decision.confidence,
            bool(seat.native),
            True,
            candidates,
            seat.difficulty,
            provider=seat.provider,
            account=seat.account,
            model=(seat.model or None) if seat.native else None,
            effort=(seat.effort or None) if seat.native else None,
        )
    assert isinstance(chosen, _SpecialistOption) and chosen.target is not None
    role = (
        chosen.seat_option.role
        if chosen.seat_option is not None
        else (chosen.bot.name or chosen.bot.id)
    )
    return Recommendation(
        chosen.target.seat or "",
        role,
        decision.confidence,
        False,
        True,
        candidates,
        chosen.seat_option.difficulty if chosen.seat_option is not None else None,
        model=chosen.target.model,
        effort=chosen.target.effort,
        provider=chosen.target.provider,
        account=chosen.target.account,
        bot=chosen.bot.id,
        bot_name=chosen.bot.name,
        account_kind="clean",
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
    "NO_SPECIALIST_MATCH_KEY",
    "SPECIALIST_INSTRUCTIONS",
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
