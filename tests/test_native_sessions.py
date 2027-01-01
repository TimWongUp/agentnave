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
