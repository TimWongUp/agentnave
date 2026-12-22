"""App-owned version directories: which one is active, and their lifetime lease (stdlib only)."""

from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any, cast

if os.name == "nt":
    import ctypes
    import ctypes.wintypes
    import msvcrt
else:
    import fcntl


def owned(env: Path) -> bool:
    """Whether this is the App's `service/<version>/tools/agentnave`."""
    return (env.name, env.parent.name, env.parent.parent.parent.name) == (
        "agentnave",
        "tools",
        "service",
    )


def active_env(env: Path) -> Path | None:
    """The environment the App now points hosts at, for one it owns; None when unknown."""
    if not owned(env):
        return None
    service = env.parent.parent.parent
    try:
        manifest: Any = json.loads((service / "active.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    version = cast(dict[str, Any], manifest).get("version") if isinstance(manifest, dict) else None
    # One plain directory name: nothing outside the App's own versions is ever started.
    if not isinstance(version, str) or not version or version[0] == ".":
        return None
    if Path(version).name != version:
        return None
    return service / version / "tools" / "agentnave"


@contextlib.contextmanager
def hold(prefix: Path | None = None) -> Generator[None]:
    """Keep an environment installed while a relay or the server it started runs from it."""
    env = prefix or Path(sys.prefix)
    root = env.parent.parent
    if not owned(env):
        yield
        return
    # Old/manual installations without this protocol remain uncollectable. The App creates
    # the lock before publishing the marker; once marked, a missing lock must fail closed.
    if not (root / "gc-v1").is_file():
        yield
        return
    with (root.parent / ".leases" / f"{root.name}.lock").open("r+b") as lock:
        if os.name == "nt":

            class Overlapped(ctypes.Structure):
                _fields_ = [
                    ("Internal", ctypes.c_size_t),
                    ("InternalHigh", ctypes.c_size_t),
                    ("Offset", ctypes.wintypes.DWORD),
                    ("OffsetHigh", ctypes.wintypes.DWORD),
                    ("hEvent", ctypes.wintypes.HANDLE),
                ]

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            acquire = kernel.LockFileEx
            acquire.argtypes = [
                ctypes.wintypes.HANDLE,
                ctypes.wintypes.DWORD,
                ctypes.wintypes.DWORD,
                ctypes.wintypes.DWORD,
                ctypes.wintypes.DWORD,
                ctypes.POINTER(Overlapped),
            ]
            acquire.restype = ctypes.wintypes.BOOL
            overlapped = Overlapped()
            # Shared, nonblocking: a collector holding the exclusive lock wins this startup.
            if not acquire(
                msvcrt.get_osfhandle(lock.fileno()), 1, 0, 1, 0, ctypes.byref(overlapped)
            ):
                raise ctypes.WinError(ctypes.get_last_error())
        else:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        # Closing the file releases the OS lock even after a crash. Never unlink the lock inode.
        yield
