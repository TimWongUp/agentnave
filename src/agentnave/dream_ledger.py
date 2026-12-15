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
import os
import re
import stat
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
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$")
_AUDIT_SECRET = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30,}"
    r"|Bearer\s+[A-Za-z0-9._-]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)
_AUDIT_PATH = re.compile(
    r"(?:(?<![A-Za-z0-9_.:/-])/(?:Users|home|var|tmp|private|etc|opt|Library)/[^\s\"'`,;)>}\]]+"
    r"|[A-Za-z]:\\[^\s\"'`,;)>}\]]+)"
)


def sanitize_audit_text(text: str) -> str:
    """Redact potential secrets and local absolute paths from audit strings before writing."""
    cleaned = _AUDIT_SECRET.sub("[redacted-secret]", text)
    cleaned = _AUDIT_PATH.sub("[local-path]", cleaned)
    return cleaned


def _scrub_record(record: Mapping[str, object]) -> dict[str, object]:
    out = dict(record)
    if isinstance(summary := out.get("summary"), str):
        out["summary"] = sanitize_audit_text(summary)
    for list_key, fields in (
        ("sources", ("reason",)),
        ("digests", ("summary",)),
        ("applied", ("reason",)),
        ("unapplied", ("reason", "reject_reason")),
    ):
        raw_list = out.get(list_key)
        if not isinstance(raw_list, list):
            continue
        cleaned_list: list[object] = []
        for entry in cast(list[object], raw_list):
            if not isinstance(entry, dict):
                cleaned_list.append(entry)
                continue
            item = dict(cast(dict[str, object], entry))
            for field in fields:
                if isinstance(val := item.get(field), str):
                    item[field] = sanitize_audit_text(val)
            cleaned_list.append(item)
        out[list_key] = cleaned_list
    return out


type OwnedLines = dict[str, set[str]]


def validate_run_id(run_id: str) -> str:
    """Reject empty, oversized or path-escaping run/manifest identifiers."""
    if not _SAFE_ID.fullmatch(run_id) or ".." in run_id:
        raise ValueError(f"非法的 run_id：{run_id!r}")
    return run_id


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


def read_run_record(data_root: Path, run_id: str) -> dict[str, object]:
    """Read `runs/<run_id>.json`, refusing symlinks and malformed records."""
    safe_id = validate_run_id(run_id)
    path = resolve_within_dir(data_root, DREAMS_DIR, RUNS_DIR, f"{safe_id}.json")
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        raise ValueError(f"未找到梦境运行记录：{safe_id}") from exc
    except OSError as exc:
        raise ValueError(f"无法读取梦境运行记录：{safe_id}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"梦境运行记录不是普通文件：{safe_id}")
    try:
        raw = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise ValueError(f"梦境运行记录损坏：{safe_id}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"梦境运行记录格式不对：{safe_id}")
    return cast(dict[str, object], raw)


def write_run_record(data_root: Path, record: Mapping[str, object]) -> Path:
    """Write `runs/<run_id>.json`, redacting local paths and secrets at the serialization boundary."""
    raw_id = record.get("run_id")
    if not isinstance(raw_id, str):
        raise ValueError("运行记录缺少 run_id")
    safe_id = validate_run_id(raw_id)
    path = _private_dir(data_root, RUNS_DIR) / f"{safe_id}.json"
    _write_json(path, {"version": LEDGER_VERSION, **_scrub_record(record)})
    return path


def write_landed_manifest(
    data_root: Path,
    run_id: str,
    at: str,
    changes: Sequence[Mapping[str, object]],
    *,
    manifest_id: str | None = None,
    by: str | None = None,
) -> Path:
    """Write `landed-manifests/<manifest_id>.json` listing the lines landed by a dream, adopt, or
    undo operation so the tray can attribute them precisely."""
    safe_run_id = validate_run_id(run_id)
    safe_manifest_id = validate_run_id(manifest_id or safe_run_id)
    actor = by if isinstance(by, str) and by.strip() else f"dream:{safe_run_id}"
    path = _private_dir(data_root, MANIFESTS_DIR) / f"{safe_manifest_id}.json"
    _write_json(
        path,
        {
            "version": LEDGER_VERSION,
            "manifest_id": safe_manifest_id,
            "run_id": safe_run_id,
            "by": actor,
            "at": at,
            "changes": list(changes),
        },
    )
    return path


def _is_pending_proposal_item(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    item = cast(dict[str, object], entry)
    return (
        item.get("adoptable") is True
        and item.get("adopted") is not True
        and item.get("dismissed") is not True
    )


def _slim_expired_pending_record(path: Path, st: os.stat_result) -> bool:
    """Keep only minimal pending-proposal payload past the 90-day retention window, stripping
    expired sources/digests/applied/files while preserving proposal indices and original mtime.
    Returns True if the file still holds pending proposals and must be kept."""
    try:
        raw = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return False
    if not isinstance(raw, dict):
        return False
    doc = cast(dict[str, object], raw)
    if doc.get("bot") is not None:
        return False
    unapplied = doc.get("unapplied")
    if not isinstance(unapplied, list):
        return False
    items = cast(list[object], unapplied)
    if not any(_is_pending_proposal_item(entry) for entry in items):
        return False
    if doc.get("audit_pruned") is not True:
        slim_unapplied: list[dict[str, object]] = [
            cast(dict[str, object], entry)
            if _is_pending_proposal_item(entry)
            else {"adoptable": False, "expired": True}
            for entry in items
        ]
        slim_doc: dict[str, object] = {
            **doc,
            "summary": "已超过 90 天保留期，仅保留待采纳的常驻页提议。",
            "sources": [],
            "digests": [],
            "applied": [],
            "files": [],
            "unapplied": slim_unapplied,
            "audit_pruned": True,
        }
        _write_json(path, slim_doc)
        os.utime(path, (st.st_atime, st.st_mtime))
    return True


def prune_old_records(data_root: Path, now: datetime) -> None:
    """Remove run records and landed manifests older than the 90-day retention.

    Run records that still hold an unadopted, undismissed resident-page proposal are stripped of
    expired audit data (sources/digests/applied/files) and kept only until the user decides.
    """
    cutoff = (now.astimezone(UTC) - timedelta(days=RUN_RETENTION_DAYS)).timestamp()
    base = resolve_within_dir(data_root, DREAMS_DIR)
    for name in (RUNS_DIR, MANIFESTS_DIR):
        directory = base / name
        if not directory.is_dir():
            continue
        for entry in directory.glob("*.json"):
            try:
                if entry.is_file():
                    st = entry.stat()
                    if st.st_mtime < cutoff:
                        if name == RUNS_DIR and _slim_expired_pending_record(entry, st):
                            continue
                        entry.unlink()
            except OSError:
                continue
