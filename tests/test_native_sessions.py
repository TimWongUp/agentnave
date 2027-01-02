"""Codex transcripts of archived sessions, where every AgentNave run leaves its own (ADR-0120)."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agentnave.models import Host
from agentnave.native_sessions import (
    codex_session_model,
    session_file,
    session_model,
    session_model_and_effort,
)

_SESSION = "01a14d5a-d23d-7263-b50d-ca6b5ac429dd"
_OTHER = "01a1b682-d8cf-7600-a78c-dd6817238297"


def _rollout(path: Path, model: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    event = {
        "type": "turn_context",
        "timestamp": "2026-01-01T01:00:00Z",
        "payload": {"model": model, "effort": "high"},
    }
    path.write_text(json.dumps(event) + "\n", encoding="utf-8")
    return path


def test_codex_archived_session_reports_its_model_and_effort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    archived = tmp_path / "archived_sessions"
    path = _rollout(archived / f"rollout-2026-01-01T01-00-00-{_SESSION}.jsonl", "archived-model")
    # Another session whose resumed rollout only mentions this id as its tail.
    _rollout(archived / f"rollout-2026-01-01T02-00-00-{_SESSION}-x.jsonl", "other-model")
    since = datetime(2026, 1, 1, tzinfo=UTC)
    assert codex_session_model(_SESSION, since=since, home=tmp_path) == "archived-model"
    assert codex_session_model(_SESSION, since=since, home=None) == "archived-model"
    assert codex_session_model(_OTHER, since=since, home=tmp_path) is None
    assert session_model(Host("codex"), _SESSION) == "archived-model"
    assert session_model_and_effort(Host("codex"), _SESSION) == ("archived-model", "high")
    assert session_file(Host("codex"), _SESSION) == path


def test_codex_newest_rollout_wins_across_both_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    name = f"rollout-2026-01-01T01-00-00-{_SESSION}.jsonl"
    active = _rollout(tmp_path / "sessions/2026/01/01" / name, "active-model")
    archived = _rollout(tmp_path / "archived_sessions" / name, "archived-model")
    os.utime(archived, (1, 1))
    assert session_model(Host("codex"), _SESSION) == "active-model"
    os.utime(active, (0, 0))
    assert session_model(Host("codex"), _SESSION) == "archived-model"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
def test_codex_archived_rollout_linked_from_outside_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    outside = _rollout(tmp_path / "outside.jsonl", "outside-model")
    archived = tmp_path / "home/archived_sessions"
    archived.mkdir(parents=True)
    (archived / f"rollout-1-{_SESSION}.jsonl").symlink_to(outside)
    assert session_model(Host("codex"), _SESSION) is None


def test_opencode_v2_only_database_reads_session_and_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from agentnave.native_sessions import boss_key, shared_session_id

    db_path = tmp_path / "opencode.db"
    monkeypatch.setenv("OPENCODE_DB", str(db_path))
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE session_v2 (id TEXT PRIMARY KEY)")
        db.execute(
            "CREATE TABLE session_message ("
            "id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER, "
            "time_created INTEGER, data TEXT)"
        )
        db.execute("INSERT INTO session_v2 (id) VALUES (?)", ("ses_v2_only",))
        t1 = int(datetime(2027, 1, 1, 0, 0, 10, tzinfo=UTC).timestamp() * 1000)
        t2 = int(datetime(2027, 1, 1, 0, 0, 20, tzinfo=UTC).timestamp() * 1000)
        db.execute(
            "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?)",
            (
                "m1",
                "ses_v2_only",
                "assistant",
                1,
                t1,
                json.dumps({"model": {"id": "opencode/older-model"}}),
            ),
        )
        db.execute(
            "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?)",
            (
                "m2",
                "ses_v2_only",
                "assistant",
                2,
                t2,
                json.dumps({"model": {"id": "opencode/mimo-v2.6-flash-free"}}),
            ),
        )
        db.execute(
            "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?)",
            (
                "m3",
                "ses_v2_only",
                "user",
                3,
                t2 + 1000,
                json.dumps({"model": {"id": "should-ignore-user"}}),
            ),
        )

    assert session_file(Host("opencode"), "ses_v2_only") == db_path
    assert session_file(Host("opencode"), "ses_missing") is None
    assert shared_session_id("opencode", boss_key("opencode", "ses_v2_only")) == "ses_v2_only"
    assert session_model(Host("opencode"), "ses_v2_only") == "opencode/mimo-v2.6-flash-free"
    assert (
        session_model(
            Host("opencode"),
            "ses_v2_only",
            since=datetime(2027, 1, 1, 0, 0, 20, tzinfo=UTC),
        )
        == "opencode/mimo-v2.6-flash-free"
    )
    assert (
        session_model(
            Host("opencode"),
            "ses_v2_only",
            since=datetime(2027, 1, 1, 0, 0, 21, tzinfo=UTC),
        )
        is None
    )


def test_opencode_v1_only_and_v1_v2_coexistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from agentnave.native_sessions import boss_key, shared_session_id

    # v1-only database
    v1_db = tmp_path / "opencode-v1.db"
    monkeypatch.setenv("OPENCODE_DB", str(v1_db))
    t1 = int(datetime(2027, 1, 1, 0, 1, 0, tzinfo=UTC).timestamp() * 1000)
    with sqlite3.connect(v1_db) as db:
        db.execute("CREATE TABLE session (id TEXT PRIMARY KEY)")
        db.execute(
            "CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT)"
        )
        db.execute("INSERT INTO session (id) VALUES (?)", ("ses_v1_only",))
        db.execute(
            "INSERT INTO message VALUES (?, ?, ?, ?)",
            ("m1", "ses_v1_only", t1, json.dumps({"role": "assistant", "modelID": "v1-model"})),
        )
    assert session_file(Host("opencode"), "ses_v1_only") == v1_db
    assert shared_session_id("opencode", boss_key("opencode", "ses_v1_only")) == "ses_v1_only"
    assert session_model(Host("opencode"), "ses_v1_only") == "v1-model"

    # v1 + v2 coexisting database: v2 preferred for shared id, v1 fallback still works
    both_db = tmp_path / "opencode-both.db"
    monkeypatch.setenv("OPENCODE_DB", str(both_db))
    with sqlite3.connect(both_db) as db:
        db.execute("CREATE TABLE session (id TEXT PRIMARY KEY)")
        db.execute(
            "CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT)"
        )
        db.execute("CREATE TABLE session_v2 (id TEXT PRIMARY KEY)")
        db.execute(
            "CREATE TABLE session_message ("
            "id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER, "
            "time_created INTEGER, data TEXT)"
        )
        db.execute("INSERT INTO session (id) VALUES (?)", ("ses_v1_legacy",))
        db.execute("INSERT INTO session (id) VALUES (?)", ("ses_shared",))
        db.execute("INSERT INTO session_v2 (id) VALUES (?)", ("ses_shared",))
        db.execute(
            "INSERT INTO message VALUES (?, ?, ?, ?)",
            (
                "m_leg",
                "ses_v1_legacy",
                t1,
                json.dumps({"role": "assistant", "modelId": "legacy-model"}),
            ),
        )
        db.execute(
            "INSERT INTO message VALUES (?, ?, ?, ?)",
            (
                "m_old",
                "ses_shared",
                t1 + 5000,
                json.dumps({"role": "assistant", "modelID": "old-v1-model"}),
            ),
        )
        db.execute(
            "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?)",
            (
                "m_new",
                "ses_shared",
                "assistant",
                1,
                t1,
                json.dumps({"model": {"id": "new-v2-model"}}),
            ),
        )

    assert session_file(Host("opencode"), "ses_v1_legacy") == both_db
    assert session_file(Host("opencode"), "ses_shared") == both_db
    assert shared_session_id("opencode", boss_key("opencode", "ses_v1_legacy")) == "ses_v1_legacy"
    assert shared_session_id("opencode", boss_key("opencode", "ses_shared")) == "ses_shared"
    assert session_model(Host("opencode"), "ses_v1_legacy") == "legacy-model"
    assert session_model(Host("opencode"), "ses_shared") == "new-v2-model"
