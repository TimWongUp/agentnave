"""Shared memory contract with the App (ADR-0152): the line-level change history both sides
append to. The L0 block lives in the accounts' global rules, which the App writes; the service
neither reads nor carries it."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agentnave.store import write_file

HISTORY_DIR = "memory-history"
HISTORY_DAYS = 90
HISTORY_MAX_LINES = 1000


def record_change(
    data_root: Path,
    log: str,
    *,
    by: str,
    file: str,
    added: Sequence[str],
    removed: Sequence[str],
    now: datetime | None = None,
) -> None:
    """Append one change to <data root>/memory-history/<log>.jsonl, keeping 90 days and at most
    1000 lines. Preview builds never write it."""
    if os.environ.get("AGENTNAVE_PREVIEW") or not (added or removed):
        return
    when = now if now is not None else datetime.now(UTC)
    path = data_root / HISTORY_DIR / f"{log}.jsonl"
    entry = {
        "at": when.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "by": by,
        "file": file,
        "added": list(added),
        "removed": list(removed),
    }
    cutoff = when - timedelta(days=HISTORY_DAYS)
    kept: list[str] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []
    for line in lines:
        try:
            at = datetime.fromisoformat(str(json.loads(line)["at"]).replace("Z", "+00:00"))
        except (ValueError, KeyError, TypeError):
            continue
        if at >= cutoff:
            kept.append(line)
    kept.append(json.dumps(entry, ensure_ascii=False))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_file(path, ("\n".join(kept[-HISTORY_MAX_LINES:]) + "\n").encode("utf-8"))
