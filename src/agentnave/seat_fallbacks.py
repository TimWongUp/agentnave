"""Availability and ordered selection of the choices saved for an App seat."""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict

from agentnave import accounts, provider_health, quota_snapshot
from agentnave.host import Host
from agentnave.host_choice import native_seat_dispatch
from agentnave.models import ProviderOption
from agentnave.orchestration_roles import (
    CUSTOM_KIND,
    FallbackStatus,
    MeetingFallbackStatus,
    MeetingFileConfig,
    MeetingSeatChoice,
    MeetingSeatStatus,
    MeetingStatus,
    ProviderName,
    ReviewSeat,
    ReviewSeatStatus,
)
from agentnave.review_family import family_first, passed_over_reason

if TYPE_CHECKING:
    from agentnave.members import MemberFile, ModeStatus, PermissionFile


IMAGE_HOST_CLI_REASON = "Image CLI is the host's own CLI"
ORDERED_FALLBACK_NOTE = (
    "Earlier seat candidates were unavailable; used next configured candidate "
    "(user setting; do not redispatch)."
)
RANDOM_CANDIDATE_NOTE = (
    "Configured seat candidate drawn at random by its weight (user setting; do not redispatch)."
)
REVIEW_FAMILY_NOTE = (
    "Reviewers of another model family than the implementers' go first, each group in the "
    "configured order; see review_family (do not redispatch)."
)
LEAD_EXPLORER_NOTE = "General execution is disabled. Using general exploration for the team lead."
SPECIALIST_FALLBACK_NOTE = (
    "Specialist seat candidates were unavailable; fell back to same-difficulty general seat "
    "(user setting; do not redispatch)."
)


class SkippedChoice(TypedDict):
    provider: str
    model: NotRequired[str]
    reason: str
    account: NotRequired[str]


class SeatFallback(TypedDict):
    position: int
    skipped: list[SkippedChoice]
    fallback_seat: NotRequired[str]
    random: NotRequired[Literal[True]]
    note: str


_FROZEN_UNTIL_RE = re.compile(r"is frozen by the user until (\S+)")
_COOLDOWN_RE = re.compile(r"recently reported ([^;]+); cooling down (until (?:cleared|\S+))")


def compact_skipped_reason(reason: str) -> str:
    """Shorten verbose freeze/cooldown tutorials on successful start receipts (ADR-0107)."""
    if match := _FROZEN_UNTIL_RE.search(reason):
        return f"frozen until {match.group(1).rstrip('.')}"
    if "is frozen by the user" in reason:
        return "frozen"
    if match := _COOLDOWN_RE.search(reason):
        return f"{match.group(1).strip()} cooldown {match.group(2).strip().rstrip('.')}"
    return reason


def compact_seat_fallback(fallback: SeatFallback) -> SeatFallback:
    """Compact skipped freeze/cooldown tutorials while keeping position, random, and note."""
    result: SeatFallback = {
        "position": fallback["position"],
        "skipped": [
            {**item, "reason": compact_skipped_reason(item["reason"])}
            for item in fallback["skipped"]
        ],
        "note": fallback["note"],
    }
    if "fallback_seat" in fallback:
        result["fallback_seat"] = fallback["fallback_seat"]
    if "random" in fallback:
        result["random"] = fallback["random"]
    return result


def draw_below(total: int) -> int:
    """A number in range(total) from the OS's entropy; separated so tests can fix draws."""
    return secrets.randbelow(total)


def weighted_index(weights: Sequence[int], randrange: Callable[[int], int] | None = None) -> int:
    """Draw one index, each in proportion to its integer weight (ADR-0093)."""
    roll = (randrange or draw_below)(sum(weights))
    for index, weight in enumerate(weights):
        if roll < weight:
            return index
        roll -= weight
    raise ValueError("draw outside the total weight")


def weighted_order[T](
    items: Sequence[T], weights: Sequence[int], randrange: Callable[[int], int] | None = None
) -> list[T]:
    """Every item, drawn one by one by weight without replacement; the last one needs no draw."""
    pool = list(zip(items, weights, strict=True))
    ordered: list[T] = []
    while len(pool) > 1:
        item, _weight = pool.pop(weighted_index([weight for _, weight in pool], randrange))
        ordered.append(item)
    return ordered + [item for item, _weight in pool]


def lead_general_group(worker_enabled: bool) -> str:
    return "worker" if worker_enabled else "explorer"


def specialist_fallback_seat(
    seat_name: str | None,
    host: Host,
    access: Literal["read", "write"] | None = None,
    *,
    sub_boss: bool = False,
) -> tuple[str, ReviewSeat] | None:
    """A custom seat can fall back only to an enabled general seat of the same difficulty."""
    from agentnave.review_slots import resolve_review_slot_name
    from agentnave.seats import read_seats

    if not seat_name or resolve_review_slot_name(seat_name):
        return None
    catalog = read_seats()
    cards = catalog.visible(host)
    card = cards.get(seat_name.strip())
    if card is None or card.kind != CUSTOM_KIND or card.difficulty is None:
        return None
    groups: tuple[str, ...]
    if sub_boss:
        groups = (lead_general_group("worker" in catalog.enabled_roles),)
    else:
        groups = (
            ("explorer", "worker") if (access or card.access) == "read" else ("worker", "explorer")
        )
    for group in groups:
        for seat in cards.values():
            if seat.kind == group and seat.difficulty == card.difficulty:
                return seat.id, seat.review_seat()
        if access is None:
            break
    return None


def statuses[Role: str](
    seats: dict[Role, ReviewSeat],
    mode: ModeStatus,
    excluded: frozenset[str],
    host: Host,
    installed: Callable[[str], bool],
    document: MemberFile | None,
    health: dict[provider_health.Key, provider_health.Health],
    *,
    image_roles: frozenset[str] = frozenset(),
    full: Mapping[tuple[str, str | None], int] | None = None,
    allow_native_subagent: bool = True,
) -> dict[Role, ReviewSeatStatus]:
    from agentnave.members import single_review_status

    result: dict[Role, ReviewSeatStatus] = {}
    for role, seat in seats.items():
        choices = [c.alone() for c in [seat, *seat.fallbacks]]
        items = [
            single_review_status(
                {role: choice},
                mode,
                excluded,
                host,
                installed,
                document,
                health,
                full,
                image_roles=image_roles,
                allow_native_subagent=allow_native_subagent,
            )[role]
            for choice in choices
        ]
        if role in image_roles:
            for choice, item in zip(choices, items, strict=True):
                if accounts.is_host_account(host, choice.provider, choice.account):
                    item.available = False
                    item.reason = IMAGE_HOST_CLI_REASON
                    item.native = None
        for choice, item in zip(choices, items, strict=True):
            if item.reason is None and item.native:
                _, _, unmappable = native_seat_dispatch(host, choice.model, choice.effort or None)
                if unmappable is not None:
                    item.available = False
                    item.reason = unmappable
                    item.native = None
        position = next((i for i, item in enumerate(items) if item.reason is None), 0)
        selected = items[position].model_copy(deep=True)
        selected.fallback_position = position or None
        selected.choices = [
            FallbackStatus(
                provider=c.provider,
                model=c.model,
                effort=c.effort,
                fast=c.fast,
                account=c.account,
                acp_profile=c.acp_profile,
                weight=c.weight,
                available=item.reason is None,
                reason=item.reason,
                blocked_by=item.blocked_by,
                blocked_until=item.blocked_until,
                native=item.native,
            )
            for c, item in zip(choices, items, strict=True)
        ]
        selected.fallbacks = selected.choices[1:]
        result[role] = selected
    return result


def _skipped(choice: ReviewSeat, reason: str) -> SkippedChoice:
    skip = SkippedChoice(provider=choice.provider, model=choice.model, reason=reason)
    if choice.account is not None:
        skip["account"] = choice.account
    return skip


def _evaluate_seat_choices(
    seat: ReviewSeat,
    host: Host,
    excluded: frozenset[str],
    *,
    image: bool = False,
    randomize: bool = False,
    randrange: Callable[[int], int] | None = None,
    allow_native_subagent: bool = True,
    queued: bool = False,
    avoid_families: frozenset[str] = frozenset(),
) -> tuple[ReviewSeat | None, SeatFallback | None, list[SkippedChoice]]:
    """Evaluate a seat's configured choices; return (picked | None, receipt, skipped).

    avoid_families: model families a reviewer should not share; they are tried last (ADR-0172).
    """
    from agentnave.account_limits import full_accounts
    from agentnave.adapters import get_adapter
    from agentnave.members import (
        _member_modes,  # pyright: ignore[reportPrivateUsage]
        data_root,
        orchestration_enabled,
        read_members,
        single_review_status,
    )

    document = read_members()

    def installed(name: str) -> bool:
        return get_adapter(name).is_installed()

    mode = _member_modes(document, excluded, installed, cli_only=orchestration_enabled(host))[
        "task"
    ]
    health = provider_health.active(data_root())
    choices = [c.alone() for c in [seat, *seat.fallbacks]]
    full = {} if queued else full_accounts((c.provider, c.account) for c in choices)
    skipped: list[SkippedChoice] = []
    usable: list[tuple[int, ReviewSeat]] = []
    ordered = family_first(list(enumerate(choices)), lambda item: item[1].model, avoid_families)
    for tried, (index, choice) in enumerate(ordered):
        status = single_review_status(
            {"seat": choice},
            mode,
            excluded,
            host,
            installed,
            document,
            health,
            full,
            allow_native_subagent=allow_native_subagent,
        )["seat"]
        if image and accounts.is_host_account(host, choice.provider, choice.account):
            status.reason = IMAGE_HOST_CLI_REASON
        elif allow_native_subagent and status.reason is None and status.native:
            _, _, unmappable = native_seat_dispatch(host, choice.model, choice.effort or None)
            if unmappable is not None:
                status.reason = unmappable
        if status.reason is None:
            if not randomize:
                # Earlier configured choices that were left for later because of their family.
                skipped += [
                    _skipped(other, passed_over_reason(other.model, avoid_families))
                    for position, other in ordered[tried + 1 :]
                    if position < index
                ]
                note = REVIEW_FAMILY_NOTE if avoid_families else ORDERED_FALLBACK_NOTE
                receipt = (
                    SeatFallback(position=index, skipped=skipped, note=note) if skipped else None
                )
                return choice, receipt, skipped
            usable.append((index, choice))
        else:
            skipped.append(_skipped(choice, status.reason))
    if not usable:
        return None, None, skipped
    if len(usable) == 1:
        index, choice = usable[0]
        return (
            choice,
            SeatFallback(position=index, skipped=skipped, note=ORDERED_FALLBACK_NOTE)
            if index
            else None,
            skipped,
        )
    index, choice = usable[weighted_index([item.weight for _, item in usable], randrange)]
    return (
        choice,
        SeatFallback(position=index, skipped=skipped, random=True, note=RANDOM_CANDIDATE_NOTE),
        skipped,
    )


def select(
    seat: ReviewSeat,
    host: Host,
    excluded: frozenset[str],
    provider: ProviderName | None = None,
    *,
    image: bool = False,
    randomize: bool = False,
    randrange: Callable[[int], int] | None = None,
    allow_native_subagent: bool = True,
) -> tuple[ReviewSeat, SeatFallback | None]:
    """Pick a usable configured choice; leave failures to the existing dispatch path."""
    if provider is not None:
        return seat, None
    chosen, receipt, _skipped = _evaluate_seat_choices(
        seat,
        host,
        excluded,
        image=image,
        randomize=randomize,
        randrange=randrange,
        allow_native_subagent=allow_native_subagent,
    )
    return (chosen, receipt) if chosen is not None else (seat, None)


def select_with_group_fallback(
    seat_name: str | None,
    seat: ReviewSeat,
    host: Host,
    excluded: frozenset[str],
    *,
    access: Literal["read", "write"] | None = None,
    sub_boss: bool = False,
    image: bool = False,
    randomize: bool = False,
    randrange: Callable[[int], int] | None = None,
    allow_native_subagent: bool = True,
    queued: bool = False,
    avoid_families: frozenset[str] = frozenset(),
) -> tuple[ReviewSeat | None, SeatFallback | None]:
    """Pick a usable choice of seat, or fall back to its same-difficulty general group (ADR-0151 §2)."""
    chosen, receipt, skipped = _evaluate_seat_choices(
        seat,
        host,
        excluded,
        image=image,
        randomize=randomize,
        randrange=randrange,
        allow_native_subagent=allow_native_subagent,
        queued=queued,
        avoid_families=avoid_families,
    )
    if chosen is not None:
        return chosen, receipt
    group_fb = specialist_fallback_seat(seat_name, host, access, sub_boss=sub_boss)
    if group_fb is None:
        return None, None
    fallback_name, fallback_seat = group_fb
    fb_chosen, _fb_receipt, fb_skipped = _evaluate_seat_choices(
        fallback_seat,
        host,
        excluded,
        image=False,
        randomize=randomize,
        randrange=randrange,
        allow_native_subagent=allow_native_subagent,
        queued=queued,
    )
    if fb_chosen is None:
        return None, None
    receipt = group_fallback_receipt(fallback_name, skipped, fb_skipped, _fb_receipt)
    if sub_boss and fallback_name.startswith("explorer-"):
        receipt["note"] += " " + LEAD_EXPLORER_NOTE
    return fb_chosen, receipt


def group_fallback_receipt(
    name: str,
    skipped: list[SkippedChoice],
    fallback_skipped: list[SkippedChoice],
    receipt: SeatFallback | None,
) -> SeatFallback:
    result = SeatFallback(
        position=len(skipped) + (receipt["position"] if receipt else 0),
        fallback_seat=name,
        skipped=[*skipped, *fallback_skipped],
        note=SPECIALIST_FALLBACK_NOTE,
    )
    if receipt and receipt.get("random"):
        result["random"] = True
    return result


def _earliest_health_reset(
    choices: Sequence[ReviewSeat],
    health: Mapping[provider_health.Key, provider_health.Health],
) -> str | None:
    earliest: datetime | None = None
    for choice in choices:
        match = provider_health.matching(health, choice.provider, choice.model, choice.account)
        if match is None:
            continue
        raw = match[1].get("reset") or match[1].get("until")
        if not raw:
            continue
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        parsed = parsed.astimezone(UTC)
        if earliest is None or parsed < earliest:
            earliest = parsed
    if earliest is None:
        return None
    return earliest.strftime("%Y-%m-%dT%H:%M:%SZ")


def unavailable_review_message(
    slot: str,
    seat: ReviewSeat,
    host: Host,
    excluded: frozenset[str],
    *,
    inherited_from: str | None = None,
    queued: bool = False,
    allow_native_subagent: bool = True,
) -> str | None:
    """Return a diagnostic message when every candidate of a configured review slot is unusable."""
    from agentnave.account_limits import full_accounts
    from agentnave.adapters import get_adapter
    from agentnave.members import (
        _member_modes,  # pyright: ignore[reportPrivateUsage]
        data_root,
        orchestration_enabled,
        read_members,
    )

    document = read_members()

    def installed(name: str) -> bool:
        return get_adapter(name).is_installed()

    mode = _member_modes(document, excluded, installed, cli_only=orchestration_enabled(host))[
        "task"
    ]
    health = provider_health.active(data_root())
    choices = [c.alone() for c in [seat, *seat.fallbacks]]
    full = {} if queued else full_accounts((c.provider, c.account) for c in choices)
    slot_status = statuses(
        {slot: seat},
        mode,
        excluded,
        host,
        installed,
        document,
        health,
        full=full,
        allow_native_subagent=allow_native_subagent,
    )[slot]
    if slot_status.reason is None:
        return None
    reasons: list[str] = []
    # statuses() already evaluated every candidate (including native_seat_dispatch and image checks).
    for choice, reason in zip(
        choices, (choice.reason for choice in slot_status.choices), strict=True
    ):
        label = f"{choice.provider}/{choice.model}"
        if choice.account is not None:
            label += f" (account {choice.account!r})"
        reasons.append(f"{label}: {reason or 'unavailable'}")
    scope = (
        f"{slot} seat (inherited from {inherited_from})"
        if inherited_from is not None
        else f"{slot} seat (configured; no fallback to review-main)"
        if slot in ("review-quick", "review-verify")
        else f"{slot} seat"
    )
    parts = [f"All candidates for {scope} are unavailable: {'; '.join(reasons)}."]
    if earliest := _earliest_health_reset(choices, health):
        parts.append(f"Earliest reset: {earliest}.")
    if rep := slot_status.replacement:
        rep_target = f"{rep.provider} account {rep.account!r}" if rep.account else rep.provider
        opts = f" with {rep.provider_options}" if rep.provider_options else ""
        parts.append(f"Suggested replacement: {rep_target}{opts} ({rep.reason}).")
    return " ".join(parts)


def _discussion_choice_state(
    choice: MeetingSeatChoice,
    options: Mapping[str, ProviderOption],
    *,
    document: MemberFile | None,
    permissions: PermissionFile | None,
    excluded: frozenset[str],
    installed: Callable[[str], bool],
    health: Mapping[provider_health.Key, provider_health.Health],
    mode_members: Sequence[object] = (),
) -> tuple[dict[str, ProviderOption], list[str], str | None, str | None, str | None]:
    """Evaluate one meeting seat candidate; return (options, applied, model, effort, reason)."""
    from agentnave.members import MemberStatus, apply_member, fast_refusal

    try:
        accounts.resolve(choice.provider, choice.account)
    except ValueError as exc:
        return {}, [], None, None, str(exc)
    try:
        effective, applied = apply_member(
            document,
            "discussion",
            choice.provider,
            choice.options(options),
            excluded,
            permissions=permissions,
        )
    except ValueError as exc:
        return {}, [], None, None, str(exc)
    model = str(effective["model"]) if "model" in effective else None
    effort = str(effective["effort"]) if "effort" in effective else None
    if match := provider_health.matching(health, choice.provider, model, choice.account):
        return (
            effective,
            applied,
            model,
            effort,
            provider_health.reason(choice.provider, match[1], match[0], account=choice.account),
        )
    if block := quota_snapshot.blocking(None, choice.provider, choice.account, model):
        return effective, applied, model, effort, block.reason
    if not installed(choice.provider):
        return effective, applied, model, effort, "CLI is not installed"
    bad_member = next(
        (
            m
            for m in mode_members
            if isinstance(m, MemberStatus)
            and m.provider == choice.provider
            and m.model in (model, "*")
            and m.error is not None
        ),
        None,
    )
    if bad_member is not None:
        return effective, applied, model, effort, bad_member.error
    if effective.get("fast") is True and model is not None:
        refusal = fast_refusal(choice.provider, choice.account, model, Path.cwd())
        return effective, applied, model, effort, refusal
    return effective, applied, model, effort, None


def meeting_statuses(
    meeting: MeetingFileConfig,
    mode: ModeStatus,
    installed: Callable[[str], bool],
    document: MemberFile | None,
    health: Mapping[provider_health.Key, provider_health.Health],
    *,
    full: Mapping[tuple[str, str | None], int] | None = None,
    permissions: PermissionFile | None = None,
) -> MeetingStatus:
    """Resolve current availability for every configured meeting seat and its fallbacks."""
    from agentnave.account_limits import full_reason

    full = full or {}
    seats_out: list[MeetingSeatStatus | None] = []
    padded = [*meeting.seats, *([None] * max(0, meeting.count - len(meeting.seats)))]
    for seat in padded[: meeting.count]:
        if seat is None:
            seats_out.append(None)
            continue
        choices = [seat.alone(), *seat.fallbacks]
        evaluated: list[tuple[str | None, str | None, str | None]] = []
        for choice in choices:
            _, _, model, effort, reason = _discussion_choice_state(
                choice,
                {},
                document=document,
                permissions=permissions,
                excluded=frozenset(),
                installed=installed,
                health=health,
                mode_members=mode.members,
            )
            if (
                reason is None
                and (limit := full.get((choice.provider, choice.account))) is not None
            ):
                reason = full_reason(choice.provider, choice.account, limit)
            evaluated.append((model, effort, reason))
        position = next((i for i, item in enumerate(evaluated) if item[2] is None), 0)
        picked = choices[position]
        picked_model, picked_effort, picked_reason = evaluated[position]
        seats_out.append(
            MeetingSeatStatus(
                provider=picked.provider,
                account=picked.account,
                model=picked_model,
                effort=picked_effort,
                pinned=True if picked.pinned else None,
                available=False if picked_reason is not None else None,
                reason=picked_reason,
                fallback_position=position or None,
                fallbacks=[
                    MeetingFallbackStatus(
                        provider=choice.provider,
                        account=choice.account,
                        model=model,
                        effort=effort,
                        pinned=True if choice.pinned else None,
                        available=reason is None,
                        reason=reason,
                    )
                    for choice, (model, effort, reason) in zip(
                        choices[1:], evaluated[1:], strict=True
                    )
                ],
            )
        )
    return MeetingStatus(count=meeting.count, seats=seats_out)


def select_meeting_choice(
    primary: MeetingSeatChoice,
    fallbacks: Sequence[MeetingSeatChoice],
    options: Mapping[str, ProviderOption],
    *,
    document: MemberFile | None,
    permissions: PermissionFile | None,
    excluded: frozenset[str],
    installed: Callable[[str], bool],
    health: Mapping[provider_health.Key, provider_health.Health],
    remaining_slots: dict[tuple[str, str], int | None],
    limits: Mapping[str, int | None],
) -> tuple[MeetingSeatChoice, dict[str, ProviderOption], list[str], SeatFallback | None]:
    """Pick the first usable meeting seat candidate in order; record skipped choices."""
    from agentnave.account_limits import full_reason

    if "model" in options or not fallbacks:
        try:
            bucket = (
                primary.provider,
                accounts.concurrency_bucket(primary.provider, primary.account),
            )
            if (rem := remaining_slots.get(bucket)) is not None and rem > 0:
                remaining_slots[bucket] = rem - 1
        except (OSError, ValueError):
            pass
        return primary, {}, [], None

    choices = [primary, *fallbacks]
    skipped: list[SkippedChoice] = []
    for index, choice in enumerate(choices):
        effective, applied, model, _, reason = _discussion_choice_state(
            choice,
            options,
            document=document,
            permissions=permissions,
            excluded=excluded,
            installed=installed,
            health=health,
        )
        bucket: tuple[str, str] | None = None
        if reason is None:
            try:
                bucket = (
                    choice.provider,
                    accounts.concurrency_bucket(choice.provider, choice.account),
                )
            except (OSError, ValueError) as exc:
                reason = str(exc)
            else:
                if (rem := remaining_slots.get(bucket)) is not None and rem <= 0:
                    limit = limits.get(choice.provider)
                    reason = (
                        full_reason(choice.provider, choice.account, limit)
                        if limit is not None
                        else "account concurrency limit reached"
                    )
        if reason is None:
            if bucket is not None and (rem := remaining_slots.get(bucket)) is not None:
                remaining_slots[bucket] = rem - 1
            receipt = (
                SeatFallback(position=index, skipped=skipped, note=ORDERED_FALLBACK_NOTE)
                if index
                else None
            )
            return choice, effective, applied, receipt
        skip = SkippedChoice(provider=choice.provider, reason=reason)
        if model is not None:
            skip["model"] = model
        if choice.account is not None:
            skip["account"] = choice.account
        skipped.append(skip)
    return primary, {}, [], None
