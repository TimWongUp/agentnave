"""The MCP projection of list_members rows: one summary row per CLI unless a CLI is expanded.

Seat selection reads the full rows from members.list_members; only the tool output is shortened.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal, get_args

from pydantic import Field

from agentnave.members import ListedMember, MemberDetails, Mode, ProviderName
from agentnave.orchestration_roles import (
    CustomSeatDifficulty,
    CustomSeatStatus,
    Difficulty,
    MeetingSeatStatus,
    MeetingStatus,
    OrchestrationStatus,
    Picker,
    ReviewRole,
    ReviewSlot,
    ReviewSlotStatus,
    SeatReplacement,
    StrictModel,
)

DEFAULT_ACCOUNT = "default"
_MODES: tuple[Mode, ...] = get_args(Mode.__value__)


class ModeDefault(StrictModel):
    model: str
    effort: str | None = Field(default=None, exclude_if=lambda v: v is None)


class MemberSummary(StrictModel):
    provider: ProviderName
    model_count: int
    any_model: bool = Field(default=False, exclude_if=lambda v: not v)
    defaults: dict[Mode, ModeDefault] = Field(
        default_factory=dict[Mode, ModeDefault], exclude_if=lambda v: not v
    )
    # None means all modes; [] means configured but not permitted in any mode.
    modes: list[Mode] | None = None
    accounts: list[str] = Field(min_length=1)
    error: str | None = Field(default=None, exclude_if=lambda v: v is None)


class ExpandedMember(MemberDetails):
    accounts: list[str] = Field(min_length=1)
    modes: list[Mode] | None = None
    default: Literal[True] | list[Mode] | None = None


type MemberRow = MemberSummary | ExpandedMember


def _account(member: ListedMember) -> str:
    return member.account if member.account is not None else DEFAULT_ACCOUNT


def _mode_set(rows: Sequence[ListedMember], all_modes: Sequence[Mode]) -> list[Mode] | None:
    used = {mode for row in rows for mode in (all_modes if row.modes is None else row.modes)}
    return None if used >= set(all_modes) else [mode for mode in all_modes if mode in used]


def _summary(
    provider: ProviderName, rows: Sequence[ListedMember], all_modes: Sequence[Mode]
) -> list[MemberSummary]:
    by_account: dict[str, list[ListedMember]] = {}
    for row in rows:
        by_account.setdefault(_account(row), []).append(row)
    groups: dict[tuple[Mode, ...] | None, list[str]] = {}
    for account, account_rows in by_account.items():
        found = _mode_set(account_rows, all_modes)
        groups.setdefault(None if found is None else tuple(found), []).append(account)
    result: list[MemberSummary] = []
    for key, names in groups.items():
        # Rows of accounts with one mode set differ only by account, so the first one's describe all.
        sample = by_account[names[0]]
        defaults: dict[Mode, ModeDefault] = {}
        for row in sample:
            for mode in all_modes if row.default is True else row.default or ():
                # A default counts only where the row may run, as the host's account may not.
                if row.modes is None or mode in row.modes:
                    defaults.setdefault(mode, ModeDefault(model=row.model, effort=row.effort))
        errors = sorted({row.error for row in sample if row.error is not None})
        result.append(
            MemberSummary(
                provider=provider,
                model_count=len({row.model for row in sample if row.model != "*"}),
                any_model=any(row.model == "*" for row in sample),
                defaults=defaults,
                modes=None if key is None else list(key),
                accounts=names,
                error="; ".join(errors) or None,
            )
        )
    return result


def _expanded(rows: Sequence[ListedMember]) -> list[ExpandedMember]:
    merged: dict[str, ExpandedMember] = {}
    for row in rows:
        fields = row.model_dump(exclude={"account"})
        key = repr(sorted(fields.items()))
        if (found := merged.get(key)) is not None:
            found.accounts.append(_account(row))
        else:
            merged[key] = ExpandedMember(**fields, accounts=[_account(row)])
    return list(merged.values())


def project_members(
    members: Sequence[ListedMember],
    expand: ProviderName | None = None,
    all_modes: Sequence[Mode] = _MODES,
) -> list[MemberRow]:
    """Summarize each CLI in first-row order; the expanded CLI keeps its model rows, merged
    where they differ only by account."""
    by_provider: dict[ProviderName, list[ListedMember]] = {}
    for member in members:
        by_provider.setdefault(member.provider, []).append(member)
    result: list[MemberRow] = []
    for provider, rows in by_provider.items():
        if provider == expand:
            result.extend(_expanded(rows))
        else:
            result.extend(_summary(provider, rows, all_modes))
    return result


class CompactSeatStatus(StrictModel):
    """Slim per-difficulty seat status for MCP list_members replies."""

    id: str | None = Field(default=None, exclude_if=lambda v: v is None)
    provider: ProviderName
    model: str
    effort: str | None = Field(default=None, exclude_if=lambda v: v is None)
    fast: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    account: str | None = Field(default=None, exclude_if=lambda v: v is None)
    native: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    available: Literal[False] | None = Field(default=None, exclude_if=lambda v: v is None)
    reason: str | None = Field(default=None, exclude_if=lambda v: v is None)
    fallback_position: int | None = Field(default=None, exclude_if=lambda v: v is None)
    alternatives: list[ProviderName] = Field(
        default_factory=list[ProviderName], exclude_if=lambda v: not v
    )
    replacement: SeatReplacement | None = Field(default=None, exclude_if=lambda v: v is None)


class CompactCustomSeatGroup(StrictModel):
    """Custom seats merged by (role, description, access), listing each difficulty tier."""

    role: str
    description: str | None = Field(default=None, exclude_if=lambda v: v is None)
    access: Literal["read", "write"]
    seats: dict[CustomSeatDifficulty, CompactSeatStatus]


class CompactImageSeatStatus(StrictModel):
    """One image card in list_members; no difficulty, write-only by kind."""

    role: str
    description: str | None = Field(default=None, exclude_if=lambda v: v is None)
    provider: ProviderName
    model: str
    effort: str | None = Field(default=None, exclude_if=lambda v: v is None)
    fast: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    account: str | None = Field(default=None, exclude_if=lambda v: v is None)
    native: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    available: Literal[False] | None = Field(default=None, exclude_if=lambda v: v is None)
    reason: str | None = Field(default=None, exclude_if=lambda v: v is None)
    fallback_position: int | None = Field(default=None, exclude_if=lambda v: v is None)
    replacement: SeatReplacement | None = Field(default=None, exclude_if=lambda v: v is None)


class CompactOrchestrationStatus(StrictModel):
    picker: Picker = "boss"
    enabled: bool = False
    explorer: dict[Difficulty, CompactSeatStatus] | None = Field(
        default=None, exclude_if=lambda v: not v
    )
    worker: dict[Difficulty, CompactSeatStatus] | None = Field(
        default=None, exclude_if=lambda v: not v
    )
    custom_seats: list[CompactCustomSeatGroup] | None = Field(
        default=None, exclude_if=lambda v: not v
    )
    image_generation: dict[str, CompactImageSeatStatus] | None = Field(
        default=None, exclude_if=lambda v: not v
    )
    scopes: dict[str, str] = Field(default_factory=dict[str, str], exclude_if=lambda v: not v)


class CompactReviewSlotStatus(StrictModel):
    configured: Literal[False] | None = Field(default=None, exclude_if=lambda v: v is None)
    inherited_from: ReviewSlot | None = Field(default=None, exclude_if=lambda v: v is None)
    derived_from: ReviewRole | None = Field(default=None, exclude_if=lambda v: v is None)
    provider: ProviderName | None = Field(default=None, exclude_if=lambda v: v is None)
    model: str | None = Field(default=None, exclude_if=lambda v: v is None)
    effort: str | None = Field(default=None, exclude_if=lambda v: v is None)
    fast: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    account: str | None = Field(default=None, exclude_if=lambda v: v is None)
    native: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    available: Literal[False] | None = Field(default=None, exclude_if=lambda v: v is None)
    reason: str | None = Field(default=None, exclude_if=lambda v: v is None)
    fallback_position: int | None = Field(default=None, exclude_if=lambda v: v is None)
    alternatives: list[ProviderName] = Field(
        default_factory=list[ProviderName], exclude_if=lambda v: not v
    )
    replacement: SeatReplacement | None = Field(default=None, exclude_if=lambda v: v is None)


class CompactMeetingFallbackStatus(StrictModel):
    provider: ProviderName
    account: str | None = Field(default=None, exclude_if=lambda v: v is None)
    pinned: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    available: Literal[False] | None = Field(default=None, exclude_if=lambda v: v is None)
    reason: str | None = Field(default=None, exclude_if=lambda v: v is None)


class CompactMeetingSeatStatus(StrictModel):
    provider: ProviderName
    account: str | None = Field(default=None, exclude_if=lambda v: v is None)
    model: str | None = Field(default=None, exclude_if=lambda v: v is None)
    effort: str | None = Field(default=None, exclude_if=lambda v: v is None)
    pinned: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    available: Literal[False] | None = Field(default=None, exclude_if=lambda v: v is None)
    reason: str | None = Field(default=None, exclude_if=lambda v: v is None)
    fallback_position: int | None = Field(default=None, exclude_if=lambda v: v is None)
    fallbacks: list[CompactMeetingFallbackStatus] = Field(
        default_factory=list[CompactMeetingFallbackStatus], exclude_if=lambda v: not v
    )


class CompactMeetingStatus(StrictModel):
    count: int
    seats: list[CompactMeetingSeatStatus | None] = Field(
        default_factory=list[CompactMeetingSeatStatus | None]
    )


def _combined_unavailable_reason(
    reason: str | None,
    fallbacks: Sequence[object],
) -> str | None:
    if reason is None:
        return None
    extras: list[str] = []
    for fb in fallbacks:
        fb_reason = getattr(fb, "reason", None)
        if fb_reason and fb_reason not in reason:
            provider = getattr(fb, "provider", "")
            model = getattr(fb, "model", None)
            label = f"{provider}/{model}" if model else str(provider)
            extras.append(f"{label}: {fb_reason}")
    return f"{reason}; {'; '.join(extras)}" if extras else reason


def _compact_seat(card: CustomSeatStatus, *, include_id: bool) -> CompactSeatStatus:
    return CompactSeatStatus(
        id=card.id if include_id else None,
        provider=card.provider,
        model=card.model,
        effort=card.effort,
        fast=card.fast,
        account=card.account,
        native=card.native,
        available=card.available,
        reason=(
            _combined_unavailable_reason(card.reason, card.fallbacks)
            if card.available is False
            else card.reason
        ),
        fallback_position=card.fallback_position,
        alternatives=card.alternatives if card.available is False else [],
        replacement=card.replacement,
    )


def project_orchestration(status: OrchestrationStatus) -> CompactOrchestrationStatus:
    if not status.enabled:
        return CompactOrchestrationStatus(picker=status.picker, enabled=False)
    explorer: dict[Difficulty, CompactSeatStatus] | None = (
        {diff: _compact_seat(card, include_id=False) for diff, card in status.explorer.items()}
        if status.explorer
        else None
    )
    worker: dict[Difficulty, CompactSeatStatus] | None = (
        {diff: _compact_seat(card, include_id=False) for diff, card in status.worker.items()}
        if status.worker
        else None
    )
    custom_groups: list[CompactCustomSeatGroup] = []
    group_index: dict[tuple[str, str, Literal["read", "write"]], int] = {}
    for card in status.custom_seats.values():
        if card.difficulty is None:
            continue
        key = (card.role, card.description, card.access)
        compact = _compact_seat(card, include_id=True)
        idx = group_index.get(key)
        if idx is None:
            group_index[key] = len(custom_groups)
            custom_groups.append(
                CompactCustomSeatGroup(
                    role=card.role,
                    description=None if card.description == card.role else card.description,
                    access=card.access,
                    seats={card.difficulty: compact},
                )
            )
        else:
            custom_groups[idx].seats[card.difficulty] = compact
    images = (
        {
            seat_id: CompactImageSeatStatus(
                role=card.role,
                description=None if card.description == card.role else card.description,
                provider=card.provider,
                model=card.model,
                effort=card.effort,
                fast=card.fast,
                account=card.account,
                native=card.native,
                available=card.available,
                reason=(
                    _combined_unavailable_reason(card.reason, card.fallbacks)
                    if card.available is False
                    else card.reason
                ),
                fallback_position=card.fallback_position,
                replacement=card.replacement,
            )
            for seat_id, card in status.image_generation.items()
        }
        if status.image_generation
        else None
    )
    return CompactOrchestrationStatus(
        picker=status.picker,
        enabled=True,
        explorer=explorer,
        worker=worker,
        custom_seats=custom_groups or None,
        image_generation=images,
        scopes=status.scopes,
    )


def project_review(
    review: Mapping[ReviewSlot, ReviewSlotStatus],
) -> dict[ReviewSlot, CompactReviewSlotStatus]:
    return {
        slot: CompactReviewSlotStatus(
            configured=False if not status.configured else None,
            inherited_from=status.inherited_from,
            derived_from=status.derived_from,
            provider=status.provider,
            model=status.model,
            effort=status.effort,
            fast=status.fast,
            account=status.account,
            native=status.native,
            available=status.available,
            reason=(
                _combined_unavailable_reason(status.reason, status.fallbacks)
                if status.available is False
                else status.reason
            ),
            fallback_position=status.fallback_position,
            alternatives=status.alternatives if status.available is False else [],
            replacement=status.replacement,
        )
        for slot, status in review.items()
    }


def project_meeting(meeting: MeetingStatus | None) -> CompactMeetingStatus | None:
    if meeting is None:
        return None
    seats: list[CompactMeetingSeatStatus | None] = []
    for seat in meeting.seats:
        if seat is None:
            seats.append(None)
        else:
            assert isinstance(seat, MeetingSeatStatus)
            seats.append(
                CompactMeetingSeatStatus(
                    provider=seat.provider,
                    account=seat.account,
                    model=seat.model,
                    effort=seat.effort,
                    pinned=seat.pinned,
                    available=seat.available,
                    reason=(
                        _combined_unavailable_reason(seat.reason, seat.fallbacks)
                        if seat.available is False
                        else seat.reason
                    ),
                    fallback_position=seat.fallback_position,
                    fallbacks=[
                        CompactMeetingFallbackStatus(
                            provider=fb.provider,
                            account=fb.account,
                            pinned=fb.pinned,
                            available=False if not fb.available else None,
                            reason=fb.reason,
                        )
                        for fb in seat.fallbacks
                    ],
                )
            )
    return CompactMeetingStatus(count=meeting.count, seats=seats)
