"""Sandbox File-Drop directory lifecycle and safe cross-platform cleanup (ADR-0143)."""

from __future__ import annotations

import os
import re
import shutil
import stat
from contextlib import suppress
from pathlib import Path

from agentnave.isolated.repo import is_link, is_same_or_subpath
from agentnave.locks import contained_directory

MAIL_DIR_NAME = ".agentnave-mail"
MAIL_EXCLUDE_RULE = b"/.agentnave-mail/"
DATA_DROP_DIR_NAME = "mail-drop"
SAFE_DROP_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")
_RESERVED_DIR_NAMES = frozenset({MAIL_DIR_NAME, DATA_DROP_DIR_NAME, "inbox", "outbox"})


def _safe_subdir(parent: Path, name: str) -> Path:
    if name not in _RESERVED_DIR_NAMES and not SAFE_DROP_ID.fullmatch(name):
        raise ValueError(f"Invalid dropbox directory component: {name!r}")
    if not contained_directory(parent):
        raise ValueError(f"Unsafe dropbox parent directory: {parent}")
    path = parent / name
    if not contained_directory(path):
        raise ValueError(f"Dropbox directory may not be a link: {path}")
    path.mkdir(mode=0o700, exist_ok=True)
    if not contained_directory(path) or not path.is_dir():
        raise ValueError(f"Dropbox directory is unsafe: {path}")
    return path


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
    if not contained_directory(expected_parent) or not contained_directory(target):
        raise ValueError(f"Refusing to remove unsafe or symlinked dropbox: {target}")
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
    """Create a per-invocation File-Drop directory with step-by-step link checks.

    Uses <isolated_root>/.agentnave-mail/<invocation_id> inside a managed isolated worktree,
    and <data_root>/mail-drop/<invocation_id> otherwise; never writes into an ordinary main tree.
    """
    if not SAFE_DROP_ID.fullmatch(invocation_id):
        raise ValueError(f"Invalid invocation_id for dropbox: {invocation_id!r}")
    if isolated_root is not None:
        root = isolated_root
        container_name = MAIL_DIR_NAME
    else:
        data_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        root = data_root
        container_name = DATA_DROP_DIR_NAME
    if not root.is_dir() or not contained_directory(root):
        raise ValueError(f"Unsafe dropbox root: {root}")
    parent = _safe_subdir(root, container_name)
    dropbox = _safe_subdir(parent, invocation_id)
    _safe_subdir(dropbox, "inbox")
    _safe_subdir(dropbox, "outbox")
    return dropbox, parent


def validate_dropbox_tree(dropbox: Path, managed_parent: Path) -> bool:
    """Return True only when every component of managed_parent/dropbox/{inbox,outbox} is link-free."""
    if not (
        managed_parent.is_dir()
        and contained_directory(managed_parent)
        and dropbox.is_dir()
        and contained_directory(dropbox)
        and is_same_or_subpath(dropbox, managed_parent)
    ):
        return False
    inbox = dropbox / "inbox"
    outbox = dropbox / "outbox"
    return (
        inbox.is_dir()
        and contained_directory(inbox)
        and outbox.is_dir()
        and contained_directory(outbox)
    )


def claim_dropbox_requests(
    dropbox: Path, managed_parent: Path, *, max_bytes: int
) -> list[tuple[str, bytes | None, str | None]]:
    """Safely claim and read pending regular-file requests from inbox/ (link-safe & bounded)."""
    if not validate_dropbox_tree(dropbox, managed_parent):
        return []
    inbox = dropbox / "inbox"
    claimed: list[tuple[str, bytes | None, str | None]] = []
    for req_path in sorted(inbox.glob("*.json")):
        req_id = req_path.stem
        if not SAFE_DROP_ID.fullmatch(req_id):
            continue
        if is_link(req_path):
            with suppress(OSError):
                req_path.unlink()
            continue
        open_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(req_path, open_flags)
        except OSError:
            continue
        raw: bytes | None = None
        err: str | None = None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                err = "not_regular_file"
            elif info.st_size > max_bytes:
                err = "too_large"
            else:
                chunk = os.read(fd, max_bytes + 1)
                if len(chunk) > max_bytes:
                    err = "too_large"
                else:
                    raw = chunk
        except OSError:
            err = "read_error"
        finally:
            os.close(fd)
            with suppress(OSError):
                req_path.unlink()
        claimed.append((req_id, raw, err))
    return claimed


def write_dropbox_response(dropbox: Path, managed_parent: Path, req_id: str, data: bytes) -> bool:
    """Atomically write a response into an existing link-free outbox/ without recreating it."""
    if not SAFE_DROP_ID.fullmatch(req_id):
        return False
    if not validate_dropbox_tree(dropbox, managed_parent):
        return False
    outbox = dropbox / "outbox"
    final = outbox / f"{req_id}.json"
    if is_link(final):
        return False
    tmp = outbox / f".{req_id}.{os.getpid()}.tmp"
    if is_link(tmp):
        return False
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        fd = os.open(tmp, flags, 0o600)
        try:
            view = memoryview(data)
            written = 0
            while written < len(view):
                written += os.write(fd, view[written:])
        finally:
            os.close(fd)
        if not validate_dropbox_tree(dropbox, managed_parent) or is_link(final):
            with suppress(OSError):
                tmp.unlink()
            return False
        tmp.replace(final)
        return True
    except OSError:
        with suppress(OSError):
            tmp.unlink()
        return False


def cleanup_invocation_dropbox(dropbox: Path, managed_parent: Path) -> bool:
    """Remove only this invocation's registered dropbox leaf and rmdir parent if empty."""
    try:
        safe_rmtree(dropbox, expected_parent=managed_parent)
    except (OSError, ValueError):
        return False
    if managed_parent.is_dir() and contained_directory(managed_parent):
        with suppress(OSError):
            managed_parent.rmdir()
    return True


def remove_worktree_mail_dir(worktree_root: Path) -> None:
    """Remove .agentnave-mail only if it is already empty (never wipes concurrent leases)."""
    mail_dir = worktree_root / MAIL_DIR_NAME
    if mail_dir.is_dir() and contained_directory(mail_dir):
        with suppress(OSError):
            mail_dir.rmdir()
