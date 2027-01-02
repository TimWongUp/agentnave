"""Read-only inspection of one Antigravity native session.

Native transcript, message and subagent detection adapted from T3 Code's AntigravityChildWork.ts.
SQLite outcome detection adapted from AntigravityTurnOutcome.ts.
Copyright (c) 2026 T3 Tools Inc. Licensed under MIT (LICENSE-t3code.txt).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from agentnave.acp_core.connection import Message, obj
from agentnave.t3_env import t3_injected_env

_MAX_RECORD = 1 << 20
_HIGH = "MESSAGE_PRIORITY_HIGH"
_LOW = "MESSAGE_PRIORITY_LOW"
_NATIVE_ID = re.compile(r"[\w-]{1,128}", re.ASCII)


def profile_root(env: Mapping[str, str] | None = None) -> Path:
    # Keep legacy profile lookups for ordinary dispatches. Clean-account dispatches clear GEMINI_HOME
    # and supply their own HOME, matching the CLI trajectory directory.
    source = os.environ if env is None else env
    if (gemini_home := source.get("GEMINI_HOME", "").strip()) and (
        "GEMINI_HOME" not in t3_injected_env(source)
    ):
        return Path(gemini_home).expanduser().resolve() / "antigravity-cli"
    home = source.get("HOME") or source.get("USERPROFILE")
    base = Path(home).expanduser() if home else Path.home()
    return base.resolve() / ".gemini" / "antigravity-cli"


def _regular(path: Path) -> os.stat_result:
    info = path.lstat()
    if path.resolve() != path or not stat.S_ISREG(info.st_mode):
        raise ValueError("unlinked regular record required")
    return info


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _database(path: Path) -> sqlite3.Connection:
    wal = path.with_name(path.name + "-wal")
    shm = path.with_name(path.name + "-shm")
    journal = path.with_name(path.name + "-journal")
    present: set[str] = set()
    for name, sidecar in (("wal", wal), ("shm", shm), ("journal", journal)):
        try:
            _regular(sidecar)
            present.add(name)
        except FileNotFoundError:
            pass
    has_wal, has_shm = "wal" in present, "shm" in present
    # SQLite mode=ro creates missing -wal/-shm sidecars on WAL databases, while immutable=1 skips
    # rollback journals; decline unsettled journal states rather than writing or reading dirty pages.
    if has_wal != has_shm or "journal" in present:
        raise FileNotFoundError("unsettled SQLite journal state")
    query = "?mode=ro" if has_wal else "?mode=ro&immutable=1"
    return sqlite3.connect(path.as_uri() + query, uri=True, timeout=0.1)


@dataclass(frozen=True)
class Steps:
    path: Path
    index: int
    identity: tuple[int, int] | None

    @classmethod
    def before(cls, path: Path) -> Steps | None:
        try:
            if path.resolve() != path:
                return None
            info = _regular(path)
        except FileNotFoundError:
            return cls(path, -1, None)
        except (OSError, RuntimeError, ValueError):
            return None
        try:
            with closing(_database(path)) as database:
                row = database.execute("SELECT max(idx) FROM steps").fetchone()
            if _identity(_regular(path)) == _identity(info):
                return cls(path, int(row[0]) if row and row[0] is not None else -1, _identity(info))
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            pass
        return None

    def last_error(self) -> str | None:
        try:
            identity = _identity(_regular(self.path))
            if self.identity is not None and identity != self.identity:
                return None
            with closing(_database(self.path)) as database:
                row = database.execute(
                    "SELECT step_type, substr(step_payload, 1, 16384) "
                    "FROM steps WHERE idx > ? ORDER BY idx DESC LIMIT 1",
                    (self.index,),
                ).fetchone()
            if _identity(_regular(self.path)) == identity and row and row[0] == 17:
                return (
                    row[1].decode(errors="replace")
                    if isinstance(row[1], bytes)
                    else str(row[1] or "")
                )
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            pass
        return None


def _json(path: Path) -> Message:
    try:
        if _regular(path).st_size <= _MAX_RECORD:
            with path.open("rb") as handle:
                return obj(json.loads(handle.read(_MAX_RECORD + 1)))
    except (OSError, RuntimeError, ValueError):
        pass
    return {}


def _records(directory: Path) -> list[Path]:
    try:
        if directory.resolve() == directory:
            paths: list[Path] = []
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.name.endswith(".json") and entry.is_file(follow_symlinks=False):
                        paths.append(Path(entry.path))
                        if len(paths) > 256:
                            return []
            return paths
    except (OSError, RuntimeError, ValueError):
        pass
    return []


def _transcript(path: Path, start: int) -> list[Message]:
    try:
        info = _regular(path)
        if info.st_size <= start:
            return []
        offset = max(start, info.st_size - _MAX_RECORD)
        with path.open("rb") as handle:
            handle.seek(offset)
            if offset > start:
                handle.readline()
            data = handle.read(_MAX_RECORD)
    except (OSError, RuntimeError, ValueError):
        return []
    rows: list[Message] = []
    for line in data.splitlines():
        try:
            row = obj(json.loads(line))
        except ValueError:
            continue
        if row:
            rows.append(row)
    return rows


def _system(root: Path, sid: str) -> Path:
    return root / "brain" / sid / ".system_generated"


def _inbox(system: Path) -> dict[str, Message]:
    return {path.stem: _json(path) for path in _records(system / "messages") if path.stem != "read"}


@dataclass
class NativeTurn:
    sid: str
    root: Path
    steps: Steps | None
    transcript: Path
    offset: int
    initial_inbox: frozenset[str] = frozenset()

    @classmethod
    def before(cls, sid: str) -> NativeTurn:
        root = profile_root()
        system = _system(root, sid)
        path = system / "logs" / "transcript.jsonl"
        try:
            offset = _regular(path).st_size
        except (OSError, RuntimeError, ValueError):
            offset = 0
        initial_inbox = frozenset(_inbox(system).keys())
        return cls(
            sid,
            root,
            Steps.before(root / "conversations" / f"{sid}.db"),
            path,
            offset,
            initial_inbox,
        )

    def model(self) -> str | None:
        for row in reversed(_transcript(self.transcript, self.offset)):
            if row.get("type") == "USER_INPUT":
                break
            if (
                row.get("type") == "PLANNER_RESPONSE"
                and isinstance(model := row.get("model"), str)
                and model.strip()
            ):
                return model.strip()
        return None

    def background(self, child_calls: set[str]) -> tuple[set[str], bool]:
        system = _system(self.root, self.sid)
        inbox = _inbox(system)
        receipts = _json(system / "messages" / "read.json")
        wake = any(
            key not in self.initial_inbox
            and message.get("priority") == _HIGH
            and receipts.get(key) is not True
            and receipts.get(str(message.get("id"))) is not True
            for key, message in inbox.items()
        )
        if not wake:
            rows = _transcript(self.transcript, self.offset)
            last = rows[-1] if rows else {}
            wake = last.get("type") == "SYSTEM_MESSAGE" and _LOW not in str(last.get("content", ""))
        return self._children(system, inbox, child_calls) if child_calls else set(), wake

    def _children(self, system: Path, inbox: dict[str, Message], calls: set[str]) -> set[str]:
        reported: set[str] = set()
        for message in inbox.values():
            sender = message.get("sender")
            child = (
                obj(message.get("sourceMetadata")).get("conversationId")
                if sender == "system"
                else sender
            )
            if isinstance(child, str):
                reported.add(child)
        active: set[str] = set()
        for path in _records(system / "subagents"):
            child = path.stem
            if not _NATIVE_ID.fullmatch(child) or child in reported:
                continue
            record = _json(path)
            if not record or record.get("conversationId") not in (None, child):
                continue
            if record.get("state") in ("SUBAGENT_STATE_KILLED", "SUBAGENT_STATE_COMPLETED"):
                continue
            for msg in _inbox(_system(self.root, child)).values():
                tool = obj(obj(msg.get("sourceMetadata")).get("tool"))
                call = obj(tool.get("toolCall"))
                if (
                    msg.get("sender") == self.sid
                    and tool.get("conversationId") in (None, self.sid)
                    and call.get("name") in ("invoke_subagent", "start_subagent")
                    and isinstance(key := call.get("id"), str)
                    and key in calls
                ):
                    active.add(key)
        return active
