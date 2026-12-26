"""Safe model name & effort formatting aligned with AgentNave's official model mappings."""

from __future__ import annotations

import re
from collections.abc import Collection

from agentnave.naming import MODEL_FAMILIES, UNKNOWN_MODEL

# Official Antigravity thought_level values (aligned with apps/tray/ui/common.js & detect/probe.rs).
ANTIGRAVITY_EFFORT_LEVELS = ("minimal", "low", "medium", "high", "xhigh")
_AGY_LEVEL_RE = re.compile(r"-(minimal|low|medium|high|xhigh)$", re.IGNORECASE)

# Reuse canonical family spellings from naming.MODEL_FAMILIES (skip Claude handled separately,
# and IDs like swe/hunyuan that keep their raw spellings).
_SKIP_FAMILY_FORMAT = frozenset({"claude", "swe", "hunyuan"})
_READABLE_FAMILIES: dict[str, str] = {
    key: display for key, display in MODEL_FAMILIES.items() if key not in _SKIP_FAMILY_FORMAT
}
_AGY_OFFICIAL_PREFIXES = ("gemini-", "claude-", "gpt-")
_CLAUDE_BARE_RE = re.compile(r"^(opus|sonnet|haiku|fable)$", re.IGNORECASE)
_CLAUDE_MODERN_RE = re.compile(r"^claude-([a-z]+)-(\d+)(?:[-.](\d+))?$", re.IGNORECASE)
_CLAUDE_OLDER_RE = re.compile(r"^claude-(\d+)(?:[-.](\d+))?-([a-z]+)$", re.IGNORECASE)
_FAMILY_RE = re.compile(r"^([a-z]+)([\w.-]*)$", re.IGNORECASE)
_CONTEXT_RE = re.compile(r"\[\d+[km]\]$", re.IGNORECASE)
_DATE_RE = re.compile(r"-20\d{6}$")


def _upper_first(word: str) -> str:
    return word[0].upper() + word[1:] if word else ""


def _strip_route(model: str) -> str:
    return model.rsplit("/", 1)[-1] if "/" in model else model


def _is_official_antigravity_base(base: str, known_models: Collection[str]) -> bool:
    """True only when `base` belongs to Antigravity's official model families or configured list."""
    leaf = _strip_route(base).strip().lower()
    if not leaf:
        return False
    if any(
        leaf.startswith(prefix) and len(leaf) > len(prefix) for prefix in _AGY_OFFICIAL_PREFIXES
    ):
        return True
    if not known_models:
        return False
    known_leaves = {_strip_route(item).strip().lower() for item in known_models if item}
    return leaf in known_leaves


def split_model_and_effort(
    provider: str,
    model: str | None,
    effort: str | None,
    *,
    known_models: Collection[str] = (),
) -> tuple[str, str | None]:
    """Separate base model ID and effort level without guessing on arbitrary names.

    - If `effort` is already explicitly known (from config or runtime `session_model`), keep it
      and strip a redundant trailing `-{effort}` on Antigravity combined slugs.
    - If `effort` is missing on Antigravity, split trailing `-(minimal|low|medium|high|xhigh)`
      only when the base matches an official Antigravity model family or configured model entry.
    - On all other providers, never strip suffixes from the model ID (e.g. `-max` is part of the
      model name).
    """
    raw_model = (model or "").strip()
    clean_effort = (effort or "").strip() or None
    if not raw_model:
        return "", clean_effort
    if provider != "antigravity":
        return raw_model, clean_effort
    if clean_effort is not None:
        suffix = f"-{clean_effort.lower()}"
        if raw_model.lower().endswith(suffix) and len(raw_model) > len(suffix):
            return raw_model[: -len(suffix)], clean_effort
        return raw_model, clean_effort
    match = _AGY_LEVEL_RE.search(raw_model)
    if match is None:
        return raw_model, None
    base = raw_model[: match.start()]
    level = match.group(1).lower()
    if _is_official_antigravity_base(base, known_models):
        return base, level
    return raw_model, None


def readable_model_name(model: str | None) -> str:
    """Human-readable model name aligned with `apps/tray/ui/common.js::readableModel`."""
    raw = (model or "").strip()
    if not raw:
        return UNKNOWN_MODEL
    leaf = _strip_route(raw)
    bare = _DATE_RE.sub("", _CONTEXT_RE.sub("", leaf))
    if _CLAUDE_BARE_RE.fullmatch(bare):
        return _upper_first(bare.lower())
    modern = _CLAUDE_MODERN_RE.fullmatch(bare)
    if modern:
        family, major, minor = modern.groups()
        ver = f"{major}.{minor}" if minor else major
        return f"{_upper_first(family.lower())} {ver}"
    older = _CLAUDE_OLDER_RE.fullmatch(bare)
    if older:
        major, minor, family = older.groups()
        ver = f"{major}.{minor}" if minor else major
        return f"{_upper_first(family.lower())} {ver}"
    match = _FAMILY_RE.fullmatch(bare)
    if match:
        family, rest = match.groups()
        display = _READABLE_FAMILIES.get(family.lower())
        if display and rest:
            sep = "-" if family.lower() in ("gpt", "glm") else " "
            parts = [_upper_first(part) for part in rest.split("-")]
            return display + sep.join(parts)
    return leaf
