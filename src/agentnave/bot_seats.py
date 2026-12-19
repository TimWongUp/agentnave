"""Specialist execution target resolution: a specialist runs as the account its seat names, or
its preserved legacy binding (ADR-0159)."""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from agentnave import account_limits, accounts, provider_health, quota_snapshot
from agentnave.account_limits import full_reason
from agentnave.accounts import AccountsFile
from agentnave.adapters import get_adapter
from agentnave.bots import (
    BotConfig,
    _read_config,  # pyright: ignore[reportPrivateUsage]
    verify_clean_account,
)
from agentnave.host import Host
from agentnave.host_choice import host_cli_mode
from agentnave.members import (
    MemberFileError,
    _member_modes,  # pyright: ignore[reportPrivateUsage]
    check_cli_model,
    data_root,
    orchestration_enabled,
    read_members,
)
from agentnave.orchestration_roles import (
    IMAGE_KIND,
    CustomSeatDifficulty,
    ProviderName,
    ReviewSeat,
)
from agentnave.review_slots import (
    not_configured_message,
    resolve_local_slots,
    resolve_review_slot_name,
)
from agentnave.seat_fallbacks import (
    IMAGE_HOST_CLI_REASON,
    ORDERED_FALLBACK_NOTE,
    RANDOM_CANDIDATE_NOTE,
    SeatFallback,
    SkippedChoice,
    group_fallback_receipt,
    specialist_fallback_seat,
    weighted_index,
)
from agentnave.seats import read_seats
from agentnave.t3 import current_t3_mode


def _normalize_effort(effort: str | None) -> str | None:
    """Normalize blank effort strings (such as ReviewSeat's '' default) to None."""
    cleaned = (effort or "").strip()
    return cleaned or None


def _check_seat_access(
    seat_name: str,
    is_image: bool,
    requested_access: Literal["read", "write"] | None,
    *,
    staged: bool = False,
) -> None:

    if resolve_review_slot_name(seat_name) and (requested_access == "write" or staged):
        raise ValueError(f"Review slot {seat_name!r} is read-only and cannot be staged.")
    if is_image and (requested_access == "read" or staged):
        raise ValueError(
            f"Image generation seat {seat_name!r} requires access='write' and cannot run with "
            "access='read' or staged investigation."
        )


@dataclass(frozen=True, slots=True)
class SpecialistTarget:
    provider: ProviderName
    # None is the CLI's default account: the sign-in the user already has.
    account: str | None
    model: str
    effort: str | None = None
    seat: str | None = None
    seat_fallback: SeatFallback | None = None
    account_kind: Literal["clean"] | None = None


@dataclass(frozen=True, slots=True)
class SeatAccount:
    """The account a seat candidate runs as; `id` None is the CLI's default account."""

    id: str | None = None
    kind: Literal["clean"] | None = None


@dataclass(frozen=True, slots=True)
class SpecialistSeatOption:
    seat_id: str
    role: str
    description: str
    kind: str
    access: Literal["read", "write"]
    difficulty: CustomSeatDifficulty | None
    target: SpecialistTarget | None
    skipped: tuple[SkippedChoice, ...] = ()
    reason: str | None = None


def _read_accounts_doc(root: Path) -> AccountsFile | None:
    if root == data_root():
        return accounts.read_accounts()
    return _read_config("accounts.json", AccountsFile, root)


def _accounts_for(choices: Sequence[ReviewSeat], root: Path) -> AccountsFile | None:
    """accounts.json when a candidate names an account; default accounts never need the file."""
    if all(choice.account is None for choice in choices):
        return None
    return _read_accounts_doc(root)


def lookup_tray_seat_with_access(
    seat_name: str,
) -> tuple[ReviewSeat, bool, bool, Literal["read", "write"]]:
    """Resolve a local, non-image seat for tray-private memory actions."""
    cleaned = seat_name.strip()
    if not cleaned:
        raise ValueError("seat must not be blank")
    if cleaned == "auto":
        raise ValueError(
            "seat='auto' is not supported here; pass a specific configured local seat id."
        )
    if cleaned in read_seats().image_ids():
        raise ValueError(f"Seat {cleaned!r} is an image seat and cannot run memory actions.")

    return _local_seat(cleaned, None)


def _local_seat(
    cleaned: str, host: Host | None
) -> tuple[ReviewSeat, bool, bool, Literal["read", "write"]]:
    if resolved := resolve_review_slot_name(cleaned):
        canonical, _legacy = resolved
        slot_cfg = resolve_local_slots()[canonical]
        if slot_cfg.seat is None:
            raise MemberFileError(not_configured_message(canonical))
        return slot_cfg.seat, False, False, "read"
    catalog = read_seats()
    card = catalog.visible(host).get(cleaned)
    if card is None:
        if any(seat.id == cleaned for seat in catalog.seats):
            raise MemberFileError(f"Seat {cleaned!r} is disabled or unavailable for this host.")
        raise MemberFileError(
            f"Seat {cleaned!r} does not exist in seats.json; choose a configured local seat."
        )
    image = card.kind == IMAGE_KIND
    return card.review_seat(), image, catalog.random_candidates and not image, card.access


def _lookup_tray_import_seat(seat_name: str) -> tuple[ReviewSeat, bool, bool]:
    """Resolve an explicit seat for tray_private_client() read-only memory import."""
    seat_cfg, is_image, randomize, _access = lookup_tray_seat_with_access(seat_name)
    return seat_cfg, is_image, randomize


lookup_tray_seat = _lookup_tray_import_seat


def _lookup_seat_for_bot(
    seat_name: str, host: Host
) -> tuple[ReviewSeat, bool, bool, Literal["read", "write"]]:
    """Resolve an existing local AGN seat for start_bot.

    Returns (seat_config, is_image_seat, randomize_candidates, seat_access). Never matches T3
    remote/instance seats and never accepts seat='auto'.
    """
    cleaned = seat_name.strip()
    if not cleaned:
        raise ValueError("seat must not be blank")
    if cleaned == "auto":
        raise ValueError(
            "seat='auto' is not supported by start_bot; pass a specific configured seat id from list_members."
        )
    return _local_seat(cleaned, None if current_t3_mode(host) == "main" else host)


def _seat_account(
    choice: ReviewSeat,
    accounts_doc: AccountsFile | None,
    host: Host,
    *,
    is_image: bool,
    is_t3_main: bool,
) -> tuple[SeatAccount | None, str | None]:
    """The account a seat candidate runs as, or why this host cannot use the candidate.

    The seat's own account is used as it is, never swapped for another one (ADR-0159). A clean
    account is judged by the account it shares quota with when the host skips its own CLI.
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

    if is_t3_main:
        return account, None
    # A clean account sharing the default one spends the CLI's default account, not a named
    # account the host happens to run as.
    same_host = (
        choice.provider == host.provider and origin == accounts.host_account(host)
        if account.kind == "clean"
        else accounts.is_host_account(host, choice.provider, origin)
    )
    if same_host:
        if is_image:
            return None, IMAGE_HOST_CLI_REASON
        if host_cli_mode(host) == "skip":
            return None, "CLI is the host's own CLI"
    return account, None


def _format_skip(choice: ReviewSeat, reason: str) -> SkippedChoice:
    entry = SkippedChoice(provider=choice.provider, model=choice.model, reason=reason)
    if choice.account is not None:
        entry["account"] = choice.account
    return entry


def _evaluate_specialist_choices(
    seat: ReviewSeat,
    host: Host,
    excluded: frozenset[str],
    *,
    root: Path,
    is_image: bool,
    randomize: bool,
    randrange: Callable[[int], int] | None = None,
    tray_import: bool = False,
) -> tuple[tuple[ReviewSeat, SeatAccount] | None, SeatFallback | None, list[SkippedChoice]]:
    document = read_members()
    is_t3_main = current_t3_mode(host) == "main"

    def installed(name: str) -> bool:
        return get_adapter(name).is_installed()

    cli_only = tray_import or is_t3_main or orchestration_enabled(host)
    mode = _member_modes(document, excluded, installed, cli_only=cli_only)["task"]
    active_health = provider_health.active(root)
    choices = [c.alone() for c in [seat, *seat.fallbacks]]

    accounts_doc = _accounts_for(choices, root)
    # Resolve every account first so one snapshot covers all their concurrency limits.
    resolved = [
        (
            choice,
            *_seat_account(choice, accounts_doc, host, is_image=is_image, is_t3_main=is_t3_main),
        )
        for choice in choices
    ]
    full = account_limits.full_accounts(
        [(choice.provider, account.id) for choice, account, _ in resolved if account is not None]
    )

    skipped: list[SkippedChoice] = []
    usable: list[tuple[int, ReviewSeat, SeatAccount]] = []
    for idx, (choice, account, reason) in enumerate(resolved):
        if account is None:
            skipped.append(_format_skip(choice, reason or "No account available"))
            continue
        reason = _check_specialist_choice_runtime(
            choice,
            account,
            document=document,
            mode=mode,
            excluded=excluded,
            host=host,
            installed=installed,
            active_health=active_health,
            root=root,
            full=full,
        )
        if reason is not None:
            skipped.append(_format_skip(choice, reason))
            continue
        if not randomize:
            receipt = (
                SeatFallback(position=idx, skipped=skipped, note=ORDERED_FALLBACK_NOTE)
                if idx
                else None
            )
            return (choice, account), receipt, skipped
        usable.append((idx, choice, account))

    if not usable:
        return None, None, skipped
    if len(usable) == 1:
        idx, choice, account = usable[0]
        receipt = (
            SeatFallback(position=idx, skipped=skipped, note=ORDERED_FALLBACK_NOTE) if idx else None
        )
        return (choice, account), receipt, skipped
    idx, choice, account = usable[weighted_index([item.weight for _, item, _ in usable], randrange)]
    return (
        (choice, account),
        SeatFallback(position=idx, skipped=skipped, random=True, note=RANDOM_CANDIDATE_NOTE),
        skipped,
    )


def _format_unavailable_seat(seat_name: str, skipped: list[SkippedChoice]) -> str:
    details = "; ".join(
        f"{item['provider']}/{item.get('model', '?')}"
        + (f" (account={item['account']})" if "account" in item else "")
        + f": {item['reason']}"
        for item in skipped
    )
    if details:
        return f"Seat {seat_name!r} has no usable candidate for this specialist: {details}."
    return f"Seat {seat_name!r} has no usable candidate for this specialist."


def _seat_target(
    choice: ReviewSeat, account: SeatAccount, seat: str | None, fallback: SeatFallback | None
) -> SpecialistTarget:
    return SpecialistTarget(
        provider=choice.provider,
        account=account.id,
        model=choice.model,
        effort=_normalize_effort(choice.effort),
        seat=seat,
        seat_fallback=fallback,
        account_kind=account.kind,
    )


def resolve_bot_seat_target(
    seat_name: str,
    host: Host,
    excluded: frozenset[str],
    *,
    root: Path,
    access: Literal["read", "write"] | None = None,
    staged: bool = False,
    randrange: Callable[[int], int] | None = None,
    tray_import: bool = False,
) -> SpecialistTarget:
    """Resolve an explicit seat into a concrete specialist execution target."""
    if tray_import:
        seat_cfg, is_image, randomize = _lookup_tray_import_seat(seat_name)
    else:
        seat_cfg, is_image, randomize, _seat_access = _lookup_seat_for_bot(seat_name, host)
        _check_seat_access(seat_name.strip(), is_image, access, staged=staged)
    picked, receipt, skipped = _evaluate_specialist_choices(
        seat_cfg,
        host,
        excluded,
        root=root,
        is_image=is_image,
        randomize=randomize,
        randrange=randrange,
        tray_import=tray_import,
    )
    if picked is None and not tray_import:
        group_fb = specialist_fallback_seat(seat_name, host, access)
        if group_fb is not None:
            fallback_name, fallback_seat = group_fb
            fb_picked, _fb_receipt, fb_skipped = _evaluate_specialist_choices(
                fallback_seat,
                host,
                excluded,
                root=root,
                is_image=False,
                randomize=randomize,
                randrange=randrange,
            )
            if fb_picked is not None:
                picked = fb_picked
                receipt = group_fallback_receipt(fallback_name, skipped, fb_skipped, _fb_receipt)
            skipped = [*skipped, *fb_skipped]
    if picked is None:
        raise ValueError(_format_unavailable_seat(seat_name, skipped))
    return _seat_target(*picked, seat_name.strip(), receipt)


def _check_specialist_choice_runtime(
    choice: ReviewSeat,
    account: SeatAccount,
    *,
    document: object | None,
    mode: object,
    excluded: frozenset[str],
    host: Host,
    installed: Callable[[str], bool],
    active_health: Mapping[provider_health.Key, provider_health.Health],
    root: Path,
    full: Mapping[tuple[str, str | None], int],
) -> str | None:
    """Runtime availability check for a single candidate and its account."""
    from agentnave.members import MemberFile, ModeStatus

    member_doc = cast(MemberFile | None, document)
    task_mode = cast(ModeStatus, mode)
    try:
        check_cli_model(
            member_doc.clis.get(choice.provider) if member_doc else None,
            choice.provider,
            choice.model,
        )
    except ValueError as exc:
        return str(exc)
    # AgentNave always starts a specialist itself, never as the host's native subagent, so the
    # host's own CLI is not excluded here; `_seat_account` already applied the host's skip rule.
    effective_excluded = excluded - {host.provider} if host.provider is not None else excluded
    member = next(
        (
            m
            for m in task_mode.members
            if m.provider == choice.provider and m.model in (choice.model, "*")
        ),
        None,
    )
    if choice.provider in effective_excluded:
        return "CLI is excluded by this host"
    if task_mode.restricted and all(m.provider != choice.provider for m in task_mode.members):
        return "CLI is disabled in the App"
    if not installed(choice.provider):
        return "CLI is not installed"
    if member is not None and member.error is not None:
        return member.error
    if hit := provider_health.matching(active_health, choice.provider, choice.model, account.id):
        return provider_health.reason(choice.provider, hit[1], hit[0], account=account.id)
    if block := quota_snapshot.blocking(root, choice.provider, account.id, choice.model):
        return block.reason
    if (limit := full.get((choice.provider, account.id))) is not None:
        return full_reason(choice.provider, account.id, limit)
    return None


def list_specialist_local_seats(
    host: Host,
    excluded: frozenset[str],
    *,
    access: Literal["read", "write"],
    staged: bool = False,
    root: Path | None = None,
    randrange: Callable[[int], int] | None = None,
) -> tuple[list[SpecialistSeatOption], list[SpecialistSeatOption]]:
    """Evaluate configured local AGN task seats for specialist execution.

    Returns (usable_options, unavailable_options) in configured order.
    """
    effective_root = data_root() if root is None else root

    catalog = read_seats()
    usable: list[SpecialistSeatOption] = []
    unavailable: list[SpecialistSeatOption] = []
    for card in catalog.visible().values():
        if card.kind == IMAGE_KIND:
            continue
        seat_id = card.id
        seat_cfg = card.review_seat()
        randomize = catalog.random_candidates
        picked, receipt, skipped = _evaluate_specialist_choices(
            seat_cfg,
            host,
            excluded,
            root=effective_root,
            is_image=False,
            randomize=randomize,
            randrange=randrange,
        )
        if picked is None:
            group_fb = specialist_fallback_seat(seat_id, host, access)
            if group_fb is not None:
                fallback_name, fallback_seat = group_fb
                fb_picked, _fb_receipt, fb_skipped = _evaluate_specialist_choices(
                    fallback_seat,
                    host,
                    excluded,
                    root=effective_root,
                    is_image=False,
                    randomize=randomize,
                    randrange=randrange,
                )
                if fb_picked is not None:
                    picked = fb_picked
                    receipt = group_fallback_receipt(
                        fallback_name, skipped, fb_skipped, _fb_receipt
                    )
                skipped = [*skipped, *fb_skipped]
        if picked is not None:
            target = _seat_target(*picked, seat_id, receipt)
            usable.append(
                SpecialistSeatOption(
                    seat_id=seat_id,
                    role=card.role,
                    description=card.description,
                    kind=card.kind,
                    access=card.access,
                    difficulty=card.difficulty,
                    target=target,
                    skipped=tuple(skipped),
                )
            )
        else:
            unavailable.append(
                SpecialistSeatOption(
                    seat_id=seat_id,
                    role=card.role,
                    description=card.description,
                    kind=card.kind,
                    access=card.access,
                    difficulty=card.difficulty,
                    target=None,
                    skipped=tuple(skipped),
                    reason=_format_unavailable_seat(seat_id, skipped),
                )
            )
    return usable, unavailable


def evaluate_legacy_binding(
    bot: BotConfig,
    host: Host,
    excluded: frozenset[str],
    *,
    root: Path | None = None,
) -> tuple[SpecialistTarget | None, str | None]:
    """Check whether a specialist's legacy provider/account/model binding is currently usable.

    Returns (SpecialistTarget, None) when usable, (None, None) when the bot has no complete
    legacy binding, or (None, reason) when the legacy binding exists but is currently blocked.
    """
    binding = bot.legacy_binding()
    if binding is None:
        return None, None
    provider, account, model, effort = binding
    effective_root = data_root() if root is None else root
    try:
        clean_acc = verify_clean_account(provider, account, root=effective_root, bot_id=bot.id)
    except ValueError as exc:
        return None, str(exc)
    is_t3_main = current_t3_mode(host) == "main"
    choice = ReviewSeat(provider=provider, model=model, effort=effort or "", account=clean_acc.id)
    seat_account, skip_reason = _seat_account(
        choice,
        _read_accounts_doc(effective_root),
        host,
        is_image=False,
        is_t3_main=is_t3_main,
    )
    if seat_account is None:
        return (
            None,
            f"Legacy binding {provider}/{model} (account={clean_acc.id}) for specialist {bot.id!r} "
            f"is unavailable: {skip_reason}",
        )
    document = read_members()

    def installed(name: str) -> bool:
        return get_adapter(name).is_installed()

    cli_only = is_t3_main or orchestration_enabled(host)
    mode = _member_modes(document, excluded, installed, cli_only=cli_only)["task"]
    active_health = provider_health.active(effective_root)
    full = account_limits.full_accounts([(provider, seat_account.id)])
    reason = _check_specialist_choice_runtime(
        choice,
        seat_account,
        document=document,
        mode=mode,
        excluded=excluded,
        host=host,
        installed=installed,
        active_health=active_health,
        root=effective_root,
        full=full,
    )
    if reason is not None:
        return (
            None,
            f"Legacy binding {provider}/{model} (account={clean_acc.id}) for specialist {bot.id!r} "
            f"is unavailable: {reason}",
        )
    return _seat_target(choice, seat_account, None, None), None


def verify_bot_seat_access(
    seat_name: str,
    *,
    host: Host,
    access: Literal["read", "write"] | None = None,
) -> None:
    """Re-verify that an existing seat still permits the requested access (e.g., on resume)."""
    _seat_cfg, is_image, _randomize, _seat_access = _lookup_seat_for_bot(seat_name, host)
    _check_seat_access(seat_name.strip(), is_image, access)


def specialist_selectable_choices(
    seat_name: str | None,
    host: Host,
    *,
    allow_fallback: bool,
    access: Literal["read", "write"] | None = None,
) -> int:
    """How many configured seat choices a specialist start may try on capacity race."""
    if not allow_fallback or not seat_name or not seat_name.strip():
        return 1
    try:
        seat_cfg, _is_image, _randomize, _seat_access = _lookup_seat_for_bot(seat_name, host)
    except (MemberFileError, ValueError):
        return 1
    total = 1 + len(seat_cfg.fallbacks)
    if (group_fb := specialist_fallback_seat(seat_name, host, access)) is not None:
        total += 1 + len(group_fb[1].fallbacks)
    return total


def _account_text(account: str | None) -> str:
    return f"account={account}" if account is not None else "default account"


def verify_bot_pinned_target(
    bot: BotConfig,
    *,
    seat: str | None,
    provider: str | None,
    account: str | None,
    model: str | None,
    effort: str | None,
    host: Host,
    excluded: frozenset[str],
    root: Path,
    access: Literal["read", "write"] | None = None,
    allow_seat_fallback: bool = False,
) -> SpecialistTarget:
    """Re-verify a recommended specialist execution target without re-rolling (ADR-0153).

    Checks current seat/legacy config, the candidate's account, host same-CLI rules,
    model pool, CLI installation, health cooldown, quota snapshot, and concurrency limits.
    An omitted account names the CLI's default one and never matches a candidate of another.
    """
    if provider is None or model is None:
        raise ValueError(
            "When pinning a recommended specialist candidate, provider and model must be "
            "provided together, with account when the recommendation names one."
        )

    norm_effort = _normalize_effort(effort)
    if seat is None:
        binding = bot.legacy_binding()
        if binding is None:
            raise ValueError(
                f"Specialist {bot.id!r} has no legacy binding; pass seat along with the "
                "recommended candidate."
            )
        b_provider, b_account, b_model, b_effort = binding
        if (
            b_provider != provider
            or b_account != account
            or b_model != model
            or _normalize_effort(b_effort) != norm_effort
        ):
            raise ValueError(
                f"Pinned candidate ({provider}/{model}, account={account}, effort={norm_effort}) "
                f"does not match specialist {bot.id!r}'s current legacy binding "
                f"({b_provider}/{b_model}, account={b_account}, effort={b_effort}); "
                "re-run recommend_seat."
            )
        target, reason = evaluate_legacy_binding(bot, host, excluded, root=root)
        if target is None:
            raise ValueError(reason or f"Legacy binding for specialist {bot.id!r} is unavailable.")
        return target

    seat_cfg, is_image, randomize, _seat_access = _lookup_seat_for_bot(seat, host)
    _check_seat_access(seat.strip(), is_image, access)
    is_t3_main = current_t3_mode(host) == "main"

    candidate_seats: list[ReviewSeat] = [c.alone() for c in [seat_cfg, *seat_cfg.fallbacks]]
    group_fb = specialist_fallback_seat(seat, host, access)
    if group_fb is not None:
        _, fb_seat = group_fb
        candidate_seats.extend(c.alone() for c in [fb_seat, *fb_seat.fallbacks])

    accounts_doc = _accounts_for(candidate_seats, root)
    matched: tuple[ReviewSeat, SeatAccount] | None = None
    mismatch_reasons: list[str] = []
    for choice in candidate_seats:
        choice_effort = (choice.effort or "").strip() or None
        if choice.provider != provider or choice.model != model or choice_effort != norm_effort:
            continue
        seat_account, skip_reason = _seat_account(
            choice, accounts_doc, host, is_image=is_image, is_t3_main=is_t3_main
        )
        if seat_account is None:
            mismatch_reasons.append(skip_reason or "no account available")
            continue
        if seat_account.id != account:
            mismatch_reasons.append(
                f"seat runs as {_account_text(seat_account.id)}, not {_account_text(account)}"
            )
            continue
        matched = (choice, seat_account)
        break

    if matched is None:
        detail = f" ({'; '.join(mismatch_reasons)})" if mismatch_reasons else ""
        raise ValueError(
            f"Recommended candidate {provider}/{model} ({_account_text(account)}, effort={norm_effort}) "
            f"is no longer valid for seat {seat!r}{detail}; re-run recommend_seat to get a fresh "
            "selection."
        )

    matched_choice, matched_account = matched
    document = read_members()

    def installed(name: str) -> bool:
        return get_adapter(name).is_installed()

    cli_only = is_t3_main or orchestration_enabled(host)
    mode = _member_modes(document, excluded, installed, cli_only=cli_only)["task"]
    active_health = provider_health.active(root)
    full = account_limits.full_accounts([(matched_choice.provider, matched_account.id)])
    reason = _check_specialist_choice_runtime(
        matched_choice,
        matched_account,
        document=document,
        mode=mode,
        excluded=excluded,
        host=host,
        installed=installed,
        active_health=active_health,
        root=root,
        full=full,
    )
    if reason is not None:
        if allow_seat_fallback:
            picked, receipt, skipped = _evaluate_specialist_choices(
                seat_cfg,
                host,
                excluded,
                root=root,
                is_image=is_image,
                randomize=randomize,
            )
            if picked is None and group_fb is not None:
                fallback_name, fallback_seat = group_fb
                fb_picked, _fb_receipt, fb_skipped = _evaluate_specialist_choices(
                    fallback_seat,
                    host,
                    excluded,
                    root=root,
                    is_image=False,
                    randomize=randomize,
                )
                if fb_picked is not None:
                    picked = fb_picked
                    receipt = group_fallback_receipt(
                        fallback_name, skipped, fb_skipped, _fb_receipt
                    )
                skipped = [*skipped, *fb_skipped]
            if picked is not None:
                return _seat_target(*picked, seat.strip(), receipt)
            raise ValueError(_format_unavailable_seat(seat, skipped))
        raise ValueError(
            f"Recommended candidate {provider}/{model} "
            f"({_account_text(account)}) on seat {seat!r} is currently unavailable: {reason}. "
            "Re-run recommend_seat instead of retrying a stale candidate."
        )
    return _seat_target(matched_choice, matched_account, seat.strip(), None)


def resolve_bot_execution_target(
    bot: BotConfig,
    *,
    seat: str | None,
    host: Host,
    excluded: frozenset[str],
    root: Path,
    access: Literal["read", "write"] | None = None,
    randrange: Callable[[int], int] | None = None,
    tray_import: bool = False,
) -> SpecialistTarget:
    """Resolve how a specialist executes: explicit seat if given, else preserved legacy binding."""
    if seat is not None:
        return resolve_bot_seat_target(
            seat,
            host,
            excluded,
            root=root,
            access=access,
            randrange=randrange,
            tray_import=tray_import,
        )
    binding = bot.legacy_binding()
    if binding is None:
        missing = bot.missing_legacy_fields()
        if len(missing) == 3:
            raise ValueError(
                f"Specialist {bot.id!r} has no bound provider/account/model; "
                "pass seat='<seat_id>' to choose an existing configured seat from list_members."
            )
        raise ValueError(
            f"Specialist {bot.id!r} has an incomplete legacy binding (missing {', '.join(missing)}); "
            "pass seat='<seat_id>' to choose an existing configured seat from list_members."
        )
    provider, account, model, effort = binding
    if tray_import:
        verify_clean_account(provider, account, root=root, bot_id=bot.id)
        return SpecialistTarget(
            provider=provider,
            account=account,
            model=model,
            effort=_normalize_effort(effort),
            account_kind="clean",
        )
    target, reason = evaluate_legacy_binding(bot, host, excluded, root=root)
    if target is None:
        raise ValueError(reason or f"Legacy binding for specialist {bot.id!r} is unavailable.")
    return target
