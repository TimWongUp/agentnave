"""Specialist root guards for bots.json v3 (ADR-0153 "切换员工根目录与阻止旧版误写").

The tray App alone switches the specialist root: inside its stop-writing window it writes
`<data_root>/bots-migration.json`, merges legacy homes, then commits the new root by replacing
bots.json atomically. While that marker exists in any form the service neither starts a
specialist nor writes specialist assets. Everything here is read from disk on demand, so it adds
no in-process state to `restart_safe`.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from agentnave.bots import BotConfig, ensure_safe_memory_root, is_native_absolute, memory_root

BOTS_MIGRATION_FILENAME = "bots-migration.json"
UPGRADE_HINT = (
    "Save the specialist or switch the specialist root in the AgentNave App to finish "
    "upgrading bots.json to v3, then try again."
)


class BotAssetsBlocked(ValueError):
    """Specialist assets cannot be started from or written to right now."""


def bots_migration_active(data_root: Path) -> bool:
    """Whether the tray's root-switch marker exists; any entry counts, links and junk included."""
    return os.path.lexists(data_root / BOTS_MIGRATION_FILENAME)


def ensure_no_bots_migration(data_root: Path, *, action: str) -> None:
    if bots_migration_active(data_root):
        raise BotAssetsBlocked(
            f"AgentNave App is switching the specialist root ({BOTS_MIGRATION_FILENAME}); "
            f"{action} is paused. Wait for the switch to finish or recover, then try again."
        )


def _folded(path: Path) -> str:
    text = str(path)
    return text.casefold() if sys.platform in ("darwin", "win32") else text


def _real(path: Path) -> Path:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return path.absolute()


def roots_overlap(a: Path, b: Path) -> bool:
    """Whether two roots are the same directory or one holds the other, by resolved path and,
    when both exist, by physical identity."""
    try:
        if a.exists() and b.exists() and os.path.samefile(a, b):
            return True
    except OSError:
        pass
    ra, rb = _real(a), _real(b)
    fa, fb = _folded(ra), _folded(rb)
    if fa == fb:
        return True
    sep = os.sep
    return fa.startswith(fb.rstrip(sep) + sep) or fb.startswith(fa.rstrip(sep) + sep)


def verify_bots_root(root: Path, data_root: Path) -> Path:
    """Check a v3 specialist root before any use: native absolute, no link on the way, and
    neither equal to nor nested with the general memory root (ADR-0153)."""
    if not is_native_absolute(str(root)):
        raise BotAssetsBlocked(
            f"Specialist root {root} is not usable on this device; choose a specialist root "
            "again in the AgentNave App."
        )
    try:
        ensure_safe_memory_root(root)
    except ValueError as exc:
        raise BotAssetsBlocked(f"Specialist root {root} is unsafe: {exc}") from exc
    general = memory_root(data_root)
    if roots_overlap(root, general):
        raise BotAssetsBlocked(
            f"Specialist root {root} overlaps or nests with general memory root {general}; "
            "separate them in the AgentNave App."
        )
    return root


def verify_bot_home(bot: BotConfig, data_root: Path) -> Path:
    """The specialist's home after the v3 root checks; legacy entries keep their old rules."""
    root = bot.bots_root()
    if root is not None:
        verify_bots_root(root, data_root)
        home = root / bot.id
        try:
            ensure_safe_memory_root(home)
        except ValueError as exc:
            raise BotAssetsBlocked(f"Specialist directory {home} is unsafe: {exc}") from exc
        return home
    return bot.local_dir()


def check_bot_start(bot: BotConfig, data_root: Path, *, action: str) -> None:
    """Gate every new specialist start and continuation: no root switch in progress, and a v3
    home that passes the root checks. v1/v2 entries may still run on their legacy homes."""
    ensure_no_bots_migration(data_root, action=action)
    verify_bot_home(bot, data_root)


def check_bot_continuation(bot: BotConfig, layout: int | None, data_root: Path) -> None:
    """A session keeps the memory layout it started with: one begun on legacy unscoped
    materials is not continued under v3 project scoping (ADR-0153 续接)."""
    check_bot_start(bot, data_root, action="resuming specialist tasks")
    if (3 if bot.scoped_memory else None) != layout:
        raise BotAssetsBlocked(
            f"Specialist {bot.id!r}'s bots.json memory layout changed after this session started "
            "and cannot be resumed; start a new task with the same specialist."
        )
