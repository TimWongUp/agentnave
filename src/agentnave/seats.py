"""Read the shared seat catalog and independent decision target (ADR-0155)."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from agentnave import provider_health
from agentnave.host import Host
from agentnave.members import (
    MemberFile,
    MemberFileError,
    ModeStatus,
    _read_app_file,  # pyright: ignore[reportPrivateUsage]
    _repair,  # pyright: ignore[reportPrivateUsage]
    _review_status,  # pyright: ignore[reportPrivateUsage]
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
from agentnave.review_slots import RESERVED_REVIEW_IDS


class SeatsFileError(MemberFileError):
    """seats.json cannot be read or validated."""


class DecisionModelFileError(MemberFileError):
    """decision-model.json cannot be read or validated."""


def read_decision_model() -> DecisionModelFile | None:
    return _read_app_file("decision-model.json", DecisionModelFile, DecisionModelFileError)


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
        scopes=scopes,
        custom_seats={k: v for k, v in cards.items() if v.kind == CUSTOM_KIND},
        image_generation=cards.get("image-generator"),
        **groups,
    )
