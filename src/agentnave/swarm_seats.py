"""Resolve ordinary seats, explicit read-only reviews and leaf specialists for the controlled swarm channel."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from agentnave import accounts, provider_health
from agentnave.bot_roots import check_bot_start
from agentnave.bot_seats import check_session_seat, resolve_bot_target
from agentnave.bots import (
    STEWARD_BOT_ID,
    BotConfig,
    ResolvedBotSkill,
    general_memory_authorized,
    resolve_bot_identifier,
    verify_bot_skills,
)
from agentnave.collab.sidecar import SidecarError, SwarmSpec
from agentnave.extensions import disabled_message, extension_enabled, offered_bots
from agentnave.members import (
    ProviderName,
    apply_permission,
    apply_seat,
    auto_specialists_enabled,
    list_members,
    orchestration_enabled,
    read_members,
    read_permissions,
    role_seat,
)
from agentnave.models import ProviderOption
from agentnave.orchestration_roles import IMAGE_KIND, ReviewSeat
from agentnave.review_depth import REVIEW_WAIVED_NEXT, FittedReviewBrief, decide_depth
from agentnave.review_family import (
    MAX_IMPLEMENTERS,
    Implementer,
    ReviewFamily,
    cross_family,
    families,
    review_family,
)
from agentnave.review_implementers import group_implementers
from agentnave.review_settings import prefer_different_family
from agentnave.review_slots import is_review_slot, resolve_local_slots, resolve_review_slot_name
from agentnave.seat_fallbacks import (
    SeatFallback,
    select_with_group_fallback,
    unavailable_review_message,
)
from agentnave.seat_recommendation import (
    Recommendation,
    RecommendationError,
    check_decision_picker,
    check_review_depth,
    recommend,
    specialist_options,
)
from agentnave.store import Conversation, TaskRecord
from agentnave.task_isolation import check_resumed_cwd_not_redirected
from agentnave.task_start import (
    StartArguments,
    apply_task_defaults,
    check_session_account,
    effective_seat,
    is_image_seat,
    seat_for_resume_apply,
    uses_random_candidates,
)

if TYPE_CHECKING:
    from agentnave.conversations import Conversations


_REVIEW_NEXT = (
    "Dispatch one new reviewer per slot with dispatch BRIEF --seat <slot> --role <title> "
    "--access read, and put `record` in the review record."
)


class Brief(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    prompt: str = Field(min_length=1, max_length=32000)
    access: Literal["read", "write"]
    isolation: bool = False
    bot: str | None = Field(None, min_length=1, max_length=128)


class SeatBrief(Brief):
    # Judge only the review depth of the change whose title is prompt.
    review: FittedReviewBrief | None = None


class Dispatch(Brief):
    role: str | None = None
    # Models, or tasks of this group, that wrote the change a new review looks at.
    implementers: list[Annotated[str, Field(min_length=1, max_length=256)]] | None = Field(
        None, max_length=MAX_IMPLEMENTERS
    )
    seat: str | None = Field(None, min_length=1, max_length=128)
    session_id: str | None = Field(None, min_length=1, max_length=256)


@dataclass(frozen=True)
class Target:
    provider: ProviderName
    account: str | None
    options: dict[str, ProviderOption]
    seat: str | None
    cwd: Path
    resumed: TaskRecord | None
    fallback: SeatFallback | None
    bot: BotConfig | None = None
    resolved_skills: tuple[ResolvedBotSkill, ...] = ()
    include_general: bool = False
    inherited_from: str | None = None
    review_family: ReviewFamily | None = None


def list_seats(spec: SwarmSpec) -> dict[str, object]:
    members = list_members(
        spec.excluded_providers, spec.host, allow_native_subagent=False, queued=True
    )
    main = members.review.get("review-main")
    review_block = _review_block(spec, main is not None and main.configured)
    catalog = members.orchestration
    seats: list[dict[str, object]] = [
        {
            "seat": key,
            "role": card.role,
            "description": card.description,
            "access": card.access,
            "available": card.available is None,
            "reason": card.reason,
        }
        for key, card in catalog.candidates().items()
        if card.kind != IMAGE_KIND
    ]
    bots_doc, _bots_err = offered_bots()
    bots = [
        {"bot": b.id, "name": b.name or b.id, "description": b.description}
        for b in (bots_doc.bots if bots_doc is not None else ())
        if b.id != STEWARD_BOT_ID
    ]
    return {
        "picker": catalog.picker,
        "allowed_access": spec.allowed_access,
        "auto_specialists": auto_specialists_enabled(),
        "seats": seats,
        "review": {
            slot: {
                "access": "read",
                "available": review_block is None and status.available is None,
                "inherited_from": status.inherited_from,
                "reason": review_block or status.reason,
            }
            for slot, status in members.review.items()
        },
        "review_error": members.review_error,
        "review_settings": members.review_settings.model_dump(exclude_none=True)
        if members.review_settings is not None
        else None,
        "bots": bots,
    }


def check_access(spec: SwarmSpec, brief: Brief) -> None:
    if brief.access == "write" and spec.allowed_access != "write":
        raise SidecarError(
            403, "access_escalation_forbidden", "Read-only parent cannot dispatch writers"
        )


def check_implementers(req: Dispatch) -> None:
    """Before any decision-model call: implementers only fit a new review in a named slot."""
    if req.implementers is not None and (
        req.session_id is not None or req.bot is not None or not is_review_slot(req.seat)
    ):
        raise ValueError("implementers needs a review slot as seat, for a new review")


def check_specialists_enabled(bot_id: str) -> None:
    if not extension_enabled("specialists"):
        raise ValueError(disabled_message("specialists", f"Specialist {bot_id!r}"))


async def choose(spec: SwarmSpec, brief: Brief) -> Recommendation:
    check_access(spec, brief)
    if brief.bot is not None:
        check_specialists_enabled(brief.bot)
        bot = resolve_bot_identifier(brief.bot)
        options = specialist_options([bot], spec.host, spec.excluded_providers, queued=True)
        [(_key, opt)] = options.items()
        if opt.target is None:
            raise RecommendationError(
                "no_candidates", opt.blocked_reason or f"Specialist {bot.id!r} is unavailable"
            )
        return Recommendation(
            seat="",
            role=bot.name or bot.id,
            confidence=None,
            native=False,
            decision_model_called=False,
            candidates=[],
            provider=opt.target.provider,
            account=opt.target.account,
            model=opt.target.model,
            effort=opt.target.effort,
            fast=opt.target.fast,
            bot=bot.id,
            bot_name=bot.name,
            account_kind=opt.target.account_kind,
        )
    check_decision_picker(
        spec.host, "Use list-seats and choose an explicit seat or bot with picker=boss"
    )
    return await recommend(
        brief.prompt,
        brief.access,
        spec.host,
        spec.excluded_providers,
        isolated=brief.isolation,
        allow_bots=auto_specialists_enabled(),
        allow_images=False,
        allow_native_subagent=False,
        queued=True,
    )


async def review_depth(spec: SwarmSpec, brief: SeatBrief) -> dict[str, object]:
    assert brief.review is not None
    if brief.access != "read" or brief.bot is not None or brief.isolation:
        raise ValueError("Review depth takes a title with read access, and no bot or isolation")
    check_review_depth(spec.host)
    found = await decide_depth(brief.prompt, brief.review)
    return {
        "review": found,
        "next": REVIEW_WAIVED_NEXT if found["depth"] == "waived" else _REVIEW_NEXT,
    }


def _group_invocations(state: Conversation, spec: SwarmSpec) -> tuple[TaskRecord, set[str]]:
    """The lead's latest turn, and every invocation of its thread: each may have had workers."""
    parent = next(t for t in reversed(state.tasks) if t.invocation_id == spec.root_invocation_id)
    return parent, {
        t.invocation_id
        for t in state.tasks
        if t.swarm_role == "sub_boss"
        and t.invocation_id
        and (
            t.invocation_id == parent.invocation_id
            or (
                parent.session_id
                and t.session_id == parent.session_id
                and t.provider == parent.provider
                and t.account == parent.account
                and t.cwd == parent.cwd
            )
        )
    }


def _review_implementers(
    conversations: Conversations, spec: SwarmSpec, req: Dispatch
) -> list[Implementer]:
    state = conversations.records[spec.group_conversation_id].state
    lead, group = _group_invocations(state, spec)
    return group_implementers(
        conversations, state.manager_session, lead, group, req.implementers or ()
    )


def group_session(conversations: Conversations, spec: SwarmSpec, session_id: str) -> TaskRecord:
    """A conversation can contain unrelated native sessions. Match both the run and the thread."""
    state = conversations.records[spec.group_conversation_id].state
    _lead, parents = _group_invocations(state, spec)
    task = conversations.resume_task(session_id, None, None, workspace=state.manager_session)
    if (
        not task
        or task.swarm_role != "worker"
        or task.delegation_depth != 2
        or task.parent_invocation_id not in parents
        or task.root_invocation_id != task.parent_invocation_id
    ):
        raise SidecarError(403, "session_not_in_group", "Use a worker session from this group")
    check_session_account(
        conversations.session_records(session_id),
        session_id,
        cast(ProviderName, task.provider),
        task.account,
    )
    check_resumed_cwd_not_redirected(Path(task.cwd), task)
    if Path(task.cwd).resolve() != spec.cwd_boundary and not task.isolation_owned:
        raise ValueError("Resumed task is outside the group directory")
    return task


def _resolve_bot_swarm_target(
    conversations: Conversations,
    spec: SwarmSpec,
    bot_id: str,
    cwd: Path,
    resumed: TaskRecord | None,
) -> Target:
    check_specialists_enabled(bot_id)
    bot = resolve_bot_identifier(bot_id, root=conversations.root)
    check_bot_start(bot, conversations.root, action="starting or resuming a specialist")
    resolved_skills = tuple(verify_bot_skills(bot))
    include_general = general_memory_authorized(spec.host, conversations.root)
    if resumed is not None:
        if resumed.bot != bot.id:
            raise ValueError(f"session_id belongs to another worker, not bot {bot.id!r}")
        choice = check_session_seat(bot, resumed.provider, resumed.account, resumed.acp_profile)
        if not include_general and resumed.bot_general_memory is not False:
            raise ValueError(
                "session_id may contain general memory that is no longer authorized for this host"
            )
        provider: ProviderName = choice.provider
        account = resumed.account
        model = resumed.model or choice.model
        effort = (resumed.effort or "").strip() or None
        fast = resumed.fast
        acp_profile = choice.acp_profile
        fallback: SeatFallback | None = None
    else:
        picked = None
        for queued in (False, True):
            try:
                picked = resolve_bot_target(
                    bot,
                    spec.host,
                    spec.excluded_providers,
                    root=conversations.root,
                    queued=queued,
                )
                break
            except ValueError:
                if queued:
                    raise
        assert picked is not None
        provider = picked.provider
        account = picked.account
        model = picked.model
        effort = picked.effort
        fast = picked.fast
        acp_profile = picked.acp_profile
        fallback = picked.seat_fallback
    options: dict[str, ProviderOption] = {"model": model}
    if effort:
        options["effort"] = effort
    if fast is not None:
        options["fast"] = fast
    if acp_profile is not None:
        options["profile"] = acp_profile
    elif provider == "acp":
        from agentnave.acp_profiles import resolve_acp_profile

        if (resolved := resolve_acp_profile(None)) is not None:
            options["profile"] = resolved.id
    applied: list[str] = []
    if (members := read_members()) is not None:
        members.add_model_options("task", provider, model, options, applied)
    apply_permission(read_permissions(), provider, {}, options, applied)
    provider_health.check(
        conversations.root, [(provider, account, model)], resume=resumed is not None
    )
    return Target(
        provider=provider,
        account=account,
        options=options,
        seat=None,
        cwd=cwd,
        resumed=resumed,
        fallback=fallback,
        bot=bot,
        resolved_skills=resolved_skills,
        include_general=include_general,
    )


def _review_block(spec: SwarmSpec, main_configured: bool) -> str | None:
    if not orchestration_enabled(spec.host):
        return "Review dispatch is not enabled for this host. Report to the supervisor."
    if not main_configured:
        return "not_configured: review-main is missing. Report to the supervisor."
    return None


def _review_seat(spec: SwarmSpec, args: StartArguments) -> tuple[ReviewSeat, str | None] | None:
    resolved = resolve_review_slot_name(args.seat)
    if not resolved:
        return None
    slot, alias = resolved
    if alias:
        raise ValueError(f"Explicitly name the review slot {slot!r}")
    if args.access != "read":
        raise ValueError(f"Review slot {slot!r} is read-only")
    slots = resolve_local_slots()
    cfg = slots[slot]
    if block := _review_block(spec, slots["review-main"].seat is not None and cfg.seat is not None):
        raise ValueError(block)
    assert cfg.seat is not None
    return cfg.seat, cfg.inherited_from


def _resumed_reviewer(
    configured: ReviewSeat, resumed: TaskRecord
) -> tuple[ReviewSeat, SeatFallback | None]:
    """A recheck keeps its actual reviewer, including an ordered fallback on the same CLI."""
    default_acp: str | None = None
    if resumed.provider == "acp":
        from agentnave.acp_profiles import resolve_acp_profile

        try:
            resolved = resolve_acp_profile(None)
            default_acp = resolved.id if resolved is not None else None
        except ValueError:
            default_acp = None
    for index, choice in enumerate([configured, *configured.fallbacks]):
        choice_profile = (
            (choice.acp_profile if choice.acp_profile is not None else default_acp)
            if choice.provider == "acp"
            else choice.acp_profile
        )
        if (choice.provider, choice.account, choice.model, choice_profile) == (
            resumed.provider,
            resumed.account,
            resumed.model,
            resumed.acp_profile,
        ):
            fallback = (
                SeatFallback(position=index, skipped=[], note="Resumed reviewer") if index else None
            )
            return choice.alone(), fallback
    raise ValueError("Resumed reviewer is no longer configured for this slot")


def resolve_target(conversations: Conversations, spec: SwarmSpec, req: Dispatch) -> Target:
    check_access(spec, req)
    selectors = sum(bool(x) for x in (req.seat, req.bot, req.session_id))
    if selectors != 1 or (req.session_id and req.isolation):
        raise ValueError("Pass seat or bot for new work, or session_id alone for rework")
    check_implementers(req)
    resumed = group_session(conversations, spec, req.session_id) if req.session_id else None
    cwd = Path(resumed.cwd) if resumed else spec.cwd_boundary
    if req.bot is not None or (resumed is not None and resumed.bot is not None):
        bot_id = req.bot if req.bot is not None else resumed.bot  # type: ignore[union-attr]
        assert bot_id is not None
        return _resolve_bot_swarm_target(conversations, spec, bot_id, cwd, resumed)
    args = StartArguments(None, str(cwd), None, req.seat, req.access)
    fallback = None
    if resumed:
        args.resumed_task = resumed
        args.inherit(resumed)
    review = _review_seat(spec, args)
    configured, inherited_from = review or (None, None)
    implementers = (
        _review_implementers(conversations, spec, req) if review and not resumed else None
    )
    prefer = implementers is None or prefer_different_family()
    if resumed and configured:
        args.selected, fallback = _resumed_reviewer(configured, resumed)
    if not resumed:
        name = req.seat
        assert name
        if is_image_seat(name):
            raise ValueError("Tasks in Swarm mode cannot use image seats")
        configured = configured or role_seat(name, spec.host, required=True)
        assert configured
        avoid = families(implementers or ()) if prefer else frozenset[str]()
        for queued in (False, True):
            chosen, receipt = select_with_group_fallback(
                name,
                configured,
                spec.host,
                spec.excluded_providers,
                access=req.access,
                randomize=uses_random_candidates(name, spec.host),
                allow_native_subagent=False,
                queued=queued,
                avoid_families=avoid,
            )
            # A worker may wait for its account, so a busy reviewer of another family still goes
            # before a free one of an implementer's family.
            crosses = chosen is not None and cross_family(chosen.model, avoid)
            if chosen and (args.selected is None or crosses):
                args.selected, fallback = chosen, receipt
            if args.selected and (not avoid or crosses):
                break
        if not args.selected:
            if review and (
                problem := unavailable_review_message(
                    name,
                    configured,
                    spec.host,
                    spec.excluded_providers,
                    inherited_from=inherited_from,
                    queued=True,
                    allow_native_subagent=False,
                )
            ):
                raise ValueError(problem)
            raise ValueError(f"No usable candidate for {name!r}")
    args.resolve_seat(spec.host, allow_native_subagent=False)
    assert args.provider and args.seat
    accounts.resolve(args.provider, args.account)
    chosen = effective_seat(args, args.seat, spec.host)
    seat_for_apply = seat_for_resume_apply(chosen, args.provider, args, resumed is not None)
    options, seat_applied = apply_seat(
        seat_for_apply, args.provider, args.keep_fast_off(None, chosen)
    )
    options = args.apply_history(options, seat_for_apply, spec.host)
    if args.provider == "acp" and "profile" not in options:
        from agentnave.acp_profiles import resolve_acp_profile

        if (resolved_profile := resolve_acp_profile(None)) is not None:
            options["profile"] = resolved_profile.id
    options, _ = apply_task_defaults(
        args.provider,
        args.seat,
        options,
        seat_applied,
        spec.excluded_providers,
        spec.host,
        chosen,
        args.account,
    )
    model = provider_health.model_option(options)
    if resumed and review:
        # The controlled channel cannot override a session's model or CLI.
        health = provider_health.active(conversations.root)
        if match := provider_health.matching(health, args.provider, model, args.account):
            named, entry = match
            if entry["code"] == "frozen":
                stopped = provider_health.reason(args.provider, entry, named, account=args.account)
                raise ValueError(f"{args.seat}: {stopped} Report to the supervisor.")
            until = entry.get("reset") or entry["until"] or "cleared"
            raise ValueError(
                f"{args.seat} ({args.provider}/{model}): {entry['code']}, cooling down "
                f"until {until}. Report to the supervisor."
            )
    else:
        provider_health.check(
            conversations.root, [(args.provider, args.account, model)], resume=resumed is not None
        )
    return Target(
        args.provider,
        args.account,
        options,
        args.seat,
        cwd,
        resumed,
        fallback,
        inherited_from=inherited_from,
        review_family=review_family(model or "", implementers, prefer=prefer)
        if implementers is not None
        else None,
    )
