r"""Safe local image reading within the caller-declared workspace (ADR-0149 §5).

The workspace (`cwd`) is declared by the caller; the service is not a sandbox and enforces
guardrails via filesystem identity `(st_dev, st_ino)` plus pre-stat Windows syntax checks:
- Before any stat/realpath, reject Windows UNC/device namespaces (`\\?\`, `\\.\`, `\??\`,
  `/\srv\share`, `\/srv/share`), NTFS ADS, reserved device names (incl. COM¹–COM³/LPT¹–LPT³),
  trailing dot/space components, and syntactic filesystem/drive roots.
- Resolve broad-workspace roots (filesystem root, macOS data volume root, home dir and all its
  ancestors) and denied roots (active data_dir, default ~/.agentnave, credential dirs, and
  accounts.json registered dirs) to `(st_dev, st_ino)` identities.
- Walk ancestor `(st_dev, st_ino)` chains for both raw and realpath forms: reject any hit on a
  denied identity, reject cwd matching any broad identity, and require the workspace identity to
  appear in the image's strict ancestor chain.
- Fail closed (ScorePathError without echoing data_dir realpath) if data_dir or accounts.json is
  unreadable or malformed.
- Re-verify right before opening, opening the exact checked path with O_NOFOLLOW | O_NONBLOCK
  (POSIX), verifying S_ISREG + bounded read + full PNG/JPEG/GIF/WebP magic signatures.
- Echo only the caller-supplied path in errors, never resolved realpaths or symlink targets.
"""

from __future__ import annotations

import errno
import json
import ntpath
import os
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from agentnave.decision_model import ImageInput

type FileIdentity = tuple[int, int]  # (st_dev, st_ino)
type StatFn = Callable[[str], os.stat_result]

_HEADER_BYTES = 32
_CHUNK_BYTES = 64 * 1024

_WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "CONIN$",
        "CONOUT$",
        *(f"COM{i}" for i in range(10)),
        *(f"LPT{i}" for i in range(10)),
        "COM\u00b9",
        "COM\u00b2",
        "COM\u00b3",
        "LPT\u00b9",
        "LPT\u00b2",
        "LPT\u00b3",
    }
)

_DENIED_HOME_DIRS: tuple[tuple[str, ...], ...] = (
    (".agentnave",),
    (".agentnave-accounts",),
    (".agentnave-bots",),
    (".ssh",),
    (".gnupg",),
    (".aws",),
    (".azure",),
    (".kube",),
    (".docker",),
    (".codex",),
    (".claude",),
    (".gemini",),
    ("Library", "Keychains"),
    (".config", "gh"),
    (".config", "gcloud"),
)

_DENIED_FILENAMES = frozenset(
    {
        "decision-keys.json",
        ".env",
        ".netrc",
        "_netrc",
        ".npmrc",
        ".pypirc",
        ".git-credentials",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "authorized_keys",
        "known_hosts",
    }
)
_DENIED_EXTENSIONS = frozenset(
    {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".ppk"}
)

_JPEG_MARKERS = frozenset(
    {
        0xC0,
        0xC1,
        0xC2,
        0xC4,
        0xDB,
        *range(0xE0, 0xF0),
        0xFE,
    }
)


class ScorePathError(ValueError):
    """A caller-supplied file path violates the score file boundary or cannot be read safely."""


@dataclass(frozen=True)
class CheckedImagePath:
    """Verified local image handle; re-verified from caller_path + workspace_dir before read."""

    caller_path: str
    workspace_dir: str
    checked_path: str
    mime_type: str
    size: int
    data_dir: Path
    home_dir: Path | None = None
    is_windows: bool | None = None


def check_windows_path_syntax(raw_path: str) -> str | None:
    """Pure check for Windows UNC/device namespaces, ADS, reserved names, and trailing dots/spaces.

    Normalizes '/' to '\\' and uses ntpath.splitdrive so mixed-slash UNC and device prefixes
    (`/\\srv\\share`, `\\/srv/share`, `\\??\\...`) are rejected before any stat/realpath.
    """
    if not raw_path:
        return "empty path"
    win = raw_path.replace("/", "\\")
    drive, rest = ntpath.splitdrive(win)
    if win.startswith(("\\\\", "\\??\\")) or drive.startswith("\\\\"):
        return "Windows UNC and device paths are not allowed"
    if drive and rest and not rest.startswith("\\"):
        return "drive-relative paths and NTFS alternate data streams are not allowed"
    parts = [part for part in rest.split("\\") if part]
    for part in parts:
        if ":" in part:
            return "NTFS alternate data streams are not allowed"
        if part in (".", ".."):
            continue
        if part.endswith((".", " ")):
            return "path components ending in a dot or space are not allowed on Windows"
        stem = part.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED or part.upper() in _WINDOWS_RESERVED:
            return "Windows reserved device names are not allowed"
    return None


def _check_path_syntax(raw_path: str, *, is_windows: bool, label: str) -> None:
    if not raw_path or any(ord(ch) < 0x20 or ch == "\x00" for ch in raw_path):
        raise ScorePathError(f"Invalid {label}.")
    if is_windows:
        if reason := check_windows_path_syntax(raw_path):
            raise ScorePathError(f"Rejected {label}: {reason}.")
        return
    normalized_slashes = raw_path.replace("/", "\\")
    if normalized_slashes.startswith(("\\\\", "\\??\\")):
        raise ScorePathError(f"Rejected {label}: UNC and device paths are not allowed.")


def _check_workspace_root_syntax(cwd: str, *, is_windows: bool) -> None:
    """Reject syntactic filesystem or drive roots before calling stat/realpath."""
    if is_windows:
        win = cwd.replace("/", "\\")
        drive, rest = ntpath.splitdrive(win)
        if drive and rest.strip("\\") == "":
            raise ScorePathError("cwd is too broad: drive root is not allowed.")
    normalized = os.path.normpath(cwd)
    if normalized in ("/", "\\") or os.path.dirname(normalized) == normalized:
        raise ScorePathError("cwd is too broad: filesystem root is not allowed.")


def _is_denied_filename(path_str: str) -> bool:
    name = os.path.basename(path_str).lower()
    if not name:
        return False
    if name in _DENIED_FILENAMES or name.startswith(".env."):
        return True
    _, ext = os.path.splitext(name)
    return ext in _DENIED_EXTENSIONS


def _identity_of(
    path: str | Path,
    *,
    stat_fn: StatFn = os.stat,
    fail_on_os_error: str | None = None,
) -> FileIdentity | None:
    """Return `(st_dev, st_ino)` for path, None if missing, or raise ScorePathError on error."""
    try:
        st = stat_fn(str(path))
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        if fail_on_os_error is not None:
            raise ScorePathError(fail_on_os_error) from None
        return None
    if st.st_ino == 0:
        return None
    return (st.st_dev, st.st_ino)


def _walk_ancestor_identities(
    path: str | Path,
    *,
    stat_fn: StatFn = os.stat,
    fail_on_os_error: str | None = None,
) -> list[FileIdentity]:
    """Walk from path up to filesystem root collecting `(st_dev, st_ino)` of existing levels."""
    identities: list[FileIdentity] = []
    cur = os.path.abspath(str(path))
    while True:
        ident = _identity_of(cur, stat_fn=stat_fn, fail_on_os_error=fail_on_os_error)
        if ident is not None and ident not in identities:
            identities.append(ident)
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return identities


def _registered_account_dirs(data_dir: Path, home_dir: Path) -> list[Path]:
    """Read registered external account dirs from accounts.json; fail closed on bad/unreadable data."""
    found: list[Path] = []
    seen_bases: set[str] = set()
    for base in (data_dir, home_dir / ".agentnave"):
        base_key = os.path.abspath(str(base))
        if base_key in seen_bases:
            continue
        seen_bases.add(base_key)
        accounts_path = base / "accounts.json"
        try:
            info = os.lstat(accounts_path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            raise ScorePathError(
                "Unable to verify registered account directories; refusing local image access."
            ) from None
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise ScorePathError("Invalid accounts.json; refusing local image access.")
        try:
            raw: object = json.loads(accounts_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            raise ScorePathError(
                "Invalid or unreadable accounts.json; refusing local image access."
            ) from None
        if (
            not isinstance(raw, dict)
            or cast(dict[str, object], raw).get("version") != 1
            or type(cast(dict[str, object], raw).get("version")) is not int
            or not isinstance(cast(dict[str, object], raw).get("accounts"), list)
        ):
            raise ScorePathError("Invalid accounts.json; refusing local image access.")
        for entry in cast(list[object], cast(dict[str, object], raw)["accounts"]):
            if not isinstance(entry, dict):
                raise ScorePathError("Invalid accounts.json; refusing local image access.")
            dir_val = cast(dict[str, object], entry).get("dir")
            if not isinstance(dir_val, str) or not dir_val.strip():
                raise ScorePathError("Invalid accounts.json; refusing local image access.")
            found.append(Path(dir_val.strip()))
    return found


def _broad_workspace_identities(home_dir: Path, *, stat_fn: StatFn = os.stat) -> set[FileIdentity]:
    """Identities of filesystem roots, macOS data volume root, home_dir, and all its ancestors."""
    broad: set[FileIdentity] = set()
    for variant in (os.path.abspath(str(home_dir)), os.path.realpath(str(home_dir))):
        broad.update(_walk_ancestor_identities(variant, stat_fn=stat_fn))
    if root_id := _identity_of(os.path.abspath(os.sep), stat_fn=stat_fn):
        broad.add(root_id)
    if sys.platform == "darwin":
        if data_vol_id := _identity_of("/System/Volumes/Data", stat_fn=stat_fn):
            broad.add(data_vol_id)
    return broad


def _denied_identities(
    data_dir: Path, home_dir: Path, *, stat_fn: StatFn = os.stat
) -> set[FileIdentity]:
    """Identities of data_dir, default ~/.agentnave, credential dirs, and registered accounts."""
    denied: set[FileIdentity] = set()
    # Active data_dir: fail closed if unreadable (e.g. PermissionError), skip if not created yet.
    if data_id := _identity_of(
        data_dir,
        stat_fn=stat_fn,
        fail_on_os_error="Unable to verify AgentNave data directory; refusing local image access.",
    ):
        denied.add(data_id)
    for parts in _DENIED_HOME_DIRS:
        if ident := _identity_of(home_dir.joinpath(*parts), stat_fn=stat_fn):
            denied.add(ident)
    for account_dir in _registered_account_dirs(data_dir, home_dir):
        if ident := _identity_of(
            account_dir,
            stat_fn=stat_fn,
            fail_on_os_error=(
                "Unable to verify registered account directory; refusing local image access."
            ),
        ):
            denied.add(ident)
    return denied


def _has_denied_component(path_str: str) -> bool:
    cur = os.path.abspath(path_str)
    while True:
        if _is_denied_filename(cur):
            return True
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return False


def detect_image_mime(header: bytes) -> str | None:
    """Detect PNG, JPEG, GIF, or WebP from full magic-byte signatures; None otherwise."""
    if len(header) >= 24 and header[:8] == b"\x89PNG\r\n\x1a\n" and header[12:16] == b"IHDR":
        return "image/png"
    if len(header) >= 4 and header[:3] == b"\xff\xd8\xff" and header[3] in _JPEG_MARKERS:
        return "image/jpeg"
    if len(header) >= 14 and header[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if (
        len(header) >= 16
        and header[:4] == b"RIFF"
        and header[8:12] == b"WEBP"
        and header[12:16] in (b"VP8 ", b"VP8L", b"VP8X")
    ):
        return "image/webp"
    return None


def _open_nofollow_readonly(checked_path: str, caller_path: str) -> int:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        return os.open(checked_path, flags)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            raise ScorePathError(f"Image file not found: {caller_path!r}.") from None
        if exc.errno == errno.ELOOP:
            raise ScorePathError(
                f"Image path changed to a symlink before opening: {caller_path!r}."
            ) from None
        if exc.errno == errno.EISDIR:
            raise ScorePathError(
                f"Image path is a directory, not a file: {caller_path!r}."
            ) from None
        raise ScorePathError(f"Image file cannot be opened: {caller_path!r}.") from None


def _read_fd_bounded(fd: int, limit: int) -> bytes:
    chunks: list[bytes] = []
    remaining = limit
    while remaining > 0:
        chunk = os.read(fd, min(_CHUNK_BYTES, remaining))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _format_size_mb(size_bytes: int) -> str:
    mb = size_bytes / (1024 * 1024)
    return f"{mb:.0f} MiB" if mb.is_integer() else f"{mb:.1f} MiB"


def _validate_workspace_identity(
    cwd: str,
    *,
    data_dir: Path | None = None,
    home_dir: Path | None = None,
    is_windows: bool | None = None,
    stat_fn: StatFn = os.stat,
) -> tuple[str, FileIdentity, set[FileIdentity]]:
    """Validate cwd by syntax + `(st_dev, st_ino)` broad/denylist checks; return (realpath, id, denied)."""
    windows = os.name == "nt" if is_windows is None else is_windows
    _check_path_syntax(cwd, is_windows=windows, label="cwd")
    _check_workspace_root_syntax(cwd, is_windows=windows)
    if not os.path.isabs(cwd):
        raise ScorePathError("cwd must be an absolute existing directory.")
    try:
        info = stat_fn(cwd)
    except OSError:
        raise ScorePathError("cwd must be an absolute existing directory.") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_ino == 0:
        raise ScorePathError("cwd must be an absolute existing directory.")

    resolved_home = Path.home() if home_dir is None else home_dir
    broad_ids = _broad_workspace_identities(resolved_home, stat_fn=stat_fn)
    denied_ids = (
        _denied_identities(data_dir, resolved_home, stat_fn=stat_fn)
        if data_dir is not None
        else set[FileIdentity]()
    )
    raw_abs = os.path.abspath(cwd)
    resolved = os.path.realpath(raw_abs)
    cwd_id: FileIdentity = (info.st_dev, info.st_ino)
    resolved_id = _identity_of(resolved, stat_fn=stat_fn)
    if cwd_id in broad_ids or (resolved_id is not None and resolved_id in broad_ids):
        raise ScorePathError(
            "cwd is too broad: filesystem root, home directory, and its ancestors are not allowed."
        )
    for candidate in (raw_abs, resolved):
        if _has_denied_component(candidate):
            raise ScorePathError("Access denied for cwd.")
        chain = _walk_ancestor_identities(
            candidate, stat_fn=stat_fn, fail_on_os_error="Access denied for cwd."
        )
        if any(ident in denied_ids for ident in chain):
            raise ScorePathError("Access denied for cwd.")
    return resolved, cwd_id if resolved_id is None else resolved_id, denied_ids


def validate_workspace_dir(
    cwd: str,
    *,
    data_dir: Path | None = None,
    home_dir: Path | None = None,
    is_windows: bool | None = None,
    stat_fn: StatFn = os.stat,
) -> str:
    """Validate syntax, broadness, denylist, and existence of cwd before returning realpath."""
    resolved, _cwd_id, _denied = _validate_workspace_identity(
        cwd, data_dir=data_dir, home_dir=home_dir, is_windows=is_windows, stat_fn=stat_fn
    )
    return resolved


def _resolve_verified_path(
    caller_path: str,
    workspace_dir: str,
    *,
    data_dir: Path,
    home_dir: Path | None,
    is_windows: bool | None,
    stat_fn: StatFn = os.stat,
) -> str:
    windows = os.name == "nt" if is_windows is None else is_windows
    _check_path_syntax(caller_path, is_windows=windows, label=f"image path {caller_path!r}")
    _allowed_real, workspace_id, denied_ids = _validate_workspace_identity(
        workspace_dir, data_dir=data_dir, home_dir=home_dir, is_windows=windows, stat_fn=stat_fn
    )
    raw_abs = (
        os.path.abspath(caller_path)
        if os.path.isabs(caller_path)
        else os.path.abspath(os.path.join(os.path.abspath(workspace_dir), caller_path))
    )
    checked_path = os.path.realpath(raw_abs)

    if _has_denied_component(raw_abs) or _has_denied_component(checked_path):
        raise ScorePathError(f"Access denied for image path: {caller_path!r}.")
    deny_msg = f"Access denied for image path: {caller_path!r}."
    raw_chain = _walk_ancestor_identities(raw_abs, stat_fn=stat_fn, fail_on_os_error=deny_msg)
    if any(ident in denied_ids for ident in raw_chain):
        raise ScorePathError(deny_msg)
    checked_chain = _walk_ancestor_identities(
        checked_path, stat_fn=stat_fn, fail_on_os_error=deny_msg
    )
    if any(ident in denied_ids for ident in checked_chain):
        raise ScorePathError(deny_msg)

    target_id = _identity_of(checked_path, stat_fn=stat_fn, fail_on_os_error=deny_msg)
    parent_chain = _walk_ancestor_identities(
        os.path.dirname(checked_path), stat_fn=stat_fn, fail_on_os_error=deny_msg
    )
    if target_id == workspace_id or workspace_id not in parent_chain:
        raise ScorePathError(f"Image path is outside the allowed workspace: {caller_path!r}.")
    return checked_path


def check_image_path(
    caller_path: str,
    workspace_dir: str,
    *,
    data_dir: Path,
    max_bytes: int,
    allowed_mimes: frozenset[str],
    source_name: str,
    home_dir: Path | None = None,
    is_windows: bool | None = None,
    stat_fn: StatFn = os.stat,
) -> CheckedImagePath:
    """Verify caller_path is a readable, allowed local image inside workspace_dir.

    Error messages echo only caller_path, never resolved realpaths or symlink targets.
    """
    checked_path = _resolve_verified_path(
        caller_path,
        workspace_dir,
        data_dir=data_dir,
        home_dir=home_dir,
        is_windows=is_windows,
        stat_fn=stat_fn,
    )
    fd = _open_nofollow_readonly(checked_path, caller_path)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ScorePathError(f"Image path is not a regular file: {caller_path!r}.")
        if st.st_size <= 0:
            raise ScorePathError(f"Image file is empty: {caller_path!r}.")
        if st.st_size > max_bytes:
            raise ScorePathError(
                f"Image file {caller_path!r} exceeds the {_format_size_mb(max_bytes)} limit "
                f"for source {source_name!r}."
            )
        header = _read_fd_bounded(fd, _HEADER_BYTES)
    finally:
        os.close(fd)
    mime = detect_image_mime(header)
    if mime is None:
        raise ScorePathError(f"Unsupported or unreadable image format: {caller_path!r}.")
    if mime not in allowed_mimes:
        supported = ", ".join(sorted(allowed_mimes))
        raise ScorePathError(
            f"Image {caller_path!r} ({mime}) is not supported by source {source_name!r} "
            f"(supported: {supported})."
        )
    return CheckedImagePath(
        caller_path=caller_path,
        workspace_dir=workspace_dir,
        checked_path=checked_path,
        mime_type=mime,
        size=st.st_size,
        data_dir=data_dir,
        home_dir=home_dir,
        is_windows=is_windows,
    )


def read_checked_image(
    checked: CheckedImagePath,
    *,
    max_bytes: int,
    allowed_mimes: frozenset[str],
    source_name: str,
) -> ImageInput:
    """Re-verify containment + denylist by file identity, then open exact checked path with O_NOFOLLOW."""
    checked_path = _resolve_verified_path(
        checked.caller_path,
        checked.workspace_dir,
        data_dir=checked.data_dir,
        home_dir=checked.home_dir,
        is_windows=checked.is_windows,
    )
    fd = _open_nofollow_readonly(checked_path, checked.caller_path)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ScorePathError(f"Image path is not a regular file: {checked.caller_path!r}.")
        if st.st_size <= 0:
            raise ScorePathError(f"Image file is empty: {checked.caller_path!r}.")
        if st.st_size > max_bytes:
            raise ScorePathError(
                f"Image file {checked.caller_path!r} exceeds the {_format_size_mb(max_bytes)} "
                f"limit for source {source_name!r}."
            )
        data = _read_fd_bounded(fd, max_bytes + 1)
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        raise ScorePathError(
            f"Image file {checked.caller_path!r} exceeds the {_format_size_mb(max_bytes)} "
            f"limit for source {source_name!r}."
        )
    mime = detect_image_mime(data[:_HEADER_BYTES])
    if mime is None or mime not in allowed_mimes:
        raise ScorePathError(
            f"Image {checked.caller_path!r} is not a supported image for source {source_name!r}."
        )
    return ImageInput(data=data, mime_type=mime)
