"""Read-only daily session source discovery for general memory dreaming (ADR-0152 §5, ADR-0153).

Collects local client sessions with qualifying activity on a given local date, filtering out
verifiably non-user sessions (AgentNave tasks/meetings, T3 delegated child threads, Claude
subagents, Codex subagents/automations, Grok/DeepSeek/Hermes subagents/cron) while keeping
unverifiable sessions marked as ``"unknown"`` instead of blindly trusting text.

Strictly read-only: never writes to the AgentNave data root, client databases, or memory roots,
and introduces no process-local volatile state.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import closing
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Literal, cast
from urllib.parse import unquote

from agentnave.accounts import AccountsFile, normal_dir
from agentnave.db import NAME as AGN_DB_NAME
from agentnave.dispatch_prompt import TASK_SEPARATOR
from agentnave.dream_ledger import (
    DEFAULT_DREAM_LANG,
    DreamLang,
    normalize_dream_lang,
)
from agentnave.native_sessions import object_dict, parse_json_object, zcode_database
from agentnave.store import BOT_ROOM_HOST
from agentnave.t3 import DELEGATED_THREAD_PREFIX, t3_home
from agentnave.worker_env import without_worker_channel

type Provenance = Literal["user", "unknown"]

_MAX_LINE_BYTES = 4 * 1024 * 1024
_ZSTD_TIMEOUT_SECS = 15

_USER_MARKERS = frozenset({"user", "human", "real_user"})
_NON_USER_MARKERS = frozenset(
    {
        "agent",
        "assistant",
        "system",
        "delegated",
        "delegated_task",
        "subagent",
        "bot",
        "worker",
        "tool",
        "cron",
        "scheduler",
        "schedule",
        "timer",
        "automation",
        "synthetic",
        "memory_consolidation",
        "delegate",
        "delegation",
    }
)
_CODEX_INTERACTIVE_SOURCES = frozenset({"cli", "vscode", "desktop", "tui", "app"})
_HERMES_INTERACTIVE_SOURCES = frozenset(
    {
        "cli",
        "desktop",
        "tui",
        "telegram",
        "discord",
        "slack",
        "whatsapp",
        "web",
        "app",
        "chat",
        "interactive",
        "local",
    }
)
_T3_AUTOMATED_PREFIXES = (
    "[T3 Code: scheduled task ",
    "[T3 Code: the agent in T3 thread ",
    "[T3 Code: this message came through T3 Code's tools",
)
_CODEX_INJECTED_PREFIXES = (
    "<environment_context>",
    "<INSTRUCTIONS>",
    "<permissions",
    "<user_instructions>",
    "# AGENTS.md",
    "<!-- AGENTNAVE:",
    *_T3_AUTOMATED_PREFIXES,
)
_UUID_RE = re.compile(
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)
_DREAM_WORKDIR_PREFIXES = ("agentnave-dream-", "agentnave-sdream-")
_DB_FILE_SUFFIXES = frozenset({".db", ".sqlite", ".sqlite3"})


@dataclass(frozen=True)
class _ScanCtx:
    day: date
    start_day: date
    tz: tzinfo
    excluded_pairs: set[tuple[str, str]]
    t3_excluded_ids: set[str]

    def is_excluded(self, provider: str, session_id: str | None) -> bool:
        if not session_id:
            return False
        return (
            session_id in self.t3_excluded_ids
            or (_norm_provider(provider), session_id) in self.excluded_pairs
        )

    def on_day(self, moment: datetime | None) -> datetime | None:
        if moment is None:
            return None
        local_day = moment.astimezone(self.tz).date()
        return moment if self.start_day <= local_day <= self.day else None

    def mtime_before_day(self, path: Path) -> bool:
        mtime = _file_mtime(path)
        return mtime is not None and mtime.astimezone(self.tz).date() < self.start_day

    def item(
        self,
        item_id: str,
        path: Path,
        provider: str,
        provenance: Provenance,
        moment: datetime,
        **extra: object,
    ) -> dict[str, object]:
        try:
            abs_path = str(path.resolve())
        except OSError:
            abs_path = str(path.absolute())
        entry: dict[str, object] = {
            "id": item_id,
            "path": abs_path,
            "provider": provider,
            "provenance": provenance,
            "time": moment.astimezone(self.tz).isoformat(),
        }
        for key, value in extra.items():
            if value is not None and value != "":
                entry[key] = value
        return entry


def dream_sources(
    root: Path,
    day: date,
    *,
    lookback_days: int = 0,
    min_idle_seconds: int = 0,
    now: datetime | None = None,
) -> list[dict[str, object]]:
    """Return the deduplicated, deterministically sorted session list for general dreaming.

    Args:
        root: AgentNave data root (containing ``agentnave.db``, ``accounts.json``, etc.).
        day: End local calendar date to collect sessions for.
        lookback_days: Optional bounded lookback in calendar days (e.g. ``1`` covers yesterday
            and today for cross-day unprocessed sources without scanning older history).
        min_idle_seconds: When > 0, skip sessions whose last activity is more recent than
            ``now - min_idle_seconds``. File-backed sessions use ``max(event_time, file_mtime)``;
            database-backed sessions use ``event_time``.
        now: Reference timestamp for ``min_idle_seconds`` (defaults to current local time).
    """
    return _collect_dream_sources(
        root,
        day,
        lookback_days=lookback_days,
        min_idle_seconds=min_idle_seconds,
        now=now,
    )


def _collection_switches(root: Path) -> tuple[dict[str, bool], set[str], bool]:
    settings_path = root / "settings.json"
    try:
        has_settings = settings_path.exists()
    except OSError:
        has_settings = True
    settings = _read_small_json(settings_path)
    if has_settings and settings is None:
        return {}, set(), True
    settings = settings or {}
    switches: dict[str, bool] = {}
    if "memory" in settings:
        raw_memory: object = settings["memory"]
        if not isinstance(raw_memory, dict):
            return {}, set(), True
        memory_dict = cast(dict[str, object], raw_memory)
        if "apps" in memory_dict:
            raw_apps: object = memory_dict["apps"]
            if not isinstance(raw_apps, dict):
                return {}, set(), True
            apps_dict = cast(dict[str, object], raw_apps)
            if any(not isinstance(on, bool) for on in apps_dict.values()):
                return {}, set(), True
            switches = {key: cast(bool, on) for key, on in apps_dict.items()}
    schedule = _read_small_json(root / "dream-schedule.json") or {}
    raw = schedule.get("collect_disabled_apps")
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in cast(list[object], raw)):
        return switches, set(), False
    return switches, set(cast(list[str], raw)), False


def _codex_profile_rows(home: Path, keys: Sequence[str]) -> dict[str, str]:
    """The tray keys Codex profiles by absolute, home-relative or ~/ paths."""
    rows: dict[str, str] = {}
    for key in keys:
        if not key.startswith("codex@"):
            continue
        try:
            canon = _canon_str(home / _expand_tilde(key.removeprefix("codex@"), home))
        except (OSError, ValueError):
            continue
        rows.setdefault(canon, key)
    return rows


def _antigravity_row(
    brain_dir: Path,
    from_t3: bool,
    switches: Mapping[str, bool],
    exceptions: set[str],
) -> str | None:
    if not from_t3:
        return None
    slug = brain_dir.parent.parent.name
    candidates = (f"antigravity@t3-{slug}", f"antigravity@t3-{slug[:8]}")
    for candidate in candidates:
        if candidate in exceptions:
            return candidate
    for candidate in candidates:
        if candidate in switches:
            return candidate
    return f"antigravity@t3-{slug[:8]}"


def _collect_dream_sources(
    root: Path,
    day: date,
    *,
    lookback_days: int = 0,
    min_idle_seconds: int = 0,
    now: datetime | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    tz: tzinfo | None = None,
    platform: str | None = None,
) -> list[dict[str, object]]:
    if lookback_days < 0:
        raise ValueError("lookback_days must be >= 0")
    if min_idle_seconds < 0:
        raise ValueError("min_idle_seconds must be >= 0")
    local_tz = tz if tz is not None else (datetime.now().astimezone().tzinfo or UTC)
    eff_home = home if home is not None else Path.home()
    eff_env = os.environ if env is None else env
    eff_platform = sys.platform if platform is None else platform
    start_day = day - timedelta(days=lookback_days)

    switches, exceptions, switches_corrupt = _collection_switches(root)

    def enabled(provider: str, row: str | None = None) -> bool:
        if switches_corrupt:
            return False
        if provider in exceptions or (row is not None and row in exceptions):
            return True
        return switches.get(row or provider, switches.get(provider, True))

    # Both databases still supply native exclusion IDs when their own sessions are off.
    excluded_pairs, bot_rooms = _load_agn_db(
        root, day, start_day, local_tz, collect=enabled("bot-room")
    )
    t3_root = _resolve_t3_home(eff_home, eff_env)
    t3_excluded_ids, t3_items = _scan_t3(t3_root, day, start_day, local_tz, collect=enabled("t3"))
    collected = [*bot_rooms, *t3_items]
    # Native sessions require both exclusion sets. Independently filtered DB sources are safe.
    if excluded_pairs is None or t3_excluded_ids is None:
        return _filter_sources(collected, min_idle_seconds, now, local_tz)
    ctx = _ScanCtx(day, start_day, local_tz, excluded_pairs, t3_excluded_ids)

    non_clean_accounts, clean_dirs, claude_rows = _load_accounts(root)
    t3_claude_homes, t3_codex_homes = _read_t3_instance_homes(t3_root, eff_home)

    desktop = enabled("claude", "claude-desktop") or "claude-desktop" in exceptions
    for provider, proj_dir in _discover_claude_roots(
        eff_home, eff_env, eff_platform, non_clean_accounts, clean_dirs, t3_claude_homes
    ):
        row = claude_rows.get(_canon_str(proj_dir.parent))
        cli = provider == "claude" and enabled("claude", row)
        # Desktop transcripts can also occur inside the default CLI projects directory.
        if cli or (desktop and (provider == "claude-desktop" or row is None)):
            collected.extend(
                item
                for item in _scan_claude_projects(proj_dir, provider, ctx)
                if (desktop if item["provider"] == "claude-desktop" else cli)
            )

    codex_rows = _codex_profile_rows(eff_home, (*exceptions, *switches.keys()))
    codex_homes = [
        path
        for path in _discover_codex_roots(
            eff_home, eff_env, non_clean_accounts, clean_dirs, t3_codex_homes
        )
        if enabled("codex", codex_rows.get(_canon_str(path)))
    ]
    if codex_homes:
        collected.extend(_scan_codex_roots(codex_homes, ctx))
    for brain_dir, from_t3 in _discover_antigravity_roots(
        eff_home, eff_env, t3_root, non_clean_accounts, clean_dirs
    ):
        row = _antigravity_row(brain_dir, from_t3, switches, exceptions)
        if enabled("antigravity", row):
            collected.extend(_scan_antigravity_brain(brain_dir, from_t3, ctx))

    for prov, var, defaults in (
        ("codebuddy", "CODEBUDDY_CONFIG_DIR", (".codebuddy",)),
        ("workbuddy", "WORKBUDDY_CONFIG_DIR", (".workbuddy", ".workbuddy-ai")),
    ):
        if enabled(prov):
            for proj_dir in _discover_simple_roots(
                eff_home, eff_env, var, defaults, "projects", clean_dirs
            ):
                collected.extend(_scan_buddy_projects(proj_dir, prov, ctx))

    for prov, var, folder, scan in (
        ("grok", "GROK_HOME", ".grok", _scan_grok_sessions),
        ("pi", "PI_CODING_AGENT_DIR", ".pi/agent", _scan_pi_sessions),
        ("deepseek", "DSH_HOME", ".dsh", _scan_deepseek_sessions),
    ):
        if enabled(prov):
            for sdir in _discover_simple_roots(
                eff_home, eff_env, var, (folder,), "sessions", clean_dirs
            ):
                collected.extend(scan(sdir, ctx))
    if enabled("hermes"):
        for db_path in _discover_hermes_dbs(eff_home, eff_env, eff_platform):
            collected.extend(_scan_hermes_db(db_path, ctx))
    if enabled("zcode"):
        zcode_db = _discover_zcode_db(eff_home) if home is not None else zcode_database()
        if zcode_db.is_file():
            collected.extend(_scan_zcode_db(zcode_db, ctx))
    return _filter_sources(collected, min_idle_seconds, now, local_tz)


def _filter_sources(
    collected: list[dict[str, object]],
    min_idle_seconds: int,
    now: datetime | None,
    local_tz: tzinfo,
) -> list[dict[str, object]]:
    deduped = _dedupe_and_sort(collected)
    deduped = [item for item in deduped if not _is_dream_workdir(item.get("cwd"))]
    if min_idle_seconds > 0:
        eff_now = now if now is not None else datetime.now(local_tz)
        deduped = [item for item in deduped if _is_idle_source(item, eff_now, min_idle_seconds)]
    return deduped


def _is_dream_workdir(cwd: object) -> bool:
    if not isinstance(cwd, str) or not cwd.strip():
        return False
    return any(part.startswith(_DREAM_WORKDIR_PREFIXES) for part in Path(cwd).parts)


def _is_idle_source(item: Mapping[str, object], now: datetime, min_idle_seconds: int) -> bool:
    """True when the session's last activity is at least `min_idle_seconds` before `now`."""
    event_time = _parse_ts(item.get("time"))
    if event_time is None:
        return True
    last_activity = event_time
    raw_path = item.get("path")
    if "table" not in item and isinstance(raw_path, str) and raw_path:
        path = Path(raw_path)
        if path.suffix.lower() not in _DB_FILE_SUFFIXES:
            mtime = _file_mtime(path)
            if mtime is not None and mtime > last_activity:
                last_activity = mtime
    return (now - last_activity).total_seconds() >= min_idle_seconds


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------


def _norm_provider(provider: str) -> str:
    lowered = provider.strip().lower()
    return "claude" if lowered == "claude-desktop" else lowered


def _newer(current: datetime | None, candidate: datetime) -> datetime:
    return candidate if current is None or candidate > current else current


def _expand_tilde(raw: str, home: Path) -> Path:
    trimmed = raw.strip()
    if trimmed == "~":
        return home
    if trimmed.startswith(("~/", "~\\")):
        return home / trimmed[2:]
    return Path(trimmed)


def _canon_str(path: Path) -> str:
    try:
        return normal_dir(path.resolve())
    except OSError:
        return normal_dir(path)


def _resolve_t3_home(home: Path, env: Mapping[str, str]) -> Path:
    raw = env.get("T3CODE_HOME", "").strip()
    if raw:
        return _expand_tilde(raw, home)
    return home / ".t3" if home != Path.home() else t3_home(env)


def _open_sqlite_ro(path: Path) -> sqlite3.Connection:
    mode = "mode=ro" if _database_present(path.with_name(path.name + "-wal")) else "immutable=1"
    return sqlite3.connect(f"{path.as_uri()}?{mode}", uri=True, timeout=1)


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(row[1]) for row in rows if len(row) > 1 and isinstance(row[1], str)}


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {str(row[0]) for row in rows if row and isinstance(row[0], str)}


def _first_col(cols: set[str], candidates: tuple[str, ...]) -> str | None:
    return next((name for name in candidates if name in cols), None)


def _read_small_json(path: Path) -> dict[str, object] | None:
    try:
        if not path.is_file() or path.stat().st_size > _MAX_LINE_BYTES:
            return None
        return parse_json_object(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None


def _parse_ts(value: object) -> datetime | None:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = float(value)
        if num <= 0.0:
            return None
        num = num / 1_000_000.0 if num > 1e14 else (num / 1_000.0 if num > 1e11 else num)
        try:
            return datetime.fromtimestamp(num, UTC)
        except (OSError, OverflowError, ValueError):
            return None
    return None


def _file_mtime(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, UTC)
    except OSError:
        return None


def _dedupe_and_sort(items: list[dict[str, object]]) -> list[dict[str, object]]:
    by_id: dict[str, dict[str, object]] = {}
    for item in items:
        item_id = str(item["id"])
        existing = by_id.get(item_id)
        if existing is None or (
            1 if item["provenance"] == "user" else 0,
            str(item["time"]),
        ) > (1 if existing["provenance"] == "user" else 0, str(existing["time"])):
            by_id[item_id] = item
    return sorted(by_id.values(), key=lambda x: (str(x["time"]), str(x["provider"]), str(x["id"])))


@dataclass(slots=True)
class _JsonlLines:
    records: Iterator[dict[str, object]]
    failed: bool = False

    def __iter__(self) -> Iterator[dict[str, object]]:
        # Opening and reading both happen lazily. Discard even a qualifying prefix on failure.
        try:
            yield from self.records
        except OSError:
            self.failed = True


def _iter_jsonl(path: Path) -> _JsonlLines | None:
    if path.suffix in {".zst", ".zstd"}:
        raw = _decompress_zstd(path)
        return None if raw is None else _JsonlLines(_iter_bytes_lines(raw))
    return _JsonlLines(_iter_file_lines(path))


def _iter_file_lines(path: Path) -> Iterator[dict[str, object]]:
    with path.open("rb") as handle:
        for raw_line in handle:
            if (
                raw_line
                and len(raw_line) <= _MAX_LINE_BYTES
                and (obj := parse_json_object(raw_line.decode("utf-8", "replace"))) is not None
            ):
                yield obj


def _iter_bytes_lines(data: bytes) -> Iterator[dict[str, object]]:
    for raw_line in data.splitlines():
        if (
            raw_line
            and len(raw_line) <= _MAX_LINE_BYTES
            and (obj := parse_json_object(raw_line.decode("utf-8", "replace"))) is not None
        ):
            yield obj


def _decompress_zstd(path: Path) -> bytes | None:
    try:
        zstd_mod = importlib.import_module("compression.zstd")
        decompress = cast(Callable[[bytes], bytes], zstd_mod.decompress)
        return decompress(path.read_bytes())
    except Exception:
        pass
    zstd_bin = shutil.which("zstd")
    if zstd_bin is None:
        return None
    try:
        proc = subprocess.run(
            [zstd_bin, "-dc", str(path)],
            env=without_worker_channel(os.environ),
            capture_output=True,
            check=False,
            timeout=_ZSTD_TIMEOUT_SECS,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


# ---------------------------------------------------------------------------
# AgentNave DB & Accounts
# ---------------------------------------------------------------------------


def _load_accounts(root: Path) -> tuple[dict[str, list[Path]], set[str], dict[str, str]]:
    claude_rows: dict[str, str] = {}
    non_clean: dict[str, list[Path]] = {"claude": [], "codex": [], "antigravity": []}
    clean_dirs: set[str] = set()
    accounts_path = root / "accounts.json"
    if not accounts_path.is_file():
        return non_clean, clean_dirs, claude_rows
    try:
        doc = AccountsFile.model_validate_json(accounts_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return non_clean, clean_dirs, claude_rows
    for account in doc.accounts:
        path = Path(account.dir)
        if account.kind == "clean":
            clean_dirs.add(_canon_str(path))
        elif account.provider in non_clean:
            non_clean[account.provider].append(path)
            if account.provider == "claude":
                claude_rows[_canon_str(path)] = f"claude@{account.id}"
    return non_clean, clean_dirs, claude_rows


def _database_present(path: Path) -> bool:
    # Path.is_file() can mask access errors as absence.
    try:
        path.stat()
    except FileNotFoundError:
        return False
    return True


def _load_agn_db(
    root: Path, day: date, start_day: date, local_tz: tzinfo, *, collect: bool
) -> tuple[set[tuple[str, str]] | None, list[dict[str, object]]]:
    excluded: set[tuple[str, str]] = set()
    bot_rooms: list[dict[str, object]] = []
    db_path = root / AGN_DB_NAME
    try:
        if not _database_present(db_path):
            return excluded, bot_rooms
        with closing(_open_sqlite_ro(db_path)) as conn:
            tables = _existing_tables(conn)
            if "tasks" in tables:
                for prov, sid in conn.execute(
                    "SELECT provider, session_id FROM tasks WHERE session_id IS NOT NULL AND session_id != ''"
                ):
                    if isinstance(prov, str) and isinstance(sid, str):
                        excluded.add((_norm_provider(prov), sid))
            seat_providers = _collect_show_exclusions(conn, tables, excluded)
            if "rounds" in tables:
                _collect_round_exclusions(conn, seat_providers, excluded)
            if collect and "conversations" in tables and "entries" in tables:
                bot_rooms = _collect_legacy_bot_rooms(conn, db_path, day, start_day, local_tz)
    except (OSError, sqlite3.Error):
        return None, []
    return excluded, bot_rooms


def _collect_show_exclusions(
    conn: sqlite3.Connection, tables: set[str], excluded: set[tuple[str, str]]
) -> dict[str, dict[str, str]]:
    seat_providers: dict[str, dict[str, str]] = {}
    if "conversations" not in tables:
        return seat_providers
    for conv_id, seats_raw, sessions_raw in conn.execute(
        "SELECT id, seats, sessions FROM conversations WHERE kind = 'show'"
    ):
        if not isinstance(conv_id, str):
            continue
        by_seat: dict[str, str] = {}
        seats_obj: object
        try:
            seats_obj = cast(object, json.loads(seats_raw)) if isinstance(seats_raw, str) else []
        except ValueError:
            seats_obj = []
        if isinstance(seats_obj, list):
            for seat in cast(list[object], seats_obj):
                s = object_dict(seat)
                sid, prov = s.get("id"), s.get("provider")
                if isinstance(sid, str) and isinstance(prov, str) and sid and prov:
                    by_seat[sid] = prov
        seat_providers[conv_id] = by_seat
        sessions_obj = parse_json_object(sessions_raw) if isinstance(sessions_raw, str) else None
        if sessions_obj is not None:
            for seat_id, rec in sessions_obj.items():
                sess_id = object_dict(rec).get("session_id")
                if isinstance(sess_id, str) and sess_id and (prov := by_seat.get(seat_id)):
                    excluded.add((_norm_provider(prov), sess_id))
    return seat_providers


def _collect_round_exclusions(
    conn: sqlite3.Connection,
    seat_providers: dict[str, dict[str, str]],
    excluded: set[tuple[str, str]],
) -> None:
    for conv_id, body_raw in conn.execute("SELECT conversation_id, body FROM rounds"):
        if not isinstance(conv_id, str) or not isinstance(body_raw, str):
            continue
        body = parse_json_object(body_raw)
        if body is None or not isinstance(runs := body.get("seats"), list):
            continue
        by_seat = seat_providers.get(conv_id, {})
        for run in cast(list[object], runs):
            r = object_dict(run)
            seat_id, sess_id = r.get("seat_id"), r.get("session_id")
            if (
                isinstance(seat_id, str)
                and isinstance(sess_id, str)
                and sess_id
                and (prov := by_seat.get(seat_id))
            ):
                excluded.add((_norm_provider(prov), sess_id))


def _collect_legacy_bot_rooms(
    conn: sqlite3.Connection, db_path: Path, day: date, start_day: date, local_tz: tzinfo
) -> list[dict[str, object]]:
    ctx = _ScanCtx(day, start_day, local_tz, set(), set())
    out: list[dict[str, object]] = []
    for conv_id, cwd in conn.execute(
        "SELECT id, cwd FROM conversations WHERE kind = 'show' AND host = ?", (BOT_ROOM_HOST,)
    ).fetchall():
        if not isinstance(conv_id, str) or not conv_id:
            continue
        latest: datetime | None = None
        for (body_raw,) in conn.execute(
            "SELECT body FROM entries WHERE conversation_id = ? ORDER BY position ASC", (conv_id,)
        ):
            entry = parse_json_object(body_raw) if isinstance(body_raw, str) else None
            if (
                entry is None
                or entry.get("kind") != "task"
                or entry.get("seat") is not None
                or entry.get("forward_id") is not None
                or not isinstance(text := entry.get("text"), str)
                or not text.strip()
            ):
                continue
            if (moment := ctx.on_day(_parse_ts(entry.get("time")))) is not None:
                latest = _newer(latest, moment)
        if latest is not None:
            out.append(
                ctx.item(
                    f"bot-room:{conv_id}",
                    db_path,
                    "bot-room",
                    "user",
                    latest,
                    conversation_id=conv_id,
                    table="entries",
                    cwd=cwd if isinstance(cwd, str) else None,
                )
            )
    return out


# ---------------------------------------------------------------------------
# T3 Code
# ---------------------------------------------------------------------------


def _read_t3_instance_homes(t3_root: Path, home: Path) -> tuple[list[Path], list[Path]]:
    """Strictly read-only extraction of config.homePath for claudeAgent and codex instances."""
    claude_homes: list[Path] = []
    codex_homes: list[Path] = []
    doc = _read_small_json(t3_root / "userdata" / "settings.json")
    if doc is None:
        return claude_homes, codex_homes
    for container in ("providerInstances", "providers"):
        for key, raw_entry in object_dict(doc.get(container)).items():
            entry = object_dict(raw_entry)
            driver = str(entry.get("driver") or "")
            raw_home = object_dict(entry.get("config")).get("homePath")
            if not isinstance(raw_home, str) or not raw_home.strip():
                continue
            path = _expand_tilde(raw_home, home)
            if driver == "claudeAgent" or "claudeAgent" in key:
                claude_homes.append(path)
            elif driver == "codex" or "codex" in key:
                codex_homes.append(path)
    return claude_homes, codex_homes


def _is_t3_automated(text: str) -> bool:
    return text.lstrip().startswith(_T3_AUTOMATED_PREFIXES)


def _scan_t3(
    t3_root: Path, day: date, start_day: date, local_tz: tzinfo, *, collect: bool
) -> tuple[set[str] | None, list[dict[str, object]]]:
    excluded_ids: set[str] = set()
    try:
        for db_path in (
            t3_root / "userdata" / "statev2.sqlite",
            t3_root / "statev2.sqlite",
            t3_root / "userdata" / "state.sqlite",
            t3_root / "state.sqlite",
        ):
            if _database_present(db_path):
                break
        else:
            return excluded_ids, []
        with closing(_open_sqlite_ro(db_path)) as conn:
            tables = _existing_tables(conn)
            project_cwds = _load_t3_project_cwds(conn, tables)
            if "orchestration_v2_projection_threads" in tables:
                items = _scan_t3_v2(
                    conn,
                    db_path,
                    tables,
                    project_cwds,
                    day,
                    start_day,
                    local_tz,
                    excluded_ids,
                    collect=collect,
                )
                return excluded_ids, items
            thread_table = _first_col(tables, ("projection_threads", "threads"))
            msg_table = _first_col(
                tables, ("projection_thread_messages", "thread_messages", "messages")
            )
            if thread_table is None:
                return excluded_ids, []
            kept = _load_t3_threads(conn, thread_table, project_cwds, excluded_ids)
            items = (
                _collect_t3_messages(conn, db_path, msg_table, kept, day, start_day, local_tz)
                if collect and msg_table is not None
                else []
            )
            return excluded_ids, items
    except (OSError, sqlite3.Error):
        return None, []


def _t3_v2_human_intervened(conn: sqlite3.Connection, tables: set[str]) -> set[str]:
    """Thread IDs that contain at least one direct human user message in T3 v2."""
    if "orchestration_v2_projection_messages" not in tables:
        return set()
    cols = _table_columns(conn, "orchestration_v2_projection_messages")
    if "thread_id" not in cols or "role" not in cols or "payload_json" not in cols:
        return set()
    human_tids: set[str] = set()
    for tid, payload_raw in conn.execute(
        "SELECT thread_id, payload_json FROM orchestration_v2_projection_messages "
        "WHERE lower(role) = 'user' AND payload_json IS NOT NULL"
    ):
        if not isinstance(tid, str) or not tid or not isinstance(payload_raw, str):
            continue
        payload = parse_json_object(payload_raw)
        if payload is None or payload.get("scheduledTaskId"):
            continue
        created_by = str(payload.get("createdBy") or "").strip().lower()
        text = payload.get("text")
        if (
            created_by in _USER_MARKERS
            and isinstance(text, str)
            and text.strip()
            and not _is_t3_automated(text)
            and classify_user_text(text)[0] == "user"
        ):
            human_tids.add(tid)
    return human_tids


def _t3_v2_native_exclusions(
    conn: sqlite3.Connection,
    tables: set[str],
    excluded_tids: set[str],
    subagent_provider_tids: set[str],
    excluded_ids: set[str],
) -> set[str]:
    """Collect underlying native session IDs for excluded v2 threads; return threads with native IDs."""
    threads_with_native: set[str] = set()
    thread_tid_mapped = False
    provider_tid_mapped = False
    if "orchestration_v2_projection_provider_threads" in tables:
        cols = _table_columns(conn, "orchestration_v2_projection_provider_threads")
        if "thread_id" in cols and "payload_json" in cols:
            thread_tid_mapped = True
            has_pt_col = "provider_thread_id" in cols
            if has_pt_col:
                provider_tid_mapped = True
            pt_col = "provider_thread_id" if has_pt_col else "NULL"
            for ptid, tid, payload_raw in conn.execute(
                f"SELECT {pt_col}, thread_id, payload_json "  # noqa: S608
                "FROM orchestration_v2_projection_provider_threads"
            ):
                if not isinstance(payload_raw, str):
                    continue
                payload = parse_json_object(payload_raw)
                native_id = (
                    object_dict(payload.get("nativeThreadRef")).get("nativeId") if payload else None
                )
                if isinstance(native_id, str) and native_id.strip():
                    nid = native_id.strip()
                    if isinstance(tid, str) and tid:
                        threads_with_native.add(tid)
                    if (isinstance(tid, str) and tid in excluded_tids) or (
                        isinstance(ptid, str) and ptid in subagent_provider_tids
                    ):
                        excluded_ids.add(nid)
        elif excluded_tids or subagent_provider_tids:
            raise sqlite3.OperationalError(
                "orchestration_v2_projection_provider_threads missing mapping columns"
            )
    if "orchestration_v2_projection_run_attempts" in tables:
        cols = _table_columns(conn, "orchestration_v2_projection_run_attempts")
        if "thread_id" in cols and "payload_json" in cols:
            thread_tid_mapped = True
            for tid, payload_raw in conn.execute(
                "SELECT thread_id, payload_json FROM orchestration_v2_projection_run_attempts"
            ):
                if (
                    not isinstance(tid, str)
                    or tid not in excluded_tids
                    or not isinstance(payload_raw, str)
                ):
                    continue
                payload = parse_json_object(payload_raw)
                native_id = payload.get("nativeThreadId") if payload else None
                if isinstance(native_id, str) and native_id.strip():
                    excluded_ids.add(native_id.strip())
        elif excluded_tids:
            raise sqlite3.OperationalError(
                "orchestration_v2_projection_run_attempts missing mapping columns"
            )
    if excluded_tids and not thread_tid_mapped:
        raise sqlite3.OperationalError("T3 v2 thread native mapping tables unavailable")
    if subagent_provider_tids and not provider_tid_mapped:
        raise sqlite3.OperationalError("T3 v2 subagent provider_thread_id mapping unavailable")
    return threads_with_native


def _scan_t3_v2(
    conn: sqlite3.Connection,
    db_path: Path,
    tables: set[str],
    project_cwds: dict[str, str],
    day: date,
    start_day: date,
    local_tz: tzinfo,
    excluded_ids: set[str],
    *,
    collect: bool,
) -> list[dict[str, object]]:
    scheduled_tids: set[str] = set()
    if "scheduled_tasks" in tables and "thread_id" in _table_columns(conn, "scheduled_tasks"):
        for (tid,) in conn.execute(
            "SELECT thread_id FROM scheduled_tasks WHERE thread_id IS NOT NULL AND thread_id != ''"
        ):
            if isinstance(tid, str) and tid:
                scheduled_tids.add(tid)

    subagent_child_tids: set[str] = set()
    subagent_provider_tids: set[str] = set()
    if "orchestration_v2_projection_subagents" in tables:
        sub_cols = _table_columns(conn, "orchestration_v2_projection_subagents")
        child_expr = "child_thread_id" if "child_thread_id" in sub_cols else "NULL"
        pt_expr = "provider_thread_id" if "provider_thread_id" in sub_cols else "NULL"
        for child_tid, ptid in conn.execute(
            f"SELECT {child_expr}, {pt_expr} FROM orchestration_v2_projection_subagents"  # noqa: S608
        ):
            if isinstance(child_tid, str) and child_tid:
                subagent_child_tids.add(child_tid)
            if isinstance(ptid, str) and ptid:
                subagent_provider_tids.add(ptid)

    human_intervened = _t3_v2_human_intervened(conn, tables)

    cols = _table_columns(conn, "orchestration_v2_projection_threads")
    if "thread_id" not in cols or "payload_json" not in cols:
        raise sqlite3.OperationalError(
            "orchestration_v2_projection_threads missing required columns"
        )
    proj_expr = "project_id" if "project_id" in cols else "NULL"
    payload_expr = "payload_json"
    excluded_tids: set[str] = set(subagent_child_tids)
    kept: dict[str, tuple[str | None, str | None]] = {}
    for tid, proj_id, payload_raw in conn.execute(
        f"SELECT thread_id, {proj_expr}, {payload_expr} FROM orchestration_v2_projection_threads"  # noqa: S608
    ):
        if not isinstance(tid, str) or not tid:
            continue
        payload = parse_json_object(payload_raw) if isinstance(payload_raw, str) else {}
        payload = payload or {}
        created_by = str(payload.get("createdBy") or "").strip().lower()
        parent_tid = payload.get("parentThreadId")
        is_automated = (
            tid.startswith(DELEGATED_THREAD_PREFIX)
            or created_by in _NON_USER_MARKERS
            or (isinstance(parent_tid, str) and bool(parent_tid.strip()))
            or bool(payload.get("delegatedFrom"))
            or tid in scheduled_tids
        )
        if tid in subagent_child_tids or (is_automated and tid not in human_intervened):
            excluded_tids.add(tid)
            continue
        cwd_val = payload.get("worktreePath")
        cwd = cwd_val if isinstance(cwd_val, str) and cwd_val else None
        if cwd is None and isinstance(proj_id, str):
            cwd = project_cwds.get(proj_id)
        kept[tid] = (created_by if created_by in _USER_MARKERS else None, cwd)

    threads_with_native = _t3_v2_native_exclusions(
        conn, tables, excluded_tids, subagent_provider_tids, excluded_ids
    )
    if not collect or "orchestration_v2_projection_messages" not in tables:
        return []
    msg_cols = _table_columns(conn, "orchestration_v2_projection_messages")
    ts_col = _first_col(msg_cols, ("created_at", "timestamp", "updated_at"))
    if (
        ts_col is None
        or "thread_id" not in msg_cols
        or "role" not in msg_cols
        or "payload_json" not in msg_cols
    ):
        return []

    ctx = _ScanCtx(day, start_day, local_tz, set(), set())
    per_thread: dict[str, tuple[bool, datetime]] = {}
    for tid, raw_ts, payload_raw in conn.execute(
        f"SELECT thread_id, {ts_col}, payload_json "  # noqa: S608
        "FROM orchestration_v2_projection_messages WHERE lower(role) = 'user'"
    ):
        if not isinstance(tid, str) or tid not in kept or tid in threads_with_native:
            continue
        if (moment := ctx.on_day(_parse_ts(raw_ts))) is None:
            continue
        payload = parse_json_object(payload_raw) if isinstance(payload_raw, str) else None
        if payload is None or payload.get("scheduledTaskId"):
            continue
        created_by = str(payload.get("createdBy") or "").strip().lower()
        if created_by in _NON_USER_MARKERS:
            continue
        text = payload.get("text")
        if (
            not isinstance(text, str)
            or not text.strip()
            or _is_t3_automated(text)
            or classify_user_text(text)[0] != "user"
        ):
            continue
        is_user = created_by in _USER_MARKERS or (not created_by and kept[tid][0] in _USER_MARKERS)
        prev = per_thread.get(tid)
        per_thread[tid] = (
            (prev[0] or is_user, _newer(prev[1], moment)) if prev else (is_user, moment)
        )
    return [
        ctx.item(
            f"t3:{tid}",
            db_path,
            "t3",
            "user" if has_user else "unknown",
            latest,
            thread_id=tid,
            table="orchestration_v2_projection_messages",
            cwd=kept[tid][1],
        )
        for tid, (has_user, latest) in per_thread.items()
    ]


def _load_t3_project_cwds(conn: sqlite3.Connection, tables: set[str]) -> dict[str, str]:
    proj_table = _first_col(tables, ("projection_projects", "projects"))
    if proj_table is None:
        return {}
    cols = _table_columns(conn, proj_table)
    id_col = _first_col(cols, ("project_id", "id"))
    cwd_col = _first_col(cols, ("workspace_root", "cwd", "path", "root_path"))
    if id_col is None or cwd_col is None:
        return {}
    return {
        pid: cwd
        for pid, cwd in conn.execute(f"SELECT {id_col}, {cwd_col} FROM {proj_table}")  # noqa: S608
        if isinstance(pid, str) and isinstance(cwd, str) and pid and cwd
    }


def _load_t3_threads(
    conn: sqlite3.Connection,
    thread_table: str,
    project_cwds: dict[str, str],
    excluded_ids: set[str],
) -> dict[str, tuple[str | None, str | None, str | None]]:
    cols = _table_columns(conn, thread_table)
    id_col = _first_col(cols, ("thread_id", "id"))
    if id_col is None:
        return {}
    parent_col = _first_col(cols, ("parent_thread_id", "parent_id"))
    creator_cols = [
        c for c in ("created_by", "creator", "origin", "source", "initiator", "kind") if c in cols
    ]
    sess_cols = [
        c
        for c in ("provider_session_id", "session_id", "runtime_session_id", "native_session_id")
        if c in cols
    ]
    cwd_col = _first_col(cols, ("cwd", "workspace_root", "worktree_path", "project_path"))
    proj_col = _first_col(cols, ("project_id",))
    select_cols = list(
        dict.fromkeys(
            c for c in (id_col, parent_col, cwd_col, proj_col, *creator_cols, *sess_cols) if c
        )
    )
    idx = {name: i for i, name in enumerate(select_cols)}
    kept: dict[str, tuple[str | None, str | None, str | None]] = {}
    for row in conn.execute(f"SELECT {', '.join(select_cols)} FROM {thread_table}"):  # noqa: S608
        tid = row[idx[id_col]]
        if not isinstance(tid, str) or not tid:
            continue
        parent = row[idx[parent_col]] if parent_col else None
        creators = [str(row[idx[c]]).strip().lower() for c in creator_cols if row[idx[c]]]
        sessions = [
            str(row[idx[c]]).strip()
            for c in sess_cols
            if isinstance(row[idx[c]], str) and str(row[idx[c]]).strip()
        ]
        if (
            tid.startswith(DELEGATED_THREAD_PREFIX)
            or (isinstance(parent, str) and bool(parent.strip()))
            or any(val in _NON_USER_MARKERS for val in creators)
        ):
            excluded_ids.update(sessions)
            continue
        cwd_val = row[idx[cwd_col]] if cwd_col else None
        cwd = cwd_val if isinstance(cwd_val, str) and cwd_val else None
        if cwd is None and proj_col and isinstance(row[idx[proj_col]], str):
            cwd = project_cwds.get(row[idx[proj_col]])
        kept[tid] = (
            next((val for val in creators if val in _USER_MARKERS), None),
            cwd,
            sessions[0] if sessions else None,
        )
    return kept


def _collect_t3_messages(
    conn: sqlite3.Connection,
    db_path: Path,
    msg_table: str,
    kept: dict[str, tuple[str | None, str | None, str | None]],
    day: date,
    start_day: date,
    local_tz: tzinfo,
) -> list[dict[str, object]]:
    ctx = _ScanCtx(day, start_day, local_tz, set(), set())
    cols = _table_columns(conn, msg_table)
    tid_col = _first_col(cols, ("thread_id",))
    role_col = _first_col(cols, ("role",))
    ts_col = _first_col(cols, ("created_at", "timestamp", "updated_at"))
    if tid_col is None or role_col is None or ts_col is None:
        return []
    creator_cols = [
        c
        for c in ("created_by", "creator", "author", "sender", "origin", "source", "kind")
        if c in cols
    ]
    per_thread: dict[str, tuple[bool, datetime]] = {}
    sql = f"SELECT {', '.join([tid_col, role_col, ts_col, *creator_cols])} FROM {msg_table}"  # noqa: S608
    for row in conn.execute(sql):
        tid, role, raw_ts = row[0], row[1], row[2]
        if not isinstance(tid, str) or tid not in kept:
            continue
        if not isinstance(role, str) or role.strip().lower() != "user":
            continue
        if (moment := ctx.on_day(_parse_ts(raw_ts))) is None:
            continue
        creators = [str(v).strip().lower() for v in row[3:] if v is not None and str(v).strip()]
        if any(val in _NON_USER_MARKERS for val in creators):
            continue
        is_user = any(val in _USER_MARKERS for val in creators) or (
            not creators and kept[tid][0] in _USER_MARKERS
        )
        prev = per_thread.get(tid)
        per_thread[tid] = (
            (prev[0] or is_user, _newer(prev[1], moment)) if prev else (is_user, moment)
        )
    return [
        ctx.item(
            f"t3:{tid}",
            db_path,
            "t3",
            "user" if has_user else "unknown",
            latest,
            thread_id=tid,
            session_id=kept[tid][2],
            table=msg_table,
            cwd=kept[tid][1],
        )
        for tid, (has_user, latest) in per_thread.items()
    ]


# ---------------------------------------------------------------------------
# Root Discovery
# ---------------------------------------------------------------------------


def _scan_prefixed_homes(
    search_roots: list[Path],
    prefix: str,
    predicate: Callable[[Path], bool],
    clean_dirs: set[str],
) -> list[Path]:
    found: list[Path] = []
    visited: set[str] = set()
    for base in search_roots:
        key = _canon_str(base)
        if key in visited or not base.is_dir():
            continue
        visited.add(key)
        try:
            entries = sorted(base.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir() or _canon_str(entry) in clean_dirs:
                continue
            if not entry.name.lower().lstrip(".").startswith(prefix):
                continue
            if predicate(entry):
                found.append(entry)
                continue
            try:
                subs = sorted(entry.iterdir())
            except OSError:
                continue
            found.extend(
                sub
                for sub in subs
                if sub.is_dir() and _canon_str(sub) not in clean_dirs and predicate(sub)
            )
    return found


def _default_claude_desktop_dirs(home: Path, env: Mapping[str, str], platform: str) -> list[Path]:
    if platform == "darwin":
        base = home / "Library" / "Application Support"
        return [base / "Claude", base / "Claude-3p"]
    if platform == "win32":
        out: list[Path] = []
        if appdata := env.get("APPDATA", "").strip():
            out.extend([Path(appdata) / "Claude", Path(appdata) / "Claude-3p"])
        if local := env.get("LOCALAPPDATA", "").strip():
            out.append(Path(local) / "Claude-3p")
        return out
    xdg = env.get("XDG_CONFIG_HOME", "").strip()
    base = _expand_tilde(xdg, home) if xdg else home / ".config"
    return [base / "Claude", base / "Claude-3p"]


def _discover_claude_roots(
    home: Path,
    env: Mapping[str, str],
    platform: str,
    non_clean_accounts: dict[str, list[Path]],
    clean_dirs: set[str],
    t3_claude_homes: list[Path],
) -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    seen: set[tuple[str, str]] = set()

    def add(provider: str, projects: Path) -> None:
        if projects.is_dir() and _canon_str(projects.parent) not in clean_dirs:
            key = (provider, _canon_str(projects))
            if key not in seen:
                seen.add(key)
                out.append((provider, projects))

    raw_env = env.get("CLAUDE_CONFIG_DIR", "").strip()
    explicit = _expand_tilde(raw_env, home) if raw_env else None
    search_roots = [home, explicit.parent] if explicit else [home]
    if explicit:
        add("claude", explicit / "projects")
    for acct_dir in non_clean_accounts.get("claude", ()):
        add("claude", acct_dir / "projects")
    add("claude", home / ".claude" / "projects")
    for found in _scan_prefixed_homes(
        search_roots, "claude", lambda d: (d / "projects").is_dir(), clean_dirs
    ):
        add("claude", found / "projects")
    for t3_dir in t3_claude_homes:
        add("claude", t3_dir / "projects")
    for base in _default_claude_desktop_dirs(home, env, platform):
        sessions = base / "local-agent-mode-sessions"
        if sessions.is_dir():
            for proj in sorted(sessions.glob("*/*/local_*/.claude/projects")):
                add("claude-desktop", proj)
    return out


def _discover_codex_roots(
    home: Path,
    env: Mapping[str, str],
    non_clean_accounts: dict[str, list[Path]],
    clean_dirs: set[str],
    t3_codex_homes: list[Path],
) -> list[Path]:
    homes: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        if path.is_dir():
            key = _canon_str(path)
            if key not in clean_dirs and key not in seen:
                seen.add(key)
                homes.append(path)

    raw_env = env.get("CODEX_HOME", "").strip()
    explicit = _expand_tilde(raw_env, home) if raw_env else None
    search_roots = [home, explicit.parent] if explicit else [home]
    if explicit:
        add(explicit)
    for acct_dir in non_clean_accounts.get("codex", ()):
        add(acct_dir)
    add(home / ".codex")
    for found in _scan_prefixed_homes(
        search_roots,
        "codex",
        lambda d: (d / "sessions").is_dir() or (d / "auth.json").is_file(),
        clean_dirs,
    ):
        add(found)
    for t3_dir in t3_codex_homes:
        add(t3_dir)
    return homes


def _discover_antigravity_roots(
    home: Path,
    env: Mapping[str, str],
    t3_root: Path,
    non_clean_accounts: dict[str, list[Path]],
    clean_dirs: set[str],
) -> list[tuple[Path, bool]]:
    out: list[tuple[Path, bool]] = []
    seen: set[str] = set()
    t3_agy = t3_root / "userdata" / "providers" / "antigravity"
    t3_agy_canon = _canon_str(t3_agy)

    def _is_t3_brain(brain: Path) -> bool:
        try:
            resolved = brain.resolve()
        except OSError:
            resolved = brain
        return (
            resolved.name == "brain"
            and resolved.parent.name == "antigravity-acp"
            and _canon_str(resolved.parent.parent.parent) == t3_agy_canon
        )

    def add(brain: Path, from_t3: bool) -> None:
        if brain.is_dir() and _canon_str(brain.parent) not in clean_dirs:
            key = _canon_str(brain)
            if key not in seen:
                seen.add(key)
                out.append((brain, from_t3 or _is_t3_brain(brain)))

    if t3_agy.is_dir():
        for brain in sorted(t3_agy.glob("*/antigravity-acp/brain")):
            add(brain, True)
    for var in ("ANTIGRAVITY_APP_DATA_DIR", "ANTIGRAVITY_CLI_HOME"):
        if raw := env.get(var, "").strip():
            add(_expand_tilde(raw, home) / "brain", False)
    if gemini_home := env.get("GEMINI_HOME", "").strip():
        base = _expand_tilde(gemini_home, home)
        for folder in ("antigravity-acp", "antigravity-cli", "antigravity"):
            add(base / folder / "brain", False)
    for acct_dir in non_clean_accounts.get("antigravity", ()):
        add(acct_dir / ".gemini" / "antigravity-cli" / "brain", False)
        add(acct_dir / "brain", False)
    for folder in ("antigravity-cli", "antigravity", "antigravity-insiders"):
        add(home / ".gemini" / folder / "brain", False)
    return out


def _discover_simple_roots(
    home: Path,
    env: Mapping[str, str],
    var: str,
    defaults: tuple[str, ...],
    subfolder: str,
    clean_dirs: set[str],
) -> list[Path]:
    out: list[Path] = []
    seen: set[str] = set()
    bases = [home / rel for rel in defaults]
    if raw := env.get(var, "").strip():
        bases.insert(0, _expand_tilde(raw, home))
    for base in bases:
        target = base / subfolder
        if target.is_dir() and _canon_str(base) not in clean_dirs:
            key = _canon_str(target)
            if key not in seen:
                seen.add(key)
                out.append(target)
    return out


def _discover_hermes_dbs(home: Path, env: Mapping[str, str], platform: str) -> list[Path]:
    if raw := env.get("HERMES_HOME", "").strip():
        base = _expand_tilde(raw, home)
    elif platform == "win32":
        local = env.get("LOCALAPPDATA", "").strip()
        installed = (Path(local) if local else home / "AppData" / "Local") / "hermes"
        base = installed if installed.is_dir() else home / ".hermes"
    else:
        base = home / ".hermes"
    candidates = [base / "state.db"]
    if (profiles := base / "profiles").is_dir():
        candidates.extend(sorted(profiles.glob("*/state.db")))
    out: list[Path] = []
    seen: set[str] = set()
    for db_path in candidates:
        if db_path.is_file() and (key := _canon_str(db_path)) not in seen:
            seen.add(key)
            out.append(db_path)
    return out


def _discover_zcode_db(home: Path) -> Path:
    doc = _read_small_json(home / ".zcode" / "cli" / "config.json")
    if doc is not None:
        override = object_dict(doc.get("storage")).get("sessionDbPath")
        if isinstance(override, str) and override.strip():
            return _expand_tilde(override, home)
    return home / ".zcode" / "cli" / "db" / "db.sqlite"


# ---------------------------------------------------------------------------
# Client Scanners
# ---------------------------------------------------------------------------


def _has_text_content(content: object) -> bool:
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        return any(
            object_dict(block).get("type") == "text"
            and isinstance(text := object_dict(block).get("text"), str)
            and bool(text.strip())
            for block in cast(list[object], content)
        )
    return False


def _scan_claude_projects(
    projects_dir: Path, default_provider: str, ctx: _ScanCtx
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for path in sorted(projects_dir.rglob("*.jsonl")):
        if not path.is_file() or "subagents" in path.parts or ctx.mtime_before_day(path):
            continue
        if (item := _inspect_claude_file(path, default_provider, ctx)) is not None:
            out.append(item)
    return out


def _inspect_claude_file(
    path: Path, default_provider: str, ctx: _ScanCtx
) -> dict[str, object] | None:
    if (lines := _iter_jsonl(path)) is None:
        return None
    session_id, provider, cwd, latest = path.stem, default_provider, None, None
    for event in lines:
        if isinstance(raw_sid := event.get("sessionId"), str) and raw_sid:
            session_id = raw_sid
        if isinstance(raw_cwd := event.get("cwd"), str) and raw_cwd:
            cwd = raw_cwd
        if provider == "claude" and event.get("entrypoint") in {
            "claude-desktop",
            "claude-desktop-3p",
        }:
            provider = "claude-desktop"
        if (user := _claude_user_record(event)) is None:
            continue
        if (moment := ctx.on_day(_parse_ts(event.get("timestamp")))) is None:
            continue
        sort, text = classify_user_text(*user)
        if sort == "user" and text.strip():
            latest = _newer(latest, moment)
    if lines.failed or latest is None or ctx.is_excluded(provider, session_id):
        return None
    return ctx.item(
        f"{provider}:{session_id}", path, provider, "user", latest, session_id=session_id, cwd=cwd
    )


def _codex_fallback_id(path: Path) -> str:
    name = path.name
    for suffix in (".jsonl.zst", ".jsonl.zstd", ".jsonl"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    matches = _UUID_RE.findall(name)
    return matches[0].lower() if matches else name


def _codex_has_user_text(content: object) -> bool:
    if isinstance(content, str):
        s = content.strip()
        return bool(s) and not s.startswith(_CODEX_INJECTED_PREFIXES)
    if isinstance(content, list):
        for block in cast(list[object], content):
            item = object_dict(block)
            if item.get("type") in {"text", "input_text"} and isinstance(
                text := item.get("text"), str
            ):
                s = text.strip()
                if s and not s.startswith(_CODEX_INJECTED_PREFIXES):
                    return True
    return False


def _scan_codex_roots(codex_homes: list[Path], ctx: _ScanCtx) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for base in codex_homes:
        files: list[Path] = []
        if (sessions := base / "sessions").is_dir():
            for pat in ("*/*/*/rollout-*.jsonl", "*/*/*/rollout-*.jsonl.zst"):
                files.extend(sessions.glob(pat))
        if (archived := base / "archived_sessions").is_dir():
            for pat in ("*.jsonl", "*.jsonl.zst"):
                files.extend(archived.glob(pat))
        for path in sorted(files):
            if (
                path.is_file()
                and not ctx.mtime_before_day(path)
                and (item := _inspect_codex_file(path, ctx)) is not None
            ):
                out.append(item)
    return out


def _inspect_codex_file(path: Path, ctx: _ScanCtx) -> dict[str, object] | None:
    session_id = _codex_fallback_id(path)
    lines = _iter_jsonl(path)
    if lines is None:
        mtime = ctx.on_day(_file_mtime(path))
        if mtime is not None and not ctx.is_excluded("codex", session_id):
            return ctx.item(
                f"codex:{session_id}",
                path,
                "codex",
                "unknown",
                mtime,
                session_id=session_id,
                time_source="mtime",
            )
        return None
    cwd, source_kind, latest = None, None, None
    for event in lines:
        kind, payload = event.get("type"), object_dict(event.get("payload"))
        if kind == "session_meta":
            if isinstance(raw_id := payload.get("id"), str) and raw_id:
                session_id = raw_id
            if isinstance(raw_cwd := payload.get("cwd"), str) and raw_cwd:
                cwd = raw_cwd
            raw_source = payload.get("source")
            if isinstance(raw_source, dict):
                return None
            if isinstance(raw_source, str) and raw_source.strip():
                source_kind = raw_source.strip().lower()
                if source_kind in _NON_USER_MARKERS:
                    return None
        elif (
            kind == "response_item"
            and payload.get("type") == "message"
            and payload.get("role") == "user"
            and (moment := ctx.on_day(_parse_ts(event.get("timestamp")))) is not None
            and _codex_has_user_text(payload.get("content"))
        ) or (
            kind == "event_msg"
            and payload.get("type") == "user_message"
            and (moment := ctx.on_day(_parse_ts(event.get("timestamp")))) is not None
            and isinstance(msg := payload.get("message"), str)
            and msg.strip()
            and not _is_t3_automated(msg)
        ):
            latest = _newer(latest, moment)
    if lines.failed or latest is None or ctx.is_excluded("codex", session_id):
        return None
    prov: Provenance = "user" if source_kind in _CODEX_INTERACTIVE_SOURCES else "unknown"
    return ctx.item(
        f"codex:{session_id}", path, "codex", prov, latest, session_id=session_id, cwd=cwd
    )


def _file_uri_path(uri: str) -> str:
    host, slash, path = uri.removeprefix("file://").partition("/")
    if sys.platform == "win32" and re.fullmatch("[a-zA-Z]:", host):
        return unquote(host + slash + path)
    if host and host.lower() != "localhost":
        return unquote(f"//{host}{slash}{path}")
    decoded = unquote(slash + path)
    if sys.platform == "win32" and re.match(r"^/[a-zA-Z]:/", decoded):
        return decoded[1:]
    return decoded


def _load_agy_cwds(agy_root: Path) -> dict[str, str]:
    db_path = agy_root / "conversation_summaries.db"
    if not db_path.is_file():
        return {}
    out: dict[str, str] = {}
    try:
        with closing(_open_sqlite_ro(db_path)) as conn:
            rows = conn.execute(
                "SELECT conversation_id, workspace_uris FROM conversation_summaries WHERE workspace_uris != ''"
            ).fetchall()
    except (OSError, sqlite3.Error):
        return {}
    for cid, uris_raw in rows:
        if not isinstance(cid, str) or not isinstance(uris_raw, str):
            continue
        try:
            uris = cast(object, json.loads(uris_raw))
        except ValueError:
            continue
        if isinstance(uris, list):
            for uri in cast(list[object], uris):
                if (
                    isinstance(uri, str)
                    and uri.startswith("file://")
                    and (decoded := _file_uri_path(uri))
                ):
                    out[cid] = decoded
                    break
    return out


def _scan_antigravity_brain(
    brain_dir: Path, from_t3: bool, ctx: _ScanCtx
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    cwds = _load_agy_cwds(brain_dir.parent)
    for path in sorted(brain_dir.glob("*/.system_generated/logs/transcript_full.jsonl")):
        if not path.is_file() or ctx.mtime_before_day(path):
            continue
        conv_id = path.parents[2].name
        if ctx.is_excluded("antigravity", conv_id):
            continue
        if (item := _inspect_agy_file(path, conv_id, from_t3, cwds.get(conv_id), ctx)) is not None:
            out.append(item)
    return out


def _inspect_agy_file(
    path: Path, conv_id: str, from_t3: bool, cwd: str | None, ctx: _ScanCtx
) -> dict[str, object] | None:
    if (lines := _iter_jsonl(path)) is None:
        return None
    has_req, latest = False, None
    for event in lines:
        if (
            event.get("is_subagent") is True
            or event.get("parent_conversation_id")
            or str(event.get("source") or "").strip().lower() in _NON_USER_MARKERS
        ):
            return None
        if event.get("type") != "USER_INPUT":
            continue
        if (
            moment := ctx.on_day(_parse_ts(event.get("created_at") or event.get("timestamp")))
        ) is None:
            continue
        if isinstance(content := event.get("content"), str) and content.strip():
            has_req = has_req or ("<USER_REQUEST>" in content)
            latest = _newer(latest, moment)
    if lines.failed or latest is None:
        return None
    prov: Provenance = "user" if (has_req and not from_t3) else "unknown"
    return ctx.item(
        f"antigravity:{conv_id}", path, "antigravity", prov, latest, session_id=conv_id, cwd=cwd
    )


def _scan_buddy_projects(
    projects_dir: Path, provider: str, ctx: _ScanCtx
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for path in sorted(projects_dir.rglob("*.jsonl")):
        if not path.is_file() or "subagents" in path.parts or ctx.mtime_before_day(path):
            continue
        if (lines := _iter_jsonl(path)) is None:
            continue
        session_id, cwd, latest = path.stem, None, None
        for event in lines:
            if isinstance(raw_sid := event.get("sessionId"), str) and raw_sid:
                session_id = raw_sid
            if isinstance(raw_cwd := event.get("cwd"), str) and raw_cwd:
                cwd = raw_cwd
            if (
                event.get("type") == "message"
                and event.get("role") == "user"
                and event.get("isMeta") is not True
                and event.get("isSidechain") is not True
                and (moment := ctx.on_day(_parse_ts(event.get("timestamp")))) is not None
                and _has_text_content(event.get("content"))
            ):
                latest = _newer(latest, moment)
        if not lines.failed and latest is not None and not ctx.is_excluded(provider, session_id):
            out.append(
                ctx.item(
                    f"{provider}:{session_id}",
                    path,
                    provider,
                    "user",
                    latest,
                    session_id=session_id,
                    cwd=cwd,
                )
            )
    return out


def _grok_day_ts(session_dir: Path, chat_path: Path, ctx: _ScanCtx) -> tuple[datetime | None, bool]:
    updates = session_dir / "updates.jsonl"
    if (
        updates.is_file()
        and not ctx.mtime_before_day(updates)
        and (lines := _iter_jsonl(updates)) is not None
    ):
        latest: datetime | None = None
        for event in lines:
            if (
                moment := ctx.on_day(_parse_ts(event.get("timestamp_us") or event.get("timestamp")))
            ) is not None:
                latest = _newer(latest, moment)
        if latest is not None and not lines.failed:
            return latest, False
    return ctx.on_day(_file_mtime(chat_path)), True


def _scan_grok_sessions(sessions_dir: Path, ctx: _ScanCtx) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for chat_path in sorted(sessions_dir.glob("*/*/chat_history.jsonl")):
        if not chat_path.is_file() or ctx.mtime_before_day(chat_path):
            continue
        session_dir = chat_path.parent
        session_id = session_dir.name
        if ctx.is_excluded("grok", session_id):
            continue
        summary = _read_small_json(session_dir / "summary.json") or {}
        if str(summary.get("session_kind") or "").startswith("subagent") or summary.get(
            "parent_session_id"
        ):
            continue
        day_ts, from_mtime = _grok_day_ts(session_dir, chat_path, ctx)
        if day_ts is None:
            continue
        if (lines := _iter_jsonl(chat_path)) is None:
            continue
        if any(
            ev.get("type") == "user"
            and ev.get("prompt_index") is not None
            and _has_text_content(ev.get("content"))
            for ev in lines
        ):
            cwd = object_dict(summary.get("info")).get("cwd") or summary.get("cwd")
            out.append(
                ctx.item(
                    f"grok:{session_id}",
                    chat_path,
                    "grok",
                    "user",
                    day_ts,
                    session_id=session_id,
                    cwd=cwd if isinstance(cwd, str) else None,
                    time_source="mtime" if from_mtime else None,
                )
            )
    return out


def _scan_pi_sessions(sessions_dir: Path, ctx: _ScanCtx) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for path in sorted(sessions_dir.glob("*/*.jsonl")):
        if not path.is_file() or ctx.mtime_before_day(path) or (lines := _iter_jsonl(path)) is None:
            continue
        session_id = path.stem.split("_", 1)[1] if "_" in path.stem else path.stem
        cwd, latest = None, None
        for event in lines:
            kind = event.get("type")
            if kind == "session":
                if isinstance(event.get("id"), str) and event["id"]:
                    session_id = str(event["id"])
                if isinstance(event.get("cwd"), str) and event["cwd"]:
                    cwd = str(event["cwd"])
            elif kind == "message":
                msg = object_dict(event.get("message"))
                if (
                    msg.get("role") == "user"
                    and (moment := ctx.on_day(_parse_ts(event.get("timestamp")))) is not None
                    and _has_text_content(msg.get("content"))
                ):
                    latest = _newer(latest, moment)
        if not lines.failed and latest is not None and not ctx.is_excluded("pi", session_id):
            out.append(
                ctx.item(
                    f"pi:{session_id}", path, "pi", "user", latest, session_id=session_id, cwd=cwd
                )
            )
    return out


def _latest_deepseek_file(session_dir: Path) -> Path | None:
    best: tuple[int, int, Path] | None = None
    for entry in session_dir.iterdir():
        if not entry.is_file() or not entry.name.startswith("session"):
            continue
        rest = entry.name.removeprefix("session")
        for suffix in (".jsonl.zstd", ".jsonl"):
            if rest.endswith(suffix):
                rest = rest[: -len(suffix)]
                break
        else:
            continue
        version = (
            0
            if rest == ""
            else (int(rest[2:]) if rest.startswith(".v") and rest[2:].isdigit() else -1)
        )
        if version < 0:
            continue
        try:
            mtime_ns = entry.stat().st_mtime_ns
        except OSError:
            continue
        if best is None or (version, mtime_ns) > (best[0], best[1]):
            best = (version, mtime_ns, entry)
    return best[2] if best else None


def _scan_deepseek_sessions(sessions_dir: Path, ctx: _ScanCtx) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for session_dir in sorted(sessions_dir.glob("*/*")):
        if not session_dir.is_dir():
            continue
        path = _latest_deepseek_file(session_dir)
        if path is None or ctx.mtime_before_day(path):
            continue
        session_id = session_dir.name
        lines = _iter_jsonl(path)
        if lines is None:
            mtime = ctx.on_day(_file_mtime(path))
            if mtime is not None and not ctx.is_excluded("deepseek", session_id):
                out.append(
                    ctx.item(
                        f"deepseek:{session_id}",
                        path,
                        "deepseek",
                        "unknown",
                        mtime,
                        session_id=session_id,
                        time_source="mtime",
                    )
                )
            continue
        if (item := _inspect_deepseek_lines(path, session_id, lines, ctx)) is not None:
            out.append(item)
    return out


def _inspect_deepseek_lines(
    path: Path, session_id: str, lines: _JsonlLines, ctx: _ScanCtx
) -> dict[str, object] | None:
    cwd, has_user, latest = None, False, None
    for event in lines:
        kind = event.get("type")
        if kind == "session":
            if isinstance(event.get("id"), str) and event["id"]:
                session_id = str(event["id"])
            if isinstance(event.get("cwd"), str) and event["cwd"]:
                cwd = str(event["cwd"])
            if (
                isinstance(depth := event.get("delegationDepth"), int)
                and depth > 0
                and event.get("parentSession")
            ):
                return None
        elif (
            kind == "user/message"
            and (moment := ctx.on_day(_parse_ts(event.get("time")))) is not None
        ):
            src = (
                str(object_dict(object_dict(event.get("data")).get("source")).get("kind") or "")
                .strip()
                .lower()
            )
            if src in _NON_USER_MARKERS:
                continue
            has_user = has_user or (src == "user")
            latest = _newer(latest, moment)
    if lines.failed or latest is None or ctx.is_excluded("deepseek", session_id):
        return None
    return ctx.item(
        f"deepseek:{session_id}",
        path,
        "deepseek",
        "user" if has_user else "unknown",
        latest,
        session_id=session_id,
        cwd=cwd,
    )


def _scan_hermes_db(db_path: Path, ctx: _ScanCtx) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    try:
        with closing(_open_sqlite_ro(db_path)) as conn:
            tables = _existing_tables(conn)
            if "sessions" not in tables or "messages" not in tables:
                return []
            s_cols, m_cols = _table_columns(conn, "sessions"), _table_columns(conn, "messages")
            if "id" not in s_cols or "session_id" not in m_cols or "role" not in m_cols:
                return []
            src_col = "source" if "source" in s_cols else "NULL"
            cwd_col = "cwd" if "cwd" in s_cols else "NULL"
            parent_col = "parent_session_id" if "parent_session_id" in s_cols else "NULL"
            last_col = _first_col(s_cols, ("last_activity_at", "started_at")) or "NULL"
            m_ts_col = _first_col(m_cols, ("timestamp", "created_at"))
            active = "AND active = 1" if "active" in m_cols else ""
            sql = f"SELECT id, {src_col}, {cwd_col}, {parent_col}, {last_col} FROM sessions"  # noqa: S608
            for sid, source, cwd, parent, last_act in conn.execute(sql):
                if (
                    not isinstance(sid, str)
                    or not sid
                    or ctx.is_excluded("hermes", sid)
                    or (isinstance(parent, str) and parent.strip())
                ):
                    continue
                src_norm = str(source or "").strip().lower()
                if src_norm in _NON_USER_MARKERS:
                    continue
                latest = _hermes_user_ts_on_day(conn, sid, m_ts_col, active, last_act, ctx)
                if latest is None:
                    continue
                prov: Provenance = "user" if src_norm in _HERMES_INTERACTIVE_SOURCES else "unknown"
                out.append(
                    ctx.item(
                        f"hermes:{sid}",
                        db_path,
                        "hermes",
                        prov,
                        latest,
                        session_id=sid,
                        table="sessions",
                        cwd=cwd if isinstance(cwd, str) else None,
                    )
                )
    except (OSError, sqlite3.Error):
        return []
    return out


def _hermes_user_ts_on_day(
    conn: sqlite3.Connection,
    sid: str,
    m_ts_col: str | None,
    active: str,
    last_act: object,
    ctx: _ScanCtx,
) -> datetime | None:
    if m_ts_col is not None:
        latest: datetime | None = None
        sql = f"SELECT {m_ts_col} FROM messages WHERE session_id = ? AND role = 'user' {active}"  # noqa: S608
        for (raw_ts,) in conn.execute(sql, (sid,)):
            if (moment := ctx.on_day(_parse_ts(raw_ts))) is not None:
                latest = _newer(latest, moment)
        return latest
    sql = f"SELECT 1 FROM messages WHERE session_id = ? AND role = 'user' {active} LIMIT 1"  # noqa: S608
    return ctx.on_day(_parse_ts(last_act)) if conn.execute(sql, (sid,)).fetchone() else None


def _scan_zcode_db(db_path: Path, ctx: _ScanCtx) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    try:
        with closing(_open_sqlite_ro(db_path)) as conn:
            tables = _existing_tables(conn)
            if "session" not in tables or "message" not in tables:
                return []
            s_cols = _table_columns(conn, "session")
            dir_col = "directory" if "directory" in s_cols else "NULL"
            parent_col = "parent_id" if "parent_id" in s_cols else "NULL"
            sessions = {
                sid: (directory if isinstance(directory, str) and directory else None)
                for sid, directory, parent in conn.execute(
                    f"SELECT id, {dir_col}, {parent_col} FROM session"  # noqa: S608
                )
                if isinstance(sid, str)
                and sid
                and not (isinstance(parent, str) and parent.strip())
                and not ctx.is_excluded("zcode", sid)
            }
            per_session: dict[str, tuple[bool, datetime]] = {}
            for sid, time_created, data_raw in conn.execute(
                "SELECT session_id, time_created, data FROM message"
            ):
                if not isinstance(sid, str) or sid not in sessions:
                    continue
                if (moment := ctx.on_day(_parse_ts(time_created))) is None:
                    continue
                data = parse_json_object(data_raw) if isinstance(data_raw, str) else None
                if data is None:
                    continue
                origin = str(object_dict(data.get("semantics")).get("origin") or "").strip().lower()
                role = str(data.get("role") or "").strip().lower()
                if origin == "real_user":
                    is_user = True
                elif origin in _NON_USER_MARKERS or not (role == "user" and not origin):
                    continue
                else:
                    is_user = False
                prev = per_session.get(sid)
                per_session[sid] = (
                    (prev[0] or is_user, _newer(prev[1], moment)) if prev else (is_user, moment)
                )
            for sid, (has_user, latest) in per_session.items():
                out.append(
                    ctx.item(
                        f"zcode:{sid}",
                        db_path,
                        "zcode",
                        "user" if has_user else "unknown",
                        latest,
                        session_id=sid,
                        table="session",
                        cwd=sessions[sid],
                    )
                )
    except (OSError, sqlite3.Error):
        return []
    return out


# ---------------------------------------------------------------------------
# Message-level incremental slicing (ADR-0154 §1)
# ---------------------------------------------------------------------------
#
# `extract_session_delta(source, watermark, window_start)` re-reads one discovered session and
# returns only the turns after the logical watermark (UTC time + content hash of the last
# processed record, or Grok `prompt_index`), plus up to three prior question/answer exchanges as
# non-citable context. It never falls back to the whole session: an unreadable, undecompressable
# or boundary-less source comes back `unsliceable` so the caller can report and skip it. Strictly
# read-only, like the discovery above.

type SliceStatus = Literal["ok", "empty", "unsliceable"]
type TurnRole = Literal["USER", "AGENT"]

_USER_TURN_CHARS = 4_000
_AGENT_TURN_CHARS = 2_000
_TOOL_TURN_CHARS = 300
_CONTEXT_TURN_CHARS = 600
_PRIOR_EXCHANGE_LIMIT = 3
_PASTE_CHARS = 300
_INJECTED_BLOCK = re.compile(
    r"<(SYSTEM_MESSAGE|system-reminder|environment_context|user_instructions|INSTRUCTIONS"
    r"|permissions)\b[^>]*>.*?</\1>",
    re.S,
)
_INJECTED_OPEN = re.compile(
    r"<(SYSTEM_MESSAGE|system-reminder|environment_context|user_instructions|INSTRUCTIONS"
    r"|permissions)\b[^>]*>",
)
_AGN_BLOCK = re.compile(r"<!-- AGENTNAVE:([A-Z_]+):START -->.*?<!-- AGENTNAVE:\1:END -->", re.S)
_AGN_OPEN = re.compile(r"<!-- AGENTNAVE:[A-Z_]+:START -->")
_PASTED = re.compile(r"<pasted_content\b[^>]*>(.*?)</pasted_content\b[^>]*>", re.S)
_USER_REQUEST = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.S)
_TAG_LIKE_LINE = re.compile(r"^(\[|<|===|---)")
# Text that arrives in the user role but is not the user's own words. This is the one list,
# shared by Claude discovery and every provider's turn parsing; only fixed, observed openings
# (and trailing AgentNave `TASK_SEPARATOR` dispatch suffixes) are matched. A relay keeps its body
# as a labelled AGENT block (it can still back a repository lesson); a delegated report has no end
# marker, so the whole message is relayed. Command metadata, command output and interrupt markers
# are skipped; `<command-args>` stays the user's.
_SLICE_LANG: ContextVar[DreamLang] = ContextVar("_dream_sources_lang", default=DEFAULT_DREAM_LANG)
_TASK_SEPARATOR_RE = r"\r?\n".join(re.escape(part) for part in TASK_SEPARATOR.split("\n"))
_RELAYS: tuple[tuple[re.Pattern[str], dict[str, str]], ...] = (
    (
        re.compile(
            r"Delegated task node:delegated-task:\S+(?: \(.*\))?(?: in child thread \S+)?"
            r" \[[a-z_-]+\](?::|\. Use task_status)"
        ),
        {"zh": "T3 子任务回执", "en": "T3 delegated task report"},
    ),
    (
        re.compile(r"Update on pull request #\d+ \(\S+\), which T3 Code is watching for you:"),
        {"zh": "T3 PR 动态", "en": "T3 PR update"},
    ),
    (
        re.compile(r"Pull request #\d+ \(\S+\) was .*, so T3 Code stopped watching it\."),
        {"zh": "T3 PR 动态", "en": "T3 PR update"},
    ),
    (
        re.compile(r"<task-notification>.*</task-notification>\s*\Z", re.S),
        {"zh": "后台任务通知", "en": "Background task notification"},
    ),
    (re.compile(r"<ci-monitor-event>"), {"zh": "CI 监视事件", "en": "CI monitor event"}),
    (re.compile(r"<side-sessions-event\b"), {"zh": "旁路会话动态", "en": "Side session update"}),
    (
        re.compile(r"Context handoff \((?:full_thread_summary|delta_since_target_last_seen)\):"),
        {"zh": "上下文交接摘要", "en": "Context handoff summary"},
    ),
    (
        re.compile(r"(?:Background|Task) \(from the session that started this one\):"),
        {"zh": "起始会话转来的背景", "en": "Background relayed from starting session"},
    ),
    (
        re.compile(
            r"You are working inside Orca, a multi-agent IDE\. You are a dispatched worker\."
        ),
        {"zh": "Orca 派工说明", "en": "Orca dispatch instructions"},
    ),
    (
        re.compile(rf"[\s\S]*{_TASK_SEPARATOR_RE}[^\r\n]+\r?\n"),
        {"zh": "AgentNave 派发简报", "en": "AgentNave dispatch brief"},
    ),
)
# Claude `origin.kind` values other than `human` (task notifications, peer sessions, channels).
_ORIGIN_RELAYS: dict[str, dict[str, str]] = {
    "task-notification": {"zh": "后台任务通知", "en": "Background task notification"},
    "peer": {"zh": "其他会话转来的消息", "en": "Message relayed from another session"},
}
_SKIPPED_USER_TEXT = re.compile(
    r"<local-command-(?:stdout|stderr)>|<bash-(?:input|stdout|stderr)>"
    r"|\[Request interrupted by user(?: for tool use)?\]\s*\Z"
    # The tray's own wake-up line (`terminal/wakeup.rs`), typed into the boss's input box.
    r"|\[AgentNave\] [^\n]*请调用 AgentNave 的 wait\(wait_seconds=0\) 收取。\s*\Z"
)
_COMMAND_META = re.compile(r"<command-(?:name|message)>")
_COMMAND_NAME = re.compile(r"<command-name>(.*?)</command-name>", re.S)
_COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)

type UserTextKind = Literal["user", "relay", "skip"]


@dataclass(frozen=True, slots=True)
class Watermark:
    """Logical cursor of the last processed record of one session (never a byte offset)."""

    time: str | None = None
    hash: str | None = None
    index: int | None = None


@dataclass(frozen=True, slots=True)
class Turn:
    """One cleaned conversation turn; `pasted` means the user text was only pasted material."""

    role: TurnRole
    text: str
    time: datetime | None
    hash: str
    index: int | None = None
    pasted: bool = False
    trimmed: bool = False
    verified_user: bool = True
    relayed: bool = False


@dataclass(frozen=True, slots=True)
class SessionDelta:
    """Turns after the watermark and the end cursor to advance to once they are settled.

    `status` is `"ok"` (new user turns to dream), `"empty"` (nothing to dream; when the session
    had no watermark yet `last_*` carries a baseline to record) or `"unsliceable"` (report and
    skip, never retried as a full re-read).
    """

    status: SliceStatus
    reason: str = ""
    context: tuple[Turn, ...] = ()
    turns: tuple[Turn, ...] = ()
    last_time: str | None = None
    last_hash: str | None = None
    last_index: int | None = None
    last_activity: str | None = None
    skipped_lines: int = 0
    truncated: bool = False

    @property
    def end(self) -> Watermark | None:
        if self.last_hash is None and self.last_time is None and self.last_index is None:
            return None
        return Watermark(self.last_time, self.last_hash, self.last_index)

    def limited(self, max_chars: int) -> SessionDelta:
        """Keep whole leading turns within `max_chars` (at least one); the rest waits for the
        next run because the end cursor moves to the last kept turn."""
        kept: list[Turn] = []
        used = 0
        for turn in self.turns:
            if kept and used + len(turn.text) > max_chars:
                break
            kept.append(turn)
            used += len(turn.text)
        if len(kept) == len(self.turns):
            return self
        last = kept[-1]
        return SessionDelta(
            status=self.status,
            reason=self.reason,
            context=self.context,
            turns=tuple(kept),
            last_time=_utc_iso(last.time),
            last_hash=last.hash,
            last_index=last.index,
            last_activity=_utc_iso(last.time) or self.last_activity,
            skipped_lines=self.skipped_lines,
            truncated=True,
        )


@dataclass(frozen=True, slots=True)
class RefInfo:
    """One citable block of a rendered slice."""

    session: str
    role: TurnRole
    user_block: bool
    relayed: bool = False


@dataclass(frozen=True, slots=True)
class RenderedSession:
    text: str
    refs: dict[str, RefInfo]


def _utc_iso(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    return moment.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _record_hash(obj: object) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _cap(text: str, limit: int, *, lang: DreamLang | None = None) -> str:
    eff = _SLICE_LANG.get() if lang is None else normalize_dream_lang(lang)
    suffix = {"zh": "…（截断）", "en": "… (truncated)"}[eff]
    return text if len(text) <= limit else text[:limit].rstrip() + suffix


def _escape_tag_lines(text: str) -> str:
    return "\n".join(
        " " + line if _TAG_LIKE_LINE.match(line) else line for line in text.splitlines()
    )


def _strip_injected(text: str) -> str:
    cleaned = _AGN_BLOCK.sub("", _INJECTED_BLOCK.sub("", text))
    for pattern in (_INJECTED_OPEN, _AGN_OPEN):
        if (match := pattern.search(cleaned)) is not None:
            cleaned = cleaned[: match.start()]
    return cleaned.strip()


def _clean_user_text(text: str, *, lang: DreamLang | None = None) -> tuple[str, bool, bool]:
    """Strip injected shells and mark pasted material; returns `(text, only_pasted, paste_trimmed)`."""
    eff = _SLICE_LANG.get() if lang is None else normalize_dream_lang(lang)
    cleaned = _strip_injected(text)
    own = _PASTED.sub("", cleaned).strip()
    paste_trimmed = False

    def _replace_paste(match: re.Match[str]) -> str:
        nonlocal paste_trimmed
        body = match[1].strip()
        if len(body) > _PASTE_CHARS:
            paste_trimmed = True
        capped = _cap(body, _PASTE_CHARS, lang=eff)
        return {
            "zh": f"\n〔粘贴内容，不是用户原话：{capped}〕\n",
            "en": f"\n[Pasted content, not the user's own words: {capped}]\n",
        }[eff]

    marked = _PASTED.sub(_replace_paste, cleaned).strip()
    return marked, not own and bool(marked), paste_trimmed


def _relay_text(label: str, body: str, lang: DreamLang) -> str:
    return (
        f"〔{label}，不是用户原话〕{body}"
        if lang == "zh"
        else f"[{label}, not the user's own words] {body}"
    )


def classify_user_text(
    text: str, origin: object = None, *, lang: DreamLang | None = None
) -> tuple[UserTextKind, str]:
    """Sort user-role text into the user's words, a relay or skippable metadata.

    Returns the text to keep: unchanged for `user` (a slash command keeps only its name and
    arguments), labelled for `relay`, empty for `skip`.
    """
    eff = _SLICE_LANG.get() if lang is None else normalize_dream_lang(lang)
    body = _strip_injected(text)
    kind = cast(dict[str, object], origin).get("kind") if isinstance(origin, dict) else None
    if isinstance(kind, str) and kind != "human":
        label = _ORIGIN_RELAYS.get(kind, {"zh": "非用户消息", "en": "Non-user message"})
        return "relay", _relay_text(label[eff], body, eff)
    if body.startswith(_T3_AUTOMATED_PREFIXES) or _SKIPPED_USER_TEXT.match(body):
        return "skip", ""
    if _COMMAND_META.match(body):
        args = match[1].strip() if (match := _COMMAND_ARGS.search(body)) else ""
        name = match[1].strip() if (match := _COMMAND_NAME.search(body)) else ""
        return ("user", f"{name} {args}".strip()) if args else ("skip", "")
    for pattern, labels in _RELAYS:
        if pattern.match(body):
            return "relay", _relay_text(labels[eff], body, eff)
    return "user", text


def _make_turn(
    role: TurnRole,
    raw_text: str,
    moment: datetime | None,
    record_hash: str,
    *,
    index: int | None = None,
    tool: bool = False,
    verified_user: bool = True,
    origin: object = None,
) -> Turn | None:
    eff = _SLICE_LANG.get()
    if role == "USER":
        sort, raw_text = classify_user_text(raw_text, origin, lang=eff)
        if sort == "skip":
            return None
        if sort == "relay":
            text = _cap(raw_text, _AGENT_TURN_CHARS, lang=eff)
            return Turn("AGENT", text, moment, record_hash, index, relayed=True)
        text, pasted, paste_trimmed = _clean_user_text(raw_text, lang=eff)
        limit = _USER_TURN_CHARS
    else:
        text, pasted, paste_trimmed = _strip_injected(raw_text), False, False
        limit = _TOOL_TURN_CHARS if tool else _AGENT_TURN_CHARS
        if tool and text:
            text = {"zh": f"〔工具输出〕{text}", "en": f"[Tool output] {text}"}[eff]
    if not text:
        return None
    trimmed = role == "USER" and (len(text) > limit or paste_trimmed)
    return Turn(
        role,
        _cap(text, limit, lang=eff),
        moment,
        record_hash,
        index,
        pasted,
        trimmed,
        verified_user,
    )


def _blocks_text(content: object, kinds: frozenset[str]) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in cast(list[object], content):
        item = object_dict(block)
        if item.get("type") in kinds and isinstance(text := item.get("text"), str):
            parts.append(text)
    return "\n".join(parts)


_TEXT_KINDS = frozenset({"text", "input_text", "output_text"})


def _tool_result_text(content: object) -> str:
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in cast(list[object], content):
        item = object_dict(block)
        if item.get("type") != "tool_result":
            continue
        inner = item.get("content")
        parts.append(inner if isinstance(inner, str) else _blocks_text(inner, _TEXT_KINDS))
    return "\n".join(part for part in parts if part.strip())


def _any_text(data: Mapping[str, object]) -> str:
    for key in ("text", "content", "message", "parts"):
        value = data.get(key)
        text = _blocks_text(value, _TEXT_KINDS)
        if text.strip():
            return text
    return ""


type _Events = list[tuple[dict[str, object], str]]


def _read_events(path: Path, watermark: Watermark | None) -> tuple[_Events, int, bool] | None:
    """Count all damaged lines, but block only damage not proven to precede the first anchor."""
    events: _Events = []
    skipped = 0
    first_anchor_skipped: int | None = None

    def take(raw_line: bytes) -> None:
        nonlocal skipped, first_anchor_skipped
        if not raw_line.strip():
            return
        if len(raw_line) > _MAX_LINE_BYTES:
            skipped += 1
            return
        obj = parse_json_object(raw_line.decode("utf-8", "replace"))
        if obj is None:
            skipped += 1
            return
        digest = _record_hash(obj)
        events.append((obj, digest))
        if (
            first_anchor_skipped is None
            and watermark is not None
            and (
                digest == watermark.hash
                or (
                    watermark.hash is None
                    and watermark.index is not None
                    and type(obj.get("prompt_index")) is int
                    and obj.get("prompt_index") == watermark.index
                )
            )
        ):
            first_anchor_skipped = skipped

    if path.suffix in {".zst", ".zstd"}:
        data = _decompress_zstd(path)
        if data is None:
            return None
        for raw_line in data.split(b"\n"):
            take(raw_line)
        blocked = skipped > 0 and (first_anchor_skipped is None or skipped > first_anchor_skipped)
        return events, skipped, blocked
    try:
        with path.open("rb") as handle:
            for raw_line in handle:
                take(raw_line)
    except OSError:
        return None
    blocked = skipped > 0 and (first_anchor_skipped is None or skipped > first_anchor_skipped)
    return events, skipped, blocked


def _flag(event: Mapping[str, object], *keys: str) -> bool:
    return any(event.get(key) is True for key in keys)


def _claude_user_record(event: Mapping[str, object]) -> tuple[str, object] | None:
    """Raw text and origin of a Claude record that may hold the user's words: a `user` record,
    or a queued command the user typed while the agent was busy (`humanTurn` with a human
    origin; its prompt is logged nowhere else). Shared by discovery and turn parsing."""
    if _flag(event, "isMeta", "isSidechain", "isCompactSummary", "isSynthetic"):
        return None
    if event.get("type") == "attachment":
        queued = object_dict(event.get("attachment"))
        if (
            queued.get("type") == "queued_command"
            and queued.get("humanTurn") is True
            and object_dict(queued.get("origin")).get("kind") == "human"
        ):
            return _blocks_text(queued.get("prompt"), _TEXT_KINDS), queued.get("origin")
        return None
    if (
        event.get("type") != "user"
        or event.get("parent_tool_use_id") is not None
        or any(
            isinstance(marker := event.get(key), str)
            and marker.strip().lower() in _NON_USER_MARKERS
            for key in ("origin", "source")
        )
    ):
        return None
    msg = object_dict(event.get("message"))
    if msg.get("role") not in (None, "user"):
        return None
    return _blocks_text(msg.get("content"), _TEXT_KINDS), event.get("origin")


def _claude_turns(events: _Events) -> list[Turn]:
    turns: list[Turn] = []
    seen_queued: set[str] = set()
    for event, digest in events:
        kind = event.get("type")
        moment = _parse_ts(event.get("timestamp"))
        turn: Turn | None = None
        if kind == "assistant":
            if _flag(event, "isMeta", "isSidechain", "isCompactSummary", "isSynthetic"):
                continue
            content = object_dict(event.get("message")).get("content")
            turn = _make_turn("AGENT", _blocks_text(content, _TEXT_KINDS), moment, digest)
        elif (user := _claude_user_record(event)) is not None:
            if kind == "attachment":
                source_id = str(object_dict(event.get("attachment")).get("source_uuid") or digest)
                if source_id in seen_queued:
                    continue
                seen_queued.add(source_id)
            turn = _make_turn("USER", user[0], moment, digest, origin=user[1])
            if turn is None and kind == "user":
                tool = _tool_result_text(object_dict(event.get("message")).get("content"))
                turn = _make_turn("AGENT", tool, moment, digest, tool=True)
        if turn is not None:
            turns.append(turn)
    return turns


def _codex_user_text(content: object) -> str:
    if isinstance(content, str):
        return "" if content.strip().startswith(_CODEX_INJECTED_PREFIXES) else content
    parts: list[str] = []
    if isinstance(content, list):
        for block in cast(list[object], content):
            item = object_dict(block)
            text = item.get("text")
            if (
                item.get("type") in _TEXT_KINDS
                and isinstance(text, str)
                and not text.strip().startswith(_CODEX_INJECTED_PREFIXES)
            ):
                parts.append(text)
    return "\n".join(parts)


def _codex_turns(events: _Events) -> list[Turn]:
    turns: list[Turn] = []
    fallback: list[Turn] = []
    for event, digest in events:
        payload = object_dict(event.get("payload"))
        moment = _parse_ts(event.get("timestamp"))
        kind, ptype = event.get("type"), payload.get("type")
        turn: Turn | None = None
        if kind == "response_item" and ptype == "message":
            role = payload.get("role")
            if role == "user":
                turn = _make_turn("USER", _codex_user_text(payload.get("content")), moment, digest)
            elif role == "assistant":
                text = _blocks_text(payload.get("content"), _TEXT_KINDS)
                turn = _make_turn("AGENT", text, moment, digest)
        elif kind == "response_item" and ptype == "function_call_output":
            output = payload.get("output")
            text = output if isinstance(output, str) else _any_text(object_dict(output))
            turn = _make_turn("AGENT", text, moment, digest, tool=True)
        elif kind == "event_msg" and ptype in ("user_message", "agent_message"):
            msg = payload.get("message")
            if isinstance(msg, str):
                who: TurnRole = "USER" if ptype == "user_message" else "AGENT"
                if who == "USER" and _is_t3_automated(msg):
                    continue
                if (alt := _make_turn(who, msg, moment, digest)) is not None:
                    fallback.append(alt)
        if turn is not None:
            turns.append(turn)
    return turns if any(t.role == "USER" for t in turns) else fallback


def _agy_turns(events: _Events) -> list[Turn]:
    turns: list[Turn] = []
    for event, digest in events:
        kind = str(event.get("type") or "")
        content = event.get("content")
        if not isinstance(content, str):
            continue
        moment = _parse_ts(event.get("created_at") or event.get("timestamp"))
        turn: Turn | None = None
        if kind == "USER_INPUT":
            match = _USER_REQUEST.search(content)
            turn = _make_turn("USER", match[1] if match else content, moment, digest)
        elif kind.endswith("_RESPONSE") or kind in ("ASSISTANT", "MODEL"):
            turn = _make_turn("AGENT", content, moment, digest)
        if turn is not None:
            turns.append(turn)
    return turns


def _deepseek_turns(events: _Events) -> list[Turn]:
    turns: list[Turn] = []
    for event, digest in events:
        kind = str(event.get("type") or "")
        data = object_dict(event.get("data"))
        moment = _parse_ts(event.get("time"))
        turn: Turn | None = None
        if kind == "user/message":
            src = str(object_dict(data.get("source")).get("kind") or "").strip().lower()
            if src not in _NON_USER_MARKERS:
                turn = _make_turn("USER", _any_text(data), moment, digest)
        elif kind.startswith("assistant"):
            turn = _make_turn("AGENT", _any_text(data), moment, digest)
        if turn is not None:
            turns.append(turn)
    return turns


def _buddy_turns(events: _Events) -> list[Turn]:
    turns: list[Turn] = []
    for event, digest in events:
        if event.get("type") != "message" or _flag(event, "isMeta", "isSidechain"):
            continue
        role = event.get("role")
        moment = _parse_ts(event.get("timestamp"))
        text = _blocks_text(event.get("content"), _TEXT_KINDS)
        turn = (
            _make_turn("USER", text, moment, digest)
            if role == "user"
            else _make_turn("AGENT", text, moment, digest)
            if role == "assistant"
            else None
        )
        if turn is not None:
            turns.append(turn)
    return turns


def _pi_turns(events: _Events) -> list[Turn]:
    turns: list[Turn] = []
    for event, digest in events:
        if event.get("type") != "message":
            continue
        msg = object_dict(event.get("message"))
        role = msg.get("role")
        moment = _parse_ts(event.get("timestamp"))
        text = _blocks_text(msg.get("content"), _TEXT_KINDS)
        turn = (
            _make_turn("USER", text, moment, digest)
            if role == "user"
            else _make_turn("AGENT", text, moment, digest)
            if role == "assistant"
            else None
        )
        if turn is not None:
            turns.append(turn)
    return turns


def _grok_turns(events: _Events) -> list[Turn]:
    turns: list[Turn] = []
    current: int | None = None
    for event, digest in events:
        raw_index = event.get("prompt_index")
        if isinstance(raw_index, int) and not isinstance(raw_index, bool):
            current = raw_index
        kind = event.get("type")
        moment = _parse_ts(event.get("timestamp") or event.get("created_at"))
        text = _blocks_text(event.get("content"), _TEXT_KINDS)
        turn = (
            _make_turn("USER", text, moment, digest, index=current)
            if kind == "user"
            else _make_turn("AGENT", text, moment, digest, index=current)
            if kind == "assistant"
            else None
        )
        if turn is not None:
            turns.append(turn)
    return turns


def _row_turn(
    role_raw: object,
    text: object,
    ts: object,
    key: object,
    *,
    verified_user: bool = True,
) -> Turn | None:
    if not isinstance(text, str):
        return None
    role = str(role_raw or "").strip().lower()
    moment = _parse_ts(ts)
    digest = _record_hash([key, role, ts, text])
    if role == "user":
        return _make_turn("USER", text, moment, digest, verified_user=verified_user)
    if role in ("assistant", "agent", "model"):
        return _make_turn("AGENT", text, moment, digest)
    return None


def _hermes_turns(db_path: Path, session_id: str) -> list[Turn] | None:
    with closing(_open_sqlite_ro(db_path)) as conn:
        cols = _table_columns(conn, "messages")
        text_col = _first_col(cols, ("content", "text", "body"))
        ts_col = _first_col(cols, ("timestamp", "created_at")) or "NULL"
        if text_col is None or "role" not in cols:
            return None
        active = "AND active = 1" if "active" in cols else ""
        sql = (
            f"SELECT rowid, role, {text_col}, {ts_col} FROM messages "  # noqa: S608
            f"WHERE session_id = ? {active} ORDER BY rowid"
        )
        rows = conn.execute(sql, (session_id,)).fetchall()
    return [t for row in rows if (t := _row_turn(row[1], row[2], row[3], row[0])) is not None]


def _zcode_turns(db_path: Path, session_id: str) -> list[Turn] | None:
    with closing(_open_sqlite_ro(db_path)) as conn:
        rows = conn.execute(
            "SELECT rowid, time_created, data FROM message WHERE session_id = ? "
            "ORDER BY time_created, rowid",
            (session_id,),
        ).fetchall()
    turns: list[Turn] = []
    for rowid, created, data_raw in rows:
        data = parse_json_object(data_raw) if isinstance(data_raw, str) else None
        if data is None:
            continue
        origin = str(object_dict(data.get("semantics")).get("origin") or "").strip().lower()
        role = str(data.get("role") or "").strip().lower()
        if role == "user" and origin in _NON_USER_MARKERS:
            continue
        if (turn := _row_turn(role, _any_text(data), created, rowid)) is not None:
            turns.append(turn)
    return turns


def _t3_turns(db_path: Path, table: str, thread_id: str) -> list[Turn] | None:
    with closing(_open_sqlite_ro(db_path)) as conn:
        if table not in _existing_tables(conn):
            return None
        cols = _table_columns(conn, table)
        ts_col = _first_col(cols, ("created_at", "timestamp", "updated_at"))
        if ts_col is None or "thread_id" not in cols or "role" not in cols:
            return None
        text_col = _first_col(cols, ("text", "content", "body", "message"))
        if text_col is not None:
            creator_cols = [
                c
                for c in ("created_by", "creator", "author", "sender", "origin", "source", "kind")
                if c in cols
            ]
            select_cols = ", ".join(["rowid", "role", text_col, ts_col, *creator_cols])
            sql = (
                f"SELECT {select_cols} FROM {table} "  # noqa: S608
                f"WHERE thread_id = ? ORDER BY {ts_col}, rowid"
            )
            rows = conn.execute(sql, (thread_id,)).fetchall()
            out: list[Turn] = []
            for row in rows:
                rowid, role, text, raw_ts = row[0], row[1], row[2], row[3]
                verified_user = True
                if isinstance(role, str) and role.strip().lower() == "user":
                    creators = [
                        str(v).strip().lower() for v in row[4:] if v is not None and str(v).strip()
                    ]
                    if any(val in _NON_USER_MARKERS for val in creators):
                        continue
                    if isinstance(text, str) and _is_t3_automated(text):
                        continue
                    verified_user = any(val in _USER_MARKERS for val in creators)
                if (
                    t := _row_turn(role, text, raw_ts, rowid, verified_user=verified_user)
                ) is not None:
                    out.append(t)
            return out
        if "payload_json" not in cols:
            return None
        sql = (
            f"SELECT rowid, role, payload_json, {ts_col} FROM {table} "  # noqa: S608
            f"WHERE thread_id = ? ORDER BY {ts_col}, rowid"
        )
        rows = conn.execute(sql, (thread_id,)).fetchall()
    turns: list[Turn] = []
    for rowid, role, payload_raw, raw_ts in rows:
        payload = parse_json_object(payload_raw) if isinstance(payload_raw, str) else None
        if payload is None:
            continue
        role_str = str(role or "").strip().lower()
        verified_user = True
        if role_str == "user":
            if payload.get("scheduledTaskId"):
                continue
            created_by = str(payload.get("createdBy") or "").strip().lower()
            if created_by in _NON_USER_MARKERS:
                continue
            verified_user = created_by in _USER_MARKERS
        text = payload.get("text")
        if role_str == "user" and isinstance(text, str) and _is_t3_automated(text):
            continue
        if (t := _row_turn(role, text, raw_ts, rowid, verified_user=verified_user)) is not None:
            turns.append(t)
    return turns


def _bot_room_turns(db_path: Path, conversation_id: str) -> list[Turn] | None:
    with closing(_open_sqlite_ro(db_path)) as conn:
        rows = conn.execute(
            "SELECT position, body FROM entries WHERE conversation_id = ? ORDER BY position ASC",
            (conversation_id,),
        ).fetchall()
    turns: list[Turn] = []
    for position, body_raw in rows:
        entry = parse_json_object(body_raw) if isinstance(body_raw, str) else None
        if entry is None or entry.get("forward_id") is not None:
            continue
        kind = entry.get("kind")
        role = (
            "user"
            if kind == "task" and entry.get("seat") is None
            else "assistant"
            if kind == "answer"
            else ""
        )
        turn = _row_turn(role, entry.get("text"), entry.get("time"), position)
        if turn is not None:
            turns.append(turn)
    return turns


_JSONL_READERS: dict[str, Callable[[_Events], list[Turn]]] = {
    "claude": _claude_turns,
    "claude-desktop": _claude_turns,
    "codex": _codex_turns,
    "antigravity": _agy_turns,
    "deepseek": _deepseek_turns,
    "codebuddy": _buddy_turns,
    "workbuddy": _buddy_turns,
    "pi": _pi_turns,
    "grok": _grok_turns,
}


def _read_turns(
    source: Mapping[str, object], watermark: Watermark | None
) -> tuple[list[Turn], int, bool] | None:
    provider = str(source.get("provider") or "")
    raw_path = source.get("path")
    if not isinstance(raw_path, str) or not raw_path:
        return None
    path = Path(raw_path)
    if (reader := _JSONL_READERS.get(provider)) is not None:
        parsed = _read_events(path, watermark)
        if parsed is None:
            return None
        events, skipped, blocked = parsed
        return reader(events), skipped, blocked
    key_name = {
        "hermes": "session_id",
        "zcode": "session_id",
        "t3": "thread_id",
        "bot-room": "conversation_id",
    }.get(provider)
    key = source.get(key_name) if key_name else None
    if not isinstance(key, str) or not key or not path.is_file():
        return None
    try:
        if provider == "hermes":
            turns = _hermes_turns(path, key)
        elif provider == "zcode":
            turns = _zcode_turns(path, key)
        elif provider == "t3":
            table = source.get("table")
            turns = _t3_turns(path, table, key) if isinstance(table, str) else None
        else:
            turns = _bot_room_turns(path, key)
    except (OSError, sqlite3.Error):
        return None
    return None if turns is None else (turns, 0, False)


def _effective_times(turns: Sequence[Turn]) -> list[datetime | None]:
    out: list[datetime | None] = []
    current: datetime | None = None
    for turn in turns:
        current = turn.time or current
        out.append(current)
    return out


def _locate_cut(
    turns: Sequence[Turn],
    watermark: Watermark | None,
    window_start: datetime,
    *,
    times: Sequence[datetime | None] | None = None,
    min_time: datetime | None = None,
    source_time: datetime | None = None,
) -> int | None:
    """Index of the first new turn; `None` when the boundary cannot be proven."""
    eff_times = _effective_times(turns) if times is None else times
    cut: int | None
    if watermark is not None:
        if watermark.index is not None and any(t.index is not None for t in turns):
            cut = next(
                (
                    i
                    for i, t in enumerate(turns)
                    if t.index is not None and t.index > watermark.index
                ),
                len(turns),
            )
        elif watermark.hash is not None and (
            hits := [i for i, t in enumerate(turns) if t.hash == watermark.hash]
        ):
            cut = hits[-1] + 1
        else:
            mark = _parse_ts(watermark.time)
            if mark is None:
                return None
            if all(moment is None for moment in eff_times):
                # v1-migrated index-only session (e.g. Grok): conservatively anchor at current end
                # so `last_index` is established without re-reading pre-migration turns.
                if (
                    watermark.index is None
                    and watermark.hash is None
                    and any(t.index is not None for t in turns)
                ):
                    cut = len(turns)
                else:
                    return None
            else:
                cut = next(
                    (i for i, m in enumerate(eff_times) if m is not None and m > mark),
                    len(turns),
                )
    elif all(moment is None for moment in eff_times):
        cut = len(turns)
    else:
        cut = next(
            (i for i, m in enumerate(eff_times) if m is not None and m >= window_start),
            len(turns),
        )
    if min_time is not None:
        if any(moment is not None for moment in eff_times):
            floor_cut = next(
                (i for i, m in enumerate(eff_times) if m is not None and m >= min_time),
                len(turns),
            )
            cut = max(cut, floor_cut)
        elif source_time is not None and source_time < min_time:
            cut = len(turns)
    return cut


def _prior_exchange(
    turns: Sequence[Turn],
    cut: int,
    *,
    times: Sequence[datetime | None] | None = None,
    min_time: datetime | None = None,
) -> tuple[Turn, ...]:
    """Up to the last three user questions before the watermark and each first answer."""
    if min_time is not None and times is not None:
        users = [
            i
            for i in range(cut)
            if turns[i].role == "USER" and (m := times[i]) is not None and m >= min_time
        ]
    else:
        users = [i for i in range(cut) if turns[i].role == "USER"]
    if not users:
        return ()
    selected_users = users[-_PRIOR_EXCHANGE_LIMIT:]
    picked: list[Turn] = []
    for pos, user_idx in enumerate(selected_users):
        picked.append(turns[user_idx])
        next_bound = selected_users[pos + 1] if pos + 1 < len(selected_users) else cut
        answer = next(
            (
                turns[j]
                for j in range(user_idx + 1, next_bound)
                if turns[j].role == "AGENT"
                and (
                    min_time is None
                    or times is None
                    or (ans_time := times[j]) is None
                    or ans_time >= min_time
                )
            ),
            None,
        )
        if answer is not None:
            picked.append(answer)
    return tuple(
        Turn(t.role, _cap(t.text, _CONTEXT_TURN_CHARS), t.time, t.hash, t.index, t.pasted)
        for t in picked
    )


def extract_session_delta(
    source: Mapping[str, object],
    watermark: Watermark | None,
    window_start: datetime,
    *,
    min_time: datetime | None = None,
    lang: DreamLang = DEFAULT_DREAM_LANG,
) -> SessionDelta:
    """Slice the turns after `watermark` (or from `window_start` when there is none).

    Args:
        source: One item from `dream_sources()` (provider, path and locator fields).
        watermark: The session's last processed cursor, or `None` for a first sighting.
        window_start: Discovery window start; the cut for sessions without a watermark.
        min_time: Hard lower bound (e.g. automatic schedule `since`) enforced even on
            watermarked sessions and prior `CONTEXT` turns so pre-enable history is never read.
    """
    eff_lang = normalize_dream_lang(lang)
    token = _SLICE_LANG.set(eff_lang)
    try:
        read = _read_turns(source, watermark)
        if read is None:
            reason = (
                {
                    "zh": "只有文件修改时间兜底，无法证明增量边界",
                    "en": "Only file mtime is available; incremental boundary cannot be verified",
                }[eff_lang]
                if source.get("time_source") == "mtime"
                else {
                    "zh": "会话无法读取或解压",
                    "en": "Session could not be read or decompressed",
                }[eff_lang]
            )
            return SessionDelta("unsliceable", reason=reason)
        turns, skipped, blocked = read
        if blocked:
            return SessionDelta(
                "unsliceable",
                reason={
                    "zh": "存在损坏或超限行，暂不推进水位",
                    "en": "Corrupted or oversized lines found; watermark not advanced",
                }[eff_lang],
                skipped_lines=skipped,
            )
        if not turns:
            return SessionDelta(
                "empty",
                reason={"zh": "没有可读消息", "en": "No readable messages"}[eff_lang],
                skipped_lines=skipped,
            )
        times = _effective_times(turns)
        cut = _locate_cut(
            turns,
            watermark,
            window_start,
            times=times,
            min_time=min_time,
            source_time=_parse_ts(source.get("time")),
        )
        if cut is None:
            return SessionDelta(
                "unsliceable",
                reason={
                    "zh": "水位锚点丢失且缺少逐条时间",
                    "en": "Watermark anchor missing and per-turn timestamps unavailable",
                }[eff_lang],
                skipped_lines=skipped,
            )
        last = turns[-1]
        last_time = _utc_iso(last.time) or (watermark.time if watermark else None)
        last_activity = _utc_iso(times[-1])
        new = turns[cut:]
        if not any(turn.role == "USER" for turn in new):
            if watermark is None or (watermark.index is None and last.index is not None):
                return SessionDelta(
                    "empty",
                    reason={
                        "zh": "首次登记水位，不回看旧消息",
                        "en": "Initial watermark recorded; older messages not re-read",
                    }[eff_lang],
                    last_time=last_time,
                    last_hash=last.hash,
                    last_index=last.index,
                    last_activity=last_activity,
                    skipped_lines=skipped,
                )
            return SessionDelta(
                "empty",
                reason={
                    "zh": "水位后没有新的用户消息",
                    "en": "No new user messages after watermark",
                }[eff_lang],
                skipped_lines=skipped,
            )
        return SessionDelta(
            "ok",
            context=_prior_exchange(turns, cut, times=times, min_time=min_time),
            turns=tuple(new),
            last_time=last_time,
            last_hash=last.hash,
            last_index=last.index,
            last_activity=last_activity,
            skipped_lines=skipped,
            truncated=any(turn.trimmed for turn in new),
        )
    finally:
        _SLICE_LANG.reset(token)


def render_session_delta(
    alias: str,
    delta: SessionDelta,
    *,
    provider: str,
    provenance: Provenance,
    lang: DreamLang = DEFAULT_DREAM_LANG,
) -> RenderedSession:
    """Render one slice as plain text with its own numbering space.

    Context turns sit in a `CONTEXT` block that cannot be cited; new turns are numbered
    `<alias>#1`, `<alias>#2`, ... Lines in message bodies that look like markers are escaped with
    one leading space. Raw session paths are never rendered.
    """
    lines = [
        {
            "zh": f"=== 会话 {alias}（客户端 {provider}，来源 {provenance}，新增 {len(delta.turns)} 条）===",
            "en": f"=== Session {alias} (CLI {provider}, provenance {provenance}, {len(delta.turns)} new) ===",
        }[lang]
    ]
    if delta.context:
        lines.append(
            {
                "zh": "--- CONTEXT（水位前最多三轮对话，只供理解，不可引用）---",
                "en": (
                    "--- CONTEXT (up to 3 prior exchanges before watermark; for context only, do not cite) ---"
                ),
            }[lang]
        )
        for turn in delta.context:
            lines += [f"[CONTEXT {turn.role}]", _escape_tag_lines(turn.text)]
        lines.append({"zh": "--- 新增 ---", "en": "--- NEW ---"}[lang])
    refs: dict[str, RefInfo] = {}
    for number, turn in enumerate(delta.turns, start=1):
        ref = f"{alias}#{number}"
        iso = _utc_iso(turn.time)
        stamp = f" {iso[:16]}Z" if iso is not None else ""
        note = (
            ({"zh": "（仅粘贴内容）", "en": " (pasted content only)"}[lang]) if turn.pasted else ""
        )
        lines += [f"[{ref} {turn.role}{stamp}]{note}", _escape_tag_lines(turn.text)]
        refs[ref] = RefInfo(
            alias,
            turn.role,
            turn.role == "USER" and not turn.pasted and turn.verified_user,
            turn.relayed,
        )
    lines.append({"zh": f"=== {alias} 结束 ===", "en": f"=== End {alias} ==="}[lang])
    return RenderedSession("\n".join(lines), refs)
