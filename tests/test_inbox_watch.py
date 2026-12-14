from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from agentnave import inbox_watch
from agentnave.inbox_snapshot import InboxSnapshot, prepare_watch_lock, watch_lock_path
from agentnave.process_info import read_process_started


def _write_snapshot(
    root: Path,
    pid: int,
    started_at: float,
    bosses: dict[str, dict[str, object]],
) -> Path:
    inbox_dir = root / "inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    path = inbox_dir / f"{pid}.json"
    tmp = inbox_dir / f".{pid}.tmp"
    tmp.write_text(
        json.dumps(
            {"version": 1, "pid": pid, "started_at": started_at, "bosses": bosses},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    os.replace(tmp, path)
    for boss_key in bosses:
        prepare_watch_lock(root, pid, boss_key)
    return path


def _wait_until_locked(
    lock_path: Path,
    proc: subprocess.Popen[str],
    *,
    timeout: float = 5.0,
) -> None:
    """Wait until `proc` actually holds the OS lock on `lock_path` (not just file creation)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        assert proc.poll() is None, proc.communicate()
        if sys.platform == "win32":
            import msvcrt

            try:
                with lock_path.open("r+b") as probe:
                    # On Windows, inbox_watch writes b"0" before locking byte 0.
                    if os.fstat(probe.fileno()).st_size > 0:
                        probe.seek(0)
                        try:
                            msvcrt.locking(probe.fileno(), msvcrt.LK_NBLCK, 1)
                        except OSError:
                            return
                        probe.seek(0)
                        msvcrt.locking(probe.fileno(), msvcrt.LK_UNLCK, 1)
            except FileNotFoundError:
                pass
            except OSError:
                return
        else:
            import fcntl

            try:
                probe_fd = os.open(lock_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            except FileNotFoundError:
                pass
            else:
                try:
                    try:
                        fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        return
                    except OSError as exc:
                        if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                            return
                        raise
                finally:
                    os.close(probe_fd)
        time.sleep(0.01)
    pytest.fail(f"watcher did not acquire lock within {timeout}s: {lock_path}")


def _run_watch(
    root: Path,
    pid: int,
    started_at: float,
    boss_key: str,
    *,
    timeout: float = 5.0,
    interval: float = 0.02,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "agentnave.inbox_watch",
            str(root),
            str(pid),
            f"{started_at:.6f}",
            boss_key,
            "--timeout",
            str(timeout),
            "--interval",
            str(interval),
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )


def test_watch_ready_takes_priority_over_zero_in_flight_and_respects_waiting(
    tmp_path: Path,
) -> None:
    pid = os.getpid()
    started = read_process_started(pid)
    boss = "s-boss-ready"
    # While waiting=True with an unreceived event, watcher must not exit ready yet.
    _write_snapshot(
        tmp_path,
        pid,
        started,
        {
            boss: {
                "waiting": True,
                "in_flight": 0,
                "event_seq": 1,
                "delivered_seq": 0,
                "items": [
                    {"key": "task_end:1", "kind": "task_end", "role": None, "status": "succeeded"}
                ],
            }
        },
    )
    proc = subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-m",
            "agentnave.inbox_watch",
            str(tmp_path),
            str(pid),
            f"{started:.6f}",
            boss,
            "--timeout",
            "5",
            "--interval",
            "0.02",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        time.sleep(0.1)
        assert proc.poll() is None
        # Once waiting clears, unreceived terminal event (in_flight=0) must return ready, not all_done.
        _write_snapshot(
            tmp_path,
            pid,
            started,
            {
                boss: {
                    "waiting": False,
                    "in_flight": 0,
                    "event_seq": 1,
                    "delivered_seq": 0,
                    "items": [
                        {
                            "key": "task_end:1",
                            "kind": "task_end",
                            "role": None,
                            "status": "succeeded",
                        }
                    ],
                }
            },
        )
        stdout, stderr = proc.communicate(timeout=5)
        assert proc.returncode == 0, stderr
        assert stdout == "ready\n"
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)


def test_watch_all_done_when_zero_in_flight_or_entry_removed(tmp_path: Path) -> None:
    pid = os.getpid()
    started = read_process_started(pid)
    boss = "s-boss-done"
    _write_snapshot(
        tmp_path,
        pid,
        started,
        {
            boss: {
                "waiting": False,
                "in_flight": 0,
                "event_seq": 2,
                "delivered_seq": 2,
                "items": [],
            }
        },
    )
    result = _run_watch(tmp_path, pid, started, boss)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "all_done\n"

    # Also all_done when snapshot file is absent while the service process is still alive.
    (tmp_path / "inbox" / f"{pid}.json").unlink()
    missing = _run_watch(tmp_path, pid, started, boss)
    assert missing.returncode == 0, missing.stderr
    assert missing.stdout == "all_done\n"


def test_watch_service_gone_on_wrong_start_time_or_dead_pid(tmp_path: Path) -> None:
    pid = os.getpid()
    started = read_process_started(pid)
    boss = "s-boss-gone"
    _write_snapshot(
        tmp_path,
        pid,
        started,
        {boss: {"waiting": False, "in_flight": 1, "event_seq": 0, "delivered_seq": 0, "items": []}},
    )
    # Wrong started_at simulates PID reuse.
    reused = _run_watch(tmp_path, pid, started - 30.0, boss)
    assert reused.returncode == 0, reused.stderr
    assert reused.stdout == "service_gone\n"

    # A child that already exited has a dead PID.
    exited = subprocess.run([sys.executable, "-c", "pass"], check=True)
    assert exited.returncode == 0
    dead = _run_watch(tmp_path, 999_999_999, started, boss)
    assert dead.returncode == 0, dead.stderr
    assert dead.stdout == "service_gone\n"

    # An out-of-range started_at must not crash the watcher.
    huge: dict[str, object] = {"version": 1, "pid": pid, "started_at": 10**400, "bosses": {}}
    assert inbox_watch._evaluate_snapshot(huge, pid, started, boss) == "service_gone"  # pyright: ignore[reportPrivateUsage]


def test_watch_expired_after_timeout(tmp_path: Path) -> None:
    pid = os.getpid()
    started = read_process_started(pid)
    boss = "s-boss-expired"
    _write_snapshot(
        tmp_path,
        pid,
        started,
        {boss: {"waiting": False, "in_flight": 1, "event_seq": 0, "delivered_seq": 0, "items": []}},
    )
    result = _run_watch(tmp_path, pid, started, boss, timeout=0.08, interval=0.02)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "expired\n"


def test_watch_already_watching_locks_per_boss_and_releases_on_exit(tmp_path: Path) -> None:
    pid = os.getpid()
    started = read_process_started(pid)
    boss = "s-boss-lock"
    _write_snapshot(
        tmp_path,
        pid,
        started,
        {boss: {"waiting": False, "in_flight": 1, "event_seq": 0, "delivered_seq": 0, "items": []}},
    )
    first = subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-m",
            "agentnave.inbox_watch",
            str(tmp_path),
            str(pid),
            f"{started:.6f}",
            boss,
            "--timeout",
            "5",
            "--interval",
            "0.02",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        lock_file_path = inbox_watch._lock_path(tmp_path, pid, boss)  # pyright: ignore[reportPrivateUsage]
        _wait_until_locked(lock_file_path, first)
        second = _run_watch(tmp_path, pid, started, boss, timeout=0.5, interval=0.01)
        assert second.returncode == 0, second.stderr
        assert second.stdout == "already_watching\n"

        # Finish the first watcher and verify a third watcher can now acquire the lock.
        _write_snapshot(
            tmp_path,
            pid,
            started,
            {
                boss: {
                    "waiting": False,
                    "in_flight": 0,
                    "event_seq": 1,
                    "delivered_seq": 0,
                    "items": [
                        {
                            "key": "task_end:1",
                            "kind": "task_end",
                            "role": None,
                            "status": "succeeded",
                        }
                    ],
                }
            },
        )
        stdout, stderr = first.communicate(timeout=5)
        assert first.returncode == 0, stderr
        assert stdout == "ready\n"
    finally:
        if first.poll() is None:
            first.terminate()
            first.wait(timeout=5)

    # After release, a new watcher succeeds immediately.
    _write_snapshot(tmp_path, pid, started, {})
    third = _run_watch(tmp_path, pid, started, boss)
    assert third.returncode == 0, third.stderr
    assert third.stdout == "all_done\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX read-only flock and directory permissions")
def test_watch_readonly_inbox_mutex_without_writing_or_unlinking(tmp_path: Path) -> None:
    if sys.platform == "win32":
        pytest.skip("POSIX read-only flock and directory permissions")
    pid = os.getpid()
    started = read_process_started(pid)
    boss = "s-boss-ro"
    snapshot = InboxSnapshot(tmp_path, pid, started_at=started)
    snapshot.publish(
        {
            boss: {
                "waiting": False,
                "in_flight": 1,
                "event_seq": 0,
                "delivered_seq": 0,
                "items": [],
            }
        }
    )
    inbox_dir = tmp_path / "inbox"
    lock_path = watch_lock_path(tmp_path, pid, boss)
    assert prepare_watch_lock(tmp_path, pid, boss) == lock_path
    assert lock_path.is_file()
    lock_inode = lock_path.stat().st_ino

    # Simulate a Workspace Write sandbox where ~/.agentnave/inbox is strictly read-only.
    lock_path.chmod(0o444)
    inbox_dir.chmod(0o555)
    first: subprocess.Popen[str] | None = None
    try:
        first = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-m",
                "agentnave.inbox_watch",
                str(tmp_path),
                str(pid),
                f"{started:.6f}",
                boss,
                "--timeout",
                "5",
                "--interval",
                "0.02",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        _wait_until_locked(lock_path, first)

        second = _run_watch(tmp_path, pid, started, boss, timeout=0.5, interval=0.01)
        assert second.returncode == 0, second.stderr
        assert second.stdout == "already_watching\n"

        # Server (outside sandbox) publishes a ready event; watcher observes it read-only.
        inbox_dir.chmod(0o700)
        snapshot.publish(
            {
                boss: {
                    "waiting": False,
                    "in_flight": 0,
                    "event_seq": 1,
                    "delivered_seq": 0,
                    "items": [
                        {
                            "key": "task_end:1",
                            "kind": "task_end",
                            "role": None,
                            "status": "succeeded",
                        }
                    ],
                }
            }
        )
        inbox_dir.chmod(0o555)
        stdout, stderr = first.communicate(timeout=5)
        assert first.returncode == 0, stderr
        assert stdout == "ready\n"
        # Watcher never unlinked or replaced the server-owned fixed lock file.
        assert lock_path.is_file()
        assert lock_path.stat().st_ino == lock_inode
    finally:
        if first is not None and first.poll() is None:
            first.terminate()
            first.wait(timeout=5)
        inbox_dir.chmod(0o700)
        if lock_path.exists():
            lock_path.chmod(0o600)
        snapshot.close()
    assert not lock_path.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission error semantics")
def test_watch_unavailable_on_denied_process_snapshot_or_missing_readonly_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = os.getpid()
    started = read_process_started(pid)
    boss = "s-boss-denied"
    snapshot = InboxSnapshot(tmp_path, pid, started_at=started)
    snapshot.publish(
        {
            boss: {
                "waiting": False,
                "in_flight": 1,
                "event_seq": 0,
                "delivered_seq": 0,
                "items": [],
            }
        }
    )
    lock_path = watch_lock_path(tmp_path, pid, boss)
    assert prepare_watch_lock(tmp_path, pid, boss) == lock_path

    # Sandbox denying read_process_started (EPERM/EACCES) must return watch_unavailable, not all_done/service_gone.
    def deny_started(_pid: int) -> float:
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(inbox_watch, "read_process_started", deny_started)
    assert inbox_watch.watch(tmp_path, pid, started, boss, timeout=0.1, interval=0.01) == (
        "watch_unavailable"
    )
    monkeypatch.undo()

    # Missing lock file on POSIX fails closed to watch_unavailable without ever creating a file.
    lock_path.unlink()
    assert inbox_watch.watch(tmp_path, pid, started, boss, timeout=0.1, interval=0.01) == (
        "watch_unavailable"
    )
    assert not lock_path.exists()

    # Symlink at lock_path is rejected as watch_unavailable.
    target = tmp_path / "outside.lock"
    target.write_text("", encoding="utf-8")
    lock_path.symlink_to(target)
    assert inbox_watch.watch(tmp_path, pid, started, boss, timeout=0.1, interval=0.01) == (
        "watch_unavailable"
    )
    lock_path.unlink()
    snapshot.close()


def test_gather_watch_waits_for_the_batch_but_wakes_on_decisions_and_failures(
    tmp_path: Path,
) -> None:
    pid = os.getpid()
    started = read_process_started(pid)
    boss = "s-boss-gather"

    def evaluate(items: list[Any], in_flight: int, **extra: object) -> object:
        entry: dict[str, object] = {
            "waiting": False,
            "in_flight": in_flight,
            "event_seq": len(items),
            "delivered_seq": 0,
            "items": items,
            **extra,
        }
        data: dict[str, object] = {
            "version": 1,
            "pid": pid,
            "started_at": started,
            "bosses": {boss: entry},
        }
        return inbox_watch._evaluate_snapshot(data, pid, started, boss, gather=True)  # pyright: ignore[reportPrivateUsage]

    ended = {"key": "task_end:a", "kind": "task_end", "status": "succeeded"}
    # Part of the batch ending normally keeps waiting; without --gather it is ready at once.
    assert evaluate([ended], 1) is None
    data: dict[str, object] = {
        "version": 1,
        "pid": pid,
        "started_at": started,
        "bosses": {
            boss: {
                "waiting": False,
                "in_flight": 1,
                "event_seq": 1,
                "delivered_seq": 0,
                "items": [ended],
            }
        },
    }
    assert inbox_watch._evaluate_snapshot(data, pid, started, boss) == "ready"  # pyright: ignore[reportPrivateUsage]
    # The last end of the batch wakes once; an empty batch is all done.
    assert evaluate([ended], 0) == "ready"
    assert evaluate([], 0) == "all_done"
    # Decisions and failures wake while other work still runs.
    for item in (
        {"key": "prompt:b:1", "kind": "prompt", "status": "prompt_pending"},
        {"key": "worker_ask:b:1", "kind": "worker_ask", "status": "worker_ask_pending"},
        {"key": "blocked:b:progress_stalled", "kind": "blocked", "status": "execution_blocked"},
        {"key": "review:r:a:a:1", "kind": "review", "status": "review_needed"},
        {"key": "seat_lost:r:a:a:1", "kind": "seat_lost", "status": "failed"},
        {"key": "task_end:c", "kind": "task_end", "status": "failed"},
        {"key": "task_end:d", "kind": "task_end", "status": "blocked"},
        {"key": "score_end:s", "kind": "score_end", "status": "error"},
    ):
        assert evaluate([ended, item], 2) == "ready", item
    # A review already reported by wait does not wake again, and a running wait holds it.
    delivered = {"key": "review:r:a:a:1", "kind": "review", "delivered": True}
    assert evaluate([delivered], 1) is None
    assert evaluate([{"key": "task_end:c", "status": "failed"}], 1, waiting=True) is None


def test_gather_watch_command_line_flag(tmp_path: Path) -> None:
    pid = os.getpid()
    started = read_process_started(pid)
    boss = "s-boss-gather-cli"
    root = tmp_path / "root"
    item = {"key": "task_end:a", "kind": "task_end", "status": "succeeded"}
    _write_snapshot(
        root,
        pid,
        started,
        {
            boss: {
                "waiting": False,
                "in_flight": 1,
                "event_seq": 1,
                "delivered_seq": 0,
                "items": [item],
            }
        },
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "agentnave.inbox_watch",
            str(root),
            str(pid),
            f"{started:.6f}",
            boss,
            "--gather",
            "--timeout",
            "0.3",
            "--interval",
            "0.02",
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.stdout.strip() == "expired"
    assert _run_watch(root, pid, started, boss).stdout.strip() == "ready"
