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
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path

from agentnave.accounts import Account, AccountsFile
from agentnave.dream_ledger import sanitize_audit_text
from agentnave.members import SettingsFileError, read_memory_settings
from agentnave.read_snapshot import read_utf8, shared

MAX_GLOBAL_RULES_CHARS = 8_000
_MAX_RULE_FILE_BYTES = 256 * 1024
TRUNCATION_NOTE = "（全局规则较长，已按上限截断，其余未展示）"

_MANAGED_MARKER = re.compile(
    r"<!--\s*AGENTNAVE(:MEMORY)?:(START|END)\s*-->",
    re.IGNORECASE,
)
_HTML_COMMENT_LINE = re.compile(r"^\s*<!--.*?-->\s*$")
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_EXTRA_SECRET = re.compile(
    # Credential-like assignments: `KEY=…`, `TOKEN: …`, `X_TOKEN=…`, `"api_key": "…"`.
    r"(?i:\b(?:[A-Za-z0-9]+[_-])*(?:api[_-]?key|key|token|secret|password|passwd|pwd|credentials?)"
    r"\b[\"']?\s*[:=：]\s*\S+|(?:密码|口令|验证码|密钥)\s*[:=：]\s*\S+)"
    r"|\bAKIA[0-9A-Z]{16}\b|\bxox[abprs]-[A-Za-z0-9-]{10,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
    r"|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"
)
# `scheme://user:pass@host`: keep the scheme and host, drop the credentials.
_URL_CREDENTIALS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@")
# Whole private key blocks; an unclosed block is redacted to the end of the file.
_PRIVATE_KEY_BLOCK = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)",
    re.DOTALL,
)
# Home directories whose user name may contain spaces (`/Users/Alice Smith/…`); the generic
# path redaction stops at whitespace and would leak the rest of the name.
_HOME_PATH = re.compile(
    r"(?:(?<![A-Za-z0-9_.:/-])/(?:Users|home)/"
    r"|(?<![A-Za-z0-9])[A-Za-z]:[\\/]+(?:Users|Documents and Settings)[\\/]+)"
    r"(?:[^/\\\n\"'`<>|]{0,63}[^\s/\\\"'`<>|](?=[/\\])|[^\s/\\\"'`,;)>}\]]+)"
    r"[^\s\"'`,;)>}\]]*",
    re.IGNORECASE,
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


_SKIP_ERRORS = (OSError, RuntimeError, ValueError)
# One rule source: how to find its root folder, the file names to look for, first match only.
_RuleGroup = tuple[Callable[[], Path], Sequence[str], bool]


def _absolute(raw: str) -> Path:
    expanded = Path(raw).expanduser()
    if not expanded.is_absolute():
        raise ValueError(f"not an absolute path: {raw!r}")
    return expanded


def _env_root(env: Mapping[str, str], var: str, default: Path) -> Path:
    """The folder a host variable points to, or `default` when unset.

    A set but unusable value raises so the host is skipped rather than read from `default`.
    """
    raw = env.get(var, "").strip()
    return _absolute(raw) if raw else default


def _fixed(path: Path) -> Path:
    return path


def _codex_profile_dir(home: Path, key: str) -> Path:
    """Resolve a `codex@<folder>` row: absolute, `~/…`, or relative to home like the tray."""
    folder = key.removeprefix("codex@").strip()
    if not folder:
        raise ValueError("empty codex folder")
    raw = Path(folder).expanduser()
    return raw if raw.is_absolute() else home / raw


def _existing_regular(path: Path) -> Path | None:
    try:
        info = path.stat()
    except (OSError, ValueError):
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


def _claude_accounts(data_root: Path) -> list[Account]:
    path = data_root / "accounts.json"
    try:
        if not path.is_file():
            return []
        accounts = AccountsFile.model_validate(json.loads(shared(path, read_utf8))).accounts
    except (OSError, ValueError):
        return []
    return [account for account in accounts if account.provider == "claude"]


def _host_groups(
    boss: str,
    home: Path,
    env: Mapping[str, str],
    enabled: set[str],
    claude_accounts: Sequence[Account],
) -> list[_RuleGroup]:
    """Rule sources of one host, following the tray's row split (`apps/tray/src/hosts/split.rs`).

    `claude` reads `CLAUDE_CONFIG_DIR` (default `~/.claude`), `claude-desktop` only `~/.claude`,
    `claude@<id>` a non-clean named account and `codex@<folder>` that Codex folder. Every other
    host reads its default files only when its bare row is on; its `@` variants are not read.
    """
    claude_md = ("CLAUDE.md",)
    if boss == "claude":
        groups: list[_RuleGroup] = []
        if "claude" in enabled:
            groups.append(
                (partial(_env_root, env, "CLAUDE_CONFIG_DIR", home / ".claude"), claude_md, False)
            )
        if "claude-desktop" in enabled:
            groups.append((partial(_fixed, home / ".claude"), claude_md, False))
        for account in claude_accounts:
            if account.kind != "clean" and f"claude@{account.id}" in enabled:
                groups.append((partial(_absolute, account.dir), claude_md, False))
        return groups
    if boss == "codex":
        groups = []
        if "codex" in enabled:
            groups.append(
                (partial(_env_root, env, "CODEX_HOME", home / ".codex"), _CODEX_RULE_NAMES, True)
            )
        for key in sorted(enabled):
            if key.startswith("codex@"):
                groups.append((partial(_codex_profile_dir, home, key), _CODEX_RULE_NAMES, True))
        return groups
    if boss not in enabled:
        return []
    if boss == "codebuddy":
        return [(partial(_fixed, home / ".codebuddy"), ("CODEBUDDY.md",), False)]
    if boss == "workbuddy":
        return [(partial(_fixed, home / ".workbuddy"), ("CODEBUDDY.md",), False)]
    if boss == "grok":
        return [(partial(_fixed, home / ".grok"), _GROK_RULE_NAMES, False)]
    if boss == "antigravity":
        gemini = home / ".gemini"
        return [
            (partial(_fixed, gemini), _AGY_RULE_NAMES, False),
            (partial(_fixed, gemini / "config"), _AGY_RULE_NAMES, False),
        ]
    if boss == "pi":
        pi_default = home / ".pi" / "agent"
        return [(partial(_env_root, env, "PI_CODING_AGENT_DIR", pi_default), _PI_RULE_NAMES, True)]
    if boss == "deepseek":
        return [
            (partial(_fixed, home / ".dsh"), ("AGENTS.md",), False),
            (partial(_env_root, env, "DSH_AGENTS_HOME", home / ".agents"), ("AGENTS.md",), False),
        ]
    if boss == "zcode":
        return [(partial(_fixed, home / ".zcode"), ("AGENTS.md",), False)]
    if boss == "hermes":
        return [(partial(_env_root, env, "HERMES_HOME", home / ".hermes"), ("SOUL.md",), False)]
    return []


def _blocked_dirs(
    home: Path, apps: Mapping[str, bool], claude_accounts: Sequence[Account]
) -> set[Path]:
    """Real folders never read: clean Claude accounts and `codex@<folder>` rows switched off."""
    raw: list[Callable[[], Path]] = [
        partial(_absolute, account.dir) for account in claude_accounts if account.kind == "clean"
    ]
    raw += [
        partial(_codex_profile_dir, home, key)
        for key, on in apps.items()
        if on is False and key.startswith("codex@")
    ]
    blocked: set[Path] = set()
    for root_of in raw:
        try:
            blocked.add(root_of().resolve())
        except _SKIP_ERRORS:
            continue
    return blocked


def _collect_rule_files(
    data_root: Path, home: Path, env: Mapping[str, str], apps: Mapping[str, bool]
) -> list[Path]:
    enabled = {key for key, on in apps.items() if on is True}
    wants_accounts = any(key.startswith("claude") for key in enabled)
    claude_accounts = _claude_accounts(data_root) if wants_accounts else []
    blocked = _blocked_dirs(home, apps, claude_accounts)
    found: list[Path] = []
    seen_files: set[tuple[int, int] | str] = set()
    for boss in _HOST_ORDER:
        for root_of, names, first_only in _host_groups(boss, home, env, enabled, claude_accounts):
            # A bad path or unreadable entry only skips this source, never the whole dream.
            try:
                root = root_of()
                if root.resolve() in blocked:
                    continue
                files = [root / name for name in names]
                for hit in _first_existing(files) if first_only else _all_existing(files):
                    if hit.resolve().parent in blocked:
                        continue
                    ident = _file_identity(hit)
                    if ident not in seen_files:
                        seen_files.add(ident)
                        found.append(hit)
            except _SKIP_ERRORS:
                continue
    return found


def strip_managed_blocks(text: str) -> str:
    """Remove AgentNave-managed orchestration and memory blocks from a global rules file.

    Markers are case-insensitive and a block closes only on an END of its own kind (nested
    blocks close innermost first). An unclosed block cuts the rest of the text so injected
    memory or rules never echo back; a stray END marker is dropped.
    """
    out: list[str] = []
    pos = 0
    stack: list[str] = []
    for match in _MANAGED_MARKER.finditer(text):
        kind = (match.group(1) or "").upper()
        is_start = match.group(2).upper() == "START"
        if not stack:
            out.append(text[pos : match.start()])
            pos = match.end()
            if is_start:
                stack.append(kind)
            continue
        if is_start:
            stack.append(kind)
        elif stack[-1] == kind:
            stack.pop()
            if not stack:
                out.append("\n")
                pos = match.end()
    if stack:
        return "".join(out)
    out.append(text[pos:])
    return "".join(out)


def _sanitize_rule_line(line: str) -> str:
    cleaned = _URL_CREDENTIALS.sub(r"\1[redacted-secret]@", line)
    cleaned = _EXTRA_SECRET.sub("[redacted-secret]", cleaned)
    cleaned = _HOME_PATH.sub("[local-path]", cleaned)
    cleaned = sanitize_audit_text(cleaned)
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
            closed = False
            while idx < len(lines):
                cur = lines[idx]
                block.append(_sanitize_rule_line(cur.rstrip()))
                idx += 1
                close = cur.strip()
                if close and set(close) == {fence_char} and len(close) >= fence_len:
                    closed = True
                    break
            if not closed:
                # An unclosed source fence must not swallow later rules or the prompt's tags.
                block.append(fence_match.group(1))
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
    except (OSError, ValueError):
        pass
    try:
        return str(path.resolve())
    except _SKIP_ERRORS:
        return str(path)


def _closing_fence(text: str) -> str | None:
    """The fence that closes a code block still open at the end of `text`, if any."""
    open_fence: str | None = None
    for line in text.splitlines():
        if open_fence is None:
            if match := _FENCE.match(line):
                open_fence = match.group(1)
            continue
        close = line.strip()
        if close and set(close) == {open_fence[0]} and len(close) >= len(open_fence):
            open_fence = None
    return open_fence


def _render(units: Sequence[str], truncated: bool) -> str:
    """Join units, close any code block left open, then append the truncation note."""
    text = "\n".join(units).strip()
    if not text:
        return ""
    if fence := _closing_fence(text):
        text = f"{text}\n{fence}"
    return f"{text}\n{TRUNCATION_NOTE}" if truncated else text


def _fit(units: Sequence[str], max_chars: int) -> str:
    """Render whole units within `max_chars`; the note and any closing fence fit inside it."""
    if sum(len(unit) + 1 for unit in units) - 1 <= max_chars:
        full = _render(units, False)
        if len(full) <= max_chars:
            return full
    body: list[str] = []
    for unit in units:
        if len(_render([*body, unit], True)) > max_chars:
            break
        body.append(unit)
    if not body and units:
        # Not even the first unit fits: keep its head, shrinking until the closing fence fits too.
        budget = max_chars - len(TRUNCATION_NOTE) - 1
        while budget > 0:
            piece = units[0][:budget].rstrip()
            over = len(_render([piece], True)) - max_chars
            if over <= 0:
                body = [piece]
                break
            budget -= over
    return _render(body, True)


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
    if not any(on is True for on in mem_settings.apps.values()):
        return None

    eff_home = home if home is not None else Path.home()
    eff_env = os.environ if env is None else env
    candidate_paths = _collect_rule_files(data_root, eff_home, eff_env, mem_settings.apps)

    seen_file_hashes: set[str] = set()
    seen_units: set[str] = set()
    collected: list[str] = []
    for path in candidate_paths:
        try:
            raw = path.read_bytes().decode("utf-8", errors="replace")
        except (OSError, ValueError):
            continue
        stripped = strip_managed_blocks(raw)
        stripped = _PRIVATE_KEY_BLOCK.sub("[redacted-secret]", stripped).strip()
        if not stripped:
            continue
        file_hash = hashlib.sha256(_norm_key(stripped).encode("utf-8")).hexdigest()
        if file_hash in seen_file_hashes:
            continue
        seen_file_hashes.add(file_hash)
        collected.extend(_extract_unique_units(stripped, seen_units))

    return _fit(collected, max_chars) or None
