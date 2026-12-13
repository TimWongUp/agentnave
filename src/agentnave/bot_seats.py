"""Specialist execution target resolution: legacy bindings, seat lookup, and unique clean
environment matching (ADR-0153 Phase 2)."""

from __future__ import annotations

import sys
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast, get_args

from agentnave import accounts, provider_health, quota_snapshot
from agentnave.account_limits import full_accounts, full_reason
from agentnave.accounts import ACCOUNT_PROVIDERS, Account, AccountsFile
from agentnave.adapters import get_adapter
from agentnave.bots import (
    BotConfig,
    _read_config,  # pyright: ignore[reportPrivateUsage]
    verify_clean_account,
)
from agentnave.decision_seats import (
    decision_seats_for,
    random_candidates_enabled,
    read_decision_seats,
)
from agentnave.host import Host
from agentnave.host_choice import host_cli_mode
from agentnave.members import (
    MemberFileError,
    _member_modes,  # pyright: ignore[reportPrivateUsage]
    _read_app_file,  # pyright: ignore[reportPrivateUsage]
    check_cli_model,
    data_root,
    orchestration_decision,
    orchestration_enabled,
    read_members,
    role_seat,
)
from agentnave.orchestration_roles import (
    IMAGE_KIND,
    Difficulty,
    OrchestrationFile,
    OrchestrationRole,
    ReviewSeat,
    seat_role,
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
    SPECIALIST_FALLBACK_NOTE,
    SeatFallback,
    SkippedChoice,
    choose_index,
    specialist_fallback_seat,
)
from agentnave.t3 import current_t3_mode

type CleanProvider = Literal["claude", "codex", "antigravity"]


@dataclass(frozen=True, slots=True)
class SpecialistTarget:
    provider: CleanProvider
    account: str
    model: str
    effort: str | None = None
    seat: str | None = None
    seat_fallback: SeatFallback | None = None


def _read_accounts_doc(root: Path) -> AccountsFile | None:
    if root == data_root():
        return accounts.read_accounts()
    return _read_config("accounts.json", AccountsFile, root)


def _lookup_tray_import_seat(seat_name: str) -> tuple[ReviewSeat, bool, bool]:
    """Resolve an explicit seat for tray_private_client() memory import.

    Follows the tray UI's exact source order and deduplication:
    1) decision-seats.json, 2) orchestration.json, 3) review-slots.json / legacy review.json.
    Never falls through on a same-ID hit to implicitly re-select a different source.
    """
    cleaned = seat_name.strip()
    if not cleaned:
        raise ValueError("seat must not be blank")
    if cleaned == "auto":
        raise ValueError(
            "seat='auto' is not supported by start_bot; pass a specific configured seat id from list_members."
        )
    if cleaned == "image-generator":
        raise ValueError(f"Seat {cleaned!r} is an image seat and cannot run memory import.")

    first_error: MemberFileError | None = None

    try:
        decision_doc = read_decision_seats()
    except MemberFileError as exc:
        first_error = exc
        decision_doc = None
    if decision_doc is not None:
        for custom_item in decision_doc.seats:
            if custom_item.id == cleaned:
                if custom_item.kind == IMAGE_KIND:
                    raise ValueError(
                        f"Seat {cleaned!r} is an image seat and cannot run memory import."
                    )
                return custom_item.review_seat(), False, decision_doc.random_candidates

    if cleaned in get_args(OrchestrationRole.__value__):
        try:
            roles = _read_app_file("orchestration.json", OrchestrationFile, MemberFileError)
        except MemberFileError as exc:
            if first_error is None:
                first_error = exc
            roles = None
        if roles is not None:
            definition = seat_role(cleaned)
            if definition is not None and roles.group_enabled(definition.group):
                diff = cast(Difficulty, cleaned.rsplit("-", 1)[1])
                if (fixed := roles.group_seats(definition.group).get(diff)) is not None:
                    return fixed, False, False

    if resolved := resolve_review_slot_name(cleaned):
        canonical, _legacy = resolved
        slot_cfg = resolve_local_slots()[canonical]
        if slot_cfg.seat is None:
            raise MemberFileError(not_configured_message(canonical))
        return slot_cfg.seat, False, False

    if first_error is not None:
        raise first_error
    raise MemberFileError(
        f"Seat {cleaned!r} is not configured in local AgentNave seat settings "
        "(decision-seats.json, orchestration.json, or review-slots.json); "
        "configure a local AGN seat in the AgentNave App."
    )


def _lookup_seat_for_bot(seat_name: str, host: Host) -> tuple[ReviewSeat, bool, bool]:
    """Resolve an existing local AGN seat for start_bot.

    Returns (seat_config, is_image_seat, randomize_candidates). Never matches T3 remote/instance
    seats and never accepts seat='auto' (Phase 2 explicit seat selection only).
    """
    cleaned = seat_name.strip()
    if not cleaned:
        raise ValueError("seat must not be blank")
    if cleaned == "auto":
        raise ValueError(
            "seat='auto' is not supported by start_bot; pass a specific configured seat id from list_members."
        )
    if orchestration_decision(host):
        custom = decision_seats_for(host) or {}
        if cleaned in custom:
            found = custom[cleaned]
            return found.review_seat(), found.kind == IMAGE_KIND, random_candidates_enabled(host)
        if resolved := resolve_review_slot_name(cleaned):
            canonical, _legacy = resolved
            slot_cfg = resolve_local_slots()[canonical]
            if slot_cfg.seat is None:
                raise MemberFileError(not_configured_message(canonical))
            return slot_cfg.seat, False, False
        raise MemberFileError(
            f"Seat {cleaned!r} is not configured in decision-seats.json or review-slots.json; "
            "choose a seat from list_members."
        )
    if orchestration_enabled(host):
        found_seat = role_seat(cleaned, host, required=True)
        assert found_seat is not None
        return found_seat, cleaned == "image-generator", False

    # T3 main, meetings-only, or orchestration-off hosts can still invoke specialists on local AGN seats.
    if resolved := resolve_review_slot_name(cleaned):
        canonical, _legacy = resolved
        slot_cfg = resolve_local_slots()[canonical]
        if slot_cfg.seat is None:
            raise MemberFileError(not_configured_message(canonical))
        return slot_cfg.seat, False, False
    decision_doc = read_decision_seats()
    if decision_doc is not None:
        for custom_item in decision_doc.seats:
            if custom_item.id == cleaned:
                return (
                    custom_item.review_seat(),
                    custom_item.kind == IMAGE_KIND,
                    decision_doc.random_candidates,
                )
    if cleaned in get_args(OrchestrationRole.__value__):
        roles = _read_app_file("orchestration.json", OrchestrationFile, MemberFileError)
        if roles is not None:
            if cleaned == "image-generator":
                if (img := roles.image_seat(host)) is not None:
                    return img, True, False
            else:
                definition = seat_role(cleaned)
                if definition is not None and roles.group_enabled(definition.group):
                    diff = cast(Difficulty, cleaned.rsplit("-", 1)[1])
                    if (fixed := roles.group_seats(definition.group).get(diff)) is not None:
                        return fixed, False, False
    raise MemberFileError(
        f"Seat {cleaned!r} is not configured in local AgentNave seat settings "
        "(orchestration.json, decision-seats.json, or review-slots.json); "
        "configure a local AGN seat in the AgentNave App."
    )


def _match_clean_environment(
    choice: ReviewSeat,
    accounts_doc: AccountsFile | None,
    host: Host,
    *,
    is_image: bool,
    is_t3_main: bool,
) -> tuple[Account | None, str | None, bool]:
    """Apply platform filter, origin-account skip/image rules, and unique clean-env matching.

    Returns (clean_account | None, skip_reason | None, same_host_origin).
    """
    if choice.provider not in ACCOUNT_PROVIDERS:
        return (
            None,
            f"{choice.provider} does not support clean environments for specialists",
            False,
        )
    if choice.provider == "antigravity" and sys.platform == "win32":
        return None, "Antigravity clean accounts are unsupported on Windows", False

    registered = accounts_doc.accounts if accounts_doc is not None else ()
    explicit_clean: Account | None = None
    source_account: str | None = None
    if choice.account is not None:
        found = next(
            (
                item
                for item in registered
                if item.id == choice.account and item.provider == choice.provider
            ),
            None,
        )
        if found is None:
            return (
                None,
                f"Account {choice.account!r} is not registered for {choice.provider} in accounts.json",
                False,
            )
        if found.kind == "clean":
            explicit_clean = found
            source_account = found.shares
        else:
            source_account = found.id

    if explicit_clean is not None:
        # An explicit clean account with shares=None spends the CLI's default account,
        # not a named account the host happens to run as.
        same_host = (
            (not is_t3_main)
            and host.provider is not None
            and choice.provider == host.provider
            and source_account == accounts.host_account(host)
        )
    else:
        same_host = (not is_t3_main) and accounts.is_host_account(
            host, choice.provider, source_account
        )
    if same_host:
        if is_image:
            return None, IMAGE_HOST_CLI_REASON, True
        if host_cli_mode(host) == "skip":
            return None, "CLI is the host's own CLI", True

    if explicit_clean is not None:
        return explicit_clean, None, same_host

    matches = [
        item
        for item in registered
        if item.provider == choice.provider
        and item.kind == "clean"
        and item.shares == source_account
    ]
    origin = f"account {source_account!r}" if source_account is not None else "the default account"
    if len(matches) == 1:
        return matches[0], None, same_host
    if not matches:
        return (
            None,
            f"No clean {choice.provider} environment is configured for {origin} in accounts.json; "
            "configure one in the AgentNave App",
            same_host,
        )
    ids = ", ".join(item.id for item in matches)
    return (
        None,
        f"Multiple clean {choice.provider} environments share {origin} ({ids}); "
        "specify the exact clean environment on the seat to disambiguate",
        same_host,
    )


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
    in_use: Collection[tuple[str, str | None, str]] = (),
    randrange: Callable[[int], int] | None = None,
    tray_import: bool = False,
) -> tuple[tuple[ReviewSeat, Account] | None, SeatFallback | None, list[SkippedChoice]]:
    document = read_members()
    accounts_doc = _read_accounts_doc(root)
    is_t3_main = current_t3_mode(host) == "main"

    def installed(name: str) -> bool:
        return get_adapter(name).is_installed()

    cli_only = tray_import or is_t3_main or orchestration_enabled(host)
    mode = _member_modes(document, excluded, installed, cli_only=cli_only)["task"]
    active_health = provider_health.active(root)
    choices = [c.alone() for c in [seat, *seat.fallbacks]]

    # Pre-match clean environments so concurrency limits are checked against the mapped clean accounts.
    matched: list[tuple[int, ReviewSeat, Account | None, str | None, bool]] = []
    clean_pairs: list[tuple[str, str | None]] = []
    for idx, choice in enumerate(choices):
        clean_acc, clean_reason, same_host = _match_clean_environment(
            choice, accounts_doc, host, is_image=is_image, is_t3_main=is_t3_main
        )
        matched.append((idx, choice, clean_acc, clean_reason, same_host))
        if clean_acc is not None:
            clean_pairs.append((choice.provider, clean_acc.id))
    full = full_accounts(clean_pairs) if clean_pairs else {}

    skipped: list[SkippedChoice] = []
    usable: list[tuple[int, ReviewSeat, Account]] = []
    for idx, choice, clean_acc, clean_reason, _same_host in matched:
        if clean_reason is not None or clean_acc is None:
            skipped.append(_format_skip(choice, clean_reason or "No clean environment available"))
            continue
        reason: str | None = None
        try:
            check_cli_model(
                document.clis.get(choice.provider) if document else None,
                choice.provider,
                choice.model,
            )
        except ValueError as exc:
            reason = str(exc)
        if reason is None:
            # Specialist runs always launch in a clean environment (never native subagent).
            # Candidates that passed _match_clean_environment are either T3-main exempt,
            # non-skipped same-host clean launches, or distinct origin accounts; other
            # excluded providers still apply.
            effective_excluded = (
                excluded - {host.provider} if host.provider is not None else excluded
            )
            member = next(
                (
                    m
                    for m in mode.members
                    if m.provider == choice.provider and m.model in (choice.model, "*")
                ),
                None,
            )
            if choice.provider in effective_excluded:
                reason = "CLI is excluded by this host"
            elif mode.restricted and all(m.provider != choice.provider for m in mode.members):
                reason = "CLI is disabled in the App"
            elif not installed(choice.provider):
                reason = "CLI is not installed"
            elif member is not None and member.error is not None:
                reason = member.error
            elif hit := provider_health.matching(
                active_health, choice.provider, choice.model, clean_acc.id
            ):
                reason = provider_health.reason(
                    choice.provider, hit[1], hit[0], account=clean_acc.id
                )
            elif block := quota_snapshot.blocking(
                root, choice.provider, clean_acc.id, choice.model
            ):
                reason = block.reason
            elif (limit := full.get((choice.provider, clean_acc.id))) is not None:
                reason = full_reason(choice.provider, clean_acc.id, limit)

        if reason is not None:
            skipped.append(_format_skip(choice, reason))
            continue
        if not randomize:
            receipt = (
                SeatFallback(position=idx, skipped=skipped, note=ORDERED_FALLBACK_NOTE)
                if idx
                else None
            )
            return (choice, clean_acc), receipt, skipped
        usable.append((idx, choice, clean_acc))

    if not usable:
        return None, None, skipped
    if len(usable) == 1:
        idx, choice, clean_acc = usable[0]
        receipt = (
            SeatFallback(position=idx, skipped=skipped, note=ORDERED_FALLBACK_NOTE) if idx else None
        )
        return (choice, clean_acc), receipt, skipped
    busy = set(in_use)
    pool = [item for item in usable if item[1].key() not in busy] or usable
    idx, choice, clean_acc = (
        pool[0] if len(pool) == 1 else pool[(randrange or choose_index)(len(pool))]
    )
    return (
        (choice, clean_acc),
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
        return f"Seat {seat_name!r} has no usable clean environment for this specialist: {details}."
    return f"Seat {seat_name!r} has no usable clean environment for this specialist."


def resolve_bot_seat_target(
    seat_name: str,
    host: Host,
    excluded: frozenset[str],
    *,
    root: Path,
    in_use: Collection[tuple[str, str | None, str]] = (),
    randrange: Callable[[int], int] | None = None,
    tray_import: bool = False,
) -> SpecialistTarget:
    """Resolve an explicit seat into a concrete specialist execution target on a clean account."""
    seat_cfg, is_image, randomize = (
        _lookup_tray_import_seat(seat_name)
        if tray_import
        else _lookup_seat_for_bot(seat_name, host)
    )
    picked, receipt, skipped = _evaluate_specialist_choices(
        seat_cfg,
        host,
        excluded,
        root=root,
        is_image=is_image,
        randomize=randomize,
        in_use=in_use,
        randrange=randrange,
        tray_import=tray_import,
    )
    if picked is None and not tray_import:
        group_fb = specialist_fallback_seat(seat_name, host)
        if group_fb is not None:
            fallback_name, fallback_seat = group_fb
            fb_picked, _fb_receipt, fb_skipped = _evaluate_specialist_choices(
                fallback_seat,
                host,
                excluded,
                root=root,
                is_image=False,
                randomize=False,
                in_use=in_use,
                randrange=randrange,
            )
            skipped = [*skipped, *fb_skipped]
            if fb_picked is not None:
                picked = fb_picked
                receipt = SeatFallback(
                    position=len(skipped),
                    fallback_seat=fallback_name,
                    skipped=skipped,
                    note=SPECIALIST_FALLBACK_NOTE,
                )
    if picked is None:
        raise ValueError(_format_unavailable_seat(seat_name, skipped))
    choice, clean_acc = picked
    return SpecialistTarget(
        provider=clean_acc.provider,
        account=clean_acc.id,
        model=choice.model,
        effort=choice.effort,
        seat=seat_name.strip(),
        seat_fallback=receipt,
    )


def resolve_bot_execution_target(
    bot: BotConfig,
    *,
    seat: str | None,
    host: Host,
    excluded: frozenset[str],
    root: Path,
    in_use: Collection[tuple[str, str | None, str]] = (),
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
            in_use=in_use,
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
    verify_clean_account(provider, account, root=root, bot_id=bot.id)
    return SpecialistTarget(
        provider=provider,
        account=account,
        model=model,
        effort=effort,
        seat=None,
        seat_fallback=None,
    )
