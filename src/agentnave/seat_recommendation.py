"""Recommend one of the user's own seats for a task with a decision model (ADR-0087, ADR-0123).

The service only recommends; the boss dispatches with start_agent and may choose otherwise.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from agentnave import decision_engine, seat_picks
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
    Answers,
    Choice,
    ChoiceAnswer,
    DecisionError,
    DecisionRequest,
    Question,
    Score,
    ScoreAnswer,
)
from agentnave.host import Host
from agentnave.members import (
    MemberFileError,
    SettingsFileError,
    auto_specialists_enabled,
    data_root,
    list_members,
)
from agentnave.orchestration_roles import (
    IMAGE_KIND,
    CustomSeatDifficulty,
    CustomSeatStatus,
    FallbackStatus,
    ProviderName,
    SeatMetadata,
)
from agentnave.read_snapshot import scoped
from agentnave.seats import read_decision_model, safe_seats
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


def describe(seat: CustomSeatStatus | SeatMetadata) -> str:
    return seat.role if seat.description == seat.role else f"{seat.role}: {seat.description}"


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


STAGED_NOTE = "This investigation stays read-only. Implementation may follow in the same thread."
_STAGED_TASK = STAGED_NOTE + " Judge difficulty by this step alone."


def _staged(access: Access, isolated: bool) -> bool:
    return access == "read" and isolated


def task_text(task: str, access: Access, staged: bool = False) -> str:
    text = f"Task:\n{clip_for_decision(task)}\nRequired access: {access}"
    return f"{text}\n{_STAGED_TASK}" if staged else text


INSTRUCTIONS = (
    "Pick the role that best fits the main deliverable. Choose a specialty or specialist "
    "only for a clear match, even if blocked. For ordinary code prefer general exploration "
    "for investigation and general execution for implementation."
)
NO_SPECIALIST_MATCH_KEY = "none:no_match"
_LEVELS = tuple(_DIFFICULTY_MEANING)


@dataclass(frozen=True)
class Direction:
    key: str
    label: str
    difficulty: CustomSeatDifficulty | None = None


def direction(seat: CustomSeatStatus | SeatMetadata) -> Direction:
    if seat.kind == IMAGE_KIND:
        return Direction(f"image:{seat.id}", f"{describe(seat)} (image generation)")
    key = f"custom:{seat.role}" if seat.kind == "custom" else f"general:{seat.kind}"
    return Direction(key, describe(seat), seat.difficulty)


def specialist_direction(bot: BotConfig, seat: SpecialistSeatOption | None) -> Direction:
    return Direction(
        f"bot:{bot.id}",
        f"{_specialist_public_label(bot)}: {bot.description}",
        seat.difficulty if seat else None,
    )


NO_MATCH = Direction(NO_SPECIALIST_MATCH_KEY, "No specialist matches this task.")


def local_levels(
    seats: Sequence[SpecialistSeatOption], access: Access
) -> list[SpecialistSeatOption]:
    """Prefer general seats within each level, then configured order."""
    preferred = "explorer" if access == "read" else "worker"
    levels: dict[CustomSeatDifficulty | None, SpecialistSeatOption] = {}
    for seat in sorted(seats, key=lambda s: (s.kind != preferred, s.kind == "custom")):
        levels.setdefault(seat.difficulty, seat)
    return list(levels.values())


@dataclass(frozen=True)
class SeatQuestion:
    text: str
    options: Mapping[str, Direction]
    index: int | None = None

    @property
    def roles(self) -> dict[str, str]:
        return {opt.key: opt.label for opt in self.options.values()}

    @property
    def suffix(self) -> str:
        return str(self.index) if self.index is not None else ""

    @property
    def graded(self) -> bool:
        return len({o.difficulty for o in self.options.values() if o.difficulty}) > 1

    def seats_for(self, level: int) -> dict[str, str]:
        """Map each direction to one seat, preferring the lower level for equal distances."""

        def distance(key: str) -> tuple[int, int]:
            diff = self.options[key].difficulty
            rank = _LEVELS.index(diff) if diff else level
            return abs(rank - level), rank

        seats: dict[str, str] = {}
        for key in sorted(self.options, key=distance):
            seats.setdefault(self.options[key].key, key)
        return seats


def seat_request(questions: Sequence[SeatQuestion]) -> DecisionRequest:
    texts: list[str] = []
    prompts: dict[str, Question] = {}
    for item in questions:
        tag = f"[task{item.index}]" if item.index is not None else ""
        texts.append(f"{tag}\n{item.text}" if tag else item.text)
        scope = f" Decide only for {tag}." if tag else ""
        roles = item.roles
        if len(roles) > MAX_OPTIONS:
            raise RecommendationError(
                "config_error", f"Too many directions ({len(roles)} > {MAX_OPTIONS})."
            )
        if len(roles) > 1:
            prompts["role" + item.suffix] = Choice(INSTRUCTIONS + scope, roles)
        if item.graded:
            prompts["difficulty" + item.suffix] = Score(
                "Rate what remains undecided, independent of role, task length or file count."
                + scope,
                tuple(f"{key}: {meaning}" for key, meaning in _DIFFICULTY_MEANING.items()),
            )
    return DecisionRequest("\n\n".join(texts), prompts)


def difficulty_index(answer: ScoreAnswer) -> int:
    level = max(0, min(2, int(answer.score + 0.5)))
    if len(answer.probabilities) >= 2:
        first, second = sorted(answer.probabilities, key=lambda i: -answer.probabilities[i])[:2]
        if (
            abs(first - second) == 1
            and answer.probabilities[first] <= answer.probabilities[second] + 0.10
        ):
            return max(first, second)
    return level


def _combine(
    item: SeatQuestion, answers: Answers, config: DecisionModelConfig
) -> ChoiceAnswer | RecommendationError:
    roles = item.roles
    role = answers.get("role" + item.suffix)
    score = answers.get("difficulty" + item.suffix)
    if isinstance(role, DecisionError):
        return _recommendation_error(role, config)
    if role is None and len(roles) == 1:
        role = ChoiceAnswer(next(iter(roles)))
    if not isinstance(role, ChoiceAnswer) or role.choice not in roles:
        return RecommendationError("bad_response", "The decision model chose no listed role.")
    role_difficulties = {
        o.difficulty for o in item.options.values() if o.key == role.choice and o.difficulty
    }
    needs_score = item.graded and len(role_difficulties) > 1
    if needs_score and isinstance(score, DecisionError):
        return _recommendation_error(score, config)
    if needs_score and not isinstance(score, ScoreAnswer):
        return RecommendationError("bad_response", "Invalid difficulty score.")
    seats = item.seats_for(difficulty_index(score) if isinstance(score, ScoreAnswer) else 1)
    probabilities = {seats[k]: p for k, p in role.probabilities.items() if k in seats}
    confidence = role.confidence
    if len(roles) == 1 and isinstance(score, ScoreAnswer):
        confidence = score.confidence
        probabilities = {seats[role.choice]: 1.0}
    return ChoiceAnswer(seats[role.choice], probabilities, confidence)


async def decide_seats(
    config: DecisionModelConfig, questions: Sequence[SeatQuestion]
) -> list[ChoiceAnswer | RecommendationError]:
    request = seat_request(questions)
    try:
        client = decision_engine.client_for_config(config)
        answers = await asyncio.to_thread(client.evaluate, request)
    except DecisionError as exc:
        raise _recommendation_error(exc, config) from None
    return [_combine(item, answers, config) for item in questions]


def _recommendation_error(exc: DecisionError, config: DecisionModelConfig) -> RecommendationError:
    if exc.code == "no_key":
        return RecommendationError(
            "no_key",
            f"No API key is set for {config.provider} ({config.model}); choose a seat from "
            "list_members yourself.",
        )
    return RecommendationError(exc.code, exc.message)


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
            f"Specialist {label} matched, but no local AGN seat for this access={access} task has a usable clean "
            f"environment ({details}). Configure a local AGN seat and clean account in the "
            "AgentNave App."
        )
    return (
        f"Specialist {label} matched, but no local AGN seat for this access={access} task is configured. "
        "Configure a local AGN seat in the AgentNave App."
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
        bots = tuple(list_discoverable_bots()) if auto_specialists_enabled() else ()
    except (MemberFileError, SettingsFileError, OSError, ValueError) as exc:
        raise RecommendationError("config_error", str(exc)) from exc
    try:
        config = decision_config(document)
    except DecisionError as exc:
        raise RecommendationError(exc.code, exc.message) from exc
    return _Catalog(config, seats, bots=bots, host=host, excluded=excluded)


def _matching(catalog: _Catalog, access: Access, staged: bool) -> dict[str, CustomSeatStatus]:
    """All directions except images when the task cannot produce files."""
    return {
        seat_id: seat
        for seat_id, seat in catalog.seats.items()
        if seat.kind != IMAGE_KIND or (access == "write" and not staged)
    }


def _usable(
    catalog: _Catalog, access: Access, staged: bool = False
) -> dict[str, CustomSeatStatus] | RecommendationError:
    """The normal seats that can be dispatched now for this access, or why there are none."""
    matching = _matching(catalog, access, staged)
    usable = {seat_id: seat for seat_id, seat in matching.items() if seat.available is None}
    if not usable:
        reason = _no_candidates(access, matching)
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
    root = data_root()
    usable_local, unavailable_local = list_specialist_local_seats(
        catalog.host,
        catalog.excluded,
        access=access,
        staged=staged,
        root=root,
    )
    usable_local = local_levels(usable_local, access)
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
                        bot, access, unavailable_local, legacy_reason=legacy_reason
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
                blocked_reason=_specialist_blocked_message(bot, access, unavailable_local),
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
    return options


def _noted(found: Recommendation, staged: bool) -> Recommendation:
    """Keep the first-turn read-only constraint visible."""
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
            "Only one seat can be dispatched; the decision model was not called.",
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
                [SeatQuestion(task_text(task, access, staged), _described(options))],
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
    tasks: Sequence[BatchTaskSpec],
    host: Host,
    excluded: frozenset[str],
    *,
    indices: Sequence[int] | None = None,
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
            SeatQuestion(
                task_text(unpacked[index][0], unpacked[index][1], staged[index]),
                _described(options),
                (indices[index] if indices is not None else index) + 1,
            )
            for index, options in pending
        ]
        try:
            answers = await decide_seats(catalog.config, questions)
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
        weights = (
            {seat.id: seat.review_seat().weights() for seat in safe_seats().seats}
            if matching
            else {}
        )
        rows: list[seat_picks.PickSeat] = [
            _pick_seat(seat_id, seat, seat_id == picked, self.probabilities, weights.get(seat_id))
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
    weights: Sequence[int] | None = None,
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
    # Weights only line up with the choices while the file still lists the same ones.
    if weights is None or len(weights) != len(choices):
        weights = [1] * len(choices)
    for choice, weight in zip(choices, weights, strict=True):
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
                weight=weight,
            )
        )
    return {
        "id": seat_id,
        "name": seat.role,
        "kind": seat.kind,
        "probability": probabilities.get(seat_id) if probabilities is not None else None,
        "candidates": candidates,
    }


def _described(options: Mapping[str, _DecisionOption]) -> dict[str, Direction]:
    return {
        key: direction(opt.seat)
        if isinstance(opt, _NormalOption)
        else specialist_direction(opt.bot, opt.seat_option)
        if isinstance(opt, _SpecialistOption)
        else NO_MATCH
        for key, opt in options.items()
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
        (key for key in decision.probabilities if key != decision.choice and key in options),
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
        return f"No seat in your catalog can run this access={access} task; the decision model was not called."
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
    "Direction",
    "SeatQuestion",
    "direction",
    "specialist_direction",
    "local_levels",
    "NO_MATCH",
    "difficulty_index",
    "describe",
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
