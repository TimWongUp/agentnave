"""Read Provider-native sessions and models without depending on host detection or adapters."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import UUID

from agentnave.json_text import json_text
from agentnave.models import Host

_HERMES_SESSIONS = ("sessions",)
_ZCODE_SESSIONS = ("session",)
_OPENCODE_SESSIONS = ("session_v2", "session")
_SURROGATE_ESCAPE = re.compile(r"\\u[dD][89a-fA-F]")


def parse_json_object(text: str) -> dict[str, object] | None:
    try:
        raw = cast(object, json.loads(text, parse_int=_parse_json_int))
        if _SURROGATE_ESCAPE.search(text):
            raw = cast(object, json.loads(json_text(raw), parse_int=_parse_json_int))
    except (ValueError, RecursionError):
        return None
    if not isinstance(raw, dict):
        return None
    mapping = cast(dict[object, object], raw)
    return {str(key): value for key, value in mapping.items()}


def _parse_json_int(value: str) -> int | str:
    try:
        return int(value)
    except ValueError:
        return value


def object_dict(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    mapping = cast(dict[object, object], value)
    return {str(key): item for key, item in mapping.items()}


def clean_model(value: object) -> str | None:
    """A model name fit to show: printable, bounded, and not a placeholder."""
    # A control character anywhere rejects the value rather than being stripped away.
    if not isinstance(value, str) or len(value) > 200 or not value.isprintable():
        return None
    model = value.strip()
    return model if model and model not in {"unknown", "<synthetic>"} else None


def clean_effort(value: object) -> str | None:
    """An effort level fit to show: printable, bounded, and not a placeholder."""
    if not isinstance(value, str) or len(value) > 40 or not value.isprintable():
        return None
    effort = value.strip()
    return effort if effort and effort not in {"unknown", "<synthetic>"} else None


def assistant_effort(event: dict[str, object]) -> str | None:
    """The main assistant's effort level; a subagent's messages carry parent_tool_use_id."""
    if event.get("parent_tool_use_id") is not None or event.get("isSidechain") is True:
        return None
    if event.get("type") != "assistant":
        return None
    return clean_effort(
        event.get("perTurnEffort")
        or event.get("effort")
        or object_dict(object_dict(event.get("message")).get("output_config")).get("effort")
    )


def assistant_model(event: dict[str, object], *, include_init: bool = False) -> str | None:
    """The main assistant's model; a subagent's messages carry parent_tool_use_id."""
    if event.get("parent_tool_use_id") is not None or event.get("isSidechain") is True:
        return None
    kind = event.get("type")
    # Only a live Claude session can announce its initial selection. Transcript
    # lookup must still find the last actual assistant response.
    if include_init and kind == "system" and event.get("subtype") == "init":
        session = event.get("session_id")
        if isinstance(session, str) and session.strip():
            return clean_model(event.get("model"))
    if kind == "assistant":
        return clean_model(object_dict(event.get("message")).get("model"))
    if kind == "stream_event":
        nested = object_dict(event.get("event"))
        if nested.get("type") == "message_start":
            return clean_model(object_dict(nested.get("message")).get("model"))
    return None


def message_model(message: dict[str, object]) -> str | None:
    """The model that served an assistant message, not the one requested."""
    if message.get("role") != "assistant":
        return None
    return clean_model(message.get("responseModel") or message.get("model"))


def boss_key(host: str | None, session_id: str) -> str:
    """A boss chat's key on disk: a hash, so its native session ID alone is never stored."""
    identity = json.dumps([host, session_id], ensure_ascii=False).encode()
    return "s-" + hashlib.sha256(identity).hexdigest()[:32]


def session_file(host: Host, session_id: str | None) -> Path | None:
    """Where this native session's records are: its own file, or the database a host shares."""
    if session_id is None:
        return None
    try:
        handler = _HOSTS.get(host.name or "")
        return handler.file(session_id) if handler else None
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        # As in session_model: an unknown home, a loop, a database in use.
        return None


def shared_session_id(host: str | None, key: str) -> str | None:
    """The session behind a boss key, for a host whose sessions share one database."""
    try:
        handler = _HOSTS.get(host or "")
        if handler is None or handler.database is None:
            return None
        database, tables = handler.database(), handler.tables
        if not database.is_file():
            return None
        with closing(_read_only(database)) as db:
            for table in _existing_tables(db, tables):
                for (session,) in db.execute(f"SELECT id FROM {table}"):  # noqa: S608
                    if isinstance(session, str) and boss_key(host, session) == key:
                        return session
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        return None
    return None


def _deepseek_file(session_id: str) -> Path | None:
    if not re.fullmatch(r"session-[0-9a-fA-F-]{36}", session_id):
        return None
    root = _home("DSH_HOME", ".dsh") / "sessions"
    # The file of an older format stays behind when a session is carried over.
    files = [
        path
        for path in root.glob(f"*/{session_id}/session*.jsonl*")
        if path.suffix in (".jsonl", ".zstd") and path.resolve().is_relative_to(root.resolve())
    ]
    return max(files, key=lambda path: path.stat().st_mtime_ns) if files else None


def _antigravity_roots() -> list[Path]:
    roots: list[Path] = []
    seen: set[Path] = set()
    app_data = os.environ.get("ANTIGRAVITY_APP_DATA_DIR", "").strip()
    if app_data:
        candidate = Path(app_data)
        if candidate.is_absolute() and candidate not in seen:
            seen.add(candidate)
            roots.append(candidate)
    gemini_home = os.environ.get("GEMINI_HOME", "").strip()
    if gemini_home:
        base = Path(gemini_home)
        if base.is_absolute():
            for folder in ("antigravity-acp", "antigravity-cli", "antigravity"):
                candidate = base / folder
                if candidate not in seen:
                    seen.add(candidate)
                    roots.append(candidate)
    default_base = Path.home() / ".gemini"
    for folder in ("antigravity", "antigravity-cli"):
        candidate = default_base / folder
        if candidate not in seen:
            seen.add(candidate)
            roots.append(candidate)
    return roots


def _antigravity_file(native_id: str) -> Path | None:
    for root in _antigravity_roots():
        path = root / "brain" / native_id / ".system_generated/logs/transcript_full.jsonl"
        if path.is_file():
            return path
    return None


def _existing_tables(db: sqlite3.Connection, candidates: tuple[str, ...]) -> tuple[str, ...]:
    if not candidates:
        return ()
    placeholders = ", ".join("?" for _ in candidates)
    present = {
        row[0]
        for row in db.execute(
            f"SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ({placeholders})",  # noqa: S608
            candidates,
        )
    }
    return tuple(name for name in candidates if name in present)


def _shared_file(database: Path, tables: tuple[str, ...], session_id: str) -> Path | None:
    if not database.is_file():
        return None
    with closing(_read_only(database)) as db:
        for table in _existing_tables(db, tables):
            found = db.execute(
                f"SELECT 1 FROM {table} WHERE id = ?",  # noqa: S608
                (session_id,),
            ).fetchone()
            if found:
                return database
    return None


def session_model(
    host: Host, session_id: str | None, *, since: datetime | None = None
) -> str | None:
    """Read this native session's latest model, never a CLI-wide default or other chat."""
    return _session_meta(_HOSTS.get(host.name or ""), session_id, since)[0]


def session_model_and_effort(
    host: Host, session_id: str | None, *, since: datetime | None = None
) -> tuple[str | None, str | None]:
    """Read this native session's latest model and real effort in a single pass."""
    return _session_meta(_HOSTS.get(host.name or ""), session_id, since)


def codex_session_model(
    session_id: str | None, *, since: datetime, home: Path | None
) -> str | None:
    """Read the rollout from the dispatch's CODEX_HOME, or the inherited default."""
    return _session_meta(_transcript_host(_CODEX_TRANSCRIPT, home), session_id, since)[0]


def _session_meta(
    handler: _HostSessions | None, session_id: str | None, since: datetime | None
) -> tuple[str | None, str | None]:
    if handler is None or session_id is None:
        return None, None
    try:
        if handler.meta is not None:
            return handler.meta(session_id, since)
        return handler.model(session_id, since), None
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        # A relative HERMES_HOME (no file URI) or a missing home folder reads as unknown.
        return None, None


def _native_id(session_id: str | None) -> str | None:
    try:
        native_id = str(UUID(session_id or ""))
    except ValueError:
        return None
    return native_id if session_id and native_id == session_id.lower() else None


def _codex_rollout_matches(path: Path, native_id: str) -> bool:
    stem = path.stem
    if stem.endswith(f"-{native_id}"):
        return True
    prefix, sep, tail = stem.rpartition(f"-{native_id}_")
    return bool(prefix and sep and _native_id(tail) is not None)


@dataclass(frozen=True)
class _Transcript:
    variable: str
    default: str
    folder: str
    pattern: str
    marker: bytes
    model: Callable[[dict[str, object]], object]
    effort: Callable[[dict[str, object]], object] | None = None
    timestamped: bool = True
    matches: Callable[[Path, str], bool] = lambda _path, _id: True
    archive: tuple[str, str] | None = None  # folder and pattern of archived transcripts


def _transcript(
    spec: _Transcript, native_id: str, home: Path | None = None
) -> tuple[Path, bytes] | None:
    """The session's transcript and the marker of lines that may name its model."""
    base = home if home is not None else _home(spec.variable, spec.default)
    places = [(spec.folder, spec.pattern), *([spec.archive] if spec.archive else [])]
    paths = [
        path
        for folder, pattern in places
        for root in [base / folder]
        for path in root.glob(pattern.format(id=native_id))
        if path.resolve().is_relative_to(root.resolve()) and spec.matches(path, native_id)
    ]
    if not paths:
        return None
    # A chat moved between worktrees leaves a stale copy in the old project's folder.
    return max(paths, key=lambda path: path.stat().st_mtime_ns), spec.marker


def _transcript_meta(
    spec: _Transcript, native_id: str, since: datetime | None, home: Path | None
) -> tuple[str | None, str | None]:
    found = _transcript(spec, native_id, home)
    if found is None:
        return None, None
    path, marker = found
    cutoff = datetime.now(UTC)
    # Transcripts append in time order and can hold huge lines (generated images), so read
    # from the end and stop at the newest qualifying turn instead of parsing everything.
    for line in _lines_from_end(path):
        if marker not in line:
            continue
        event = parse_json_object(line.decode("utf-8", "replace"))
        if event is None:
            continue
        # Grok's chat history carries no timestamps; its entries are this session's own turns.
        if spec.timestamped:
            raw = event.get("timestamp")
            try:
                # CodeBuddy stamps lines in epoch milliseconds, the others in ISO 8601.
                if isinstance(raw, int) and not isinstance(raw, bool):
                    stamp = datetime.fromtimestamp(raw / 1000, UTC)
                else:
                    stamp = datetime.fromisoformat(str(raw or ""))
            except (ValueError, OverflowError, OSError):
                continue
            if stamp.tzinfo is None or stamp > cutoff:
                continue
            if since is not None and stamp < since:
                return None, None
        value = spec.model(event)
        if (model := clean_model(value)) is not None:
            effort = clean_effort(spec.effort(event)) if spec.effort is not None else None
            return model, effort
    return None, None


def _antigravity_model(native_id: str) -> str | None:
    # Desktop, agy CLI, and T3 Code ACP each keep conversations apart, one SQLite file each.
    for root in _antigravity_roots():
        path = root / "conversations" / f"{native_id}.db"
        if not path.is_file():
            continue
        with closing(_read_only(path)) as db:
            # Each generation's metadata is a protobuf whose field 3.28 names the model it used.
            for (data,) in db.execute("SELECT data FROM gen_metadata ORDER BY idx DESC"):
                if not isinstance(data, bytes):
                    continue
                for field, step in _proto_fields(data):
                    if field != 3:
                        continue
                    for inner, value in _proto_fields(step):
                        if inner == 28:
                            return clean_model(value.decode("utf-8", "replace"))
        return None
    return None


def _hermes_model(session_id: str) -> str | None:
    # The gateway names its chats by time; the CLI and desktop app use local-<hash>.
    if not re.fullmatch(r"\d{8}_\d{6}_[0-9a-f]{4,32}|local-[0-9a-f]{64}", session_id):
        return None
    path = _hermes_database()
    if not path.is_file():
        return None
    with closing(_read_only(path)) as db:
        # sessions.model changes only when a turn ends, so mid-turn it still names the last
        # turn's model; each API call lands in session_model_usage right away.
        try:
            used = db.execute(
                "SELECT model FROM session_model_usage WHERE session_id = ? AND task = '' "
                "ORDER BY last_seen DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        except sqlite3.OperationalError:  # Older Hermes has no such table.
            used = None
        row = db.execute("SELECT model FROM sessions WHERE id = ?", (session_id,)).fetchone()
    return clean_model(used[0] if used else None) or clean_model(row[0] if row else None)


def _hermes_default() -> Path:
    home = Path.home()
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        installed = (Path(local) if local else home / "AppData/Local") / "hermes"
        if installed.is_dir():
            return installed
    return home / ".hermes"


def _active_hermes_profile(root: Path) -> Path | None:
    parent = root.parent
    if parent == root or parent.name == "profiles":
        return None
    try:
        raw = (root / "active_profile").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    name = raw.strip().lstrip("\ufeff")
    if name == "default" or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", name):
        return None
    profile = root / "profiles" / name
    if profile.is_dir() and not (root / "profiles/.deleted" / name).exists():
        return profile
    return None


def _hermes_database() -> Path:
    raw = os.environ.get("HERMES_HOME", "").strip()
    root = Path(raw) if raw else _hermes_default()
    return (_active_hermes_profile(root) or root) / "state.db"


def _zcode_model(session_id: str, since: datetime | None) -> str | None:
    if not re.fullmatch(r"(?:sess_[0-9a-fA-F-]{36}|session_[0-9a-fA-F]{32})", session_id):
        return None
    path = zcode_database()
    if not path.is_file():
        return None
    with closing(_read_only(path)) as db:
        rows = db.execute(
            "SELECT data FROM message WHERE session_id = ? AND time_created >= ? "
            "ORDER BY time_created DESC, sequence DESC",
            (session_id, int(since.timestamp() * 1000) if since else 0),
        )
        for (raw,) in rows:
            message = parse_json_object(raw) or {}
            if message.get("role") == "assistant":
                return clean_model(message.get("modelId"))
    return None


def opencode_database() -> Path:
    override = os.environ.get("OPENCODE_DB", "").strip()
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg).expanduser() / "opencode" if xdg else Path.home() / ".local/share/opencode"
    return base / "opencode.db"


def _opencode_message_model(message: dict[str, object]) -> str | None:
    return clean_model(
        object_dict(message.get("model")).get("id")
        or message.get("modelID")
        or message.get("modelId")
    )


def _opencode_model(session_id: str, since: datetime | None) -> str | None:
    if not re.fullmatch(r"[\w-]{1,128}", session_id, re.ASCII):
        return None
    path = opencode_database()
    if not path.is_file():
        return None
    cutoff = int(since.timestamp() * 1000) if since else 0
    try:
        with closing(_read_only(path)) as db:
            tables = _existing_tables(db, ("session_message", "message"))
            if "session_message" in tables:
                rows = db.execute(
                    "SELECT type, data FROM session_message "
                    "WHERE session_id = ? AND time_created >= ? "
                    "ORDER BY time_created DESC, seq DESC",
                    (session_id, cutoff),
                )
                for msg_type, raw in rows:
                    message = parse_json_object(raw) or {}
                    if (msg_type == "assistant" or message.get("role") == "assistant") and (
                        model := _opencode_message_model(message)
                    ) is not None:
                        return model
            if "message" in tables:
                rows = db.execute(
                    "SELECT data FROM message WHERE session_id = ? AND time_created >= ? "
                    "ORDER BY time_created DESC",
                    (session_id, cutoff),
                )
                for (raw,) in rows:
                    message = parse_json_object(raw) or {}
                    if (
                        message.get("role") == "assistant"
                        and (model := _opencode_message_model(message)) is not None
                    ):
                        return model
    except (OSError, sqlite3.Error):
        return None
    return None


def zcode_database() -> Path:
    config_path = Path.home() / ".zcode/cli/config.json"
    if config_path.is_file():
        config = parse_json_object(config_path.read_text()) or {}
        override = object_dict(config.get("storage")).get("sessionDbPath")
        if isinstance(override, str) and override:
            return Path(override).expanduser()
    return Path.home() / ".zcode/cli/db/db.sqlite"


def _home(variable: str, default: str) -> Path:
    return Path(os.environ.get(variable, "").strip() or Path.home() / default)


def _read_only(path: Path) -> sqlite3.Connection:
    # Without a -wal file a read-only open can fail; the main file is then complete as it is.
    mode = "mode=ro" if path.with_name(path.name + "-wal").exists() else "immutable=1"
    return sqlite3.connect(f"{path.as_uri()}?{mode}", uri=True, timeout=1)


def _proto_fields(data: bytes) -> Iterator[tuple[int, bytes]]:
    """Length-delimited fields of one protobuf message; stops at the first malformed byte."""
    index = 0
    try:
        while index < len(data):
            key, index = _varint(data, index)
            wire = key & 7
            if wire == 0:
                _, index = _varint(data, index)
            elif wire == 1:
                index += 8
            elif wire == 5:
                index += 4
            elif wire == 2:
                size, index = _varint(data, index)
                if index + size > len(data):
                    return
                yield key >> 3, data[index : index + size]
                index += size
            else:
                return
    except IndexError:
        return


def _varint(data: bytes, index: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if shift > 63:
            raise IndexError("varint longer than ten bytes")  # malformed: stop parsing
        byte = data[index]
        index += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, index


def _lines_from_end(
    path: Path, *, chunk: int = 1 << 20, longest: int = 1 << 20, budget: int = 256 << 20
) -> Iterator[bytes]:
    """Yield complete lines newest first; lines over `longest` bytes are skipped unread."""
    with path.open("rb") as stream:
        position = stream.seek(0, os.SEEK_END)
        stop = max(0, position - budget)
        tail = b""
        oversized = False
        while position > stop:
            size = min(chunk, position - stop)
            position -= size
            stream.seek(position)
            block = stream.read(size) + tail
            parts = block.split(b"\n")
            tail = parts[0]
            for part in reversed(parts[1:]):
                if oversized:
                    oversized = False  # this part ends the line that was too long
                    continue
                if part and len(part) <= longest:
                    yield part
            if len(tail) > longest:
                tail = b""
                oversized = True
        if tail and not oversized and position == 0 and len(tail) <= longest:
            yield tail


@dataclass(frozen=True)
class _HostSessions:
    file: Callable[[str], Path | None]
    model: Callable[[str, datetime | None], str | None]
    database: Callable[[], Path] | None = None
    tables: tuple[str, ...] = ()
    meta: Callable[[str, datetime | None], tuple[str | None, str | None]] | None = None


def _codex_model(event: dict[str, object]) -> object:
    return (
        object_dict(event.get("payload")).get("model")
        if event.get("type") == "turn_context"
        else None
    )


def _codex_effort(event: dict[str, object]) -> object:
    if event.get("type") != "turn_context":
        return None
    payload = object_dict(event.get("payload"))
    return (
        payload.get("effort")
        or object_dict(payload.get("thread_settings")).get("reasoning_effort")
        or object_dict(object_dict(payload.get("collaboration_mode")).get("settings")).get(
            "reasoning_effort"
        )
    )


def _pi_effort(event: dict[str, object]) -> object:
    message = object_dict(event.get("message"))
    if message.get("role") != "assistant":
        return None
    return message.get("thinkingLevel") or event.get("thinkingLevel")


def _codebuddy_model(event: dict[str, object]) -> object:
    # A turn in progress can already name its model in reasoning and function calls.
    if event.get("role") == "assistant" or event.get("type") in {"reasoning", "function_call"}:
        return object_dict(event.get("providerData")).get("model")
    return None


def _grok_model(event: dict[str, object]) -> object:
    return event.get("model_id") if event.get("type") == "assistant" else None


def _transcript_host(spec: _Transcript, home: Path | None = None) -> _HostSessions:
    def file(session_id: str) -> Path | None:
        native_id = _native_id(session_id)
        found = _transcript(spec, native_id, home) if native_id is not None else None
        return found[0] if found else None

    def meta(session_id: str, since: datetime | None) -> tuple[str | None, str | None]:
        native_id = _native_id(session_id)
        return (
            _transcript_meta(spec, native_id, since, home)
            if native_id is not None
            else (None, None)
        )

    def model(session_id: str, since: datetime | None) -> str | None:
        return meta(session_id, since)[0]

    return _HostSessions(file, model, meta=meta)


def _uuid_file(file: Callable[[str], Path | None], session_id: str) -> Path | None:
    native_id = _native_id(session_id)
    return file(native_id) if native_id is not None else None


def _uuid_model(session_id: str, since: datetime | None) -> str | None:
    native_id = _native_id(session_id)
    return _antigravity_model(native_id) if native_id is not None else None


_CODEX_TRANSCRIPT = _Transcript(
    "CODEX_HOME",
    ".codex",
    "sessions",
    "*/*/*/rollout-*-{id}*.jsonl",
    b'"turn_context"',
    _codex_model,
    effort=_codex_effort,
    matches=_codex_rollout_matches,
    # thread/archive moves the rollout here, as the bridge does after every turn (ADR-0120).
    archive=("archived_sessions", "rollout-*-{id}*.jsonl"),
)


_HOSTS = {
    "codex": _transcript_host(_CODEX_TRANSCRIPT),
    "claude": _transcript_host(
        _Transcript(
            "CLAUDE_CONFIG_DIR",
            ".claude",
            "projects",
            "*/{id}.jsonl",
            b'"assistant"',
            assistant_model,
            effort=assistant_effort,
        )
    ),
    "pi": _transcript_host(
        _Transcript(
            "PI_CODING_AGENT_DIR",
            ".pi/agent",
            "sessions",
            "*/*_{id}.jsonl",
            b'"assistant"',
            lambda event: message_model(object_dict(event.get("message"))),
            effort=_pi_effort,
        )
    ),
    "codebuddy": _transcript_host(
        _Transcript(
            "CODEBUDDY_CONFIG_DIR",
            ".codebuddy",
            "projects",
            "*/{id}.jsonl",
            b'"providerData"',
            _codebuddy_model,
        )
    ),
    "workbuddy": _transcript_host(
        _Transcript(
            "WORKBUDDY_CONFIG_DIR",
            ".workbuddy",
            "projects",
            "*/{id}.jsonl",
            b'"providerData"',
            _codebuddy_model,
        )
    ),
    "grok": _transcript_host(
        _Transcript(
            "GROK_HOME",
            ".grok",
            "sessions",
            "*/{id}/chat_history.jsonl",
            b'"model_id"',
            _grok_model,
            timestamped=False,
        )
    ),
    "antigravity": _HostSessions(
        lambda session_id: _uuid_file(_antigravity_file, session_id), _uuid_model
    ),
    "deepseek": _HostSessions(_deepseek_file, lambda _session_id, _since: None),
    "hermes": _HostSessions(
        lambda session_id: _shared_file(_hermes_database(), _HERMES_SESSIONS, session_id),
        lambda session_id, _since: _hermes_model(session_id),
        _hermes_database,
        _HERMES_SESSIONS,
    ),
    "opencode": _HostSessions(
        lambda session_id: _shared_file(opencode_database(), _OPENCODE_SESSIONS, session_id),
        _opencode_model,
        opencode_database,
        _OPENCODE_SESSIONS,
    ),
    "zcode": _HostSessions(
        lambda session_id: _shared_file(zcode_database(), _ZCODE_SESSIONS, session_id),
        _zcode_model,
        zcode_database,
        _ZCODE_SESSIONS,
    ),
}
