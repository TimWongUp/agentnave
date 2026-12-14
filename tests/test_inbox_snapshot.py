import json
import sys
from pathlib import Path

from agentnave.inbox_snapshot import BossInbox, InboxSnapshot, prepare_watch_lock, watch_lock_path


def test_snapshot_changes_only_when_state_changes(tmp_path: Path) -> None:
    snapshot = InboxSnapshot(tmp_path, 123, started_at=1700000000.5)
    bosses: dict[str, BossInbox] = {
        "s-boss": {
            "waiting": False,
            "in_flight": 1,
            "event_seq": 1,
            "delivered_seq": 0,
            "items": [{"key": "end:1", "kind": "task_end", "role": None, "status": "succeeded"}],
        }
    }
    snapshot.publish(bosses)
    lock_path = watch_lock_path(tmp_path, 123, "s-boss")
    # Non-watch hosts: publish alone does not create optional watch lock files.
    assert not lock_path.exists()
    before = snapshot.path.stat().st_mtime_ns
    document = json.loads(snapshot.path.read_text())
    assert document["started_at"] == 1700000000.5
    assert document["bosses"] == bosses
    snapshot.publish(bosses)
    assert snapshot.path.stat().st_mtime_ns == before
    if sys.platform == "win32":
        # Windows does not pre-create server-owned read-only flock files.
        assert prepare_watch_lock(tmp_path, 123, "s-boss") is None
        assert not lock_path.exists()
    else:
        # Watch hosts: prepare_watch_lock creates and reuses the same inode.
        assert prepare_watch_lock(tmp_path, 123, "s-boss") == lock_path
        lock_inode = lock_path.stat().st_ino
        assert prepare_watch_lock(tmp_path, 123, "s-boss") == lock_path
        assert lock_path.stat().st_ino == lock_inode
    # Clearing items keeps the snapshot alive while work is still in flight.
    bosses["s-boss"]["items"].clear()
    bosses["s-boss"]["delivered_seq"] = 1
    snapshot.publish(bosses)
    assert snapshot.path.exists()
    assert json.loads(snapshot.path.read_text())["bosses"]["s-boss"]["in_flight"] == 1
    # Dropping in_flight to 0 with no waiting and no items removes the snapshot and reclaims idle locks.
    bosses["s-boss"]["in_flight"] = 0
    snapshot.publish(bosses)
    assert not snapshot.path.exists()
    assert not lock_path.exists()
    bosses["s-boss"]["waiting"] = True
    snapshot.publish(bosses)
    if sys.platform == "win32":
        assert prepare_watch_lock(tmp_path, 123, "s-boss") is None
        assert snapshot.path.exists()
        assert not lock_path.exists()
    else:
        assert prepare_watch_lock(tmp_path, 123, "s-boss") == lock_path
        assert snapshot.path.exists()
        assert lock_path.exists()
    snapshot.close()
    assert not snapshot.path.exists()
    assert not lock_path.exists()
