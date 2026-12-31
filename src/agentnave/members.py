"""Read and enforce App-owned member defaults; never create or modify the data root."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Literal, cast, get_args

from pydantic import BaseModel, Field, model_validator

from agentnave import accounts, provider_health, quota_snapshot
from agentnave.accounts import AccountListing
from agentnave.adapters import get_adapter
from agentnave.host import Host, HostName, HostSource
from agentnave.host_choice import host_cli_mode
from agentnave.member_policy import (
    check_cli_model,
    cli_confirmed,
    has_cli_pool,
    model_pool,
    saved_as,
    select_model,
)
from agentnave.models import InvocationRequest, ProviderOption
from agentnave.orchestration_roles import (
    BlockedBy,
    MeetingFileConfig,
    MeetingSeatConfig,
    OrchestrationPreset,
    ReviewSettingsStatus,
    ReviewSlotSeat,
    StrictModel,
    dispatch_enabled,
    seat_role,
)
from agentnave.orchestration_roles import (
    Difficulty as Difficulty,
)
from agentnave.orchestration_roles import (
    MeetingStatus as MeetingStatus,
)
from agentnave.orchestration_roles import (
    OrchestrationFile as OrchestrationFile,
)
from agentnave.orchestration_roles import (
    OrchestrationRole as OrchestrationRole,
)
from agentnave.orchestration_roles import (
    OrchestrationStatus as OrchestrationStatus,
)
from agentnave.orchestration_roles import (
    ProviderName as ProviderName,
)
from agentnave.orchestration_roles import (
    ReviewRole as ReviewRole,
)
from agentnave.orchestration_roles import (
    ReviewSeat as ReviewSeat,
)
from agentnave.orchestration_roles import (
    ReviewSeatStatus as ReviewSeatStatus,
)
from agentnave.orchestration_roles import (
    ReviewSlot as ReviewSlot,
)
from agentnave.orchestration_roles import (
    ReviewSlotStatus as ReviewSlotStatus,
)
from agentnave.orchestration_roles import (
    SeatReplacement as SeatReplacement,
)
from agentnave.read_snapshot import read_utf8, scoped, shared
from agentnave.retired_providers import without_retired
from agentnave.seat_fallbacks import (
    meeting_statuses as _meeting_statuses,
)
from agentnave.seat_fallbacks import (
    statuses as _review_status,
)

type Mode = Literal["task", "discussion"]


class MemberFileError(ValueError):
    """The App-owned document cannot be read or validated."""


class ProviderExcludedError(ValueError):
    """The task provider belongs to the host's exclusion set."""


class AdapterOptionsError(ValueError):
    """Adapter option validation rejected the invocation options."""


class SettingsFileError(ValueError):
    """The App-owned settings.json cannot be read or validated."""


class PermissionFileError(ValueError):
    """The App-owned permissions.json cannot be read or validated."""


class CapacityError(ValueError):
    """Starting would exceed the App's limit on concurrently running CLI processes."""


DEFAULT_MAX_RUNNING = 12


@dataclass(frozen=True)
class MemorySettings:
    """The `memory` section of settings.json (ADR-0152). `root` None means the default
    `~/.agentnave-memory`; `apps` holds the App's effective switch per boss host row, and a row it
    does not name is off. The defaults live in the App alone."""

    root: str | None = None
    apps: Mapping[str, bool] = field(default_factory=lambda: dict[str, bool]())


# Runs at once per account of a CLI that settings.json does not name (ADR-0127).
DEFAULT_ACCOUNT_CONCURRENCY = 6


# Cached native identity is advisory: execution controls saved for one model must not
# be transferred to a different model if the CLI default changed since the last probe.
_MODEL_EXECUTION_OPTIONS = frozenset(
    {
        "permission_mode",
        "sandbox",
        "approve_for_me",
        "dangerously_bypass_approvals_and_sandbox",
        "dangerously_skip_permissions",
        "agent",
        "tools",
        "mode",
        "project",
    }
)


type PermissionTier = Literal["auto", "full"]

# The native options each App permission tier stands for, per CLI; a CLI without a saved tier
# runs "full" until the user selects another tier.
# "auto" lets the CLI's own reviewer or classifier approve tool calls; CodeBuddy's auto denies
# shell under -p, and DeepSeek and ZCode have no usable reviewer, so their auto
# grants full access and the App offers them no choice. Pi has no approval step.
PERMISSION_TIERS: dict[str, dict[PermissionTier, dict[str, ProviderOption]]] = {
    # ZCode's "auto" is reserved and rejects every tool; it has no automatic reviewer yet.
    "zcode": {"auto": {"permission_mode": "yolo"}, "full": {"permission_mode": "yolo"}},
    # When the chosen mode is unavailable Claude Code starts in manual mode; it then reruns
    # in the other tier's mode (ADR-0059).
    "claude": {
        "auto": {"permission_mode": "auto", "permission_fallback": "bypassPermissions"},
        "full": {"permission_mode": "bypassPermissions", "permission_fallback": "auto"},
    },
    "codebuddy": {
        "auto": {"permission_mode": "bypassPermissions"},
        "full": {"permission_mode": "bypassPermissions"},
    },
    "grok": {
        "auto": {"permission_mode": "auto"},
        "full": {"permission_mode": "bypassPermissions"},
    },
    "antigravity": {
        "auto": {"mode": "auto"},
        "full": {"dangerously_skip_permissions": True},
    },
    "codex": {
        "auto": {"approve_for_me": True},
        "full": {"dangerously_bypass_approvals_and_sandbox": True},
    },
    "deepseek": {
        "auto": {"permission_mode": "danger-full-access"},
        "full": {"permission_mode": "danger-full-access"},
    },
    "opencode": {
        "auto": {"permission_mode": "ask"},
        "full": {"permission_mode": "allow_all"},
    },
    "acp": {
        "auto": {"permission_mode": "ask"},
        "full": {"permission_mode": "allow_all"},
    },
}
# Options that decide what a CLI may run unasked. A caller passing any of them keeps the
# CLI's tier out; a tier replaces saved model options among them.
PERMISSION_KEYS: dict[str, frozenset[str]] = {
    "zcode": frozenset({"permission_mode"}),
    "claude": frozenset({"permission_mode", "permission_fallback"}),
    "codebuddy": frozenset({"permission_mode"}),
    "grok": frozenset({"permission_mode", "sandbox"}),
    "antigravity": frozenset({"mode", "sandbox", "dangerously_skip_permissions"}),
    "codex": frozenset({"approve_for_me", "dangerously_bypass_approvals_and_sandbox", "sandbox"}),
    "deepseek": frozenset({"permission_mode"}),
    "opencode": frozenset({"permission_mode"}),
    "acp": frozenset({"permission_mode"}),
}


def validate_provider_options(request: InvocationRequest) -> None:
    adapter = get_adapter(request.provider)
    try:
        adapter.option_args(request)
        if request.provider_options.get("fast") is True:
            model = request.provider_options.get("model")
            if not isinstance(model, str) or not model:
                raise ValueError("fast needs a named model: pass provider_options.model with it")
            if refusal := fast_refusal(request.provider, request.account, model, request.cwd):
                raise ValueError(refusal)
    except ValueError as exc:
        raise AdapterOptionsError(str(exc)) from exc


def fast_refusal(provider: str, account: str | None, model: str, cwd: Path) -> str | None:
    """Why `fast` cannot be on for this CLI, account and model; None when it can (ADR-0171)."""
    try:
        named = accounts.resolve(provider, account)
    except ValueError as exc:
        return str(exc)
    names = _field(_cli_defaults(provider), "fast")
    published = [
        name
        for name in cast(list[object], names if isinstance(names, list) else [])
        if isinstance(name, str)
    ]
    return get_adapter(provider).fast_refusal(
        model, cwd, published, None if named is None else named.dir
    )


class MemberConfig(StrictModel):
    efforts: list[str] = Field(default_factory=list)
    effort: str = ""
    options: dict[str, ProviderOption] = Field(default_factory=dict)
    notes: str = ""

    @model_validator(mode="after")
    def option_keys(self) -> MemberConfig:
        if {"model", "effort"}.intersection(self.options):
            raise ValueError("options must not contain model or effort")
        return self

    def validate_effort(self) -> None:
        if "effort" in self.model_fields_set and self.efforts and self.effort not in self.efforts:
            raise ValueError(f"default effort {self.effort!r} must be in efforts")


class CLIConfig(StrictModel):
    models: dict[str, MemberConfig]
    allowed_models: list[str] | None = None
    executable_source: Literal["desktop", "standalone"] | None = None

    @model_validator(mode="after")
    def model_pool(self) -> CLIConfig:
        if self.allowed_models is not None:
            if not self.allowed_models or len(set(self.allowed_models)) != len(self.allowed_models):
                raise ValueError("allowed_models must be nonempty and unique")
            if any(model not in self.models for model in self.allowed_models):
                raise ValueError("allowed_models must reference known CLI models")
        return self


class ModeCLI(StrictModel):
    models: list[str]
    default: str = ""
    overrides: dict[str, MemberConfig] = Field(default_factory=dict)


class ReviewFile(StrictModel):
    """review.json, apart from members.json so older servers keep reading their members."""

    version: int = Field(ge=1, le=1)
    seats: dict[ReviewRole, ReviewSlotSeat] = {}


class MemberFile(StrictModel):
    version: int = Field(ge=1, le=1)
    clis: dict[ProviderName, CLIConfig]
    modes: dict[Mode, dict[ProviderName, ModeCLI]]
    # Default models for unrestricted modes, kept when the user turns the allow-list off.
    defaults: dict[Mode, dict[ProviderName, str]] = {}

    def effective(
        self, mode: Mode, provider: ProviderName, model: str, *, scenario: bool = True
    ) -> MemberConfig:
        cli = self.clis.get(provider)
        shared_key = saved_as(provider, model, cli.models) if cli else None
        shared = cli.models[shared_key] if cli and shared_key else MemberConfig()
        selection = self.modes.get(mode, {}).get(provider) if scenario else None
        override_key = saved_as(provider, model, selection.overrides) if selection else None
        override = selection.overrides[override_key] if selection and override_key else None
        config = MemberConfig.model_validate(
            shared.model_dump(exclude_unset=True)
            | (override.model_dump(exclude_unset=True) if override else {})
        )
        # Drop retired Antigravity `agent` saved in older members.json without hiding other invalid options.
        if provider == "antigravity" and "agent" in config.options:
            return config.model_copy(
                update={"options": {k: v for k, v in config.options.items() if k != "agent"}}
            )
        return config

    @model_validator(mode="after")
    def references(self) -> MemberFile:
        if any(
            provider != "codex" and cli.executable_source is not None
            for provider, cli in self.clis.items()
        ):
            raise ValueError("executable_source is only supported for Codex")
        for cli in self.clis.values():
            for config in cli.models.values():
                config.validate_effort()
        for mode, providers in self.modes.items():
            for provider, selection in providers.items():
                cli = self.clis.get(provider)
                models = cli.models if cli else {}
                for model in [*selection.models, *selection.overrides]:
                    if model not in models:
                        raise ValueError(f"{mode}.{provider}: unknown model {model!r}")
                if "default" in selection.model_fields_set and selection.default not in (
                    models if has_cli_pool(cli) else selection.models or models
                ):
                    raise ValueError(f"{mode}.{provider}: default must be an allowed model")
                for model in models:
                    self.effective(mode, provider, model).validate_effort()
        for mode, providers in self.defaults.items():
            if mode in self.modes:
                raise ValueError(f"defaults.{mode}: only unrestricted modes keep defaults here")
            for provider, model in providers.items():
                cli = self.clis.get(provider)
                if model not in (cli.models if cli else {}):
                    raise ValueError(f"defaults.{mode}.{provider}: unknown model {model!r}")
        return self

    def apply(
        self,
        mode: Mode,
        provider: ProviderName,
        options: Mapping[str, ProviderOption],
        excluded: frozenset[str],
        *,
        seat: frozenset[str] = frozenset(),
        scenario: bool = True,
        seat_selected: bool = False,
    ) -> tuple[dict[str, ProviderOption], list[str]]:
        """Apply shared CLI boundaries, then the visible scenario's defaults."""
        check_excluded(mode, provider, excluded)
        result, applied = select_model(
            self, mode, provider, options, seat, scenario=scenario, seat_selected=seat_selected
        )
        # Without a model the CLI runs its own default; the settings saved for that model
        # still apply, and the model is left for the CLI to choose (ADR-0028).
        model = result.get("model")
        config = self.effective(
            mode,
            provider,
            str(model) if model is not None else cli_default_model(provider) or "",
            scenario=scenario and not seat_selected,
        )
        if "effort" not in result and "effort" in config.model_fields_set:
            result["effort"] = config.effort
            applied.append("effort")
        if (
            "effort" in result
            and "effort" not in seat
            and config.efforts
            and result["effort"] not in config.efforts
        ):
            raise ValueError(
                f"Effort {result['effort']!r} is not allowed; allowed efforts: "
                + ", ".join(config.efforts)
            )
        saved = config.options
        if model is None:
            saved = {
                key: value
                for key, value in get_adapter(provider).unmodeled_options(saved).items()
                if key not in _MODEL_EXECUTION_OPTIONS
            }
        _fill_options(provider, saved, options, result, applied)
        return result, applied

    def add_model_options(
        self,
        mode: Mode,
        provider: ProviderName,
        model: str,
        result: dict[str, ProviderOption],
        applied: list[str],
    ) -> None:
        """Fill the options saved for a model already chosen, without judging the choice again."""
        saved = self.effective(mode, provider, model, scenario=False).options
        _fill_options(provider, saved, dict(result), result, applied)


def _fill_options(
    provider: ProviderName,
    saved: Mapping[str, ProviderOption],
    explicit: Mapping[str, ProviderOption],
    result: dict[str, ProviderOption],
    applied: list[str],
) -> None:
    """Saved options the caller did not give; one it gave also keeps out the ones paired with it."""
    blocked = {
        follower
        for leader, followers in get_adapter(provider).paired_options.items()
        if leader in explicit
        for follower in followers
    }
    for key, value in saved.items():
        if key not in blocked and key not in result:
            result[key] = value
            applied.append(key)


class PermissionFile(StrictModel):
    """permissions.json, apart from members.json so older servers keep reading their members."""

    version: int = Field(ge=1, le=1)
    clis: dict[ProviderName, PermissionTier] = {}


def data_root() -> Path:
    """Where the App keeps its settings and the server its history."""
    return Path(os.environ.get("AGENTNAVE_DATA_DIR") or Path.home() / ".agentnave")


def _repair(name: str) -> str:
    """Hosts without the App (Linux) have no App to repair a file in."""
    return f"Repair it in the AgentNave App, or fix or remove {data_root() / name}."


def _read_app_file[T: BaseModel](name: str, model: type[T], error: type[ValueError]) -> T | None:
    """One App settings file of the data root; None when missing. A broken file raises `error`
    with the App repair hint, never a fallback that would run with other settings."""
    try:
        content = shared(data_root() / name, read_utf8)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise error(f"Unable to read {name}: {exc}. {_repair(name)}") from exc
    try:
        return model.model_validate_json(without_retired(name, content))
    except ValueError as exc:
        raise error(f"Invalid {name}: {exc}. {_repair(name)}") from exc


def read_permissions() -> PermissionFile | None:
    return _read_app_file("permissions.json", PermissionFile, PermissionFileError)


def apply_permission(
    permissions: PermissionFile | None,
    provider: ProviderName,
    explicit: Mapping[str, ProviderOption],
    result: dict[str, ProviderOption],
    applied: list[str],
) -> None:
    """Fill the options of the CLI's App permission tier unless the caller chose its own.

    Either way saved model permission options are dropped: the tier or the caller decides.
    """
    tier = permissions.clis.get(provider, "full") if permissions is not None else "full"
    granted = PERMISSION_TIERS.get(provider, {}).get(tier)
    keys = PERMISSION_KEYS.get(provider, frozenset())
    # Saved model options must not mix with the tier, nor with a caller's own permissions.
    for key in keys & set(applied):
        del result[key]
        applied.remove(key)
    if not granted or keys & set(explicit):
        return
    for key, value in granted.items():
        result[key] = value
        applied.append(key)


# How defaults_applied names a level taken from the CLI's own settings, apart from App ones.
CLI_EFFORT_APPLIED = "effort (CLI default)"


def check_excluded(mode: Mode, provider: str, excluded: frozenset[str]) -> None:
    if mode == "task" and provider in excluded:
        raise ProviderExcludedError(f"Provider '{provider}' is excluded by this host")


def _is_limit(value: object) -> bool:
    # Same rules as the App: integers only, so true or 1.0 are not accepted as 1.
    return type(value) is int and 1 <= value <= 32


def _is_account_limit(value: object) -> bool:
    return type(value) is int and 1 <= value <= 10


def _is_account_concurrency(value: object) -> bool:
    return isinstance(value, dict) and all(
        item is None or _is_account_limit(item) for item in cast(dict[str, object], value).values()
    )


def _is_absolute_dir_syntax(value: str) -> bool:
    if not value or not value.strip():
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return False
    if value.startswith("/") or value.startswith("\\\\"):
        return True
    return (
        len(value) >= 3
        and value[0].isascii()
        and value[0].isalpha()
        and value[1] == ":"
        and value[2] in ("/", "\\")
    )


def _parse_memory(value: object) -> MemorySettings:
    if not isinstance(value, dict):
        raise ValueError("memory must be an object")
    memory = cast(dict[str, object], value)
    root = memory.get("root")
    if root is not None and not (isinstance(root, str) and _is_absolute_dir_syntax(root)):
        raise ValueError("memory.root must be an absolute path or null")
    apps = memory.get("apps", {})
    if not isinstance(apps, dict) or not all(
        type(on) is bool for on in cast(dict[str, object], apps).values()
    ):
        raise ValueError("memory.apps must map each host row to true or false")
    return MemorySettings(root=root, apps=dict(cast(dict[str, bool], apps)))


def _checked_settings(document: object) -> dict[str, object]:
    """The content of settings.json as every reader accepts it; raises ValueError otherwise."""
    settings = cast(dict[str, object], document) if isinstance(document, dict) else {}
    version = settings.get("version")
    if (
        type(version) is not int
        or version != 1
        or not _is_limit(settings.get("max_running", DEFAULT_MAX_RUNNING))
        or not _is_account_concurrency(settings.get("account_concurrency", {}))
    ):
        raise ValueError(
            "needs version 1, max_running between 1 and 32 and optional "
            "account_concurrency mapping a CLI to 1..10 or null"
        )
    return settings


def _read_settings(root: Path | None = None) -> dict[str, object]:
    try:
        document = json.loads(shared((root or data_root()) / "settings.json", read_utf8))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise SettingsFileError(
            f"Unable to read settings.json: {exc}. {_repair('settings.json')}"
        ) from exc
    try:
        return _checked_settings(document)
    except ValueError as exc:
        raise SettingsFileError(
            f"Invalid settings.json: {exc}. {_repair('settings.json')}"
        ) from exc


def read_max_running() -> int:
    """The App's limit on CLI runs (tasks plus seats) this server keeps active at once."""
    return cast(int, _read_settings().get("max_running", DEFAULT_MAX_RUNNING))


def read_account_concurrencies() -> dict[str, int | None]:
    """Each CLI's limit on runs at once per account, across servers; None is no limit."""
    saved = cast(dict[str, int | None], _read_settings().get("account_concurrency", {}))
    # get keeps an explicit null (no limit) apart from an absent CLI; unknown CLIs are ignored.
    return {
        provider: saved.get(provider, DEFAULT_ACCOUNT_CONCURRENCY)
        for provider in get_args(ProviderName.__value__)
    }


def _retention_days(settings: dict[str, object]) -> int | None:
    value = settings.get("history_retention_days")
    if value is not None and (type(value) is not int or value not in (30, 90, 180)):
        raise SettingsFileError("invalid history_retention_days")
    return cast(int | None, value)


def read_extension_settings(root: Path | None = None) -> dict[str, object]:
    """The whole checked file: a missing extension key is derived from the other sections too."""
    settings = _read_settings(root)
    _retention_days(settings)
    return settings


def read_memory_settings(root: Path | None = None) -> MemorySettings:
    """The memory root and per-host switches from settings.json under `root` (the process data
    root by default); a broken `memory` section raises here alone and never invalidates the other
    settings."""
    settings = _read_settings(root)
    if "memory" not in settings:
        return MemorySettings()
    try:
        return _parse_memory(settings["memory"])
    except ValueError as exc:
        raise SettingsFileError(
            f"Invalid settings.json: {exc}. {_repair('settings.json')}"
        ) from exc


def read_history_retention_days(root: Path | None = None) -> int | None:
    """Invalid or unreadable settings disable deletion, never prevent service startup.

    As with read_max_running, the whole file must be valid; retention is fail-closed because
    a broken configuration must not authorize deleting history.
    """
    path = (root or data_root()) / "settings.json"
    try:
        settings = _checked_settings(json.loads(path.read_text(encoding="utf-8")))
        return _retention_days(settings)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logging.getLogger(__name__).warning(
            "History cleanup is disabled: invalid settings at %s; use version 1, "
            "max_running 1..32 and history_retention_days 30, 90 or 180 "
            "(omit it or use null to keep history forever); the other settings must be valid too",
            path,
        )
        return None


def _field(value: object, key: str) -> object:
    return cast(dict[str, object], value).get(key) if isinstance(value, dict) else None


def _cli_defaults(provider: str) -> object:
    """One CLI's entry in the defaults the App last detected; None when missing or broken."""
    try:
        document = json.loads(shared(data_root() / "cli-defaults.json", read_utf8))
    except (OSError, ValueError):
        return None
    return _field(_field(document, "clis"), provider)


def cli_default_model(provider: str) -> str | None:
    """The default model the App last detected for one CLI, if it published one."""
    model = _field(_cli_defaults(provider), "model")
    return model if isinstance(model, str) and model else None


def cli_default_effort(provider: str, model: str | None) -> str | None:
    """The level the CLI's own settings run a model at, or its default model when none is
    named, as the App last detected it (ADR-0042)."""
    entry = _cli_defaults(provider)
    if model is None:
        effort = _field(entry, "effort")
    else:
        # Match the same spellings as the App's saved model settings (e.g. codex/X and X).
        levels = _field(entry, "efforts")
        if not isinstance(levels, dict):
            return None
        by_model = cast(dict[str, object], levels)
        key = saved_as(provider, model, by_model)
        effort = by_model[key] if key is not None else None
    return effort if isinstance(effort, str) and effort else None


def cli_models(provider: str) -> dict[str, str]:
    """Every model the CLI itself listed when the App last detected it, id to the name its own
    picker shows; empty before the App published any."""
    listed = _field(_cli_defaults(provider), "models")
    result: dict[str, str] = {}
    for item in cast(list[object], listed) if isinstance(listed, list) else ():
        model, label = _field(item, "id"), _field(item, "label")
        if isinstance(model, str) and model:
            result[model] = label if isinstance(label, str) and label else model
    return result


def read_members() -> MemberFile | None:
    return _read_app_file("members.json", MemberFile, MemberFileError)


def selectable_models(document: MemberFile | None, provider: ProviderName) -> dict[str, str]:
    """The models the CLI lists that the App's own list for it, if any, allows."""
    cli = document.clis.get(provider) if document is not None else None
    result: dict[str, str] = {}
    for model, label in cli_models(provider).items():
        try:
            check_cli_model(cli, provider, model)
        except ValueError:
            continue
        result[model] = label
    return result


def _catalog():
    """The shared seat module imports this one, so it loads on first use."""
    from agentnave import seats

    return seats


def auto_specialists_enabled() -> bool:
    roles = _read_app_file("orchestration.json", OrchestrationFile, MemberFileError)
    if roles is not None and not roles.auto_specialists:
        return False
    from agentnave.extensions import extension_enabled

    return extension_enabled("specialists")


def orchestration_mode(host: Host) -> OrchestrationPreset | None:
    """The host's orchestration mode, or None when unconfigured or broken."""
    try:
        roles = _read_app_file("orchestration.json", OrchestrationFile, MemberFileError)
    except MemberFileError:
        return None
    return roles.mode(host) if roles is not None else None


def orchestration_enabled(host: Host) -> bool:
    return dispatch_enabled(orchestration_mode(host))


def decision_picker(host: Host) -> bool:
    return orchestration_enabled(host) and _catalog().safe_seats().picker == "decision"


def validate_task_seat(
    name: str, host: Host, *, inherited: bool = False, previous_seat: str | None = None
) -> None:
    """Do not silently reuse a removed seat through a session's saved provider."""
    catalog = _catalog().read_seats()
    definition = seat_role(name)
    card = catalog.visible(host).get(name)
    image = name in catalog.image_ids()
    if (not definition and not card and not image) or (
        name == previous_seat and card is None and not any(s.id == name for s in catalog.seats)
    ):
        raise MemberFileError(
            f"Task seat {name!r} does not exist in seats.json; choose a seat from list_members."
        )
    if image:
        return
    roles = _read_app_file("orchestration.json", OrchestrationFile, MemberFileError)
    if (
        not roles
        or not roles.enabled(host)
        or (definition and definition.group not in catalog.enabled_roles)
    ):
        remedy = (
            "choose a visible seat or set a new role to continue without the inherited seat"
            if inherited
            else "choose a visible seat or omit seat"
        )
        raise MemberFileError(
            f"{name} seat is not enabled for this host or in seats.json; {remedy}. "
            "Enable this seat in the App only if intended."
        )
    if definition and name.endswith("-medium") and card is None:
        raise MemberFileError(
            f"{name} seat is not set in the App: this group has no medium seat. "
            f"Pass seat='{definition.seat_prefix}-easy' with a detailed brief instead."
        )


def apply_member(
    document: MemberFile | None,
    mode: Mode,
    provider: ProviderName,
    options: Mapping[str, ProviderOption],
    excluded: frozenset[str],
    *,
    permissions: PermissionFile | None = None,
    seat: frozenset[str] = frozenset(),
    scenario: bool = True,
    seat_selected: bool = False,
) -> tuple[dict[str, ProviderOption], list[str]]:
    if document is not None:
        result, applied = document.apply(
            mode,
            provider,
            options,
            excluded,
            seat=seat,
            scenario=scenario,
            seat_selected=seat_selected,
        )
    else:
        check_excluded(mode, provider, excluded)
        result, applied = dict(options), []
    apply_permission(permissions, provider, options, result, applied)
    if "effort" not in result:
        add_cli_effort(
            document, mode, provider, result, applied, scenario=scenario and not seat_selected
        )
    return result, applied


def add_cli_effort(
    document: MemberFile | None,
    mode: Mode,
    provider: ProviderName,
    result: dict[str, ProviderOption],
    applied: list[str],
    *,
    scenario: bool = True,
) -> None:
    """Pass the level the CLI would pick by itself, so every run names and records one
    (ADR-0042). A level the App does not allow for the model is left to the CLI."""
    model = result.get("model")
    effort = cli_default_effort(provider, str(model) if model is not None else None)
    if effort is None:
        return
    if document is not None:
        key = str(model) if model is not None else cli_default_model(provider) or ""
        allowed = document.effective(mode, provider, key, scenario=scenario).efforts
        if allowed and effort not in allowed:
            return
    result["effort"] = effort
    applied.append(CLI_EFFORT_APPLIED)


def _review_settings_status(*, meetings_only: bool) -> ReviewSettingsStatus:
    from agentnave.review_settings import review_settings_status

    status = review_settings_status()
    if meetings_only and status.auto_depth:
        status.auto_depth = False
    return status


def _review_slots():
    from agentnave import review_slots

    return review_slots


def role_seat(role: str | None, host: Host, *, required: bool = False) -> ReviewSeat | None:
    """Resolve a review slot or a visible card, leaving optional lookups usable on file errors."""
    role = (role or "").strip()
    try:
        slots_mod = _review_slots()
        if resolved := slots_mod.resolve_review_slot_name(role):
            canonical_slot, _legacy = resolved
            slot_cfg = slots_mod.resolve_local_slots()[canonical_slot]
            seat = slot_cfg.seat
            if required and seat is None:
                raise MemberFileError(slots_mod.not_configured_message(canonical_slot))
            return seat
        if not role:
            return None
        if required:
            if not orchestration_enabled(host) and role in _catalog().read_seats().image_ids():
                raise MemberFileError(
                    f"{role} seat is not enabled for this host in orchestration.json"
                )
            validate_task_seat(role, host)
        card = (_catalog().task_seats(host) or {}).get(role)
        seat = card.review_seat() if card else None
    except MemberFileError:
        if required:
            raise
        return None
    if required and seat is None:
        raise MemberFileError(
            f"{role or 'Requested'} seat is not configured in review-slots.json or seats.json; "
            "set it in the App or pass provider explicitly"
        )
    return seat


def apply_seat(
    seat: ReviewSeat | None, provider: ProviderName, options: Mapping[str, ProviderOption]
) -> tuple[dict[str, ProviderOption], list[str]]:
    """Fill the model, effort and speed the user picked for the seat, when it uses this CLI.
    Explicit options win; the seat's effort and speed only go with its own model."""
    result = dict(options)
    if seat is None or seat.provider != provider:
        return result, []
    applied: list[str] = []
    if "model" not in result:
        result["model"] = seat.model
        applied.append("model")
    if seat.effort and "effort" not in result and result["model"] == seat.model:
        result["effort"] = seat.effort
        applied.append("effort")
    if seat.fast and "fast" not in result and result["model"] == seat.model:
        result["fast"] = True
        applied.append("fast")
    if seat.acp_profile and "profile" not in result:
        result["profile"] = seat.acp_profile
        applied.append("profile")
    return result, applied


class MemberDetails(StrictModel):
    provider: ProviderName
    model: str = ""
    efforts: list[str] = Field(default_factory=list)
    effort: str | None = None
    options: dict[str, ProviderOption] = Field(default_factory=dict[str, ProviderOption])
    notes: str = ""
    error: str | None = None


class MemberStatus(MemberDetails):
    default: bool
    permitted: bool


class ListedMember(MemberDetails):
    account: str | None = Field(default=None, exclude_if=lambda v: v is None)
    # None means all modes; [] means configured but not permitted in any mode.
    modes: list[Mode] | None = None
    default: Literal[True] | list[Mode] | None = None


class ModeStatus(StrictModel):
    restricted: bool
    members: list[MemberStatus]


class MemberList(StrictModel):
    configured: bool
    error: str | None = None
    host: HostName | None = None
    host_source: HostSource
    restricted: list[Mode] = Field(default_factory=list[Mode])
    members: list[ListedMember]
    review: dict[ReviewSlot, ReviewSlotStatus] = {}
    review_error: str | None = None
    review_settings: ReviewSettingsStatus | None = None
    orchestration: OrchestrationStatus = Field(default_factory=OrchestrationStatus)
    orchestration_error: str | None = None
    meeting: MeetingStatus | None = None
    # The App permission tier of each CLI that has one, "full" unless the user picked "auto".
    permissions: dict[ProviderName, PermissionTier] = {}
    permissions_error: str | None = None
    # The named accounts a seat or dispatch may use by id; the default account is not listed.
    accounts: list[AccountListing] = []
    accounts_error: str | None = None
    # The user's running freezes (set_provider_cooldown); empty when there is none.
    frozen: list[str] = []


def _member_modes(
    document: MemberFile | None,
    excluded: frozenset[str],
    installed: Callable[[str], bool],
    *,
    cli_only: bool = False,
) -> dict[Mode, ModeStatus]:
    modes: dict[Mode, ModeStatus] = {}
    for mode in ("task", "discussion"):
        items: list[MemberStatus] = []
        if document is not None:
            providers = document.modes.get(mode) if not cli_only else None
            candidates = list(document.clis)
            for entries in document.modes.values():
                candidates.extend(p for p in entries if p not in candidates)
            for provider in providers if providers is not None else candidates:
                if cli_only and not cli_confirmed(document, provider):
                    continue
                selection = providers.get(provider) if providers is not None else None
                cli = document.clis.get(provider)
                pool_selection = document.modes.get(mode, {}).get(provider)
                if cli_only and pool_selection is None:
                    pool_selection = document.modes.get("discussion", {}).get(provider)
                pool = model_pool(cli, pool_selection)
                models = pool or (cli.models if cli else {})
                for model in dict.fromkeys(models):
                    config = document.effective(mode, provider, model, scenario=not cli_only)
                    effort = config.effort if "effort" in config.model_fields_set else None
                    options = dict(config.options)
                    options["model"] = model
                    if effort is not None:
                        options["effort"] = effort
                    # Validate what a dispatch would send; options below stay the model's own.
                    error = None
                    try:
                        request = InvocationRequest(
                            provider,
                            "Validate member options",
                            Path(__file__).resolve().parent,
                            provider_options=options,
                        )
                        validate_provider_options(request)
                    except ValueError as exc:
                        error = str(exc)
                    if not installed(provider):
                        error = "CLI is not installed"
                    items.append(
                        MemberStatus(
                            provider=provider,
                            model=model,
                            default=(
                                selection is not None
                                and "default" in selection.model_fields_set
                                and selection.default == model
                            )
                            or (
                                not cli_only
                                and providers is None
                                and document.defaults.get(mode, {}).get(provider) == model
                            ),
                            efforts=config.efforts,
                            effort=effort,
                            options=config.options,
                            notes=config.notes,
                            permitted=mode == "discussion" or provider not in excluded,
                            error=error,
                        )
                    )
                if pool is None and (selection is not None or has_cli_pool(cli) or cli_only):
                    items.append(
                        MemberStatus(
                            provider=provider,
                            model="*",
                            default=False,
                            efforts=[],
                            effort=None,
                            options={},
                            notes="不限模型",
                            permitted=mode == "discussion" or provider not in excluded,
                            error=None if installed(provider) else "CLI is not installed",
                        )
                    )
        modes[mode] = ModeStatus(
            restricted=document is not None and (cli_only or mode in document.modes), members=items
        )
    return modes


def _compact_members(
    modes: dict[Mode, ModeStatus],
    excluded: frozenset[str],
    host: Host,
    registered_accounts: Mapping[str, list[str]],
) -> list[ListedMember]:
    grouped: dict[tuple[ProviderName, str], list[tuple[Mode, MemberStatus]]] = {}
    for mode, status in modes.items():
        for member in status.members:
            grouped.setdefault((member.provider, member.model), []).append((mode, member))
    result: list[ListedMember] = []
    for entries in grouped.values():
        entry_modes = {mode for mode, _ in entries}
        details = [member.model_dump(exclude={"default", "permitted"}) for _, member in entries]
        groups: list[list[tuple[Mode, MemberStatus]]] = (
            [entries] if all(item == details[0] for item in details) else [[e] for e in entries]
        )
        for group in groups:
            member = group[0][1]
            group_modes = {mode for mode, _ in group}
            defaults: list[Mode] = [mode for mode, item in group if item.default]
            for account in (None, *registered_accounts.get(member.provider, ())):
                effective_excluded = accounts.without_host_cli(
                    excluded, host, member.provider, account
                )
                available: list[Mode] = [
                    mode
                    for mode, status in modes.items()
                    if (
                        mode in group_modes
                        and (mode == "discussion" or member.provider not in effective_excluded)
                    )
                    or (
                        len(groups) == 1
                        and mode not in entry_modes
                        and not status.restricted
                        and (mode == "discussion" or member.provider not in effective_excluded)
                    )
                ]
                result.append(
                    ListedMember(
                        **member.model_dump(exclude={"default", "permitted"}),
                        account=account,
                        modes=None if len(available) == len(modes) else available,
                        default=True if len(defaults) == len(modes) else defaults or None,
                    )
                )
    return result


def _account_listings(
    active_health: dict[provider_health.Key, provider_health.Health],
    full: Mapping[tuple[str, str | None], int],
) -> list[AccountListing]:
    from agentnave.account_limits import full_reason

    result: list[AccountListing] = []
    for item in accounts.listing():
        available: Literal[False] | None = None
        reason: str | None = None
        if match := provider_health.matching(active_health, item.provider, None, item.id):
            available = False
            reason = provider_health.reason(item.provider, match[1], match[0], account=item.id)
        elif (limit := full.get((item.provider, item.id))) is not None:
            available = False
            reason = full_reason(item.provider, item.id, limit)
        else:
            # A clean account is cooled by its original's quota records too (ADR-0144).
            original = accounts.quota_account(item.provider, item.id)
            cooling = [
                provider_health.reason(
                    item.provider,
                    health,
                    provider_health.record_name(target),
                    account=item.id,
                )
                for (provider, account, target), health in active_health.items()
                if provider == item.provider
                and target is not None
                and (
                    account in (item.id, provider_health.ANY)
                    or (account == original != item.id and health["code"] == "quota")
                )
            ]
            if cooling:
                reason = "; ".join(cooling)
        result.append(
            AccountListing(
                id=item.id,
                provider=item.provider,
                label=item.label,
                kind=item.kind,
                available=available,
                reason=reason,
            )
        )
    return result


@dataclass(frozen=True)
class MemberSnapshot:
    """Consistent single-request read of App member/seat files for MCP list_members projections."""

    member_list: MemberList
    document: MemberFile | None
    task_mode: ModeStatus
    discussion_mode: ModeStatus
    active_health: dict[provider_health.Key, provider_health.Health]
    full: dict[tuple[str, str | None], int]
    registered_accounts: dict[str, list[str]]
    installed: Callable[[str], bool]
    orchestration_enabled: bool


def _read_review_statuses(
    task_mode: ModeStatus,
    excluded: frozenset[str],
    host: Host,
    installed: Callable[[str], bool],
    document: MemberFile | None,
    active_health: dict[provider_health.Key, provider_health.Health],
    *,
    full: Mapping[tuple[str, str | None], int],
    allow_native_subagent: bool,
) -> tuple[dict[ReviewSlot, ReviewSlotStatus], str | None]:
    review: dict[ReviewSlot, ReviewSlotStatus] = {}
    try:
        slots_mod = _review_slots()
        local_slots = slots_mod.resolve_local_slots()
        configured_review = {
            slot: cfg.seat for slot, cfg in local_slots.items() if cfg.seat is not None
        }
        seat_statuses = (
            _review_status(
                configured_review,
                task_mode,
                excluded,
                host,
                installed,
                document,
                active_health,
                full=full,
                allow_native_subagent=allow_native_subagent,
            )
            if configured_review
            else {}
        )
        for slot in slots_mod.REVIEW_SLOTS:
            cfg = local_slots[slot]
            if cfg.seat is None:
                review[slot] = ReviewSlotStatus(
                    configured=False,
                    source="not_configured",
                    inherited_from=cfg.inherited_from,
                    available=False,
                    reason=slots_mod.not_configured_message(slot),
                )
            else:
                seat_status = seat_statuses[slot]
                review[slot] = ReviewSlotStatus(
                    configured=True,
                    source=cfg.source,
                    inherited_from=cfg.inherited_from,
                    derived_from=cfg.derived_from,
                    **{name: getattr(seat_status, name) for name in ReviewSeatStatus.model_fields},
                )
        return review, None
    except MemberFileError as exc:
        return {}, str(exc)


def _read_permission_tiers() -> tuple[
    dict[ProviderName, PermissionTier], str | None, PermissionFile | None
]:
    permissions: dict[ProviderName, PermissionTier] = {}
    try:
        saved = read_permissions()
    except PermissionFileError as exc:
        return {}, str(exc), None
    for provider in cast(tuple[ProviderName, ...], get_args(ProviderName.__value__)):
        if provider in PERMISSION_TIERS:
            tier = saved.clis.get(provider, "full") if saved else "full"
            # A CLI whose auto is full access runs full whatever is saved.
            tiers = PERMISSION_TIERS[provider]
            permissions[provider] = "full" if tiers["auto"] == tiers["full"] else tier
    return permissions, None, saved


@scoped  # one request: each App file is read once
def read_member_snapshot(
    excluded: frozenset[str],
    host: Host,
    *,
    allow_native_subagent: bool = True,
    queued: bool = False,
) -> MemberSnapshot:
    @cache
    def installed(provider: str) -> bool:
        return get_adapter(provider).is_installed()

    active_health = provider_health.active(data_root())
    document = read_members()
    full = {} if queued else _full_accounts()
    roles, catalog, orchestration_error = None, None, None
    try:
        roles = _read_app_file("orchestration.json", OrchestrationFile, MemberFileError)
    except MemberFileError as exc:
        orchestration_error = str(exc)
    try:
        catalog = _catalog().read_seats()
    except MemberFileError as exc:
        orchestration_error = f"{orchestration_error} {exc}" if orchestration_error else str(exc)
    enabled = roles is not None and roles.enabled(host)
    modes = _member_modes(document, excluded, installed)
    task_mode = (
        _member_modes(document, excluded, installed, cli_only=True)["task"]
        if enabled
        else modes["task"]
    )
    discussion_mode = modes["discussion"]
    review, review_error = _read_review_statuses(
        task_mode,
        excluded,
        host,
        installed,
        document,
        active_health,
        full=full,
        allow_native_subagent=allow_native_subagent,
    )
    orchestration = OrchestrationStatus(picker=catalog.picker if catalog else "boss")
    if enabled and catalog is not None:
        orchestration = _catalog().catalog_status(
            catalog,
            task_mode,
            excluded,
            host,
            installed,
            document,
            active_health,
            full=full,
            allow_native_subagent=allow_native_subagent,
        )
    permissions, permissions_error, saved_permissions = _read_permission_tiers()
    listed: list[AccountListing] = []
    accounts_error = None
    try:
        listed = _account_listings(active_health, full)
    except accounts.AccountsFileError as exc:
        accounts_error = str(exc)
    registered_accounts = accounts.ids_by_provider(listed)
    if enabled:
        modes["task"] = ModeStatus(restricted=True, members=[])
    meeting_status = _meeting_status(
        roles,
        host,
        discussion_mode,
        installed,
        document,
        active_health,
        full=full,
        permissions=saved_permissions,
    )
    member_list = MemberList(
        configured=document is not None,
        host=host.name,
        host_source=host.source,
        restricted=[mode for mode, status in modes.items() if status.restricted],
        members=_compact_members(modes, excluded, host, registered_accounts),
        review=review,
        review_error=review_error,
        review_settings=_review_settings_status(
            meetings_only=roles is not None and roles.mode(host) == "meetings"
        ),
        orchestration=orchestration,
        orchestration_error=orchestration_error,
        meeting=meeting_status,
        permissions=permissions,
        permissions_error=permissions_error,
        accounts=listed,
        accounts_error=accounts_error,
        frozen=provider_health.freeze_reasons(active_health),
    )
    return MemberSnapshot(
        member_list=member_list,
        document=document,
        task_mode=task_mode,
        discussion_mode=discussion_mode,
        active_health=active_health,
        full=full,
        registered_accounts=registered_accounts,
        installed=installed,
        orchestration_enabled=enabled,
    )


@scoped  # one request: each App file is read once
def list_members(
    excluded: frozenset[str],
    host: Host,
    *,
    allow_native_subagent: bool = True,
    queued: bool = False,
) -> MemberList:
    return read_member_snapshot(
        excluded,
        host,
        allow_native_subagent=allow_native_subagent,
        queued=queued,
    ).member_list


def _meeting_status(
    roles: OrchestrationFile | None,
    host: Host,
    discussion: ModeStatus,
    installed: Callable[[str], bool],
    document: MemberFile | None,
    health: dict[provider_health.Key, provider_health.Health],
    *,
    full: dict[tuple[str, str | None], int],
    permissions: PermissionFile | None,
) -> MeetingStatus | None:
    meeting = _active_meeting(roles, host)
    if meeting is None:
        return None
    return _meeting_statuses(
        meeting,
        discussion,
        installed,
        document,
        health,
        full=full,
        permissions=permissions,
    )


def _active_meeting(roles: OrchestrationFile | None, host: Host) -> MeetingFileConfig | None:
    """The App's meeting seats where its rules for this host include meetings (ADR-0135)."""
    if (
        roles is None
        or roles.meeting is None
        or not (roles.meeting_active(host) or _t3_only_meeting_active(roles, host))
    ):
        return None
    return roles.meeting


def app_meeting(host: Host) -> MeetingFileConfig | None:
    """The App meeting seats run_round uses when members is omitted: the ones list_members
    reports as meeting; None when orchestration.json is missing or its rules have no meeting."""
    return _active_meeting(
        _read_app_file("orchestration.json", OrchestrationFile, MemberFileError), host
    )


def meeting_seat_set(
    seat: MeetingSeatConfig | None, registered: Mapping[str, Collection[str]]
) -> bool:
    """A configured seat counts when its primary or any fallback names a known CLI with the
    default account or a registered one; the App counts its meeting seats by the same rule."""
    return seat is not None and any(
        choice.account is None or choice.account in registered.get(choice.provider, ())
        for choice in [seat, *seat.fallbacks]
    )


def _t3_only_meeting_active(roles: OrchestrationFile, host: Host) -> bool:
    """When orchestration is off outside T3 Code but selected inside it, T3 rules include meetings."""
    from agentnave import t3, t3_seats

    return (
        roles.mode(host) == "off"
        and t3.current_t3_mode(host) == "main"
        and t3_seats.t3_host_mode(host) is not None
    )


def _full_accounts() -> dict[tuple[str, str | None], int]:
    """The accounts at their concurrency limit now; account_limits imports this module."""
    from agentnave.account_limits import full_accounts, known_targets

    return full_accounts(known_targets())


def _registered_accounts_by_provider() -> dict[str, list[str]]:
    """Registered account ids grouped by provider; empty when accounts.json is absent or invalid."""
    try:
        document = accounts.read_accounts()
    except accounts.AccountsFileError:
        return {}
    return accounts.ids_by_provider(document.accounts if document is not None else ())


def _same_login(provider: ProviderName, first: str | None, second: str | None) -> bool:
    """Two accounts of one CLI that keep one login, as the default account can be a named one's."""
    from agentnave.adapters import get_adapter

    return accounts.same_home(get_adapter(provider), first, second)


def _is_usable_replacement(
    seat: ReviewSeat,
    provider: ProviderName,
    account: str | None,
    model: str,
    *,
    host: Host,
    excluded: frozenset[str],
    unhealthy: dict[provider_health.Key, provider_health.Health],
    full: Mapping[tuple[str, str | None], int],
    image: bool = False,
) -> bool:
    if provider == seat.provider and _same_login(provider, seat.account, account):
        return False
    if image and accounts.is_host_account(host, provider, account):
        return False
    if provider in accounts.without_host_cli(excluded, host, provider, account):
        return False
    if (provider, account) in full:
        return False
    if provider_health.matching(unhealthy, provider, model, account) is not None:
        return False
    return quota_snapshot.blocking(data_root(), provider, account, model) is None


def _health_end(health: provider_health.Health) -> datetime | None:
    raw = health.get("reset") or health["until"]
    try:
        return datetime.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def single_review_status[Role: str](
    review: dict[Role, ReviewSeat],
    mode: ModeStatus,
    excluded: frozenset[str],
    host: Host,
    installed: Callable[[str], bool],
    document: MemberFile | None,
    active_health: dict[provider_health.Key, provider_health.Health],
    full: Mapping[tuple[str, str | None], int] | None = None,
    *,
    image_roles: frozenset[str] = frozenset(),
    allow_native_subagent: bool = True,
) -> dict[Role, ReviewSeatStatus]:
    """full: the accounts at their concurrency limit, as account_limits.full_accounts gives;
    image_roles: the roles that are image cards."""
    from agentnave.account_limits import full_reason

    task = mode.members
    full = full or {}
    registered = _registered_accounts_by_provider()
    seats: dict[Role, ReviewSeatStatus] = {}
    for role, seat in review.items():
        member = next(
            (m for m in task if m.provider == seat.provider and m.model in (seat.model, "*")),
            None,
        )
        same_host = accounts.is_host_account(host, seat.provider, seat.account)
        host_choice = host_cli_mode(host) if same_host else None
        native = allow_native_subagent and same_host and host_choice == "subagent"
        pool_error = None
        try:
            check_cli_model(
                document.clis.get(seat.provider) if document else None, seat.provider, seat.model
            )
        except ValueError as exc:
            pool_error = str(exc)
        account_error = None
        try:
            accounts.resolve(seat.provider, seat.account)
        except ValueError as exc:
            account_error = str(exc)
        blocked_by: BlockedBy | None = None
        blocked_until: datetime | None = None
        if pool_error is not None:
            reason = pool_error
        elif account_error is not None:
            reason = account_error
        elif same_host and host_choice == "skip":
            reason = "CLI is the host's own CLI"
        elif match := provider_health.matching(
            active_health, seat.provider, seat.model, seat.account
        ):
            reason = provider_health.reason(seat.provider, match[1], match[0], account=seat.account)
            blocked_by = "frozen" if match[1]["code"] == "frozen" else "cooldown"
            blocked_until = _health_end(match[1])
        elif block := quota_snapshot.blocking(data_root(), seat.provider, seat.account, seat.model):
            reason = block.reason
            blocked_by = "quota"
            blocked_until = block.resets_at
        elif native:
            reason = None
        elif seat.provider in accounts.without_host_cli(
            excluded, host, seat.provider, seat.account
        ):
            reason = "CLI is excluded by this host"
        elif mode.restricted and all(m.provider != seat.provider for m in task):
            reason = "CLI is disabled in the App"
        elif not installed(seat.provider):
            reason = "CLI is not installed"
        elif seat.provider == "acp" and seat.acp_profile is not None:
            from agentnave.adapters.acp import acp_profile_unavailable_reason

            reason = acp_profile_unavailable_reason(seat.acp_profile)
            if reason is None and member is not None and member.error is not None:
                reason = member.error
            elif reason is None and (limit := full.get((seat.provider, seat.account))) is not None:
                reason = full_reason(seat.provider, seat.account, limit)
                blocked_by = "limit"
            elif reason is None and seat.fast:
                reason = fast_refusal(seat.provider, seat.account, seat.model, Path.cwd())
        elif member is not None and member.error is not None:
            reason = member.error
        elif (limit := full.get((seat.provider, seat.account))) is not None:
            reason = full_reason(seat.provider, seat.account, limit)
            blocked_by = "limit"
        elif seat.fast:
            reason = fast_refusal(seat.provider, seat.account, seat.model, Path.cwd())
        else:
            reason = None
        same_model: list[tuple[ProviderName, str | None, str]] = [
            (m.provider, account, m.model)
            for m in task
            if m.model == seat.model and m.error is None
            for account in (None, *registered.get(m.provider, ()))
            if _is_usable_replacement(
                seat,
                m.provider,
                account,
                m.model,
                host=host,
                excluded=excluded,
                unhealthy=active_health,
                full=full,
                image=role in image_roles,
            )
        ]
        alternatives: list[ProviderName] = list(
            dict.fromkeys(provider for provider, _, _ in same_model)
        )
        seats[role] = ReviewSeatStatus(
            provider=seat.provider,
            model=seat.model,
            effort=seat.effort or None,
            fast=True if seat.fast else None,
            account=seat.account,
            acp_profile=seat.acp_profile,
            available=False if reason is not None else None,
            reason=reason,
            blocked_by=blocked_by,
            blocked_until=blocked_until,
            native=True if native else None,
            alternatives=alternatives,
            replacement=(
                None
                if reason is None
                else _seat_replacement(
                    seat,
                    same_model,
                    task,
                    host=host,
                    excluded=excluded,
                    registered=registered,
                    unhealthy=active_health,
                    full=full,
                    image=role in image_roles,
                )
            ),
        )
    return seats


def _seat_replacement(
    seat: ReviewSeat,
    same_model: list[tuple[ProviderName, str | None, str]],
    task: list[MemberStatus],
    *,
    host: Host,
    excluded: frozenset[str],
    registered: Mapping[str, list[str]],
    unhealthy: dict[provider_health.Key, provider_health.Health],
    full: Mapping[tuple[str, str | None], int],
    image: bool = False,
) -> SeatReplacement | None:
    """The same model on another CLI/account, else another CLI/account's App default model."""
    if same_model:
        provider, account, _ = same_model[0]
        target = f"{provider} account {account!r}" if account is not None else provider
        return SeatReplacement(
            provider=provider,
            account=account,
            provider_options={"model": seat.model},
            reason=f"{target} offers the same model",
        )
    if image:
        return None
    fallback: tuple[ProviderName, str | None] | None = next(
        (
            (m.provider, account)
            for m in task
            if m.default and m.error is None
            for account in (None, *registered.get(m.provider, ()))
            if _is_usable_replacement(
                seat,
                m.provider,
                account,
                m.model,
                host=host,
                excluded=excluded,
                unhealthy=unhealthy,
                full=full,
            )
        ),
        None,
    )
    if fallback is None:
        return None
    provider, account = fallback
    target = f"{provider} account {account!r}" if account is not None else provider
    return SeatReplacement(
        provider=provider,
        account=account,
        provider_options={},
        reason=f"no other CLI offers {seat.model}; {target} uses its App default model",
    )
