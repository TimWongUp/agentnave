"""Private audit files of general dreaming under `<data root>/dreams/` (ADR-0154 §3, §6).

- `runs/<run_id>.json` (`version: 1`): one structured run record (digests, applied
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
from typing import Literal, cast

from agentnave.bots import resolve_within_dir
from agentnave.store import write_file

type DreamLang = Literal["zh", "en"]
DEFAULT_DREAM_LANG: DreamLang = "zh"

DREAMS_DIR = "dreams"
RUNS_DIR = "runs"
MANIFESTS_DIR = "landed-manifests"
LEDGER_VERSION = 1
RUN_RETENTION_DAYS = 90
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$")


def normalize_dream_lang(lang: str | None) -> DreamLang:
    """Normalize optional dream language (`zh` | `en`), defaulting None to `zh`."""
    if lang is None:
        return DEFAULT_DREAM_LANG
    cleaned = lang.strip().lower()
    if cleaned == "en":
        return "en"
    if cleaned == "zh":
        return "zh"
    raise ValueError(f"Unsupported dream language: {lang!r} (expected 'zh' or 'en')")


def is_english(lang: str | None) -> bool:
    return normalize_dream_lang(lang) == "en"


def pick_text(lang: str | None, zh: str, en: str) -> str:
    return en if is_english(lang) else zh


def validate_run_id(run_id: str, *, lang: DreamLang = DEFAULT_DREAM_LANG) -> str:
    """Reject empty, oversized or path-escaping run/manifest identifiers."""
    if not _SAFE_ID.fullmatch(run_id) or ".." in run_id:
        raise ValueError(
            {"zh": f"非法的 run_id：{run_id!r}", "en": f"Invalid run_id: {run_id!r}"}[lang]
        )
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


def read_run_record(
    data_root: Path, run_id: str, *, lang: DreamLang = DEFAULT_DREAM_LANG
) -> dict[str, object]:
    """Read `runs/<run_id>.json`, refusing symlinks and malformed records."""
    safe_id = validate_run_id(run_id, lang=lang)
    path = resolve_within_dir(data_root, DREAMS_DIR, RUNS_DIR, f"{safe_id}.json")
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        raise ValueError(
            {
                "zh": f"未找到梦境运行记录：{safe_id}",
                "en": f"Dream run record not found: {safe_id}",
            }[lang]
        ) from exc
    except OSError as exc:
        raise ValueError(
            {
                "zh": f"无法读取梦境运行记录：{safe_id}",
                "en": f"Failed to read dream run record: {safe_id}",
            }[lang]
        ) from exc
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(
            {
                "zh": f"梦境运行记录不是普通文件：{safe_id}",
                "en": f"Dream run record is not a regular file: {safe_id}",
            }[lang]
        )
    try:
        raw = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise ValueError(
            {
                "zh": f"梦境运行记录损坏：{safe_id}",
                "en": f"Dream run record is corrupted: {safe_id}",
            }[lang]
        ) from exc
    if not isinstance(raw, dict):
        raise ValueError(
            {
                "zh": f"梦境运行记录格式不对：{safe_id}",
                "en": f"Invalid dream run record format: {safe_id}",
            }[lang]
        )
    return cast(dict[str, object], raw)


def write_run_record(
    data_root: Path, record: Mapping[str, object], *, lang: DreamLang = DEFAULT_DREAM_LANG
) -> Path:
    """Write `runs/<run_id>.json` without rewriting record text."""
    raw_id = record.get("run_id")
    if not isinstance(raw_id, str):
        raise ValueError({"zh": "运行记录缺少 run_id", "en": "Run record is missing run_id"}[lang])
    safe_id = validate_run_id(raw_id, lang=lang)
    path = _private_dir(data_root, RUNS_DIR) / f"{safe_id}.json"
    _write_json(path, {"version": LEDGER_VERSION, **record})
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


def _parse_utc_iso(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _is_pending_proposal_item(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    item = cast(dict[str, object], entry)
    return (
        item.get("adoptable") is True
        and item.get("adopted") is not True
        and item.get("dismissed") is not True
    )


def _is_recent_adopted_item(entry: object, now: datetime) -> bool:
    if not isinstance(entry, dict):
        return False
    item = cast(dict[str, object], entry)
    if item.get("adopted") is not True or item.get("reverted") is True:
        return False
    adopted_at = _parse_utc_iso(item.get("adopted_at"))
    if adopted_at is None:
        return False
    return adopted_at >= now.astimezone(UTC) - timedelta(hours=24)


def _is_expired_tombstone(entry: object) -> bool:
    return (
        isinstance(entry, dict)
        and cast(dict[str, object], entry).get("expired") is True
        and len(cast(dict[str, object], entry)) <= 2
    )


def _handle_run_retention(
    path: Path,
    st: os.stat_result,
    now: datetime,
    cutoff_dt: datetime,
    *,
    lang: DreamLang = DEFAULT_DREAM_LANG,
) -> bool:
    """Return True if `path` should be kept (possibly after slimming expired fields), or False if
    it is past the 90-day retention window with no pending/recent-adopted items and should be deleted."""
    mtime_expired = st.st_mtime < cutoff_dt.timestamp()
    try:
        raw = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return not mtime_expired
    if not isinstance(raw, dict):
        return not mtime_expired
    doc = cast(dict[str, object], raw)
    at_dt = _parse_utc_iso(doc.get("at"))
    expired = mtime_expired or (at_dt is not None and at_dt < cutoff_dt)
    if not expired:
        return True
    if doc.get("bot") is not None:
        return False
    unapplied = doc.get("unapplied")
    if not isinstance(unapplied, list):
        return False
    items = cast(list[object], unapplied)

    def _keep_item(e: object) -> bool:
        return _is_pending_proposal_item(e) or _is_recent_adopted_item(e, now)

    if not any(_keep_item(entry) for entry in items):
        return False
    needs_slim = doc.get("audit_pruned") is not True or any(
        not _keep_item(entry) and not _is_expired_tombstone(entry) for entry in items
    )
    if needs_slim:
        slim_unapplied: list[dict[str, object]] = [
            cast(dict[str, object], entry)
            if _keep_item(entry)
            else {"adoptable": False, "expired": True}
            for entry in items
        ]
        rec_lang = doc.get("lang")
        eff_lang = rec_lang if rec_lang in ("zh", "en") else lang
        slim_doc: dict[str, object] = {
            **doc,
            "summary": {
                "zh": "已超过 90 天保留期，仅保留待采纳的常驻页提议。",
                "en": (
                    "Past the 90-day retention window; keeping only pending resident-page proposals."
                ),
            }[eff_lang],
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


def prune_old_records(
    data_root: Path, now: datetime, *, lang: DreamLang = DEFAULT_DREAM_LANG
) -> None:
    """Remove run records and landed manifests older than the 90-day retention.

    Run records that still hold an unadopted, undismissed resident-page proposal (or an adopted
    proposal within the 24-hour regret window) are stripped of expired audit data and kept only
    until the user decides and the regret window passes.
    """
    cutoff_dt = now.astimezone(UTC) - timedelta(days=RUN_RETENTION_DAYS)
    cutoff = cutoff_dt.timestamp()
    base = resolve_within_dir(data_root, DREAMS_DIR)
    for name in (RUNS_DIR, MANIFESTS_DIR):
        directory = base / name
        if not directory.is_dir():
            continue
        for entry in directory.glob("*.json"):
            try:
                if not entry.is_file():
                    continue
                st = entry.stat()
                if name == RUNS_DIR:
                    if not _handle_run_retention(entry, st, now, cutoff_dt, lang=lang):
                        entry.unlink()
                elif st.st_mtime < cutoff:
                    entry.unlink()
            except OSError:
                continue
