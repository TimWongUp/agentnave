"""Offline orchestration metrics from the AgentNave history database (ADR-0133 review).

Reads ``agentnave.db`` read-only and spends no provider quota. Usage:

    uv run python scripts/orchestration_metrics.py [--db PATH] [--since YYYY-MM-DD]
        [--until YYYY-MM-DD] [--json]

``--since``/``--until`` are inclusive and compare the ISO date of each task's ``time``.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

DEFAULT_DB = Path.home() / ".agentnave" / "agentnave.db"
# Strict: an explicit acceptance/completion heading; loose: the words anywhere (ADR-0133).
STRICT_ACCEPTANCE = re.compile(
    r"(验收标准|完成标准|验收\s*[:：]|acceptance criteria|definition of done)", re.IGNORECASE
)
LOOSE_ACCEPTANCE = re.compile(
    r"(验收|完成标准|完成条件|acceptance|definition of done|done when)", re.IGNORECASE
)
STOP_POINT = re.compile(r"(止损|停点|何时停|停下|stop (when|if|at)|stop condition)", re.IGNORECASE)
NOT_SUCCEEDED = ("failed", "blocked")


@dataclass(frozen=True)
class Task:
    id: str
    provider: str
    session_id: str | None
    status: str
    time: str
    body: dict[str, Any]


def load_tasks(db: Path) -> list[Task]:
    """All task rows, oldest first; a body that is not a JSON object reads as empty."""
    uri = db.resolve().as_uri()
    try:
        rows = _rows(f"{uri}?mode=ro")
    except sqlite3.OperationalError:
        # A closed WAL database in a read-only folder: read the file as it stands.
        rows = _rows(f"{uri}?immutable=1")
    tasks = [_task(*row) for row in rows]
    return sorted(tasks, key=lambda t: t.time)


def _rows(uri: str) -> list[tuple[str, str, str | None, str, str]]:
    conn = sqlite3.connect(uri, uri=True)
    try:
        return conn.execute(
            "SELECT id, provider, session_id, status, body FROM tasks ORDER BY rowid"
        ).fetchall()
    finally:
        conn.close()


def _task(row_id: str, provider: str, session_id: str | None, status: str, raw: str) -> Task:
    try:
        parsed: object = json.loads(raw)
    except (TypeError, ValueError):
        parsed = None
    body = cast(dict[str, Any], parsed) if isinstance(parsed, dict) else {}
    return Task(
        id=str(row_id),
        provider=str(body.get("provider") or provider),
        session_id=_text(body.get("session_id")) or session_id,
        status=str(body.get("status") or status),
        time=_text(body.get("time")) or "",
        body=body,
    )


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def in_range(tasks: Iterable[Task], since: str | None, until: str | None) -> list[Task]:
    kept: list[Task] = []
    for task in tasks:
        day = task.time[:10]
        if (since or until) and not day:
            continue
        if (since and day < since) or (until and day > until):
            continue
        kept.append(task)
    return kept


def ratio(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def percentile(values: Sequence[float], fraction: float) -> float | None:
    """Nearest-rank percentile."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, -(-int(fraction * 100) * len(ordered) // 100))
    return ordered[min(rank, len(ordered)) - 1]


def status_metrics(tasks: Sequence[Task]) -> dict[str, Any]:
    running = [t for t in tasks if t.status == "running"]
    return {
        "total": len(tasks),
        "by_status": dict(Counter(t.status for t in tasks).most_common()),
        "running": len(running),
        "running_tasks": [
            {"id": t.id, "provider": t.provider, "time": t.time, "cwd": t.body.get("cwd")}
            for t in running
        ],
    }


def brief_metrics(tasks: Sequence[Task]) -> dict[str, Any]:
    prompts = [p for t in tasks if isinstance(p := t.body.get("prompt"), str) and p.strip()]
    strict = sum(1 for p in prompts if STRICT_ACCEPTANCE.search(p))
    loose = sum(1 for p in prompts if LOOSE_ACCEPTANCE.search(p))
    stop = sum(1 for p in prompts if STOP_POINT.search(p))
    return {
        "briefs": len(prompts),
        "acceptance_strict": strict,
        "acceptance_strict_ratio": ratio(strict, len(prompts)),
        "acceptance_loose": loose,
        "acceptance_loose_ratio": ratio(loose, len(prompts)),
        "stop_point": stop,
        "stop_point_ratio": ratio(stop, len(prompts)),
    }


def _seconds(task: Task) -> float | None:
    value = task.body.get("elapsed_ms")
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    return value / 1000


def duration_metrics(tasks: Sequence[Task]) -> dict[str, Any]:
    groups = {
        "all": tasks,
        "write": [t for t in tasks if t.body.get("access") == "write"],
        "read": [t for t in tasks if t.body.get("access") == "read"],
    }
    result: dict[str, Any] = {}
    for name, group in groups.items():
        seconds = [s for t in group if (s := _seconds(t)) is not None]
        p50, p90 = percentile(seconds, 0.5), percentile(seconds, 0.9)
        result[name] = {
            "count": len(seconds),
            "p50_s": None if p50 is None else round(p50, 1),
            "p90_s": None if p90 is None else round(p90, 1),
        }
    return result


def _longest_failure_run(statuses: Iterable[str]) -> int:
    longest = current = 0
    for status in statuses:
        current = current + 1 if status in NOT_SUCCEEDED else 0
        longest = max(longest, current)
    return longest


def thread_metrics(tasks: Sequence[Task]) -> dict[str, Any]:
    threads: dict[tuple[str, str], list[str]] = {}
    for task in tasks:  # Already in time order.
        if task.session_id:
            threads.setdefault((task.provider, task.session_id), []).append(task.status)
    turns = [len(statuses) for statuses in threads.values()]
    resumed = sum(1 for n in turns if n > 1)
    return {
        "threads": len(threads),
        "resumed_threads": resumed,
        "resumed_ratio": ratio(resumed, len(threads)),
        "avg_turns": round(sum(turns) / len(turns), 2) if turns else 0.0,
        "max_turns": max(turns, default=0),
        "max_consecutive_not_succeeded": max(
            (_longest_failure_run(s) for s in threads.values()), default=0
        ),
    }


def dispatch_metrics(tasks: Sequence[Task]) -> dict[str, Any]:
    isolated = [t for t in tasks if t.body.get("isolation_id")]
    released = sum(1 for t in isolated if t.body.get("isolation_auto_released") is True)
    return {
        "isolated": len(isolated),
        "isolated_ratio": ratio(len(isolated), len(tasks)),
        "auto_released": released,
        "auto_released_ratio": ratio(released, len(isolated)),
        "by_provider": dict(Counter(t.provider for t in tasks).most_common()),
        "by_seat": dict(
            Counter(_text(t.body.get("seat")) or "(none)" for t in tasks).most_common()
        ),
        "by_role": dict(
            Counter(_text(t.body.get("role")) or "(none)" for t in tasks).most_common()
        ),
    }


def compute(tasks: Sequence[Task]) -> dict[str, Any]:
    return {
        "status": status_metrics(tasks),
        "briefs": brief_metrics(tasks),
        "durations": duration_metrics(tasks),
        "threads": thread_metrics(tasks),
        "dispatch": dispatch_metrics(tasks),
    }


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def _counts(counts: dict[str, int]) -> str:
    return "、".join(f"{k} {v}" for k, v in counts.items()) or "无"


def render(metrics: dict[str, Any]) -> str:
    s, b, d = metrics["status"], metrics["briefs"], metrics["durations"]
    t, x = metrics["threads"], metrics["dispatch"]
    lines = [
        f"任务总数：{s['total']}",
        f"状态分布：{_counts(s['by_status'])}",
        f"running：{s['running']}",
        *(f"  - {r['id']}  {r['provider']}  {r['time']}  {r['cwd']}" for r in s["running_tasks"]),
        f"简报：{b['briefs']} 条；验收（严格）{b['acceptance_strict']}（"
        f"{_pct(b['acceptance_strict_ratio'])}）、验收（宽松）{b['acceptance_loose']}（"
        f"{_pct(b['acceptance_loose_ratio'])}）、止损/停点 {b['stop_point']}（"
        f"{_pct(b['stop_point_ratio'])}）",
        "耗时（秒）：",
        *(
            f"  - {name}：{g['count']} 条，p50 {g['p50_s']}，p90 {g['p90_s']}"
            for name, g in d.items()
        ),
        f"线程：{t['threads']} 个；多轮续接 {t['resumed_threads']}（{_pct(t['resumed_ratio'])}），"
        f"平均 {t['avg_turns']} 轮，最多 {t['max_turns']} 轮，"
        f"同线程连续未成功最多 {t['max_consecutive_not_succeeded']} 次",
        f"隔离目录：{x['isolated']}（{_pct(x['isolated_ratio'])}），"
        f"自动释放 {x['auto_released']}（{_pct(x['auto_released_ratio'])}）",
        f"按 provider：{_counts(x['by_provider'])}",
        f"按 seat：{_counts(x['by_seat'])}",
        f"按 role：{_counts(x['by_role'])}",
    ]
    return "\n".join(lines)


def _date(value: str) -> str:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise argparse.ArgumentTypeError("expected YYYY-MM-DD")
    return value


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline orchestration metrics from agentnave.db")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--since", type=_date)
    parser.add_argument("--until", type=_date)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if not args.db.is_file():
        print(f"database not found: {args.db}", file=sys.stderr)
        return 1
    try:
        tasks = load_tasks(args.db)
    except sqlite3.Error as exc:
        print(f"cannot read {args.db}: {exc}", file=sys.stderr)
        return 1
    metrics = compute(in_range(tasks, args.since, args.until))
    print(json.dumps(metrics, ensure_ascii=False, indent=2) if args.json else render(metrics))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
