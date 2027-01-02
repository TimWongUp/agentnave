"""Typed task seats and the shared, product-owned role catalog.

Literal aliases describe the wire contract for static consumers; catalog metadata supplies
runtime grouping, visibility and access. Contract tests check the aliases against the catalog.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    TypeAdapter,
    field_validator,
    model_serializer,
    model_validator,
)

from agentnave.accounts import check_choice
from agentnave.acp_profiles import validate_profile_id
from agentnave.decision_sources import (
    BASE_URL_PROVIDERS,
    DECISION_DEFAULT_MODELS,
    DEFAULT_DECISION_PROVIDER,
    FIXED_DECISION_MODELS,
    DecisionProvider,
    RetiredDecisionProvider,
    is_retired_decision_provider,
    validate_decision_base_url,
)
from agentnave.host import Host
from agentnave.models import ACCOUNT_ID, ProviderOption

type ProviderName = Literal[
    "acp",
    "antigravity",
    "claude",
    "codebuddy",
    "codex",
    "deepseek",
    "grok",
    "opencode",
    "pi",
    "zcode",
]
# A fixed group's medium seat is optional; only a bound one is published.
type Difficulty = Literal["easy", "medium", "hard"]
type CustomSeatDifficulty = Difficulty
type OrchestrationPreset = Literal["off", "meetings", "split", "parallel", "decision", "custom"]
type OrchestrationGroup = Literal["explorer", "worker"]
type OrchestrationRole = Literal[
    "explorer-easy",
    "explorer-medium",
    "explorer-hard",
    "worker-easy",
    "worker-medium",
    "worker-hard",
    "image-generator",
]
type ReviewSlot = Literal["review-main", "review-quick", "review-verify"]
type ReviewRole = Literal[
    "correctness-reviewer",
    "correctness-reviewer-easy",
    "architecture-reviewer",
    "security-reviewer",
    "performance-reviewer",
    "test-reliability-reviewer",
    "simplicity-reviewer",
    "specialist-reviewer",
    "adversarial-verifier",
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class ReviewSettingsStatus(StrictModel):
    """The effective review switches (ADR-0172), as every seat catalog reports them."""

    auto_depth: bool | None = None
    prefer_different_family: bool | None = None
    error: str | None = None


class CatalogRole(StrictModel):
    group: OrchestrationGroup
    seat_prefix: str
    name_zh: str
    name_en: str
    scope_zh: str
    scope_en: str
    access_en: str
    access: Literal["read", "write"]
    legacy_enabled: bool


@cache
def role_catalog() -> tuple[CatalogRole, ...]:
    """Load the same packaged catalog that the App and rule generator use."""
    return TypeAdapter(tuple[CatalogRole, ...]).validate_json(
        Path(__file__).with_name("orchestration_roles.json").read_bytes()
    )


@cache
def legacy_groups() -> frozenset[str]:
    """The specialty groups older versions saved as seat kinds; they are custom card presets now."""
    presets = TypeAdapter(tuple[dict[str, str], ...]).validate_json(
        Path(__file__).with_name("seat_presets.json").read_bytes()
    )
    return frozenset(preset["group"] for preset in presets if "group" in preset)


def seat_role(name: str) -> CatalogRole | None:
    prefix, separator, difficulty = name.rpartition("-")
    if not separator or difficulty not in ("easy", "medium", "hard"):
        return None
    return next((role for role in role_catalog() if role.seat_prefix == prefix), None)


# A candidate's share of a random draw (ADR-0093): 1–10, and 1 is left out of the file so a table
# nobody weighted saves as before.
MAX_WEIGHT = 10


def weight_field() -> int:
    return Field(default=1, ge=1, le=MAX_WEIGHT, exclude_if=lambda v: v == 1)


def reject_weights(weights: Iterable[int], what: str) -> None:
    """Only task seats draw by weight; an image seat or a review slot keeps its order."""
    if any(weight != 1 for weight in weights):
        raise ValueError(f"{what} takes no candidate weight; only task seats draw by weight")


class SeatChoice(StrictModel):
    provider: ProviderName
    model: str = Field(pattern=r"\S")
    effort: str = ""
    # Runs the model in the CLI's fast mode, which costs more; saved only when on (ADR-0171).
    fast: bool = Field(default=False, exclude_if=lambda v: not v)
    # A registered account of the CLI; None is the default account. Whether it is registered is
    # known only at dispatch, so a file naming a missing one stays valid.
    account: str | None = Field(default=None, pattern=ACCOUNT_ID, exclude_if=lambda v: v is None)
    acp_profile: str | None = Field(default=None, exclude_if=lambda v: v is None)
    weight: int = weight_field()

    @model_validator(mode="after")
    def account_provider(self) -> SeatChoice:
        check_choice(self.provider, self.account)
        if self.acp_profile is not None:
            if self.provider != "acp":
                raise ValueError("acp_profile is only allowed when provider is 'acp'")
            validate_profile_id(self.acp_profile)
        return self

    def alone(self) -> ReviewSeat:
        """This choice as a seat of its own, without fallbacks; every field it has comes along."""
        return ReviewSeat(**{name: getattr(self, name) for name in SeatChoice.model_fields})

    def key(self) -> tuple[str, str | None, str]:
        """What makes a choice the same one: CLI, account and model; never its weight."""
        return self.provider, self.account, self.model


class ReviewSeat(SeatChoice):
    """The CLI and conversational model the user picked in the App for one seat."""

    fallbacks: list[SeatChoice] = Field(
        default_factory=list[SeatChoice], max_length=3, exclude_if=lambda value: not value
    )

    def weights(self) -> list[int]:
        return [choice.weight for choice in [self, *self.fallbacks]]

    @model_validator(mode="after")
    def unique_choices(self) -> ReviewSeat:
        choices = [
            (choice.provider, choice.account, choice.model, choice.acp_profile)
            for choice in [self, *self.fallbacks]
        ]
        if len(choices) != len(set(choices)):
            raise ValueError(
                "seat choices must have unique provider, account and model combinations"
            )
        return self


_CUSTOM_ROLE_MAX_LENGTH = 40
_CUSTOM_DESCRIPTION_MAX_LENGTH = 200
# start_agent's seat value that asks the decision model to choose a seat of the catalog.
AUTO_SEAT = "auto"
# The kind of a seat the user named a specialty for; any other kind is a group of the role catalog.
CUSTOM_KIND = "custom"
# The kind of an image generation seat: write access, no difficulty, one card per seat.
IMAGE_KIND = "image"
# The first image card's id, kept so older rules, resumed tasks and dream settings still find it;
# image cards added later take random ids like custom cards (ADR-0155 §3).
IMAGE_SEAT_ID = "image-generator"


# What seats.json text may not hold, by code point, listed one by one so that the App
# (decision_seats.rs) checks the very same table and no Unicode category table decides: control
# characters, white space but the ordinary space, invisible format characters, private use and
# surrogates.
_REFUSED_CODES = (
    (0x0000, 0x001F), (0x007F, 0x009F), (0x00A0, 0x00A0), (0x00AD, 0x00AD), (0x061C, 0x061C),
    (0x1680, 0x1680), (0x180E, 0x180E), (0x2000, 0x200F), (0x2028, 0x202F), (0x205F, 0x205F),
    (0x2060, 0x2064), (0x2066, 0x206F), (0x3000, 0x3000), (0xD800, 0xDFFF), (0xE000, 0xF8FF),
    (0xFEFF, 0xFEFF), (0xFFF9, 0xFFFB), (0xF0000, 0xFFFFD), (0x100000, 0x10FFFD),
)  # fmt: skip
# The white space trimmed from both ends first; inside the text only the ordinary space is kept.
_TRIMMED_CODES = (
    (0x09, 0x0D), (0x20, 0x20), (0x85, 0x85), (0xA0, 0xA0), (0x1680, 0x1680), (0x2000, 0x200A),
    (0x2028, 0x2029), (0x202F, 0x202F), (0x205F, 0x205F), (0x3000, 0x3000),
)  # fmt: skip
_TRIMMED = "".join(chr(code) for low, high in _TRIMMED_CODES for code in range(low, high + 1))


def _printable_text(text: str, limit: int, what: str) -> str:
    cleaned = text.strip(_TRIMMED)
    if (
        not cleaned
        or len(cleaned) > limit
        or any(low <= ord(char) <= high for char in cleaned for low, high in _REFUSED_CODES)
    ):
        raise ValueError(
            f"{what} must contain 1–{limit} printable characters and no newlines or "
            "control characters"
        )
    return cleaned


class SeatMetadata(StrictModel):
    """Shared seat identity and classification metadata for custom and T3 task seats."""

    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
    kind: str
    role: str
    description: str
    access: Literal["read", "write"] = "read"  # Omitted hints must not grant write access.
    # Image seats have none; every other kind has one.
    difficulty: CustomSeatDifficulty | None = None

    @field_validator("kind")
    @classmethod
    def known_kind(cls, kind: str) -> str:
        if kind in legacy_groups():
            raise ValueError(
                f"kind {kind!r} is an older specialty group: opening the new AgentNave App once "
                f"turns these seats into custom seats; without the App, change their kind to "
                f"{CUSTOM_KIND!r}"
            )
        if kind not in (CUSTOM_KIND, IMAGE_KIND, *(role.group for role in role_catalog())):
            raise ValueError(
                f"kind must be {CUSTOM_KIND!r}, {IMAGE_KIND!r} or a group of the role catalog"
            )
        return kind

    @field_validator("role")
    @classmethod
    def desk_role(cls, role: str) -> str:
        # The same limits as the desk role label of a task.
        return _printable_text(role, _CUSTOM_ROLE_MAX_LENGTH, "role")

    @field_validator("description")
    @classmethod
    def specialty_description(cls, description: str) -> str:
        return _printable_text(description, _CUSTOM_DESCRIPTION_MAX_LENGTH, "description")

    @model_validator(mode="after")
    def validate_seat_metadata(self) -> SeatMetadata:
        if self.kind != CUSTOM_KIND and "access" not in self.model_fields_set:
            raise ValueError("a general or image seat needs access")
        group = next((role for role in role_catalog() if role.group == self.kind), None)
        if group is not None and group.access != self.access:
            raise ValueError(f"a {self.kind} seat is {group.access}-only by its group")
        if self.kind == IMAGE_KIND:
            if self.access != "write" or self.difficulty is not None:
                raise ValueError("an image seat is write access and has no difficulty")
        elif self.difficulty is None:
            raise ValueError(f"a {self.kind} seat needs a difficulty")
        return self


def validate_seat_cards(seats: Sequence[SeatMetadata]) -> None:
    """Validate unique seat IDs and per-card consistency across a task-seat catalog."""
    ids = [seat.id for seat in seats]
    if len(ids) != len(set(ids)):
        raise ValueError("seat ids must be unique")
    cards = [(seat.kind, seat.role, seat.difficulty) for seat in seats]
    if len(cards) != len(set(cards)):
        raise ValueError("a card has one seat per difficulty")

    roles: dict[str, str] = {}
    for seat in seats:
        if (
            seat.kind not in (CUSTOM_KIND, IMAGE_KIND)
            and roles.setdefault(seat.kind, seat.role) != seat.role
        ):
            raise ValueError(f"a {seat.kind} seat has one role")


class CustomSeat(SeatMetadata):
    """One seat of the user's own catalog in seats.json (ADR-0087).

    The identifier is both the `seat` value and the decision candidate id. One card of the App is
    the seats sharing a kind and a role, one per difficulty.
    """

    provider: ProviderName
    model: str = Field(pattern=r"\S")
    effort: str = ""
    fast: bool = Field(default=False, exclude_if=lambda v: not v)
    account: str | None = Field(default=None, pattern=ACCOUNT_ID, exclude_if=lambda v: v is None)
    acp_profile: str | None = Field(default=None, exclude_if=lambda v: v is None)
    weight: int = weight_field()
    fallbacks: list[SeatChoice] = Field(
        default_factory=list[SeatChoice], max_length=3, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def group_access(self) -> CustomSeat:
        check_choice(self.provider, self.account)
        if self.acp_profile is not None:
            if self.provider != "acp":
                raise ValueError("acp_profile is only allowed when provider is 'acp'")
            validate_profile_id(self.acp_profile)
        seat = self.review_seat()  # Validate uniqueness of the configured choices.
        if self.kind == IMAGE_KIND:
            reject_weights(seat.weights(), "an image seat")
        return self

    def review_seat(self) -> ReviewSeat:
        return ReviewSeat(
            provider=self.provider,
            model=self.model,
            effort=self.effort,
            fast=self.fast,
            account=self.account,
            acp_profile=self.acp_profile,
            weight=self.weight,
            fallbacks=self.fallbacks,
        )


_DECISION_MODEL_MAX_LENGTH = 200


type Picker = Literal["boss", "decision"]


class DecisionModelFile(StrictModel):
    version: int = Field(ge=1, le=1)
    decision_provider: DecisionProvider | RetiredDecisionProvider = DEFAULT_DECISION_PROVIDER
    decision_model: str = ""
    decision_base_url: str | None = None

    @model_validator(mode="after")
    def validate_decision_target(self) -> DecisionModelFile:
        provider = self.decision_provider
        if is_retired_decision_provider(provider):
            # Read so the seats stay usable; decision calls refuse it (decision_config).
            return self
        if "decision_model" not in self.model_fields_set:
            if provider not in DECISION_DEFAULT_MODELS:
                raise ValueError(f"decision_model is required for decision_provider={provider!r}")
            self.decision_model = DECISION_DEFAULT_MODELS[provider]
        else:
            model = self.decision_model.strip()
            fixed = FIXED_DECISION_MODELS.get(provider)
            if fixed is not None:
                if model != fixed:
                    raise ValueError(f"decision_model for {provider!r} must be {fixed!r}")
            elif (
                not model
                or len(model) > _DECISION_MODEL_MAX_LENGTH
                or not all("!" <= ch <= "~" for ch in model)
            ):
                raise ValueError(
                    f"decision_model must contain 1–{_DECISION_MODEL_MAX_LENGTH} visible ASCII "
                    "characters"
                )
            self.decision_model = model

        raw_url = self.decision_base_url.strip() if self.decision_base_url is not None else ""
        if provider not in BASE_URL_PROVIDERS:
            if raw_url:
                allowed = ", ".join(sorted(BASE_URL_PROVIDERS))
                raise ValueError(
                    f"decision_base_url is only allowed for {allowed}, not {provider!r}"
                )
            self.decision_base_url = None
        elif raw_url:
            self.decision_base_url = validate_decision_base_url(raw_url)
        else:
            raise ValueError(f"decision_base_url is required for decision_provider={provider!r}")
        return self


class SeatsFile(StrictModel):
    """Shared task catalog, independent of each host's orchestration preset (ADR-0155)."""

    version: int = Field(ge=1, le=1)
    picker: Picker = "boss"
    random_candidates: bool = False
    enabled_roles: list[OrchestrationGroup] = Field(
        default_factory=lambda: [role.group for role in role_catalog() if role.legacy_enabled]
    )
    seats: list[CustomSeat] = Field(default_factory=list[CustomSeat], max_length=255)

    @field_validator("enabled_roles")
    @classmethod
    def unique_enabled_roles(cls, roles: list[OrchestrationGroup]) -> list[OrchestrationGroup]:
        if len(roles) != len(set(roles)):
            raise ValueError("enabled_roles must not contain duplicate groups")
        return roles

    @field_validator("seats")
    @classmethod
    def validate_cards(cls, seats: list[CustomSeat]) -> list[CustomSeat]:
        validate_seat_cards(seats)
        prefixes = {role.group: role.seat_prefix for role in role_catalog()}
        for seat in seats:
            if seat.kind in (CUSTOM_KIND, IMAGE_KIND):
                taken = seat.id == AUTO_SEAT or seat_role(seat.id) is not None
                if taken or (seat.kind == CUSTOM_KIND and seat.id == IMAGE_SEAT_ID):
                    raise ValueError(f"seat id {seat.id!r} is reserved")
            elif seat.id != f"{prefixes[seat.kind]}-{seat.difficulty}":
                raise ValueError(f"seat id {seat.id!r} does not match group and difficulty")
        return seats

    def image_ids(self) -> frozenset[str]:
        """The ids of every image card, visible to a host or not."""
        return frozenset(seat.id for seat in self.seats if seat.kind == IMAGE_KIND)

    def visible(self, host: Host | None = None) -> dict[str, CustomSeat]:
        """Hide disabled groups and images limited to the boss's own account."""
        from agentnave import accounts

        return {
            seat.id: seat
            for seat in self.seats
            if seat.kind in (*self.enabled_roles, CUSTOM_KIND, IMAGE_KIND)
            and (
                seat.kind != IMAGE_KIND
                or host is None
                or any(
                    not accounts.is_host_account(host, c.provider, c.account)
                    for c in [seat, *seat.fallbacks]
                )
            )
        }


class MeetingSeatChoice(StrictModel):
    provider: ProviderName
    account: str | None = Field(default=None, pattern=ACCOUNT_ID, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def account_provider(self) -> MeetingSeatChoice:
        check_choice(self.provider, self.account)
        return self

    def key(self) -> tuple[str, str | None, str | None]:
        return self.provider, self.account, None

    def options(self, given: Mapping[str, ProviderOption]) -> dict[str, ProviderOption]:
        """The options this choice runs with: the caller's, or the model the App pinned."""
        return dict(given)


class PinnedModel(StrictModel):
    """The model a meeting seat runs instead of following the App's meeting setting."""

    model: str = Field(pattern=r"\S")
    effort: str | None = Field(default=None, pattern=r"\S", exclude_if=lambda v: v is None)


class MeetingSeatPick(MeetingSeatChoice):
    """One App choice of a meeting seat; without `pinned` it follows the App's meeting setting."""

    pinned: PinnedModel | None = Field(default=None, exclude_if=lambda v: v is None)

    def key(self) -> tuple[str, str | None, str | None]:
        return self.provider, self.account, self.pinned.model if self.pinned else None

    def options(self, given: Mapping[str, ProviderOption]) -> dict[str, ProviderOption]:
        pinned = self.pinned.model_dump() if self.pinned else {}
        return {**given, **pinned}


class MeetingSeatConfig(MeetingSeatPick):
    # ADR-0083 (2026-11-12): older files may still hold model/effort; accept and ignore them.
    # A model picked since is under `pinned`, so an outdated one never takes effect (ADR-0166).
    model: Any = Field(default=None, exclude=True)
    effort: Any = Field(default=None, exclude=True)
    fallbacks: list[MeetingSeatPick] = Field(
        default_factory=list[MeetingSeatPick], max_length=3, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def unique_choices(self) -> MeetingSeatConfig:
        choices = [choice.key() for choice in [self, *self.fallbacks]]
        if len(choices) != len(set(choices)):
            raise ValueError(
                "meeting seat choices must have unique provider, account and model combinations"
            )
        return self

    def alone(self) -> MeetingSeatPick:
        return MeetingSeatPick(provider=self.provider, account=self.account, pinned=self.pinned)


class MeetingFileConfig(StrictModel):
    count: int = Field(ge=2, le=6)
    seats: list[MeetingSeatConfig | None] = Field(default_factory=list[MeetingSeatConfig | None])

    @model_validator(mode="after")
    def seats_within_count(self) -> MeetingFileConfig:
        if len(self.seats) > self.count:
            raise ValueError("meeting.seats must not exceed meeting.count")
        return self


def dispatch_enabled(mode: OrchestrationPreset | None) -> bool:
    return mode not in (None, "off", "meetings")


class OrchestrationFile(BaseModel):
    """App-owned rule modes, host CLI policies and meetings."""

    model_config = ConfigDict(extra="ignore")

    version: int = Field(ge=1, le=1)
    auto_specialists: bool = Field(default=True, strict=True)
    preset: OrchestrationPreset = "off"
    apps: dict[str, OrchestrationPreset] = {}
    effective_apps: dict[str, OrchestrationPreset] | None = None
    host_cli: dict[str, Literal["subagent", "launch", "skip"]] = {}
    # The App writes a meeting with a pinned model under a key of its own, which an older service
    # still running ignores instead of refusing the whole file (ADR-0166).
    meeting: MeetingFileConfig | None = Field(
        default=None, validation_alias=AliasChoices("meeting_pinned", "meeting")
    )

    def mode(self, host: Host) -> OrchestrationPreset | None:
        """The host's orchestration mode; None for a connection that cannot name its row."""
        key = host.app_id or host.name or ""
        if self.effective_apps is not None:
            # Old connections cannot prove which row started them, including rows whose
            # config repair failed. Reconnect rather than borrow the default row's mode.
            if host.app_id is None:
                return None
            mode = self.effective_apps.get(key, "off")
        else:
            mode = self.apps.get(key, self.preset)
        return "split" if mode == "decision" else mode

    def enabled(self, host: Host) -> bool:
        return dispatch_enabled(self.mode(host))

    def meeting_active(self, host: Host) -> bool:
        return self.mode(host) in ("meetings", "split", "parallel")

    def host_cli_mode(self, host: Host) -> Literal["subagent", "launch", "skip"]:
        from agentnave.host_choice import default_host_cli_mode

        default = default_host_cli_mode(host)
        if self.effective_apps is not None and not host.app_id:
            # Without a row identity or a reliable app-to-provider map, preserve old behavior.
            return "subagent"
        return self.host_cli.get(host.app_id or host.name or "", default)


class SeatReplacement(StrictModel):
    provider: ProviderName
    account: str | None = Field(default=None, exclude_if=lambda v: v is None)
    provider_options: dict[str, ProviderOption] = Field(default_factory=dict[str, ProviderOption])
    reason: str


# What stopped a candidate, kept for the seat-pick record and never serialized (ADR-0150).
type BlockedBy = Literal["quota", "cooldown", "frozen", "limit"]


class FallbackStatus(SeatChoice):
    available: bool
    reason: str | None = None
    blocked_by: BlockedBy | None = Field(default=None, exclude=True)
    blocked_until: datetime | None = Field(default=None, exclude=True)
    native: Literal[True] | None = Field(default=None, exclude=True)


class MeetingFallbackStatus(MeetingSeatChoice):
    model: str | None = None
    effort: str | None = None
    pinned: Literal[True] | None = None
    available: bool
    reason: str | None = None


class MeetingSeatStatus(MeetingSeatChoice):
    model: str | None = None
    effort: str | None = None
    # The user picked this model for the seat; without it the model follows the App's meeting setting.
    pinned: Literal[True] | None = None
    available: Literal[False] | None = None
    reason: str | None = None
    fallback_position: int | None = None
    fallbacks: list[MeetingFallbackStatus] = Field(default_factory=list[MeetingFallbackStatus])


class MeetingStatus(StrictModel):
    count: int
    seats: list[MeetingSeatStatus | None] = Field(default_factory=list[MeetingSeatStatus | None])


class ReviewSeatStatus(StrictModel):
    provider: ProviderName
    model: str
    effort: str | None = None
    fast: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    account: str | None = Field(default=None, exclude_if=lambda v: v is None)
    acp_profile: str | None = Field(default=None, exclude_if=lambda v: v is None)
    available: Literal[False] | None = None
    reason: str | None = None
    fallback_position: int | None = None
    fallbacks: list[FallbackStatus] = Field(default_factory=list[FallbackStatus])
    # The host's own CLI: dispatch to the host's built-in subagent, with this model if it can.
    native: Literal[True] | None = None
    # Other permitted task CLIs listing the same model ID.
    alternatives: list[ProviderName] = Field(default_factory=list[ProviderName])
    # A ready start_agent choice for an unavailable seat; the boss decides whether to use it.
    replacement: SeatReplacement | None = None
    blocked_by: BlockedBy | None = Field(default=None, exclude=True)
    blocked_until: datetime | None = Field(default=None, exclude=True)
    # Every configured choice as evaluated, the primary first; for the seat-pick record only.
    choices: list[FallbackStatus] = Field(default_factory=list[FallbackStatus], exclude=True)


class ReviewSlotStatus(StrictModel):
    configured: bool
    source: Literal["review-slots.json", "review.json", "not_configured"]
    inherited_from: ReviewSlot | None = None
    derived_from: ReviewRole | None = None
    provider: ProviderName | None = None
    model: str | None = None
    effort: str | None = None
    fast: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    account: str | None = Field(default=None, exclude_if=lambda v: v is None)
    acp_profile: str | None = Field(default=None, exclude_if=lambda v: v is None)
    available: Literal[False] | None = None
    reason: str | None = None
    fallback_position: int | None = None
    fallbacks: list[FallbackStatus] = Field(default_factory=list[FallbackStatus])
    native: Literal[True] | None = None
    alternatives: list[ProviderName] = Field(default_factory=list[ProviderName])
    replacement: SeatReplacement | None = None
    blocked_by: BlockedBy | None = Field(default=None, exclude=True)
    blocked_until: datetime | None = Field(default=None, exclude=True)
    choices: list[FallbackStatus] = Field(default_factory=list[FallbackStatus], exclude=True)


# Options that control permissions, sandbox, execution mode, or service tiers must never be stored
# in T3 seat candidates (ADR-0121).
FORBIDDEN_T3_OPTION_IDS = frozenset(
    {
        "mode",
        "sandbox",
        "multitask",
        "permission",
        "permissionmode",
        "approvalpolicy",
        "runtimemode",
        "fastmode",
        "ultracode",
        "servicetier",
        "cyberaccessprogram",
    }
)


def non_empty_trimmed(value: str, what: str) -> str:
    if not value or value != value.strip():
        raise ValueError(f"{what} must be non-empty without leading or trailing whitespace")
    return value


class T3Option(StrictModel):
    """One T3 reasoning option passed in delegate_task target.options."""

    id: str
    value: str

    @field_validator("id")
    @classmethod
    def allowed_id(cls, value: str) -> str:
        non_empty_trimmed(value, "option id")
        if value.lower() in FORBIDDEN_T3_OPTION_IDS:
            raise ValueError(f"option id {value!r} is not allowed in T3 seat candidates")
        return value

    @field_validator("value")
    @classmethod
    def non_empty_value(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("option value must be a non-empty string")
        return value


class T3Candidate(StrictModel):
    """One ordered T3 target candidate: provider instance, model, and optional reasoning option."""

    instance: str
    model: str
    options: list[T3Option] = Field(default_factory=list[T3Option], max_length=1)
    weight: int = weight_field()

    @field_validator("instance")
    @classmethod
    def valid_instance(cls, value: str) -> str:
        return non_empty_trimmed(value, "instance")

    @field_validator("model")
    @classmethod
    def valid_model(cls, value: str) -> str:
        return non_empty_trimmed(value, "model")


def _unweighted_review(candidates: list[T3Candidate]) -> list[T3Candidate]:
    reject_weights((candidate.weight for candidate in candidates), "a review slot")
    return candidates


type T3ReviewCandidates = Annotated[
    list[T3Candidate], Field(max_length=4), AfterValidator(_unweighted_review)
]


def _unweighted_review_seat(seat: ReviewSeat) -> ReviewSeat:
    reject_weights(seat.weights(), "a review slot")
    return seat


# A review seat keeps its order (ADR-0093), so it takes no weight.
type ReviewSlotSeat = Annotated[ReviewSeat, AfterValidator(_unweighted_review_seat)]


class CustomSeatStatus(ReviewSeatStatus):
    id: str
    kind: str
    role: str
    description: str
    access: Literal["read", "write"]
    difficulty: CustomSeatDifficulty | None = None


class OrchestrationStatus(StrictModel):
    picker: Picker = "boss"
    enabled: bool = False
    random_candidates: bool = Field(default=False, exclude=True)
    explorer: dict[Difficulty, CustomSeatStatus] = {}
    worker: dict[Difficulty, CustomSeatStatus] = {}
    # Every visible image card by id; `image-generator` is only the first card's id.
    image_generation: dict[str, CustomSeatStatus] = {}
    custom_seats: dict[str, CustomSeatStatus] = {}
    # What each visible group covers, for bosses that never see the App's rules block. Plain
    # string keys keep hidden group names out of the published schema.
    scopes: dict[str, str] = {}

    def candidates(self) -> dict[str, CustomSeatStatus]:
        cards = dict(self.custom_seats)
        for role in role_catalog():
            group: dict[Difficulty, CustomSeatStatus] = getattr(self, role.group)
            cards.update((card.id, card) for card in group.values())
        cards.update(self.image_generation)
        return cards

    @model_serializer(mode="wrap")
    def visible_groups(self, handler: SerializerFunctionWrapHandler):
        result: dict[str, Any] = handler(self)
        for role in role_catalog():
            if role.group not in self.model_fields_set:
                result.pop(role.group, None)
        if "custom_seats" not in self.model_fields_set:
            result.pop("custom_seats", None)
        if not self.image_generation:
            result.pop("image_generation", None)
        return result
