"""Read-only global rules collector for general memory dreaming.

Reads user-written global rule files for host apps explicitly enabled in `settings.memory.apps`,
strips AgentNave-managed orchestration/memory blocks, deduplicates shared rules across hosts,
redacts secrets and local paths, and caps output to a strict character budget so dreaming can
avoid proposing duplicate preferences already covered by global rules.

Strictly read-only: never writes files and introduces no process-local volatile state.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path

from agentnave.accounts import AccountsFile
from agentnave.dream_ledger import sanitize_audit_text
from agentnave.members import SettingsFileError, read_memory_settings
from agentnave.read_snapshot import read_utf8, shared

MAX_GLOBAL_RULES_CHARS = 8_000
_MAX_RULE_FILE_BYTES = 256 * 1024
TRUNCATION_NOTE = "（全局规则较长，已按上限截断，其余未展示）"

_MANAGED_BLOCK = re.compile(
    r"<!--\s*AGENTNAVE(?::MEMORY)?:START\s*-->.*?<!--\s*AGENTNAVE(?::MEMORY)?:END\s*-->",
    re.DOTALL,
)
_UNCLOSED_MANAGED_START = re.compile(r"<!--\s*AGENTNAVE(?::MEMORY)?:START\s*-->", re.DOTALL)
_HTML_COMMENT_LINE = re.compile(r"^\s*<!--.*?-->\s*$")
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_EXTRA_SECRET = re.compile(
    r"(?i:password|passwd|api[_-]?key|access[_-]?token|secret|密码|口令|验证码)\s*[:=：]\s*\S{4,}"
    r"|\bAKIA[0-9A-Z]{16}\b|\bxox[abprs]-[A-Za-z0-9-]{10,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
)
_TAG_ESCAPE = re.compile(r"<(/?\s*global_rules\b)", re.IGNORECASE)

_GROK_RULE_NAMES = (
    "Agents.md",
    "Claude.md",
    "CLAUDE.md",
    "CLAUDE.local.md",
    "AGENT.md",
    "AGENTS.md",
)
_PI_RULE_NAMES = ("AGENTS.override.md", "AGENTS.md", "AGENTS.MD", "CLAUDE.md", "CLAUDE.MD")
_CODEX_RULE_NAMES = ("AGENTS.override.md", "AGENTS.md")
_AGY_RULE_NAMES = ("GEMINI.md", "AGENTS.md")
_HOST_ORDER = (
    "claude",
    "codex",
    "antigravity",
    "grok",
    "codebuddy",
    "workbuddy",
    "pi",
    "deepseek",
    "hermes",
    "zcode",
)


def _env_path(env: Mapping[str, str], var: str) -> Path | None:
    raw = env.get(var, "").strip()
    if not raw:
        return None
    expanded = Path(raw).expanduser()
    return expanded if expanded.is_absolute() else None


def _boss_id(row_key: str) -> str:
    if row_key == "claude-desktop":
        return "claude"
    return row_key.partition("@")[0].strip().lower()


def _existing_regular(path: Path) -> Path | None:
    try:
        info = path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_RULE_FILE_BYTES:
        return None
    return path


def _first_existing(paths: Sequence[Path]) -> list[Path]:
    for path in paths:
        hit = _existing_regular(path)
        if hit is not None:
            return [hit]
    return []


def _all_existing(paths: Sequence[Path]) -> list[Path]:
    return [hit for path in paths if (hit := _existing_regular(path)) is not None]


def _host_rule_paths(
    boss: str,
    home: Path,
    env: Mapping[str, str],
    enabled_keys: set[str],
    extra_claude_dirs: Sequence[Path] = (),
    extra_codex_dirs: Sequence[Path] = (),
) -> list[Path]:
    if boss == "claude":
        roots: list[Path] = []
        if "claude" in enabled_keys or "claude-desktop" in enabled_keys:
            if env_dir := _env_path(env, "CLAUDE_CONFIG_DIR"):
                roots.append(env_dir)
            roots.append(home / ".claude")
        roots.extend(extra_claude_dirs)
        return _all_existing([root / "CLAUDE.md" for root in roots])
    if boss == "codex":
        roots: list[Path] = []
        if "codex" in enabled_keys:
            roots.append(_env_path(env, "CODEX_HOME") or (home / ".codex"))
        roots.extend(extra_codex_dirs)
        found: list[Path] = []
        for root in roots:
            found.extend(_first_existing([root / name for name in _CODEX_RULE_NAMES]))
        return found
    if boss == "codebuddy":
        return _all_existing([home / ".codebuddy" / "CODEBUDDY.md"])
    if boss == "workbuddy":
        return _all_existing([home / ".workbuddy" / "CODEBUDDY.md"])
    if boss == "grok":
        grok_root = home / ".grok"
        files = [grok_root / name for name in _GROK_RULE_NAMES]
        return _all_existing(files)
    if boss == "antigravity":
        gemini = home / ".gemini"
        config = gemini / "config"
        return _all_existing(
            [gemini / name for name in _AGY_RULE_NAMES]
            + [config / name for name in _AGY_RULE_NAMES]
        )
    if boss == "pi":
        root = _env_path(env, "PI_CODING_AGENT_DIR") or (home / ".pi" / "agent")
        return _first_existing([root / name for name in _PI_RULE_NAMES])
    if boss == "deepseek":
        shared = _env_path(env, "DSH_AGENTS_HOME") or (home / ".agents")
        return _all_existing([home / ".dsh" / "AGENTS.md", shared / "AGENTS.md"])
    if boss == "zcode":
        return _all_existing([home / ".zcode" / "AGENTS.md"])
    if boss == "hermes":
        root = _env_path(env, "HERMES_HOME") or (home / ".hermes")
        return _all_existing([root / "SOUL.md"])
    return []


def _extra_claude_account_dirs(data_root: Path, enabled_keys: set[str]) -> list[Path]:
    """Include non-clean named Claude account dirs whose `claude@<id>` row is enabled."""
    if not any(key.startswith("claude@") for key in enabled_keys):
        return []
    path = data_root / "accounts.json"
    if not path.is_file():
        return []
    try:
        accounts = AccountsFile.model_validate(json.loads(shared(path, read_utf8)))
    except (OSError, ValueError):
        return []
    dirs: list[Path] = []
    for account in accounts.accounts:
        if account.provider != "claude" or account.kind == "clean":
            continue
        if f"claude@{account.id}" not in enabled_keys:
            continue
        candidate = Path(account.dir).expanduser()
        if candidate.is_absolute():
            dirs.append(candidate)
    return dirs


def _extra_codex_dirs(home: Path, enabled_keys: set[str]) -> list[Path]:
    """Resolve `codex@<folder>` profile directories explicitly enabled in `memory.apps`."""
    dirs: list[Path] = []
    for key in sorted(enabled_keys):
        if not key.startswith("codex@"):
            continue
        folder = key.removeprefix("codex@").strip()
        if not folder:
            continue
        raw = Path(folder).expanduser()
        dirs.append(raw if raw.is_absolute() else home / raw)
    return dirs


def strip_managed_blocks(text: str) -> str:
    """Remove AgentNave-managed orchestration and memory blocks from a global rules file."""
    cleaned = _MANAGED_BLOCK.sub("\n", text)
    # Fail closed on an unclosed managed start marker so injected memory/rules never echo back.
    if match := _UNCLOSED_MANAGED_START.search(cleaned):
        cleaned = cleaned[: match.start()]
    return cleaned


def _sanitize_rule_line(line: str) -> str:
    cleaned = sanitize_audit_text(line)
    cleaned = _EXTRA_SECRET.sub("[redacted-secret]", cleaned)
    cleaned = _TAG_ESCAPE.sub(r"&lt;\1", cleaned)
    return cleaned


def _norm_key(text: str) -> str:
    return " ".join(text.split())


def _extract_unique_units(
    text: str,
    seen_units: set[str],
) -> list[str]:
    """Extract deduplicated rule lines/code blocks while keeping headings only for unseen body."""
    out: list[str] = []
    pending_headings: list[tuple[int, str]] = []
    lines = text.splitlines()
    idx = 0
    while idx < len(lines):
        raw = lines[idx]
        stripped = raw.strip()
        if not stripped or _HTML_COMMENT_LINE.match(raw):
            idx += 1
            continue

        if fence_match := _FENCE.match(raw):
            fence_char = fence_match.group(1)[0]
            fence_len = len(fence_match.group(1))
            block = [_sanitize_rule_line(raw.rstrip())]
            idx += 1
            while idx < len(lines):
                cur = lines[idx]
                block.append(_sanitize_rule_line(cur.rstrip()))
                idx += 1
                close = cur.strip()
                if close and set(close) == {fence_char} and len(close) >= fence_len:
                    break
            unit = "\n".join(block)
            key = _norm_key(unit)
            if key and key not in seen_units:
                seen_units.add(key)
                for _lvl, heading in pending_headings:
                    out.append(heading)
                pending_headings.clear()
                out.append(unit)
            continue

        if heading_match := _HEADING.match(stripped):
            level = len(heading_match.group(1))
            heading_text = _sanitize_rule_line(stripped)
            pending_headings = [item for item in pending_headings if item[0] < level]
            pending_headings.append((level, heading_text))
            idx += 1
            continue

        safe = _sanitize_rule_line(raw.rstrip())
        key = _norm_key(safe)
        if key and key not in seen_units:
            seen_units.add(key)
            for _lvl, heading in pending_headings:
                out.append(heading)
            pending_headings.clear()
            out.append(safe)
        idx += 1

    return out


def _file_identity(path: Path) -> tuple[int, int] | str:
    try:
        st = path.stat()
        if st.st_ino:
            return (st.st_dev, st.st_ino)
    except OSError:
        pass
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


def read_global_rules_reference(
    data_root: Path,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    max_chars: int = MAX_GLOBAL_RULES_CHARS,
) -> str | None:
    """Collect deduplicated user global rules for hosts enabled in `settings.memory.apps`.

    Returns `None` when no memory-enabled host has non-empty user rules or settings are missing.
    """
    if max_chars <= 0:
        return None
    try:
        mem_settings = read_memory_settings(data_root)
    except (SettingsFileError, OSError, ValueError):
        return None
    enabled_keys = {key for key, on in mem_settings.apps.items() if on is True}
    if not enabled_keys:
        return None

    eff_home = home if home is not None else Path.home()
    eff_env = os.environ if env is None else env
    enabled_bosses = {_boss_id(key) for key in enabled_keys}
    ordered_bosses = [b for b in _HOST_ORDER if b in enabled_bosses]
    extra_claude = (
        _extra_claude_account_dirs(data_root, enabled_keys) if "claude" in enabled_bosses else []
    )
    extra_codex = _extra_codex_dirs(eff_home, enabled_keys) if "codex" in enabled_bosses else []

    candidate_paths: list[Path] = []
    seen_files: set[tuple[int, int] | str] = set()
    for boss in ordered_bosses:
        for path in _host_rule_paths(
            boss, eff_home, eff_env, enabled_keys, extra_claude, extra_codex
        ):
            ident = _file_identity(path)
            if ident in seen_files:
                continue
            seen_files.add(ident)
            candidate_paths.append(path)

    seen_file_hashes: set[str] = set()
    seen_units: set[str] = set()
    collected: list[str] = []
    for path in candidate_paths:
        try:
            raw = path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            continue
        stripped = strip_managed_blocks(raw).strip()
        if not stripped:
            continue
        file_hash = hashlib.sha256(_norm_key(stripped).encode("utf-8")).hexdigest()
        if file_hash in seen_file_hashes:
            continue
        seen_file_hashes.add(file_hash)
        collected.extend(_extract_unique_units(stripped, seen_units))

    if not collected:
        return None

    reserve = len(TRUNCATION_NOTE) + 1
    body_lines: list[str] = []
    used = 0
    truncated = False
    for unit in collected:
        sep = 1 if body_lines else 0
        if used + sep + len(unit) > max_chars:
            truncated = True
            # Trim back slightly if needed so the truncation note always fits inside max_chars.
            while body_lines and used + reserve > max_chars:
                removed = body_lines.pop()
                used -= len(removed) + (1 if body_lines else 0)
            if not body_lines:
                budget = max(0, max_chars - reserve)
                if budget > 0:
                    body_lines.append(unit[:budget].rstrip())
            break
        body_lines.append(unit)
        used += sep + len(unit)

    result = "\n".join(body_lines).strip()
    if not result:
        return None
    if truncated:
        return f"{result}\n{TRUNCATION_NOTE}"
    return result
