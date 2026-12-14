"""Publish the current process's pending inbox metadata for the App and inbox_watch."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import NotRequired, TypedDict

from agentnave.process_info import read_process_started

_SAFE_KEY = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


def watch_lock_path(root: Path, pid: int, boss_key: str) -> Path:
    """Fixed per-server, per-boss lock file created by the server for read-only flock."""
    token = (
        boss_key
        if _SAFE_KEY.fullmatch(boss_key)
        else hashlib.sha256(boss_key.encode("utf-8")).hexdigest()[:32]
    )
    return root / "inbox" / f".watch-{pid}-{token}.lock"


class InboxItem(TypedDict):
    key: str
    kind: str
    role: str | None
    status: str
    # A review wait already reported that still awaits decide_answers; not unread.
    delivered: NotRequired[bool]


class BossInbox(TypedDict):
    waiting: bool
    in_flight: int
    event_seq: int
    delivered_seq: int
    items: list[InboxItem]


def _default_started_at(pid: int) -> float:
    try:
        return read_process_started(pid)
    except OSError:
        return 0.0


class InboxSnapshot:
    """Replace the file only when the externally visible state changes."""

    def __init__(self, root: Path, pid: int, started_at: float | None = None) -> None:
        self.root = root
        self.path = root / "inbox" / f"{pid}.json"
        self.pid = pid
        self.started_at = _default_started_at(pid) if started_at is None else float(started_at)
        self._last: dict[str, object] | None = None
        self._watch_locks: set[Path] = set()

    def _ensure_watch_lock(self, boss_key: str) -> None:
        """Create the fixed 0-byte watch lock file once, preserving its inode while alive."""
        lock_path = watch_lock_path(self.root, self.pid, boss_key)
        if lock_path in self._watch_locks and lock_path.exists() and not lock_path.is_symlink():
            return
        flags = os.O_CREAT | os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(lock_path, flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return
        finally:
            os.close(fd)
        self._watch_locks.add(lock_path)

    def publish(self, bosses: dict[str, BossInbox]) -> None:
        live = {
            key: value
            for key, value in bosses.items()
            if value["waiting"] or value["items"] or value["in_flight"] > 0
        }
        document: dict[str, object] = {
            "version": 1,
            "pid": self.pid,
            "started_at": self.started_at,
            "bosses": live,
        }
        if document == self._last:
            return
        if not live:
            self.path.unlink(missing_ok=True)
            self._last = document
            return
        payload = json.dumps(document, ensure_ascii=False)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        for boss_key in live:
            self._ensure_watch_lock(boss_key)
        fd, temporary = tempfile.mkstemp(prefix=f".{self.pid}.", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(payload)
            os.replace(temporary, self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)
        # Keep a copy, since callers may mutate their lists after publishing.
        self._last = json.loads(json.dumps(document))

    def close(self) -> None:
        self.path.unlink(missing_ok=True)
        for lock_path in list(self._watch_locks):
            with suppress(OSError):
                lock_path.unlink(missing_ok=True)
        self._watch_locks.clear()
        self._last = None
