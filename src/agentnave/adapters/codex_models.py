"""The two names of one Codex model, and which one Codex lists now.

A gateway that takes over Codex (magpie) points `model_catalog_json` at its own catalog, whose
OpenAI models carry a `codex/` prefix; Codex's own `models_cache.json` lists them bare. Both name
one model, and the list flips back when the gateway lets go, so a saved name is spelled the way
the current list spells it. Mirrored by `alias` in apps/tray/src/model_aliases.rs.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import cast

PREFIX = "codex/"


def spellings(model: str) -> tuple[str, ...]:
    """`model` first, then its other spelling; any other `route/model` slug is a different route."""
    if model.startswith(PREFIX) and "/" not in (bare := model[len(PREFIX) :]) and bare:
        return (model, bare)
    if model and "/" not in model:
        return (model, PREFIX + model)
    return (model,)


def official(model: str) -> bool:
    """Whether `model` runs on the official Codex route under either spelling."""
    return "/" not in model or (model.startswith(PREFIX) and len(spellings(model)) == 2)


def _catalog(home: Path) -> Path | None:
    """The catalog `config.toml` names, resolved the way Codex resolves it."""
    try:
        config = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    named = config.get("model_catalog_json")
    if not isinstance(named, str) or not named:
        return None
    for prefix in ("~/", "~\\"):
        if named.startswith(prefix):
            return Path.home() / named[len(prefix) :]
    path = Path(named)
    return path if path.is_absolute() else home / path


def _entries(home: Path) -> dict[str, dict[str, object]] | None:
    """What Codex under `home` lists, by name: its configured catalog, else its own cache; None
    when neither can be read."""
    catalog = _catalog(home)
    text: bytes | None = None
    for path in (*(() if catalog is None else (catalog,)), home / "models_cache.json"):
        try:
            text = path.read_bytes()
            break
        except OSError:
            continue
    if text is None:
        return None
    try:
        loaded = cast(object, json.loads(text.decode("utf-8")))
    except (ValueError, RecursionError):
        return None
    entries = cast(dict[str, object], loaded).get("models") if isinstance(loaded, dict) else None
    if not isinstance(entries, list):
        return None
    listed: dict[str, dict[str, object]] = {}
    for entry in cast(list[object], entries):
        if isinstance(entry, dict):
            fields = cast(dict[str, object], entry)
            name = fields.get("slug") or fields.get("id")
            if isinstance(name, str) and name:
                listed[name] = fields
    return listed


def listed_models(home: Path) -> frozenset[str] | None:
    """The names Codex under `home` lists; None when its list cannot be read."""
    entries = _entries(home)
    return None if entries is None else frozenset(entries)


# The Fast tier's id in the catalog, which is also the value a request carries: Codex maps its own
# setting `fast` to it. `default` is standard speed (ADR-0171).
FAST_TIER = "priority"
STANDARD_TIER = "default"


def fast_models(home: Path) -> frozenset[str] | None:
    """The listed names whose `service_tiers` advertise Fast; None when the list cannot be read."""
    entries = _entries(home)
    if entries is None:
        return None
    names: set[str] = set()
    for name, fields in entries.items():
        tiers = fields.get("service_tiers")
        if isinstance(tiers, list) and any(
            isinstance(tier, dict) and cast(dict[str, object], tier).get("id") == FAST_TIER
            for tier in cast(list[object], tiers)
        ):
            names.add(name)
    return frozenset(names)
