"""Safe local image reading within the caller's workspace (ADR-0149 §5).

Follows the boundary rules of modelcontextprotocol/servers filesystem server 2.4.2:
- Resolve symlinks on both the allowed workspace and the candidate path before containment checks.
- Check containment with a directory + separator prefix (blocks /a/foo matching /a/foobar).
- Enforce a credential/key/data-root denylist on both raw and realpath forms.
- Open the exact checked path string with O_NOFOLLOW (on POSIX) and bounded reads after fstat.
- Echo only the caller-supplied path in errors, never resolved realpaths or symlink targets.
- Reject Windows NTFS alternate data streams, reserved device names, and trailing dots/spaces.
"""

from __future__ import annotations

import errno
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from agentnave.decision_model import ImageInput

_HEADER_BYTES = 32
_CHUNK_BYTES = 64 * 1024

_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:$")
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
    }
)

_DENIED_HOME_DIRS: tuple[tuple[str, ...], ...] = (
    (".ssh",),
    (".gnupg",),
    (".aws",),
    (".azure",),
    (".kube",),
    (".docker",),
    (".config", "gh"),
    (".config", "gcloud"),
    (".agentnave-accounts",),
    (".agentnave-bots",),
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


class ScorePathError(ValueError):
    """A caller-supplied file path violates the score file boundary or cannot be read safely."""


@dataclass(frozen=True)
class CheckedImagePath:
    """Verified local image handle; checked_path is the exact string opened at read time."""

    caller_path: str
    checked_path: str
    mime_type: str
    size: int


def check_windows_path_syntax(raw_path: str) -> str | None:
    """Pure check for Windows ADS, device prefixes, reserved names, and trailing dots/spaces.

    Returns a short reason when rejected, or None when clean. Callable on any OS for testing.
    """
    if not raw_path:
        return "empty path"
    if raw_path.startswith(("\\\\?\\", "\\\\.\\", "//?/", "//./")):
        return "Windows device path prefixes are not allowed"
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


def is_path_within_dir(candidate: str, allowed_dir: str) -> bool:
    """True iff candidate equals allowed_dir or lies strictly inside it (dir + sep prefix)."""
    root = os.path.normcase(os.path.normpath(allowed_dir))
    target = os.path.normcase(os.path.normpath(candidate))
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


def _denied_roots(data_dir: Path, home_dir: Path) -> list[str]:
    candidates: list[Path] = [data_dir]
    for parts in _DENIED_HOME_DIRS:
        candidates.append(home_dir.joinpath(*parts))
    roots: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        for variant in (os.path.abspath(str(item)), os.path.realpath(str(item))):
            key = os.path.normcase(os.path.normpath(variant))
            if key not in seen:
                seen.add(key)
                roots.append(variant)
    return roots


def is_denied_path(path_str: str, *, data_dir: Path, home_dir: Path | None = None) -> bool:
    """True when path_str hits the AgentNave data root, credential dirs, or key files."""
    if _is_denied_filename(path_str):
        return True
    resolved_home = Path.home() if home_dir is None else home_dir
    for root in _denied_roots(data_dir, resolved_home):
        if is_path_within_dir(path_str, root):
            return True
    return False


def detect_image_mime(header: bytes) -> str | None:
    """Detect image MIME type from magic bytes; returns None for unrecognized or non-image data."""
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if header.startswith(b"BM"):
        return "image/bmp"
    if header.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if len(header) >= 12 and header[4:8] == b"ftyp":
        brand = header[8:12]
        if brand in (b"heic", b"heix", b"hevc", b"hevx"):
            return "image/heic"
        if brand in (b"mif1", b"msf1", b"heif"):
            return "image/heif"
    return None


def _open_nofollow_readonly(checked_path: str, caller_path: str) -> int:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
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


def validate_workspace_dir(cwd: str) -> str:
    """Validate and resolve the caller's workspace directory."""
    if not cwd or any(ord(ch) < 0x20 or ch == "\x00" for ch in cwd):
        raise ScorePathError("cwd must be an absolute existing directory.")
    if not os.path.isabs(cwd):
        raise ScorePathError("cwd must be an absolute existing directory.")
    try:
        info = os.stat(cwd)
    except OSError:
        raise ScorePathError("cwd must be an absolute existing directory.") from None
    if not stat.S_ISDIR(info.st_mode):
        raise ScorePathError("cwd must be an absolute existing directory.")
    return os.path.realpath(os.path.abspath(cwd))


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
) -> CheckedImagePath:
    """Verify caller_path is a readable, allowed local image inside workspace_dir.

    Error messages echo only caller_path, never resolved realpaths or symlink targets.
    """
    if not caller_path or any(ord(ch) < 0x20 or ch == "\x00" for ch in caller_path):
        raise ScorePathError(f"Invalid image path: {caller_path!r}.")
    windows = os.name == "nt" if is_windows is None else is_windows
    if windows:
        reason = check_windows_path_syntax(caller_path)
        if reason is not None:
            raise ScorePathError(f"Rejected image path {caller_path!r}: {reason}.")
    allowed_real = validate_workspace_dir(workspace_dir)
    raw_abs = (
        os.path.abspath(caller_path)
        if os.path.isabs(caller_path)
        else os.path.abspath(os.path.join(os.path.abspath(workspace_dir), caller_path))
    )
    if is_denied_path(raw_abs, data_dir=data_dir, home_dir=home_dir):
        raise ScorePathError(f"Access denied for image path: {caller_path!r}.")
    checked_path = os.path.realpath(raw_abs)
    if is_denied_path(checked_path, data_dir=data_dir, home_dir=home_dir):
        raise ScorePathError(f"Access denied for image path: {caller_path!r}.")
    if not is_path_within_dir(checked_path, allowed_real) or os.path.normcase(
        checked_path
    ) == os.path.normcase(allowed_real):
        raise ScorePathError(f"Image path is outside the allowed workspace: {caller_path!r}.")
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
        checked_path=checked_path,
        mime_type=mime,
        size=st.st_size,
    )


def read_checked_image(
    checked: CheckedImagePath,
    *,
    max_bytes: int,
    allowed_mimes: frozenset[str],
    source_name: str,
) -> ImageInput:
    """Open checked.checked_path (the exact verified string) with O_NOFOLLOW and bounded read."""
    fd = _open_nofollow_readonly(checked.checked_path, checked.caller_path)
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
