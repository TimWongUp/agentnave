"""Cross-platform process identity and liveness probing with PID-reuse detection."""

from __future__ import annotations

import ctypes
import errno
import os
import struct
import sys
from pathlib import Path
from typing import Literal

type ProcessOwnerState = Literal["alive", "exited", "pid_reused", "unknown"]

_DARWIN_PROC_PIDTBSDINFO = 3
_DARWIN_PROC_BSDINFO_SIZE = 136
_DARWIN_START_TIME_OFFSET = 120
_WIN_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WIN_STILL_ACTIVE = 259
_WIN_ERROR_ACCESS_DENIED = 5
_WIN_ERROR_INVALID_PARAMETER = 87


def process_start_time(pid: int) -> int | None:
    """Return an OS-specific monotonic/epoch integer start timestamp for pid, or None."""
    if pid <= 0:
        return None
    if sys.platform == "darwin":
        return _darwin_start_time(pid)
    if sys.platform.startswith("linux"):
        return _linux_start_time(pid)
    if sys.platform == "win32":
        return _windows_start_time(pid)
    return None


def _darwin_start_time(pid: int) -> int | None:
    try:
        libproc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        buf = ctypes.create_string_buffer(_DARWIN_PROC_BSDINFO_SIZE)
        size = libproc.proc_pidinfo(
            pid, _DARWIN_PROC_PIDTBSDINFO, 0, buf, _DARWIN_PROC_BSDINFO_SIZE
        )
        if size < _DARWIN_PROC_BSDINFO_SIZE:
            return None
        sec, usec = struct.unpack_from("<QQ", buf.raw, _DARWIN_START_TIME_OFFSET)
        return int(sec) * 1_000_000 + int(usec)
    except (OSError, AttributeError, struct.error, ValueError):
        return None


def _linux_start_time(pid: int) -> int | None:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    rparen = raw.rfind(")")
    if rparen < 0:
        return None
    fields = raw[rparen + 2 :].split()
    # Field 22 in /proc/<pid>/stat is index 19 after comm + ") ".
    if len(fields) <= 19:
        return None
    try:
        return int(fields[19])
    except ValueError:
        return None


def _windows_start_time(pid: int) -> int | None:
    if sys.platform != "win32":
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(_WIN_PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
        if not handle:
            return None
        try:
            creation = ctypes.c_uint64(0)
            exit_t = ctypes.c_uint64(0)
            kernel_t = ctypes.c_uint64(0)
            user_t = ctypes.c_uint64(0)
            ok = kernel32.GetProcessTimes(
                ctypes.c_void_p(handle),
                ctypes.byref(creation),
                ctypes.byref(exit_t),
                ctypes.byref(kernel_t),
                ctypes.byref(user_t),
            )
            if not ok:
                return None
            return int(creation.value)
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    except (OSError, AttributeError):
        return None


def current_process_identity() -> tuple[int, int | None]:
    """Return (pid, start_time) for the current process."""
    pid = os.getpid()
    return pid, process_start_time(pid)


def probe_process_owner(pid: int, expected_started_at: int | None) -> ProcessOwnerState:
    """Check whether the process recorded as (pid, expected_started_at) is still alive.

    Fails closed ('unknown') whenever liveness or PID reuse cannot be confirmed.
    """
    if pid <= 0:
        return "exited"
    if sys.platform == "win32":
        return _probe_windows(pid, expected_started_at)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return "exited"
    except PermissionError:
        # Process exists under another user; try start time check if permitted, else unknown.
        pass
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return "exited"
        return "unknown"

    if expected_started_at is None:
        return "unknown"
    actual = process_start_time(pid)
    if actual is None:
        return "unknown"
    return "alive" if actual == expected_started_at else "pid_reused"


def _probe_windows(pid: int, expected_started_at: int | None) -> ProcessOwnerState:
    if sys.platform != "win32":
        return "unknown"
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(_WIN_PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
        if not handle:
            err = ctypes.get_last_error()
            if err == _WIN_ERROR_INVALID_PARAMETER:
                return "exited"
            if err == _WIN_ERROR_ACCESS_DENIED:
                return "unknown"
            return "unknown"
        try:
            exit_code = ctypes.c_uint32(0)
            if not kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(exit_code)):
                return "unknown"
            if exit_code.value != _WIN_STILL_ACTIVE:
                return "exited"
            if expected_started_at is None:
                return "unknown"
            creation = ctypes.c_uint64(0)
            exit_t = ctypes.c_uint64(0)
            kernel_t = ctypes.c_uint64(0)
            user_t = ctypes.c_uint64(0)
            ok = kernel32.GetProcessTimes(
                ctypes.c_void_p(handle),
                ctypes.byref(creation),
                ctypes.byref(exit_t),
                ctypes.byref(kernel_t),
                ctypes.byref(user_t),
            )
            if not ok:
                return "unknown"
            return "alive" if int(creation.value) == expected_started_at else "pid_reused"
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    except (OSError, AttributeError):
        return "unknown"
