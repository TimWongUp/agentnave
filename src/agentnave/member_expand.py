"""On-demand MCP expansions for list_members(seat=...) and list_members(provider=...) (ADR-0174)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Literal, cast, get_args

from pydantic import Field

from agentnave import provider_health, quota_snapshot
from agentnave.bot_seats import specialist_accounts
from agentnave.host import Host
from agentnave.member_summary import (
    DEFAULT_ACCOUNT,
    SeatSelection,
    _combined_unavailable_reason,  # pyright: ignore[reportPrivateUsage]
    _provider_usable_in_mode,  # pyright: ignore[reportPrivateUsage]
)
from agentnave.members import (
    ListedMember,
    MemberSnapshot,
    Mode,
    ModeStatus,
    PermissionTier,
    ProviderName,
    _compact_members,  # pyright: ignore[reportPrivateUsage]
    data_root,
    selectable_models,
)
from agentnave.models import ProviderOption
from agentnave.orchestration_roles import (
    IMAGE_KIND,
    BlockedBy,
    CustomSeatDifficulty,
    FallbackStatus,
    ReviewRole,
    ReviewSlot,
    SeatReplacement,
    StrictModel,
)
from agentnave.review_slots import REVIEW_SLOTS, resolve_review_slot_name

_MODES: tuple[Mode, ...] = get_args(Mode.__value__)
_ALL_PROVIDERS: tuple[ProviderName, ...] = cast(
    tuple[ProviderName, ...], get_args(ProviderName.__value__)
)

type AnyModelFlag = Literal[True] | list[Mode]


class SeatCandidateDetail(StrictModel):
    """One configured candidate of a seat or review slot, deterministically evaluated."""

    position: int
    weight: int | None = Field(default=None, exclude_if=lambda v: v is None)
    provider: ProviderName
    model: str
    effort: str | None = Field(default=None, exclude_if=lambda v: v is None)
    fast: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    account: str | None = Field(default=None, exclude_if=lambda v: v is None)
    native: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    available: bool
    reason: str | None = Field(default=None, exclude_if=lambda v: v is None)
    blocked_by: BlockedBy | None = Field(default=None, exclude_if=lambda v: v is None)
    resets_at: str | None = Field(default=None, exclude_if=lambda v: v is None)


class SeatDetail(StrictModel):
    """Full candidate expansion for `list_members(seat=...)`."""

    id: str
    kind: str
    role: str | None = Field(default=None, exclude_if=lambda v: v is None)
    description: str | None = Field(default=None, exclude_if=lambda v: v is None)
    access: Literal["read", "write"]
    difficulty: CustomSeatDifficulty | None = Field(default=None, exclude_if=lambda v: v is None)
    configured: Literal[False] | None = Field(default=None, exclude_if=lambda v: v is None)
    inherited_from: ReviewSlot | None = Field(default=None, exclude_if=lambda v: v is None)
    derived_from: ReviewRole | None = Field(default=None, exclude_if=lambda v: v is None)
    prefer_different_family: bool | None = Field(default=None, exclude_if=lambda v: v is None)
    selection: SeatSelection
    usable: int | None = Field(default=None, exclude_if=lambda v: v is None)
    available: Literal[False] | None = Field(default=None, exclude_if=lambda v: v is None)
    fallback_position: int | None = Field(default=None, exclude_if=lambda v: v is None)
    reason: str | None = Field(default=None, exclude_if=lambda v: v is None)
    alternatives: list[ProviderName] = Field(
        default_factory=list[ProviderName], exclude_if=lambda v: not v
    )
    replacement: SeatReplacement | None = Field(default=None, exclude_if=lambda v: v is None)
    candidates: list[SeatCandidateDetail] = Field(default_factory=list[SeatCandidateDetail])


def _format_reset(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    utc = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
    return utc.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _candidate_details(
    choices: Sequence[FallbackStatus], *, include_weight: bool
) -> list[SeatCandidateDetail]:
    return [
        SeatCandidateDetail(
            position=index,
            weight=choice.weight if include_weight else None,
            provider=choice.provider,
            model=choice.model,
            effort=choice.effort or None,
            fast=True if choice.fast else None,
            account=choice.account,
            native=choice.native,
            available=choice.available,
            reason=choice.reason,
            blocked_by=choice.blocked_by,
            resets_at=_format_reset(choice.blocked_until),
        )
        for index, choice in enumerate(choices)
    ]


def project_seat_detail(snapshot: MemberSnapshot, seat_id: str) -> SeatDetail:
    """Deterministically expand one seat or review slot; raises ValueError on unknown/invalid id."""
    cleaned = seat_id.strip()
    if not cleaned:
        raise ValueError("seat must be a non-empty seat ID or review slot.")
    member_list = snapshot.member_list
    if resolved := resolve_review_slot_name(cleaned):
        slot, is_legacy = resolved
        if is_legacy:
            raise ValueError(
                f"Use review slot {slot!r} instead of legacy review alias {cleaned!r}."
            )
        if member_list.review_error is not None:
            raise ValueError(member_list.review_error)
        status = member_list.review[slot]
        prefer = (
            member_list.review_settings.prefer_different_family
            if member_list.review_settings is not None
            else None
        )
        if not status.configured:
            return SeatDetail(
                id=slot,
                kind="review",
                access="read",
                configured=False,
                inherited_from=status.inherited_from,
                prefer_different_family=prefer,
                selection="ordered",
                available=False,
                reason=status.reason,
                candidates=[],
            )
        candidates = _candidate_details(status.choices, include_weight=False)
        usable = sum(1 for item in candidates if item.available)
        return SeatDetail(
            id=slot,
            kind="review",
            access="read",
            inherited_from=status.inherited_from,
            derived_from=status.derived_from,
            prefer_different_family=prefer,
            selection="ordered",
            usable=usable,
            available=status.available,
            fallback_position=status.fallback_position if usable > 0 else None,
            reason=(
                _combined_unavailable_reason(status.reason, status.fallbacks)
                if status.available is False
                else None
            ),
            alternatives=status.alternatives if status.available is False else [],
            replacement=status.replacement if status.available is False else None,
            candidates=candidates,
        )
    if member_list.orchestration_error is not None:
        raise ValueError(member_list.orchestration_error)
    orch = member_list.orchestration
    if not orch.enabled:
        raise ValueError(
            f"Seat {cleaned!r} is not active because orchestration is disabled for this host "
            f"(review slots: {', '.join(REVIEW_SLOTS)})."
        )
    cards = orch.candidates()
    card = cards.get(cleaned)
    if card is None:
        available_ids = [*cards.keys(), *REVIEW_SLOTS]
        raise ValueError(f"Unknown seat {cleaned!r}. Available seats: {', '.join(available_ids)}.")
    randomized = orch.random_candidates and card.kind != IMAGE_KIND
    selection: SeatSelection = "weighted_random" if randomized else "ordered"
    candidates = _candidate_details(card.choices, include_weight=randomized)
    usable = sum(1 for item in candidates if item.available)
    return SeatDetail(
        id=card.id,
        kind=card.kind,
        role=card.role,
        description=None if card.description == card.role else card.description,
        access=card.access,
        difficulty=card.difficulty,
        selection=selection,
        usable=usable,
        available=card.available,
        fallback_position=card.fallback_position if (not randomized and usable > 0) else None,
        reason=(
            _combined_unavailable_reason(card.reason, card.fallbacks)
            if card.available is False
            else None
        ),
        alternatives=card.alternatives if card.available is False else [],
        replacement=card.replacement if card.available is False else None,
        candidates=candidates,
    )


class ProviderModelRow(StrictModel):
    """One model entry scoped to a single provider (omits repeated provider & default accounts)."""

    model: str = ""
    efforts: list[str] = Field(default_factory=list[str], exclude_if=lambda v: not v)
    effort: str | None = Field(default=None, exclude_if=lambda v: v is None)
    options: dict[str, ProviderOption] = Field(
        default_factory=dict[str, ProviderOption], exclude_if=lambda v: not v
    )
    notes: str = Field(default="", exclude_if=lambda v: not v)
    modes: list[Mode] | None = Field(default=None, exclude_if=lambda v: v is None)
    default: Literal[True] | list[Mode] | None = Field(default=None, exclude_if=lambda v: v is None)
    accounts: list[str] | None = Field(default=None, exclude_if=lambda v: v is None)
    error: str | None = Field(default=None, exclude_if=lambda v: v is None)


class ProviderAccount(StrictModel):
    """One named account scoped to its provider (no filesystem path, keys, or repeated provider)."""

    id: str
    label: str
    kind: Literal["clean"] | None = Field(default=None, exclude_if=lambda v: v is None)
    # Present only when this account's usable modes differ from the default account's (e.g. host
    # exclusion or default-account cooldown), so callers know to pass `account=<id>`.
    modes: list[Mode] | None = Field(default=None, exclude_if=lambda v: v is None)
    available: Literal[False] | None = Field(default=None, exclude_if=lambda v: v is None)
    reason: str | None = Field(default=None, exclude_if=lambda v: v is None)


class ProviderEntry(StrictModel):
    """Complete merged details for one CLI, used directly under `provider="all"`."""

    permitted: bool
    show_permitted: bool
    available_modes: list[Mode] = Field(default_factory=list[Mode])
    specialist_accounts: dict[str, list[str]] = Field(
        default_factory=dict[str, list[str]], exclude_if=lambda v: not v
    )
    installed: Literal[False] | None = Field(default=None, exclude_if=lambda v: v is None)
    login_verified: Literal[False] | None = Field(default=None, exclude_if=lambda v: v is None)
    permission: PermissionTier | None = Field(default=None, exclude_if=lambda v: v is None)
    any_model: AnyModelFlag | None = Field(default=None, exclude_if=lambda v: v is None)
    supported_options: str
    selectable_models: dict[str, str] = Field(
        default_factory=dict[str, str], exclude_if=lambda v: not v
    )
    models: list[ProviderModelRow] = Field(
        default_factory=list[ProviderModelRow], exclude_if=lambda v: not v
    )
    accounts: list[ProviderAccount] = Field(
        default_factory=list[ProviderAccount], exclude_if=lambda v: not v
    )
    frozen: list[str] = Field(default_factory=list[str], exclude_if=lambda v: not v)
    cooldowns: list[str] = Field(default_factory=list[str], exclude_if=lambda v: not v)


def _account_name(member: ListedMember) -> str:
    return member.account if member.account is not None else DEFAULT_ACCOUNT


def _provider_models_and_wildcard(
    provider: ProviderName,
    snapshot: MemberSnapshot,
    excluded: frozenset[str],
    host: Host,
    *,
    is_installed: bool,
) -> tuple[list[ProviderModelRow], AnyModelFlag | None]:
    task_rows = [row for row in snapshot.task_mode.members if row.provider == provider]
    disc_rows = [row for row in snapshot.discussion_mode.members if row.provider == provider]
    if not task_rows and not disc_rows:
        return [], None
    listed = _compact_members(
        {
            "task": ModeStatus(restricted=snapshot.task_mode.restricted, members=task_rows),
            "discussion": ModeStatus(
                restricted=snapshot.discussion_mode.restricted, members=disc_rows
            ),
        },
        excluded,
        host,
        snapshot.registered_accounts,
    )
    wildcard_modes: set[Mode] = set()
    concrete: list[ListedMember] = []
    for row in listed:
        if row.model == "*":
            for mode in _MODES if row.modes is None else row.modes:
                wildcard_modes.add(mode)
            continue
        if not is_installed and row.error == "CLI is not installed":
            row = row.model_copy(update={"error": None})
        concrete.append(row)
    any_model: AnyModelFlag | None = (
        True
        if wildcard_modes >= set(_MODES)
        else [mode for mode in _MODES if mode in wildcard_modes] or None
    )
    all_accounts = [DEFAULT_ACCOUNT, *snapshot.registered_accounts.get(provider, ())]
    merged: dict[str, tuple[dict[str, object], list[str]]] = {}
    for row in concrete:
        fields = row.model_dump(exclude={"provider", "account"})
        key = repr(sorted(fields.items()))
        if (found := merged.get(key)) is not None:
            found[1].append(_account_name(row))
        else:
            merged[key] = (fields, [_account_name(row)])
    models = [
        ProviderModelRow.model_validate(
            {**fields, "accounts": None if names == all_accounts else names}
        )
        for fields, names in merged.values()
    ]
    return models, any_model


def _account_modes(
    provider: ProviderName,
    account: str | None,
    snapshot: MemberSnapshot,
    excluded: frozenset[str],
    host: Host,
) -> list[Mode]:
    mode_pairs: tuple[tuple[Mode, ModeStatus], ...] = (
        ("task", snapshot.task_mode),
        ("discussion", snapshot.discussion_mode),
    )
    return [
        mode
        for mode, ms in mode_pairs
        if _provider_usable_in_mode(
            provider, mode, ms, snapshot, excluded, host, account_list=(account,)
        )
    ]


def _provider_accounts_and_cooldowns(
    provider: ProviderName,
    models: Sequence[ProviderModelRow],
    snapshot: MemberSnapshot,
    excluded: frozenset[str],
    host: Host,
) -> tuple[list[ProviderAccount], list[str]]:
    from agentnave.account_limits import full_reason

    root = data_root()
    model_names = list(dict.fromkeys(row.model for row in models if row.model))
    default_modes = _account_modes(provider, None, snapshot, excluded, host)
    provider_accounts: list[ProviderAccount] = []
    for item in snapshot.member_list.accounts:
        if item.provider != provider:
            continue
        available = item.available
        reason = item.reason
        if block := quota_snapshot.blocking(root, provider, item.id, None):
            available = False
            reason = (
                f"{reason}; {block.reason}"
                if reason and block.reason not in reason
                else (reason or block.reason)
            )
        acc_modes = _account_modes(provider, item.id, snapshot, excluded, host)
        provider_accounts.append(
            ProviderAccount(
                id=item.id,
                label=item.label,
                kind=item.kind,
                modes=acc_modes if (acc_modes and acc_modes != default_modes) else None,
                available=available,
                reason=reason,
            )
        )
    cooldowns: list[str] = []

    def add(note: str) -> None:
        if note not in cooldowns:
            cooldowns.append(note)

    for (prov, account, target), health in snapshot.active_health.items():
        if prov != provider or health["code"] == "frozen":
            continue
        if account in (None, provider_health.ANY):
            target_name = provider_health.record_name(target) if target is not None else None
            add(provider_health.reason(provider, health, target_name, account=None))
    default_quota = quota_snapshot.blocking(root, provider, None, None)
    if default_quota is not None:
        add(default_quota.reason)
    for model_name in model_names:
        if (block := quota_snapshot.blocking(root, provider, None, model_name)) is not None and (
            default_quota is None or block.reason != default_quota.reason
        ):
            add(f"{model_name}: {block.reason}")
    for acc in provider_accounts:
        acc_quota = quota_snapshot.blocking(root, provider, acc.id, None)
        for model_name in model_names:
            if (block := quota_snapshot.blocking(root, provider, acc.id, model_name)) is not None:
                if acc_quota is not None and block.reason == acc_quota.reason:
                    continue
                if acc.reason and block.reason in acc.reason:
                    continue
                add(f"account {acc.id!r} ({model_name}): {block.reason}")
    if (limit := snapshot.full.get((provider, None))) is not None:
        add(full_reason(provider, None, limit))
    return provider_accounts, cooldowns


def build_provider_entry(
    provider: ProviderName,
    snapshot: MemberSnapshot,
    excluded: frozenset[str],
    host: Host,
    supported_options: str,
) -> ProviderEntry:
    """Build merged single-provider details from true App/health/quota sources without fabrication."""
    discussion_doc = (
        snapshot.document.modes.get("discussion") if snapshot.document is not None else None
    )
    is_installed = snapshot.installed(provider)
    models, any_model = _provider_models_and_wildcard(
        provider, snapshot, excluded, host, is_installed=is_installed
    )
    provider_accounts, cooldowns = _provider_accounts_and_cooldowns(
        provider, models, snapshot, excluded, host
    )
    mode_pairs: tuple[tuple[Mode, ModeStatus], ...] = (
        ("task", snapshot.task_mode),
        ("discussion", snapshot.discussion_mode),
    )
    avail: list[Mode] = [
        mode
        for mode, ms in mode_pairs
        if _provider_usable_in_mode(provider, mode, ms, snapshot, excluded, host)
    ]
    return ProviderEntry(
        permitted=provider not in excluded,
        show_permitted=discussion_doc is None or provider in discussion_doc,
        available_modes=avail,
        installed=False if not is_installed else None,
        login_verified=False if (snapshot.document is None and is_installed) else None,
        permission=snapshot.member_list.permissions.get(provider),
        any_model=any_model,
        supported_options=supported_options,
        selectable_models=selectable_models(snapshot.document, provider),
        models=models,
        accounts=provider_accounts,
        frozen=provider_health.freeze_reasons(snapshot.active_health, provider),
        cooldowns=cooldowns,
    )


def project_all_providers(
    snapshot: MemberSnapshot,
    excluded: frozenset[str],
    host: Host,
    supported_options_by_provider: Mapping[ProviderName, str],
) -> dict[ProviderName, ProviderEntry]:
    """Build all providers merged by provider key for `list_members(provider='all')`."""
    entries: dict[ProviderName, ProviderEntry] = {}
    for provider in _ALL_PROVIDERS:
        entry = build_provider_entry(
            provider, snapshot, excluded, host, supported_options_by_provider[provider]
        )
        models = dict.fromkeys([*(row.model for row in entry.models), *entry.selectable_models])
        entry.specialist_accounts = specialist_accounts(
            provider, [m for m in models if m.strip() and m != "*"], snapshot, excluded, host
        )
        entries[provider] = entry
    return entries
