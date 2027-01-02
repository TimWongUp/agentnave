"""Cross-process update guard (ADR-0153 Phase 1 transition protection).

The tray App is the sole writer of `<data_root>/update-guard.json` (preview builds never write).
Service processes read this file on demand without holding process-local state, so it adds no
in-memory volatile state to `restart_safe`.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

GUARD_FILENAME = "update-guard.json"
GUARD_VERSION = 1
DRAINING_STALE_MS = 120_000


class UpdateGuardError(RuntimeError):
    """Raised when an active update guard blocks starting new work."""


@dataclass(frozen=True)
class UpdateGuard:
    state: str  # "draining" | "service_upgraded"
    target_version: str
    app_version: str
    pid: int | None
    started_ms: int
    updated_ms: int

    def message(self, action: str) -> str:
        if self.state == "service_upgraded":
            return (
                f"AgentNave local service upgraded to v{self.target_version}, "
                f"but the tray App (v{self.app_version}) has not finished upgrading; "
                f"{action} is paused. Open the tray App and retry the update to match versions. "
                "Existing tasks can still be answered, collected, or cancelled."
            )
        return (
            f"AgentNave is preparing to update to v{self.target_version}; "
            f"{action} is paused. Wait for the update to finish, or answer, collect, or cancel "
            "existing tasks first."
        )


def _pid_alive(pid: int) -> bool | None:
    """Return True if pid exists, False if confirmed gone, None if unknown."""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            import ctypes.wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            open_process = kernel32.OpenProcess
            open_process.argtypes = [
                ctypes.wintypes.DWORD,
                ctypes.wintypes.BOOL,
                ctypes.wintypes.DWORD,
            ]
            open_process.restype = ctypes.wintypes.HANDLE
            get_exit_code = kernel32.GetExitCodeProcess
            get_exit_code.argtypes = [
                ctypes.wintypes.HANDLE,
                ctypes.POINTER(ctypes.wintypes.DWORD),
            ]
            get_exit_code.restype = ctypes.wintypes.BOOL
            close_handle = kernel32.CloseHandle
            close_handle.argtypes = [ctypes.wintypes.HANDLE]
            close_handle.restype = ctypes.wintypes.BOOL

            process_query_limited_information = 0x1000
            still_active = 259
            handle = open_process(process_query_limited_information, False, pid)
            if not handle:
                err = ctypes.get_last_error()
                if err == 87:  # ERROR_INVALID_PARAMETER
                    return False
                if err == 5:  # ERROR_ACCESS_DENIED: process exists
                    return True
                return None
            try:
                code = ctypes.wintypes.DWORD()
                if get_exit_code(handle, ctypes.byref(code)):
                    return code.value == still_active
                return None
            finally:
                close_handle(handle)
        except OSError:
            return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


def _int_field(data: dict[str, Any], key: str) -> int | None:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _str_field(data: dict[str, Any], key: str) -> str | None:
    value = data.get(key)
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def read_active_guard(
    data_root: Path,
    *,
    now_ms: int | None = None,
) -> UpdateGuard | None:
    """Read `<data_root>/update-guard.json` if present, valid, and not stale."""
    path = data_root / GUARD_FILENAME
    try:
        if data_root.is_symlink() or path.is_symlink() or not path.is_file():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    data = cast(dict[str, Any], raw)
    if data.get("version") != GUARD_VERSION:
        return None
    state = _str_field(data, "state")
    target_version = _str_field(data, "target_version")
    app_version = _str_field(data, "app_version")
    started_ms = _int_field(data, "started_ms")
    updated_ms = _int_field(data, "updated_ms")
    pid = _int_field(data, "pid")
    if (
        state not in ("draining", "service_upgraded")
        or target_version is None
        or app_version is None
        or started_ms is None
        or updated_ms is None
    ):
        return None

    now = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    if state == "draining":
        if now - updated_ms > DRAINING_STALE_MS:
            return None
        if pid is not None and _pid_alive(pid) is False:
            return None

    return UpdateGuard(
        state=state,
        target_version=target_version,
        app_version=app_version,
        pid=pid,
        started_ms=started_ms,
        updated_ms=updated_ms,
    )


def ensure_new_work_allowed(
    data_root: Path,
    *,
    action: str,
    allow_draining: bool = False,
) -> None:
    """Block starting new work while an update guard is active."""
    path = data_root / GUARD_FILENAME
    try:
        if data_root.is_symlink() or path.is_symlink():
            raise UpdateGuardError(
                "Data directory or update-guard.json is a symlink; refusing out-of-bounds read. "
                "Point AGENTNAVE_DATA_DIR to a real directory (not a symlink) and check the data "
                "directory before retrying."
            )
    except OSError:
        pass
    guard = read_active_guard(data_root)
    if guard is None:
        return
    if allow_draining and guard.state == "draining":
        return
    raise UpdateGuardError(guard.message(action))


def _blocker(kind: str, count: int, summary: str, action: str) -> dict[str, Any]:
    return {"kind": kind, "count": count, "summary": summary, "action": action}


def collect_service_blockers(
    *,
    items: list[dict[str, Any]],
    manager: Any,
    conversations: Any,
    scores: Any,
    restart_safe: bool,
    dreams: Any = None,
) -> list[dict[str, Any]]:
    """Summarize unsettled in-process work with actionable guidance for update preflight."""
    running_ids = [item["invocation_id"] for item in items if item.get("status") == "running"]
    pending_prompts = sum(len(manager.pending_prompts(inv_id)) for inv_id in running_ids)
    pending_asks = sum(
        1 for inv_id in running_ids if conversations.collab.sidecar.has_active_asks(inv_id)
    )
    unread = sum(
        1
        for item in items
        if item.get("status") != "running" and not item.get("result_read", False)
    )
    pending_reviews = sum(
        1 for record in conversations.records.values() if record.state.pending_review()
    )
    candidates = [
        (
            pending_prompts,
            "pending_prompt",
            f"{pending_prompts} pending permission or question prompt(s)",
            "Answer the pending approval or question, or cancel the corresponding task first",
        ),
        (
            pending_asks,
            "pending_ask",
            f"{pending_asks} task(s) waiting for a reply to a worker question",
            "Reply to the worker question, or cancel the corresponding task first",
        ),
        (
            int(not conversations.collab.queue.restart_safe()),
            "queued_turn",
            "Queued follow-up message(s) waiting to run",
            "Wait for queued messages to finish, or cancel them",
        ),
        (
            len(running_ids),
            "running_invocation",
            f"{len(running_ids)} background task(s) still running",
            "Wait for running tasks to finish, or explicitly cancel them",
        ),
        (
            unread,
            "unread_result",
            f"{unread} completed result(s) not yet collected",
            "Collect completed task results with wait first",
        ),
        (
            pending_reviews,
            "pending_review",
            f"{pending_reviews} meeting(s) have answers awaiting review",
            "Publish or keep private the pending review answers first",
        ),
        (
            int(not scores.restart_safe()),
            "score_task",
            "Running scoring task or remote media files awaiting cleanup",
            "Wait for the scoring task to finish or cancel it before retrying",
        ),
        (
            int(dreams is not None and not dreams.restart_safe()),
            "dream_run",
            "Running memory dreaming task",
            "Wait for the current dreaming run to finish before retrying",
        ),
    ]
    blockers = [
        _blocker(kind, cnt, summary, action) for cnt, kind, summary, action in candidates if cnt
    ]
    if not restart_safe and not blockers:
        blockers.append(
            _blocker(
                "other_busy",
                1,
                "Service still has pending writes, session locks, or active waits",
                "Wait for current operations to finish or collect results before retrying",
            )
        )
    return blockers
