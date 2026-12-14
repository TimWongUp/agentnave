r"""Safe local file reading (images, audio, video, PDF) within the caller-declared workspace
(ADR-0149 §5).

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
  appear in the file's strict ancestor chain.
- Fail closed (ScorePathError without echoing data_dir realpath) if data_dir or accounts.json is
  unreadable or malformed.
- Re-verify right before opening, opening the exact checked path with O_NOFOLLOW | O_NONBLOCK
  (POSIX), verifying S_ISREG + size ceiling + the format from the file header (never the
  extension): the declared kind must match the detected format.
- Echo only the caller-supplied path in errors, never resolved realpaths or symlink targets.
"""

from __future__ import annotations

import errno
import json
import ntpath
import os
import stat
import sys
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from agentnave.decision_model import ImageInput

type FileIdentity = tuple[int, int]  # (st_dev, st_ino)
type StatFn = Callable[[str], os.stat_result]
type LocalFileKind = Literal["image", "audio", "video", "pdf"]

_HEADER_BYTES = 64
_LABELS: dict[LocalFileKind, str] = {
    "image": "Image",
    "audio": "Audio",
    "video": "Video",
    "pdf": "PDF",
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
    (".agentnave-accounts",),
    (".agentnave-bots",),
    (".agentnave-memory",),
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
class CheckedFile:
    """Verified local file handle; re-verified from caller_path + workspace_dir before read."""

    caller_path: str
    workspace_dir: str
    checked_path: str
    kind: LocalFileKind
    mime_type: str
    size: int
    data_dir: Path
    home_dir: Path | None = None
    is_windows: bool | None = None
    allowed_dirs: tuple[str, ...] = ()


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


def _check_workspace_root_syntax(cwd: str, *, is_windows: bool, label: str = "cwd") -> None:
    """Reject syntactic filesystem or drive roots before calling stat/realpath."""
    if is_windows:
        win = cwd.replace("/", "\\")
        drive, rest = ntpath.splitdrive(win)
        if drive and rest.strip("\\") == "":
            raise ScorePathError(f"{label} is too broad: drive root is not allowed.")
    normalized = os.path.normpath(cwd)
    if normalized in ("/", "\\") or os.path.dirname(normalized) == normalized:
        raise ScorePathError(f"{label} is too broad: filesystem root is not allowed.")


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
                "Unable to verify registered account directories; refusing local file access."
            ) from None
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise ScorePathError("Invalid accounts.json; refusing local file access.")
        try:
            raw: object = json.loads(accounts_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            raise ScorePathError(
                "Invalid or unreadable accounts.json; refusing local file access."
            ) from None
        if (
            not isinstance(raw, dict)
            or cast(dict[str, object], raw).get("version") != 1
            or type(cast(dict[str, object], raw).get("version")) is not int
            or not isinstance(cast(dict[str, object], raw).get("accounts"), list)
        ):
            raise ScorePathError("Invalid accounts.json; refusing local file access.")
        for entry in cast(list[object], cast(dict[str, object], raw)["accounts"]):
            if not isinstance(entry, dict):
                raise ScorePathError("Invalid accounts.json; refusing local file access.")
            dir_val = cast(dict[str, object], entry).get("dir")
            if not isinstance(dir_val, str) or not dir_val.strip():
                raise ScorePathError("Invalid accounts.json; refusing local file access.")
            found.append(Path(dir_val.strip()))
    return found


def _configured_memory_root(data_dir: Path) -> Path | None:
    """settings.json `memory.root` (ADR-0152); the default root is denied with the home dirs."""
    try:
        raw: object = json.loads((data_dir / "settings.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        raise ScorePathError(
            "Invalid or unreadable settings.json; refusing local file access."
        ) from None
    # Like accounts.json, a settings file or memory section that cannot be read as written denies
    # local files rather than silently dropping the memory root from the deny list.
    if not isinstance(raw, dict):
        raise ScorePathError("Invalid settings.json; refusing local file access.")
    settings = cast(dict[str, object], raw)
    if "memory" not in settings:
        return None
    memory = settings["memory"]
    if not isinstance(memory, dict):
        raise ScorePathError("Invalid settings.json memory; refusing local file access.")
    root = cast(dict[str, object], memory).get("root")
    if root is None:
        return None
    if not isinstance(root, str) or not os.path.isabs(root):
        raise ScorePathError("Invalid settings.json memory.root; refusing local file access.")
    return Path(root)


def _read_private_json(path: Path, name: str) -> str | None:
    """A regular, non-link file's text; None when absent. Anything else refuses local files."""
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        raise ScorePathError(f"Unable to verify {name}; refusing local file access.") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise ScorePathError(f"Invalid {name}; refusing local file access.")
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        raise ScorePathError(f"Unreadable {name}; refusing local file access.") from None


def _configured_bot_dirs(data_dir: Path) -> list[Path]:
    """Specialist homes beyond the default root (ADR-0153): the bots.json v3 `root`, every
    v1/v2 legacy `dir`, and, while a root switch is in progress, both roots its marker names.
    A bots.json or marker that cannot be read as written (unknown version included) refuses
    local files rather than dropping a home from the deny list."""
    from agentnave.bot_roots import BOTS_MIGRATION_FILENAME
    from agentnave.bots import BotsFile, is_native_absolute

    found: list[Path] = []
    if (text := _read_private_json(data_dir / "bots.json", "bots.json")) is not None:
        try:
            document = BotsFile.model_validate_json(text)
        except ValueError:
            raise ScorePathError("Invalid bots.json; refusing local file access.") from None
        # A root this OS cannot use (another device's drive path) holds nothing reachable here;
        # the service refuses it as well.
        if document.root is not None and is_native_absolute(document.root):
            found.append(Path(document.root))
        found.extend(path for bot in document.bots if (path := bot.legacy_dir()) is not None)
    marker = data_dir / BOTS_MIGRATION_FILENAME
    if (text := _read_private_json(marker, BOTS_MIGRATION_FILENAME)) is not None:
        try:
            raw: object = json.loads(text)
        except (ValueError, RecursionError):
            raw = None
        fields = cast(dict[str, object], raw) if isinstance(raw, dict) else {}
        roots = [fields.get("source_root"), fields.get("target_root")]
        if not all(isinstance(item, str) and os.path.isabs(item) for item in roots):
            raise ScorePathError(f"Invalid {BOTS_MIGRATION_FILENAME}; refusing local file access.")
        found.extend(Path(cast(str, item)) for item in roots)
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
    """Identities of data_dir, default ~/.agentnave, credential dirs, the memory root, the
    specialist root and legacy homes, and registered accounts."""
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
    if (memory_dir := _configured_memory_root(data_dir)) and (
        ident := _identity_of(
            memory_dir,
            stat_fn=stat_fn,
            fail_on_os_error="Unable to verify the memory root; refusing local file access.",
        )
    ):
        denied.add(ident)
    for bot_dir in _configured_bot_dirs(data_dir):
        if ident := _identity_of(
            bot_dir,
            stat_fn=stat_fn,
            fail_on_os_error="Unable to verify a specialist directory; refusing local file access.",
        ):
            denied.add(ident)
    for account_dir in _registered_account_dirs(data_dir, home_dir):
        if ident := _identity_of(
            account_dir,
            stat_fn=stat_fn,
            fail_on_os_error=(
                "Unable to verify registered account directory; refusing local file access."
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
            raise ScorePathError(
                f"{label} path is a directory, not a file: {caller_path!r}."
            ) from None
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


def _validate_dir_identity(
    directory: str,
    *,
    label: str,
    broad_ids: set[FileIdentity],
    denied_ids: set[FileIdentity],
    is_windows: bool,
    stat_fn: StatFn = os.stat,
) -> tuple[str, FileIdentity]:
    """Validate one directory by syntax + `(st_dev, st_ino)` broad/denylist checks."""
    _check_path_syntax(directory, is_windows=is_windows, label=label)
    _check_workspace_root_syntax(directory, is_windows=is_windows, label=label)
    if not os.path.isabs(directory):
        raise ScorePathError(f"{label} must be an absolute existing directory.")
    try:
        info = stat_fn(directory)
    except OSError:
        raise ScorePathError(f"{label} must be an absolute existing directory.") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_ino == 0:
        raise ScorePathError(f"{label} must be an absolute existing directory.")

    raw_abs = os.path.abspath(directory)
    resolved = os.path.realpath(raw_abs)
    dir_id: FileIdentity = (info.st_dev, info.st_ino)
    resolved_id = _identity_of(resolved, stat_fn=stat_fn)
    if dir_id in broad_ids or (resolved_id is not None and resolved_id in broad_ids):
        raise ScorePathError(
            f"{label} is too broad: filesystem root, home directory, and its ancestors are not allowed."
        )
    for candidate in (raw_abs, resolved):
        if _has_denied_component(candidate):
            raise ScorePathError(f"Access denied for {label}.")
        chain = _walk_ancestor_identities(
            candidate, stat_fn=stat_fn, fail_on_os_error=f"Access denied for {label}."
        )
        if any(ident in denied_ids for ident in chain):
            raise ScorePathError(f"Access denied for {label}.")
    return resolved, dir_id if resolved_id is None else resolved_id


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
    resolved_home = Path.home() if home_dir is None else home_dir
    broad_ids = _broad_workspace_identities(resolved_home, stat_fn=stat_fn)
    denied_ids = (
        _denied_identities(data_dir, resolved_home, stat_fn=stat_fn)
        if data_dir is not None
        else set[FileIdentity]()
    )
    resolved, cwd_id = _validate_dir_identity(
        cwd,
        label="cwd",
        broad_ids=broad_ids,
        denied_ids=denied_ids,
        is_windows=windows,
        stat_fn=stat_fn,
    )
    return resolved, cwd_id, denied_ids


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
    kind: LocalFileKind,
    data_dir: Path,
    home_dir: Path | None,
    is_windows: bool | None,
    allowed_dirs: Sequence[str] = (),
    stat_fn: StatFn = os.stat,
) -> str:
    windows = os.name == "nt" if is_windows is None else is_windows
    noun = _LABELS[kind] if kind == "pdf" else kind
    _check_path_syntax(caller_path, is_windows=windows, label=f"{noun} path {caller_path!r}")
    resolved_home = Path.home() if home_dir is None else home_dir
    broad_ids = _broad_workspace_identities(resolved_home, stat_fn=stat_fn)
    denied_ids = _denied_identities(data_dir, resolved_home, stat_fn=stat_fn)
    _allowed_real, workspace_id = _validate_dir_identity(
        workspace_dir,
        label="cwd",
        broad_ids=broad_ids,
        denied_ids=denied_ids,
        is_windows=windows,
        stat_fn=stat_fn,
    )

    raw_abs = (
        os.path.abspath(caller_path)
        if os.path.isabs(caller_path)
        else os.path.abspath(os.path.join(os.path.abspath(workspace_dir), caller_path))
    )
    checked_path = os.path.realpath(raw_abs)

    deny_msg = f"Access denied for {noun} path: {caller_path!r}."
    if _has_denied_component(raw_abs) or _has_denied_component(checked_path):
        raise ScorePathError(deny_msg)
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
    if target_id != workspace_id and workspace_id in parent_chain:
        return checked_path

    if target_id == workspace_id:
        raise ScorePathError(
            f"{_LABELS[kind]} path is outside the allowed workspace and allowed directories: "
            f"{caller_path!r}."
        )

    for extra_dir in allowed_dirs:
        try:
            _extra_real, extra_id = _validate_dir_identity(
                extra_dir,
                label="allowed_dir",
                broad_ids=broad_ids,
                denied_ids=denied_ids,
                is_windows=windows,
                stat_fn=stat_fn,
            )
        except ScorePathError:
            continue
        if target_id != extra_id and extra_id in parent_chain:
            return checked_path

    raise ScorePathError(
        f"{_LABELS[kind]} path is outside the allowed workspace and allowed directories: "
        f"{caller_path!r}."
    )


def _open_checked(
    checked_path: str,
    caller_path: str,
    *,
    kind: LocalFileKind,
    max_bytes: int,
    source_name: str,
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
            raise ScorePathError(
                f"{label} file {caller_path!r} exceeds the {_format_size_mb(max_bytes)} limit "
                f"for source {source_name!r}."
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
    workspace_dir: str,
    *,
    kind: LocalFileKind,
    data_dir: Path,
    max_bytes: int,
    allowed_mimes: frozenset[str],
    source_name: str,
    home_dir: Path | None = None,
    is_windows: bool | None = None,
    allowed_dirs: Sequence[str] = (),
    stat_fn: StatFn = os.stat,
) -> CheckedFile:
    """Verify caller_path is a readable local file of kind, allowed, inside workspace_dir or allowed_dirs.

    Error messages echo only caller_path, never resolved realpaths or symlink targets.
    """
    checked_path = _resolve_verified_path(
        caller_path,
        workspace_dir,
        kind=kind,
        data_dir=data_dir,
        home_dir=home_dir,
        is_windows=is_windows,
        allowed_dirs=allowed_dirs,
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
        allowed_dirs=tuple(allowed_dirs),
    )


def _reopen(
    checked: CheckedFile, *, max_bytes: int, source_name: str
) -> tuple[int, os.stat_result, str]:
    """Re-verify containment + denylist by file identity, then reopen the exact checked path.

    Returns the fd, its fstat, and the verified absolute path that was opened."""
    checked_path = _resolve_verified_path(
        checked.caller_path,
        checked.workspace_dir,
        kind=checked.kind,
        data_dir=checked.data_dir,
        home_dir=checked.home_dir,
        is_windows=checked.is_windows,
        allowed_dirs=checked.allowed_dirs,
    )
    fd, st = _open_checked(
        checked_path,
        checked.caller_path,
        kind=checked.kind,
        max_bytes=max_bytes,
        source_name=source_name,
    )
    return fd, st, checked_path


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
