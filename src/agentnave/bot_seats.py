"""Specialist execution target resolution: legacy bindings, seat lookup, and unique clean
environment matching (ADR-0153 Phase 2)."""

from __future__ import annotations

import sys
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast, get_args

from agentnave import account_limits, accounts, provider_health, quota_snapshot
from agentnave.account_limits import full_reason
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
    CustomSeatDifficulty,
    Difficulty,
    OrchestrationFile,
    OrchestrationRole,
    ReviewSeat,
    role_catalog,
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


def _normalize_effort(effort: str | None) -> str | None:
    """Normalize blank effort strings (such as ReviewSeat's '' default) to None."""
    cleaned = (effort or "").strip()
    return cleaned or None


def _check_seat_access(
    seat_name: str,
    seat_access: Literal["read", "write"],
    is_image: bool,
    requested_access: Literal["read", "write"] | None,
    *,
    staged: bool = False,
) -> None:
    """Ensure a specialist never upgrades a read-only seat to write or misuses an image seat."""
    if requested_access is None:
        return
    if is_image and (requested_access == "read" or staged):
        raise ValueError(
            f"Image generation seat {seat_name!r} requires access='write' and cannot run with "
            "access='read' or staged investigation."
        )
    if staged and seat_access != "write":
        raise ValueError(
            f"Seat {seat_name!r} has access='read', not a writable seat required for staged "
            "read->write investigation; choose a non-image writable seat instead."
        )
    if requested_access == "write" and seat_access == "read":
        raise ValueError(
            f"Seat {seat_name!r} is read-only (access='read') and cannot run a specialist with "
            "access='write'; choose a writable seat or pass access='read'."
        )


@dataclass(frozen=True, slots=True)
class SpecialistTarget:
    provider: CleanProvider
    account: str
    model: str
    effort: str | None = None
    seat: str | None = None
    seat_fallback: SeatFallback | None = None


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


def lookup_tray_seat_with_access(
    seat_name: str,
) -> tuple[ReviewSeat, bool, bool, Literal["read", "write"]]:
    """Resolve an explicit local seat for tray-private actions with its configured access tier.

    Follows the tray UI's exact source order and deduplication:
    1) decision-seats.json, 2) orchestration.json, 3) review-slots.json / legacy review.json.
    Never falls through on a same-ID hit to implicitly re-select a different source.
    """
    cleaned = seat_name.strip()
    if not cleaned:
        raise ValueError("seat must not be blank")
    if cleaned == "auto":
        raise ValueError(
            "seat='auto' is not supported here; pass a specific configured local seat id."
        )
    if cleaned == "image-generator":
        raise ValueError(f"Seat {cleaned!r} is an image seat and cannot run memory actions.")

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
                        f"Seat {cleaned!r} is an image seat and cannot run memory actions."
                    )
                return (
                    custom_item.review_seat(),
                    False,
                    decision_doc.random_candidates,
                    custom_item.access,
                )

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
                    return fixed, False, False, definition.access

    if resolved := resolve_review_slot_name(cleaned):
        canonical, _legacy = resolved
        slot_cfg = resolve_local_slots()[canonical]
        if slot_cfg.seat is None:
            raise MemberFileError(not_configured_message(canonical))
        return slot_cfg.seat, False, False, "read"

    if first_error is not None:
        raise first_error
    raise MemberFileError(
        f"Seat {cleaned!r} is not configured in local AgentNave seat settings "
        "(decision-seats.json, orchestration.json, or review-slots.json); "
        "configure a local AGN seat in the AgentNave App."
    )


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
    is_t3_main = current_t3_mode(host) == "main"
    if orchestration_decision(host):
        if is_t3_main:
            # T3 main threads exempt same-host image seats (ADR-0153); let _match_clean_environment filter.
            decision_doc = read_decision_seats()
            custom = {s.id: s for s in decision_doc.seats} if decision_doc is not None else {}
        else:
            custom = decision_seats_for(host) or {}
        if cleaned in custom:
            found = custom[cleaned]
            return (
                found.review_seat(),
                found.kind == IMAGE_KIND,
                random_candidates_enabled(host),
                found.access,
            )
        if resolved := resolve_review_slot_name(cleaned):
            canonical, _legacy = resolved
            slot_cfg = resolve_local_slots()[canonical]
            if slot_cfg.seat is None:
                raise MemberFileError(not_configured_message(canonical))
            return slot_cfg.seat, False, False, "read"
        raise MemberFileError(
            f"Seat {cleaned!r} is not configured in decision-seats.json or review-slots.json; "
            "choose a seat from list_members."
        )
    if orchestration_enabled(host):
        if is_t3_main and cleaned == "image-generator":
            roles = _read_app_file("orchestration.json", OrchestrationFile, MemberFileError)
            if roles is not None and roles.image_generation is not None:
                return roles.image_generation, True, False, "write"
        found_seat = role_seat(cleaned, host, required=True)
        assert found_seat is not None
        if cleaned == "image-generator":
            return found_seat, True, False, "write"
        definition = seat_role(cleaned)
        seat_access: Literal["read", "write"] = (
            definition.access if definition is not None else "read"
        )
        return found_seat, False, False, seat_access

    # T3 main or orchestration-off hosts can still invoke specialists on local AGN seats.
    if resolved := resolve_review_slot_name(cleaned):
        canonical, _legacy = resolved
        slot_cfg = resolve_local_slots()[canonical]
        if slot_cfg.seat is None:
            raise MemberFileError(not_configured_message(canonical))
        return slot_cfg.seat, False, False, "read"
    decision_doc = read_decision_seats()
    if decision_doc is not None:
        for custom_item in decision_doc.seats:
            if custom_item.id == cleaned:
                return (
                    custom_item.review_seat(),
                    custom_item.kind == IMAGE_KIND,
                    decision_doc.random_candidates,
                    custom_item.access,
                )
    if cleaned in get_args(OrchestrationRole.__value__):
        roles = _read_app_file("orchestration.json", OrchestrationFile, MemberFileError)
        if roles is not None:
            if cleaned == "image-generator":
                img = roles.image_generation if is_t3_main else roles.image_seat(host)
                if img is not None:
                    return img, True, False, "write"
            else:
                definition = seat_role(cleaned)
                if definition is not None and roles.group_enabled(definition.group):
                    diff = cast(Difficulty, cleaned.rsplit("-", 1)[1])
                    if (fixed := roles.group_seats(definition.group).get(diff)) is not None:
                        return fixed, False, False, definition.access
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
    full = account_limits.full_accounts(clean_pairs) if clean_pairs else {}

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
    access: Literal["read", "write"] | None = None,
    staged: bool = False,
    in_use: Collection[tuple[str, str | None, str]] = (),
    randrange: Callable[[int], int] | None = None,
    tray_import: bool = False,
) -> SpecialistTarget:
    """Resolve an explicit seat into a concrete specialist execution target on a clean account."""
    if tray_import:
        seat_cfg, is_image, randomize = _lookup_tray_import_seat(seat_name)
    else:
        seat_cfg, is_image, randomize, seat_access = _lookup_seat_for_bot(seat_name, host)
        _check_seat_access(seat_name.strip(), seat_access, is_image, access, staged=staged)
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
        effort=_normalize_effort(choice.effort),
        seat=seat_name.strip(),
        seat_fallback=receipt,
    )


def _check_specialist_choice_runtime(
    choice: ReviewSeat,
    clean_acc: Account,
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
    """Runtime availability check for a single (choice, clean_acc) pair."""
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
    if hit := provider_health.matching(active_health, choice.provider, choice.model, clean_acc.id):
        return provider_health.reason(choice.provider, hit[1], hit[0], account=clean_acc.id)
    if block := quota_snapshot.blocking(root, choice.provider, clean_acc.id, choice.model):
        return block.reason
    if (limit := full.get((choice.provider, clean_acc.id))) is not None:
        return full_reason(choice.provider, clean_acc.id, limit)
    return None


def _collect_local_specialist_seat_defs(
    host: Host,
    *,
    access: Literal["read", "write"],
    staged: bool,
) -> list[
    tuple[
        str,
        str,
        str,
        str,
        Literal["read", "write"],
        CustomSeatDifficulty | None,
        ReviewSeat,
        bool,
        bool,
    ]
]:
    """Collect configured local AGN task seats matching (access, staged).

    Returns tuples of (seat_id, role, description, kind, seat_access, difficulty, review_seat,
    is_image, randomize). In T3 main thread (even when orchestration.json is 'off'), falls back
    to decision-seats.json or orchestration.json without requiring normal auto-dispatch.
    """
    wanted: Literal["read", "write"] = "write" if staged else access
    entries: list[
        tuple[
            str,
            str,
            str,
            str,
            Literal["read", "write"],
            CustomSeatDifficulty | None,
            ReviewSeat,
            bool,
            bool,
        ]
    ] = []

    def _add_custom_seats(seats: Collection[object], *, randomize: bool) -> None:
        from agentnave.orchestration_roles import CustomSeat

        for raw in seats:
            seat = cast(CustomSeat, raw)
            if seat.access != wanted:
                continue
            if staged and seat.kind == IMAGE_KIND:
                continue
            entries.append(
                (
                    seat.id,
                    seat.role,
                    seat.description,
                    seat.kind,
                    seat.access,
                    seat.difficulty,
                    seat.review_seat(),
                    seat.kind == IMAGE_KIND,
                    randomize,
                )
            )

    is_t3_main = current_t3_mode(host) == "main"

    def _add_orchestration_seats(
        roles: OrchestrationFile, *, skip_ids: Collection[str] = ()
    ) -> None:
        skipped_set = set(skip_ids)
        for role_def in role_catalog():
            if not roles.group_enabled(role_def.group):
                continue
            if role_def.access != wanted:
                continue
            group_seats = roles.group_seats(role_def.group)
            for diff, seat in group_seats.items():
                seat_id = f"{role_def.seat_prefix}-{diff}"
                if seat_id in skipped_set:
                    continue
                entries.append(
                    (
                        seat_id,
                        role_def.name_zh,
                        role_def.scope_zh,
                        role_def.group,
                        role_def.access,
                        diff,
                        seat,
                        False,
                        False,
                    )
                )
        if wanted == "write" and not staged and "image-generator" not in skipped_set:
            img = roles.image_generation if is_t3_main else roles.image_seat(host)
            if img is not None:
                entries.append(
                    (
                        "image-generator",
                        "Image generator",
                        "Image generation",
                        IMAGE_KIND,
                        "write",
                        None,
                        img,
                        True,
                        False,
                    )
                )

    if orchestration_decision(host):
        if is_t3_main:
            decision_doc = read_decision_seats()
            raw_seats = decision_doc.seats if decision_doc is not None else ()
            _add_custom_seats(raw_seats, randomize=random_candidates_enabled(host))
        else:
            custom = decision_seats_for(host) or {}
            _add_custom_seats(custom.values(), randomize=random_candidates_enabled(host))
        return entries

    if orchestration_enabled(host):
        roles = _read_app_file("orchestration.json", OrchestrationFile, MemberFileError)
        if roles is not None:
            _add_orchestration_seats(roles)
        return entries

    # T3 main, meetings-only, or orchestration-off hosts: read configured local AGN seats
    # directly in the same decision-seats -> orchestration lookup order, deduplicating by seat id
    # so discovery matches _lookup_seat_for_bot (ADR-0153).
    seen_ids: set[str] = set()
    decision_doc = read_decision_seats()
    if decision_doc is not None and decision_doc.seats:
        seen_ids.update(seat.id for seat in decision_doc.seats)
        _add_custom_seats(decision_doc.seats, randomize=decision_doc.random_candidates)
    roles = _read_app_file("orchestration.json", OrchestrationFile, MemberFileError)
    if roles is not None:
        _add_orchestration_seats(roles, skip_ids=seen_ids)
    return entries


def list_specialist_local_seats(
    host: Host,
    excluded: frozenset[str],
    *,
    access: Literal["read", "write"],
    staged: bool = False,
    root: Path | None = None,
    in_use_by_seat: Mapping[str, Collection[tuple[str, str | None, str]]] | None = None,
    randrange: Callable[[int], int] | None = None,
) -> tuple[list[SpecialistSeatOption], list[SpecialistSeatOption]]:
    """Evaluate configured local AGN task seats for specialist execution.

    Returns (usable_options, unavailable_options) in configured order.
    """
    effective_root = data_root() if root is None else root
    defs = _collect_local_specialist_seat_defs(host, access=access, staged=staged)
    usable: list[SpecialistSeatOption] = []
    unavailable: list[SpecialistSeatOption] = []
    for (
        seat_id,
        role,
        description,
        kind,
        seat_access,
        difficulty,
        seat_cfg,
        is_image,
        randomize,
    ) in defs:
        in_use = (in_use_by_seat or {}).get(seat_id, ())
        picked, receipt, skipped = _evaluate_specialist_choices(
            seat_cfg,
            host,
            excluded,
            root=effective_root,
            is_image=is_image,
            randomize=randomize,
            in_use=in_use,
            randrange=randrange,
        )
        if picked is None:
            group_fb = specialist_fallback_seat(seat_id, host)
            if group_fb is not None:
                fallback_name, fallback_seat = group_fb
                fb_picked, _fb_receipt, fb_skipped = _evaluate_specialist_choices(
                    fallback_seat,
                    host,
                    excluded,
                    root=effective_root,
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
        if picked is not None:
            choice, clean_acc = picked
            target = SpecialistTarget(
                provider=clean_acc.provider,
                account=clean_acc.id,
                model=choice.model,
                effort=_normalize_effort(choice.effort),
                seat=seat_id,
                seat_fallback=receipt,
            )
            usable.append(
                SpecialistSeatOption(
                    seat_id=seat_id,
                    role=role,
                    description=description,
                    kind=kind,
                    access=seat_access,
                    difficulty=difficulty,
                    target=target,
                    skipped=tuple(skipped),
                )
            )
        else:
            unavailable.append(
                SpecialistSeatOption(
                    seat_id=seat_id,
                    role=role,
                    description=description,
                    kind=kind,
                    access=seat_access,
                    difficulty=difficulty,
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
    accounts_doc = _read_accounts_doc(effective_root)
    choice = ReviewSeat(provider=provider, model=model, effort=effort or "", account=clean_acc.id)
    matched_clean, clean_reason, _same_host = _match_clean_environment(
        choice, accounts_doc, host, is_image=False, is_t3_main=is_t3_main
    )
    if clean_reason is not None or matched_clean is None:
        return (
            None,
            f"Legacy binding {provider}/{model} (account={clean_acc.id}) for specialist {bot.id!r} "
            f"is unavailable: {clean_reason or 'No clean environment available'}",
        )
    document = read_members()

    def installed(name: str) -> bool:
        return get_adapter(name).is_installed()

    cli_only = is_t3_main or orchestration_enabled(host)
    mode = _member_modes(document, excluded, installed, cli_only=cli_only)["task"]
    active_health = provider_health.active(effective_root)
    full = account_limits.full_accounts([(provider, matched_clean.id)])
    reason = _check_specialist_choice_runtime(
        choice,
        matched_clean,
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
    return (
        SpecialistTarget(
            provider=clean_acc.provider,
            account=clean_acc.id,
            model=model,
            effort=_normalize_effort(effort),
            seat=None,
            seat_fallback=None,
        ),
        None,
    )


def verify_bot_seat_access(
    seat_name: str,
    *,
    host: Host,
    access: Literal["read", "write"] | None = None,
) -> None:
    """Re-verify that an existing seat still permits the requested access (e.g., on resume)."""
    _seat_cfg, is_image, _randomize, seat_access = _lookup_seat_for_bot(seat_name, host)
    _check_seat_access(seat_name.strip(), seat_access, is_image, access)


def specialist_selectable_choices(
    seat_name: str | None,
    host: Host,
    *,
    allow_fallback: bool,
) -> int:
    """How many configured seat choices a specialist start may try on capacity race."""
    if not allow_fallback or not seat_name or not seat_name.strip():
        return 1
    try:
        seat_cfg, _is_image, _randomize, _seat_access = _lookup_seat_for_bot(seat_name, host)
    except (MemberFileError, ValueError):
        return 1
    total = 1 + len(seat_cfg.fallbacks)
    if (group_fb := specialist_fallback_seat(seat_name, host)) is not None:
        total += 1 + len(group_fb[1].fallbacks)
    return total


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

    Checks current seat/legacy config, unique clean env mapping, host same-CLI rules,
    model pool, CLI installation, health cooldown, quota snapshot, and concurrency limits.
    """
    if provider is None or account is None or model is None:
        raise ValueError(
            "When pinning a recommended specialist candidate, provider, account, and model "
            "must all be provided together."
        )
    if provider not in ACCOUNT_PROVIDERS:
        raise ValueError(f"{provider} does not support clean environments for specialists")
    if provider == "antigravity" and sys.platform == "win32":
        raise ValueError("Antigravity clean accounts are unsupported on Windows")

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

    seat_cfg, is_image, _randomize, seat_access = _lookup_seat_for_bot(seat, host)
    _check_seat_access(seat.strip(), seat_access, is_image, access)
    accounts_doc = _read_accounts_doc(root)
    is_t3_main = current_t3_mode(host) == "main"

    candidate_seats: list[ReviewSeat] = [c.alone() for c in [seat_cfg, *seat_cfg.fallbacks]]
    group_fb = specialist_fallback_seat(seat, host)
    if group_fb is not None:
        _, fb_seat = group_fb
        candidate_seats.extend(c.alone() for c in [fb_seat, *fb_seat.fallbacks])

    matched_choice: ReviewSeat | None = None
    matched_clean: Account | None = None
    mismatch_reasons: list[str] = []
    for choice in candidate_seats:
        choice_effort = (choice.effort or "").strip() or None
        if choice.provider != provider or choice.model != model or choice_effort != norm_effort:
            continue
        clean_acc, clean_reason, _same_host = _match_clean_environment(
            choice, accounts_doc, host, is_image=is_image, is_t3_main=is_t3_main
        )
        if clean_reason is not None or clean_acc is None:
            mismatch_reasons.append(clean_reason or "no matching clean environment")
            continue
        if clean_acc.id != account:
            mismatch_reasons.append(f"seat maps to clean account {clean_acc.id!r}, not {account!r}")
            continue
        matched_choice = choice
        matched_clean = clean_acc
        break

    if matched_choice is None or matched_clean is None:
        detail = f" ({'; '.join(mismatch_reasons)})" if mismatch_reasons else ""
        raise ValueError(
            f"Recommended candidate {provider}/{model} (account={account}, effort={norm_effort}) "
            f"is no longer valid for seat {seat!r}{detail}; re-run recommend_seat to get a fresh "
            "selection."
        )

    document = read_members()

    def installed(name: str) -> bool:
        return get_adapter(name).is_installed()

    cli_only = is_t3_main or orchestration_enabled(host)
    mode = _member_modes(document, excluded, installed, cli_only=cli_only)["task"]
    active_health = provider_health.active(root)
    full = account_limits.full_accounts([(matched_clean.provider, matched_clean.id)])
    reason = _check_specialist_choice_runtime(
        matched_choice,
        matched_clean,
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
                randomize=False,
            )
            if picked is None and group_fb is not None:
                fallback_name, fallback_seat = group_fb
                fb_picked, _fb_receipt, fb_skipped = _evaluate_specialist_choices(
                    fallback_seat,
                    host,
                    excluded,
                    root=root,
                    is_image=False,
                    randomize=False,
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
            if picked is not None:
                fb_choice, fb_clean = picked
                return SpecialistTarget(
                    provider=fb_clean.provider,
                    account=fb_clean.id,
                    model=fb_choice.model,
                    effort=_normalize_effort(fb_choice.effort),
                    seat=seat.strip(),
                    seat_fallback=receipt,
                )
            raise ValueError(_format_unavailable_seat(seat, skipped))
        raise ValueError(
            f"Recommended candidate {matched_clean.provider}/{matched_choice.model} "
            f"(account={matched_clean.id}) on seat {seat!r} is currently unavailable: {reason}. "
            "Re-run recommend_seat instead of retrying a stale candidate."
        )
    return SpecialistTarget(
        provider=matched_clean.provider,
        account=matched_clean.id,
        model=matched_choice.model,
        effort=(matched_choice.effort or "").strip() or None,
        seat=seat.strip(),
        seat_fallback=None,
    )


def resolve_bot_execution_target(
    bot: BotConfig,
    *,
    seat: str | None,
    host: Host,
    excluded: frozenset[str],
    root: Path,
    access: Literal["read", "write"] | None = None,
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
            access=access,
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
    if tray_import:
        verify_clean_account(provider, account, root=root, bot_id=bot.id)
        return SpecialistTarget(
            provider=provider,
            account=account,
            model=model,
            effort=_normalize_effort(effort),
            seat=None,
            seat_fallback=None,
        )
    target, reason = evaluate_legacy_binding(bot, host, excluded, root=root)
    if target is None:
        raise ValueError(reason or f"Legacy binding for specialist {bot.id!r} is unavailable.")
    return target
