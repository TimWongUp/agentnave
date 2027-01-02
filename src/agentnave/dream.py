"""Dream execution channel and general-memory closed loop (ADR-0152 §5, ADR-0153).

Called exclusively by the tray App over the private STDIO channel via the hidden
`bot_memory_action` tool (`action="dream_plan"` / `action="dream_run"`).

Design invariants:
- No scheduler, retry loop, or background queue: the tray runs planned items serially and this
  module executes one item once and waits synchronously for settlement.
- Active in-process runs are tracked in `DreamTracker` (wired on `Runtime.dreams`) so
  `list_invocations()["restart_safe"]` and update blockers stay accurate while a run is in flight.
- Preview builds (`AGENTNAVE_PREVIEW`) refuse both planning and running and write nothing.
- General dreaming runs read-only (ADR-0154): the service slices only the new turns after each
  session's watermark, the model returns one JSON proposal per batch, and `general_dream`
  validates and lands it. No working copy, no raw session paths in the prompt.
- The old `score` prefilter is retired: `prefilter` is still accepted but has no effect.
- `run_dream_target` is the shared synchronous execution channel reused by general and specialist
  dreaming without expanding ordinary `start_agent` dispatch. It accepts either a direct
  `(provider, account, model, effort)` target or a legacy local `seat` without fallback/randomization.
"""

from __future__ import annotations

import asyncio
import importlib.resources
import os
import shutil
import tempfile
import uuid
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast, get_args

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError

from agentnave import accounts, provider_health, quota_snapshot
from agentnave.account_limits import AccountCapacityError
from agentnave.adapters import get_adapter
from agentnave.bot_roots import BotAssetsBlocked
from agentnave.bot_seats import lookup_tray_seat_with_access
from agentnave.bots import (
    STEWARD_BOT_ID,
    BotConfig,
    memory_root,
    read_bots,
)
from agentnave.dream_ledger import read_run_record, validate_run_id
from agentnave.dream_rules import read_global_rules_reference
from agentnave.dream_sources import dream_sources
from agentnave.extensions import enabled_extensions, extension_enabled
from agentnave.general_dream import (
    GENERAL_SCOPE,
    DreamPlan,
    apply_pending_ops,
    build_batch_prompt,
    default_window_start,
    has_pending_work,
    settle_batch,
)
from agentnave.general_dream import (
    adopt_proposal as adopt_general_proposal,
)
from agentnave.general_dream import (
    dismiss_proposal as dismiss_general_proposal,
)
from agentnave.general_dream import (
    finish as finish_general_dream,
)
from agentnave.general_dream import (
    prepare as prepare_general_dream,
)
from agentnave.general_dream import (
    undo_run as undo_general_run,
)
from agentnave.host import tray_private_client
from agentnave.members import (
    MemberFileError,
    PermissionFileError,
    ProviderName,
    ReviewSeat,
    apply_member,
    apply_seat,
    orchestration_enabled,
    read_members,
    read_permissions,
    validate_provider_options,
)
from agentnave.models import (
    RETIRED_PROVIDERS,
    InvocationRequest,
    InvocationResult,
    retired_provider_error,
)
from agentnave.specialist_dream import (
    append_specialist_diary,
    finish_specialist_dream,
    plan_specialist_dreams,
    prepare_specialist_dream,
    reconcile_specialist_dream,
    undo_specialist_dream,
)
from agentnave.update_guard import UpdateGuardError, ensure_new_work_allowed

if TYPE_CHECKING:
    from agentnave.mcp_runtime import Runtime

_VALID_PROVIDERS = frozenset(get_args(ProviderName.__value__))
DREAM_ITEM_TIMEOUT_SECONDS = 2 * 60 * 60.0
MAX_LOOKBACK_DAYS = 7
MAX_IDLE_MINUTES = 24 * 60
MAX_MIN_SESSIONS = 50


async def _run_shielded_thread[T](func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run `func` in a worker thread and always wait for it to finish even under repeated
    cancellations, so callers never release file/tracker locks while the worker is still writing."""
    fut: asyncio.Future[T] = asyncio.ensure_future(asyncio.to_thread(func, *args, **kwargs))
    cancelled = False
    while not fut.done():
        try:
            await asyncio.shield(fut)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        with suppress(BaseException):
            fut.result()
        raise asyncio.CancelledError
    return fut.result()


@dataclass(frozen=True, slots=True)
class _DreamTarget:
    provider: ProviderName
    account: str | None
    model: str
    effort: str | None
    seat_name: str | None = None
    seat_choice: ReviewSeat | None = None


class DreamTracker:
    """In-memory tracker for active dream runs; gates `restart_safe()` and prevents overlap."""

    def __init__(self) -> None:
        self._active: dict[tuple[str, str | None, str], str] = {}

    def begin(self, day: str, bot: str | None, scope: str) -> str | None:
        key = (day, bot, scope)
        if key in self._active:
            return None
        token = uuid.uuid4().hex[:12]
        self._active[key] = token
        return token

    def end(self, day: str, bot: str | None, scope: str, token: str) -> None:
        key = (day, bot, scope)
        if self._active.get(key) == token:
            del self._active[key]

    def restart_safe(self) -> bool:
        return not self._active


def _refuse_preview() -> None:
    if os.environ.get("AGENTNAVE_PREVIEW"):
        raise ToolError("预览版禁止执行做梦或写入正式数据。")


def _require_tray_private() -> None:
    if not tray_private_client():
        raise ToolError(
            "dream_plan / dream_run / dream_adopt / dream_dismiss / dream_undo 仅限托盘私有通道调用。"
        )


def _parse_day(day: str | None) -> tuple[str, date]:
    if not isinstance(day, str) or len(day) != 10 or day[4] != "-" or day[7] != "-":
        raise ToolError("day 必须是本地日期 YYYY-MM-DD。")
    try:
        parsed = date.fromisoformat(day)
    except ValueError as exc:
        raise ToolError("day 必须是有效的本地日期 YYYY-MM-DD。") from exc
    return day, parsed


def load_dream_skill() -> str:
    """Load the packaged `agn-dream` SKILL.md (installed wheel or source checkout)."""
    try:
        packaged = importlib.resources.files("agentnave").joinpath(
            "skills", "agn-dream", "SKILL.md"
        )
        if packaged.is_file():
            return packaged.read_text(encoding="utf-8")
    except (FileNotFoundError, ModuleNotFoundError, OSError):
        pass
    repo_skill = Path(__file__).resolve().parents[2] / "skills" / "agn-dream" / "SKILL.md"
    if repo_skill.is_file():
        return repo_skill.read_text(encoding="utf-8")
    raise ToolError("未找到内置的 agn-dream Skill 文件。")


def _validate_dream_seat(seat_name: str) -> ReviewSeat:
    """Validate that `seat_name` is a configured local non-image seat."""
    try:
        seat_cfg, _ = lookup_tray_seat_with_access(seat_name)
    except (MemberFileError, ValueError) as exc:
        raise ToolError(str(exc)) from exc
    # Never randomize or fall back to secondary choices on a legacy dream seat, and never pay for
    # speed: nobody waits for a dream (ADR-0171).
    return seat_cfg.alone().model_copy(update={"fast": False})


def _strip_optional(value: str | None, *, name: str, hint: str) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        raise ToolError(f"{name} 不能为空白；{hint}")
    return cleaned


def _resolve_dream_target(
    *,
    seat: str | None,
    provider: str | None,
    account: str | None,
    model: str | None,
    effort: str | None,
) -> _DreamTarget:
    """Resolve and strictly validate either a direct model target or a legacy `seat` target."""
    has_seat = seat is not None
    has_direct = any(v is not None for v in (provider, account, model, effort))
    if has_seat and has_direct:
        raise ToolError("dream_run 不能同时指定 seat 与直选字段（provider/account/model/effort）。")
    if not has_seat and not has_direct:
        raise ToolError("dream_run 未指定执行目标：请直选本机客户端与模型，或提供存量 seat。")

    if has_seat:
        assert seat is not None
        cleaned_seat = seat.strip()
        if not cleaned_seat:
            raise ToolError("seat 不能为空白。")
        chosen = _validate_dream_seat(cleaned_seat)
        return _DreamTarget(
            provider=chosen.provider,
            account=chosen.account,
            model=chosen.model,
            effort=(chosen.effort or "").strip() or None,
            seat_name=cleaned_seat,
            seat_choice=chosen,
        )

    cleaned_provider = (provider or "").strip().lower()
    if not cleaned_provider:
        raise ToolError("直选做梦必须指定已配置的本机客户端 provider。")
    if cleaned_provider in RETIRED_PROVIDERS:
        raise ToolError(str(retired_provider_error(cleaned_provider)))
    if cleaned_provider not in _VALID_PROVIDERS:
        raise ToolError(f"不支持的本机客户端 provider: {cleaned_provider!r}。")

    cleaned_model = (model or "").strip()
    if not cleaned_model or cleaned_model == "*":
        raise ToolError("直选做梦必须指定具体文本模型 model（不能留空或使用 '*'）。")

    return _DreamTarget(
        provider=cast(ProviderName, cleaned_provider),
        account=_strip_optional(account, name="account", hint="使用默认账号请传 null 或省略。"),
        model=cleaned_model,
        effort=_strip_optional(effort, name="effort", hint="沿用原生默认请传 null 或省略。"),
    )


def _build_dream_request(
    ctx: Context[Runtime],
    *,
    target: _DreamTarget,
    prompt: str,
    cwd: Path,
    access: Literal["read", "write"],
) -> InvocationRequest:
    from agentnave.mcp_runtime import (
        _conversations,
        invocation_request_error,
        task_excluded_providers,
    )

    conversations = _conversations(ctx)
    if not get_adapter(target.provider).is_installed():
        raise ToolError(f"客户端 {target.provider!r} 未安装或不可用，无法执行做梦。")
    try:
        accounts.resolve(target.provider, target.account)
        document = read_members()
        permissions = read_permissions()
    except (MemberFileError, PermissionFileError, ValueError) as exc:
        raise ToolError(str(exc)) from exc

    excluded = accounts.without_host_cli(
        task_excluded_providers(), conversations.host, target.provider, target.account
    )
    if target.seat_choice is not None:
        base_options, seat_applied = apply_seat(target.seat_choice, target.provider, {})
        scenario = not orchestration_enabled(conversations.host)
        seat_selected = True
    else:
        base_options = {"model": target.model}
        if target.effort is not None:
            base_options["effort"] = target.effort
        seat_applied = []
        scenario = False
        seat_selected = False

    try:
        options, _applied = apply_member(
            document,
            "task",
            target.provider,
            base_options,
            excluded,
            permissions=permissions,
            seat=frozenset(seat_applied),
            scenario=scenario,
            seat_selected=seat_selected,
        )
        provider_health.check(
            conversations.root, [(target.provider, target.account, target.model)], resume=False
        )
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    if block := quota_snapshot.blocking(
        conversations.root, target.provider, target.account, target.model
    ):
        raise ToolError(block.reason)

    request = InvocationRequest(
        provider=target.provider,
        prompt=prompt,
        cwd=cwd,
        session_id=None,
        provider_options=options,
        read_only=access == "read",
        account=target.account,
    )
    try:
        validate_provider_options(request)
    except ValueError as exc:
        raise invocation_request_error(target.provider, exc) from exc
    return request


async def run_dream_target(
    ctx: Context[Runtime],
    *,
    target: _DreamTarget,
    prompt: str,
    cwd: Path,
    access: Literal["read", "write"],
    title: str,
    manager_session_id: str | None,
) -> InvocationResult:
    """Run one validated direct model target or legacy local seat once and wait until settled.

    Shared execution channel for general and specialist dreaming. Uses the user's native per-CLI
    permission tier without expanding `start_agent` or allowing caller-supplied permission overrides.
    """
    from agentnave.mcp_runtime import _conversations, _manager

    conversations = _conversations(ctx)
    manager = _manager(ctx)
    request = _build_dream_request(ctx, target=target, prompt=prompt, cwd=cwd, access=access)
    request = await conversations.probe_launch(request)
    try:
        started = conversations.start_task(
            request,
            title,
            None,
            manager_model=None,
            manager_session_id=manager_session_id,
            role="dream",
            seat=target.seat_name,
            access=access,
            isolation_requested=False,
            isolation_ref=None,
            keep_warm=False,
            explicit_model=target.seat_name is None,
        )
    except AccountCapacityError as exc:
        raise ToolError(str(exc)) from exc

    invocation_id = started.invocation_id
    try:
        result = await manager.wait(invocation_id, DREAM_ITEM_TIMEOUT_SECONDS)
    except asyncio.CancelledError:
        await manager.cancel(invocation_id, mark_read=True)
        raise
    if result is None:
        await manager.cancel(invocation_id, mark_read=True)
        raise TimeoutError(
            f"做梦运行超时（{int(DREAM_ITEM_TIMEOUT_SECONDS)} 秒），已取消且未落盘。"
        )
    manager.mark_result_read(invocation_id)
    return result


async def _run_batches(
    ctx: Context[Runtime],
    plan: DreamPlan,
    *,
    target: _DreamTarget,
    work_dir: Path,
    manager_session_id: str | None,
) -> None:
    """Run each batch prompt once, read-only, and settle its JSON reply before the next one."""
    for index in range(len(plan.batches)):
        prompt = await asyncio.to_thread(build_batch_prompt, plan, index)
        try:
            invocation = await run_dream_target(
                ctx,
                target=target,
                prompt=prompt,
                cwd=work_dir,
                access="read",
                title=f"通用记忆整理 · {plan.day}",
                manager_session_id=manager_session_id,
            )
        except TimeoutError as exc:
            await _run_shielded_thread(settle_batch, plan, index, None, error=str(exc))
            continue
        if invocation.status != "succeeded":
            detail = (
                invocation.error.message
                if invocation.error is not None and invocation.error.message
                else f"做梦运行未完成（status={invocation.status}）"
            )
            await _run_shielded_thread(settle_batch, plan, index, None, error=detail)
            continue
        await _run_shielded_thread(settle_batch, plan, index, invocation.output)


def _parse_since(raw: str | None) -> datetime | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        raise ToolError("since 必须是有效的 ISO-8601 时间字符串。")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ToolError("since 必须是有效的 ISO-8601 时间字符串。") from exc
    return parsed.astimezone()


async def _run_general_dream(
    ctx: Context[Runtime],
    *,
    day: str,
    day_date: date,
    target: _DreamTarget,
    idle_minutes: int,
    lookback_days: int,
    since: datetime | None,
    repo_lessons: bool,
    manager_session_id: str | None,
) -> dict[str, Any]:
    from agentnave.mcp_runtime import _conversations

    conversations = _conversations(ctx)
    data_dir = conversations.root
    mem_dir = memory_root(data_dir)
    skill_text = load_dream_skill()

    raw_sources = await asyncio.to_thread(
        dream_sources,
        data_dir,
        day_date,
        lookback_days=lookback_days,
        min_idle_seconds=idle_minutes * 60,
    )
    global_rules = await asyncio.to_thread(read_global_rules_reference, data_dir)
    plan_fut: asyncio.Future[DreamPlan] = asyncio.ensure_future(
        asyncio.to_thread(
            prepare_general_dream,
            data_root=data_dir,
            day=day,
            memory_root=mem_dir,
            sources=raw_sources,
            window_start=default_window_start(day, lookback_days, since=since),
            min_time=since,
            skill=skill_text,
            global_rules=global_rules,
            repo_lessons=repo_lessons,
        )
    )
    cancelled = False
    while not plan_fut.done():
        try:
            await asyncio.shield(plan_fut)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        acquired_plan: DreamPlan | None = None
        with suppress(BaseException):
            acquired_plan = plan_fut.result()
        if (
            acquired_plan is not None
            and acquired_plan.lock is not None
            and not acquired_plan.lock.closed
        ):
            acquired_plan.lock.close()
        raise asyncio.CancelledError
    try:
        plan = plan_fut.result()
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    if plan.state == "no_new_sources":
        res = await _run_shielded_thread(finish_general_dream, plan)
        return {
            "status": res.status,
            "summary": res.summary,
            "status_code": res.status_code or "skipped",
            "reason_code": res.reason_code or "no_new_sources",
            "changed": False,
        }
    if plan.state == "in_flight":
        return {
            "status": "conflict",
            "summary": plan.summary,
            "status_code": "conflict",
            "reason_code": "in_flight",
            "changed": False,
        }

    work_dir: Path | None = None
    finish_started = False
    try:
        await _run_shielded_thread(apply_pending_ops, plan)
        # An empty private cwd: the model reads nothing from disk, and discovery skips this
        # session later because of the `agentnave-dream-` prefix.
        work_dir = Path(tempfile.mkdtemp(prefix="agentnave-dream-"))
        await _run_batches(
            ctx, plan, target=target, work_dir=work_dir, manager_session_id=manager_session_id
        )
        finish_started = True
        res = await _run_shielded_thread(finish_general_dream, plan)
        out: dict[str, Any] = {
            "status": res.status,
            "summary": res.summary,
            "changed": res.changed_memory,
        }
        if res.status_code is not None:
            out["status_code"] = res.status_code
        if res.reason_code is not None:
            out["reason_code"] = res.reason_code
        if res.stats is not None:
            out["stats"] = res.stats
        return out
    except asyncio.CancelledError:
        if not finish_started:
            await _run_shielded_thread(
                finish_general_dream,
                plan,
                outcome="failed",
                summary=f"通用记忆 {day}：做梦被中断，未完成的会话不推进水位。",
            )
        raise
    except BaseException:
        if not finish_started:
            await _run_shielded_thread(
                finish_general_dream,
                plan,
                outcome="failed",
                summary=f"通用记忆 {day}：执行异常，未完成的会话不推进水位。",
            )
        raise
    finally:
        if plan.lock is not None and not plan.lock.closed:
            plan.lock.close()
        if work_dir is not None:
            shutil.rmtree(work_dir, ignore_errors=True)


def _lookup_specialist_by_id(data_dir: Path, bot_id: str) -> BotConfig:
    try:
        doc = read_bots(data_dir)
    except (MemberFileError, ValueError) as exc:
        raise ToolError(str(exc)) from exc
    if doc is not None:
        for entry in doc.bots:
            if entry.id == bot_id:
                return entry
    raise ToolError(f"未找到稳定标识为 {bot_id!r} 的专业员工。")


async def _run_specialist_dream(
    ctx: Context[Runtime],
    *,
    day: str,
    bot_id: str,
    scope: str,
    target: _DreamTarget,
    manager_session_id: str | None,
) -> dict[str, Any]:
    from agentnave.mcp_runtime import _conversations

    data_dir = _conversations(ctx).root
    bot_cfg = await asyncio.to_thread(_lookup_specialist_by_id, data_dir, bot_id)
    try:
        reconciled = await _run_shielded_thread(
            reconcile_specialist_dream, bot_cfg, scope, data_root=data_dir
        )
    except BotAssetsBlocked as exc:
        return {
            "status": "conflict",
            "summary": str(exc),
            "status_code": "conflict",
            "reason_code": "assets_blocked",
        }
    except TimeoutError:
        return {
            "status": "conflict",
            "summary": f"Specialist {bot_id} ({scope}) directory lock timed out; no changes made.",
            "status_code": "conflict",
            "reason_code": "lock_timeout",
        }
    except ValueError as exc:
        raise ToolError(str(exc)) from exc

    if reconciled is not None:
        if reconciled.status == "conflict":
            return {"status": "conflict", "summary": reconciled.summary, "status_code": "conflict"}
        await _run_shielded_thread(append_specialist_diary, data_dir, day, reconciled)

    try:
        prepared = await asyncio.to_thread(
            prepare_specialist_dream, bot_cfg, scope, day=day, data_root=data_dir
        )
    except BotAssetsBlocked as exc:
        return {
            "status": "conflict",
            "summary": str(exc),
            "status_code": "conflict",
            "reason_code": "assets_blocked",
        }
    except ValueError as exc:
        raise ToolError(str(exc)) from exc

    if prepared is None:
        if reconciled is not None:
            return {
                "status": reconciled.status,
                "summary": reconciled.summary,
                "status_code": "recovered"
                if reconciled.status == "completed"
                else reconciled.status,
            }
        return {
            "status": "skipped",
            "summary": f"员工 {bot_id}（{scope}）没有待整理的新观察，已跳过。",
            "status_code": "skipped",
            "reason_code": "no_new_observations",
        }

    work_dir: Path | None = None
    try:
        work_dir = Path(tempfile.mkdtemp(prefix="agentnave-sdream-"))
        try:
            invocation = await run_dream_target(
                ctx,
                target=target,
                prompt=prepared.prompt,
                cwd=work_dir,
                access="read",
                title=f"员工经验整理 · {bot_cfg.name or bot_cfg.id}",
                manager_session_id=manager_session_id,
            )
        except TimeoutError as exc:
            return {"status": "failed", "summary": f"员工 {bot_id}（{scope}）：{exc}"}
        if invocation.status != "succeeded":
            detail = (
                invocation.error.message
                if invocation.error is not None and invocation.error.message
                else f"做梦运行未完成（status={invocation.status}）"
            )
            return {"status": "failed", "summary": f"员工 {bot_id}（{scope}）：{detail}"}

        fresh_bot = await asyncio.to_thread(_lookup_specialist_by_id, data_dir, bot_id)
        settled = await _run_shielded_thread(
            finish_specialist_dream,
            fresh_bot,
            prepared,
            invocation.output,
            data_root=data_dir,
        )
        return {"status": settled.status, "summary": settled.summary}
    finally:
        if work_dir is not None:
            shutil.rmtree(work_dir, ignore_errors=True)


def _check_extension(data_root: Path, bot: str | None) -> None:
    """General memory and each specialist's methods are organized under their own switch."""
    name, label = ("memory_dream", "通用记忆") if bot is None else ("specialists", "专业员工")
    if not extension_enabled(name, data_root):
        raise ToolError(f"“{label}”扩展未开启，请在「设置 → 扩展」开启后再试。")


async def _handle_dream_plan(
    data_root: Path,
    day_str: str,
    day_date: date,
    *,
    idle_minutes: int = 0,
    lookback_days: int = 0,
    min_sessions: int = 0,
    since: datetime | None = None,
) -> dict[str, Any]:
    items: list[dict[str, object]] = []
    enabled = await asyncio.to_thread(enabled_extensions, data_root)
    if "memory_dream" in enabled:
        raw_sources = await asyncio.to_thread(
            dream_sources,
            data_root,
            day_date,
            lookback_days=lookback_days,
            min_idle_seconds=idle_minutes * 60,
        )
        try:
            pending_general = await asyncio.to_thread(
                has_pending_work,
                data_root,
                raw_sources,
                default_window_start(day_str, lookback_days, since=since),
                memory_root=memory_root(data_root),
                min_sessions=min_sessions,
                min_time=since,
            )
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        if pending_general:
            items.append({"bot": None, "scope": GENERAL_SCOPE})
    if "specialists" not in enabled:
        return {"items": items}
    try:
        specialist_items = await asyncio.to_thread(
            plan_specialist_dreams, day=day_str, data_root=data_root
        )
    except (BotAssetsBlocked, MemberFileError, ValueError) as exc:
        raise ToolError(str(exc)) from exc
    for item in specialist_items:
        items.append({"bot": item["bot"], "scope": item["scope"]})
    return {"items": items}


async def handle_dream_action(
    ctx: Context[Runtime],
    *,
    action: Literal["dream_plan", "dream_run"],
    day: str | None,
    bot: str | None,
    scope: str | None,
    seat: str | None,
    provider: str | None = None,
    account: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    prefilter: bool,
    idle_minutes: int = 0,
    lookback_days: int = 0,
    min_sessions: int = 0,
    since: str | None = None,
    repo_lessons: bool = False,
    manager_session_id: str | None,
) -> dict[str, Any]:
    """Dispatch tray-private `dream_plan` and `dream_run` actions.

    `prefilter` is accepted for interface compatibility only; the score prefilter is retired.
    `repo_lessons` lets general dreaming read and write repositories' `docs/lessons.md`; off
    unless the tray passes it.
    """
    del prefilter
    from agentnave.mcp_runtime import _conversations

    _require_tray_private()
    _refuse_preview()
    day_str, day_date = _parse_day(day)
    if idle_minutes < 0 or idle_minutes > MAX_IDLE_MINUTES:
        raise ToolError(f"idle_minutes 必须在 0 到 {MAX_IDLE_MINUTES} 之间。")
    if lookback_days < 0 or lookback_days > MAX_LOOKBACK_DAYS:
        raise ToolError(f"lookback_days 必须在 0 到 {MAX_LOOKBACK_DAYS} 之间。")
    if min_sessions < 0 or min_sessions > MAX_MIN_SESSIONS:
        raise ToolError(f"min_sessions 必须在 0 到 {MAX_MIN_SESSIONS} 之间。")
    since_dt = _parse_since(since)
    conversations = _conversations(ctx)

    if action == "dream_plan":
        return await _handle_dream_plan(
            conversations.root,
            day_str,
            day_date,
            idle_minutes=idle_minutes,
            lookback_days=lookback_days,
            min_sessions=min_sessions,
            since=since_dt,
        )

    try:
        ensure_new_work_allowed(conversations.root, action="执行记忆整理")
    except UpdateGuardError as exc:
        raise ToolError(str(exc)) from exc

    if not isinstance(scope, str) or not scope.strip():
        raise ToolError("dream_run requires a non-empty scope.")
    cleaned_scope = scope.strip()

    cleaned_bot: str | None = None
    if bot is None:
        if cleaned_scope != GENERAL_SCOPE:
            raise ToolError(f"通用做梦的 scope 必须是 {GENERAL_SCOPE!r}。")
    else:
        cleaned_bot = bot.strip()
        if not cleaned_bot:
            raise ToolError("员工 id 不能为空。")
        if cleaned_bot == STEWARD_BOT_ID:
            raise ToolError("总管已退役，不能执行做梦。")
    _check_extension(conversations.root, cleaned_bot)

    # Validate target, permissions, account, model/effort, and health upfront before skipping
    # or touching recovery state. Every dream runs read-only (ADR-0154 §2).
    access: Literal["read", "write"] = "read"
    target = _resolve_dream_target(
        seat=seat,
        provider=provider,
        account=account,
        model=model,
        effort=effort,
    )
    _build_dream_request(
        ctx,
        target=target,
        prompt="Validate dream target",
        cwd=conversations.root,
        access=access,
    )

    dreams = ctx.request_context.lifespan_context.dreams
    token = dreams.begin(day_str, cleaned_bot, cleaned_scope)
    if token is None:
        label = (
            f"通用记忆 {day_str}"
            if cleaned_bot is None
            else f"员工 {cleaned_bot}（{cleaned_scope}）"
        )
        return {
            "status": "conflict",
            "summary": f"{label} 已经有梦境在运行，这次按冲突处理，不再启动。",
        }
    try:
        if cleaned_bot is None:
            result = await _run_general_dream(
                ctx,
                day=day_str,
                day_date=day_date,
                target=target,
                idle_minutes=idle_minutes,
                lookback_days=lookback_days,
                since=since_dt,
                repo_lessons=repo_lessons,
                manager_session_id=manager_session_id,
            )
        else:
            result = await _run_specialist_dream(
                ctx,
                day=day_str,
                bot_id=cleaned_bot,
                scope=cleaned_scope,
                target=target,
                manager_session_id=manager_session_id,
            )
        return result
    finally:
        dreams.end(day_str, cleaned_bot, cleaned_scope, token)


async def handle_dream_adopt(
    ctx: Context[Runtime],
    *,
    run_id: str | None,
    proposal_index: int | None,
) -> dict[str, Any]:
    """Dispatch tray-private `dream_adopt` to land one adoptable resident-page proposal."""
    from agentnave.mcp_runtime import _conversations

    _require_tray_private()
    _refuse_preview()
    conversations = _conversations(ctx)
    try:
        ensure_new_work_allowed(conversations.root, action="采纳常驻页记忆提议")
    except UpdateGuardError as exc:
        raise ToolError(str(exc)) from exc
    if not isinstance(run_id, str) or not run_id.strip():
        raise ToolError("dream_adopt 需要非空的 run_id。")
    try:
        safe_id = validate_run_id(run_id.strip())
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    if proposal_index is None or isinstance(proposal_index, bool) or proposal_index < 0:
        raise ToolError("dream_adopt 需要非负整数 proposal_index。")

    _check_extension(conversations.root, None)
    dreams = ctx.request_context.lifespan_context.dreams
    token = dreams.begin("adopt", None, safe_id)
    if token is None:
        return {"status": "conflict", "summary": "该条采纳操作正在进行中，请稍后再试。"}
    try:
        result = await _run_shielded_thread(
            adopt_general_proposal,
            data_root=conversations.root,
            memory_root=memory_root(conversations.root),
            run_id=safe_id,
            proposal_index=proposal_index,
        )
        return result
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    finally:
        dreams.end("adopt", None, safe_id, token)


async def handle_dream_dismiss(
    ctx: Context[Runtime],
    *,
    run_id: str | None,
    proposal_index: int | None,
) -> dict[str, Any]:
    """Dispatch tray-private `dream_dismiss` to dismiss one pending resident-page proposal."""
    from agentnave.mcp_runtime import _conversations

    _require_tray_private()
    _refuse_preview()
    conversations = _conversations(ctx)
    try:
        ensure_new_work_allowed(conversations.root, action="忽略常驻页记忆提议")
    except UpdateGuardError as exc:
        raise ToolError(str(exc)) from exc
    if not isinstance(run_id, str) or not run_id.strip():
        raise ToolError("dream_dismiss 需要非空的 run_id。")
    try:
        safe_id = validate_run_id(run_id.strip())
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    if proposal_index is None or isinstance(proposal_index, bool) or proposal_index < 0:
        raise ToolError("dream_dismiss 需要非负整数 proposal_index。")

    _check_extension(conversations.root, None)
    dreams = ctx.request_context.lifespan_context.dreams
    token = dreams.begin("dismiss", None, safe_id)
    if token is None:
        return {"status": "conflict", "summary": "该条忽略操作正在进行中，请稍后再试。"}
    try:
        result = await _run_shielded_thread(
            dismiss_general_proposal,
            data_root=conversations.root,
            run_id=safe_id,
            proposal_index=proposal_index,
        )
        return result
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    finally:
        dreams.end("dismiss", None, safe_id, token)


async def handle_dream_undo(
    ctx: Context[Runtime],
    *,
    run_id: str | None,
    applied_index: int | None = None,
    proposal_index: int | None = None,
) -> dict[str, Any]:
    """Dispatch tray-private `dream_undo` for one general or specialist dream run."""
    from agentnave.mcp_runtime import _conversations

    _require_tray_private()
    _refuse_preview()
    conversations = _conversations(ctx)
    try:
        ensure_new_work_allowed(conversations.root, action="撤销记忆整理")
    except UpdateGuardError as exc:
        raise ToolError(str(exc)) from exc
    if not isinstance(run_id, str) or not run_id.strip():
        raise ToolError("dream_undo 需要非空的 run_id。")
    if applied_index is not None and proposal_index is not None:
        raise ToolError("dream_undo 不能同时指定 applied_index 和 proposal_index。")
    if applied_index is not None and (isinstance(applied_index, bool) or applied_index < 0):
        raise ToolError("dream_undo 的 applied_index 必须是非负整数。")
    if proposal_index is not None and (isinstance(proposal_index, bool) or proposal_index < 0):
        raise ToolError("dream_undo 的 proposal_index 必须是非负整数。")
    try:
        safe_id = validate_run_id(run_id.strip())
        record = await asyncio.to_thread(read_run_record, conversations.root, safe_id)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc

    bot_raw = record.get("bot")
    bot_id = bot_raw if isinstance(bot_raw, str) and bot_raw.strip() else None
    if (applied_index is not None or proposal_index is not None) and bot_id is not None:
        raise ToolError("仅通用记忆整理支持按单条记忆删除。")
    _check_extension(conversations.root, bot_id)
    dreams = ctx.request_context.lifespan_context.dreams
    token = dreams.begin("undo", bot_id, safe_id)
    if token is None:
        return {"status": "conflict", "summary": "该次撤销操作正在进行中，请稍后再试。"}
    try:
        if bot_id is None:
            result = await _run_shielded_thread(
                undo_general_run,
                data_root=conversations.root,
                memory_root=memory_root(conversations.root),
                run_id=safe_id,
                applied_index=applied_index,
                proposal_index=proposal_index,
            )
        else:
            result = await _run_shielded_thread(
                undo_specialist_dream,
                data_root=conversations.root,
                run_id=safe_id,
            )
        return result
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    finally:
        dreams.end("undo", bot_id, safe_id, token)
