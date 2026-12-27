"""Age-based workspace cleanup, serialized with App and server conversation writers."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import stat
import threading
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from agentnave.collab.mail_db import MailDB
from agentnave.db import NAME, SCHEMA_VERSION, prune_workspace_links, remove_conversations
from agentnave.locks import (
    contained_directory,
    conversation_lock_path,
    lock_file,
    locked_conversations,
    release_and_remove,
    remove_attachment_dir,
    remove_attachments,
    remove_seat,
    remove_seats,
    remove_timeline_dir,
)
from agentnave.members import read_history_retention_days
from agentnave.score_tasks import SCORES_DIR, is_pid_alive
from agentnave.seat_picks import SEAT_PICKS_DIR
from agentnave.store import BOT_ROOM_HOST
from agentnave.update_guard import read_active_guard

_LOG = logging.getLogger(__name__)
_CANDIDATE = Path(__file__).with_name("retention-candidate.sql").read_text(encoding="utf-8")
_INTERVAL = 24 * 60 * 60
_GUARD_RETRY_INTERVAL = 5.0
SEAT_PICKS_KEEP_DAYS = 7
GLOBAL_LOCK = "history-retention.lock"


def _exists(connection: sqlite3.Connection, id_: str) -> bool:
    # The cleanup connection is in autocommit mode: every call gets a new snapshot.
    return (
        # NOCASE: a file name differing only in case is the same file on APFS and NTFS.
        connection.execute(
            "SELECT 1 FROM conversations WHERE id = ? COLLATE NOCASE", (id_,)
        ).fetchone()
        is not None
    )


def _sweep_locks(
    connection: sqlite3.Connection, root: Path, now: float, stopped: Callable[[], bool]
) -> None:
    if not contained_directory(root / "locks"):
        return
    for path in (root / "locks").glob("*.lock"):
        if stopped():
            break
        try:
            id_ = path.stem
            if conversation_lock_path(root, id_) is None or _exists(connection, id_):
                continue
            if now - path.lstat().st_mtime < 3600:
                continue
            with lock_file(path, "Conversation is in use", create=False) as guard:
                if not _exists(connection, id_):
                    release_and_remove(guard, path)
        except (FileNotFoundError, ValueError):
            continue
        except Exception:
            _LOG.exception("History retention skipped orphan lock %s", path)


def _sweep_directories(
    connection: sqlite3.Connection,
    root: Path,
    now: float,
    stopped: Callable[[], bool],
    name: str,
    remove: Callable[[Path, str], bool],
) -> None:
    if not contained_directory(root / name) or not contained_directory(root / "locks"):
        return
    for directory in (root / name).glob("*"):
        if stopped():
            break
        try:
            id_ = directory.name
            path = conversation_lock_path(root, id_)
            if path is None or _exists(connection, id_):
                continue
            info = directory.lstat()
            if (
                not (stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode))
                or now - info.st_mtime < _INTERVAL
            ):
                continue
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with lock_file(path, "Conversation is in use") as guard:
                if not _exists(connection, id_) and remove(root, id_):
                    release_and_remove(guard, path)
        except (FileNotFoundError, ValueError):
            continue
        except Exception:
            _LOG.exception("History retention skipped orphan directory %s", directory)


def _sweep_attachments(
    connection: sqlite3.Connection,
    root: Path,
    now: float,
    stopped: Callable[[], bool],
) -> None:
    _sweep_directories(connection, root, now, stopped, "attachments", remove_attachment_dir)


def _expire_handoffs(connection: sqlite3.Connection, cutoff: int) -> tuple[list[str], list[str]]:
    expired_handoffs: list[str] = []
    pruned_empty: list[str] = []
    connection.execute("BEGIN IMMEDIATE")
    try:
        # Read and delete under the same write transaction, excluding a concurrent claim.
        for id_, released in connection.execute(
            "SELECT id, released FROM workspaces WHERE pending = 1 AND coalesce(owner_host, '') != ? "
            "AND NOT EXISTS "
            "(SELECT 1 FROM conversations WHERE manager_session = workspaces.id)",
            (BOT_ROOM_HOST,),
        ).fetchall():
            timestamp = _timestamp(released)
            if timestamp is not None and timestamp < cutoff:
                connection.execute("DELETE FROM workspaces WHERE id = ?", (id_,))
                expired_handoffs.append(str(id_))
        for (id_,) in connection.execute(
            "SELECT id FROM workspaces WHERE pending = 0 AND coalesce(owner_host, '') != ? "
            "AND NOT EXISTS "
            "(SELECT 1 FROM conversations WHERE manager_session = workspaces.id) "
            "AND (title IS NULL OR NOT ("
            "owner != coalesce(origin, id) OR previous_host IS NOT NULL "
            "OR EXISTS (SELECT 1 FROM workspace_links WHERE source_workspace = workspaces.id)))",
            (BOT_ROOM_HOST,),
        ).fetchall():
            connection.execute("DELETE FROM workspaces WHERE id = ?", (id_,))
            pruned_empty.append(str(id_))
        connection.execute(
            "DELETE FROM former_bosses WHERE workspace NOT IN (SELECT id FROM workspaces)"
        )
        prune_workspace_links(connection)
        for source, target_boss, claimed_at in connection.execute(
            "SELECT source_workspace, target_boss, claimed_at FROM workspace_links "
            "WHERE target_workspace IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM conversations WHERE manager_session = workspace_links.source_workspace) "
            "AND NOT EXISTS (SELECT 1 FROM workspaces WHERE id = workspace_links.source_workspace AND title IS NOT NULL)"
        ).fetchall():
            timestamp = _timestamp(claimed_at)
            if timestamp is not None and timestamp < cutoff:
                connection.execute(
                    "DELETE FROM workspace_links WHERE source_workspace = ? AND target_boss = ?",
                    (source, target_boss),
                )
        connection.commit()
    finally:
        if connection.in_transaction:
            connection.rollback()
    return expired_handoffs, pruned_empty


def _workspace_ids(connection: sqlite3.Connection, anchor: str) -> list[str]:
    row = connection.execute(
        "SELECT manager_session FROM conversations WHERE id = ?", (anchor,)
    ).fetchone()
    if row is None:
        return []
    session = row[0]
    return [
        row[0]
        for row in connection.execute(
            "SELECT id FROM conversations WHERE manager_session = ? ORDER BY id", (session,)
        )
    ]


def _timestamp(value: object) -> int | None:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})",
        value,
    ):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return None
        delta = parsed - datetime(1970, 1, 1, tzinfo=UTC)
        return (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000
    except (ValueError, OverflowError, OSError):
        return None


def _handoff_before(
    connection: sqlite3.Connection,
    workspace: str | None,
    cutoff: int,
    *,
    require_timestamp: bool = False,
) -> bool:
    if workspace is None:
        return not require_timestamp
    seen = False
    row = connection.execute(
        "SELECT pending, released FROM workspaces WHERE id = ?", (workspace,)
    ).fetchone()
    if row is not None:
        if row[0]:
            return False
        if row[1] is not None:
            ts = _timestamp(row[1])
            if ts is None or ts >= cutoff:
                return False
            seen = True
    for (claimed_at,) in connection.execute(
        "SELECT claimed_at FROM workspace_links WHERE source_workspace = ?", (workspace,)
    ).fetchall():
        ts = _timestamp(claimed_at)
        if ts is None or ts >= cutoff:
            return False
        seen = True
    return seen or not require_timestamp


def _eligible(connection: sqlite3.Connection, ids: list[str], cutoff: int) -> bool:
    session = connection.execute(
        "SELECT manager_session FROM conversations WHERE id = ?", (ids[0],)
    ).fetchone()
    if session is None or not _handoff_before(connection, session[0], cutoff):
        return False
    for id_ in ids:
        row = connection.execute(_CANDIDATE, (id_,)).fetchone()
        if row is None or row[2]:
            return False
        if row[1] is None:
            _LOG.warning(
                "History retention skipped conversation %s: unreadable or missing view", id_
            )
            return False
        try:
            view = cast(dict[str, object], json.loads(row[1]))
            summary = cast(dict[str, object], view["summary"])
            updated = _timestamp(summary["updated"])
        except (ValueError, TypeError, KeyError):
            _LOG.exception("History retention skipped conversation %s: unreadable view", id_)
            return False
        created = _timestamp(row[0])
        if created is None or updated is None or max(created, updated) >= cutoff:
            return False
    return True


def _remove(connection: sqlite3.Connection, root: Path, ids: list[str], cutoff: int) -> bool:
    try:
        return _remove_locked(connection, root, ids, cutoff)
    except ValueError:
        return False


def _remove_locked(connection: sqlite3.Connection, root: Path, ids: list[str], cutoff: int) -> bool:
    with locked_conversations(root, ids):
        connection.execute("BEGIN IMMEDIATE")
        try:
            if _workspace_ids(connection, ids[0]) != ids or not _eligible(connection, ids, cutoff):
                return False
            group = connection.execute(
                "SELECT manager_session FROM conversations WHERE id = ?", (ids[0],)
            ).fetchone()[0]
            remove_conversations(connection, ids)
            connection.execute(
                "DELETE FROM workspaces WHERE pending != 1 AND coalesce(owner_host, '') != ? "
                "AND NOT EXISTS "
                "(SELECT 1 FROM conversations WHERE manager_session = workspaces.id) "
                "AND (id IS ? OR title IS NULL "
                "OR NOT (pending = 1 OR owner != coalesce(origin, id) OR previous_host IS NOT NULL "
                "OR EXISTS (SELECT 1 FROM workspace_links WHERE source_workspace = workspaces.id)))",
                (BOT_ROOM_HOST, group),
            )
            connection.execute(
                "DELETE FROM former_bosses WHERE workspace NOT IN (SELECT id FROM workspaces)"
            )
            prune_workspace_links(connection)
            connection.commit()
            remove_seats(root, ids)
            remove_attachments(root, ids)
            for id_ in ids:
                remove_timeline_dir(root, id_)
            mail = MailDB(root)
            try:
                mail.delete_conversations(ids)
                if group is not None:
                    still_live = connection.execute(
                        "SELECT 1 FROM workspaces WHERE id = ? "
                        "UNION SELECT 1 FROM conversations WHERE manager_session = ? LIMIT 1",
                        (group, group),
                    ).fetchone()
                    if still_live is None:
                        mail.delete_workspaces([group])
            except Exception:
                _LOG.exception("History retention skipped mail.db cleanup for %s", ids)
            return True
        finally:
            if connection.in_transaction:
                connection.rollback()


def _cleanup_claimed_empty_workspaces(
    connection: sqlite3.Connection, cutoff: int, stopped: Callable[[], bool]
) -> list[str]:
    removed: list[str] = []
    rows = connection.execute(
        "SELECT id FROM workspaces WHERE pending = 0 AND title IS NOT NULL "
        "AND coalesce(owner_host, '') != ? "
        "AND NOT EXISTS (SELECT 1 FROM conversations WHERE manager_session = workspaces.id) "
        "AND (owner != coalesce(origin, id) OR previous_host IS NOT NULL "
        "OR EXISTS (SELECT 1 FROM workspace_links WHERE source_workspace = workspaces.id)) "
        "ORDER BY id",
        (BOT_ROOM_HOST,),
    ).fetchall()
    for (id_,) in rows:
        if stopped():
            break
        if not _handoff_before(connection, id_, cutoff, require_timestamp=True):
            continue
        connection.execute("BEGIN IMMEDIATE")
        try:
            still_empty = connection.execute(
                "SELECT 1 FROM workspaces WHERE id = ? AND pending = 0 AND title IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM conversations WHERE manager_session = ?)",
                (id_, id_),
            ).fetchone()
            if still_empty is None or not _handoff_before(
                connection, id_, cutoff, require_timestamp=True
            ):
                continue
            connection.execute("DELETE FROM workspaces WHERE id = ?", (id_,))
            connection.execute(
                "DELETE FROM former_bosses WHERE workspace NOT IN (SELECT id FROM workspaces)"
            )
            prune_workspace_links(connection)
            connection.commit()
            removed.append(str(id_))
        finally:
            if connection.in_transaction:
                connection.rollback()
    return removed


def _score_is_active(status_path: Path) -> bool:
    if not status_path.is_file() or status_path.is_symlink():
        return False
    try:
        doc: object = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(doc, dict):
        return False
    obj = cast(dict[str, object], doc)
    if obj.get("status") != "running":
        return False
    pid = obj.get("pid")
    return isinstance(pid, int) and not isinstance(pid, bool) and is_pid_alive(pid)


# A task's status, results and write-once check metadata expire together (ADR-0149 §4).
_SCORE_FILE = re.compile(r"(score-[0-9a-f]{12})(?:\.json|\.jsonl|\.checks\.json)")


def _sweep_scores(root: Path, now: float, days: int | None, stopped: Callable[[], bool]) -> int:
    """Delete expired score status, result and check files under data_root/scores (ADR-0046,
    ADR-0149)."""
    if days is None:
        return 0
    scores_dir = root / SCORES_DIR
    if not scores_dir.is_dir() or not contained_directory(scores_dir):
        return 0
    cutoff = now - days * _INTERVAL
    groups: dict[str, list[Path]] = {}
    for entry in sorted(scores_dir.iterdir()):
        if (match := _SCORE_FILE.fullmatch(entry.name)) is None:
            continue
        groups.setdefault(match[1], []).append(entry)
    removed = 0
    for score_id, paths in groups.items():
        if stopped():
            break
        try:
            if _score_is_active(scores_dir / f"{score_id}.json"):
                continue
            mtimes: list[float] = []
            for path in paths:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode):
                    mtimes = []
                    break
                mtimes.append(info.st_mtime)
            if not mtimes or max(mtimes) >= cutoff:
                continue
            for path in paths:
                path.unlink(missing_ok=True)
            removed += 1
        except (FileNotFoundError, OSError):
            _LOG.exception("History retention skipped score %s", score_id)
    return removed


_DAY_FILE = re.compile(r"\d{4}-\d{2}-\d{2}\.jsonl")


def _sweep_seat_picks(root: Path, now: float) -> None:
    """Delete whole day files of seat picks older than a week, whatever the history retention:
    they are a pick log, not history (ADR-0150)."""
    folder = root / SEAT_PICKS_DIR
    if not folder.is_dir() or not contained_directory(folder):
        return
    cutoff = now - SEAT_PICKS_KEEP_DAYS * _INTERVAL
    for entry in folder.iterdir():
        if not _DAY_FILE.fullmatch(entry.name):
            continue
        try:
            info = entry.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_mtime < cutoff:
                entry.unlink(missing_ok=True)
        except OSError:
            _LOG.exception("History retention skipped seat picks %s", entry.name)


def cleanup(
    root: Path, *, now: float | None = None, stopped: Callable[[], bool] = lambda: False
) -> int:
    """Delete expired workspaces, score results and seat picks; lock contention skips this pass.

    Each workspace is atomic. Orphan resources expire even when history is kept forever.
    """
    if read_active_guard(root) is not None:
        return 0
    days = read_history_retention_days(root)
    has_db = (root / NAME).is_file()
    has_scores = (root / SCORES_DIR).is_dir() and contained_directory(root / SCORES_DIR)
    has_picks = (root / SEAT_PICKS_DIR).is_dir()
    if not has_db and not has_scores and not has_picks:
        return 0
    try:
        guard = lock_file(root / GLOBAL_LOCK, "Another service is cleaning history")
    except ValueError:
        return 0
    current = time.time() if now is None else now
    with guard:
        removed = _sweep_scores(root, current, days, stopped)
        _sweep_seat_picks(root, current)
        if not has_db or stopped():
            return removed
        with closing(
            sqlite3.connect(
                (root / NAME).resolve().as_uri() + "?mode=rw", uri=True, isolation_level=None
            )
        ) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA synchronous = FULL")
            connection.execute("PRAGMA journal_size_limit = 8388608")
            if connection.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                return removed
            _sweep_locks(connection, root, current, stopped)
            _sweep_directories(connection, root, current, stopped, "seats", remove_seat)
            _sweep_attachments(connection, root, current, stopped)
            _sweep_directories(connection, root, current, stopped, "timelines", remove_timeline_dir)
            if stopped():
                return removed
            expired_handoffs, pruned_empty = _expire_handoffs(
                connection, int((current - 90 * _INTERVAL) * 1000)
            )
            _cleanup_mail_workspaces(root, expired_handoffs)
            if days is None:
                return removed
            cutoff = int(current * 1000) - days * _INTERVAL * 1000
            _cleanup_mail_workspaces(
                root, pruned_empty, older_than=datetime.fromtimestamp(cutoff / 1000, tz=UTC)
            )
            seen: set[str] = set()
            for (anchor,) in connection.execute(
                "SELECT id FROM conversations ORDER BY id"
            ).fetchall():
                if stopped():
                    break
                if anchor in seen:
                    continue
                try:
                    ids = _workspace_ids(connection, anchor)
                    seen.update(ids)
                    if (
                        ids
                        and _eligible(connection, ids, cutoff)
                        and _remove(connection, root, ids, cutoff)
                    ):
                        removed += 1
                except Exception:
                    # A single damaged workspace must not prevent healthy workspaces expiring.
                    # _remove rolls back its transaction and releases its locks before this log.
                    _LOG.exception("History retention skipped workspace anchored by %s", anchor)
            if not stopped():
                claimed_ws = _cleanup_claimed_empty_workspaces(connection, cutoff, stopped)
                removed += len(claimed_ws)
                _cleanup_mail_workspaces(root, claimed_ws)
            return removed


def _cleanup_mail_workspaces(
    root: Path, deleted_workspaces: list[str], *, older_than: datetime | None = None
) -> None:
    """Remove mail.db rows ONLY for workspaces actually deleted by retention (V8)."""
    if not deleted_workspaces:
        return
    mail = MailDB(root)
    if not mail.exists():
        return
    try:
        mail.delete_workspaces(deleted_workspaces, older_than=older_than)
    except Exception:
        _LOG.exception("History retention skipped mail.db cleanup for %s", deleted_workspaces)


class Retention:
    """One joined background thread; never uses the event loop's database connection."""

    def __init__(self, root: Path, *, auto_start: bool = True) -> None:
        self.root = root
        self._stop = threading.Event()
        self._busy = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        if auto_start:
            self.start()

    def start(self) -> None:
        with self._lock:
            if self._stop.is_set() or self._thread is not None:
                return
            thread = threading.Thread(target=self._run, name="history-retention")
            thread.start()
            self._thread = thread

    def _run(self) -> None:
        while not self._stop.is_set():
            if read_active_guard(self.root) is not None:
                if self._stop.wait(_GUARD_RETRY_INTERVAL):
                    break
                continue
            self._busy.set()
            try:
                cleanup(self.root, stopped=self._stop.is_set)
            except Exception:
                _LOG.exception("History retention pass failed; history preserved for retry")
            finally:
                self._busy.clear()
            if self._stop.wait(_INTERVAL):
                break

    async def close(self) -> None:
        with self._lock:
            self._stop.set()
            thread = self._thread
        if thread is None:
            return
        # Do not cancel an in-flight workspace transaction or let relay replacement kill it.
        await asyncio.to_thread(thread.join)

    def restart_safe(self) -> bool:
        return not self._busy.is_set()
