"""Specialist execution target resolution: a specialist runs only on the seat saved with it, never
on the seats ordinary tasks use (ADR-0159)."""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agentnave import account_limits, accounts, provider_health, quota_snapshot
from agentnave.account_limits import full_reason
from agentnave.accounts import AccountsFile
from agentnave.adapters import get_adapter
from agentnave.bots import (
    BotConfig,
    _read_config,  # pyright: ignore[reportPrivateUsage]
)
from agentnave.host import Host
from agentnave.host_choice import host_cli_mode
from agentnave.members import (
    MemberFile,
    MemberFileError,
    MemberSnapshot,
    ModeStatus,
    _member_modes,  # pyright: ignore[reportPrivateUsage]
    check_cli_model,
    data_root,
    fast_refusal,
    orchestration_enabled,
    read_members,
)
from agentnave.orchestration_roles import ProviderName, ReviewSeat, SeatChoice
from agentnave.review_slots import (
    not_configured_message,
    resolve_local_slots,
    resolve_review_slot_name,
)
from agentnave.seat_fallbacks import ORDERED_FALLBACK_NOTE, SeatFallback, SkippedChoice
from agentnave.seats import read_seats
from agentnave.t3 import current_t3_mode

SET_SEAT_HINT = "Set it in the AgentNave App (Settings > Specialists)."


@dataclass(frozen=True, slots=True)
class SpecialistTarget:
    provider: ProviderName
    # None is the CLI's default account: the sign-in the user already has.
    account: str | None
    model: str
    effort: str | None = None
    fast: bool | None = None
    acp_profile: str | None = None
    seat_fallback: SeatFallback | None = None
    account_kind: Literal["clean"] | None = None


@dataclass(frozen=True, slots=True)
class SeatAccount:
    """The account a seat candidate runs as; `id` None is the CLI's default account."""

    id: str | None = None
    kind: Literal["clean"] | None = None


def lookup_tray_seat_with_access(
    seat_name: str,
) -> tuple[ReviewSeat, Literal["read", "write"]]:
    """Resolve a local, non-image seat for a dream schedule that still names one."""
    cleaned = seat_name.strip()
    if not cleaned:
        raise ValueError("seat must not be blank")
    if cleaned == "auto":
        raise ValueError(
            "seat='auto' is not supported here; pass a specific configured local seat id."
        )
    if cleaned in read_seats().image_ids():
        raise ValueError(f"Seat {cleaned!r} is an image seat and cannot run memory actions.")
    if resolved := resolve_review_slot_name(cleaned):
        canonical, _legacy = resolved
        slot_cfg = resolve_local_slots()[canonical]
        if slot_cfg.seat is None:
            raise MemberFileError(not_configured_message(canonical))
        return slot_cfg.seat, "read"
    catalog = read_seats()
    card = catalog.visible(None).get(cleaned)
    if card is None:
        if any(seat.id == cleaned for seat in catalog.seats):
            raise MemberFileError(f"Seat {cleaned!r} is disabled or unavailable for this host.")
        raise MemberFileError(
            f"Seat {cleaned!r} does not exist in seats.json; choose a configured local seat."
        )
    return card.review_seat(), card.access


def _accounts_for(choices: Sequence[SeatChoice], root: Path) -> AccountsFile | None:
    """accounts.json when a candidate names an account; default accounts never need the file."""
    if all(choice.account is None for choice in choices):
        return None
    if root == data_root():
        return accounts.read_accounts()
    return _read_config("accounts.json", AccountsFile, root)


def _seat_account(
    choice: SeatChoice, accounts_doc: AccountsFile | None, host: Host, *, skip_exempt: bool
) -> tuple[SeatAccount | None, str | None]:
    """The account a seat candidate runs as, or why this host cannot use the candidate.

    The seat's own account is used as it is, never swapped for another one (ADR-0159). A clean
    account is judged by the account it shares quota with when the host skips its own CLI;
    `skip_exempt` lifts that rule for the T3 main thread and an import the user starts in the App.
    """
    account = SeatAccount()
    origin: str | None = None
    if choice.account is not None:
        found = next(
            (
                item
                for item in (accounts_doc.accounts if accounts_doc is not None else ())
                if item.id == choice.account and item.provider == choice.provider
            ),
            None,
        )
        if found is None:
            return (
                None,
                f"Account {choice.account!r} is not registered for {choice.provider} in accounts.json",
            )
        if found.provider == "antigravity" and sys.platform == "win32":
            return None, "Antigravity clean accounts are unsupported on Windows"
        account = SeatAccount(found.id, found.kind)
        origin = found.shares if found.kind == "clean" else found.id

    if skip_exempt:
        return account, None
    # A clean account sharing the default one spends the CLI's default account, not a named
    # account the host happens to run as.
    same_host = (
        choice.provider == host.provider and origin == accounts.host_account(host)
        if account.kind == "clean"
        else accounts.is_host_account(host, choice.provider, origin)
    )
    if same_host and host_cli_mode(host) == "skip":
        return None, "CLI is the host's own CLI"
    return account, None


def _unavailable_reason(
    choice: SeatChoice,
    account: SeatAccount,
    *,
    document: MemberFile | None,
    mode: ModeStatus,
    excluded: frozenset[str],
    host: Host,
    installed: Callable[[str], bool],
    health: Mapping[provider_health.Key, provider_health.Health],
    root: Path,
    full: Mapping[tuple[str, str | None], int],
) -> str | None:
    """Runtime availability check for a single candidate and its account."""
    try:
        check_cli_model(
            document.clis.get(choice.provider) if document else None, choice.provider, choice.model
        )
    except ValueError as exc:
        return str(exc)
    # AgentNave always starts a specialist itself, never as the host's native subagent, so the
    # host's own CLI is not excluded here; `_seat_account` already applied the host's skip rule.
    if choice.provider in (excluded - {host.provider} if host.provider is not None else excluded):
        return "CLI is excluded by this host"
    if mode.restricted and all(m.provider != choice.provider for m in mode.members):
        return "CLI is disabled in the App"
    if not installed(choice.provider):
        return "CLI is not installed"
    if choice.provider == "acp":
        from agentnave.adapters.acp import acp_profile_unavailable_reason

        if acp_reason := acp_profile_unavailable_reason(choice.acp_profile):
            return acp_reason
    member = next(
        (
            m
            for m in mode.members
            if m.provider == choice.provider and m.model in (choice.model, "*")
        ),
        None,
    )
    if member is not None and member.error is not None:
        return member.error
    if hit := provider_health.matching(health, choice.provider, choice.model, account.id):
        return provider_health.reason(choice.provider, hit[1], hit[0], account=account.id)
    if block := quota_snapshot.blocking(root, choice.provider, account.id, choice.model):
        return block.reason
    if (limit := full.get((choice.provider, account.id))) is not None:
        return full_reason(choice.provider, account.id, limit)
    return (
        fast_refusal(choice.provider, account.id, choice.model, Path.cwd()) if choice.fast else None
    )


def specialist_accounts(
    provider: ProviderName,
    models: Sequence[str],
    snapshot: MemberSnapshot,
    excluded: frozenset[str],
    host: Host,
) -> dict[str, list[str]]:
    """Eligible accounts for each concrete model, using specialist dispatch rules."""
    result: dict[str, list[str]] = {}
    if not models or not snapshot.installed(provider):
        return result
    registered = snapshot.registered_accounts.get(provider, ())
    try:
        document = accounts.read_accounts() if registered else None
    except ValueError:
        document = None
    root = data_root()
    for account_id in (None, *registered):
        choice = SeatChoice(provider=provider, model=models[0], account=account_id)
        account, _ = _seat_account(choice, document, host, skip_exempt=False)
        if account is None:
            continue
        for model in models:
            reason = _unavailable_reason(
                choice.model_copy(update={"model": model}),
                account,
                document=snapshot.document,
                mode=snapshot.task_mode,
                excluded=excluded,
                host=host,
                installed=snapshot.installed,
                health=snapshot.active_health,
                root=root,
                full=snapshot.full,
            )
            if reason is None:
                result.setdefault(model, []).append(account.id or accounts.RESERVED_ACCOUNT_ID)
    return result


def _skipped(choice: SeatChoice, reason: str) -> SkippedChoice:
    entry = SkippedChoice(provider=choice.provider, model=choice.model, reason=reason)
    if choice.account is not None:
        entry["account"] = choice.account
    return entry


def check_session_seat(
    bot: BotConfig, provider: str, account: str | None, acp_profile: str | None = None
) -> SeatChoice:
    """The candidate of the specialist's current seat a session that ran on this CLI and account
    may continue on. Every continuation, typed or queued, passes here (ADR-0159 §6)."""
    seat = bot.seat()
    default_acp: str | None = None
    if provider == "acp":
        from agentnave.acp_profiles import resolve_acp_profile

        try:
            resolved = resolve_acp_profile(None)
            default_acp = resolved.id if resolved is not None else None
        except ValueError:
            default_acp = None
    for choice in [seat, *seat.fallbacks] if seat is not None else []:
        if (choice.provider, choice.account) != (provider, account):
            continue
        if provider != "acp":
            return choice
        effective_choice = choice.acp_profile if choice.acp_profile is not None else default_acp
        if effective_choice == acp_profile:
            return choice
    where = f"account={account}" if account is not None else "default account"
    profile_note = f", profile={acp_profile}" if provider == "acp" and acp_profile else ""
    raise ValueError(
        f"this session ran on {provider} ({where}{profile_note}), which is not in the seat of specialist "
        f"{bot.id!r} now; omit session_id to start a new thread"
    )


def resolve_bot_target(
    bot: BotConfig,
    host: Host,
    excluded: frozenset[str],
    *,
    root: Path | None = None,
    tray_import: bool = False,
    queued: bool = False,
) -> SpecialistTarget:
    """The first usable candidate of the specialist's own seat, in saved order.

    Raises ValueError naming what is missing or why every candidate is unavailable. Ordinary
    seats never stand in.
    """
    seat = bot.seat()
    if seat is None:
        raise ValueError(f"Specialist {bot.id!r} has no seat of its own yet. {SET_SEAT_HINT}")
    effective_root = data_root() if root is None else root
    document = read_members()
    is_t3 = current_t3_mode(host) in ("main", "child")

    def installed(name: str) -> bool:
        return get_adapter(name).is_installed()

    cli_only = tray_import or is_t3 or orchestration_enabled(host)
    mode = _member_modes(document, excluded, installed, cli_only=cli_only)["task"]
    health = provider_health.active(effective_root)
    choices: list[SeatChoice] = [seat, *seat.fallbacks]
    accounts_doc = _accounts_for(choices, effective_root)
    # Resolve every account first so one snapshot covers all their concurrency limits.
    resolved = [
        (choice, *_seat_account(choice, accounts_doc, host, skip_exempt=is_t3 or tray_import))
        for choice in choices
    ]
    full = (
        {}
        if queued
        else account_limits.full_accounts(
            [
                (choice.provider, account.id)
                for choice, account, _ in resolved
                if account is not None
            ]
        )
    )
    skipped: list[SkippedChoice] = []
    for position, (choice, account, reason) in enumerate(resolved):
        if account is not None:
            reason = _unavailable_reason(
                choice,
                account,
                document=document,
                mode=mode,
                excluded=excluded,
                host=host,
                installed=installed,
                health=health,
                root=effective_root,
                full=full,
            )
            if reason is None:
                return SpecialistTarget(
                    provider=choice.provider,
                    account=account.id,
                    model=choice.model,
                    effort=choice.effort.strip() or None,
                    fast=True if choice.fast else None,
                    acp_profile=choice.acp_profile,
                    seat_fallback=SeatFallback(
                        position=position, skipped=skipped, note=ORDERED_FALLBACK_NOTE
                    )
                    if position
                    else None,
                    account_kind=account.kind,
                )
        skipped.append(_skipped(choice, reason or "no account available"))
    details = "; ".join(
        f"{item['provider']}/{item.get('model', '?')}"
        + (f" (account={item['account']})" if "account" in item else "")
        + f": {item['reason']}"
        for item in skipped
    )
    raise ValueError(f"The seat of specialist {bot.id!r} has no usable candidate: {details}.")
