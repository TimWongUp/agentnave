"""Private audit files of general dreaming under `<data root>/dreams/` (ADR-0154 §3, §6).

- `owned-lines.json` (`version: 1`): page path -> SHA-256 of each normalized line the dream
  wrote. Only hashes, never text. A line the user edits by hand stops matching and becomes
  user-owned, so dreaming can no longer replace or retire it.
- `runs/<run_id>.json` (`version: 1`): one structured, path-free run record (digests, applied
  and unapplied proposals, file hashes before/after) kept for 90 days for the tray to read.
- `landed-manifests/<run_id>.json` (`version: 1`): exactly the lines one run landed, so the tray
  can attribute them as `dream:<run_id>` instead of a plain file change.

Directories are `0700`, files `0600` (written atomically). Nothing here is process-local state.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

from agentnave.bots import resolve_within_dir
from agentnave.store import write_file

DREAMS_DIR = "dreams"
OWNED_LINES_FILE = "owned-lines.json"
RUNS_DIR = "runs"
MANIFESTS_DIR = "landed-manifests"
LEDGER_VERSION = 1
RUN_RETENTION_DAYS = 90

type OwnedLines = dict[str, set[str]]


def dreams_dir(data_root: Path) -> Path:
    path = resolve_within_dir(data_root, DREAMS_DIR)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def _private_dir(data_root: Path, name: str) -> Path:
    path = dreams_dir(data_root) / name
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def _write_json(path: Path, doc: object) -> None:
    data = json.dumps(doc, ensure_ascii=False, indent=1) + "\n"
    write_file(path, data.encode("utf-8"))


def line_hash(line: str) -> str:
    """Hash of one memory line after trimming surrounding whitespace."""
    return hashlib.sha256(line.strip().encode("utf-8")).hexdigest()


def text_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_owned_lines(data_root: Path) -> OwnedLines:
    """The dream-owned line hashes; a missing or unreadable file owns nothing."""
    path = resolve_within_dir(data_root, DREAMS_DIR) / OWNED_LINES_FILE
    try:
        raw = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    doc = cast(dict[str, object], raw)
    pages = doc.get("pages")
    if doc.get("version") != LEDGER_VERSION or not isinstance(pages, dict):
        return {}
    owned: OwnedLines = {}
    for page, hashes in cast(dict[object, object], pages).items():
        if isinstance(page, str) and isinstance(hashes, list):
            owned[page] = {h for h in cast(list[object], hashes) if isinstance(h, str)}
    return owned


def prune_owned_lines(owned: OwnedLines, pages: Mapping[str, str]) -> None:
    """Drop hashes whose line no longer exists on its page (or whose page is gone)."""
    for page in list(owned):
        text = pages.get(page)
        if text is None:
            del owned[page]
            continue
        present = {line_hash(line) for line in text.splitlines() if line.strip()}
        owned[page] &= present
        if not owned[page]:
            del owned[page]


def write_owned_lines(data_root: Path, owned: OwnedLines) -> None:
    doc = {
        "version": LEDGER_VERSION,
        "pages": {page: sorted(hashes) for page, hashes in sorted(owned.items()) if hashes},
    }
    _write_json(dreams_dir(data_root) / OWNED_LINES_FILE, doc)


def write_run_record(data_root: Path, record: Mapping[str, object]) -> Path:
    """Write `runs/<run_id>.json`; the record must already be free of raw session paths."""
    path = _private_dir(data_root, RUNS_DIR) / f"{record['run_id']}.json"
    _write_json(path, {"version": LEDGER_VERSION, **record})
    return path


def write_landed_manifest(
    data_root: Path, run_id: str, at: str, changes: Sequence[Mapping[str, object]]
) -> Path:
    """Write `landed-manifests/<run_id>.json` listing the lines this run really landed."""
    path = _private_dir(data_root, MANIFESTS_DIR) / f"{run_id}.json"
    _write_json(
        path, {"version": LEDGER_VERSION, "run_id": run_id, "at": at, "changes": list(changes)}
    )
    return path


def prune_old_records(data_root: Path, now: datetime) -> None:
    """Remove run records and landed manifests older than the 90-day retention."""
    cutoff = (now.astimezone(UTC) - timedelta(days=RUN_RETENTION_DAYS)).timestamp()
    base = resolve_within_dir(data_root, DREAMS_DIR)
    for name in (RUNS_DIR, MANIFESTS_DIR):
        directory = base / name
        if not directory.is_dir():
            continue
        for entry in directory.glob("*.json"):
            try:
                if entry.is_file() and entry.stat().st_mtime < cutoff:
                    entry.unlink()
            except OSError:
                continue
