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
                f"AgentNave 本机服务已升级至 v{self.target_version}，"
                f"但托盘 App（v{self.app_version}）尚未完成升级，已暂停{action}；"
                "请打开托盘重试更新以完成版本匹配。现有任务仍可答复、收取或取消。"
            )
        return (
            f"AgentNave 正在准备更新至 v{self.target_version}，已暂停{action}；"
            "请等待更新完成，或先完成已有任务的答复、收取或取消。"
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
        if not data_root.is_symlink() and path.is_symlink():
            raise UpdateGuardError(
                "更新保护文件 update-guard.json 为符号链接，已拒绝越界读取；"
                "请检查数据目录并移除该符号链接后重试。"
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
) -> list[dict[str, Any]]:
    """Summarize unsettled in-process work with actionable guidance for update preflight."""
    blockers: list[dict[str, Any]] = []
    running_ids = [item["invocation_id"] for item in items if item.get("status") == "running"]
    pending_prompts = sum(len(manager.pending_prompts(inv_id)) for inv_id in running_ids)
    if pending_prompts:
        blockers.append(
            _blocker(
                "pending_prompt",
                pending_prompts,
                f"{pending_prompts} 条待处理的权限或提问审批",
                "请先答复待处理的审批或提问，或取消对应任务",
            )
        )
    pending_asks = sum(
        1 for inv_id in running_ids if conversations.collab.sidecar.has_active_asks(inv_id)
    )
    if pending_asks:
        blockers.append(
            _blocker(
                "pending_ask",
                pending_asks,
                f"{pending_asks} 个任务正在等待回复员工提问",
                "请先答复员工提问，或取消对应任务",
            )
        )
    if not conversations.collab.queue.restart_safe():
        blockers.append(
            _blocker(
                "queued_turn", 1, "存在排队等待执行的后续消息", "请等待排队消息处理完成，或取消排队"
            )
        )
    if not conversations.collab.delegation.restart_safe():
        blockers.append(
            _blocker(
                "bot_delegation",
                1,
                "存在尚未结算的下级派活任务",
                "请等待下级员工完成并回传，或取消上级任务",
            )
        )
    if running_ids:
        blockers.append(
            _blocker(
                "running_invocation",
                len(running_ids),
                f"{len(running_ids)} 个后台任务仍在运行中",
                "请等待运行中的任务结束，或显式取消",
            )
        )
    unread = sum(
        1
        for item in items
        if item.get("status") != "running" and not item.get("result_read", False)
    )
    if unread:
        blockers.append(
            _blocker(
                "unread_result",
                unread,
                f"{unread} 条已完成结果尚未收取",
                "请先收取已完成任务的结果（wait）",
            )
        )
    pending_reviews = sum(
        1 for record in conversations.records.values() if record.state.pending_review()
    )
    if pending_reviews:
        blockers.append(
            _blocker(
                "pending_review",
                pending_reviews,
                f"{pending_reviews} 个会议有待评审回答",
                "请先决定公开或私存待评审回答",
            )
        )
    if not scores.restart_safe():
        blockers.append(
            _blocker(
                "score_task",
                1,
                "存在运行中的打分任务或待清理的远端媒体文件",
                "请等待打分任务结束或取消后再试",
            )
        )
    if not restart_safe and not blockers:
        blockers.append(
            _blocker(
                "other_busy",
                1,
                "服务仍有未落盘回写、会话锁或等待任务未结束",
                "请等待当前操作结束或收取结果后再试",
            )
        )
    return blockers
