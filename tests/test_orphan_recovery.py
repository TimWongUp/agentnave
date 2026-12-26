"""Tests for startup recovery of orphaned running tasks via Record.acquire()."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from agentnave.conversations import Conversations
from agentnave.core import InvocationManager
from agentnave.db import Database
from agentnave.locks import lock_file
from agentnave.store import Conversation, Record, TaskRecord


def _seed_running_task(
    root: Path,
    conv_id: str,
    task_id: str,
    *,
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


def _task_state(root: Path, conv_id: str) -> tuple[str, str | None, list[dict[str, object]]]:
    db = Database(root)
    try:
        state, _rev = db.load(conv_id)
        task = state.tasks[0]
        return task.status, task.error, task.prompts
    finally:
        db.close()


def test_recover_orphaned_tasks_recovers_unlocked_skips_locked_and_tolerates_corrupt(
    tmp_path: Path,
) -> None:
    root = tmp_path / "data"
    _seed_running_task(root, "conv-free", "t-free", with_pending_prompt=True)
    _seed_running_task(root, "conv-locked", "t-locked")
    _seed_running_task(root, "conv-corrupt", "t-corrupt")

    # Corrupt one conversation's task JSON so reading it fails; other conversations must still recover.
    con = sqlite3.connect(root / "agentnave.db")
    try:
        con.execute("UPDATE tasks SET body = '{broken' WHERE conversation_id = 'conv-corrupt'")
        con.commit()
    finally:
        con.close()

    held = lock_file(root / "locks" / "conv-locked.lock", "busy")
    manager = InvocationManager()
    conv = Conversations(manager, root)
    try:
        recovered = conv.recover_orphaned_tasks()
    finally:
        held.close()
        conv.db.close()

    assert recovered == ["t-free"]

    free_status, free_error, free_prompts = _task_state(root, "conv-free")
    assert free_status == "interrupted"
    assert free_error is not None and "cannot resume" in free_error
    assert free_prompts[0]["status"] == "closed"

    locked_status, locked_error, _ = _task_state(root, "conv-locked")
    assert locked_status == "running"
    assert locked_error is None
