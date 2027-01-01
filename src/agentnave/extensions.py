"""Optional built-ins (ADR-0181). Only the tray persists settings."""

from __future__ import annotations

import json
import stat
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast, get_args

from agentnave.members import SettingsFileError, data_root, read_extension_settings
from agentnave.members import (
    _is_absolute_dir_syntax as is_absolute_dir_syntax,  # pyright: ignore[reportPrivateUsage]
)

if TYPE_CHECKING:
    from agentnave.bots import BotsFile

type Extension = Literal["score", "specialists", "memory_dream", "voice"]

MAX_STATUS_BYTES = 64 * 1024  # Same limit as the tray's scores.rs.
# The tools each extension publishes; `memory_dream` and `voice` add none.
EXTENSION_TOOLS: dict[str, Extension] = {
    "score": "score",
    "start_bot": "specialists",
    "specialist_library": "specialists",
}
_LABELS: dict[Extension, str] = {
    "score": "Batch scoring (批量打分)",
    "specialists": "Specialists (专业员工)",
    "memory_dream": "General memory (通用记忆)",
    "voice": "Voice playback (语音播报)",
}


def disabled_message(name: Extension, subject: str) -> str:
    return (
        f"{subject} is disabled. Enable {_LABELS[name]} in AgentNave App → Settings → "
        "Extensions (设置 → 扩展)."
    )


def _plain_mode(path: Path) -> int:
    """The entry's own mode; 0 when missing, unreadable, or any Windows reparse point (junctions
    and cloud placeholders too), which the tray's `plain_entry` refuses alike."""
    try:
        found = path.lstat()
    except OSError:
        return 0
    return 0 if getattr(found, "st_file_attributes", 0) & 0x400 else found.st_mode


def _plain_file(path: Path) -> bool:
    return stat.S_ISREG(_plain_mode(path))


def _plain_dir(path: Path) -> bool:
    return stat.S_ISDIR(_plain_mode(path))


def _plain_object(path: Path) -> dict[str, object]:
    """The JSON object in a plain file; {} when missing, linked, broken or anything else."""
    try:
        parsed: object = json.loads(path.read_bytes()) if _plain_file(path) else None
    except (OSError, ValueError, RecursionError):
        return {}
    return cast(dict[str, object], parsed) if isinstance(parsed, dict) else {}


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _has_score_history(root: Path) -> bool:
    from agentnave.score_tasks import SCORES_DIR, ScoreJobStatus, is_score_status_file

    directory = root / SCORES_DIR
    if not _plain_dir(directory):
        return False
    for path in directory.glob("score-*.json"):
        try:
            if not _plain_file(path) or not is_score_status_file(path):
                continue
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


def _used_score(root: Path, _settings: dict[str, object]) -> bool:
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


def _used_specialists(root: Path, _settings: dict[str, object]) -> bool:
    from agentnave.bots import list_discoverable_bots

    if not _plain_file(root / "bots.json"):
        return False
    try:
        return bool(list_discoverable_bots(root))
    except ValueError:
        return False


def _used_memory(root: Path, settings: dict[str, object]) -> bool:
    section = settings.get("memory")
    memory = cast(dict[str, object], section) if isinstance(section, dict) else {}
    memory_root, apps = memory.get("root"), memory.get("apps")
    if isinstance(memory_root, str) and is_absolute_dir_syntax(memory_root):
        return True
    if isinstance(apps, dict) and any(on is True for on in cast(dict[str, object], apps).values()):
        return True
    schedule = _plain_object(root / "dream-schedule.json")
    if (
        schedule.get("enabled") is True
        or _text(schedule.get("seat"))
        or (_text(schedule.get("provider")) and _text(schedule.get("model")))
    ):
        return True
    history, dreams = root / "memory-history", root / "dreams"
    log = history / "general.jsonl"
    try:
        return (_plain_dir(history) and _plain_file(log) and log.stat().st_size > 0) or (
            _plain_dir(dreams)
            and any(
                # `glob` ignores case on Windows; the tray does not.
                path.name.startswith("general-")
                and path.name.endswith(".json")
                and _plain_file(path)
                for path in dreams.iterdir()
            )
        )
    except OSError:
        return False


def _used_voice(root: Path, _settings: dict[str, object]) -> bool:
    enabled = _plain_object(root / "voice.json").get("enabled")
    if isinstance(enabled, bool):
        return enabled
    keys = _plain_object(root / "voice-keys.json")
    # `chatgpt_host` names this device's sign-in, it is no credential.
    if any(_text(value) for name, value in keys.items() if name != "chatgpt_host"):
        return True
    account = keys.get("chatgpt")
    return isinstance(account, dict) and _text(cast(dict[str, object], account).get("refresh"))


# Whether files from before a switch was saved show the feature was in use; the tray's
# `settings/extensions.rs` derives the same, and is the only one to save the answer.
_HISTORY: dict[Extension, Callable[[Path, dict[str, object]], bool]] = {
    "score": _used_score,
    "specialists": _used_specialists,
    "memory_dream": _used_memory,
    "voice": _used_voice,
}
EXTENSIONS = frozenset(_HISTORY)


def _enabled(name: Extension, root: Path, settings: dict[str, object]) -> bool:
    section = settings.get("extensions", {})
    if not isinstance(section, dict):
        return False
    saved = cast(dict[str, object], section)
    return saved[name] is True if name in saved else _HISTORY[name](root, settings)


def enabled_extensions(root: Path | None = None) -> frozenset[Extension]:
    try:
        settings = read_extension_settings(root)
    except SettingsFileError:
        return frozenset()
    base = root or data_root()
    return frozenset(name for name in _HISTORY if _enabled(name, base, settings))


def extension_enabled(name: Extension, root: Path | None = None) -> bool:
    try:
        settings = read_extension_settings(root)
    except SettingsFileError:
        return False
    return _enabled(name, root or data_root(), settings)


def offered_bots() -> tuple[BotsFile | None, str | None]:
    """bots.json and its read error, as anything that offers specialists sees it: nothing while
    the extension is off."""
    from agentnave.bots import read_bots_safe

    return read_bots_safe() if extension_enabled("specialists") else (None, None)
