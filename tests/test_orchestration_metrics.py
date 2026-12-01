from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest


@pytest.fixture
def metrics(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.setattr(sys, "path", [str(Path(__file__).parents[1]), *sys.path])
    from scripts import orchestration_metrics

    return orchestration_metrics


def _db(path: Path, rows: list[tuple[str, str, str | None, str, object]]) -> Path:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE tasks (id TEXT PRIMARY KEY, conversation_id TEXT, position INTEGER, "
        "provider TEXT NOT NULL, session_id TEXT, status TEXT NOT NULL, body TEXT NOT NULL)"
    )
    for i, (task_id, provider, sid, status, body) in enumerate(rows):
        raw = body if isinstance(body, str) else json.dumps(body)
        conn.execute(
            "INSERT INTO tasks VALUES (?, 'c', ?, ?, ?, ?, ?)",
            (task_id, i, provider, sid, status, raw),
        )
    conn.commit()
    conn.close()
    return path


def _body(status: str, day: str, **extra: Any) -> dict[str, Any]:
    return {"status": status, "time": f"{day}T10:00:00+00:00", **extra}


ROWS: list[tuple[str, str, str | None, str, object]] = [
    (
        "a1",
        "codex",
        "s1",
        "failed",
        _body(
            "failed",
            "2026-11-20",
            prompt="验收标准：测试通过。止损：超过 10 分钟就停",
            access="write",
            elapsed_ms=10_000,
            seat="impl",
            isolation_id="wt-1",
            isolation_auto_released=True,
        ),
    ),
    (
        "a2",
        "codex",
        "s1",
        "blocked",
        _body(
            "blocked", "2026-11-21", prompt="跑完后说明验收情况", access="write", elapsed_ms=20_000
        ),
    ),
    (
        "a3",
        "codex",
        "s1",
        "succeeded",
        _body("succeeded", "2026-11-22", prompt="继续", access="write", elapsed_ms=30_000),
    ),
    (
        "b1",
        "claude",
        "s2",
        "succeeded",
        _body(
            "succeeded",
            "2026-11-25",
            prompt="只读调查",
            access="read",
            role="correctness-reviewer",
            elapsed_ms=4_000,
            isolation_id="wt-2",
        ),
    ),
    (
        "c1",
        "claude",
        None,
        "running",
        _body(
            "running",
            "2026-11-28",
            prompt="x",
            cwd="/repo",
            seat="review-main",
            role="主审",
            elapsed_ms=0,
        ),
    ),
    ("bad", "grok", "s3", "failed", "not json"),
    ("list", "grok", None, "cancelled", [1, 2]),
]


def test_all_metrics_on_a_synthetic_db(metrics: ModuleType, tmp_path: Path) -> None:
    db = _db(tmp_path / "a#1.db", ROWS)  # "#" must not cut the URI
    before = db.read_bytes()
    result = metrics.compute(metrics.load_tasks(db))
    assert db.read_bytes() == before
    # A closed WAL database in a read-only folder still reads.
    folder = tmp_path / "ro"
    folder.mkdir()
    wal = _db(folder / "w.db", ROWS)
    conn = sqlite3.connect(wal)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.close()
    folder.chmod(0o500)
    try:
        assert metrics.compute(metrics.load_tasks(wal)) == result
    finally:
        folder.chmod(0o700)

    status = result["status"]
    assert status["total"] == 7 and status["running"] == 1
    assert status["by_status"]["failed"] == 2 and status["by_status"]["cancelled"] == 1
    assert status["running_tasks"] == [
        {"id": "c1", "provider": "claude", "time": "2026-11-28T10:00:00+00:00", "cwd": "/repo"}
    ]

    briefs = result["briefs"]
    assert briefs["briefs"] == 5
    assert (briefs["acceptance_strict"], briefs["acceptance_loose"]) == (1, 2)
    assert briefs["stop_point"] == 1 and briefs["stop_point_ratio"] == 0.2

    durations = result["durations"]
    assert durations["all"] == {"count": 4, "p50_s": 10.0, "p90_s": 30.0}
    assert durations["write"] == {"count": 3, "p50_s": 20.0, "p90_s": 30.0}
    assert durations["read"] == {"count": 1, "p50_s": 4.0, "p90_s": 4.0}

    threads = result["threads"]
    assert threads["threads"] == 3 and threads["resumed_threads"] == 1
    assert threads["max_turns"] == 3 and threads["avg_turns"] == round(5 / 3, 2)
    assert threads["max_consecutive_not_succeeded"] == 2

    dispatch = result["dispatch"]
    assert dispatch["isolated"] == 2 and dispatch["auto_released"] == 1
    assert dispatch["auto_released_ratio"] == 0.5
    assert dispatch["by_provider"] == {"codex": 3, "claude": 2, "grok": 2}
    assert dispatch["by_seat"]["impl"] == 1 and dispatch["by_seat"]["review-main"] == 1
    assert dispatch["by_seat"]["(none)"] == 5
    assert dispatch["by_role"] == {"(none)": 5, "correctness-reviewer": 1, "主审": 1}


def test_date_range_and_json_output(
    metrics: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _db(tmp_path / "a.db", ROWS)
    assert (
        metrics.main(["--db", str(db), "--since", "2026-11-21", "--until", "2026-11-25", "--json"])
        == 0
    )
    out = json.loads(capsys.readouterr().out)
    # Malformed rows have no time and fall outside any date range.
    assert out["status"]["total"] == 3
    assert out["threads"]["max_consecutive_not_succeeded"] == 1

    assert metrics.main(["--db", str(db)]) == 0
    text = capsys.readouterr().out
    assert "任务总数：7" in text and "running：1" in text and "c1" in text
    assert "按 seat：" in text and "按 role：" in text and "correctness-reviewer 1" in text


def test_empty_and_missing_db(
    metrics: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _db(tmp_path / "empty.db", [])
    assert metrics.main(["--db", str(db), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"]["total"] == 0 and out["durations"]["all"]["p50_s"] is None
    assert out["threads"]["max_turns"] == 0
    assert metrics.main(["--db", str(db)]) == 0

    missing = tmp_path / "missing.db"
    assert metrics.main(["--db", str(missing)]) == 1
    assert not missing.exists()
