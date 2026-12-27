"""Cross-process FIFO launch gate keyed by a canonical shared directory.

Used by :class:`agentnave.core.InvocationManager` to serialize cold launches that share one
mutable startup cache directory (for example, `agy acp`'s MCP schema cache where concurrent
cold starts race on `<tool>.json.tmp`, google-antigravity/antigravity-cli #2164).

The gate reuses OS file locks from :mod:`agentnave.locks` so crashed waiters or holders release
automatically, enqueues with a single directory scan under a brief `queue.lock`, and waits by
probing only its immediate predecessor (`O(1)` per poll, zero directory scans in the wait loop).
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import stat
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO
from uuid import uuid4

from agentnave.locks import contained_directory, lock_file, release_and_remove

GATES_DIR_NAME = "launch-gates"
POLL_INTERVAL_SECONDS = 0.05

_QUEUE_LOCK_NAME = "queue.lock"
_ACTIVE_LOCK_NAME = "active.lock"
_TICKET_PATTERN = re.compile(r"^(\d{20})-[0-9a-f]{12}\.ticket$")


def _macos_canonical_path(path: Path) -> Path:
    """Resolve on-disk canonical case on macOS via F_GETPATH (preserving case-sensitive volumes)."""
    if sys.platform != "darwin":
        return path
    import fcntl

    f_getpath = getattr(fcntl, "F_GETPATH", 50)
    missing: list[str] = []
    probe = path
    while not probe.exists() and probe != probe.parent:
        missing.append(probe.name)
        probe = probe.parent
    if not probe.exists():
        return path
    try:
        fd = os.open(probe, os.O_RDONLY)
    except OSError:
        return path
    try:
        raw = fcntl.fcntl(fd, f_getpath, bytes(1024))
    except OSError:
        return path
    finally:
        os.close(fd)
    canonical = Path(os.fsdecode(raw.split(b"\0", 1)[0]))
    for part in reversed(missing):
        canonical = canonical / part
    return canonical


def _normalize_gate_path(path_str: str, *, windows: bool) -> str:
    if windows:
        if path_str.upper().startswith("\\\\?\\UNC\\"):
            path_str = "\\\\" + path_str[8:]
        elif path_str.startswith("\\\\?\\"):
            path_str = path_str[4:]
        return path_str.replace("/", "\\").lower()
    return os.path.normcase(path_str)


def canonical_gate_key(directory: Path, *, windows: bool | None = None) -> str:
    """Stable directory-safe hash identifying one canonical shared directory."""
    is_windows = (os.name == "nt") if windows is None else windows
    resolved = directory.resolve()
    if not is_windows and sys.platform == "darwin":
        resolved = _macos_canonical_path(resolved)
    normalized = _normalize_gate_path(str(resolved), windows=is_windows)
    return hashlib.sha256(normalized.encode("utf-8", "surrogateescape")).hexdigest()[:32]


def _ticket_seq(path: Path) -> int | None:
    match = _TICKET_PATTERN.fullmatch(path.name)
    return int(match.group(1)) if match is not None else None


def _ensure_safe_dir(path: Path) -> None:
    if not contained_directory(path):
        raise ValueError(f"Unsafe launch lock directory: {path}")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not contained_directory(path):
        raise ValueError(f"Unsafe launch lock directory: {path}")


def _check_regular_lock_path(path: Path) -> None:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISREG(mode):
        raise ValueError(f"Unsafe launch lock file: {path}")


def _acquire_regular_lock(path: Path, busy_message: str, *, create: bool = True) -> IO[bytes]:
    """Acquire an OS lock while refusing symlinks or non-regular lock targets."""
    _check_regular_lock_path(path)
    handle = lock_file(path, busy_message, create=create)
    try:
        link_info = path.lstat()
        opened_info = os.fstat(handle.fileno())
        if not stat.S_ISREG(link_info.st_mode) or (
            link_info.st_dev,
            link_info.st_ino,
        ) != (opened_info.st_dev, opened_info.st_ino):
            raise ValueError(f"Unsafe launch lock file: {path}")
    except BaseException:
        handle.close()
        raise
    return handle


async def _wait_step(cancel_event: asyncio.Event | None, interval: float) -> bool:
    """Wait one poll step; return False if cancelled before or during the wait."""
    if cancel_event is None:
        await asyncio.sleep(interval)
        return True
    if cancel_event.is_set():
        return False
    with suppress(TimeoutError):
        await asyncio.wait_for(cancel_event.wait(), interval)
    return not cancel_event.is_set()


@dataclass(slots=True)
class LaunchGateLease:
    """Held OS lock for one cold launch; call `release()` on launch-ready or after tree exit."""

    bucket: Path
    _handle: IO[bytes] | None

    @property
    def released(self) -> bool:
        return self._handle is None

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is not None:
            # Never unlink active.lock so every process locks the same inode.
            handle.close()


async def _enqueue(
    bucket: Path, cancel_event: asyncio.Event | None, poll_interval: float
) -> tuple[Path, IO[bytes], list[Path]] | None:
    queue_lock_path = bucket / _QUEUE_LOCK_NAME
    while True:
        if cancel_event is not None and cancel_event.is_set():
            return None
        try:
            queue_handle = _acquire_regular_lock(queue_lock_path, "Launch queue is busy")
            break
        except ValueError as exc:
            if str(exc).startswith("Unsafe launch lock"):
                raise
            if not await _wait_step(cancel_event, poll_interval):
                return None
    try:
        # Capture every earlier ticket once under queue.lock. Because our ticket stays on disk
        # until we hold active.lock, no later arrival can ever receive a smaller seq.
        earlier = sorted(
            (seq, entry) for entry in bucket.iterdir() if (seq := _ticket_seq(entry)) is not None
        )
        my_seq = (earlier[-1][0] if earlier else 0) + 1
        ticket_path = bucket / f"{my_seq:020d}-{uuid4().hex[:12]}.ticket"
        ticket_handle = _acquire_regular_lock(ticket_path, "Launch ticket collision")
        return ticket_path, ticket_handle, [entry for _, entry in earlier]
    finally:
        # Never unlink queue.lock so every process locks the same inode.
        queue_handle.close()


async def acquire_launch_gate(
    lock_root: Path,
    directory: Path,
    cancel_event: asyncio.Event | None = None,
    *,
    poll_interval: float | None = None,
) -> LaunchGateLease | None:
    """Acquire the cross-process FIFO launch gate for `directory`, or None if cancelled."""
    if cancel_event is not None and cancel_event.is_set():
        return None
    interval = POLL_INTERVAL_SECONDS if poll_interval is None else max(0.005, poll_interval)
    bucket = lock_root / canonical_gate_key(directory)
    _ensure_safe_dir(lock_root)
    _ensure_safe_dir(bucket)
    enqueued = await _enqueue(bucket, cancel_event, interval)
    if enqueued is None:
        return None
    ticket_path, ticket_handle, predecessors = enqueued
    active_path = bucket / _ACTIVE_LOCK_NAME
    active_handle: IO[bytes] | None = None
    handed_off = False
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return None
            if predecessors:
                # Probe only our immediate predecessor (O(1), zero directory scans in wait loop).
                prev = predecessors[-1]
                try:
                    probe = _acquire_regular_lock(prev, "Launch ticket is held", create=False)
                except FileNotFoundError:
                    predecessors.pop()
                    continue
                except (OSError, ValueError) as exc:
                    if str(exc).startswith("Unsafe launch lock"):
                        raise
                    if not await _wait_step(cancel_event, interval):
                        return None
                    continue
                # Unlocked ticket belonged to a crashed waiter; sweep it and keep going.
                release_and_remove(probe, prev)
                predecessors.pop()
                continue
            try:
                active_handle = _acquire_regular_lock(active_path, "Launch gate is busy")
                break
            except ValueError as exc:
                if str(exc).startswith("Unsafe launch lock"):
                    raise
                if not await _wait_step(cancel_event, interval):
                    return None
        # Release our queue ticket only AFTER active.lock is held so no later waiter can jump.
        release_and_remove(ticket_handle, ticket_path)
        ticket_handle = None
        lease = LaunchGateLease(bucket, active_handle)
        handed_off = True
        return lease
    finally:
        if ticket_handle is not None:
            release_and_remove(ticket_handle, ticket_path)
        if not handed_off and active_handle is not None:
            active_handle.close()
