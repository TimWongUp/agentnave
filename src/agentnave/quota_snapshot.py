"""The tray's quota snapshot `quota.json`, read only: a full window that resets later stops new
work on that account (ADR-0150).

The tray writes the file whenever an account's quota query returns; nothing here writes it. A
missing, unreadable or unknown file is no snapshot, so behaviour stays as without one.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from agentnave import accounts, provider_health
from agentnave.read_snapshot import shared

QUOTA_FILE = "quota.json"
_MAX_BYTES = 1024 * 1024
_WINDOW_NAMES = {300: "5-hour", 1440: "daily", 10080: "weekly", 43200: "monthly"}


@dataclass(frozen=True)
class QuotaBlock:
    """Why a candidate is out of quota and when it is free again."""

    resets_at: datetime
    reason: str


@dataclass(frozen=True)
class _Window:
    group: str | None
    minutes: int
    model: str | None
    used: float
    resets_at: datetime | None


type _Accounts = dict[tuple[str, str | None], tuple[datetime, tuple[_Window, ...]]]


def _moment(raw: object) -> datetime | None:
    if not isinstance(raw, int) or isinstance(raw, bool) or raw <= 0:
        return None
    try:
        return datetime.fromtimestamp(raw / 1000, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _window(group: str | None, raw: object) -> _Window | None:
    if not isinstance(raw, dict):
        return None
    item = cast(dict[str, Any], raw)
    minutes, model, used = item.get("minutes"), item.get("model"), item.get("used_percent")
    if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes <= 0:
        return None
    if model is not None and (not isinstance(model, str) or not model):
        return None
    if not isinstance(used, (int, float)) or isinstance(used, bool) or not math.isfinite(used):
        return None
    return _Window(group, minutes, model, float(used), _moment(item.get("resets_at")))


def _accounts(document: object) -> _Accounts:
    if not isinstance(document, dict):
        return {}
    document = cast(dict[str, Any], document)
    if type(document.get("version")) is not int or document["version"] != 1:
        return {}
    listed = document.get("accounts")
    result: _Accounts = {}
    for raw in cast(list[object], listed) if isinstance(listed, list) else []:
        if not isinstance(raw, dict):
            continue
        item = cast(dict[str, Any], raw)
        provider, account = item.get("provider"), item.get("account")
        checked_at, groups = _moment(item.get("checked_at")), item.get("groups")
        if not isinstance(provider, str) or not provider or checked_at is None:
            continue
        if account is not None and (not isinstance(account, str) or not account):
            continue
        windows: list[_Window] = []
        for group in cast(list[object], groups) if isinstance(groups, list) else []:
            if not isinstance(group, dict):
                continue
            group = cast(dict[str, Any], group)
            name, raw_windows = group.get("name"), group.get("windows")
            if not isinstance(raw_windows, list):
                continue
            label = name if isinstance(name, str) and name else None
            windows.extend(
                window
                for entry in cast(list[object], raw_windows)
                if (window := _window(label, entry)) is not None
            )
        result[provider, account] = (checked_at, tuple(windows))
    return result


def read(root: Path) -> _Accounts:
    """Each account's check time and windows; empty when there is no usable snapshot."""
    try:
        text = shared(root / QUOTA_FILE, _bounded_text)
        return _accounts(json.loads(text)) if text is not None else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _bounded_text(path: Path) -> str | None:
    if not path.is_file() or path.stat().st_size > _MAX_BYTES:
        return None
    return path.read_text(encoding="utf-8")


def _token(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def _covers(provider: str, window: _Window, model: str | None) -> bool:
    """Whether a full window stops this model; unknown is never stopped."""
    if window.model is not None:
        # The tray names a model window by the CLI's display name ("Opus", "GPT-5.3-Codex-Spark").
        named = _token(window.model)
        return model is not None and bool(named) and named in _token(model)
    if provider == "antigravity":
        # Antigravity meters model families apart, one group each; the group name is the family's.
        group = provider_health.quota_group(provider, model) if model else None
        return (
            group is not None and window.group is not None and group.lower() == window.group.lower()
        )
    if provider == "codex" and model is not None:
        # A model on a third-party route bills elsewhere, not on the account's own windows.
        return provider_health.quota_group(provider, model) is not None
    return True


def _window_name(minutes: int) -> str:
    return _WINDOW_NAMES.get(minutes) or f"{minutes}-minute"


def _format(moment: datetime) -> str:
    return moment.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def blocking(
    root: Path | None,
    provider: str,
    account: str | None,
    model: str | None,
    *,
    now: datetime | None = None,
) -> QuotaBlock | None:
    """The snapshot window that stops this candidate now, or None when it may run."""
    from agentnave.members import data_root

    base = data_root() if root is None else root
    # A clean account spends its original's quota (ADR-0144).
    owner = accounts.quota_account(provider, account)
    found = read(base).get((provider, owner))
    if found is None:
        return None
    checked_at, windows = found
    cleared = provider_health.quota_cleared(base, provider, owner, model)
    if cleared is not None and checked_at <= cleared:
        return None
    moment = datetime.now(UTC) if now is None else now
    full = [
        window
        for window in windows
        if window.used >= 100
        and window.resets_at is not None
        and window.resets_at > moment
        and _covers(provider, window, model)
    ]
    if not full:
        return None
    # Every full window has to reset before the candidate runs again.
    last = max(full, key=lambda window: cast(datetime, window.resets_at))
    resets_at = cast(datetime, last.resets_at)
    return QuotaBlock(
        resets_at=resets_at,
        reason=f"quota exhausted ({_window_name(last.minutes)}) until {_format(resets_at)}",
    )
