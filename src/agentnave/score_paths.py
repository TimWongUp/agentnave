"""Safe local image reading within the caller-declared workspace (ADR-0149 §5).

The workspace (`cwd`) is declared by the caller; the service is not a sandbox and enforces
guardrails against overly broad directories, symlink escape, credential/data-root denylists,
special files (FIFOs/devices), and oversized or non-image inputs:
- Reject overly broad workspaces (filesystem root, home dir, any ancestor of home, drive/UNC root).
- On Windows, reject UNC/device prefixes, NTFS ADS, reserved names (incl. COM¹–COM³/LPT¹–LPT³),
  and trailing dot/space components syntactically before any stat/realpath.
- Fold case on both sides for containment and denylist checks on macOS and Windows; keep Linux
  case-sensitive.
- Re-run full containment + denylist resolution right before opening, opening the exact checked
  path string with O_NOFOLLOW | O_NONBLOCK (POSIX) and verifying S_ISREG + bounded read.
- Accept only PNG, JPEG, GIF, and WebP by full magic-byte signatures.
- Echo only the caller-supplied path in errors, never resolved realpaths or symlink targets.
"""

from __future__ import annotations

import errno
import json
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import cast

from agentnave.decision_model import ImageInput

_HEADER_BYTES = 32
_CHUNK_BYTES = 64 * 1024

_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:$")
_WINDOWS_DRIVE_ROOT = re.compile(r"^[A-Za-z]:[\\/]*$")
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
    case_insensitive: bool | None = None


def _default_case_insensitive() -> bool:
    return sys.platform in ("darwin", "win32")


def _fold_path(path_str: str, *, case_insensitive: bool) -> str:
    normalized = os.path.normpath(path_str)
    if case_insensitive:
        return os.path.normcase(normalized).casefold()
    return normalized


def check_windows_path_syntax(raw_path: str) -> str | None:
    """Pure check for Windows UNC/device paths, ADS, reserved names, and trailing dots/spaces.

    Returns a short reason when rejected, or None when clean. Callable on any OS for testing.
    """
    if not raw_path:
        return "empty path"
    if raw_path.startswith(("\\\\", "//")):
        return "Windows UNC and device paths are not allowed"
    parts = [part for part in re.split(r"[\\/]+", raw_path) if part]
    for index, part in enumerate(parts):
        if index == 0 and _WINDOWS_DRIVE.fullmatch(part):
            continue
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


def is_path_within_dir(
    candidate: str, allowed_dir: str, *, case_insensitive: bool | None = None
) -> bool:
    """True iff candidate equals allowed_dir or lies strictly inside it (dir + sep prefix)."""
    ci = _default_case_insensitive() if case_insensitive is None else case_insensitive
    root = _fold_path(allowed_dir, case_insensitive=ci)
    target = _fold_path(candidate, case_insensitive=ci)
    if target == root:
        return True
    prefix = root if root.endswith(os.sep) else root + os.sep
    return target.startswith(prefix)


def _is_denied_filename(path_str: str) -> bool:
    name = os.path.basename(path_str).lower()
    if not name:
        return False
    if name in _DENIED_FILENAMES or name.startswith(".env."):
        return True
    _, ext = os.path.splitext(name)
    return ext in _DENIED_EXTENSIONS


def _registered_account_dirs(data_dir: Path, home_dir: Path) -> list[Path]:
    """Read registered external account dirs from accounts.json (both active and default roots)."""
    found: list[Path] = []
    seen_files: set[str] = set()
    for base in (data_dir, home_dir / ".agentnave"):
        accounts_path = base / "accounts.json"
        key = str(accounts_path)
        if key in seen_files or not accounts_path.is_file() or accounts_path.is_symlink():
            continue
        seen_files.add(key)
        try:
            raw: object = json.loads(accounts_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(raw, dict):
            continue
        entries = cast(dict[str, object], raw).get("accounts")
        if not isinstance(entries, list):
            continue
        for entry in cast(list[object], entries):
            if isinstance(entry, dict):
                dir_val = cast(dict[str, object], entry).get("dir")
                if isinstance(dir_val, str) and dir_val.strip():
                    found.append(Path(dir_val.strip()))
    return found


def _denied_roots(data_dir: Path, home_dir: Path, *, case_insensitive: bool) -> list[str]:
    candidates: list[Path] = [data_dir]
    for parts in _DENIED_HOME_DIRS:
        candidates.append(home_dir.joinpath(*parts))
    candidates.extend(_registered_account_dirs(data_dir, home_dir))
    roots: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        for variant in (os.path.abspath(str(item)), os.path.realpath(str(item))):
            key = _fold_path(variant, case_insensitive=case_insensitive)
            if key not in seen:
                seen.add(key)
                roots.append(variant)
    return roots


def is_denied_path(
    path_str: str,
    *,
    data_dir: Path,
    home_dir: Path | None = None,
    case_insensitive: bool | None = None,
) -> bool:
    """True when path_str hits data_root, default ~/.agentnave, credential dirs, accounts, or keys."""
    if _is_denied_filename(path_str):
        return True
    ci = _default_case_insensitive() if case_insensitive is None else case_insensitive
    resolved_home = Path.home() if home_dir is None else home_dir
    for root in _denied_roots(data_dir, resolved_home, case_insensitive=ci):
        if is_path_within_dir(path_str, root, case_insensitive=ci):
            return True
    return False


def check_workspace_too_broad(
    workspace_path: str,
    *,
    home_dir: Path | None = None,
    is_windows: bool | None = None,
    case_insensitive: bool | None = None,
) -> str | None:
    """Reject filesystem root, Windows drive/UNC roots, home dir, and any ancestor of home."""
    windows = os.name == "nt" if is_windows is None else is_windows
    ci = _default_case_insensitive() if case_insensitive is None else case_insensitive
    if workspace_path.startswith(("\\\\", "//")):
        return "cwd must not be a UNC or device path"
    if windows:
        if _WINDOWS_DRIVE_ROOT.fullmatch(workspace_path.strip()):
            return "cwd is too broad: drive root is not allowed"
        win_path = PureWindowsPath(workspace_path)
        if win_path.drive and len(win_path.parts) <= 1:
            return "cwd is too broad: drive root is not allowed"
    normalized = os.path.normpath(workspace_path)
    if normalized in ("/", "\\") or os.path.dirname(normalized) == normalized:
        return "cwd is too broad: filesystem root is not allowed"
    resolved_home = Path.home() if home_dir is None else home_dir
    for home_variant in (os.path.abspath(str(resolved_home)), os.path.realpath(str(resolved_home))):
        if is_path_within_dir(home_variant, normalized, case_insensitive=ci):
            return "cwd is too broad: home directory and its parent directories are not allowed"
    return None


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


def validate_workspace_dir(
    cwd: str,
    *,
    data_dir: Path | None = None,
    home_dir: Path | None = None,
    is_windows: bool | None = None,
    case_insensitive: bool | None = None,
) -> str:
    """Validate syntax, broadness, denylist, and existence of cwd before returning realpath."""
    if not cwd or any(ord(ch) < 0x20 or ch == "\x00" for ch in cwd):
        raise ScorePathError("cwd must be an absolute existing directory.")
    windows = os.name == "nt" if is_windows is None else is_windows
    ci = _default_case_insensitive() if case_insensitive is None else case_insensitive
    # Syntax checks run BEFORE any stat/realpath to prevent UNC/device probing.
    if windows:
        reason = check_windows_path_syntax(cwd)
        if reason is not None:
            raise ScorePathError(f"Rejected cwd: {reason}.")
    elif cwd.startswith(("\\\\", "//")):
        raise ScorePathError("Rejected cwd: UNC and device paths are not allowed.")
    if not os.path.isabs(cwd):
        raise ScorePathError("cwd must be an absolute existing directory.")
    raw_abs = os.path.abspath(cwd)
    if broad := check_workspace_too_broad(
        raw_abs, home_dir=home_dir, is_windows=windows, case_insensitive=ci
    ):
        raise ScorePathError(f"{broad}.")
    if data_dir is not None and is_denied_path(
        raw_abs, data_dir=data_dir, home_dir=home_dir, case_insensitive=ci
    ):
        raise ScorePathError("Access denied for cwd.")
    try:
        info = os.stat(cwd)
    except OSError:
        raise ScorePathError("cwd must be an absolute existing directory.") from None
    if not stat.S_ISDIR(info.st_mode):
        raise ScorePathError("cwd must be an absolute existing directory.")
    resolved = os.path.realpath(raw_abs)
    if broad := check_workspace_too_broad(
        resolved, home_dir=home_dir, is_windows=windows, case_insensitive=ci
    ):
        raise ScorePathError(f"{broad}.")
    if data_dir is not None and is_denied_path(
        resolved, data_dir=data_dir, home_dir=home_dir, case_insensitive=ci
    ):
        raise ScorePathError("Access denied for cwd.")
    return resolved


def _resolve_verified_path(
    caller_path: str,
    workspace_dir: str,
    *,
    data_dir: Path,
    home_dir: Path | None,
    is_windows: bool | None,
    case_insensitive: bool | None,
) -> str:
    if not caller_path or any(ord(ch) < 0x20 or ch == "\x00" for ch in caller_path):
        raise ScorePathError(f"Invalid image path: {caller_path!r}.")
    windows = os.name == "nt" if is_windows is None else is_windows
    ci = _default_case_insensitive() if case_insensitive is None else case_insensitive
    # Syntax checks run BEFORE any stat/realpath.
    if windows:
        reason = check_windows_path_syntax(caller_path)
        if reason is not None:
            raise ScorePathError(f"Rejected image path {caller_path!r}: {reason}.")
    elif caller_path.startswith(("\\\\", "//")):
        raise ScorePathError(
            f"Rejected image path {caller_path!r}: UNC and device paths are not allowed."
        )
    allowed_real = validate_workspace_dir(
        workspace_dir,
        data_dir=data_dir,
        home_dir=home_dir,
        is_windows=windows,
        case_insensitive=ci,
    )
    raw_abs = (
        os.path.abspath(caller_path)
        if os.path.isabs(caller_path)
        else os.path.abspath(os.path.join(os.path.abspath(workspace_dir), caller_path))
    )
    if is_denied_path(raw_abs, data_dir=data_dir, home_dir=home_dir, case_insensitive=ci):
        raise ScorePathError(f"Access denied for image path: {caller_path!r}.")
    checked_path = os.path.realpath(raw_abs)
    if is_denied_path(checked_path, data_dir=data_dir, home_dir=home_dir, case_insensitive=ci):
        raise ScorePathError(f"Access denied for image path: {caller_path!r}.")
    if not is_path_within_dir(checked_path, allowed_real, case_insensitive=ci) or _fold_path(
        checked_path, case_insensitive=ci
    ) == _fold_path(allowed_real, case_insensitive=ci):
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
    case_insensitive: bool | None = None,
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
        case_insensitive=case_insensitive,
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
        case_insensitive=case_insensitive,
    )


def read_checked_image(
    checked: CheckedImagePath,
    *,
    max_bytes: int,
    allowed_mimes: frozenset[str],
    source_name: str,
) -> ImageInput:
    """Re-verify containment + denylist, then open the exact checked path with O_NOFOLLOW | O_NONBLOCK."""
    checked_path = _resolve_verified_path(
        checked.caller_path,
        checked.workspace_dir,
        data_dir=checked.data_dir,
        home_dir=checked.home_dir,
        is_windows=checked.is_windows,
        case_insensitive=checked.case_insensitive,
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
