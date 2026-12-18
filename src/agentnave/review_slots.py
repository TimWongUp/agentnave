"""Review 2.0 slots catalog, `review-slots.json` schema, derivation, and resolution (ADR-0140)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast, get_args

from pydantic import Field

from agentnave.orchestration_roles import (
    ReviewRole,
    ReviewSeat,
    ReviewSlot,
    ReviewSlotSeat,
    StrictModel,
    T3Candidate,
    T3ReviewCandidates,
)

if TYPE_CHECKING:
    from agentnave.t3_seats import T3SeatsFile

REVIEW_SLOTS_FILE = "review-slots.json"
REVIEW_SLOTS: tuple[ReviewSlot, ...] = ("review-main", "review-quick", "review-verify")
REVIEW_SLOT_IDS: frozenset[str] = frozenset(REVIEW_SLOTS)
LEGACY_REVIEW_ROLES: frozenset[str] = frozenset(get_args(ReviewRole.__value__))
RESERVED_REVIEW_IDS: frozenset[str] = REVIEW_SLOT_IDS | LEGACY_REVIEW_ROLES


class ReviewSlotDefinition(StrictModel):
    """Single slot entry from packaged `review_seats.json`."""

    id: ReviewSlot
    name_zh: str
    name_en: str
    hint_zh: str
    hint_en: str
    fallback_slot: ReviewSlot | None
    unset_zh: str
    unset_en: str


class ReviewSeatsCatalog(StrictModel):
    """Cross-client single source of truth loaded from `review_seats.json`."""

    slots: tuple[ReviewSlotDefinition, ...]
    legacy_roles: dict[ReviewRole, ReviewSlot]
    legacy_verify_priority: tuple[ReviewRole, ...]


@cache
def review_seats_catalog() -> ReviewSeatsCatalog:
    """Load and validate the packaged `review_seats.json` catalog."""
    return ReviewSeatsCatalog.model_validate_json(
        Path(__file__).with_name("review_seats.json").read_bytes()
    )


def review_slot_definition(slot: ReviewSlot) -> ReviewSlotDefinition:
    """Return metadata for a canonical review slot."""
    for entry in review_seats_catalog().slots:
        if entry.id == slot:
            return entry
    raise ValueError(f"Unknown review slot: {slot!r}")


class ReviewSlotsFile(StrictModel):
    """Strict schema of `data_root()/review-slots.json` (ADR-0140)."""

    version: int = Field(ge=1, le=1)
    local: dict[ReviewSlot, ReviewSlotSeat] = Field(
        default_factory=dict[ReviewSlot, ReviewSlotSeat]
    )
    t3: dict[ReviewSlot, T3ReviewCandidates] = Field(
        default_factory=dict[ReviewSlot, T3ReviewCandidates]
    )


def read_review_slots() -> ReviewSlotsFile | None:
    """Read and validate `review-slots.json`; returns None when missing."""
    from agentnave.members import (
        MemberFileError,
        _read_app_file,  # pyright: ignore[reportPrivateUsage]
    )

    return _read_app_file(REVIEW_SLOTS_FILE, ReviewSlotsFile, MemberFileError)


def is_review_slot(name: str | None) -> bool:
    """Whether `name` is one of the three canonical Review 2.0 slots."""
    return (name or "").strip() in REVIEW_SLOT_IDS


def is_legacy_review_role(name: str | None) -> bool:
    """Whether `name` is one of the 9 deprecated Review 1.0 role names."""
    return (name or "").strip() in LEGACY_REVIEW_ROLES


def resolve_review_slot_name(name: str | None) -> tuple[ReviewSlot, ReviewRole | None] | None:
    """Resolve a review slot or legacy role name to `(canonical_slot, legacy_alias_or_none)`."""
    stripped = (name or "").strip()
    if not stripped:
        return None
    if stripped in REVIEW_SLOT_IDS:
        return cast(ReviewSlot, stripped), None
    if stripped in LEGACY_REVIEW_ROLES:
        legacy = cast(ReviewRole, stripped)
        return review_seats_catalog().legacy_roles[legacy], legacy
    return None


@dataclass(frozen=True)
class LocalSlotConfig:
    """Resolved local review slot configuration including provenance and inheritance."""

    slot: ReviewSlot
    seat: ReviewSeat | None
    source: Literal["review-slots.json", "review.json", "not_configured"]
    inherited_from: ReviewSlot | None = None
    derived_from: ReviewRole | None = None


@dataclass(frozen=True)
class T3SlotConfig:
    """Resolved T3 review slot candidates including provenance and inheritance."""

    slot: ReviewSlot
    candidates: tuple[T3Candidate, ...]
    source: Literal["review-slots.json", "t3-seats.json", "not_configured"]
    inherited_from: ReviewSlot | None = None
    derived_from: ReviewRole | None = None


def _derive_verify_entry[T](legacy: Mapping[ReviewRole, T]) -> tuple[ReviewRole, T] | None:
    for role in review_seats_catalog().legacy_verify_priority:
        value = legacy.get(role)
        if value:
            return role, value
    return None


def _derive_local_raw(
    seats: Mapping[ReviewRole, ReviewSeat],
) -> dict[ReviewSlot, tuple[ReviewSeat, ReviewRole]]:
    raw: dict[ReviewSlot, tuple[ReviewSeat, ReviewRole]] = {}
    if "correctness-reviewer" in seats:
        raw["review-main"] = (seats["correctness-reviewer"], "correctness-reviewer")
    if "correctness-reviewer-easy" in seats:
        raw["review-quick"] = (seats["correctness-reviewer-easy"], "correctness-reviewer-easy")
    if verify := _derive_verify_entry(seats):
        role, seat = verify
        raw["review-verify"] = (seat, role)
    return raw


def _derive_t3_raw(
    review: Mapping[ReviewRole, T3ReviewCandidates],
) -> dict[ReviewSlot, tuple[tuple[T3Candidate, ...], ReviewRole]]:
    raw: dict[ReviewSlot, tuple[tuple[T3Candidate, ...], ReviewRole]] = {}
    if main := review.get("correctness-reviewer"):
        raw["review-main"] = (tuple(main), "correctness-reviewer")
    if quick := review.get("correctness-reviewer-easy"):
        raw["review-quick"] = (tuple(quick), "correctness-reviewer-easy")
    if verify := _derive_verify_entry(review):
        role, candidates = verify
        raw["review-verify"] = (tuple(candidates), role)
    return raw


def resolve_local_slots() -> dict[ReviewSlot, LocalSlotConfig]:
    """Resolve the three local review slots from `review-slots.json` or `review.json`."""
    from agentnave.members import (
        MemberFileError,
        ReviewFile,
        _read_app_file,  # pyright: ignore[reportPrivateUsage]
    )

    slots_doc = read_review_slots()
    source: Literal["review-slots.json", "review.json", "not_configured"]
    if slots_doc is not None:
        raw: dict[ReviewSlot, tuple[ReviewSeat, ReviewRole | None]] = {
            slot: (seat, None) for slot, seat in slots_doc.local.items()
        }
        source = "review-slots.json"
    else:
        legacy_doc = _read_app_file("review.json", ReviewFile, MemberFileError)
        if legacy_doc is not None:
            raw = {
                slot: (seat, role)
                for slot, (seat, role) in _derive_local_raw(legacy_doc.seats).items()
            }
            source = "review.json"
        else:
            raw = {}
            source = "not_configured"

    resolved: dict[ReviewSlot, LocalSlotConfig] = {}
    for slot in REVIEW_SLOTS:
        if slot in raw:
            seat, derived = raw[slot]
            resolved[slot] = LocalSlotConfig(
                slot=slot, seat=seat, source=source, inherited_from=None, derived_from=derived
            )
            continue
        fallback = review_slot_definition(slot).fallback_slot
        if fallback is not None and fallback in raw:
            seat, derived = raw[fallback]
            resolved[slot] = LocalSlotConfig(
                slot=slot,
                seat=seat,
                source=source,
                inherited_from=fallback,
                derived_from=derived,
            )
        else:
            resolved[slot] = LocalSlotConfig(
                slot=slot,
                seat=None,
                source="not_configured",
                inherited_from=fallback,
                derived_from=None,
            )
    return resolved


def resolve_t3_slots(t3_doc: T3SeatsFile | None) -> dict[ReviewSlot, T3SlotConfig]:
    """Resolve the three T3 review slots from `review-slots.json` or `t3-seats.json`."""
    slots_doc = read_review_slots()
    source: Literal["review-slots.json", "t3-seats.json", "not_configured"]
    if slots_doc is not None:
        raw: dict[ReviewSlot, tuple[tuple[T3Candidate, ...], ReviewRole | None]] = {
            slot: (tuple(cands), None) for slot, cands in slots_doc.t3.items() if cands
        }
        source = "review-slots.json"
    elif t3_doc is not None and t3_doc.review:
        raw = {slot: (cands, role) for slot, (cands, role) in _derive_t3_raw(t3_doc.review).items()}
        source = "t3-seats.json"
    else:
        raw = {}
        source = "not_configured"

    resolved: dict[ReviewSlot, T3SlotConfig] = {}
    for slot in REVIEW_SLOTS:
        if slot in raw:
            candidates, derived = raw[slot]
            resolved[slot] = T3SlotConfig(
                slot=slot,
                candidates=candidates,
                source=source,
                inherited_from=None,
                derived_from=derived,
            )
            continue
        fallback = review_slot_definition(slot).fallback_slot
        if fallback is not None and fallback in raw:
            candidates, derived = raw[fallback]
            resolved[slot] = T3SlotConfig(
                slot=slot,
                candidates=candidates,
                source=source,
                inherited_from=fallback,
                derived_from=derived,
            )
        else:
            resolved[slot] = T3SlotConfig(
                slot=slot,
                candidates=(),
                source="not_configured",
                inherited_from=fallback,
                derived_from=None,
            )
    return resolved


def has_t3_review_slot_candidates(legacy_review: Mapping[ReviewRole, T3ReviewCandidates]) -> bool:
    """Whether active T3 review slots have at least one configured candidate."""
    slots_doc = read_review_slots()
    if slots_doc is not None:
        return any(bool(cands) for cands in slots_doc.t3.values())
    return bool(_derive_t3_raw(legacy_review))


def inheritance_note(
    slot: ReviewSlot, inherited_from: ReviewSlot | None, *, t3: bool = False
) -> str | None:
    """Human/agent-readable note when `review-quick` or `review-verify` inherits `review-main`."""
    if inherited_from is None:
        return None
    if slot == "review-verify":
        if t3:
            return (
                f"{slot} is not configured and explicitly inherited {inherited_from}; "
                "start a fresh independent thread (do not reuse the review-main thread)."
            )
        return (
            f"{slot} seat (inherited from {inherited_from}: {slot} is not configured; "
            "start a fresh independent thread)"
        )
    if t3:
        return f"{slot} is not configured and explicitly inherited {inherited_from}."
    return f"{slot} seat (inherited from {inherited_from}: {slot} is not configured)"


def legacy_alias_default(legacy_role: ReviewRole, slot: ReviewSlot) -> str:
    """`defaults_applied` marker for a deprecated Review 1.0 role alias."""
    return f"seat (legacy alias {legacy_role!r} -> {slot!r})"


def legacy_alias_warning(legacy_role: ReviewRole, slot: ReviewSlot) -> str:
    """Warning message telling the caller to migrate from a legacy review role to a Review 2.0 slot."""
    return (
        f"Deprecated review role {legacy_role!r} mapped to {slot!r}; "
        f"update your agentnave-review Skill and pass seat={slot!r} directly."
    )


def not_configured_message(slot: ReviewSlot, *, t3: bool = False) -> str:
    """Distinct `not_configured` error message so callers can fall back to Skill model choice."""
    fallback = review_slot_definition(slot).fallback_slot
    fallback_note = f" (nor its fallback {fallback!r})" if fallback is not None else ""
    files = "review-slots.json or t3-seats.json" if t3 else "review-slots.json or review.json"
    hint = (
        "allow Skill-based model selection or configure it in the App"
        if t3
        else "configure it in the App or pass provider and model explicitly per agentnave-review"
    )
    return f"not_configured: {slot} seat is not configured{fallback_note} in {files}; {hint}."
