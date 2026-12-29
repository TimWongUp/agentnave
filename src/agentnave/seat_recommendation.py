"""Recommend one of the user's own seats for a task with a decision model (ADR-0087, ADR-0123).

The service only recommends; the boss dispatches with start_agent and may choose otherwise.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from agentnave import decision_engine, seat_picks
from agentnave.bot_seats import SpecialistTarget, resolve_bot_target
from agentnave.bots import BotConfig, list_discoverable_bots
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
    list_members,
    orchestration_enabled,
    orchestration_mode,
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
from agentnave.seat_fallbacks import LEAD_EXPLORER_NOTE, lead_general_group
from agentnave.seats import read_decision_model, read_seats, safe_seats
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
    fast: bool | None = None  # a specialist's saved speed, when on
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


def task_question(
    task: str,
    access: Access,
    staged: bool,
    options: Mapping[str, Direction],
    index: int | None = None,
    *,
    sub_boss: bool,
) -> SeatQuestion:
    question = SeatQuestion("", options, index, sub_boss=sub_boss)
    text = f"Task:\n{clip_for_decision(task)}\nRequired access: {access}"
    if staged:
        text += "\n" + (_STAGED_TASK if (not sub_boss or question.graded) else STAGED_NOTE)
    return SeatQuestion(text, options, index, sub_boss=sub_boss)


INSTRUCTIONS = (
    "Pick the role that best fits the main deliverable. Choose a specialty or specialist "
    "only for a clear match, even if blocked. For ordinary code prefer general exploration "
    "for investigation and general execution for implementation."
)
_LEAD_INSTRUCTIONS = (
    "Choose a team lead for the whole assignment, regardless of this turn's access. "
    "Choose a custom specialty only for a clear match. Otherwise choose the general role "
    "or no match if there is no general role."
)
NO_SPECIALIST_MATCH_KEY = "none:no_match"
NO_LEAD_MATCH = "No usable general seat or matching custom seat for sub_boss."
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


def sub_boss_seats(
    seats: Mapping[str, CustomSeatStatus | SeatMetadata], *, worker_enabled: bool
) -> set[str]:
    """Choose the general group before accounting for temporarily unavailable seats."""
    general = lead_general_group(worker_enabled)
    return {
        name
        for name, seat in seats.items()
        if seat.kind in (general, "custom") and seat.difficulty != "easy"
    }


def sub_boss_note(
    difficulty: CustomSeatDifficulty | None,
    available: Collection[CustomSeatDifficulty] | None = None,
) -> str | None:
    if difficulty is None:
        return None
    tiers = set(available) if available is not None else {difficulty}
    if difficulty == "medium" and "hard" not in tiers:
        return "No usable hard seat in this direction. Selected medium for the team lead."
    if difficulty == "hard" and "medium" not in tiers:
        return "No usable medium seat in this direction. Selected hard for the team lead."
    return None


def specialist_direction(bot: BotConfig) -> Direction:
    return Direction(f"bot:{bot.id}", f"{specialist_label(bot)}: {bot.description}")


NO_MATCH = Direction(NO_SPECIALIST_MATCH_KEY, "No specialist matches this task.")


@dataclass(frozen=True)
class SeatQuestion:
    text: str
    options: Mapping[str, Direction]
    index: int | None = None
    sub_boss: bool = False

    @property
    def roles(self) -> dict[str, str]:
        return {opt.key: opt.label for opt in self.options.values()}

    @property
    def suffix(self) -> str:
        return str(self.index) if self.index is not None else ""

    @property
    def graded(self) -> bool:
        by_role: dict[str, set[CustomSeatDifficulty]] = {}
        for opt in self.options.values():
            if opt.difficulty:
                by_role.setdefault(opt.key, set()).add(opt.difficulty)
        return any(len(levels) > 1 for levels in by_role.values())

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
        if item.sub_boss and NO_SPECIALIST_MATCH_KEY in roles:
            roles[NO_SPECIALIST_MATCH_KEY] = "No custom specialty matches this task."
        if len(roles) > MAX_OPTIONS:
            raise RecommendationError(
                "config_error", f"Too many directions ({len(roles)} > {MAX_OPTIONS})."
            )
        if len(roles) > 1:
            instructions = _LEAD_INSTRUCTIONS if item.sub_boss else INSTRUCTIONS
            prompts["role" + item.suffix] = Choice(instructions + scope, roles)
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
    worker_enabled: bool = False
    bots: tuple[BotConfig, ...] = ()
    host: Host | None = None
    excluded: frozenset[str] = frozenset()
    queued: bool = False


@dataclass(frozen=True, slots=True)
class _NormalOption:
    seat_id: str
    seat: CustomSeatStatus


@dataclass(frozen=True, slots=True)
class SpecialistOption:
    """One specialist and what its own seat runs now, or why it cannot run."""

    bot: BotConfig
    target: SpecialistTarget | None
    blocked_reason: str | None = None


@dataclass(frozen=True, slots=True)
class _NoMatchOption:
    reason: str


type _DecisionOption = _NormalOption | SpecialistOption | _NoMatchOption


def specialist_label(bot: BotConfig) -> str:
    if bot.name and bot.name != bot.id:
        return f"{bot.id} ({bot.name})"
    return bot.id


def specialist_options(
    bots: Sequence[BotConfig],
    host: Host,
    excluded: frozenset[str],
    *,
    queued: bool = False,
) -> dict[str, SpecialistOption]:
    """Every specialist under its direction key; a blocked one still matches, so the boss hears
    why instead of getting an ordinary seat in its place."""
    options: dict[str, SpecialistOption] = {}
    for bot in bots:
        try:
            option = SpecialistOption(bot, resolve_bot_target(bot, host, excluded, queued=queued))
        except ValueError as exc:
            option = SpecialistOption(bot, None, str(exc))
        options[f"bot:{bot.id}"] = option
    return options


def _catalog(
    host: Host,
    excluded: frozenset[str],
    *,
    allow_bots: bool = True,
    allow_native_subagent: bool = True,
    queued: bool = False,
) -> _Catalog:
    try:
        members = list_members(
            excluded, host, allow_native_subagent=allow_native_subagent, queued=queued
        )
        if members.orchestration_error:
            raise MemberFileError(members.orchestration_error)
        status = members.orchestration
        if not status.enabled or status.picker != "decision":
            raise RecommendationError(
                "not_enabled",
                "Seat recommendation is not enabled for this supervisor; choose a seat from list_members yourself.",
            )
        seats = status.candidates()
        document = read_decision_model()
        bots = tuple(list_discoverable_bots()) if allow_bots and auto_specialists_enabled() else ()
    except (MemberFileError, SettingsFileError, OSError, ValueError) as exc:
        raise RecommendationError("config_error", str(exc)) from exc
    try:
        config = decision_config(document)
    except DecisionError as exc:
        raise RecommendationError(exc.code, exc.message) from exc
    return _Catalog(
        config,
        seats,
        worker_enabled="worker" in status.scopes,
        bots=bots,
        host=host,
        excluded=excluded,
        queued=queued,
    )


def _matching(
    catalog: _Catalog, access: Access, staged: bool, *, allow_images: bool = True
) -> dict[str, CustomSeatStatus]:
    """All directions except images when the task cannot produce files."""
    return {
        seat_id: seat
        for seat_id, seat in catalog.seats.items()
        if seat.kind != IMAGE_KIND or (allow_images and access == "write" and not staged)
    }


def _usable(
    catalog: _Catalog, access: Access, staged: bool = False, *, allow_images: bool = True
) -> dict[str, CustomSeatStatus] | RecommendationError:
    """The normal seats that can be dispatched now for this access, or why there are none."""
    matching = _matching(catalog, access, staged, allow_images=allow_images)
    usable = {seat_id: seat for seat_id, seat in matching.items() if seat.available is None}
    if not usable:
        reason = _no_candidates(access, matching)
        return RecommendationError("no_candidates", f"{reason} {STAGED_NOTE}" if staged else reason)
    return usable


def _options_for_task(
    catalog: _Catalog,
    access: Access,
    staged: bool = False,
    *,
    allow_images: bool = True,
    sub_boss: bool = False,
) -> dict[str, _DecisionOption] | RecommendationError:
    """Build legal decision options for one task (normal seats and/or specialists)."""
    usable_or_err = _usable(catalog, access, staged, allow_images=allow_images)
    usable_normal = {} if isinstance(usable_or_err, RecommendationError) else usable_or_err
    spec_opts = (
        specialist_options(catalog.bots, catalog.host, catalog.excluded, queued=catalog.queued)
        if catalog.host is not None
        else {}
    )

    if not usable_normal and not spec_opts:
        assert isinstance(usable_or_err, RecommendationError)
        return usable_or_err

    options: dict[str, _DecisionOption] = {}
    if sub_boss:
        eligible = sub_boss_seats(usable_normal, worker_enabled=catalog.worker_enabled)
        usable_normal = {key: seat for key, seat in usable_normal.items() if key in eligible}
        if not usable_normal:
            reason = (
                "No usable medium or hard seat can be dispatched for sub_boss "
                "(easy seats are excluded from automatic sub_boss selection)."
            )
            return RecommendationError(
                "no_candidates", f"{reason} {STAGED_NOTE}" if staged else reason
            )
        if all(seat.kind == "custom" for seat in usable_normal.values()):
            options[NO_SPECIALIST_MATCH_KEY] = _NoMatchOption(
                f"{NO_LEAD_MATCH} {STAGED_NOTE}" if staged else NO_LEAD_MATCH
            )
    for seat_id, seat in usable_normal.items():
        options[seat_id] = _NormalOption(seat_id, seat)
    options.update(spec_opts)
    if spec_opts and not usable_normal:
        assert isinstance(usable_or_err, RecommendationError)
        options[NO_SPECIALIST_MATCH_KEY] = _NoMatchOption(usable_or_err.message)
    return options


def _direction_difficulties(
    seat_id: str, options: Mapping[str, _DecisionOption] | None
) -> frozenset[CustomSeatDifficulty] | None:
    if not options:
        return None
    chosen = options.get(seat_id)
    if not isinstance(chosen, _NormalOption):
        return None
    key = direction(chosen.seat).key
    return frozenset(
        opt.seat.difficulty
        for opt in options.values()
        if isinstance(opt, _NormalOption)
        and direction(opt.seat).key == key
        and opt.seat.difficulty is not None
    )


def _noted(
    found: Recommendation,
    staged: bool,
    sub_boss: bool,
    options: Mapping[str, _DecisionOption] | None = None,
) -> Recommendation:
    notes = [found.note, STAGED_NOTE if staged else None]
    if sub_boss:
        chosen = options.get(found.seat) if options else None
        if isinstance(chosen, _NormalOption) and chosen.seat.kind == "explorer":
            notes.append(LEAD_EXPLORER_NOTE)
        notes.append(sub_boss_note(found.difficulty, _direction_difficulties(found.seat, options)))
    return replace(found, note=" ".join(filter(None, notes)) or None)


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
    if isinstance(option, SpecialistOption) and option.target is not None:
        return Candidate(
            "",
            option.bot.name or option.bot.id,
            probability,
            provider=option.target.provider,
            account=option.target.account,
            bot=option.bot.id,
            bot_name=option.bot.name,
            account_kind=option.target.account_kind,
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
    # A specialist always comes with a seat or the no-match option beside it.
    raise AssertionError("a lone option is an ordinary seat")


REVIEW_DEPTH_NOT_ENABLED = (
    "The decision model does not judge review depth here (review_settings.auto_depth is off or "
    "the host is in meetings-only mode); set the depth yourself per agn-review."
)


def check_review_depth(host: Host | None) -> None:
    """Refuse unless the decision model judges review depth, whoever picks ordinary seats.
    Only meetings-only mode excludes reviews. T3 Code checks its own mode."""
    from agentnave.review_settings import auto_depth

    try:
        if host is not None:
            auto_specialists_enabled()  # reads orchestration.json
        enabled = auto_depth()
    except (ValueError, OSError) as exc:
        raise RecommendationError("config_error", str(exc)) from exc
    if not enabled or (host is not None and orchestration_mode(host) == "meetings"):
        raise RecommendationError("not_enabled", REVIEW_DEPTH_NOT_ENABLED)


def check_decision_picker(host: Host, refusal: str) -> None:
    """Refuse unless the decision model picks seats; a broken file is reported as
    such rather than read as picker=boss."""
    try:
        auto_specialists_enabled()  # reads orchestration.json
        picker = read_seats().picker
    except (ValueError, OSError) as exc:
        raise RecommendationError("config_error", str(exc)) from exc
    if picker != "decision" or not orchestration_enabled(host):
        raise RecommendationError("not_enabled", refusal)


@scoped
async def recommend(
    task: str,
    access: Access,
    host: Host,
    excluded: frozenset[str],
    *,
    isolated: bool = False,
    allow_bots: bool = True,
    allow_native_subagent: bool = True,
    allow_images: bool = True,
    sub_boss: bool = False,
    queued: bool = False,
) -> Recommendation:
    """isolated: the task starts in a new isolated directory; see STAGED_NOTE."""
    staged = _staged(access, isolated)
    pick = _Pick(host, task, access, staged, allow_images=allow_images and not sub_boss)
    try:
        pick.catalog = _catalog(
            host,
            excluded,
            allow_bots=allow_bots and not sub_boss,
            allow_native_subagent=allow_native_subagent and not sub_boss,
            queued=queued,
        )
        options = _options_for_task(
            pick.catalog,
            access,
            staged,
            allow_images=pick.allow_images,
            sub_boss=sub_boss,
        )
        if isinstance(options, RecommendationError):
            raise options
        pick.options = options
        if len(options) == 1:
            found = _only(next(iter(options.values())))
        else:
            pick.start()
            [decision] = await decide_seats(
                pick.catalog.config,
                [task_question(task, access, staged, _described(options), sub_boss=sub_boss)],
            )
            if isinstance(decision, RecommendationError):
                raise decision
            pick.probabilities = decision.probabilities
            found = _chosen(decision, options)
    except RecommendationError as exc:
        pick.record(exc)
        raise
    found = _noted(found, staged, sub_boss, pick.options)
    pick.record(found)
    return found


type BatchTaskSpec = tuple[str, Access, bool]


@scoped
async def recommend_many(
    tasks: Sequence[BatchTaskSpec],
    host: Host,
    excluded: frozenset[str],
    *,
    indices: Sequence[int] | None = None,
    sub_boss_positions: frozenset[int] = frozenset(),
) -> list[Recommendation | RecommendationError]:
    """One recommendation for each task, in order, from at most one decision request.

    A task is its prompt, its access, and whether it starts in a new isolated directory. A task with no dispatchable seat, or a decision the model
    answered badly, is a RecommendationError in its place. A failure of the request itself raises,
    and then no task has a recommendation.
    """
    staged = [_staged(access, isolated) for _, access, isolated in tasks]
    picks = [
        _Pick(host, task, access, staged[index], allow_images=index not in sub_boss_positions)
        for index, (task, access, _) in enumerate(tasks)
    ]
    try:
        catalog = _catalog(host, excluded)
        sub_boss_catalog = (
            _catalog(host, excluded, allow_bots=False, allow_native_subagent=False)
            if sub_boss_positions
            else None
        )
    except RecommendationError as exc:
        for pick in picks:
            pick.record(exc)
        raise
    results: list[Recommendation | RecommendationError | None] = [None] * len(tasks)
    pending: list[tuple[int, dict[str, _DecisionOption]]] = []
    for index, (_, access, _) in enumerate(tasks):
        is_sub_boss = index in sub_boss_positions
        item_catalog = sub_boss_catalog if is_sub_boss and sub_boss_catalog is not None else catalog
        picks[index].catalog = item_catalog
        options = _options_for_task(
            item_catalog,
            access,
            staged[index],
            allow_images=picks[index].allow_images,
            sub_boss=is_sub_boss,
        )
        if isinstance(options, RecommendationError):
            results[index] = options
        else:
            picks[index].options = options
            if len(options) == 1:
                results[index] = _only(next(iter(options.values())))
            else:
                picks[index].start()
                pending.append((index, options))
    if pending:
        questions: list[SeatQuestion] = [
            task_question(
                tasks[index][0],
                tasks[index][1],
                staged[index],
                _described(options),
                (indices[index] if indices is not None else index) + 1,
                sub_boss=index in sub_boss_positions,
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
                try:
                    results[index] = _chosen(answer, options)
                except RecommendationError as exc:
                    results[index] = exc
    for index, (pick, result) in enumerate(zip(picks, results, strict=True)):
        if isinstance(result, Recommendation):
            result = _noted(result, staged[index], index in sub_boss_positions, pick.options)
            results[index] = result
        if result is not None:
            pick.record(result)
    return [result for result in results if result is not None]


class _Pick:
    """What one pick is recorded with in seat-picks/ (ADR-0150)."""

    def __init__(
        self, host: Host, task: str, access: Access, staged: bool, *, allow_images: bool
    ) -> None:
        self.allow_images = allow_images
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
        matching = (
            _matching(catalog, self.access, self.staged, allow_images=self.allow_images)
            if catalog
            else {}
        )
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
                if isinstance(opt, SpecialistOption):
                    rows.append(specialist_pick(key, opt, key == picked, self.probabilities))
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
            picked = f"bot:{result.bot}" if result.bot is not None else result.seat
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


def specialist_pick(
    key: str,
    option: SpecialistOption,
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
        "id": key,
        "name": specialist_label(option.bot),
        "kind": "specialist",
        "probability": probabilities.get(key) if probabilities is not None else None,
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
        else specialist_direction(opt.bot)
        if isinstance(opt, SpecialistOption)
        else NO_MATCH
        for key, opt in options.items()
    }


def _chosen(decision: ChoiceAnswer, options: Mapping[str, _DecisionOption]) -> Recommendation:
    if decision.choice not in options:
        raise RecommendationError("bad_response", "The decision model chose no listed seat.")
    chosen = options[decision.choice]
    if isinstance(chosen, _NoMatchOption):
        raise RecommendationError("no_candidates", chosen.reason)
    if isinstance(chosen, SpecialistOption) and (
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
    assert isinstance(chosen, SpecialistOption) and chosen.target is not None
    return Recommendation(
        "",
        chosen.bot.name or chosen.bot.id,
        decision.confidence,
        False,
        True,
        candidates,
        model=chosen.target.model,
        effort=chosen.target.effort,
        fast=chosen.target.fast,
        provider=chosen.target.provider,
        account=chosen.target.account,
        bot=chosen.bot.id,
        bot_name=chosen.bot.name,
        account_kind=chosen.target.account_kind,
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
    "NO_LEAD_MATCH",
    "Direction",
    "SeatQuestion",
    "direction",
    "sub_boss_seats",
    "sub_boss_note",
    "specialist_direction",
    "SpecialistOption",
    "specialist_label",
    "specialist_options",
    "specialist_pick",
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
    "check_decision_picker",
    "check_review_depth",
    "recommend_many",
    "seat_request",
    "task_question",
]
