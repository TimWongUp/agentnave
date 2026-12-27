"""Age cleanup preserves whole workspaces unless every persisted member is safe."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agentnave.db import Database
from agentnave.locks import lock_file
from agentnave.members import read_history_retention_days
from agentnave.retention import GLOBAL_LOCK, Retention, cleanup
from agentnave.store import Conversation
from agentnave.update_guard import GUARD_FILENAME

_NOW = datetime(2026, 11, 3, tzinfo=UTC).timestamp()
_OLD = "2020-01-01T00:00:00+00:00"
_WORKSPACE = "s-" + "a" * 32


def fixture(root: Path, id_: str, *, group: str | None = _WORKSPACE, updated: str = _OLD) -> None:
    db = Database(root)
    try:
        db.save(
            None,
            Conversation(id=id_, title=id_, kind="task", created=_OLD, manager_session=group),
            json.dumps({"summary": {"updated": updated, "status": "succeeded"}}).encode(),
        )
    finally:
        db.close()


def settings(root: Path, days: object = 30) -> None:
    (root / "settings.json").write_text(json.dumps({"version": 1, "history_retention_days": days}))


def remaining(root: Path) -> list[str]:
    with sqlite3.connect(root / "agentnave.db") as db:
        return [row[0] for row in db.execute("SELECT id FROM conversations ORDER BY id")]


@pytest.mark.parametrize("days", [None, 30, 90, 180])
def test_retention_setting_reads_only_explicit_valid_integers(
    tmp_path: Path, days: int | None
) -> None:
    assert read_history_retention_days(tmp_path) is None
    settings(tmp_path, days)
    assert read_history_retention_days(tmp_path) == days
    invalid: list[object] = [True, 30.0, "30", 31, -30, [], {}]
    for bad in invalid:
        settings(tmp_path, bad)
        assert read_history_retention_days(tmp_path) is None
    for bad_document in ["{", "[]", '{"version":true,"history_retention_days":30}']:
        (tmp_path / "settings.json").write_text(bad_document)
        assert read_history_retention_days(tmp_path) is None


def test_workspace_cleanup_cascades_and_removes_seats_but_keeps_locks(tmp_path: Path) -> None:
    settings(tmp_path)
    for id_ in ["old-a", "old-b"]:
        fixture(tmp_path, id_)
    with sqlite3.connect(tmp_path / "agentnave.db") as db:
        db.execute(
            "INSERT INTO workspaces (id, owner, pending, title) VALUES (?, ?, 0, 'keep')",
            (_WORKSPACE, _WORKSPACE),
        )
        db.execute(
            "INSERT INTO former_bosses (boss, workspace) VALUES ('former', ?)", (_WORKSPACE,)
        )
        db.execute("INSERT INTO entries VALUES ('old-a', 0, '{}')")
    seats = tmp_path / "seats/old-a/a"
    seats.mkdir(parents=True)
    (seats / "output.txt").write_text("discard")
    (seats / "output.txt").chmod(0o400)
    attachment = tmp_path / "attachments/old-a/tag/INDEX.md"
    attachment.parent.mkdir(parents=True)
    attachment.write_text("derived index")
    for name in ("old-a", "orphan"):
        directory = tmp_path / "timelines" / name
        directory.mkdir(parents=True)
        (directory / "t.jsonl").write_bytes(b"{}\n")
        if name == "orphan":
            os.utime(directory, (_NOW - 2 * 86400, _NOW - 2 * 86400))
    assert cleanup(tmp_path, now=_NOW) == 1
    assert not attachment.parent.parent.exists()
    assert list((tmp_path / "timelines").iterdir()) == []
    assert remaining(tmp_path) == []
    with sqlite3.connect(tmp_path / "agentnave.db") as db:
        for table in ["workspaces", "former_bosses", "entries", "views"]:
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    assert (tmp_path / "locks/old-a.lock").exists()
    assert not seats.parent.exists()


@pytest.mark.parametrize(
    "reason",
    [
        "recent",
        "created",
        "boundary",
        "running",
        "round",
        "pending",
        "held",
        "missing-view",
        "bad-time",
    ],
)
def test_one_unsafe_sibling_preserves_entire_workspace(tmp_path: Path, reason: str) -> None:
    settings(tmp_path)
    fixture(tmp_path, "old-a")
    fixture(tmp_path, "old-b")
    with sqlite3.connect(tmp_path / "agentnave.db") as db:
        if reason in {"recent", "boundary", "bad-time"}:
            timestamp = (
                "bad"
                if reason == "bad-time"
                else datetime.fromtimestamp(
                    _NOW - (30 * 86400 if reason == "boundary" else 0), UTC
                ).isoformat()
            )
            db.execute(
                "UPDATE views SET body = ? WHERE conversation_id = 'old-b'",
                (json.dumps({"summary": {"updated": timestamp}}),),
            )
        elif reason == "created":
            db.execute(
                "UPDATE conversations SET created = '2026-11-03T00:00:00Z' WHERE id = 'old-b'"
            )
        elif reason == "running":
            db.execute("INSERT INTO tasks VALUES ('t', 'old-b', 0, 'codex', NULL, 'running', '{}')")
        elif reason in {"round", "pending"}:
            body = {
                "status": "running" if reason == "round" else "finished",
                "seats": [{"review": "pending" if reason == "pending" else None}],
            }
            db.execute("INSERT INTO rounds VALUES ('r', 'old-b', 1, ?)", (json.dumps(body),))
        elif reason == "missing-view":
            db.execute("DELETE FROM views WHERE conversation_id = 'old-b'")
    (tmp_path / "locks").mkdir(exist_ok=True)
    guard = (
        lock_file(tmp_path / "locks/old-b.lock", "busy")
        if reason in {"held", "running", "round"}
        else None
    )
    try:
        assert cleanup(tmp_path, now=_NOW) == 0
        assert remaining(tmp_path) == ["old-a", "old-b"]
    finally:
        if guard is not None:
            guard.close()
    if reason in {"running", "round"}:
        # Once the writer crashed/released ownership, stale running rows are deletable.
        assert cleanup(tmp_path, now=_NOW) == 1
        assert remaining(tmp_path) == []


def test_no_setting_and_contended_global_lock_do_not_delete(tmp_path: Path) -> None:
    fixture(tmp_path, "old")
    assert cleanup(tmp_path, now=_NOW) == 0
    settings(tmp_path)
    with lock_file(tmp_path / GLOBAL_LOCK, "busy"):
        assert cleanup(tmp_path, now=_NOW) == 0
    assert remaining(tmp_path) == ["old"]
    assert cleanup(tmp_path, now=_NOW) == 1


def test_orphan_locks_expire_even_without_history_retention(tmp_path: Path) -> None:
    fixture(tmp_path, "saved")
    locks = tmp_path / "locks"
    locks.mkdir()
    for name in ["saved", "old", "busy", "new", "bad.id"]:
        path = locks / f"{name}.lock"
        path.touch()
        os.utime(path, (_NOW - 7200, _NOW - 7200))
    os.utime(locks / "new.lock", (_NOW, _NOW))
    (locks / "directory.lock").mkdir()
    (locks / "linked.lock").symlink_to(locks / "old.lock")
    with lock_file(locks / "busy.lock", "busy"):
        os.utime(locks / "busy.lock", (_NOW - 7200, _NOW - 7200))
        with lock_file(tmp_path / GLOBAL_LOCK, "busy"):
            assert cleanup(tmp_path, now=_NOW) == 0
            assert (locks / "old.lock").exists()
        assert cleanup(tmp_path, now=_NOW) == 0
    assert not (locks / "old.lock").exists()
    assert (locks / "linked.lock").is_symlink()
    assert all((locks / f"{name}.lock").exists() for name in ["saved", "busy", "new", "bad.id"])
    assert (locks / "directory.lock").is_dir()
    assert remaining(tmp_path) == ["saved"]


def test_missing_database_disables_resource_sweep(tmp_path: Path) -> None:
    path = tmp_path / "locks/old.lock"
    path.parent.mkdir()
    path.touch()
    os.utime(path, (_NOW - 7200, _NOW - 7200))
    assert cleanup(tmp_path, now=_NOW) == 0
    assert path.exists()
    assert not (tmp_path / "agentnave.db").exists()


def test_orphan_seats_expire_after_one_day_without_following_symlinks(tmp_path: Path) -> None:
    fixture(tmp_path, "saved")
    for name in ["old", "new", "saved", "busy", "bad.id"]:
        path = tmp_path / "seats" / name
        path.mkdir(parents=True)
        (path / "output").write_text("data")
        os.utime(path, (_NOW - 2 * 86400, _NOW - 2 * 86400))
    os.utime(tmp_path / "seats/new", (_NOW, _NOW))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("keep")
    (tmp_path / "seats/old/link").symlink_to(outside, target_is_directory=True)
    # Windows cannot age a symlink itself; the linked seat is then left out.
    linked = os.utime in os.supports_follow_symlinks
    if linked:
        (tmp_path / "seats/linked").symlink_to(outside, target_is_directory=True)
        os.utime(
            tmp_path / "seats/linked", (_NOW - 2 * 86400, _NOW - 2 * 86400), follow_symlinks=False
        )
    os.utime(tmp_path / "seats/old", (_NOW - 2 * 86400, _NOW - 2 * 86400))
    (tmp_path / "locks").mkdir()
    with lock_file(tmp_path / "locks/busy.lock", "busy"):
        assert cleanup(tmp_path, now=_NOW) == 0
    assert not (tmp_path / "seats/old").exists()
    assert not (tmp_path / "seats/linked").is_symlink()
    assert not (tmp_path / "locks/old.lock").exists()
    assert not (tmp_path / "locks/linked.lock").exists()
    assert (outside / "keep").read_text() == "keep"
    assert all((tmp_path / "seats" / name).exists() for name in ["new", "saved", "busy", "bad.id"])


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions")
def test_unreadable_orphan_seat_is_removed_without_ending_the_pass(tmp_path: Path) -> None:
    fixture(tmp_path, "saved")
    seat = tmp_path / "seats/orphan"
    (seat / "inner/deep").mkdir(parents=True)
    (seat / "inner/deep/output").write_text("data")
    (seat / "inner/deep/output").chmod(0o444)
    os.utime(seat, (_NOW - 2 * 86400, _NOW - 2 * 86400))
    # A read-only directory blocks unlinking its files; unlistable ones block walking.
    (seat / "inner/deep").chmod(0o555)
    (seat / "inner").chmod(0)
    seat.chmod(0)
    try:
        cleanup(tmp_path, now=_NOW)
    finally:
        for path in [seat, seat / "inner", seat / "inner/deep"]:
            if path.exists():
                path.chmod(0o700)
    assert not seat.exists()
    assert not (tmp_path / "locks/orphan.lock").exists()


@pytest.mark.skipif(os.name != "nt", reason="junctions are Windows only")
def test_orphan_seat_junctions_are_removed_without_touching_their_targets(tmp_path: Path) -> None:
    import subprocess

    def junction(link: Path) -> None:
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True)

    fixture(tmp_path, "saved")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("keep")
    (outside / "keep").chmod(stat.S_IREAD)
    (tmp_path / "seats/inner").mkdir(parents=True)
    junction(tmp_path / "seats/inner/link")
    junction(tmp_path / "seats/whole")
    # utime follows a junction to its target, so age everything by moving the clock instead.
    cleanup(tmp_path, now=time.time() + 3 * 86400)
    assert not (tmp_path / "seats/inner").exists()
    assert not os.path.lexists(tmp_path / "seats/whole")
    assert (outside / "keep").read_text() == "keep"
    assert not os.access(outside / "keep", os.W_OK)


def test_orphan_sweeps_spare_case_variants_and_symlinked_directories(tmp_path: Path) -> None:
    fixture(tmp_path, "keep")
    old = (_NOW - 2 * 86400, _NOW - 2 * 86400)
    (tmp_path / "seats/KEEP").mkdir(parents=True)
    (tmp_path / "locks").mkdir()
    (tmp_path / "locks/KEEP.lock").touch()
    for path in [tmp_path / "seats/KEEP", tmp_path / "locks/KEEP.lock"]:
        os.utime(path, old)
    assert cleanup(tmp_path, now=_NOW) == 0
    assert (tmp_path / "seats/KEEP").is_dir() and (tmp_path / "locks/KEEP.lock").is_file()

    outside = tmp_path / "outside"
    (outside / "notes").mkdir(parents=True)
    (outside / "cache.lock").touch()
    for path in [outside / "notes", outside / "cache.lock"]:
        os.utime(path, old)
    for name in ["seats", "locks"]:
        shutil.rmtree(tmp_path / name)
        (tmp_path / name).symlink_to(outside, target_is_directory=True)
    assert cleanup(tmp_path, now=_NOW) == 0
    assert (outside / "notes").is_dir() and (outside / "cache.lock").is_file()


@pytest.mark.parametrize("resource", ["lock", "seat", "attachment"])
def test_orphan_sweep_rechecks_database_after_acquiring_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, resource: str
) -> None:
    from typing import IO

    fixture(tmp_path, "existing")
    (tmp_path / "locks").mkdir()
    paths = {
        "lock": "locks/racing.lock",
        "seat": "seats/racing",
        "attachment": "attachments/racing",
    }
    path = tmp_path / paths[resource]
    if resource == "lock":
        path.touch()
    else:
        path.mkdir(parents=True)
    os.utime(path, (_NOW - 2 * 86400, _NOW - 2 * 86400))

    def take(path: Path, message: str, *, create: bool = True) -> IO[bytes]:
        guard = lock_file(path, message, create=create)
        if path.name == "racing.lock":
            fixture(tmp_path, "racing", group=None)
        return guard

    monkeypatch.setattr("agentnave.retention.lock_file", take)
    assert cleanup(tmp_path, now=_NOW) == 0
    assert path.exists()
    assert "racing" in remaining(tmp_path)


def test_empty_pending_handoffs_expire_at_ninety_days_even_without_history_retention(
    tmp_path: Path,
) -> None:
    fixture(tmp_path, "saved", group="nonempty")
    db = Database(tmp_path)
    boundary = datetime.fromtimestamp(_NOW - 90 * 86400, UTC).isoformat()
    try:
        for id_, released in [
            ("expired", _OLD),
            ("new", "2026-11-03T00:00:00Z"),
            ("boundary", boundary),
            ("claimed", _OLD),
            ("nonempty", _OLD),
            ("bad-time", "yesterday"),
        ]:
            db.release(id_, id_, "codex", None, "handoff", released, "title", str(tmp_path))
        db.claim("claimed", "next-boss", "codex", None)
        with sqlite3.connect(tmp_path / "agentnave.db") as connection:
            connection.executemany(
                "INSERT INTO former_bosses VALUES (?, ?)",
                [("expired-boss", "expired"), ("kept-boss", "nonempty")],
            )
        assert cleanup(tmp_path, now=_NOW) == 0
        assert db.workspace("expired") is None
        assert all(
            db.workspace(id_) is not None
            for id_ in ["new", "boundary", "claimed", "nonempty", "bad-time"]
        )
        with sqlite3.connect(tmp_path / "agentnave.db") as connection:
            assert connection.execute("SELECT boss FROM former_bosses").fetchall() == [
                ("kept-boss",)
            ]
    finally:
        db.close()


def test_invalid_retention_warns_each_pass_but_dispatch_settings_are_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from agentnave.members import read_max_running

    fixture(tmp_path, "saved")
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    settings(tmp_path, "90")
    for _ in range(2):
        assert cleanup(tmp_path, now=_NOW) == 0
    assert caplog.text.count("History cleanup is disabled") == 2
    assert "30, 90 or 180" in caplog.text
    assert str(tmp_path / "settings.json") in caplog.text
    assert read_max_running() == 12
    (tmp_path / "settings.json").write_text('{"version":true,"history_retention_days":30}')
    assert cleanup(tmp_path, now=_NOW) == 0
    assert caplog.text.count("History cleanup is disabled") == 3
    assert remaining(tmp_path) == ["saved"]


def test_seat_removal_failure_logs_without_rolling_back_committed_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    settings(tmp_path)
    fixture(tmp_path, "old")
    seat = tmp_path / "seats/old"
    seat.mkdir(parents=True)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise PermissionError("read-only directory")

    monkeypatch.setattr("agentnave.locks.shutil.rmtree", fail)
    assert cleanup(tmp_path, now=_NOW) == 1
    assert remaining(tmp_path) == []
    assert seat.exists()
    assert "could not remove seat directory" in caplog.text


@pytest.mark.asyncio
async def test_worker_does_not_block_loop_and_shutdown_joins_inflight_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    release = threading.Event()
    calls: list[Path] = []

    def pass_(root: Path, **_kwargs: object) -> int:
        calls.append(root)
        entered.set()
        assert release.wait(5)
        return 0

    monkeypatch.setattr("agentnave.retention.cleanup", pass_)
    worker = Retention(tmp_path)
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        assert not worker.restart_safe()
        closing = asyncio.create_task(worker.close())
        await asyncio.sleep(0)
        assert not closing.done()
        release.set()
        await closing
        assert worker.restart_safe()
        assert calls == [tmp_path]
    finally:
        release.set()
        await worker.close()


@pytest.mark.parametrize("change", ["activity", "sibling", "handoff"])
def test_cleanup_rereads_after_taking_conversation_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from typing import IO

    settings(tmp_path)
    fixture(tmp_path, "old")

    def take(path: Path, message: str) -> IO[bytes]:
        guard = lock_file(path, message)
        if path.name == "old.lock":
            if change == "sibling":
                fixture(tmp_path, "new-sibling")
            elif change == "handoff":
                db = Database(tmp_path)
                try:
                    db.release(
                        _WORKSPACE, _WORKSPACE, "codex", None, "new note", "2026-11-03T00:00:00Z"
                    )
                finally:
                    db.close()
            else:
                with sqlite3.connect(tmp_path / "agentnave.db") as db:
                    db.execute(
                        "UPDATE views SET body = ? WHERE conversation_id = 'old'",
                        (json.dumps({"summary": {"updated": "2026-11-03T00:00:00Z"}}),),
                    )
        return guard

    monkeypatch.setattr("agentnave.locks.lock_file", take)
    assert cleanup(tmp_path, now=_NOW) == 0
    assert "old" in remaining(tmp_path)


def test_bad_round_preserves_its_workspace_but_does_not_stop_later_cleanup(tmp_path: Path) -> None:
    settings(tmp_path)
    fixture(tmp_path, "broken-a")
    fixture(tmp_path, "broken-b")
    fixture(tmp_path, "z-good", group="s-" + "b" * 32)
    with sqlite3.connect(tmp_path / "agentnave.db") as db:
        db.execute("INSERT INTO rounds VALUES ('r', 'broken-b', 1, '{broken')")
    assert cleanup(tmp_path, now=_NOW) == 1
    assert remaining(tmp_path) == ["broken-a", "broken-b"]


@pytest.mark.parametrize("missing", ["tables", "columns"])
def test_first_open_migrates_v1_history_once(tmp_path: Path, missing: str) -> None:
    settings(tmp_path)
    fixture(tmp_path, "modern")
    for id_, identity in [("old", "legacy"), ("empty", ""), ("unknown", None), ("upper", "S-old")]:
        fixture(tmp_path, id_, group=identity)
        seat = tmp_path / "seats" / id_ / "a"
        seat.mkdir(parents=True)
        (seat / "output").write_text("discard")
    with sqlite3.connect(tmp_path / "agentnave.db") as db:
        db.execute("INSERT INTO entries VALUES ('old', 0, '{}')")
        db.execute("INSERT INTO rounds VALUES ('r', 'old', 1, '{}')")
        db.execute(
            "INSERT INTO tasks VALUES ('t', 'old', 0, 'claude', 'native', 'succeeded', '{}')"
        )
        if missing == "tables":
            db.execute("DROP TABLE workspaces")
            db.execute("DROP TABLE former_bosses")
        else:
            db.execute("INSERT INTO workspaces (id, owner) VALUES (?, ?)", (_WORKSPACE, _WORKSPACE))
            db.execute("ALTER TABLE workspaces DROP COLUMN title")
            db.execute("ALTER TABLE workspaces DROP COLUMN cwd")
            db.execute("ALTER TABLE workspaces DROP COLUMN origin")
        db.execute("PRAGMA user_version = 1")
    # Retention never migrates: only opening through the service's Database does.
    assert cleanup(tmp_path, now=_NOW) == 0
    for _ in range(2):
        database = Database(tmp_path)
        try:
            assert database.revisions() == {"modern": 1}
            row = database.workspace(_WORKSPACE)
            if missing == "columns":
                assert row is not None and row.title is None and row.cwd is None
        finally:
            database.close()
    with sqlite3.connect(tmp_path / "agentnave.db") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 6
        columns = {row[1] for row in db.execute("PRAGMA table_info(workspaces)")}
        assert {"title", "cwd", "origin"} <= columns
        for table in ["entries", "rounds", "tasks", "former_bosses", "workspace_links"]:
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        assert db.execute("SELECT conversation_id FROM views").fetchall() == [("modern",)]
    assert list((tmp_path / "seats").iterdir()) == []


def test_v2_to_v4_migrations_upgrade_to_v6_and_preserve_workspace(tmp_path: Path) -> None:
    fixture(tmp_path, "modern")
    with sqlite3.connect(tmp_path / "agentnave.db") as db:
        db.execute("INSERT INTO workspaces (id, owner) VALUES (?, ?)", (_WORKSPACE, _WORKSPACE))
        db.execute("ALTER TABLE workspaces DROP COLUMN origin")
        db.execute("DROP TABLE workspace_links")
        db.execute("PRAGMA user_version = 2")
    database = Database(tmp_path)
    row = database.workspace(_WORKSPACE)
    assert row is not None and row.origin is None
    database.close()
    with sqlite3.connect(tmp_path / "agentnave.db") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 6
        assert "origin" in {row[1] for row in db.execute("PRAGMA table_info(workspaces)")}
        assert db.execute("SELECT count(*) FROM workspace_links").fetchone()[0] == 0
        db.execute("DROP TABLE workspace_links")
        db.execute("PRAGMA user_version = 3")
    reopened = Database(tmp_path)
    try:
        preserved = reopened.workspace(_WORKSPACE)
        assert preserved is not None and preserved.owner == _WORKSPACE
    finally:
        reopened.close()
    with sqlite3.connect(tmp_path / "agentnave.db") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 6
        assert db.execute("SELECT count(*) FROM workspace_links").fetchone()[0] == 0
        db.execute("ALTER TABLE workspaces DROP COLUMN owner_account")
        db.execute("DROP TABLE message_sections")
        db.execute("PRAGMA user_version = 4")
    # The owner account (ADR-0108) arrives with v5; a workspace before it is the default account's.
    last = Database(tmp_path)
    try:
        before = last.workspace(_WORKSPACE)
        assert before is not None and before.owner == _WORKSPACE and before.owner_account is None
        last.register(_WORKSPACE, _WORKSPACE, "claude", None, "work")
        after = last.workspace(_WORKSPACE)
        assert after is not None and after.owner_account == "work"
    finally:
        last.close()
    with sqlite3.connect(tmp_path / "agentnave.db") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 6
        assert db.execute("SELECT count(*) FROM message_sections").fetchone()[0] == 0


def test_v1_migration_preserves_busy_history_and_retries_after_unlock(tmp_path: Path) -> None:
    fixture(tmp_path, "old", group="legacy")
    seat = tmp_path / "seats/old/a"
    seat.mkdir(parents=True)
    (seat / "output").write_text("preserve")
    with sqlite3.connect(tmp_path / "agentnave.db") as db:
        db.execute("ALTER TABLE workspaces DROP COLUMN title")
        db.execute("PRAGMA user_version = 1")
    (tmp_path / "locks").mkdir()
    database = Database(tmp_path)
    try:
        with lock_file(tmp_path / "locks/old.lock", "busy"):
            with pytest.raises(OSError, match="disconnect old hosts"):
                database.revisions()
            assert remaining(tmp_path) == ["old"]
            assert (seat / "output").read_text() == "preserve"
            with sqlite3.connect(tmp_path / "agentnave.db") as db:
                assert db.execute("PRAGMA user_version").fetchone()[0] == 1
                assert "title" not in {
                    row[1] for row in db.execute("PRAGMA table_info(workspaces)")
                }
        assert database.revisions() == {}
        assert not seat.parent.exists()
    finally:
        database.close()


def test_v1_migration_rolls_back_schema_and_history_on_delete_failure(tmp_path: Path) -> None:
    fixture(tmp_path, "old", group="legacy")
    with sqlite3.connect(tmp_path / "agentnave.db") as db:
        db.execute("ALTER TABLE workspaces DROP COLUMN title")
        db.execute("PRAGMA user_version = 1")
        db.execute(
            "CREATE TRIGGER reject_delete BEFORE DELETE ON conversations "
            "BEGIN SELECT RAISE(ABORT, 'migration deletion failed'); END"
        )
    database = Database(tmp_path)
    try:
        with pytest.raises(OSError, match="migration deletion failed"):
            database.revisions()
        assert remaining(tmp_path) == ["old"]
        with sqlite3.connect(tmp_path / "agentnave.db") as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 1
            assert "title" not in {row[1] for row in db.execute("PRAGMA table_info(workspaces)")}
            db.execute("DROP TRIGGER reject_delete")
        assert database.revisions() == {}
    finally:
        database.close()


def test_v1_migration_rereads_identity_under_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture(tmp_path, "old", group="legacy")
    with sqlite3.connect(tmp_path / "agentnave.db") as db:
        db.execute("PRAGMA user_version = 1")

    def take(path: Path, message: str, *, create: bool = True):
        guard = lock_file(path, message, create=create)
        with sqlite3.connect(tmp_path / "agentnave.db") as db:
            db.execute(
                "UPDATE conversations SET manager_session = ? WHERE id = 'old'", (_WORKSPACE,)
            )
        return guard

    monkeypatch.setattr("agentnave.locks.lock_file", take)
    database = Database(tmp_path)
    try:
        with pytest.raises(OSError, match="History changed"):
            database.revisions()
        assert remaining(tmp_path) == ["old"]
        assert database.revisions() == {"old": 1}
    finally:
        database.close()


def test_pending_and_claimed_handoff_retention_clock(tmp_path: Path) -> None:
    settings(tmp_path)
    fixture(tmp_path, "old")
    db = Database(tmp_path)
    try:
        # Old conversation + old release, still protected while pending (up to 90d if boss-only).
        db.release(
            _WORKSPACE, _WORKSPACE, "codex", None, "new handoff note", "2026-09-01T00:00:00Z"
        )
        assert cleanup(tmp_path, now=_NOW) == 0
        waiting = db.workspace(_WORKSPACE)
        assert waiting is not None and waiting.pending and waiting.note == "new handoff note"

        empty_pending = "s-" + "b" * 32
        db.release(
            empty_pending,
            empty_pending,
            "codex",
            None,
            "empty workspace note",
            "2026-09-20T00:00:00Z",
            "Pending boss-only",
            str(tmp_path),
        )
        empty_claimed = "s-" + "c" * 32
        db.release(
            empty_claimed,
            empty_claimed,
            "codex",
            None,
            "claimed boss-only note",
            "2026-09-01T00:00:00Z",
            "Claimed boss-only",
            str(tmp_path),
        )
        # Claim resets the retention start to max(activity, released, latest_claimed_at).
        db.claim(_WORKSPACE, "new-boss", "codex", None)
        db.claim(empty_claimed, "other-boss", "codex", None)
        with sqlite3.connect(tmp_path / "agentnave.db") as raw:
            raw.execute(
                "UPDATE workspace_links SET claimed_at = '2026-11-03T00:00:00Z' "
                "WHERE source_workspace IN (?, ?)",
                (_WORKSPACE, empty_claimed),
            )
        assert cleanup(tmp_path, now=_NOW) == 0
        assert db.workspace(_WORKSPACE) is not None
        assert db.workspace(empty_claimed) is not None
        assert db.workspace(empty_pending) is not None

        # 31 days after claimed_at: claimed source workspaces expire by retention days (30d),
        # while pending boss-only workspace (< 90d since 2026-09-20) stays.
        later = _NOW + 31 * 86_400
        assert cleanup(tmp_path, now=later) == 2
        assert remaining(tmp_path) == []
        assert db.workspace(_WORKSPACE) is None
        assert db.workspace(empty_claimed) is None
        waiting_empty = db.workspace(empty_pending)
        assert waiting_empty is not None and waiting_empty.note == "empty workspace note"
    finally:
        db.close()


@pytest.mark.parametrize("broken", ["utf8", "deep-json"])
def test_bad_view_skips_whole_workspace_and_logs_while_cleaning_healthy_ones(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, broken: str
) -> None:
    settings(tmp_path)
    fixture(tmp_path, "a-broken")
    fixture(tmp_path, "b-sibling")
    fixture(tmp_path, "z-good", group="s-" + "b" * 32)
    with sqlite3.connect(tmp_path / "agentnave.db") as db:
        if broken == "utf8":
            db.execute(
                "UPDATE views SET body = CAST(X'80' AS TEXT) WHERE conversation_id = 'a-broken'"
            )
        else:
            body = (
                '{"summary":{"updated":"2020-01-01T00:00:00Z"},"x":'
                + "[" * 10000
                + "0"
                + "]" * 10000
                + "}"
            )
            db.execute("UPDATE views SET body = ? WHERE conversation_id = 'a-broken'", (body,))
    assert cleanup(tmp_path, now=_NOW) == 1
    assert remaining(tmp_path) == ["a-broken", "b-sibling"]
    assert "a-broken" in caplog.text


@pytest.mark.asyncio
async def test_background_pass_survives_unexpected_exception_and_retries_next_period(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    completed = threading.Event()
    calls: list[Path] = []

    def pass_(root: Path, **_kwargs: object) -> int:
        calls.append(root)
        if len(calls) == 1:
            raise RecursionError("nested view")
        completed.set()
        return 0

    monkeypatch.setattr("agentnave.retention.cleanup", pass_)
    monkeypatch.setattr("agentnave.retention._INTERVAL", 0.02)
    worker = Retention(tmp_path)
    try:
        assert await asyncio.to_thread(completed.wait, 1)
        assert "History retention pass failed" in caplog.text
    finally:
        await worker.close()
    assert len(calls) >= 2


def test_seat_picks_keep_a_week_of_day_files_whatever_the_history_retention(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "seat-picks"
    folder.mkdir()
    now = time.time()
    for name, age_days in (
        ("2026-10-01.jsonl", 40),
        ("2026-12-02.jsonl", 8),
        ("2026-12-05.jsonl", 5),
        ("notes.jsonl", 40),
    ):
        path = folder / name
        path.write_text("{}\n", encoding="utf-8")
        os.utime(path, (now - age_days * 86400, now - age_days * 86400))
    # History kept forever (the default) still keeps only the last week of picks.
    cleanup(tmp_path, now=now)
    assert sorted(p.name for p in folder.iterdir()) == ["2026-12-05.jsonl", "notes.jsonl"]
    (tmp_path / "settings.json").write_text(
        json.dumps({"version": 1, "history_retention_days": 180}), encoding="utf-8"
    )
    cleanup(tmp_path, now=now)
    assert sorted(p.name for p in folder.iterdir()) == ["2026-12-05.jsonl", "notes.jsonl"]


def _write_active_guard(root: Path, *, state: str = "draining") -> Path:
    now_ms = time.time_ns() // 1_000_000
    path = root / GUARD_FILENAME
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "state": state,
                "target_version": "1.19.1",
                "app_version": "1.19.1",
                "pid": os.getpid(),
                "started_ms": now_ms,
                "updated_ms": now_ms,
                "owner": "bots_format_upgrade",
                "lease_id": "test-lease",
            }
        ),
        encoding="utf-8",
    )
    return path


@pytest.mark.asyncio
async def test_active_guard_defers_first_pass_without_busy_and_resumes_after_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture(tmp_path, "expired")
    settings(tmp_path, 30)
    guard_path = _write_active_guard(tmp_path)

    assert cleanup(tmp_path, now=_NOW) == 0
    assert remaining(tmp_path) == ["expired"]

    ran = threading.Event()
    calls: list[Path] = []
    real_cleanup = cleanup

    def tracked_cleanup(root: Path, **kwargs: object) -> int:
        calls.append(root)
        removed = real_cleanup(root, now=_NOW)
        ran.set()
        return removed

    monkeypatch.setattr("agentnave.retention.cleanup", tracked_cleanup)
    monkeypatch.setattr("agentnave.retention._GUARD_RETRY_INTERVAL", 0.02)
    worker = Retention(tmp_path)
    try:
        await asyncio.sleep(0.08)
        assert worker.restart_safe()
        assert calls == []
        assert remaining(tmp_path) == ["expired"]

        guard_path.unlink()
        assert await asyncio.to_thread(ran.wait, 2)
        assert remaining(tmp_path) == []
    finally:
        await worker.close()
    assert worker.restart_safe()


@pytest.mark.asyncio
async def test_inflight_cleanup_still_blocks_restart_safe_when_guard_appears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    release = threading.Event()

    def blocking_cleanup(root: Path, **_kwargs: object) -> int:
        entered.set()
        assert release.wait(5)
        return 0

    monkeypatch.setattr("agentnave.retention.cleanup", blocking_cleanup)
    worker = Retention(tmp_path)
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        assert not worker.restart_safe()
        _write_active_guard(tmp_path)
        assert not worker.restart_safe()
        release.set()
    finally:
        release.set()
        await worker.close()
    assert worker.restart_safe()


@pytest.mark.asyncio
async def test_retention_deferred_start_is_safe_unstarted_idempotent_and_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    release = threading.Event()
    calls: list[Path] = []

    def pass_(root: Path, **_kwargs: object) -> int:
        calls.append(root)
        entered.set()
        assert release.wait(5)
        return 0

    monkeypatch.setattr("agentnave.retention.cleanup", pass_)

    # 1. Unstarted Retention is restart_safe, closes cleanly, and never starts after close.
    unstarted = Retention(tmp_path, auto_start=False)
    assert unstarted.restart_safe()
    await unstarted.close()
    unstarted.start()
    assert unstarted.restart_safe()
    assert calls == []

    # 2. Explicit start() is idempotent, blocks restart_safe in flight, and close() joins it.
    worker = Retention(tmp_path, auto_start=False)
    try:
        assert worker.restart_safe()
        assert calls == []
        worker.start()
        worker.start()
        assert await asyncio.to_thread(entered.wait, 2)
        assert not worker.restart_safe()
        closing = asyncio.create_task(worker.close())
        await asyncio.sleep(0)
        assert not closing.done()
        release.set()
        await closing
        assert worker.restart_safe()
        assert calls == [tmp_path]
    finally:
        release.set()
        await worker.close()


@pytest.mark.parametrize("raise_exc", [False, True])
def test_bare_runtime_subprocess_exits_cleanly_on_return_and_exception(
    tmp_path: Path, raise_exc: bool
) -> None:
    home = tmp_path / "home"
    data = tmp_path / "data"
    home.mkdir()
    data.mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("AGENTNAVE_WORKER_")
        and k
        not in {
            "HOME",
            "USERPROFILE",
            "HOMEDRIVE",
            "HOMEPATH",
            "APPDATA",
            "LOCALAPPDATA",
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
        }
    }
    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "APPDATA": str(home / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(home / "AppData" / "Local"),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_DATA_HOME": str(home / ".local" / "share"),
            "AGENTNAVE_DATA_DIR": str(data),
            "AGENTNAVE_HOST": "claude",
            "PYTHONUTF8": "1",
        }
    )
    tail = "raise RuntimeError('boom')" if raise_exc else "print('ok')"
    code = (
        "import threading\n"
        "from agentnave.mcp_runtime import Runtime\n"
        "rt = Runtime()\n"
        "assert rt.retention.restart_safe()\n"
        "assert not any(t.name == 'history-retention' and t.is_alive() "
        "for t in threading.enumerate())\n"
        f"{tail}\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-c", code],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        stdout, stderr = proc.communicate(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise
    if raise_exc:
        assert proc.returncode != 0
        assert "RuntimeError: boom" in stderr
    else:
        assert proc.returncode == 0, stderr
        assert stdout.strip() == "ok"


@pytest.mark.asyncio
async def test_lifespan_starts_retention_cleans_expired_history_and_exits_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.conversations import Conversations
    from agentnave.core import InvocationManager
    from agentnave.mcp_runtime import Runtime, _lifespan, mcp
    from agentnave.mcp_wait_tasks import WaitTaskStore
    from agentnave.score_tasks import ScoreManager

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    fixture(tmp_path, "expired")
    settings(tmp_path, 30)

    ran = threading.Event()
    real_cleanup = cleanup

    def tracked_cleanup(
        root: Path,
        *,
        now: float | None = None,
        stopped: Callable[[], bool] = lambda: False,
    ) -> int:
        del now
        removed = real_cleanup(root, now=_NOW, stopped=stopped)
        ran.set()
        return removed

    order: list[str] = []

    def _trace_sync(cls: type[object], attr: str, label: str) -> None:
        original = getattr(cls, attr)

        def wrapped(self: object) -> object:
            order.append(label)
            return original(self)

        monkeypatch.setattr(cls, attr, wrapped)

    def _trace_async(cls: type[object], attr: str, label: str) -> None:
        original = getattr(cls, attr)

        async def wrapped(self: object) -> object:
            order.append(label)
            return await original(self)

        monkeypatch.setattr(cls, attr, wrapped)

    _trace_sync(WaitTaskStore, "close", "wait_tasks.close")
    _trace_sync(Runtime, "close_inbox", "close_inbox")
    _trace_async(ScoreManager, "shutdown", "scores.shutdown")
    _trace_async(Retention, "close", "retention.close")
    _trace_async(Conversations, "shutdown", "conversations.shutdown")
    _trace_async(InvocationManager, "shutdown", "manager.shutdown")
    _trace_async(Conversations, "close", "conversations.close")
    monkeypatch.setattr("agentnave.retention.cleanup", tracked_cleanup)

    async with _lifespan(mcp) as rt:
        assert await asyncio.to_thread(ran.wait, 5)
        assert remaining(tmp_path) == []
        deadline = time.monotonic() + 2
        while not rt.retention.restart_safe() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert rt.retention.restart_safe()

    assert rt.retention.restart_safe()
    assert order == [
        "wait_tasks.close",
        "close_inbox",
        "scores.shutdown",
        "retention.close",
        "conversations.shutdown",
        "manager.shutdown",
        "conversations.close",
    ]
    assert not any(t.name == "history-retention" and t.is_alive() for t in threading.enumerate())


@pytest.mark.asyncio
async def test_lifespan_stops_retention_on_body_teardown_and_startup_exceptions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.mcp_runtime import Runtime, _lifespan, mcp
    from agentnave.score_tasks import ScoreManager

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))

    # 1. Body exception still closes and joins the started retention thread.
    entered = threading.Event()
    release = threading.Event()

    def blocking_cleanup(root: Path, **_kwargs: object) -> int:
        entered.set()
        assert release.wait(5)
        return 0

    monkeypatch.setattr("agentnave.retention.cleanup", blocking_cleanup)
    rt: Runtime | None = None
    try:
        with pytest.raises(RuntimeError, match="body boom"):
            async with _lifespan(mcp) as rt:
                assert await asyncio.to_thread(entered.wait, 2)
                assert not rt.retention.restart_safe()
                release.set()
                raise RuntimeError("body boom")
        assert rt is not None and rt.retention.restart_safe()
        assert not any(
            t.name == "history-retention" and t.is_alive() for t in threading.enumerate()
        )
    finally:
        release.set()
        if rt is not None:
            await rt.retention.close()

    # 2. Exception in scores.shutdown still closes and joins retention.
    entered.clear()
    release.clear()

    async def fail_scores_shutdown(self: ScoreManager) -> None:
        raise RuntimeError("scores shutdown boom")

    monkeypatch.setattr(ScoreManager, "shutdown", fail_scores_shutdown)
    rt2: Runtime | None = None
    try:
        with pytest.raises(RuntimeError, match="scores shutdown boom"):
            async with _lifespan(mcp) as rt2:
                assert await asyncio.to_thread(entered.wait, 2)
                release.set()
        assert rt2 is not None and rt2.retention.restart_safe()
        assert not any(
            t.name == "history-retention" and t.is_alive() for t in threading.enumerate()
        )
    finally:
        release.set()
        if rt2 is not None:
            await rt2.retention.close()

    # 3. Startup recovery failure before start() exits cleanly without starting retention.
    monkeypatch.undo()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    started_calls: list[Path] = []

    def record_cleanup(root: Path, **_kwargs: object) -> int:
        started_calls.append(root)
        return 0

    def fail_remove_spawn_requests(_root: Path) -> None:
        raise RuntimeError("startup boom")

    monkeypatch.setattr("agentnave.retention.cleanup", record_cleanup)
    monkeypatch.setattr("agentnave.mcp_runtime.remove_spawn_requests", fail_remove_spawn_requests)
    with pytest.raises(RuntimeError, match="startup boom"):
        async with _lifespan(mcp):
            pass
    assert started_calls == []
    assert not any(t.name == "history-retention" and t.is_alive() for t in threading.enumerate())
