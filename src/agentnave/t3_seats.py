"""App-owned T3 Code seat catalog (`t3-seats.json`, ADR-0121).

Separate from `seats.json` and `review.json`: T3 orchestration follows the host's
orchestration preset (split/parallel, custom) for the bosses the App selected in
`bosses`, and applies to T3 Code main and child connections alike for byte-identical MCP
discovery (delegated calls have separate limits, ADR-0161), never affecting non-T3
connections. A selected boss whose preset is off dispatches like split inside T3 only; meetings
has no T3 mode.
"""

from __future__ import annotations

from typing import Literal, get_args

from pydantic import Field, field_validator, model_validator

from agentnave.host import Host
from agentnave.members import (
    MemberFileError,
    ReviewRole,
    _read_app_file,  # pyright: ignore[reportPrivateUsage]
)
from agentnave.orchestration_roles import (
    FORBIDDEN_T3_OPTION_IDS as FORBIDDEN_T3_OPTION_IDS,
)
from agentnave.orchestration_roles import (
    IMAGE_KIND,
    OrchestrationFile,
    SeatMetadata,
    StrictModel,
    reject_weights,
    role_catalog,
    validate_seat_cards,
)
from agentnave.orchestration_roles import (
    T3Candidate as T3Candidate,
)
from agentnave.orchestration_roles import (
    T3Option as T3Option,
)
from agentnave.orchestration_roles import (
    T3ReviewCandidates as T3ReviewCandidates,
)
from agentnave.review_slots import (
    RESERVED_REVIEW_IDS,
    has_t3_review_slot_candidates,
)
from agentnave.t3 import current_t3_mode

T3_SEATS_FILE = "t3-seats.json"
type T3OrchestrationMode = Literal["split", "custom"]
# The CLIs T3 orchestration can be on for: supported by both T3 Code and AgentNave and recognised
# inside T3 (claudeAgent, codex, antigravity, acpRegistry's CodeBuddy, pi); mirrored by `T3_BOSSES`
# in apps/tray/src/rules.rs. Grok was listed before; a saved choice may still name it and it is
# ignored (ADR-0121).
type T3Boss = Literal["claude", "codex", "antigravity", "codebuddy", "pi"]
type LegacyT3Boss = Literal["grok"]
T3_BOSS_IDS: frozenset[str] = frozenset(get_args(T3Boss.__value__))

REVIEW_ROLES: frozenset[str] = frozenset(get_args(ReviewRole.__value__))


class T3SeatsFileError(MemberFileError):
    """t3-seats.json cannot be read or validated."""


class T3Seat(SeatMetadata):
    """One T3 task seat; 0 candidates means saved without models yet and excluded from selection."""

    candidates: list[T3Candidate] = Field(default_factory=list[T3Candidate], max_length=4)

    @model_validator(mode="after")
    def image_keeps_order(self) -> T3Seat:
        if self.kind == IMAGE_KIND:
            reject_weights((c.weight for c in self.candidates), "an image seat")
        return self


class T3SeatsFile(StrictModel):
    """Strict schema of data_root()/t3-seats.json (ADR-0121)."""

    version: int = Field(ge=1, le=1)
    enabled: bool = False
    # Accepted only for older tray files. The shared catalog controls randomization.
    random_candidates: object = Field(default=None, exclude=True)
    # None: follow the orchestration page (every supported CLI with any row that is not off).
    bosses: list[T3Boss | LegacyT3Boss] | None = None
    seats: list[T3Seat] = Field(default_factory=list[T3Seat], max_length=255)
    review: dict[ReviewRole, T3ReviewCandidates] = {}

    @field_validator("bosses")
    @classmethod
    def unique_bosses(
        cls, bosses: list[T3Boss | LegacyT3Boss] | None
    ) -> list[T3Boss | LegacyT3Boss] | None:
        if bosses is not None and len(set(bosses)) != len(bosses):
            raise ValueError("bosses must be unique")
        return bosses

    @field_validator("seats")
    @classmethod
    def valid_seats(cls, seats: list[T3Seat]) -> list[T3Seat]:
        validate_seat_cards(seats)
        for seat in seats:
            if seat.id in RESERVED_REVIEW_IDS:
                raise ValueError(f"seat id {seat.id!r} is reserved for a review slot or role")
        return seats

    def has_candidates(self) -> bool:
        return any(seat.candidates for seat in self.seats) or has_t3_review_slot_candidates(
            self.review
        )

    def is_active(self) -> bool:
        return self.enabled and self.has_candidates()

    def selects(self, boss: str | None, followed: frozenset[str]) -> bool:
        """Whether T3 orchestration is on for this CLI; `followed` are the CLIs with a row not off."""
        if boss not in T3_BOSS_IDS:
            return False
        if self.bosses is not None:
            return boss in self.bosses
        return boss in followed


def _row_cli(key: str) -> str:
    """The CLI of an orchestration row key: `claude`, `claude@a1`, `claude-desktop`, `codex@dir`.
    Mirrors `providers::boss_of` in apps/tray/src/providers.rs."""
    cli = key.split("@", 1)[0]
    return "claude" if cli == "claude-desktop" else cli


def _orchestration_rows(roles: OrchestrationFile | None) -> dict[str, str]:
    if roles is None:
        return {}
    if roles.effective_apps is not None:
        return dict(roles.effective_apps)
    return {**dict.fromkeys(T3_BOSS_IDS, roles.preset), **roles.apps}


def _followed_clis(roles: OrchestrationFile | None) -> frozenset[str]:
    """The supported CLIs with any row not off, as the App derives them while `bosses` is unsaved."""
    return frozenset(
        _row_cli(key) for key, mode in _orchestration_rows(roles).items() if mode != "off"
    )


def _orchestration_state(host: Host) -> tuple[str | None, frozenset[str]]:
    """The host's mode outside T3 (a missing orchestration.json reads as off, unreadable None) and
    the CLIs that follow the orchestration page."""
    try:
        roles = _read_app_file("orchestration.json", OrchestrationFile, MemberFileError)
    except MemberFileError:
        return None, frozenset()
    return ("off" if roles is None else roles.mode(host)), _followed_clis(roles)


def _preset_mode(general: str | None) -> T3OrchestrationMode | None:
    """The T3 mode a preset has by itself ('parallel' -> 'split'); off and meetings have none."""
    if general in ("split", "parallel"):
        return "split"
    if general == "custom":
        return general
    return None


def _t3_mode(host: Host, document: T3SeatsFile) -> T3OrchestrationMode | None:
    general, followed = _orchestration_state(host)
    if not document.selects(host.name, followed):
        return None
    # A selected boss that is off outside T3 dispatches like split inside it.
    return "split" if general == "off" else _preset_mode(general)


def t3_host_mode(host: Host) -> T3OrchestrationMode | None:
    """The T3 mode this host would run in, or None. A broken file reads as the preset's own mode so
    effective_t3_seats can report it on a boss that has one."""
    try:
        document = read_t3_seats()
    except T3SeatsFileError:
        return _preset_mode(_orchestration_state(host)[0])
    return None if document is None else _t3_mode(host, document)


def t3_seat_name(seat: T3Seat) -> str:
    """Canonical seat name exposed to bosses: `<seat_prefix>-<difficulty>` for standard roles, else `seat.id`."""
    if seat.difficulty is not None:
        role = next((entry for entry in role_catalog() if entry.group == seat.kind), None)
        if role is not None:
            return f"{role.seat_prefix}-{seat.difficulty}"
    return seat.id


def read_t3_seats() -> T3SeatsFile | None:
    """Read and validate t3-seats.json afresh; returns None when missing."""
    return _read_app_file(T3_SEATS_FILE, T3SeatsFile, T3SeatsFileError)


def effective_t3_seats(host: Host) -> T3SeatsFile | None:
    """Return the active T3 catalog for a T3 connection (main or child) the App selected, else None.

    Both main and child threads resolve the same catalog so MCP discovery stays byte-identical
    across shared host caches. Child dispatch is checked separately at call time. Non-T3
    connections and meetings/unreadable modes never touch t3-seats.json here. A
    broken file on a split/custom T3 connection raises T3SeatsFileError; for an off boss
    it reads as not selected.
    """
    if current_t3_mode(host) not in ("main", "child"):
        return None
    general = _orchestration_state(host)[0]
    if general != "off" and _preset_mode(general) is None:
        return None
    try:
        document = read_t3_seats()
    except T3SeatsFileError:
        if general == "off":
            return None
        raise
    if document is None or _t3_mode(host, document) is None:
        return None
    try:
        if not document.is_active():
            return None
    except MemberFileError as exc:
        raise T3SeatsFileError(str(exc)) from exc
    return document


def _delegated_mode(document: T3SeatsFile) -> T3OrchestrationMode | None:
    """Only a selected main CLI can enable delegated calls. Its exact identity isn't known."""
    roles = _read_app_file("orchestration.json", OrchestrationFile, MemberFileError)
    followed = _followed_clis(roles)
    rows = _orchestration_rows(roles)
    modes: set[str] = set()
    for boss in T3_BOSS_IDS:
        if document.selects(boss, followed):
            # A selected CLI without a local row is off outside T3 and split inside it.
            modes.update({mode for key, mode in rows.items() if _row_cli(key) == boss} or {"off"})
    modes.discard("meetings")
    if not modes:
        return None
    # The catalog is shared. Report custom only when all possible parents use it.
    return "custom" if modes == {"custom"} else "split"


type _T3State = tuple[T3SeatsFile | None, T3OrchestrationMode | None, T3SeatsFileError | None]


def t3_state_for_host(host: Host) -> _T3State:
    """Host-specific discovery stays identical for main and child threads."""
    if current_t3_mode(host) not in ("main", "child"):
        return None, None, None
    mode = t3_host_mode(host)
    if mode is None:
        return None, None, None
    try:
        doc = effective_t3_seats(host)
    except T3SeatsFileError as exc:
        return None, mode, exc
    return (doc, mode, None) if doc is not None else (None, None, None)


def t3_call_state(host: Host) -> _T3State:
    """Use the machine's enabled catalog for delegated calls across CLI boundaries."""
    doc, mode, error = t3_state_for_host(host)
    if doc is not None or error is not None or current_t3_mode(host) != "child":
        return doc, mode, error
    try:
        doc = read_t3_seats()
        if doc and doc.is_active() and (mode := _delegated_mode(doc)):
            return doc, mode, None
    except MemberFileError as exc:
        return None, None, T3SeatsFileError(str(exc))
    return None, None, None


def t3_active_mode(host: Host) -> T3OrchestrationMode | None:
    """Mode for MCP discovery. A broken catalog is inactive."""
    doc, mode, _ = t3_state_for_host(host)
    return mode if doc is not None else None


def t3_orchestration_active(host: Host) -> bool:
    """Whether T3 orchestration is active on this connection; broken files read as inactive here."""
    return t3_call_state(host)[0] is not None
