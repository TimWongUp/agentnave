"""MCP Apps run-card resource and read-only, non-consuming status snapshots for start_agent."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from agentnave import accounts
from agentnave import mcp_runtime as runtime
from agentnave.bots import read_bots_safe
from agentnave.conversations import Conversations
from agentnave.core import InvocationManager
from agentnave.host import host_session_id
from agentnave.mcp_payloads import BatchStartPayload, NotStartedPayload, TaskStartPayload
from agentnave.mcp_runtime import (
    ManagerSessionId,
    Runtime,
    _conversations,
    _manager,
    _pending_worker_asks,
)
from agentnave.members import read_members
from agentnave.model_display import readable_model_name, split_model_and_effort
from agentnave.models import InvocationListing
from agentnave.naming import UNKNOWN_MODEL, cli_label
from agentnave.native_prompts import NativePrompt
from agentnave.timeline import public_text

RUN_CARD_RESOURCE_URI = "ui://agn/run-card.html"
RUN_CARD_MIME_TYPE = "text/html;profile=mcp-app"
RUN_CARD_RESOURCE_META: dict[str, Any] = {
    "ui": {
        "prefersBorder": False,
        "csp": {
            "connectDomains": [],
            "resourceDomains": [],
        },
    }
}

_TOKEN_PREFIX = "agnc1."
_TOKEN_VERSION = 1
_BOOT_ID = secrets.token_hex(6)
_TOKEN_SECRET = secrets.token_bytes(32)
_MAX_STEPS = 8
_MAX_TEXT = 220
_MAX_CONTEXT = 320
_MAX_NOTE = 200
_MAX_TOKEN_ERR = 120
_MAX_PERMISSION_DETAIL = 4000
_MAX_QUESTION_LEN = 1000
_MAX_OPTION_LEN = 200
_CONFIRMING_MODEL = "正在确认模型"
_TERMINAL_CARD_STATUSES = frozenset(
    {"done", "failed", "blocked", "cancelled", "not_started", "disconnected"}
)

type CardWorkerStatus = Literal[
    "running", "waiting", "done", "failed", "blocked", "cancelled", "not_started", "disconnected"
]
type CardStatus = Literal[
    "running", "waiting", "done", "failed", "blocked", "cancelled", "disconnected"
]

_ACCOUNT_DIR_RE = re.compile(
    r"(?:~|[A-Za-z]:[\\/][^\s'\"`<>|]*|/(?:Users|home|private/var|var|tmp)[^\s'\"`<>|]*)[\\/]\.agentnave-accounts(?:[\\/][^\s'\"`<>|]*)?",
    re.IGNORECASE,
)
_HOME_PATH_RE = re.compile(
    r"(?:[A-Za-z]:\\Users\\[^\s'\"`<>|]+|/(?:Users|home)/[^\s'\"`<>|]+|~/\.agentnave[^\s'\"`<>|]*)",
    re.IGNORECASE,
)


def run_card_html() -> str:
    """Return the self-contained MCP Apps HTML document for the AGN run card."""
    return Path(__file__).with_name("run_card.html").read_text(encoding="utf-8")


def _b64_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64_decode(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _sign_token(payload: dict[str, Any]) -> str:
    body = _b64_encode(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
    mac = hmac.new(_TOKEN_SECRET, body.encode("ascii"), hashlib.sha256).digest()[:16]
    return f"{_TOKEN_PREFIX}{body}.{_b64_encode(mac)}"


def _verify_token(
    token: str,
) -> tuple[dict[str, Any] | None, Literal["ok", "restarted", "invalid"]]:
    if not token.startswith(_TOKEN_PREFIX):
        return None, "invalid"
    rest = token.removeprefix(_TOKEN_PREFIX)
    body, sep, sig = rest.partition(".")
    if not sep or not body or not sig:
        return None, "invalid"
    try:
        raw_body = _b64_decode(body)
        raw_sig = _b64_decode(sig)
        parsed = json.loads(raw_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, "invalid"
    if not isinstance(parsed, dict):
        return None, "invalid"
    data = cast(dict[str, Any], parsed)
    if data.get("v") != _TOKEN_VERSION or not isinstance(data.get("i"), list):
        return None, "invalid"
    if data.get("b") != _BOOT_ID:
        return None, "restarted"
    expected = hmac.new(_TOKEN_SECRET, body.encode("ascii"), hashlib.sha256).digest()[:16]
    if not hmac.compare_digest(raw_sig, expected):
        return None, "invalid"
    return data, "ok"


def _clip(text: str, limit: int = _MAX_TEXT) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


def _redact_paths(text: str) -> str:
    if not text:
        return ""
    masked = _ACCOUNT_DIR_RE.sub("[账号目录]", text)
    return _HOME_PATH_RE.sub("[本地路径]", masked)


def _clean_text(
    manager: InvocationManager | None, invocation_id: str | None, text: str, limit: int = _MAX_TEXT
) -> str:
    if not text:
        return ""
    safe = (
        manager.sanitize_text(invocation_id, text)
        if manager is not None and invocation_id is not None
        else public_text(text, ())
    )
    return _clip(_redact_paths(safe), limit)


def _summarize_not_started_error(code: str, raw_msg: str) -> str:
    """Summarize a not_started reason for A1 without leaking provider slugs, account handles, or paths."""
    lowered = f"{code} {raw_msg}".lower()
    if code == "native_seat":
        return "由当前宿主自带子代理执行"
    if "frozen" in lowered or "cooldown" in lowered or "quota" in lowered:
        return "所选成员当前处于冷却或配额受限，未能启动"
    if "not registered" in lowered or "unknown account" in lowered or "account" in lowered:
        return "指定账号不可用，未能启动"
    if "not installed" in lowered or "executable" in lowered:
        return "所选运行环境不可用，未能启动"
    return "配置或参数不可用，未能启动"


def _known_provider_models(provider: str) -> tuple[str, ...]:
    try:
        document = read_members()
    except ValueError:
        return ()
    if document is None:
        return ()
    for key, cli in document.clis.items():
        if key == provider:
            return tuple(cli.models.keys())
    return ()


def _safe_account_display(provider: str, account: str | None, account_label: str | None) -> str:
    """User-configured display name or safe alias for expanded timeline view only; never secrets."""
    if account is None:
        return accounts.default_label_of(provider) or "默认账号"
    label = account_label or accounts.label_of(account) or account
    return _clip(public_text(label, ()), 48)


def _bot_display_name(bot_id: str | None) -> str | None:
    if not bot_id:
        return None
    doc, _err = read_bots_safe()
    if doc is not None:
        for item in doc.bots:
            if item.id == bot_id:
                return _clip(public_text(item.name or item.id, ()), 40)
    return _clip(public_text(bot_id, ()), 40)


def _safe_title(explicit_title: str | None, roles: Sequence[str], count: int) -> str:
    """Build a safe card title without ever rendering raw prompt text or secrets."""
    if explicit_title and explicit_title.strip():
        cleaned = _clip(public_text(explicit_title.strip(), ()), 64)
        if cleaned:
            return cleaned
    named = [role for role in roles if role]
    if named:
        summary = " · ".join(named[:3])
        if len(named) > 3:
            summary += f" 等 {len(named)} 项"
        return _clip(summary, 64)
    return "单人任务" if count == 1 else f"并行任务（{count} 路）"


def _model_fields(
    provider: str,
    requested_model: str | None,
    reported_model: str | None,
    requested_effort: str | None,
    reported_effort: str | None,
    *,
    running: bool = False,
) -> dict[str, Any]:
    raw_model = (reported_model or requested_model or "").strip()
    source: Literal["native", "requested", "unknown"] = (
        "native" if reported_model else "requested" if requested_model else "unknown"
    )
    raw_effort = reported_effort or requested_effort
    if not raw_model:
        return {
            "model_name": _CONFIRMING_MODEL if running else UNKNOWN_MODEL,
            "model_id": "",
            "model_source": "unknown",
            "effort": raw_effort,
        }
    known = _known_provider_models(provider) if provider == "antigravity" else ()
    base_model, effort = split_model_and_effort(provider, raw_model, raw_effort, known_models=known)
    return {
        "model_name": readable_model_name(base_model),
        "model_id": base_model,
        "model_source": source,
        "effort": effort,
    }


def _describe_doing(
    manager: InvocationManager,
    invocation_id: str,
    doing: str | None,
    activity_kind: str | None,
    tool_name: str | None,
) -> str:
    if tool_name:
        safe_tool = _clean_text(manager, invocation_id, tool_name, 80)
        return f"正在调用 {safe_tool}" if safe_tool else "正在执行工具"
    if doing:
        if doing.startswith("tool:"):
            safe_tool = _clean_text(manager, invocation_id, doing.removeprefix("tool:"), 80)
            return f"正在调用 {safe_tool}" if safe_tool else "正在执行工具"
        labels = {
            "thinking": "正在思考",
            "writing": "正在输出进展",
            "retrying": "正在重试",
            "waiting_prompt": "等待原生确认",
        }
        if doing in labels:
            return labels[doing]
    if activity_kind == "tool":
        return "正在执行工具"
    if activity_kind == "message":
        return "正在输出进展"
    return "正在运行…"


def _format_prompt_summary(
    manager: InvocationManager, invocation_id: str, prompt: NativePrompt
) -> dict[str, Any]:
    if prompt.kind == "question":
        can_reply_prompt = True
        blocked_reason = ""
        if not prompt.questions:
            can_reply_prompt = False
            blocked_reason = "未收到可填写的问题列表，请在主对话中答复"
        elif len(prompt.questions) > 4:
            can_reply_prompt = False
            blocked_reason = "问题数量较多（超过 4 题），请在主对话中答复"

        questions: list[dict[str, Any]] = []
        first_question = ""
        for raw_q in prompt.questions[:4]:
            raw_q_str = str(raw_q.get("question") or "")
            if not raw_q_str.strip():
                can_reply_prompt = False
                blocked_reason = blocked_reason or "题目格式异常，请在主对话中答复"
                continue
            safe_q = manager.sanitize_text(invocation_id, raw_q_str)
            if safe_q != raw_q_str or len(raw_q_str) > _MAX_QUESTION_LEN:
                can_reply_prompt = False
                blocked_reason = blocked_reason or "题目过长或包含受限信息，请在主对话中答复"
            display_q = (
                safe_q
                if len(safe_q) <= _MAX_QUESTION_LEN
                else safe_q[: _MAX_QUESTION_LEN - 1].rstrip() + "…"
            )
            if not first_question:
                first_question = _clip(safe_q, _MAX_TEXT)

            raw_opts = raw_q.get("options")
            options: list[dict[str, str]] = []
            if isinstance(raw_opts, list):
                opts_list = cast(list[object], raw_opts)
                if len(opts_list) > 8:
                    can_reply_prompt = False
                    blocked_reason = blocked_reason or "选项较多（超过 8 项），请在主对话中答复"
                for opt in opts_list[:8]:
                    if isinstance(opt, dict):
                        opt_d = cast(dict[str, object], opt)
                        raw_label = str(opt_d.get("label") or "")
                        raw_desc = str(opt_d.get("description") or "")
                    elif isinstance(opt, str):
                        raw_label = opt
                        raw_desc = ""
                    else:
                        continue
                    if not raw_label.strip():
                        continue
                    safe_label = manager.sanitize_text(invocation_id, raw_label)
                    if safe_label != raw_label or len(raw_label) > _MAX_OPTION_LEN:
                        can_reply_prompt = False
                        blocked_reason = (
                            blocked_reason or "选项过长或包含受限信息，请在主对话中答复"
                        )
                    if (
                        bool(raw_q.get("multiSelect") or raw_q.get("multi_select"))
                        and "," in raw_label
                    ):
                        can_reply_prompt = False
                        blocked_reason = blocked_reason or "多选项包含逗号，请在主对话中答复"
                    display_label = (
                        safe_label
                        if len(safe_label) <= _MAX_OPTION_LEN
                        else safe_label[: _MAX_OPTION_LEN - 1].rstrip() + "…"
                    )
                    desc = _clean_text(manager, invocation_id, raw_desc, 180)
                    options.append(
                        {
                            "label": display_label,
                            "value": raw_label if safe_label == raw_label else display_label,
                            "description": desc,
                        }
                    )
            questions.append(
                {
                    "question": display_q,
                    "answer_key": raw_q_str if safe_q == raw_q_str else "",
                    "header": _clean_text(
                        manager, invocation_id, str(raw_q.get("header") or ""), 60
                    ),
                    "multi_select": bool(raw_q.get("multiSelect") or raw_q.get("multi_select")),
                    "allow_custom": bool(raw_q.get("allowCustomAnswer", True)),
                    "options": options,
                }
            )
        if not questions:
            can_reply_prompt = False
            blocked_reason = blocked_reason or "未收到可填写的问题列表，请在主对话中答复"
        return {
            "kind": "native_question",
            "prompt_id": prompt.prompt_id,
            "question": first_question or "子代理需要你确认问题",
            "questions": questions,
            "can_reply_prompt": can_reply_prompt,
            "reply_blocked_reason": blocked_reason,
        }
    tool_name = _clean_text(manager, invocation_id, prompt.tool_name or "工具", 80)
    raw_input = prompt.tool_input or ""
    safe_detail = manager.sanitize_text(invocation_id, raw_input)
    # NativePrompt.__post_init__ truncates tool_input at 4000 chars; treat >=4000 as possibly truncated.
    detail_truncated = len(raw_input) >= _MAX_PERMISSION_DETAIL
    return {
        "kind": "native_permission",
        "prompt_id": prompt.prompt_id,
        "tool_name": tool_name,
        "question": f"请求权限：{tool_name}",
        "detail": safe_detail,
        "detail_truncated": detail_truncated,
        "can_reply_prompt": True,
        "reply_blocked_reason": "",
    }


def _collect_steps(
    manager: InvocationManager,
    invocation_id: str,
    heads: Sequence[str],
    recent_tools: Sequence[str],
    milestone: Mapping[str, object] | None,
    *,
    error_message: str | None = None,
    cancelled: bool = False,
) -> list[str]:
    steps: list[str] = []

    def add(item: str) -> None:
        cleaned = _clean_text(manager, invocation_id, item, _MAX_TEXT)
        if cleaned and (not steps or steps[-1] != cleaned):
            steps.append(cleaned)

    for head in heads:
        add(head)
    if milestone and isinstance(summary := milestone.get("summary"), str):
        add(summary)
    if len(steps) < 3:
        for tool in recent_tools[-4:]:
            add(f"调用工具：{tool}")
    if cancelled:
        add("任务已取消")
    elif error_message:
        add(error_message)
    return steps[-_MAX_STEPS:]


def _latest_delivered_steer(manager: InvocationManager, invocation_id: str) -> str:
    for entry in reversed(manager.steer_audit(invocation_id)):
        if entry.get("delivery_status") == "delivered_to_runtime":
            raw = entry.get("message_preview") or entry.get("message")
            if isinstance(raw, str) and raw.strip():
                return _clean_text(manager, invocation_id, raw, _MAX_NOTE)
    return ""


def _can_steer_invocation(
    conversations: Conversations,
    invocation_id: str,
    *,
    has_pending_prompt: bool,
    session_bound: bool,
) -> bool:
    if not session_bound or has_pending_prompt:
        return False
    # Only offer live steer in the card when the running CLI truly supports mid-turn steer
    # (never show a live-steer control that would cancel and restart the turn).
    if not conversations.manager.supports_steer(invocation_id):
        return False
    if runtime.meetings_only_refusal("send_to_agent", mode="steer") is not None:
        return False
    if conversations.collab.swarm.is_child(invocation_id):
        return False
    task = conversations._invoked_task(invocation_id)  # pyright: ignore[reportPrivateUsage]
    return not (task is not None and task.bot_memory_mode == "import")


def _resolve_followed_invocation_id(
    conversations: Conversations,
    invocation_id: str,
    owners: Mapping[str, str | None],
    token_ws: object,
) -> tuple[str, bool]:
    """Follow non-destructive continuation links (e.g. queued turns / restarted steers)
    within the same workspace, surviving wait() popping collab.continuations."""
    cur = invocation_id
    seen: set[str] = {cur}
    for _ in range(16):
        nxt = conversations.collab.continuation_next(cur)
        if not isinstance(nxt, str) or not nxt or nxt in seen:
            break
        if token_ws is not None and owners.get(nxt) != token_ws:
            break
        seen.add(nxt)
        cur = nxt
    transitioning = conversations.collab.is_continuing(cur)
    return cur, transitioning


def _build_disconnected_worker(index: int, role: str) -> dict[str, Any]:
    return {
        "id": f"disconnected-{index}",
        "invocation_id": None,
        "status": "disconnected",
        "raw_status": "disconnected",
        "model_name": UNKNOWN_MODEL,
        "model_id": "",
        "model_source": "unknown",
        "effort": None,
        "fast": False,
        "role": role or f"成员 {index + 1}",
        "start_offset_ms": 0,
        "elapsed_ms": 0,
        "action": "该成员运行态已失效",
        "steps": ["该成员运行态已失效或被清理，无法继续刷新"],
        "note": "",
        "can_steer": False,
        "can_cancel": False,
        "timeline_meta": {
            "platform": "未知",
            "account": "",
        },
    }


def _build_not_started_worker(index: int, entry: Mapping[str, Any]) -> dict[str, Any]:
    provider = str(entry.get("p") or "")
    model = str(entry.get("mo") or "") or None
    effort = str(entry.get("ef") or "") or None
    role = str(entry.get("r") or f"成员 {index + 1}")
    code = str(entry.get("c") or "not_started")
    msg = _clip(public_text(str(entry.get("m") or "未启动"), ()), _MAX_TEXT)
    mf = (
        _model_fields(provider, model, None, effort, None)
        if provider
        else {
            "model_name": UNKNOWN_MODEL,
            "model_id": "",
            "model_source": "unknown",
            "effort": effort,
        }
    )
    return {
        "id": f"not-started-{index}",
        "invocation_id": None,
        "status": "not_started",
        "raw_status": "not_started",
        "model_name": mf["model_name"],
        "model_id": mf["model_id"],
        "model_source": mf["model_source"],
        "effort": mf["effort"],
        "fast": False,
        "role": role,
        "start_offset_ms": 0,
        "elapsed_ms": 0,
        "action": msg,
        "steps": [msg] if msg else [],
        "note": "",
        "error_code": code,
        "can_steer": False,
        "can_cancel": False,
        "timeline_meta": {
            "platform": cli_label(provider) if provider else "未分配",
            "account": str(entry.get("ac") or ""),
        },
    }


def _collect_waiting_items(
    manager: InvocationManager,
    conversations: Conversations,
    invocation_id: str,
    *,
    worker_label: str,
    role: str,
    prompts: Sequence[NativePrompt],
    asks: Sequence[Mapping[str, object]],
    session_bound: bool,
    has_explicit_session: bool,
) -> list[dict[str, Any]]:
    waiting_items: list[dict[str, Any]] = []
    for ask in asks:
        ask_id = str(ask.get("ask_id") or "")
        if not ask_id:
            continue
        raw_q = str(ask.get("question") or "")
        raw_ctx = str(ask.get("context") or "")
        safe_q = manager.sanitize_text(invocation_id, raw_q)
        safe_ctx = manager.sanitize_text(invocation_id, raw_ctx)
        # Keep normal repo/user paths intact in worker_ask modals so users never approve blind;
        # only mask account directories, and block card reply if masked or truncated.
        acct_masked = bool(_ACCOUNT_DIR_RE.search(safe_q) or _ACCOUNT_DIR_RE.search(safe_ctx))
        modal_q_full = _ACCOUNT_DIR_RE.sub("[账号目录]", safe_q)
        modal_ctx_full = _ACCOUNT_DIR_RE.sub("[账号目录]", safe_ctx)
        truncated = (
            len(modal_q_full) > _MAX_PERMISSION_DETAIL
            or len(modal_ctx_full) > _MAX_PERMISSION_DETAIL
        )
        modal_q = (
            modal_q_full[: _MAX_PERMISSION_DETAIL - 1].rstrip() + "…"
            if len(modal_q_full) > _MAX_PERMISSION_DETAIL
            else modal_q_full
        )
        modal_ctx = (
            modal_ctx_full[: _MAX_PERMISSION_DETAIL - 1].rstrip() + "…"
            if len(modal_ctx_full) > _MAX_PERMISSION_DETAIL
            else modal_ctx_full
        )
        ask_blocked = acct_masked or truncated
        ask_reason = ""
        if ask_blocked:
            ask_reason = "提问内容过长或含受限目录，请在主对话中答复"
        elif not session_bound:
            ask_reason = "当前会话未绑定显式标识，请在主对话中答复"
        waiting_items.append(
            {
                "kind": "worker_ask",
                "invocation_id": invocation_id,
                "worker_label": worker_label,
                "role": role,
                "ask_id": ask_id,
                "question": _clip(modal_q, _MAX_TEXT) or "子代理等待你的答复",
                "modal_question": modal_q or "请回复子代理的问题",
                "context": modal_ctx,
                "can_reply": session_bound and not ask_blocked,
                "reply_blocked_reason": ask_reason,
            }
        )
    for prompt in prompts:
        formatted = _format_prompt_summary(manager, invocation_id, prompt)
        can_reply_prompt = bool(formatted.pop("can_reply_prompt", True))
        blocked_reason = str(formatted.get("reply_blocked_reason") or "")
        if not has_explicit_session and not blocked_reason:
            blocked_reason = "当前会话未绑定显式标识，请在主对话中答复"
        formatted.update(
            invocation_id=invocation_id,
            worker_label=worker_label,
            role=role,
            # answer_prompt requires explicit manager_session_id in its public MCP schema.
            can_reply=has_explicit_session and can_reply_prompt,
            reply_blocked_reason=blocked_reason,
        )
        waiting_items.append(formatted)
    return waiting_items


def _resolve_worker_action(
    manager: InvocationManager,
    invocation_id: str,
    *,
    status: CardWorkerStatus,
    waiting_items: Sequence[Mapping[str, Any]],
    heads: Sequence[str],
    milestone: Mapping[str, object] | None,
    doing: str | None,
    activity_kind: str | None,
    tool_name: str | None,
    error_message: str | None,
) -> str:
    if waiting_items:
        return f"等待答复：{waiting_items[0]['question']}"
    if status == "cancelled":
        return error_message or "已取消"
    if status in ("failed", "blocked"):
        return error_message or ("执行受阻" if status == "blocked" else "执行失败")
    if milestone and isinstance(summary := milestone.get("summary"), str) and summary.strip():
        return _clean_text(manager, invocation_id, summary, _MAX_TEXT)
    if heads:
        return _clean_text(manager, invocation_id, heads[-1], _MAX_TEXT)
    if status == "done":
        return "已完成"
    return _describe_doing(manager, invocation_id, doing, activity_kind, tool_name)


def _build_live_worker(
    manager: InvocationManager,
    conversations: Conversations,
    invocation_id: str,
    listing: InvocationListing,
    *,
    index: int,
    fallback_role: str,
    batch_started_ms: int,
    session_bound: bool,
    has_explicit_session: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    snapshot = manager.snapshot(invocation_id)
    task = conversations._invoked_task(invocation_id)  # pyright: ignore[reportPrivateUsage]
    provider = task.provider if task is not None else listing.provider
    reported_model = manager.reported_model(invocation_id) or (
        task.reported_model if task is not None else None
    )
    mf = _model_fields(
        provider,
        (task.model or None) if task is not None else None,
        reported_model,
        task.effort if task is not None else None,
        manager.reported_effort(invocation_id),
        running=listing.status is None,
    )
    role_raw = (
        (task.role if task is not None and task.role else None)
        or (_bot_display_name(task.bot) if task is not None and task.bot else None)
        or fallback_role
        or f"成员 {index + 1}"
    )
    role = _clean_text(manager, invocation_id, role_raw, 48)
    account_text = _safe_account_display(
        provider,
        task.account if task is not None else None,
        task.account_label if task is not None else None,
    )
    started_ms = manager.started_wall_ms(invocation_id)
    start_offset_ms = max(0, (started_ms - batch_started_ms) if started_ms is not None else 0)
    elapsed_ms = max(0, int(listing.elapsed_ms))

    # Read-only inspection of pending prompts & worker asks: never mark notified or consume wait.
    prompts = manager.pending_prompts(invocation_id) if listing.status is None else []
    asks = (
        _pending_worker_asks(conversations, invocation_id, mark_notified=False)
        if listing.status is None
        else []
    )
    worker_label = mf["model_name"] if mf["model_source"] != "unknown" else role
    waiting_items = _collect_waiting_items(
        manager,
        conversations,
        invocation_id,
        worker_label=worker_label,
        role=role,
        prompts=prompts,
        asks=asks,
        session_bound=session_bound,
        has_explicit_session=has_explicit_session,
    )
    raw_status = listing.status.value if listing.status is not None else "running"
    status_map: dict[str, CardWorkerStatus] = {
        "succeeded": "done",
        "failed": "failed",
        "blocked": "blocked",
        "cancelled": "cancelled",
    }
    status: CardWorkerStatus = (
        ("waiting" if waiting_items else "running")
        if listing.status is None
        else status_map.get(raw_status, "cancelled")
    )
    heads, _ = manager.public_progress(invocation_id)
    doing, _ = manager.progress(invocation_id)
    recent_tools = manager.recent_tools(invocation_id)
    milestone = conversations.collab.sidecar.latest_milestone(invocation_id)
    error_message = (
        _clean_text(manager, invocation_id, listing.error.message, _MAX_TEXT)
        if listing.error is not None and listing.error.message
        else None
    )
    act = snapshot.last_activity
    action = _resolve_worker_action(
        manager,
        invocation_id,
        status=status,
        waiting_items=waiting_items,
        heads=heads,
        milestone=milestone,
        doing=doing,
        activity_kind=act.kind if act is not None else None,
        tool_name=act.tool_name if act is not None else None,
        error_message=error_message,
    )
    steps = _collect_steps(
        manager,
        invocation_id,
        heads,
        recent_tools,
        milestone,
        error_message=error_message,
        cancelled=status == "cancelled",
    )
    can_steer = status in ("running", "waiting") and _can_steer_invocation(
        conversations,
        invocation_id,
        has_pending_prompt=bool(prompts),
        session_bound=session_bound,
    )
    worker: dict[str, Any] = {
        "id": invocation_id,
        "invocation_id": invocation_id,
        "status": status,
        "raw_status": raw_status,
        "model_name": mf["model_name"],
        "model_id": mf["model_id"],
        "model_source": mf["model_source"],
        "effort": mf["effort"],
        "fast": bool(task.fast) if task is not None and task.fast else False,
        "role": role,
        "start_offset_ms": start_offset_ms,
        "elapsed_ms": elapsed_ms,
        "action": _clip(action, _MAX_TEXT),
        "steps": steps,
        "note": _latest_delivered_steer(manager, invocation_id),
        "can_steer": can_steer,
        "can_cancel": status in ("running", "waiting"),
        "timeline_meta": {
            "platform": cli_label(provider),
            "account": account_text,
        },
    }
    if listing.error is not None:
        worker["error_code"] = listing.error.code
    return worker, waiting_items


def _summarize_card(
    *,
    token: str,
    title: str,
    started_ms: int,
    workers: list[dict[str, Any]],
    waiting: list[dict[str, Any]],
    session_bound: bool,
    has_explicit_session: bool,
) -> dict[str, Any]:
    done_count = sum(1 for w in workers if w["status"] == "done")
    active_count = sum(1 for w in workers if w["status"] in ("running", "waiting"))
    terminal = active_count == 0
    if waiting:
        card_status: CardStatus = "waiting"
    elif active_count > 0:
        card_status = "running"
    elif all(w["status"] == "done" for w in workers) and workers:
        card_status = "done"
    elif any(w["status"] == "disconnected" for w in workers):
        card_status = "disconnected"
    elif any(w["status"] == "blocked" for w in workers):
        card_status = "blocked"
    elif any(w["status"] in ("failed", "not_started") for w in workers):
        card_status = "failed"
    else:
        card_status = "cancelled"

    now_ms = int(time.time() * 1000)
    max_worker_end = max(
        (int(w["start_offset_ms"]) + int(w["elapsed_ms"]) for w in workers),
        default=0,
    )
    elapsed_ms = max_worker_end if terminal else max(0, now_ms - started_ms, max_worker_end)
    return {
        "version": _TOKEN_VERSION,
        "token": token,
        "title": title,
        "status": card_status,
        "terminal": terminal,
        "started_ms": started_ms,
        "elapsed_ms": elapsed_ms,
        "batch_size": len(workers),
        "done_count": done_count,
        "active_count": active_count,
        "actions": {
            "can_cancel": any(bool(w["can_cancel"]) for w in workers),
            "session_bound": session_bound,
            "can_answer_prompt": has_explicit_session,
        },
        "waiting": waiting,
        "workers": workers,
    }


def _token_entry_from_item(
    item: TaskStartPayload | NotStartedPayload,
    index: int,
    fallback_role: str | None,
) -> dict[str, Any]:
    role = _clip(public_text(fallback_role or "", ()), 48) if fallback_role else ""
    if "invocation_id" in item:
        return {"id": item["invocation_id"], "r": role}
    err = item.get("error")
    code = str(err["code"]) if err else str(item.get("reason") or "not_started")
    raw_msg = str(err["message"]) if err else str(item.get("message") or "未启动")
    entry: dict[str, Any] = {
        "ns": True,
        "r": role or f"成员 {index + 1}",
        "c": _clip(code, 48),
        "m": _summarize_not_started_error(code, raw_msg),
    }
    if provider := item.get("provider"):
        entry["p"] = str(provider)
        account = item.get("account")
        entry["ac"] = _safe_account_display(str(provider), str(account) if account else None, None)
    if model := item.get("model"):
        entry["mo"] = str(model)
    if effort := item.get("effort"):
        entry["ef"] = str(effort)
    return entry


def build_initial_run_card(
    ctx: Context[Runtime],
    *,
    payload: TaskStartPayload | BatchStartPayload,
    roles: Sequence[str | None],
    explicit_title: str | None,
    manager_session_id: str | None,
) -> dict[str, Any]:
    """Build the initial MCP Apps run-card payload and signed scope token for start_agent(wait=false)."""
    conversations = _conversations(ctx)
    manager = _manager(ctx)
    items: Sequence[TaskStartPayload | NotStartedPayload] = payload.get("results", [payload])
    workspace_id = conversations.workspace_id(manager_session_id)
    now_ms = int(time.time() * 1000)
    started_candidates = [
        ts
        for item in items
        if "invocation_id" in item
        and (ts := manager.started_wall_ms(item["invocation_id"])) is not None
    ]
    batch_started_ms = min(started_candidates, default=now_ms)
    token_items = [
        _token_entry_from_item(item, idx, roles[idx] if idx < len(roles) else None)
        for idx, item in enumerate(items)
    ]
    display_roles = [_clip(public_text(r, ()), 48) for r in roles if r and r.strip()]
    title = _safe_title(explicit_title, display_roles, len(items))
    has_explicit_session = bool(manager_session_id and manager_session_id.strip())
    token_payload: dict[str, Any] = {
        "v": _TOKEN_VERSION,
        "b": _BOOT_ID,
        "w": workspace_id,
        "t": title,
        "s": batch_started_ms,
        "e": has_explicit_session,
        "i": token_items,
    }
    token = _sign_token(token_payload)
    card = _render_card_from_token_data(
        manager,
        conversations,
        token=token,
        data=token_payload,
        caller_explicit_session=has_explicit_session,
    )
    return card


def _render_card_from_token_data(
    manager: InvocationManager,
    conversations: Conversations,
    *,
    token: str,
    data: Mapping[str, Any],
    caller_explicit_session: bool,
) -> dict[str, Any]:
    token_ws = data.get("w")
    title = str(data.get("t") or "并行任务")
    started_ms = int(data.get("s") or int(time.time() * 1000))
    has_explicit_session = bool(data.get("e")) or caller_explicit_session
    session_bound = has_explicit_session or bool((host_session_id(runtime.HOST) or "").strip())
    owners = conversations.invocation_workspaces()
    listings = {item.invocation_id: item for item in manager.list_invocations()}

    workers: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []
    missing_live = 0
    expected_live = 0

    for idx, raw_entry in enumerate(cast(list[Any], data.get("i") or [])):
        if not isinstance(raw_entry, dict):
            continue
        entry = cast(dict[str, Any], raw_entry)
        if entry.get("ns"):
            workers.append(_build_not_started_worker(idx, entry))
            continue
        inv_id = entry.get("id")
        if not isinstance(inv_id, str) or not inv_id:
            continue
        expected_live += 1
        followed_id, restarting = _resolve_followed_invocation_id(
            conversations, inv_id, owners, token_ws
        )
        # Enforce strict workspace isolation: never project an invocation belonging to another supervisor.
        owner_ws = owners.get(followed_id)
        if token_ws is not None and owner_ws != token_ws:
            missing_live += 1
            workers.append(_build_disconnected_worker(idx, str(entry.get("r") or "")))
            continue
        listing = listings.get(followed_id)
        if listing is None:
            missing_live += 1
            workers.append(_build_disconnected_worker(idx, str(entry.get("r") or "")))
            continue
        try:
            worker, w_items = _build_live_worker(
                manager,
                conversations,
                followed_id,
                listing,
                index=idx,
                fallback_role=str(entry.get("r") or ""),
                batch_started_ms=started_ms,
                session_bound=session_bound,
                has_explicit_session=has_explicit_session,
            )
        except KeyError:
            missing_live += 1
            workers.append(_build_disconnected_worker(idx, str(entry.get("r") or "")))
            continue
        if restarting and worker["status"] in ("done", "cancelled"):
            worker["status"] = "running"
            worker["raw_status"] = "transitioning"
            worker["action"] = "正在启动下一回合…"
            worker["can_steer"] = False
            worker["can_cancel"] = False
        workers.append(worker)
        waiting.extend(w_items)

    if expected_live > 0 and missing_live == expected_live:
        return {
            "version": _TOKEN_VERSION,
            "token": token,
            "title": title,
            "status": "disconnected",
            "reason": "invocations_expired",
            "message": "该批次运行态已失效或服务已重启，无法继续刷新。",
            "terminal": True,
            "started_ms": started_ms,
            "elapsed_ms": 0,
            "batch_size": expected_live,
            "done_count": 0,
            "active_count": 0,
            "actions": {"can_cancel": False, "session_bound": False, "can_answer_prompt": False},
            "waiting": [],
            "workers": [],
        }

    return _summarize_card(
        token=token,
        title=title,
        started_ms=started_ms,
        workers=workers,
        waiting=waiting,
        session_bound=session_bound,
        has_explicit_session=has_explicit_session,
    )


async def run_card_state(
    token: Annotated[
        str,
        Field(min_length=8, max_length=8192, description="Signed run-card token from start_agent."),
    ],
    manager_session_id: ManagerSessionId = None,
    *,
    ctx: Context[Runtime],
) -> dict[str, Any]:
    """App-only: read-only, non-consuming status refresh for an active AGN run card.
    Supervisors must not call this tool directly; use wait to receive results.
    """
    data, verdict = _verify_token(token)
    if verdict == "invalid":
        raise ToolError("Invalid run card token.")
    if verdict == "restarted" or data is None:
        return {
            "version": _TOKEN_VERSION,
            "token": token,
            "title": "AGN 运行卡片",
            "status": "disconnected",
            "reason": "server_restarted",
            "message": "AgentNave 服务已重启，无法继续刷新该批次的实时状态。",
            "terminal": True,
            "started_ms": 0,
            "elapsed_ms": 0,
            "batch_size": 0,
            "done_count": 0,
            "active_count": 0,
            "actions": {"can_cancel": False, "session_bound": False, "can_answer_prompt": False},
            "waiting": [],
            "workers": [],
        }
    conversations = _conversations(ctx)
    token_ws = data.get("w")
    explicit_session = bool(manager_session_id and manager_session_id.strip())
    caller_ws = (
        conversations.workspace_id(manager_session_id)
        if explicit_session or (host_session_id(runtime.HOST) or "").strip()
        else None
    )
    if token_ws is not None and caller_ws is not None and caller_ws != token_ws:
        raise ToolError("Run card token does not belong to this workspace.")
    return _render_card_from_token_data(
        _manager(ctx),
        conversations,
        token=token,
        data=data,
        caller_explicit_session=explicit_session,
    )


def verify_card_cancel_scope(
    ctx: Context[Runtime],
    token: str,
    invocation_id: str,
    manager_session_id: str | None,
) -> None:
    """Validate that a card-triggered cancel targets an invocation in this card and workspace."""
    data, verdict = _verify_token(token)
    if verdict == "restarted" or data is None:
        if verdict == "restarted":
            raise ToolError("AgentNave server restarted; this run card can no longer cancel tasks.")
        raise ToolError("Invalid run card token.")
    conversations = _conversations(ctx)
    token_ws = data.get("w")
    explicit_session = bool(manager_session_id and manager_session_id.strip())
    caller_ws = (
        conversations.workspace_id(manager_session_id)
        if explicit_session or (host_session_id(runtime.HOST) or "").strip()
        else None
    )
    if token_ws is not None and caller_ws is not None and caller_ws != token_ws:
        raise ToolError("Run card token does not belong to this workspace.")
    owners = conversations.invocation_workspaces()
    allowed: set[str] = set()
    for raw_entry in cast(list[Any], data.get("i") or []):
        if not isinstance(raw_entry, dict):
            continue
        entry = cast(dict[str, Any], raw_entry)
        if entry.get("ns"):
            continue
        inv = entry.get("id")
        if not isinstance(inv, str) or not inv:
            continue
        followed, _ = _resolve_followed_invocation_id(conversations, inv, owners, token_ws)
        if token_ws is None or owners.get(inv) == token_ws:
            allowed.add(inv)
        if token_ws is None or owners.get(followed) == token_ws:
            allowed.add(followed)
    if invocation_id not in allowed:
        raise ToolError("Invocation does not belong to this run card.")
