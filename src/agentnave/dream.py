"""Dream execution channel and general-memory closed loop (ADR-0152 §5, ADR-0153).

Called exclusively by the tray App over the private STDIO channel via the hidden
`bot_memory_action` tool (`action="dream_plan"` / `action="dream_run"`).

Design invariants:
- No scheduler, retry loop, or background queue: the tray runs planned items serially and this
  module executes one item once and waits synchronously for settlement.
- Active in-process runs are tracked in `DreamTracker` (wired on `Runtime.dreams`) so
  `list_invocations()["restart_safe"]` and update blockers stay accurate while a run is in flight.
- Preview builds (`AGENTNAVE_PREVIEW`) refuse both planning and running and write nothing.
- General dreaming edits an isolated temporary working copy; `[stated]` protection, page-shape
  rules, and concurrent user-edit checks all run before anything lands on the real memory root.
- `run_dream_target` is the shared synchronous execution channel reused by general and specialist
  dreaming without expanding ordinary `start_agent` dispatch. It accepts either a direct
  `(provider, account, model, effort)` target or a legacy local `seat` without fallback/randomization.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.resources
import json
import os
import shutil
import stat
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast, get_args

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError

from agentnave import accounts, decision_engine, provider_health, quota_snapshot
from agentnave.account_limits import AccountCapacityError
from agentnave.adapters import get_adapter
from agentnave.bot_roots import BotAssetsBlocked
from agentnave.bot_seats import lookup_tray_seat_with_access
from agentnave.bots import (
    STEWARD_BOT_ID,
    BotConfig,
    memory_root,
    read_bots,
    resolve_within_dir,
)
from agentnave.decision_model import Answers, DecisionError, DecisionRequest
from agentnave.dream_sources import dream_sources
from agentnave.general_dream import (
    GENERAL_SCOPE,
    MAX_PAGE_BYTES,
    PREFILTER_CHECK,
    DreamPlan,
    Scorer,
    stated_conflicts,
    unprocessed_sources,
)
from agentnave.general_dream import (
    finish as finish_general_dream,
)
from agentnave.general_dream import (
    prepare as prepare_general_dream,
)
from agentnave.host import tray_private_client
from agentnave.mcp_score import resolve_score_source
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
)
from agentnave.store import write_file
from agentnave.update_guard import UpdateGuardError, ensure_new_work_allowed

if TYPE_CHECKING:
    from agentnave.mcp_runtime import Runtime

_MAX_ID_CHARS = 128
_MAX_LOCATOR_CHARS = 2048
_MAX_EXCERPT_BYTES = 16_384
_MAX_EXCERPT_CHARS = 4_000
_DB_SUFFIXES = frozenset({".db", ".sqlite", ".sqlite3"})
_CORE_SOURCE_KEYS = frozenset({"id", "path", "provider", "provenance", "time"})
_VALID_PROVIDERS = frozenset(get_args(ProviderName.__value__))
DREAM_ITEM_TIMEOUT_SECONDS = 2 * 60 * 60.0
MAX_LOOKBACK_DAYS = 1
MAX_IDLE_MINUTES = 24 * 60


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

    def active_count(self) -> int:
        return len(self._active)

    def restart_safe(self) -> bool:
        return not self._active


def _refuse_preview() -> None:
    if os.environ.get("AGENTNAVE_PREVIEW"):
        raise ToolError("预览版禁止执行做梦或写入正式数据。")


def _require_tray_private() -> None:
    if not tray_private_client():
        raise ToolError("dream_plan / dream_run 仅限托盘私有通道调用。")


def _parse_day(day: str | None) -> tuple[str, date]:
    if not isinstance(day, str) or len(day) != 10 or day[4] != "-" or day[7] != "-":
        raise ToolError("day 必须是本地日期 YYYY-MM-DD。")
    try:
        parsed = date.fromisoformat(day)
    except ValueError as exc:
        raise ToolError("day 必须是有效的本地日期 YYYY-MM-DD。") from exc
    return day, parsed


def load_dream_skill() -> str:
    """Load the packaged `agentnave-dream` SKILL.md (installed wheel or source checkout)."""
    try:
        packaged = importlib.resources.files("agentnave").joinpath(
            "skills", "agentnave-dream", "SKILL.md"
        )
        if packaged.is_file():
            return packaged.read_text(encoding="utf-8")
    except (FileNotFoundError, ModuleNotFoundError, OSError):
        pass
    repo_skill = Path(__file__).resolve().parents[2] / "skills" / "agentnave-dream" / "SKILL.md"
    if repo_skill.is_file():
        return repo_skill.read_text(encoding="utf-8")
    raise ToolError("未找到内置的 agentnave-dream Skill 文件。")


def _source_revision(
    raw_path: str,
    raw_time: str,
    locator: str | None,
    has_table: bool,
    *,
    use_file_size: bool = False,
) -> str:
    """Short revision fingerprint so new user turns produce a distinct source id.

    Sources with a reliable user-message timestamp (`use_file_size=False`) hash `raw_time`
    (plus DB locator when applicable) without file size, so assistant/tool output appended
    after the last user message never triggers a redundant model run. Sources without a
    reliable per-message timestamp (`use_file_size=True`, e.g. mtime-only fallback) still
    include file size so changes are not silently missed.
    """
    parts = [raw_time]
    suffix = Path(raw_path).suffix.lower()
    if has_table or suffix in _DB_SUFFIXES:
        if locator:
            parts.append(locator)
    elif use_file_size:
        try:
            info = os.stat(raw_path)
            if stat.S_ISREG(info.st_mode):
                parts.append(str(info.st_size))
        except OSError:
            pass
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:8]


def _revisioned_source_id(base_id: str, revision: str) -> str:
    suffix = f"@{revision}"
    max_base = _MAX_ID_CHARS - len(suffix)
    if len(base_id) > max_base:
        digest = hashlib.sha256(base_id.encode("utf-8")).hexdigest()[:12]
        base_id = f"{base_id[: max_base - 13]}-{digest}"
    return f"{base_id}{suffix}"


def adapt_general_sources(raw_sources: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Adapt `dream_sources()` output into `general_dream.prepare()` inputs with turn-aware ids."""
    adapted: list[dict[str, object]] = []
    seen: set[str] = set()
    for raw in raw_sources:
        base_id = str(raw.get("id") or "").strip()
        path = str(raw.get("path") or "").strip()
        provider = str(raw.get("provider") or "").strip()
        provenance = raw.get("provenance")
        moment = str(raw.get("time") or "").strip()
        extras = {
            k: v for k, v in raw.items() if k not in _CORE_SOURCE_KEYS and v is not None and v != ""
        }
        locator: str | None = None
        if extras:
            encoded = json.dumps(extras, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            locator = encoded[:_MAX_LOCATOR_CHARS]
        use_file_size = not moment or extras.get("time_source") == "mtime"
        revision = _source_revision(
            path, moment, locator, "table" in extras, use_file_size=use_file_size
        )
        source_id = _revisioned_source_id(base_id, revision)
        if source_id in seen:
            continue
        seen.add(source_id)
        item: dict[str, object] = {
            "id": source_id,
            "path": path,
            "provider": provider,
            "provenance": provenance,
            "time": moment,
        }
        if locator is not None:
            item["locator"] = locator
        adapted.append(item)
    return adapted


def _extract_excerpts(sources: Sequence[Mapping[str, object]]) -> dict[str, str]:
    """Read bounded UTF-8 tails for prefiltering; unreadable or DB sources are omitted (kept)."""
    excerpts: dict[str, str] = {}
    for source in sources:
        source_id = str(source.get("id") or "")
        raw_path = str(source.get("path") or "")
        if not source_id or not raw_path:
            continue
        path = Path(raw_path)
        if path.suffix.lower() in _DB_SUFFIXES:
            continue
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
                continue
            with path.open("rb") as handle:
                if info.st_size > _MAX_EXCERPT_BYTES:
                    handle.seek(info.st_size - _MAX_EXCERPT_BYTES)
                chunk = handle.read(_MAX_EXCERPT_BYTES)
            text = chunk.decode("utf-8", errors="ignore").strip()
            if text:
                excerpts[source_id] = text[-_MAX_EXCERPT_CHARS:]
        except OSError:
            continue
    return excerpts


def _build_prefilter_scorer() -> Scorer:
    """Build a synchronous controlled scorer backed by the existing `score` decision source."""
    config = resolve_score_source(None)
    try:
        client = decision_engine.client_for_config(config)
    except DecisionError as exc:
        raise ToolError(f"{exc.code}: {exc.message}") from None
    questions = {"worth": PREFILTER_CHECK.to_question()}

    def _score_one(excerpt: str) -> Answers:
        try:
            return client.evaluate(DecisionRequest(excerpt, questions))
        except DecisionError:
            # Doubt or transport failure keeps the source rather than dropping it silently.
            return {}

    return _score_one


def _populate_work_copy(work_root: Path, baseline: Mapping[str, str]) -> None:
    """Copy validated baseline pages into an isolated temporary working directory."""
    for rel_path, content in baseline.items():
        target = resolve_within_dir(work_root, rel_path)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_file(target, content.encode("utf-8"))


def _read_plain_md(path: Path) -> str | None:
    try:
        info = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_PAGE_BYTES:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _scan_staged_pages(work_root: Path) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """Read staged markdown pages strictly: top-level `.md` and 1-level `<stem>/*.md` only."""
    staged: dict[str, str] = {}
    violations: list[tuple[str, str]] = []
    for entry in sorted(work_root.iterdir()):
        if entry.name.startswith("."):
            continue
        if entry.is_symlink() or entry.is_junction():
            violations.append((entry.name, "禁止符号链接"))
            continue
        if entry.is_file():
            if not entry.name.endswith(".md"):
                violations.append((entry.name, "非法非 Markdown 文件"))
                continue
            text = _read_plain_md(entry)
            if text is None:
                violations.append((entry.name, "页面不可读或超限"))
                continue
            staged[entry.name] = text
        elif entry.is_dir():
            for child in sorted(entry.iterdir()):
                rel = f"{entry.name}/{child.name}"
                if child.name.startswith("."):
                    continue
                if child.is_symlink() or child.is_junction():
                    violations.append((rel, "禁止符号链接"))
                    continue
                if child.is_dir():
                    violations.append((rel, "禁止超过一层的子目录"))
                    continue
                if not child.name.endswith(".md"):
                    violations.append((rel, "非法非 Markdown 文件"))
                    continue
                text = _read_plain_md(child)
                if text is None:
                    violations.append((rel, "页面不可读或超限"))
                    continue
                staged[rel] = text
    return staged, violations


def _validate_staged_changes(
    plan: DreamPlan, staged: Mapping[str, str]
) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """Verify page-shape, `[stated]` protection, and concurrent edits before touching disk."""
    conflicts: list[tuple[str, str]] = []
    splittable_stems = {
        page.path[: -len(".md")] for page in plan.pages if page.splittable and "/" not in page.path
    }
    for rel_path in sorted(set(plan.baseline) - set(staged)):
        conflicts.append((rel_path, "禁止删除已有页"))
    for rel_path in sorted(set(staged) - set(plan.baseline)):
        if "/" not in rel_path:
            conflicts.append((rel_path, "禁止新建顶层页"))
        else:
            stem = rel_path.split("/", 1)[0]
            if stem not in splittable_stems:
                conflicts.append((rel_path, "仅超限顶层按需页允许拆出子页"))

    for rel_path, before in plan.baseline.items():
        after = staged.get(rel_path)
        if after is None or after == before:
            continue
        combined_after = after
        if "/" not in rel_path and rel_path.endswith(".md"):
            stem = rel_path[: -len(".md")]
            if stem in splittable_stems:
                sub_texts = [text for path, text in staged.items() if path.startswith(f"{stem}/")]
                if sub_texts:
                    combined_after = "\n".join([after, *sub_texts])
        if stated_conflicts(before, combined_after):
            conflicts.append((rel_path, "[stated] 行不见了"))

    changed: dict[str, str] = {
        rel_path: text for rel_path, text in staged.items() if plan.baseline.get(rel_path) != text
    }
    if conflicts:
        return {}, conflicts

    for rel_path in sorted(changed):
        target = resolve_within_dir(plan.memory_root, rel_path)
        if target.is_symlink() or target.parent.is_symlink():
            conflicts.append((rel_path, "目标路径含符号链接"))
            continue
        if rel_path in plan.baseline:
            current = _read_plain_md(target)
            if current != plan.baseline[rel_path]:
                conflicts.append((rel_path, "并发修改"))
        elif target.exists():
            conflicts.append((rel_path, "并发修改"))
    return (changed, []) if not conflicts else ({}, conflicts)


def _land_validated_changes(memory_dir: Path, changed: Mapping[str, str]) -> None:
    for rel_path, text in sorted(changed.items()):
        target = resolve_within_dir(memory_dir, rel_path)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_file(target, text.encode("utf-8"))


def _validate_dream_seat(seat_name: str, *, access: Literal["read", "write"]) -> ReviewSeat:
    """Validate that `seat_name` is a configured local non-image seat permitted for `access`."""
    try:
        seat_cfg, _is_image, _randomize, seat_access = lookup_tray_seat_with_access(seat_name)
    except (MemberFileError, ValueError) as exc:
        raise ToolError(str(exc)) from exc
    if access == "write" and seat_access == "read":
        raise ToolError(
            f"工位 {seat_name.strip()!r} 为只读工位（access='read'），不能用于需要写入工作副本的通用记忆做梦，请改选可写工位或直选模型。"
        )
    # Never randomize or fall back to secondary choices on a legacy dream seat.
    return seat_cfg.alone()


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
    access: Literal["read", "write"],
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
        chosen = _validate_dream_seat(cleaned_seat, access=access)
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
    timeout_seconds: float | None = None,
) -> InvocationResult:
    """Run one validated direct model target or legacy local seat once and wait until settled.

    Shared execution channel for general and specialist dreaming. Uses the user's native per-CLI
    permission tier without expanding `start_agent` or allowing caller-supplied permission overrides.
    """
    from agentnave.mcp_runtime import _conversations, _manager

    conversations = _conversations(ctx)
    manager = _manager(ctx)
    request = _build_dream_request(ctx, target=target, prompt=prompt, cwd=cwd, access=access)
    try:
        hold = await conversations.acquire_task_isolation(
            request,
            manager_session_id,
            isolation_requested=False,
            isolation_ref=None,
            resumed_task=None,
            manager_workspace=None,
        )
    except AccountCapacityError as exc:
        raise ToolError(str(exc)) from exc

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
            hold=hold,
            keep_warm=False,
            explicit_model=target.seat_name is None,
        )
    except BaseException:
        await conversations.give_back_isolation(hold)
        raise

    invocation_id = started.invocation_id
    eff_timeout = DREAM_ITEM_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    try:
        result = await manager.wait(invocation_id, eff_timeout)
    except asyncio.CancelledError:
        await manager.cancel(invocation_id, mark_read=True)
        raise
    if result is None:
        await manager.cancel(invocation_id, mark_read=True)
        raise TimeoutError(f"做梦运行超时（{int(eff_timeout)} 秒），已取消且未落盘。")
    manager.mark_result_read(invocation_id)
    return result


async def _settle_general_work_copy(
    plan: DreamPlan, work_root: Path, invocation: InvocationResult
) -> dict[str, str]:
    day = plan.day
    if invocation.status != "succeeded":
        detail = (
            invocation.error.message
            if invocation.error is not None and invocation.error.message
            else f"做梦运行未完成（status={invocation.status}）"
        )
        res = await asyncio.to_thread(
            finish_general_dream,
            plan,
            outcome="failed",
            summary=f"通用记忆 {day}：{detail}",
        )
        return {"status": res.status, "summary": res.summary}

    staged, scan_violations = await asyncio.to_thread(_scan_staged_pages, work_root)
    if scan_violations:
        paths = "、".join(f"{path}（{reason}）" for path, reason in scan_violations[:5])
        res = await asyncio.to_thread(
            finish_general_dream,
            plan,
            outcome="conflict",
            summary=f"通用记忆 {day}：校验未通过，未落盘：{paths}",
            conflict_notes=scan_violations,
        )
        return {"status": res.status, "summary": res.summary}

    changed, conflicts = await asyncio.to_thread(_validate_staged_changes, plan, staged)
    if conflicts:
        paths = "、".join(f"{path}（{reason}）" for path, reason in conflicts[:5])
        res = await asyncio.to_thread(
            finish_general_dream,
            plan,
            outcome="conflict",
            summary=f"通用记忆 {day}：发现冲突，未落盘、未算完成：{paths}",
            conflict_notes=conflicts,
        )
        return {"status": res.status, "summary": res.summary}

    if changed:
        await asyncio.to_thread(_land_validated_changes, plan.memory_root, changed)
    res = await asyncio.to_thread(finish_general_dream, plan, outcome="completed")
    return {"status": res.status, "summary": res.summary}


async def _run_general_dream(
    ctx: Context[Runtime],
    *,
    day: str,
    day_date: date,
    target: _DreamTarget,
    prefilter: bool,
    idle_minutes: int,
    lookback_days: int,
    manager_session_id: str | None,
) -> dict[str, str]:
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
    sources = adapt_general_sources(raw_sources)
    excerpts = (
        await asyncio.to_thread(_extract_excerpts, sources) if (prefilter and sources) else {}
    )
    scorer = _build_prefilter_scorer() if (prefilter and sources) else None

    staging_parent: Path | None = None
    plan: DreamPlan | None = None
    try:
        staging_parent = Path(tempfile.mkdtemp(prefix="agentnave-dream-"))
        work_root = staging_parent / "memory"
        work_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            plan = await asyncio.to_thread(
                prepare_general_dream,
                data_root=data_dir,
                day=day,
                memory_root=mem_dir,
                sources=sources,
                prefilter=prefilter,
                scorer=scorer,
                excerpts=excerpts,
                skill=skill_text,
                work_root=work_root,
            )
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

        if plan.state == "no_new_sources":
            res = await asyncio.to_thread(finish_general_dream, plan)
            plan = None
            return {"status": res.status, "summary": res.summary}
        if plan.state == "in_flight":
            summary = plan.summary
            plan = None
            return {"status": "conflict", "summary": summary}

        await asyncio.to_thread(_populate_work_copy, work_root, plan.baseline)
        try:
            invocation = await run_dream_target(
                ctx,
                target=target,
                prompt=plan.prompt,
                cwd=work_root,
                access="write",
                title=f"通用记忆整理 · {day}",
                manager_session_id=manager_session_id,
            )
        except TimeoutError as exc:
            res = await asyncio.to_thread(
                finish_general_dream,
                plan,
                outcome="failed",
                summary=f"通用记忆 {day}：{exc}",
            )
            plan = None
            return {"status": res.status, "summary": res.summary}
        result = await _settle_general_work_copy(plan, work_root, invocation)
        plan = None
        return result
    except asyncio.CancelledError:
        if plan is not None and plan.ready and plan.lock is not None and not plan.lock.closed:
            await asyncio.to_thread(
                finish_general_dream,
                plan,
                outcome="failed",
                summary=f"通用记忆 {day}：做梦被中断，未落盘，重跑会重新处理。",
            )
            plan = None
        raise
    except BaseException:
        if plan is not None and plan.ready and plan.lock is not None and not plan.lock.closed:
            await asyncio.to_thread(
                finish_general_dream,
                plan,
                outcome="failed",
                summary=f"通用记忆 {day}：执行异常，未落盘，重跑会重新处理。",
            )
            plan = None
        raise
    finally:
        if plan is not None and plan.lock is not None and not plan.lock.closed:
            plan.lock.close()
        if staging_parent is not None:
            shutil.rmtree(staging_parent, ignore_errors=True)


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
) -> dict[str, str]:
    from agentnave.mcp_runtime import _conversations

    data_dir = _conversations(ctx).root
    bot_cfg = await asyncio.to_thread(_lookup_specialist_by_id, data_dir, bot_id)
    try:
        reconciled = await asyncio.to_thread(
            reconcile_specialist_dream, bot_cfg, scope, data_root=data_dir
        )
    except BotAssetsBlocked as exc:
        return {"status": "conflict", "summary": str(exc)}
    except TimeoutError:
        return {"status": "conflict", "summary": f"员工 {bot_id}（{scope}）目录锁超时，未修改。"}
    except ValueError as exc:
        raise ToolError(str(exc)) from exc

    if reconciled is not None:
        if reconciled.status == "conflict":
            return {"status": "conflict", "summary": reconciled.summary}
        await asyncio.to_thread(append_specialist_diary, data_dir, day, reconciled)

    try:
        prepared = await asyncio.to_thread(
            prepare_specialist_dream, bot_cfg, scope, day=day, data_root=data_dir
        )
    except BotAssetsBlocked as exc:
        return {"status": "conflict", "summary": str(exc)}
    except ValueError as exc:
        raise ToolError(str(exc)) from exc

    if prepared is None:
        if reconciled is not None:
            return {"status": reconciled.status, "summary": reconciled.summary}
        return {
            "status": "skipped",
            "summary": f"员工 {bot_id}（{scope}）没有待整理的新观察，已跳过。",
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
        settled = await asyncio.to_thread(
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


async def _handle_dream_plan(
    data_root: Path,
    day_str: str,
    day_date: date,
    *,
    idle_minutes: int = 0,
    lookback_days: int = 0,
) -> dict[str, Any]:
    items: list[dict[str, object]] = []
    raw_sources = await asyncio.to_thread(
        dream_sources,
        data_root,
        day_date,
        lookback_days=lookback_days,
        min_idle_seconds=idle_minutes * 60,
    )
    adapted = adapt_general_sources(raw_sources)
    try:
        pending_general = await asyncio.to_thread(unprocessed_sources, data_root, day_str, adapted)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    if pending_general:
        items.append({"bot": None, "scope": GENERAL_SCOPE})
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
    manager_session_id: str | None,
) -> dict[str, Any]:
    """Dispatch tray-private `dream_plan` and `dream_run` actions."""
    from agentnave.mcp_runtime import _conversations

    _require_tray_private()
    _refuse_preview()
    day_str, day_date = _parse_day(day)
    if idle_minutes < 0 or idle_minutes > MAX_IDLE_MINUTES:
        raise ToolError(f"idle_minutes 必须在 0 到 {MAX_IDLE_MINUTES} 之间。")
    if lookback_days < 0 or lookback_days > MAX_LOOKBACK_DAYS:
        raise ToolError(f"lookback_days 只能为 0 或 {MAX_LOOKBACK_DAYS}。")
    conversations = _conversations(ctx)

    if action == "dream_plan":
        return await _handle_dream_plan(
            conversations.root,
            day_str,
            day_date,
            idle_minutes=idle_minutes,
            lookback_days=lookback_days,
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

    # Validate target, permissions, account, model/effort, and health upfront before skipping
    # or touching recovery state.
    access: Literal["read", "write"] = "write" if cleaned_bot is None else "read"
    target = _resolve_dream_target(
        seat=seat,
        provider=provider,
        account=account,
        model=model,
        effort=effort,
        access=access,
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
                prefilter=prefilter,
                idle_minutes=idle_minutes,
                lookback_days=lookback_days,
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
        return cast(dict[str, Any], result)
    finally:
        dreams.end(day_str, cleaned_bot, cleaned_scope, token)
