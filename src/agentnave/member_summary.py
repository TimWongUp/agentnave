"""MCP overview projections of list_members: available providers and compact seats (ADR-0174).

Internal callers (seat selection, swarm_seats, T3) keep reading members.list_members(); only the
MCP tool output layer is projected here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal, cast, get_args

from pydantic import Field

from agentnave import accounts, provider_health, quota_snapshot
from agentnave.host import Host
from agentnave.member_policy import cli_confirmed, has_cli_pool
from agentnave.members import (
    ListedMember,
    MemberDetails,
    MemberSnapshot,
    Mode,
    ModeStatus,
    ProviderName,
    data_root,
    fast_refusal,
)
from agentnave.orchestration_roles import (
    CustomSeatDifficulty,
    CustomSeatStatus,
    Difficulty,
    FallbackStatus,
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
_ALL_PROVIDERS: tuple[ProviderName, ...] = cast(
    tuple[ProviderName, ...], get_args(ProviderName.__value__)
)

type SeatSelection = Literal["ordered", "weighted_random"]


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
    """Summarize each CLI in first-row order; kept for T3 meeting listings and internal tests."""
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


class AvailableProviders(StrictModel):
    """Currently runnable CLIs by mode (excludes disabled, discussion-only, frozen, and blocked)."""

    task: list[ProviderName] = Field(default_factory=list[ProviderName])
    discussion: list[ProviderName] = Field(default_factory=list[ProviderName])


class ColdStartDiscovery(StrictModel):
    """Read-only PATH fallback summary shown only when members.json is absent."""

    source: Literal["path_fallback"] = "path_fallback"
    detected: list[ProviderName] = Field(default_factory=list[ProviderName])
    login_verified: Literal[False] = False
    note: str = (
        "Read-only PATH detection (no members.json written); CLI login is not verified. "
        "Configure defaults in the AgentNave App or via agn-setup."
    )


def cold_start_discovery(snapshot: MemberSnapshot) -> ColdStartDiscovery | None:
    """Return read-only PATH detection metadata only when members.json is missing."""
    if snapshot.document is not None:
        return None
    return ColdStartDiscovery(
        detected=[provider for provider in _ALL_PROVIDERS if snapshot.installed(provider)]
    )


def _single_account_usable_for_model(
    provider: ProviderName,
    mode: Mode,
    model_key: str | None,
    account: str | None,
    snapshot: MemberSnapshot,
    excluded: frozenset[str],
    host: Host,
    *,
    fast: bool = False,
) -> bool:
    if mode == "task" and provider in accounts.without_host_cli(excluded, host, provider, account):
        return False
    if (provider, account) in snapshot.full:
        return False
    if provider_health.matching(snapshot.active_health, provider, model_key, account) is not None:
        return False
    if quota_snapshot.blocking(data_root(), provider, account, model_key) is not None:
        return False
    return not (
        fast
        and model_key is not None
        and fast_refusal(provider, account, model_key, Path.cwd()) is not None
    )


def _account_usable_for_model(
    provider: ProviderName,
    mode: Mode,
    model_key: str | None,
    snapshot: MemberSnapshot,
    excluded: frozenset[str],
    host: Host,
    *,
    fast: bool = False,
    account_list: Sequence[str | None] | None = None,
) -> bool:
    targets = (
        account_list
        if account_list is not None
        else (None, *snapshot.registered_accounts.get(provider, ()))
    )
    return any(
        _single_account_usable_for_model(
            provider, mode, model_key, account, snapshot, excluded, host, fast=fast
        )
        for account in targets
    )


def _provider_usable_in_mode(
    provider: ProviderName,
    mode: Mode,
    mode_status: ModeStatus,
    snapshot: MemberSnapshot,
    excluded: frozenset[str],
    host: Host,
    *,
    account_list: Sequence[str | None] | None = None,
) -> bool:
    if snapshot.document is None:
        if not snapshot.installed(provider):
            return False
        return _account_usable_for_model(
            provider, mode, None, snapshot, excluded, host, account_list=account_list
        )
    provider_rows = [row for row in mode_status.members if row.provider == provider]
    for row in provider_rows:
        if row.error is not None:
            continue
        model_key = None if row.model == "*" else row.model
        fast = row.options.get("fast") is True
        if _account_usable_for_model(
            provider,
            mode,
            model_key,
            snapshot,
            excluded,
            host,
            fast=fast,
            account_list=account_list,
        ):
            return True
    cli = snapshot.document.clis.get(provider)
    if mode == "task" and snapshot.orchestration_enabled:
        # Orchestration uses cli_confirmed (scenario=False). Only fall back when the CLI has no
        # registered rows, so an inherited discussion model pool is never bypassed.
        if (
            not provider_rows
            and cli_confirmed(snapshot.document, provider)
            and not has_cli_pool(cli)
        ):
            if not snapshot.installed(provider):
                return False
            return _account_usable_for_model(
                provider, mode, None, snapshot, excluded, host, account_list=account_list
            )
        return False
    # An unrestricted mode without an explicit CLI model pool allows CLI-default / any-model runs
    # even when the CLI has empty `models: {}` or is omitted from `members.json`.
    if not mode_status.restricted and not has_cli_pool(cli):
        if not snapshot.installed(provider):
            return False
        return _account_usable_for_model(
            provider, mode, None, snapshot, excluded, host, account_list=account_list
        )
    return False


def _mode_candidates(
    snapshot: MemberSnapshot, mode: Mode, mode_status: ModeStatus
) -> list[ProviderName]:
    seen: list[ProviderName] = list(dict.fromkeys(row.provider for row in mode_status.members))
    if mode == "task" and snapshot.orchestration_enabled:
        if snapshot.document is None:
            seen.extend(provider for provider in _ALL_PROVIDERS if provider not in seen)
        else:
            seen.extend(
                provider
                for provider in _ALL_PROVIDERS
                if provider not in seen and cli_confirmed(snapshot.document, provider)
            )
    elif not mode_status.restricted:
        seen.extend(provider for provider in _ALL_PROVIDERS if provider not in seen)
    return seen


def available_providers(
    snapshot: MemberSnapshot,
    excluded: frozenset[str],
    host: Host,
) -> AvailableProviders:
    """Available provider names for task vs discussion, matching apply_member eligibility."""
    return AvailableProviders(
        task=[
            provider
            for provider in _mode_candidates(snapshot, "task", snapshot.task_mode)
            if _provider_usable_in_mode(
                provider, "task", snapshot.task_mode, snapshot, excluded, host
            )
        ],
        discussion=[
            provider
            for provider in _mode_candidates(snapshot, "discussion", snapshot.discussion_mode)
            if _provider_usable_in_mode(
                provider, "discussion", snapshot.discussion_mode, snapshot, excluded, host
            )
        ],
    )


def provider_errors(snapshot: MemberSnapshot) -> dict[ProviderName, str]:
    """Config/install errors per configured CLI; empty when every configured CLI is valid."""
    collected: dict[ProviderName, list[str]] = {}
    for row in (*snapshot.task_mode.members, *snapshot.discussion_mode.members):
        if row.error is not None:
            bucket = collected.setdefault(row.provider, [])
            if row.error not in bucket:
                bucket.append(row.error)
    return {provider: "; ".join(errors) for provider, errors in collected.items()}


class CompactSeatStatus(StrictModel):
    """Slim per-difficulty seat status for MCP list_members() overview."""

    id: str | None = Field(default=None, exclude_if=lambda v: v is None)
    candidates: int
    usable: int
    native: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    native_candidates: int | None = Field(default=None, exclude_if=lambda v: v is None)
    provider: ProviderName | None = Field(default=None, exclude_if=lambda v: v is None)
    model: str | None = Field(default=None, exclude_if=lambda v: v is None)
    effort: str | None = Field(default=None, exclude_if=lambda v: v is None)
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
    """One image card in list_members() overview; no difficulty, write-only, always ordered."""

    role: str
    description: str | None = Field(default=None, exclude_if=lambda v: v is None)
    candidates: int
    usable: int
    selection: Literal["ordered"] | None = Field(default=None, exclude_if=lambda v: v is None)
    available: Literal[False] | None = Field(default=None, exclude_if=lambda v: v is None)
    reason: str | None = Field(default=None, exclude_if=lambda v: v is None)
    fallback_position: int | None = Field(default=None, exclude_if=lambda v: v is None)
    replacement: SeatReplacement | None = Field(default=None, exclude_if=lambda v: v is None)


class CompactOrchestrationStatus(StrictModel):
    picker: Picker = "boss"
    enabled: bool = False
    selection: SeatSelection | None = Field(default=None, exclude_if=lambda v: v is None)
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
    candidates: int | None = Field(default=None, exclude_if=lambda v: v is None)
    usable: int | None = Field(default=None, exclude_if=lambda v: v is None)
    native: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    provider: ProviderName | None = Field(default=None, exclude_if=lambda v: v is None)
    model: str | None = Field(default=None, exclude_if=lambda v: v is None)
    effort: str | None = Field(default=None, exclude_if=lambda v: v is None)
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


def _candidate_counts(
    choices: Sequence[FallbackStatus], available: Literal[False] | None
) -> tuple[int, int]:
    if choices:
        return len(choices), sum(1 for item in choices if item.available)
    return 1, 0 if available is False else 1


def _native_handoff(
    choices: Sequence[FallbackStatus],
    *,
    usable: int,
    randomized: bool,
    selected_native: Literal[True] | None,
    selected_provider: ProviderName | None,
    selected_model: str | None,
    selected_effort: str | None,
) -> tuple[Literal[True] | None, int | None, ProviderName | None, str | None, str | None]:
    if usable <= 0:
        return None, None, None, None, None
    if not randomized or usable == 1:
        if selected_native is True:
            return True, None, selected_provider, selected_model, selected_effort
        return None, None, None, None, None
    native_count = sum(1 for item in choices if item.available and item.native is True)
    if native_count == 0:
        return None, None, None, None, None
    if native_count == usable:
        return True, native_count, None, None, None
    return None, native_count, None, None, None


def _compact_seat(
    card: CustomSeatStatus, *, include_id: bool, randomized: bool
) -> CompactSeatStatus:
    total, usable = _candidate_counts(card.choices, card.available)
    native, native_candidates, provider, model, effort = _native_handoff(
        card.choices,
        usable=usable,
        randomized=randomized,
        selected_native=card.native,
        selected_provider=card.provider,
        selected_model=card.model,
        selected_effort=card.effort,
    )
    return CompactSeatStatus(
        id=card.id if include_id else None,
        candidates=total,
        usable=usable,
        native=native,
        native_candidates=native_candidates,
        provider=provider,
        model=model,
        effort=effort,
        available=card.available,
        reason=(
            _combined_unavailable_reason(card.reason, card.fallbacks)
            if card.available is False
            else card.reason
        ),
        fallback_position=card.fallback_position if (not randomized and usable > 0) else None,
        alternatives=card.alternatives if card.available is False else [],
        replacement=card.replacement if card.available is False else None,
    )


def project_orchestration(status: OrchestrationStatus) -> CompactOrchestrationStatus:
    if not status.enabled:
        return CompactOrchestrationStatus(picker=status.picker, enabled=False)
    randomized = status.random_candidates
    explorer: dict[Difficulty, CompactSeatStatus] | None = (
        {
            diff: _compact_seat(card, include_id=False, randomized=randomized)
            for diff, card in status.explorer.items()
        }
        if status.explorer
        else None
    )
    worker: dict[Difficulty, CompactSeatStatus] | None = (
        {
            diff: _compact_seat(card, include_id=False, randomized=randomized)
            for diff, card in status.worker.items()
        }
        if status.worker
        else None
    )
    custom_groups: list[CompactCustomSeatGroup] = []
    group_index: dict[tuple[str, str, Literal["read", "write"]], int] = {}
    for card in status.custom_seats.values():
        if card.difficulty is None:
            continue
        key = (card.role, card.description, card.access)
        compact = _compact_seat(card, include_id=True, randomized=randomized)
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
    images: dict[str, CompactImageSeatStatus] | None = None
    if status.image_generation:
        images = {}
        for seat_id, card in status.image_generation.items():
            total, usable = _candidate_counts(card.choices, card.available)
            images[seat_id] = CompactImageSeatStatus(
                role=card.role,
                description=None if card.description == card.role else card.description,
                candidates=total,
                usable=usable,
                selection="ordered" if (randomized and total > 1) else None,
                available=card.available,
                reason=(
                    _combined_unavailable_reason(card.reason, card.fallbacks)
                    if card.available is False
                    else card.reason
                ),
                fallback_position=card.fallback_position if usable > 0 else None,
                replacement=card.replacement if card.available is False else None,
            )
    return CompactOrchestrationStatus(
        picker=status.picker,
        enabled=True,
        selection="weighted_random" if randomized else "ordered",
        explorer=explorer,
        worker=worker,
        custom_seats=custom_groups or None,
        image_generation=images,
        scopes=status.scopes,
    )


def project_review(
    review: Mapping[ReviewSlot, ReviewSlotStatus],
) -> dict[ReviewSlot, CompactReviewSlotStatus]:
    result: dict[ReviewSlot, CompactReviewSlotStatus] = {}
    for slot, status in review.items():
        if not status.configured:
            result[slot] = CompactReviewSlotStatus(
                configured=False,
                inherited_from=status.inherited_from,
                available=status.available,
                reason=status.reason,
            )
            continue
        total, usable = _candidate_counts(status.choices, status.available)
        native, _, provider, model, effort = _native_handoff(
            status.choices,
            usable=usable,
            randomized=False,
            selected_native=status.native,
            selected_provider=status.provider,
            selected_model=status.model,
            selected_effort=status.effort,
        )
        result[slot] = CompactReviewSlotStatus(
            inherited_from=status.inherited_from,
            derived_from=status.derived_from,
            candidates=total,
            usable=usable,
            native=native,
            provider=provider,
            model=model,
            effort=effort,
            available=status.available,
            reason=(
                _combined_unavailable_reason(status.reason, status.fallbacks)
                if status.available is False
                else status.reason
            ),
            fallback_position=status.fallback_position if usable > 0 else None,
            alternatives=status.alternatives if status.available is False else [],
            replacement=status.replacement if status.available is False else None,
        )
    return result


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
