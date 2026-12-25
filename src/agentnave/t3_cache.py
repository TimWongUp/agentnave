"""Read-only probe of T3 Code per-instance cache files for candidate filtering (ADR-0121).

Privacy boundary: only `driver`, `enabled`, `installed`, `status`, `auth.status`, `checkedAt`,
`models[].slug`, and `usageLimits.windows[].{id, usedPercent, resetsAt, modelIds, providerIds}`
from `caches/*.json`, `providerInstances.<id>.{enabled, driver, config.homePath}` from
`userdata/settings.json`, and `startedAt` from `userdata/server-runtime.json` are inspected.
`config.homePath` is only compared with registered account directories to find whose quota an
instance spends (ADR-0150). Other `auth` or instance fields
(such as emails, env vars, tokens, or account metadata) are never read, stored, logged, or
formatted.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

from agentnave import accounts, provider_health, quota_snapshot
from agentnave.read_snapshot import shared
from agentnave.t3 import t3_home
from agentnave.t3_quota import exhausted_windows

_MAX_CACHE_BYTES = 4 * 1024 * 1024
_EXCLUDED_STATUSES = frozenset({"error", "disabled"})
# Mirror apps/tray/src/t3_models.rs so the tray UI and MCP recommend_seat agree on stale instances.
_STALE_AFTER_SECS = 24 * 3600
_RUNTIME_REFRESH_GRACE_SECS = 5 * 60
# The T3 drivers whose quota the tray's snapshot reports, by AgentNave CLI (ADR-0150).
DRIVER_PROVIDERS = {"codex": "codex", "claudeAgent": "claude", "antigravity": "antigravity"}


@dataclass(frozen=True)
class InstanceAvailability:
    """Availability verdict from caches/<instance>.json; unknown/unreadable stays available."""

    available: bool
    reason: str | None = None
    resets_at: datetime | None = None
    # What judged it unavailable: T3's own cache, a user freeze, or the tray's quota snapshot.
    by: Literal["t3", "frozen", "quota"] | None = None


_UNKNOWN = InstanceAvailability(available=True)


@dataclass(frozen=True)
class InstanceModels:
    """The models one T3 instance lists, by the driver that runs them."""

    driver: str
    slugs: frozenset[str]


def _safe_cache_path(home: Path, instance: str) -> Path | None:
    if (
        not instance
        or len(instance) > 200
        or instance in (".", "..")
        or "/" in instance
        or "\\" in instance
        or "\x00" in instance
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in instance)
        or Path(instance).name != instance
    ):
        return None
    caches_dir = home / "caches"
    candidate = caches_dir / f"{instance}.json"
    if candidate.parent != caches_dir:
        return None
    try:
        resolved_dir = caches_dir.resolve()
        resolved_file = candidate.resolve()
    except OSError:
        return None
    if resolved_file.parent != resolved_dir:
        return None
    return resolved_file


def _quota_block(
    raw: dict[object, object], model: str, now: datetime
) -> InstanceAvailability | None:
    spent = exhausted_windows(raw.get("driver"), raw.get("usageLimits"), model, now)
    if not spent:
        return None
    names = ", ".join(sorted({window.id for window in spent}))
    resets = [window.resets_at for window in spent if window.resets_at is not None]
    return InstanceAvailability(
        available=False,
        reason=f"quota exhausted ({names})",
        # Every full window must reset first; one without a reset time leaves it unknown.
        resets_at=max(resets) if len(resets) == len(spent) else None,
    )


def format_utc(moment: datetime) -> str:
    """Format a UTC datetime as RFC 3339 with Z suffix."""
    return moment.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _bounded_text(path: Path) -> str | None:
    if not path.is_file() or path.stat().st_size > _MAX_CACHE_BYTES:
        return None
    return path.read_text(encoding="utf-8")


def _read_bounded_dict(path: Path) -> dict[object, object] | None:
    try:
        text = shared(path, _bounded_text)
        if text is None:
            return None
        loaded = cast(object, json.loads(text))
    except (OSError, ValueError, RecursionError):
        return None
    return cast(dict[object, object], loaded) if isinstance(loaded, dict) else None


def _parse_timestamp(raw: object) -> float | None:
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            moment = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
        except ValueError:
            return None
        return moment.timestamp() if moment.tzinfo is not None else None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        value = float(raw)
        if not math.isfinite(value) or value <= 0.0:
            return None
        return value / 1000.0 if value > 1e11 else value
    return None


@dataclass(frozen=True)
class _HomeState:
    """Per-request read-only snapshot of T3 settings, runtime start time, and newest cache time."""

    provider_instances: dict[str, bool | None]
    runtime_started_at: float | None
    latest_checked_at: float | None
    drivers: dict[str, str]
    homes: dict[str, str]


def _load_home_state(home: Path) -> _HomeState:
    provider_instances: dict[str, bool | None] = {}
    drivers: dict[str, str] = {}
    homes: dict[str, str] = {}
    settings = _read_bounded_dict(home / "userdata" / "settings.json")
    if settings is not None:
        raw_instances = settings.get("providerInstances")
        if isinstance(raw_instances, dict):
            for key, entry in cast(dict[object, object], raw_instances).items():
                if not isinstance(key, str) or not key or key != key.strip():
                    continue
                enabled: bool | None = None
                if isinstance(entry, dict):
                    entry = cast(dict[object, object], entry)
                    raw_enabled = entry.get("enabled")
                    if isinstance(raw_enabled, bool):
                        enabled = raw_enabled
                    if isinstance(driver := entry.get("driver"), str) and driver:
                        drivers[key] = driver
                    config = entry.get("config")
                    path = (
                        cast(dict[object, object], config).get("homePath")
                        if isinstance(config, dict)
                        else None
                    )
                    if isinstance(path, str) and path.strip():
                        homes[key] = path.strip()
                provider_instances[key] = enabled

    runtime = _read_bounded_dict(home / "userdata" / "server-runtime.json")
    runtime_started_at = _parse_timestamp(runtime.get("startedAt")) if runtime is not None else None

    latest_checked_at: float | None = None
    caches_dir = home / "caches"
    try:
        resolved_dir = caches_dir.resolve()
        entries = list(caches_dir.iterdir())
    except OSError:
        resolved_dir = None
        entries = []
    if resolved_dir is not None:
        for entry in entries:
            if entry.suffix != ".json":
                continue
            try:
                resolved_file = entry.resolve()
            except OSError:
                continue
            if resolved_file.parent != resolved_dir:
                continue
            raw = _read_bounded_dict(resolved_file)
            if raw is None:
                continue
            if not isinstance(raw.get("instanceId"), str) or not isinstance(raw.get("driver"), str):
                continue
            ts = _parse_timestamp(raw.get("checkedAt"))
            if ts is not None and (latest_checked_at is None or ts > latest_checked_at):
                latest_checked_at = ts

    return _HomeState(
        provider_instances=provider_instances,
        runtime_started_at=runtime_started_at,
        latest_checked_at=latest_checked_at,
        drivers=drivers,
        homes=homes,
    )


def _load(instance: str, home: Path | None) -> dict[object, object] | None:
    path = _safe_cache_path(t3_home() if home is None else home, instance)
    if path is None:
        return None
    return _read_bounded_dict(path)


def instance_models(instance: str, *, home: Path | None = None) -> InstanceModels | None:
    """The instance's driver and the model slugs it lists; None when either is unknown."""
    data = _load(instance, home)
    if data is None:
        return None
    driver, models = data.get("driver"), data.get("models")
    if not isinstance(driver, str) or not isinstance(models, list):
        return None
    slugs = {
        slug
        for entry in cast(list[object], models)
        if isinstance(entry, dict)
        and isinstance(slug := cast(dict[object, object], entry).get("slug"), str)
        and slug
    }
    return InstanceModels(driver=driver, slugs=frozenset(slugs))


def _real_dir(path: str) -> str:
    return accounts.normal_dir(os.path.realpath(os.path.expanduser(path)))


def _account_of(
    instance: str, driver: str | None, state: _HomeState
) -> tuple[str, str | None] | None:
    """The AgentNave CLI and account an instance spends the quota of; None when unknown.

    An instance with a configured home is the account whose directory that is (the default one
    included); without one, only the default instance is known: the CLI's default account."""
    driver = driver or state.drivers.get(instance) or instance
    provider = DRIVER_PROVIDERS.get(driver)
    if provider is None:
        return None
    home = state.homes.get(instance)
    if home is None:
        return (provider, None) if instance == driver else None
    from agentnave.adapters import get_adapter

    wanted = _real_dir(home)
    try:
        default = accounts.home_of(get_adapter(provider), None)
        document = accounts.read_accounts()
    except ValueError:
        return None
    for found in document.accounts if document is not None else ():
        if found.provider == provider and _real_dir(found.dir) == wanted:
            return provider, found.id
    if default is not None and _real_dir(default) == wanted:
        return provider, None
    return None


def _check_with_state(
    instance: str,
    model: str,
    resolved_home: Path,
    state: _HomeState,
    moment: datetime,
) -> InstanceAvailability:
    data = _load(instance, resolved_home)
    verdict = _cache_verdict(instance, model, data, state, moment)
    if not verdict.available:
        return replace(verdict, by="t3")
    # T3 says it can run or does not know: the tray's snapshot may still know it is spent.
    listed = data.get("driver") if data is not None else None
    driver = (listed if isinstance(listed, str) else None) or state.drivers.get(instance)
    target = _account_of(instance, driver, state)
    # A freeze of the whole CLI holds even when the instance's account is unknown.
    provider = DRIVER_PROVIDERS.get(driver or instance, driver or instance)
    account = target[1] if target is not None else None
    if stopped := provider_health.frozen(provider_health.active(), provider, model, account):
        name, entry = stopped
        return InstanceAvailability(
            available=False,
            reason=provider_health.reason(provider, entry, name, account=account),
            resets_at=datetime.fromisoformat(cast(str, entry["until"])),
            by="frozen",
        )
    if target is None:
        return verdict
    block = quota_snapshot.blocking(None, target[0], target[1], model, now=moment)
    if block is None:
        return verdict
    return InstanceAvailability(
        available=False, reason=block.reason, resets_at=block.resets_at, by="quota"
    )


def _cache_verdict(
    instance: str,
    model: str,
    data: dict[object, object] | None,
    state: _HomeState,
    moment: datetime,
) -> InstanceAvailability:
    if state.provider_instances.get(instance) is False:
        return InstanceAvailability(available=False, reason="instance is disabled")
    if data is None:
        return _UNKNOWN
    if data.get("enabled") is False:
        return InstanceAvailability(available=False, reason="instance is disabled")
    if data.get("installed") is False:
        return InstanceAvailability(available=False, reason="provider is not installed")
    status = data.get("status")
    if isinstance(status, str) and status in _EXCLUDED_STATUSES:
        return InstanceAvailability(available=False, reason=f"instance status is {status}")
    auth = data.get("auth")
    if isinstance(auth, dict):
        auth_status = cast(dict[object, object], auth).get("status")
        if isinstance(auth_status, str) and auth_status == "unauthenticated":
            return InstanceAvailability(available=False, reason="instance is unauthenticated")
    driver = data.get("driver")
    checked_at = _parse_timestamp(data.get("checkedAt"))
    removed_custom = (
        bool(state.provider_instances)
        and isinstance(driver, str)
        and bool(driver)
        and instance != driver
        and instance not in state.provider_instances
    )
    runtime_settled = (
        state.runtime_started_at is not None
        and state.latest_checked_at is not None
        and state.latest_checked_at >= state.runtime_started_at + _RUNTIME_REFRESH_GRACE_SECS
    )
    missed_startup = (
        runtime_settled
        and state.runtime_started_at is not None
        and checked_at is not None
        and checked_at < state.runtime_started_at
    )
    # T3 stops polling healthy instances after its startup check, so one checked since the
    # running server started is current however long ago that was.
    checked_since_start = (
        state.runtime_started_at is not None
        and checked_at is not None
        and checked_at >= state.runtime_started_at
    )
    aged_out = (
        not checked_since_start
        and state.latest_checked_at is not None
        and checked_at is not None
        and (state.latest_checked_at - checked_at) > _STALE_AFTER_SECS
    )
    if removed_custom or missed_startup or aged_out:
        return InstanceAvailability(available=False, reason="instance is no longer listed in T3")
    quota = _quota_block(data, model, moment)
    if quota is not None:
        return quota
    return _UNKNOWN


def probe_for(
    home: Path | None = None,
    *,
    now: datetime | None = None,
) -> Callable[[str, str], InstanceAvailability]:
    """Return a single-request probe reusing one read of T3 settings, runtime, and cache times."""
    resolved_home = t3_home() if home is None else home
    state = _load_home_state(resolved_home)
    moment = datetime.now(UTC) if now is None else now.astimezone(UTC)

    def probe(instance: str, model: str) -> InstanceAvailability:
        return _check_with_state(instance, model, resolved_home, state, moment)

    return probe
