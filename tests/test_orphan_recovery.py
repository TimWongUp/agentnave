"""Tests for recovering orphaned running tasks whose owning server process exited."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Literal

from agentnave.conversations import Conversations
from agentnave.core import InvocationManager
from agentnave.db import Database
from agentnave.locks import lock_file
from agentnave.process_owner import (
    current_process_identity,
    probe_process_owner,
    process_start_time,
)
from agentnave.store import Conversation, Record, TaskRecord


def _seed_running_task(
    root: Path,
    conv_id: str,
    task_id: str,
    *,
    owner_pid: int | None = None,
    owner_started_at: int | None = None,
    with_pending_prompt: bool = False,
) -> None:
    db = Database(root)
    try:
        prompts: list[dict[str, object]] = (
            [{"prompt_id": "p1", "status": "pending"}] if with_pending_prompt else []
        )
        task = TaskRecord(
            id=task_id,
            provider="codex",
            model="gpt-5",
            cwd=str(root),
            prompt="do work",
            status="running",
            time="2026-11-01T00:00:00+00:00",
            owner_pid=owner_pid,
            owner_started_at=owner_started_at,
            prompts=prompts,
        )
        state = Conversation(
            id=conv_id,
            title="Test Task",
            kind="task",
            created="2026-11-01T00:00:00+00:00",
            tasks=[task],
        )
        record = Record.create(db, root / "locks", state)
        record.release()
    finally:
        db.close()


def _task_status_and_error(
    root: Path, conv_id: str
) -> tuple[str, str | None, list[dict[str, object]]]:
    db = Database(root)
    try:
        state, _rev = db.load(conv_id)
        task = state.tasks[0]
        return task.status, task.error, task.prompts
    finally:
        db.close()


def test_probe_process_owner_alive_exited_reused_and_unknown() -> None:
    pid, started = current_process_identity()
    assert pid == os.getpid()
    assert started is not None and started > 0
    assert process_start_time(pid) == started

    # Living process with matching start time -> alive.
    assert probe_process_owner(pid, started) == "alive"
    # Living process with different start time -> PID reused (original owner exited).
    assert probe_process_owner(pid, started - 1_000_000) == "pid_reused"
    # Living process with no recorded start time -> unknown (fail closed).
    assert probe_process_owner(pid, None) == "unknown"

    # Spawn a short-lived process and wait for it to exit -> exited.
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    exited_pid = proc.pid
    proc.wait(timeout=10)
    assert probe_process_owner(exited_pid, started) == "exited"


def test_recover_orphaned_tasks_covers_alive_exited_unknown_and_pid_reused(tmp_path: Path) -> None:
    root = tmp_path / "data"
    pid, started = current_process_identity()
    assert started is not None

    # 1a. Live owner holding OS file lock -> must stay running.
    _seed_running_task(root, "conv-locked", "t-locked", owner_pid=999999, owner_started_at=1)
    # 1b. Lock free, but recorded owner process is alive with matching start time -> stay running.
    _seed_running_task(root, "conv-alive", "t-alive", owner_pid=pid, owner_started_at=started)
    # 2a. Lock free, recorded owner process exited -> recover to interrupted.
    _seed_running_task(
        root,
        "conv-exited",
        "t-exited",
        owner_pid=999998,
        owner_started_at=12345,
        with_pending_prompt=True,
    )
    # 2b. Legacy record without owner_pid, lock free, no live file -> recover to interrupted.
    _seed_running_task(root, "conv-legacy", "t-legacy", owner_pid=None, owner_started_at=None)
    # 3a. Owner status cannot be determined (unknown) -> must stay running.
    _seed_running_task(root, "conv-unknown", "t-unknown", owner_pid=pid, owner_started_at=None)
    # 3b. Fresh live heartbeat file (real schema with live pid) references conversation -> stay running.
    _seed_running_task(root, "conv-livefile", "t-livefile", owner_pid=None, owner_started_at=None)
    # 3c. Stale live heartbeat file whose recorded pid already exited -> must NOT block recovery.
    _seed_running_task(
        root, "conv-stale-live", "t-stale-live", owner_pid=None, owner_started_at=None
    )
    live_dir = root / "live"
    live_dir.mkdir(parents=True, exist_ok=True)
    (live_dir / f"{pid}-live.json").write_text(
        json.dumps(
            {
                "version": 1,
                "pid": pid,
                "conversations": {"conv-livefile": {"status": "running"}},
            }
        ),
        encoding="utf-8",
    )
    (live_dir / "999998-crashed.json").write_text(
        json.dumps(
            {
                "version": 1,
                "pid": 999998,
                "conversations": {"conv-stale-live": {"status": "running"}},
            }
        ),
        encoding="utf-8",
    )
    # 4. PID reused (same PID as live process, different start time) -> recover to interrupted.
    _seed_running_task(
        root, "conv-reused", "t-reused", owner_pid=pid, owner_started_at=started - 5_000_000
    )

    def _probe(
        check_pid: int, check_started: int | None
    ) -> Literal["alive", "exited", "pid_reused", "unknown"]:
        if check_pid == 999998:
            return "exited"
        return probe_process_owner(check_pid, check_started)

    # Hold the OS lock on conv-locked in a separate file descriptor (simulating another live process).
    lock_path = root / "locks" / "conv-locked.lock"
    held = lock_file(lock_path, "busy")
    manager = InvocationManager()
    conv = Conversations(manager, root)
    try:
        recovered = conv.recover_orphaned_tasks(probe_owner=_probe)
    finally:
        held.close()
        conv.db.close()

    assert set(recovered) == {"t-exited", "t-legacy", "t-stale-live", "t-reused"}

    # Alive / locked / unknown / live-heartbeat tasks stay running.
    for cid in ("conv-locked", "conv-alive", "conv-unknown", "conv-livefile"):
        status, error, _ = _task_status_and_error(root, cid)
        assert status == "running", f"{cid} should remain running, got {status}"
        assert error is None

    # Confirmed exited / legacy-unlocked / stale-live / pid-reused tasks become interrupted.
    for cid in ("conv-exited", "conv-legacy", "conv-stale-live", "conv-reused"):
        status, error, prompts = _task_status_and_error(root, cid)
        assert status == "interrupted", f"{cid} should be interrupted, got {status}"
        assert error is not None and "owner_exited" in error
        if cid == "conv-exited":
            assert prompts[0]["status"] == "closed"
