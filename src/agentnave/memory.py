"""Shared memory contracts with the App (ADR-0151): the L0 block it writes, the line-level
change history both sides append to, and who reads L0."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agentnave import accounts
from agentnave.host import tray_private_client
from agentnave.members import read_memory_settings
from agentnave.models import Host
from agentnave.store import write_file

L0_FILE = "memory-l0.md"
HISTORY_DIR = "memory-history"
HISTORY_DAYS = 90
HISTORY_MAX_LINES = 1000


def read_l0(data_root: Path) -> str | None:
    """The L0 block the App wrote; None when it is missing or blank."""
    try:
        text = (data_root / L0_FILE).read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return None
    return text.strip() or None


def reads_memory(
    host: Host, *, provider: str, account: str | None, bot_memory: bool | None
) -> bool:
    """Whether a run reads L0: only a clean account does. A Bot (or a seat a Bot hands work to)
    follows that Bot's switch; behind a boss host the host's switch must be on too, while the
    App's own server has no boss host, so the Bot's switch decides alone."""
    if bot_memory is False:
        return False
    try:
        found = accounts.resolve(provider, account)
    except ValueError:
        return False
    if found is None or found.kind != "clean":
        return False
    if tray_private_client():
        return bot_memory is True
    try:
        return read_memory_settings().app_enabled(host.app_id or host.name or "")
    except ValueError:
        return False  # a broken memory section reads as every switch off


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
