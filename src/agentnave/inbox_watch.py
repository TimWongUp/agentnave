"""Read-only inbox watcher for hosts that self-wake on background commands (ADR-0114).

Launched verbatim by a boss via ``<python> -I -m agentnave.inbox_watch <data_root> <pid>
<started_at> <boss_key> [--gather]``; ``--gather`` waits for the whole batch (ADR-0007
2026-12-14 revision). Imports only the standard library and lightweight helpers so
startup stays fast under ``-I``; never connects over MCP, receives results, or prints bodies.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import signal
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal, cast

from agentnave.inbox_snapshot import watch_lock_path
from agentnave.locks import lock_file, release_and_remove
from agentnave.process_info import read_process_started

DEFAULT_TIMEOUT_SECONDS = 7200.0
DEFAULT_POLL_INTERVAL_SECONDS = 0.25
MAX_INBOX_BYTES = 1024 * 1024
# Tolerate small Linux CLOCK_BOOTTIME / wall-clock drift while still rejecting PID reuse.
STARTED_TOLERANCE_SECONDS = 1.0
# With --gather, these undelivered items wake at once: a decision or something gone wrong.
_ATTENTION_KINDS = frozenset({"prompt", "worker_ask", "blocked", "review", "seat_lost"})
_FAILED_ENDS = frozenset({"failed", "blocked", "timed_out", "error"})

type WatchOutcome = Literal[
    "ready",
    "all_done",
    "service_gone",
    "expired",
    "already_watching",
    "watch_unavailable",
]


def _lock_path(root: Path, pid: int, boss_key: str) -> Path:
    return watch_lock_path(root, pid, boss_key)


def _service_status(pid: int, expected_started: float) -> Literal["alive", "gone", "unverifiable"]:
    if pid <= 0:
        return "gone"
    try:
        live_started = read_process_started(pid)
    except PermissionError:
        return "unverifiable"
    except OSError as exc:
        if exc.errno in (errno.EPERM, errno.EACCES):
            return "unverifiable"
        return "gone"
    except (ValueError, IndexError):  # IndexError: truncated /proc/<pid>/stat
        return "gone"
    if abs(live_started - expected_started) < STARTED_TOLERANCE_SECONDS:
        return "alive"
    return "gone"


def _read_snapshot(
    path: Path,
) -> tuple[Literal["ok", "missing", "retry", "denied"], dict[str, object] | None]:
    """Re-open by path on every poll so atomic os.replace updates are observed immediately."""
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
    except FileNotFoundError:
        return "missing", None
    except PermissionError:
        return "denied", None
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EPERM):
            return "denied", None
        return "retry", None
    try:
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_INBOX_BYTES:
                return "retry", None
            raw: object = json.load(stream)
    except (OSError, ValueError, TypeError):
        return "retry", None
    if not isinstance(raw, dict):
        return "retry", None
    return "ok", cast(dict[str, object], raw)


def _acquire_readonly_flock(
    lock_path: Path,
) -> tuple[Literal["locked", "missing", "busy", "unavailable"], int | None]:
    """Acquire an exclusive POSIX flock on a server-created lock file opened read-only.

    Never creates, writes, or unlinks files so standard Workspace Write sandboxes work
    without extra permissions.
    """
    if os.name == "nt":
        return "missing", None
    import fcntl

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    for _ in range(5):
        try:
            fd = os.open(lock_path, flags)
        except FileNotFoundError:
            return "missing", None
        except OSError:
            return "unavailable", None
        verified = False
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return "unavailable", None
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return "busy", None
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    return "busy", None
                return "unavailable", None
            try:
                current = lock_path.stat()
            except FileNotFoundError:
                continue
            if (info.st_dev, info.st_ino) == (current.st_dev, current.st_ino):
                verified = True
                return "locked", fd
        finally:
            if not verified:
                os.close(fd)
    return "unavailable", None


def _int_field(mapping: dict[str, object], name: str) -> int:
    value = mapping.get(name, 0)
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _undelivered(items: object) -> list[dict[str, object]]:
    if not isinstance(items, list):
        return []
    return [
        cast(dict[str, object], item)
        for item in cast(list[object], items)
        if isinstance(item, dict) and cast(dict[str, object], item).get("delivered") is not True
    ]


def _gather_outcome(
    items: object, in_flight: int, event_seq: int, delivered_seq: int
) -> Literal["ready", "all_done"] | None:
    """Wake for a decision or a failure at once; otherwise only once nothing is in flight."""
    fresh = _undelivered(items)
    if any(
        item.get("kind") in _ATTENTION_KINDS or item.get("status") in _FAILED_ENDS for item in fresh
    ):
        return "ready"
    if in_flight > 0:
        return None
    return "ready" if fresh or event_seq > delivered_seq else "all_done"


def _evaluate_snapshot(
    data: dict[str, object], pid: int, started_at: float, boss_key: str, *, gather: bool = False
) -> Literal["ready", "all_done", "service_gone"] | None:
    if data.get("version") != 1 or data.get("pid") != pid:
        return "service_gone"
    file_started = data.get("started_at")
    if isinstance(file_started, (int, float)) and not isinstance(file_started, bool):
        try:
            drift = abs(float(file_started) - started_at)
        except OverflowError:
            return "service_gone"
        if drift >= STARTED_TOLERANCE_SECONDS:
            return "service_gone"
    bosses = data.get("bosses")
    if not isinstance(bosses, dict):
        return None
    entry = cast(dict[str, object], bosses).get(boss_key)
    if entry is None:
        return "all_done"
    if not isinstance(entry, dict):
        return None
    boss = cast(dict[str, object], entry)
    waiting = boss.get("waiting") is True
    in_flight = _int_field(boss, "in_flight")
    event_seq = _int_field(boss, "event_seq")
    delivered_seq = _int_field(boss, "delivered_seq")
    items = boss.get("items")
    if gather:
        return None if waiting else _gather_outcome(items, in_flight, event_seq, delivered_seq)
    has_items = isinstance(items, list) and len(cast(list[object], items)) > 0
    # Unreceived terminal/attention events take priority over in_flight reaching zero.
    if event_seq > delivered_seq and not waiting:
        return "ready"
    if in_flight <= 0 and event_seq <= delivered_seq and not has_items and not waiting:
        return "all_done"
    return None


def watch(
    root: Path,
    pid: int,
    started_at: float,
    boss_key: str,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
    gather: bool = False,
) -> WatchOutcome:
    """Wait until the boss's inbox has a ready event, finishes, expires, or loses its server."""
    snapshot_path = root / "inbox" / f"{pid}.json"
    lock_path = _lock_path(root, pid, boss_key)
    release: Callable[[], None]
    if os.name == "nt":
        # Preserve original Windows lock semantics.
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if lock_path.is_symlink():
                return "already_watching"
            writable_handle = lock_file(lock_path, "already_watching")
        except ValueError:
            return "already_watching"
        except OSError:
            return "watch_unavailable"

        def _release_windows() -> None:
            release_and_remove(writable_handle, lock_path)

        release = _release_windows
    else:
        # POSIX: strictly read-only lock on the server-prepared fixed file; never write/create.
        lock_state, readonly_fd = _acquire_readonly_flock(lock_path)
        if lock_state == "busy":
            return "already_watching"
        if lock_state == "unavailable":
            return "watch_unavailable"
        if lock_state == "missing":
            svc = _service_status(pid, started_at)
            if svc == "gone":
                return "service_gone"
            if svc == "unverifiable":
                return "watch_unavailable"
            snap_status, _snap_data = _read_snapshot(snapshot_path)
            if snap_status == "missing":
                recheck = _service_status(pid, started_at)
                if recheck == "gone":
                    return "service_gone"
                if recheck == "unverifiable":
                    return "watch_unavailable"
                return "all_done"
            return "watch_unavailable"
        if readonly_fd is None:
            return "watch_unavailable"
        fd = readonly_fd

        def _release_posix() -> None:
            os.close(fd)

        release = _release_posix

    deadline = time.monotonic() + max(0.0, timeout)
    poll = max(0.01, interval)
    try:
        while True:
            svc = _service_status(pid, started_at)
            if svc == "gone":
                return "service_gone"
            if svc == "unverifiable":
                return "watch_unavailable"
            status, data = _read_snapshot(snapshot_path)
            if status == "denied":
                return "watch_unavailable"
            if status == "missing":
                recheck = _service_status(pid, started_at)
                if recheck == "gone":
                    return "service_gone"
                if recheck == "unverifiable":
                    return "watch_unavailable"
                return "all_done"
            if status == "ok" and data is not None:
                outcome = _evaluate_snapshot(data, pid, started_at, boss_key, gather=gather)
                if outcome is not None:
                    if outcome == "all_done":
                        recheck = _service_status(pid, started_at)
                        if recheck == "gone":
                            return "service_gone"
                        if recheck == "unverifiable":
                            return "watch_unavailable"
                    return outcome
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "expired"
            time.sleep(min(poll, remaining))
    finally:
        release()


def _terminate(signum: int, _frame: object) -> None:
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -I -m agentnave.inbox_watch")
    parser.add_argument("data_root", type=Path)
    parser.add_argument("pid", type=int)
    parser.add_argument("started_at", type=float)
    parser.add_argument("boss_key")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--interval", type=float, default=DEFAULT_POLL_INTERVAL_SECONDS)
    parser.add_argument("--gather", action="store_true")
    args = parser.parse_args(argv)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _terminate)
    outcome = watch(
        args.data_root,
        args.pid,
        args.started_at,
        args.boss_key,
        timeout=args.timeout,
        interval=args.interval,
        gather=args.gather,
    )
    sys.stdout.write(f"{outcome}\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
