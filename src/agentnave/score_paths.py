r"""Safe local file reading (images, audio, video, PDF) for `score` (ADR-0149 §5).

The service is not a sandbox; the file header is what keeps text, code and keys out. Four rules:
- Before any stat/realpath, reject Windows UNC/device namespaces (`\\?\`, `\\.\`, `\??\`,
  `/\srv\share`, `\/srv/share`), drive-relative paths, NTFS ADS, reserved device names (incl.
  COM¹–COM³/LPT¹–LPT³) and trailing dot/space components.
- Walk the `(st_dev, st_ino)` ancestor chain of both the raw and the realpath form and reject any
  hit on AgentNave's own data (the active data_dir and the default ~/.agentnave) or a system
  credential directory (~/.ssh, ~/.gnupg, ~/Library/Keychains); an unreadable data_dir fails closed.
- Open the exact checked path with O_NOFOLLOW | O_NONBLOCK (POSIX) and require a non-empty regular
  file within the size ceiling, re-verifying right before every read.
- Detect the format from the file header (never the extension); the declared kind must match.
Relative paths resolve against the caller's `cwd`. Errors echo only the caller-supplied path,
never resolved realpaths or symlink targets.
"""

from __future__ import annotations

import errno
import ntpath
import os
import stat
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from agentnave.decision_model import ImageInput

type FileIdentity = tuple[int, int]  # (st_dev, st_ino)
type StatFn = Callable[[str], os.stat_result]
type LocalFileKind = Literal["image", "audio", "video", "pdf"]
type _CheckedKind = LocalFileKind | Literal["items"]

_HEADER_BYTES = 64
MAX_ITEMS_FILE_BYTES = 16 * 1024 * 1024
_LABELS: dict[_CheckedKind, str] = {
    "image": "Image",
    "audio": "Audio",
    "video": "Video",
    "pdf": "PDF",
    "items": "Items",
}
_NOUNS: dict[_CheckedKind, str] = {
    "image": "image",
    "audio": "audio",
    "video": "video",
    "pdf": "PDF",
    "items": "items",
}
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
    (".ssh",),
    (".gnupg",),
    ("Library", "Keychains"),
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
class CheckedFile:
    """Verified local file handle; re-verified from caller_path (+ cwd) before every read."""

    caller_path: str
    workspace_dir: str | None
    checked_path: str
    kind: LocalFileKind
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


def _denied_identities(
    data_dir: Path, home_dir: Path, *, stat_fn: StatFn = os.stat
) -> set[FileIdentity]:
    """Identities of the active data_dir, the default ~/.agentnave and system credential dirs."""
    denied: set[FileIdentity] = set()
    # Active data_dir: fail closed if unreadable (e.g. PermissionError), skip if not created yet.
    if data_id := _identity_of(
        data_dir,
        stat_fn=stat_fn,
        fail_on_os_error="Unable to verify AgentNave data directory; refusing local file access.",
    ):
        denied.add(data_id)
    for parts in _DENIED_HOME_DIRS:
        if ident := _identity_of(home_dir.joinpath(*parts), stat_fn=stat_fn):
            denied.add(ident)
    return denied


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


_FTYP_MIMES: dict[bytes, str] = {
    b"M4A ": "audio/m4a",
    b"qt  ": "video/mov",
    **{
        brand: "video/mp4"
        for brand in (
            b"isom",
            b"iso2",
            b"iso3",
            b"iso4",
            b"iso5",
            b"iso6",
            b"mp41",
            b"mp42",
            b"avc1",
            b"M4V ",
            b"M4VH",
            b"M4VP",
            b"dash",
            b"mmp4",
        )
    },
}


def detect_media_mime(header: bytes) -> str | None:
    """Detect PDF, MP4/MOV/WebM video, or WAV/MP3/FLAC/OGG/M4A/AAC audio from the file header."""
    if header[:5] == b"%PDF-":
        return "application/pdf"
    if len(header) >= 12 and header[4:8] == b"ftyp":
        return _FTYP_MIMES.get(header[8:12])
    if header[:4] == b"\x1a\x45\xdf\xa3":
        # EBML; only the WebM doctype (DocType element 0x4282, 4 bytes), not other Matroska.
        return "video/webm" if b"\x42\x82\x84webm" in header else None
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        return "audio/wav"
    if header[:4] == b"fLaC":
        return "audio/flac"
    if header[:4] == b"OggS":
        return "audio/ogg"
    if (
        len(header) >= 10
        and header[:3] == b"ID3"
        and header[3] in (2, 3, 4)
        and header[4] < 0xFF
        and all(byte < 0x80 for byte in header[6:10])
    ):
        return "audio/mp3"
    if len(header) >= 4 and header[0] == 0xFF:
        second, third = header[1], header[2]
        # ADTS: 12-bit sync, layer 00, a defined sampling-frequency index, a 13-bit frame
        # length of at least the 7-byte header.
        if second & 0xF6 == 0xF0:
            if len(header) < 7 or (third >> 2) & 0x0F >= 13:
                return None
            frame_length = ((header[3] & 0x03) << 11) | (header[4] << 3) | (header[5] >> 5)
            return "audio/aac" if frame_length >= 7 else None
        # MPEG audio frame: 11-bit sync, version not reserved, Layer III, bitrate index 1-14,
        # a defined sample rate.
        if (
            second & 0xE0 == 0xE0
            and (second >> 3) & 0x03 != 0x01
            and (second >> 1) & 0x03 == 0x01
            and 1 <= third >> 4 <= 14
            and (third >> 2) & 0x03 != 0x03
        ):
            return "audio/mp3"
    return None


def _kind_of_mime(mime: str) -> LocalFileKind:
    if mime == "application/pdf":
        return "pdf"
    return cast(LocalFileKind, mime.split("/", 1)[0])


def _open_nofollow_readonly(checked_path: str, caller_path: str, label: str) -> int:
    try:
        lstat = os.lstat(checked_path)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            raise ScorePathError(f"{label} file not found: {caller_path!r}.") from None
        raise ScorePathError(f"{label} file cannot be opened: {caller_path!r}.") from None
    if stat.S_ISLNK(lstat.st_mode):
        raise ScorePathError(f"{label} path changed to a symlink before opening: {caller_path!r}.")
    if not stat.S_ISREG(lstat.st_mode):
        raise ScorePathError(f"{label} path is not a regular file: {caller_path!r}.")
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
            raise ScorePathError(f"{label} file not found: {caller_path!r}.") from None
        if exc.errno == errno.ELOOP:
            raise ScorePathError(
                f"{label} path changed to a symlink before opening: {caller_path!r}."
            ) from None
        if exc.errno == errno.EISDIR:
            raise ScorePathError(f"{label} path is not a regular file: {caller_path!r}.") from None
        raise ScorePathError(f"{label} file cannot be opened: {caller_path!r}.") from None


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
    if mb >= 1024 and (mb / 1024).is_integer():
        return f"{mb / 1024:.0f} GiB"
    return f"{mb:.0f} MiB" if mb.is_integer() else f"{mb:.1f} MiB"


def _resolve_verified_path(
    caller_path: str,
    workspace_dir: str | None,
    *,
    kind: _CheckedKind,
    data_dir: Path,
    home_dir: Path | None,
    is_windows: bool | None,
    stat_fn: StatFn = os.stat,
) -> str:
    windows = os.name == "nt" if is_windows is None else is_windows
    noun = _NOUNS[kind]
    _check_path_syntax(caller_path, is_windows=windows, label=f"{noun} path {caller_path!r}")
    if os.path.isabs(caller_path):
        raw_abs = os.path.abspath(caller_path)
        checked_path = os.path.realpath(caller_path)
    else:
        if workspace_dir is None:
            raise ScorePathError(
                f"{_LABELS[kind]} path {caller_path!r} is relative; pass cwd (an absolute "
                "directory) or an absolute path."
            )
        _check_path_syntax(workspace_dir, is_windows=windows, label="cwd")
        if not os.path.isabs(workspace_dir):
            raise ScorePathError("cwd must be an absolute directory.")
        joined = os.path.join(workspace_dir, caller_path)
        raw_abs = os.path.abspath(joined)
        # Pass `joined` directly to os.path.realpath (without abspath/normpath first) so POSIX
        # resolves symlinks before `..` while Windows keeps Win32 lexical `..`, matching the OS.
        checked_path = os.path.realpath(joined)

    resolved_home = Path.home() if home_dir is None else home_dir
    denied_ids = _denied_identities(data_dir, resolved_home, stat_fn=stat_fn)
    deny_msg = f"Access denied for {noun} path: {caller_path!r}."
    for candidate in (raw_abs, checked_path):
        chain = _walk_ancestor_identities(candidate, stat_fn=stat_fn, fail_on_os_error=deny_msg)
        if any(ident in denied_ids for ident in chain):
            raise ScorePathError(deny_msg)
    return checked_path


def _open_checked(
    checked_path: str,
    caller_path: str,
    *,
    kind: _CheckedKind,
    max_bytes: int,
    source_name: str | None,
) -> tuple[int, os.stat_result]:
    """Open with O_NOFOLLOW; fstat a non-empty regular file within max_bytes; (fd, fstat)."""
    label = _LABELS[kind]
    fd = _open_nofollow_readonly(checked_path, caller_path, label)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ScorePathError(f"{label} path is not a regular file: {caller_path!r}.")
        if st.st_size <= 0:
            raise ScorePathError(f"{label} file is empty: {caller_path!r}.")
        if st.st_size > max_bytes:
            suffix = f" for source {source_name!r}" if source_name is not None else ""
            raise ScorePathError(
                f"{label} file {caller_path!r} exceeds the {_format_size_mb(max_bytes)} "
                f"limit{suffix}."
            )
    except BaseException:
        os.close(fd)
        raise
    return fd, st


def _check_format(
    header: bytes,
    caller_path: str,
    *,
    kind: LocalFileKind,
    allowed_mimes: frozenset[str],
    source_name: str,
) -> str:
    """The MIME type from the file header; it must match kind and be one the source accepts."""
    label = _LABELS[kind]
    mime = detect_image_mime(header) or detect_media_mime(header)
    if mime is None:
        raise ScorePathError(f"Unsupported or unreadable file format: {caller_path!r}.")
    found = _kind_of_mime(mime)
    if found != kind:
        raise ScorePathError(
            f"File {caller_path!r} is {mime}, not {kind}; pass kind={found!r} for it."
        )
    if mime not in allowed_mimes:
        supported = ", ".join(sorted(allowed_mimes))
        raise ScorePathError(
            f"{label} {caller_path!r} ({mime}) is not supported by source {source_name!r} "
            f"(supported: {supported})."
        )
    return mime


def check_local_file(
    caller_path: str,
    workspace_dir: str | None,
    *,
    kind: LocalFileKind,
    data_dir: Path,
    max_bytes: int,
    allowed_mimes: frozenset[str],
    source_name: str,
    home_dir: Path | None = None,
    is_windows: bool | None = None,
    stat_fn: StatFn = os.stat,
) -> CheckedFile:
    """Verify caller_path (relative ones resolve against workspace_dir) is a readable, allowed
    local file of kind.

    Error messages echo only caller_path, never resolved realpaths or symlink targets.
    """
    checked_path = _resolve_verified_path(
        caller_path,
        workspace_dir,
        kind=kind,
        data_dir=data_dir,
        home_dir=home_dir,
        is_windows=is_windows,
        stat_fn=stat_fn,
    )
    fd, st = _open_checked(
        checked_path, caller_path, kind=kind, max_bytes=max_bytes, source_name=source_name
    )
    try:
        header = _read_fd_bounded(fd, _HEADER_BYTES)
    finally:
        os.close(fd)
    mime = _check_format(
        header, caller_path, kind=kind, allowed_mimes=allowed_mimes, source_name=source_name
    )
    return CheckedFile(
        caller_path=caller_path,
        workspace_dir=workspace_dir,
        checked_path=checked_path,
        kind=kind,
        mime_type=mime,
        size=st.st_size,
        data_dir=data_dir,
        home_dir=home_dir,
        is_windows=is_windows,
    )


def _reopen(
    checked: CheckedFile, *, max_bytes: int, source_name: str
) -> tuple[int, os.stat_result, str]:
    """Re-verify the denylist by file identity, then reopen the exact checked path.

    Returns the fd, its fstat, and the verified absolute path that was opened."""
    checked_path = _resolve_verified_path(
        checked.caller_path,
        checked.workspace_dir,
        kind=checked.kind,
        data_dir=checked.data_dir,
        home_dir=checked.home_dir,
        is_windows=checked.is_windows,
    )
    fd, st = _open_checked(
        checked_path,
        checked.caller_path,
        kind=checked.kind,
        max_bytes=max_bytes,
        source_name=source_name,
    )
    return fd, st, checked_path


def read_items_file(
    caller_path: str,
    workspace_dir: str | None,
    *,
    data_dir: Path,
    max_bytes: int = MAX_ITEMS_FILE_BYTES,
    home_dir: Path | None = None,
    is_windows: bool | None = None,
    stat_fn: StatFn = os.stat,
) -> bytes:
    """Verify caller_path with the same path guardrails as media files and read bounded bytes."""
    checked_path = _resolve_verified_path(
        caller_path,
        workspace_dir,
        kind="items",
        data_dir=data_dir,
        home_dir=home_dir,
        is_windows=is_windows,
        stat_fn=stat_fn,
    )
    fd, _st = _open_checked(
        checked_path, caller_path, kind="items", max_bytes=max_bytes, source_name=None
    )
    try:
        data = _read_fd_bounded(fd, max_bytes + 1)
    except OSError:
        raise ScorePathError(f"Items file cannot be read: {caller_path!r}.") from None
    finally:
        os.close(fd)
    if not data:
        raise ScorePathError(f"Items file is empty: {caller_path!r}.")
    if len(data) > max_bytes:
        raise ScorePathError(
            f"Items file {caller_path!r} exceeds the {_format_size_mb(max_bytes)} limit."
        )
    return data


def read_checked_image(
    checked: CheckedFile,
    *,
    max_bytes: int,
    allowed_mimes: frozenset[str],
    source_name: str,
) -> ImageInput:
    """Re-verify and reopen a checked image, then read it whole (bounded) into memory."""
    fd, _st, _path = _reopen(checked, max_bytes=max_bytes, source_name=source_name)
    try:
        data = _read_fd_bounded(fd, max_bytes + 1)
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        raise ScorePathError(
            f"Image file {checked.caller_path!r} exceeds the {_format_size_mb(max_bytes)} "
            f"limit for source {source_name!r}."
        )
    mime = _check_format(
        data[:_HEADER_BYTES],
        checked.caller_path,
        kind="image",
        allowed_mimes=allowed_mimes,
        source_name=source_name,
    )
    return ImageInput(data=data, mime_type=mime)


@dataclass(frozen=True)
class OpenedFile:
    """A re-verified file open for streaming, with the identity of that very fd."""

    fd: int
    size: int
    mime_type: str
    path: str
    mtime_ns: int
    dev: int
    ino: int

    def identity(self) -> dict[str, str | int]:
        """What a result row records so the tray can serve exactly this file (ADR-0149 §4, §6)."""
        return {
            "path": self.path,
            "size": self.size,
            "mtime_ns": self.mtime_ns,
            "dev": self.dev,
            "ino": self.ino,
            "mime": self.mime_type,
        }


@contextmanager
def open_checked_file(
    checked: CheckedFile,
    *,
    max_bytes: int,
    allowed_mimes: frozenset[str],
    source_name: str,
) -> Generator[OpenedFile]:
    """Re-verify and reopen a checked file for streaming, the fd at offset 0.

    The file is never read whole; the caller reads the fd in chunks while the context is open.
    Size, mtime, device and inode all come from the fstat of this same fd.
    """
    fd, st, checked_path = _reopen(checked, max_bytes=max_bytes, source_name=source_name)
    try:
        mime = _check_format(
            _read_fd_bounded(fd, _HEADER_BYTES),
            checked.caller_path,
            kind=checked.kind,
            allowed_mimes=allowed_mimes,
            source_name=source_name,
        )
        os.lseek(fd, 0, os.SEEK_SET)
        yield OpenedFile(
            fd=fd,
            size=st.st_size,
            mime_type=mime,
            path=checked_path,
            mtime_ns=st.st_mtime_ns,
            dev=st.st_dev,
            ino=st.st_ino,
        )
    finally:
        os.close(fd)
