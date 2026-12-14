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


def prepare_watch_lock(root: Path, pid: int, boss_key: str) -> Path | None:
    """Best-effort create the fixed 0-byte watch lock file when issuing a watch command.

    Preserves the existing inode if already present and never raises on failure so
    dispatch receipts and snapshot publishing are never blocked by optional watch locks.
    """
    if os.name == "nt":
        return None
    lock_path = watch_lock_path(root, pid, boss_key)
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        flags = os.O_CREAT | os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(lock_path, flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
        finally:
            os.close(fd)
        return lock_path
    except OSError:
        return None


def cleanup_watch_locks(root: Path, pid: int, *, only_idle: bool = False) -> None:
    """Reclaim this server's fixed watch lock files without maintaining extra in-memory state."""
    inbox_dir = root / "inbox"
    prefix = f".watch-{pid}-"
    try:
        entries = list(inbox_dir.iterdir())
    except OSError:
        return
    for path in entries:
        if not (path.name.startswith(prefix) and path.name.endswith(".lock")):
            continue
        if path.is_symlink():
            continue
        if only_idle and os.name != "nt":
            import fcntl

            try:
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            except OSError:
                continue
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    continue
                with suppress(OSError):
                    path.unlink(missing_ok=True)
            finally:
                os.close(fd)
        else:
            with suppress(OSError):
                path.unlink(missing_ok=True)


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
            cleanup_watch_locks(self.root, self.pid, only_idle=True)
            self._last = document
            return
        payload = json.dumps(document, ensure_ascii=False)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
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
        cleanup_watch_locks(self.root, self.pid, only_idle=False)
        self._last = None
