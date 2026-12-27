"""Read the shared seat catalog and independent decision target (ADR-0155)."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import cast

from agentnave import provider_health
from agentnave.host import Host
from agentnave.members import (
    MemberFile,
    MemberFileError,
    ModeStatus,
    _read_app_file,  # pyright: ignore[reportPrivateUsage]
    _repair,  # pyright: ignore[reportPrivateUsage]
    _review_status,  # pyright: ignore[reportPrivateUsage]
    data_root,
    orchestration_enabled,
)
from agentnave.orchestration_roles import (
    CUSTOM_KIND,
    IMAGE_KIND,
    CustomSeat,
    CustomSeatStatus,
    DecisionModelFile,
    Difficulty,
    OrchestrationStatus,
    ReviewSeatStatus,
    SeatsFile,
    role_catalog,
)
from agentnave.read_snapshot import read_utf8, shared
from agentnave.review_slots import RESERVED_REVIEW_IDS


class SeatsFileError(MemberFileError):
    """seats.json cannot be read or validated."""


class DecisionModelFileError(MemberFileError):
    """decision-model.json cannot be read or validated."""


_LEGACY_DECISION_FIELDS = ("decision_provider", "decision_model", "decision_base_url")


def read_decision_model() -> DecisionModelFile | None:
    """decision-model.json; None when it is missing and nothing older names a decision model."""
    document = _read_app_file("decision-model.json", DecisionModelFile, DecisionModelFileError)
    if document is None and _legacy_names_decision_model():
        raise DecisionModelFileError(
            "decision-model.json is missing while the older decision-seats.json still names a "
            "decision model or cannot be read; the default source is not used in its place. "
            "Save the decision model in Settings → Orchestration & seats → Decision model, "
            f"or create {data_root() / 'decision-model.json'}."
        )
    return document


def _legacy_names_decision_model() -> bool:
    """Whether an older decision-seats.json names a decision model, or cannot be read to tell.
    Falling back to the default source then would send work to a service the user never chose."""
    try:
        old: object = json.loads(shared(data_root() / "decision-seats.json", read_utf8))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    if not isinstance(old, dict):
        return False
    fields = cast(dict[str, object], old)
    return any(fields.get(field) is not None for field in _LEGACY_DECISION_FIELDS)


def read_seats() -> SeatsFile:
    document = _read_app_file("seats.json", SeatsFile, SeatsFileError)
    for seat in document.seats if document is not None else ():
        if seat.id in RESERVED_REVIEW_IDS:
            raise SeatsFileError(
                f"Invalid seats.json: seat id {seat.id!r} is reserved for a review slot or role. "
                + _repair("seats.json")
            )
    return document or SeatsFile(version=1)


def safe_seats() -> SeatsFile:
    """Keep tool discovery available on errors, without enabling any external selection."""
    try:
        return read_seats()
    except SeatsFileError:
        return SeatsFile(version=1, enabled_roles=[])


def task_seats(host: Host) -> dict[str, CustomSeat] | None:
    return read_seats().visible(host) if orchestration_enabled(host) else None


def custom_seat(name: str, host: Host) -> CustomSeat | None:
    return safe_seats().visible(host).get(name) if name and orchestration_enabled(host) else None


def catalog_status(
    catalog: SeatsFile,
    task_mode: ModeStatus,
    excluded: frozenset[str],
    host: Host,
    installed: Callable[[str], bool],
    document: MemberFile | None,
    active_health: dict[provider_health.Key, provider_health.Health],
    *,
    full: Mapping[tuple[str, str | None], int] | None = None,
    allow_native_subagent: bool = True,
) -> OrchestrationStatus:
    custom = catalog.visible(host)
    statuses = _review_status(
        {seat.id: seat.review_seat() for seat in custom.values()},
        task_mode,
        excluded,
        host,
        installed,
        document,
        active_health,
        image_roles=frozenset(seat.id for seat in custom.values() if seat.kind == IMAGE_KIND),
        full=full,
        allow_native_subagent=allow_native_subagent,
    )
    cards = {
        seat.id: CustomSeatStatus(
            **{name: getattr(statuses[seat.id], name) for name in ReviewSeatStatus.model_fields},
            id=seat.id,
            kind=seat.kind,
            role=seat.role,
            description=seat.description,
            access=seat.access,
            difficulty=seat.difficulty,
        )
        for seat in custom.values()
    }
    scopes = {
        role.group: role.scope_zh for role in role_catalog() if role.group in catalog.enabled_roles
    }
    groups: dict[str, dict[Difficulty, CustomSeatStatus]] = {name: {} for name in scopes}
    for card in cards.values():
        if card.kind in groups and card.difficulty is not None:
            groups[card.kind][card.difficulty] = card
    return OrchestrationStatus(
        enabled=True,
        picker=catalog.picker,
        random_candidates=catalog.random_candidates,
        scopes=scopes,
        custom_seats={k: v for k, v in cards.items() if v.kind == CUSTOM_KIND},
        image_generation={k: v for k, v in cards.items() if v.kind == IMAGE_KIND},
        **groups,
    )
