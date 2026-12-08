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
MAX_CLAIMS_PER_TICK = 16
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


def _ensure_posix_fd_writable(fd: int) -> None:
    fchmod = getattr(os, "fchmod", None)
    if fchmod is None:
        return
    with suppress(OSError):
        mode = os.fstat(fd).st_mode
        rw_exec = stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR
        if (mode & rw_exec) != rw_exec:
            fchmod(fd, mode | rw_exec)


def _rmtree_posix_fd(parent_fd: int, name: str, *, dir_flags: int) -> None:
    """Recursively remove one entry under parent_fd via O_DIRECTORY|O_NOFOLLOW dir_fd handles."""
    try:
        st = os.lstat(name, dir_fd=parent_fd)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode):
        _ensure_posix_fd_writable(parent_fd)
        with suppress(FileNotFoundError):
            os.unlink(name, dir_fd=parent_fd)
        return
    if not stat.S_ISDIR(st.st_mode):
        raise NotADirectoryError(f"Expected dropbox directory, found non-directory: {name}")
    try:
        child_fd = os.open(name, dir_flags, dir_fd=parent_fd)
    except FileNotFoundError:
        return
    except OSError:
        try:
            re_st = os.lstat(name, dir_fd=parent_fd)
        except FileNotFoundError:
            return
        if stat.S_ISLNK(re_st.st_mode):
            _ensure_posix_fd_writable(parent_fd)
            with suppress(FileNotFoundError):
                os.unlink(name, dir_fd=parent_fd)
            return
        raise
    try:
        _ensure_posix_fd_writable(child_fd)
        for entry in os.listdir(child_fd):
            try:
                entry_st = os.lstat(entry, dir_fd=child_fd)
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(entry_st.st_mode):
                _rmtree_posix_fd(child_fd, entry, dir_flags=dir_flags)
            else:
                with suppress(FileNotFoundError):
                    os.unlink(entry, dir_fd=child_fd)
    finally:
        os.close(child_fd)
    _ensure_posix_fd_writable(parent_fd)
    with suppress(FileNotFoundError):
        os.rmdir(name, dir_fd=parent_fd)


def safe_rmtree(target: Path, *, expected_parent: Path) -> None:
    """Remove a managed dropbox directory safely without following symlinks or junctions."""
    # Validate managed parent BEFORE unlinking or removing anything (V2).
    if not contained_directory(expected_parent) or not expected_parent.is_dir():
        raise ValueError(f"Refusing to remove dropbox under unsafe parent: {expected_parent}")
    if target.parent.resolve() != expected_parent.resolve():
        raise ValueError(f"Refusing to remove dropbox outside managed parent: {target}")
    if os.name != "nt":
        if not target.name or target.name in (".", ".."):
            raise ValueError(f"Refusing to remove unsafe dropbox leaf: {target}")
        dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        parent_fd = os.open(expected_parent, dir_flags)
        try:
            _rmtree_posix_fd(parent_fd, target.name, dir_flags=dir_flags)
        finally:
            os.close(parent_fd)
        return
    if not target.exists() and not is_link(target):
        return
    if is_link(target):
        target.unlink(missing_ok=True)
        return
    if not contained_directory(target) or not is_same_or_subpath(target, expected_parent):
        raise ValueError(f"Refusing to remove unsafe or symlinked dropbox: {target}")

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


def _open_posix_subdir_fd(dropbox: Path, managed_parent: Path, leaf: str) -> int | None:
    """Open managed_parent/<invocation_id>/<leaf> via O_DIRECTORY|O_NOFOLLOW dir_fd chain (V2)."""
    if not contained_directory(managed_parent) or dropbox.parent != managed_parent:
        return None
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    parent_fd = -1
    drop_fd = -1
    try:
        parent_fd = os.open(managed_parent, dir_flags)
        drop_fd = os.open(dropbox.name, dir_flags, dir_fd=parent_fd)
        return os.open(leaf, dir_flags, dir_fd=drop_fd)
    except OSError:
        return None
    finally:
        if drop_fd >= 0:
            os.close(drop_fd)
        if parent_fd >= 0:
            os.close(parent_fd)


def _claim_posix(
    dropbox: Path, managed_parent: Path, *, max_bytes: int, max_claims: int
) -> list[tuple[str, bytes | None, str | None]]:
    inbox_fd = _open_posix_subdir_fd(dropbox, managed_parent, "inbox")
    if inbox_fd is None:
        return []
    claimed: list[tuple[str, bytes | None, str | None]] = []
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        names = sorted(name for name in os.listdir(inbox_fd) if name.endswith(".json"))
        for name in names:
            if len(claimed) >= max_claims:
                break
            req_id = name[:-5]
            if not SAFE_DROP_ID.fullmatch(req_id):
                continue
            try:
                st = os.lstat(name, dir_fd=inbox_fd)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                with suppress(OSError):
                    os.unlink(name, dir_fd=inbox_fd)
                continue
            if not stat.S_ISREG(st.st_mode):
                # Skip FIFOs/sockets/directories without blocking or deleting them (V4).
                continue
            try:
                fd = os.open(name, open_flags, dir_fd=inbox_fd)
            except OSError:
                continue
            raw: bytes | None = None
            err: str | None = None
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    continue
                if info.st_size > max_bytes:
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
                    os.unlink(name, dir_fd=inbox_fd)
            claimed.append((req_id, raw, err))
    finally:
        os.close(inbox_fd)
    return claimed


def claim_dropbox_requests(
    dropbox: Path,
    managed_parent: Path,
    *,
    max_bytes: int,
    max_claims: int = MAX_CLAIMS_PER_TICK,
) -> list[tuple[str, bytes | None, str | None]]:
    """Safely claim and read pending regular-file requests from inbox/ (link-safe & bounded)."""
    if os.name != "nt":
        return _claim_posix(dropbox, managed_parent, max_bytes=max_bytes, max_claims=max_claims)
    if not validate_dropbox_tree(dropbox, managed_parent):
        return []
    inbox = dropbox / "inbox"
    claimed: list[tuple[str, bytes | None, str | None]] = []
    for req_path in sorted(inbox.glob("*.json")):
        if len(claimed) >= max_claims:
            break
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
                continue
            if info.st_size > max_bytes:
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


def _write_posix_response(dropbox: Path, managed_parent: Path, req_id: str, data: bytes) -> bool:
    outbox_fd = _open_posix_subdir_fd(dropbox, managed_parent, "outbox")
    if outbox_fd is None:
        return False
    final_name = f"{req_id}.json"
    tmp_name = f".{req_id}.{os.getpid()}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        try:
            st = os.lstat(final_name, dir_fd=outbox_fd)
            if stat.S_ISLNK(st.st_mode):
                return False
        except FileNotFoundError:
            pass
        fd = os.open(tmp_name, flags, 0o600, dir_fd=outbox_fd)
        try:
            view = memoryview(data)
            written = 0
            while written < len(view):
                written += os.write(fd, view[written:])
        finally:
            os.close(fd)
        os.replace(tmp_name, final_name, src_dir_fd=outbox_fd, dst_dir_fd=outbox_fd)
        return True
    except OSError:
        with suppress(OSError):
            os.unlink(tmp_name, dir_fd=outbox_fd)
        return False
    finally:
        os.close(outbox_fd)


def write_dropbox_response(dropbox: Path, managed_parent: Path, req_id: str, data: bytes) -> bool:
    """Atomically write a response into an existing link-free outbox/ without recreating it."""
    if not SAFE_DROP_ID.fullmatch(req_id):
        return False
    if os.name != "nt":
        return _write_posix_response(dropbox, managed_parent, req_id, data)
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


def _clear_posix_leaf(dropbox: Path, managed_parent: Path, leaf: str) -> bool:
    leaf_fd = _open_posix_subdir_fd(dropbox, managed_parent, leaf)
    if leaf_fd is None:
        return False
    try:
        try:
            names = os.listdir(leaf_fd)
        except OSError:
            return False
        for name in names:
            try:
                st = os.lstat(name, dir_fd=leaf_fd)
            except FileNotFoundError:
                continue
            except OSError:
                return False
            if stat.S_ISLNK(st.st_mode) or stat.S_ISREG(st.st_mode):
                try:
                    os.unlink(name, dir_fd=leaf_fd)
                except FileNotFoundError:
                    continue
                except OSError:
                    return False
            else:
                return False
        return True
    finally:
        os.close(leaf_fd)


def clear_dropbox_contents(dropbox: Path, managed_parent: Path) -> bool:
    """Empty inbox/ and outbox/ of an idle channel, keeping the directories for its next turn.

    Returns True only when both directories are verified link-free and completely emptied.
    POSIX traverses exclusively through O_DIRECTORY|O_NOFOLLOW dir_fd handles so an intermediate
    symlink swap can never escape the managed dropbox tree."""
    if os.name != "nt":
        return _clear_posix_leaf(dropbox, managed_parent, "inbox") and _clear_posix_leaf(
            dropbox, managed_parent, "outbox"
        )
    if not validate_dropbox_tree(dropbox, managed_parent):
        return False
    for leaf in ("inbox", "outbox"):
        folder = dropbox / leaf
        if is_link(folder) or not contained_directory(folder):
            return False
        try:
            names = os.listdir(folder)
        except OSError:
            return False
        for name in names:
            item = folder / name
            try:
                mode = item.lstat().st_mode
            except FileNotFoundError:
                continue
            except OSError:
                return False
            if stat.S_ISLNK(mode) or stat.S_ISREG(mode) or is_link(item):
                try:
                    item.unlink()
                except FileNotFoundError:
                    continue
                except OSError:
                    return False
            else:
                return False
    return True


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
