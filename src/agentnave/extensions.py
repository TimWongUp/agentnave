"""Optional built-ins (ADR-0181). Only the tray persists settings."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast, get_args

from agentnave.members import SettingsFileError, data_root, read_extension_settings

MAX_STATUS_BYTES = 64 * 1024  # Same limit as the tray's scores.rs.
EXTENSIONS = frozenset({"score"})


def _has_score_history(root: Path) -> bool:
    from agentnave.score_tasks import SCORES_DIR, ScoreJobStatus, is_score_status_file

    directory = root / SCORES_DIR
    if directory.is_symlink() or not directory.is_dir():
        return False
    for path in directory.glob("score-*.json"):
        if not is_score_status_file(path):
            continue
        try:
            with path.open("rb") as stream:
                raw = stream.read(MAX_STATUS_BYTES + 1)
            if len(raw) > MAX_STATUS_BYTES:
                continue
            parsed: object = json.loads(raw)
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(parsed, dict):
            continue
        doc = cast(dict[str, object], parsed)
        if doc.get("score_id") == path.stem and doc.get("status") in get_args(
            ScoreJobStatus.__value__
        ):
            return True
    return False


def _score_ready(root: Path) -> bool:
    from agentnave.decision_engine import decision_config, resolve_key
    from agentnave.decision_model import KEYS_FILE, DecisionError
    from agentnave.seats import DecisionModelFileError, read_decision_model

    if not _has_score_history(root) or any(
        (root / name).is_symlink() for name in ("decision-model.json", KEYS_FILE)
    ):
        return False
    try:
        config = decision_config(read_decision_model())
        resolve_key(config.provider, config.model)
    except (DecisionModelFileError, DecisionError):
        return False
    return True


def enabled_extensions() -> frozenset[str]:
    try:
        saved = read_extension_settings()
    except SettingsFileError:
        return frozenset()
    if saved is None:
        root = data_root()
        saved = {"score": _score_ready(root)}
    return frozenset(name for name in EXTENSIONS if saved.get(name) is True)
