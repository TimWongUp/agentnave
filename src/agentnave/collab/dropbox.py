"""Sandbox File-Drop directory lifecycle and safe cross-platform cleanup (ADR-0143)."""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

from agentnave.isolated.repo import is_link, is_same_or_subpath

MAIL_DIR_NAME = ".agentnave-mail"
MAIL_EXCLUDE_RULE = b"/.agentnave-mail/"
DATA_DROP_DIR_NAME = "mail-drop"


def _clear_readonly(path: Path) -> None:
    try:
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            return
        os.chmod(path, mode | stat.S_IWUSR | (stat.S_IXUSR if stat.S_ISDIR(mode) else 0))
    except OSError:
        pass


def safe_rmtree(target: Path, *, expected_parent: Path) -> None:
    """Remove a managed dropbox directory safely without following symlinks or junctions."""
    if not target.exists() and not is_link(target):
        return
    if is_link(target):
        target.unlink(missing_ok=True)
        return
    if not is_same_or_subpath(target, expected_parent):
        raise ValueError(f"Refusing to remove dropbox outside managed parent: {target}")

    def _on_error(func: object, p: str, _exc: BaseException) -> None:
        item = Path(p)
        if is_link(item):
            item.unlink(missing_ok=True)
            return
        _clear_readonly(item)
        _clear_readonly(item.parent)
        if callable(func):
            func(p)

    shutil.rmtree(target, onexc=_on_error)


def ensure_dropbox_dir(
    *,
    data_root: Path,
    invocation_id: str,
    isolated_root: Path | None,
) -> tuple[Path, Path]:
    """Create a per-invocation File-Drop directory and return (dropbox_dir, managed_parent).

    Uses <isolated_root>/.agentnave-mail/<invocation_id> inside a managed isolated worktree,
    and <data_root>/mail-drop/<invocation_id> otherwise; never writes into an ordinary main tree.
    """
    if isolated_root is not None:
        parent = isolated_root / MAIL_DIR_NAME
    else:
        parent = data_root / DATA_DROP_DIR_NAME
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    dropbox = parent / invocation_id
    (dropbox / "inbox").mkdir(mode=0o700, parents=True, exist_ok=True)
    (dropbox / "outbox").mkdir(mode=0o700, parents=True, exist_ok=True)
    return dropbox, parent


def cleanup_invocation_dropbox(dropbox: Path, managed_parent: Path) -> None:
    """Remove one invocation's dropbox directory and prune its parent if now empty."""
    safe_rmtree(dropbox, expected_parent=managed_parent)
    try:
        if managed_parent.is_dir() and not any(managed_parent.iterdir()):
            managed_parent.rmdir()
    except OSError:
        pass


def remove_worktree_mail_dir(worktree_root: Path) -> None:
    """Remove .agentnave-mail from an isolated worktree before dirty-tree / auto_release checks."""
    mail_dir = worktree_root / MAIL_DIR_NAME
    if mail_dir.exists() or is_link(mail_dir):
        safe_rmtree(mail_dir, expected_parent=worktree_root)
