"""Task-scoped third-tier dispatch over the existing worker channel (ADR-0160)."""

from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext, suppress
from dataclasses import dataclass, field, replace
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agentnave import provider_health
from agentnave.account_limits import acquire_slot
from agentnave.adapters import get_adapter
from agentnave.bot_projects import resolve_project
from agentnave.bot_roots import BotAssetsBlocked
from agentnave.bots import build_bot_context, memory_root
from agentnave.collab.service import worker_cli_command
from agentnave.collab.sidecar import ENV_PYTHON, AllowedRef, SidecarError, SwarmSpec, WorkerBinding
from agentnave.conversations_store import normalize_role
from agentnave.core import TurnContinuation
from agentnave.dispatch_prompt import chinese_task
from agentnave.isolated.repo import (
    IsolationError,
    collect_creation_warnings,
    control_char_in,
    discover_repo,
    resolve_target_commit,
)
from agentnave.members import CapacityError
from agentnave.models import (
    HOST_CLOSED,
    InvocationError,
    InvocationRequest,
    InvocationResult,
    InvocationStatus,
)
from agentnave.native_prompts import mask_secrets, validate_answer
from agentnave.seat_recommendation import RecommendationError
from agentnave.store import BotProjectRecord, TaskLineage
from agentnave.swarm_seats import (
    Dispatch,
    SeatBrief,
    Target,
    check_implementers,
    choose,
    group_session,
    list_seats,
    resolve_target,
    review_depth,
)
from agentnave.task_isolation import shares_work_tree
from agentnave.transport.artifacts import MAX_WAIT_FILE_CONFLICTS, FileConflictDedup, wait_conflicts
from agentnave.transport.reports import REPORT_NOTICE, project_report
from agentnave.update_guard import UpdateGuardError, ensure_new_work_allowed

if TYPE_CHECKING:
    from agentnave.conversations import Conversations
    from agentnave.store import TaskRecord


_OUTPUT_LIMIT = 16_000


class _OutputPage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=_OUTPUT_LIMIT, gt=0, le=_OUTPUT_LIMIT)


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    ask_id: str = Field(min_length=1)
    message: str = Field(min_length=1, max_length=16000)


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    prompt_id: str
    decision: Literal["deny"] | None = None
    reason: str | None = None
    answers: dict[str, str] | None = None


type Answer = tuple[str | None, str | None, dict[str, str] | None]


@dataclass
class _Child:
    id: str
    request: Dispatch
    target: Target
    isolation_ref: str | None = None
    conversation: str | None = None
    error: str | None = None
    cancelled: bool = False
    received: bool = False
    notified: set[str] = field(default_factory=set[str])
    answers: dict[str, Answer] = field(default_factory=dict[str, Answer])
    yielded: bool = False
    resume_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def queued(self) -> bool:
        return self.conversation is None and not self.error and not self.cancelled


@dataclass
class _Group:
    spec: SwarmSpec
    isolated_root: Path | None
    refs: dict[str, tuple[AllowedRef, ...]]
    workspace: str | None = None
    sleeping: bool = False
    guidance_ids: set[str] = field(default_factory=set[str])
    children: dict[str, _Child] = field(default_factory=dict[str, _Child])
    conflicts: FileConflictDedup = field(default_factory=FileConflictDedup)


def _dispatcher_name(task: TaskRecord | None) -> str:
    if task is None:
        return "Team lead"
    return task.role or task.bot or task.seat or "Team lead"


def _snapshot_isolation_head(cwd: Path) -> tuple[str, tuple[str, ...]]:
    """Pin the lead checkout's current HEAD at enqueue time for `dispatch --isolation`."""
    if cwd.resolve() != cwd:
        raise ValueError("Worker directory was redirected")
    ctx = discover_repo(cwd)
    for path in (ctx.cwd, ctx.source_root, ctx.main_root):
        if control_char_in(str(path)):
            raise IsolationError(
                "A repository path contains control characters (such as a newline); "
                "isolated directories cannot be created for it"
            )
    return resolve_target_commit(ctx, None), collect_creation_warnings(ctx)


class SwarmCoordinator:
    def __init__(self, conversations: Conversations) -> None:
        self.conversations = conversations
        self.manager = conversations.manager
        self.groups: dict[str, _Group] = {}
        self.parents: dict[str, str] = {}
        self.finished: dict[str, dict[str, object]] = {}
        self.in_flight = 0

    def restart_safe(self) -> bool:
        # Active groups own the wake guidance ids; their messages also block via TurnQueue.
        # Finished snapshots are disposable, just like the manager's completed listings.
        return not self.groups and not self.in_flight

    def track(
        self, spec: SwarmSpec, isolated_root: Path | None, refs: dict[str, tuple[AllowedRef, ...]]
    ) -> None:
        self.groups[spec.root_invocation_id] = _Group(spec, isolated_root, refs)

    def bind(self, handle: str, conversation: str, workspace: str | None) -> None:
        group = self.groups[handle]
        group.spec = replace(group.spec, group_conversation_id=conversation)
        group.workspace = workspace

    def forget(self, handle: str) -> None:
        self.groups.pop(handle, None)
        self.finished.pop(handle, None)
        self.parents.pop(handle, None)

    def is_child(self, handle: str) -> bool:
        return handle in self.parents

    def _child(self, handle: str) -> _Child | None:
        group = self.groups.get(self.parents.get(handle, ""))
        return group.children.get(handle) if group else None

    async def handle_action(
        self, binding: WorkerBinding, action: str, payload: dict[str, object]
    ) -> dict[str, object]:
        group = self.groups.get(binding.invocation_id)
        if not group or group.spec != binding.swarm or group.sleeping or not binding.active:
            raise SidecarError(403, "swarm_not_authorized", "No active team lead turn")
        self.in_flight += 1
        try:
            data = {k: v for k, v in payload.items() if k != "action"}
            if action == "dispatch":
                return await self._dispatch(group, binding, Dispatch.model_validate(data))
            if action == "recommend-seat":
                brief = SeatBrief.model_validate(data)
                if brief.review is not None:
                    return {"ok": True, **await review_depth(group.spec, brief)}
                rec = await choose(group.spec, brief)
                if rec.bot is not None:
                    return {
                        "ok": True,
                        "bot": rec.bot,
                        "bot_name": rec.bot_name,
                        "role": rec.role,
                        "decision_model_called": rec.decision_model_called,
                    }
                return {
                    "ok": True,
                    "seat": rec.seat,
                    "role": rec.role,
                    "decision_model_called": rec.decision_model_called,
                }
            if action == "list-seats" and not data:
                return {"ok": True, **list_seats(group.spec)}
            if action == "status" and not data:
                return {"ok": True, "children": [self._detail(c) for c in group.children.values()]}
            handle = data.pop("invocation_id", None)
            if not isinstance(handle, str) or handle not in group.children:
                raise SidecarError(403, "not_in_group", "Use a child of this group")
            child = group.children[handle]
            if action == "status":
                page = _OutputPage.model_validate(data)
                return {"ok": True, "child": self._detail(child, page=page)}
            if action == "cancel" and not data:
                await self._cancel(child)
                return {"ok": True, "status": self._detail(child)["status"]}
            if action == "reply":
                reply = _Reply.model_validate(data)
                receipt = self.conversations.collab.reply_ask(
                    invocation_id=handle,
                    workspace_id=group.workspace or "",
                    boss_key=binding.invocation_id,
                    ask_id=reply.ask_id,
                    message=reply.message,
                )
                return {"ok": True, **receipt}
            if action == "answer-prompt":
                answer = _Answer.model_validate(data)
                self.queue_answer(
                    handle, answer.prompt_id, answer.decision, answer.reason, answer.answers
                )
                return {"ok": True, "status": "queued_answer"}
            raise ValueError("Unsupported arguments")
        except SidecarError:
            raise
        except ValidationError as exc:
            raise SidecarError(
                400, "invalid_argument", str(exc.errors(include_input=False, include_url=False))
            ) from exc
        except RecommendationError as exc:
            raise SidecarError(409, exc.code, exc.message) from exc
        except (ValueError, KeyError, OSError, UpdateGuardError, BotAssetsBlocked) as exc:
            raise SidecarError(409, "swarm_request_failed", mask_secrets(str(exc))) from exc
        finally:
            self.in_flight -= 1

    async def _dispatch(
        self, group: _Group, binding: WorkerBinding, req: Dispatch
    ) -> dict[str, object]:
        ensure_new_work_allowed(self.conversations.root, action="dispatching swarm tasks")
        check_implementers(req)
        req.role = normalize_role(req.role, required=req.bot is None and req.session_id is None)
        if req.seat == "auto":
            if req.session_id or req.bot:
                raise ValueError("Omit seat when resuming a session or naming a bot")
            rec = await choose(group.spec, req)
            if rec.bot is not None:
                req.bot = rec.bot
                req.seat = None
            else:
                req.seat = rec.seat
        cancel = self.manager.cancel_event_of(binding.invocation_id)
        if not binding.active or binding.revoked.is_set() or cancel is None or cancel.is_set():
            raise SidecarError(409, "parent_stopping", "Team lead turn ended")
        target = resolve_target(self.conversations, group.spec, req)
        if target.bot is not None:
            req.role = target.bot.name or target.bot.id
        elif req.role is None and target.resumed is not None:
            req.role = target.resumed.role
        isolation_ref: str | None = None
        warnings: tuple[str, ...] = ()
        if req.isolation:
            isolation_ref, warnings = await asyncio.to_thread(_snapshot_isolation_head, target.cwd)
            if group.sleeping or not binding.active or binding.revoked.is_set() or cancel.is_set():
                raise SidecarError(409, "parent_stopping", "Team lead turn ended")
        child = _Child(str(uuid4()), req, target, isolation_ref=isolation_ref)
        group.children[child.id] = child
        self.parents[child.id] = binding.invocation_id
        receipt: dict[str, object] = {
            "ok": True,
            **self._detail(child),
            "notice": "You will be notified on completion; do not duplicate the work or guess the outcome.",
            "next": "End this turn to release your slot and start queued workers.",
        }
        if warnings:
            receipt["warnings"] = list(warnings)
        return receipt

    def _task(self, handle: str) -> TaskRecord | None:
        location = self.conversations.task_invocations.get(handle)
        if location and (record := self.conversations.records.get(location[0])):
            return next((t for t in record.state.tasks if t.id == location[1]), None)
        return None

    def snapshot(self, handle: str) -> dict[str, object] | None:
        if handle in self.finished:
            return self.finished[handle]
        if handle in self.parents:
            return {
                "swarm_role": "worker",
                "parent_invocation_id": self.parents[handle],
                "root_invocation_id": self.parents[handle],
                "delegation_depth": 2,
            }
        group = self.groups.get(handle)
        if group is None:
            return None
        return {
            "swarm_role": "sub_boss",
            "delegation_depth": 1,
            "root_invocation_id": handle,
            "phase": "waiting_children"
            if group.sleeping
            else "processing_updates"
            if group.children
            else "running",
            "children": [
                self._detail(c, include_parent_lineage=False) for c in group.children.values()
            ],
        }

    def _detail(
        self,
        child: _Child,
        *,
        page: _OutputPage | None = None,
        include_parent_lineage: bool = True,
    ) -> dict[str, object]:
        task = self._task(child.id)
        status = task.status if task else "queued_for_launch"
        if child.cancelled:
            status = "cancelled"
        elif child.error:
            status = "failed"
        info: dict[str, object] = {
            "invocation_id": child.id,
            "provider": child.target.provider,
            "access": child.request.access,
            "status": status,
        }
        if include_parent_lineage:
            parent_id = self.parents.get(child.id)
            info.update(
                parent_invocation_id=parent_id,
                root_invocation_id=parent_id,
                dispatched_by=_dispatcher_name(self._task(parent_id or "")),
                dispatched_by_invocation_id=parent_id,
            )
        if model := child.target.options.get("model"):
            info["model"] = model
        if (fast := child.target.options.get("fast")) is not None:
            info["fast"] = fast
        if task and task.reported_model:
            info["reported_model"] = task.reported_model
        if child.target.inherited_from:
            info["inherited_from"] = child.target.inherited_from
        if child.target.seat is not None:
            info["seat"] = child.target.seat
        if child.target.bot is not None:
            info["bot"] = child.target.bot.id
        if child.target.fallback:
            info["seat_fallback"] = child.target.fallback
        if child.target.review_family:
            info["review_family"] = child.target.review_family
        if child.isolation_ref:
            info["isolation_base_oid"] = child.isolation_ref
        if child.error:
            info["error"] = child.error
        if task:
            info["conversation_id"] = child.conversation
            if task.session_id:
                info["session_id"] = task.session_id
            if task.error:
                info["error"] = task.error
            if task.isolation_path:
                info["isolation_path"] = task.isolation_path
                info["isolation_branch"] = task.isolation_branch
            if page is not None:
                total = len(task.output)
                end = min(page.offset + page.limit, total)
                info.update(
                    output=task.output[page.offset : end],
                    offset=page.offset,
                    total_chars=total,
                    truncated=end < total,
                    capture_incomplete=task.capture_incomplete,
                )
                if end < total:
                    info["next_offset"] = end
                    info["next"] = f"status --invocation {child.id} --offset {end}"
            if task.status == "running":
                info["pending"] = self._pending(child)
        return info

    def _pending(self, child: _Child) -> list[dict[str, object]]:
        collab = self.conversations.collab
        pending: list[dict[str, object]] = []
        if collab.sidecar.has_active_asks(child.id):
            for ask in collab.mail_db.pending_asks(child.id):
                if collab.sidecar.accepts_ask_reply(child.id, ask.id):
                    pending.append({"event": "child_ask", "ask_id": ask.id, **ask.payload})
        prompts = [
            prompt
            for prompt in self.manager.pending_prompts(child.id)
            if prompt.prompt_id not in child.answers
        ]
        blockers = self.manager.unread_blockers(child.id)
        for prompt in prompts:
            pending.append({"event": "child_prompt", **prompt.payload()})
        for code in blockers:
            pending.append({"event": "child_blocked", "code": code})
        return pending

    def yield_child(self, handle: str) -> None:
        child = self._child(handle)
        if not child or child.yielded or handle not in self.manager.active_ids():
            return
        child.yielded = True
        self.conversations.release_run_slot(handle)
        self.manager.set_awaiting_delegates(handle, True, doing="waiting_reply")

    def _claim(self, handle: str) -> bool:
        request = self.manager.request_of(handle)
        if not request:
            raise ValueError("Invocation no longer available")
        running, limit = self.conversations.capacity()
        if running >= limit:
            return False
        try:
            slot = acquire_slot(request.provider, request.account)
        except CapacityError:
            return False
        self.conversations.hold_run_slot(handle, slot)
        self.manager.set_awaiting_delegates(handle, False)
        return True

    async def resume_child(self, handle: str) -> None:
        child = self._child(handle)
        if not child or not child.yielded:
            return
        self.in_flight += 1
        try:
            async with child.resume_lock:
                cancel = self.manager.cancel_event_of(handle)
                while (
                    child.yielded
                    and cancel
                    and not cancel.is_set()
                    and handle in self.manager.active_ids()
                ):
                    if self._claim(handle):
                        child.yielded = False
                        break
                    await _pause(cancel)
        finally:
            self.in_flight -= 1

    def queue_answer(
        self,
        handle: str,
        prompt_id: str,
        decision: str | None,
        reason: str | None,
        answers: dict[str, str] | None,
    ) -> None:
        child = self._child(handle)
        if not child or prompt_id in child.answers:
            raise ValueError("Unknown worker or already answered prompt")
        prompt = next(
            (p for p in self.manager.pending_prompts(handle) if p.prompt_id == prompt_id), None
        )
        if not prompt:
            raise ValueError("Unknown or closed prompt")
        validate_answer(prompt, decision, reason, answers)
        child.answers[prompt_id] = (decision, reason, answers)

    async def _deliver_answers(self, child: _Child) -> None:
        if child.yielded:
            if not self._claim(child.id):
                return
            child.yielded = False
        for prompt_id in list(child.answers):
            answer = child.answers.pop(prompt_id)
            # The CLI may close a prompt or exit while its answer waits for a slot. The
            # worker's own result tells the rest; the group must go on.
            with suppress(ValueError):
                await self.manager.answer_prompt(child.id, prompt_id, *answer)

    def _sync_prompt_slot(self, child: _Child) -> None:
        """Hold a slot exactly while the worker can run. A prompt can also close unanswered, or
        stay open when the run takes its slot back after an ask."""
        if child.id not in self.manager.active_ids():
            return
        if self.manager.pending_prompts(child.id):
            self.yield_child(child.id)
        elif (
            child.yielded
            and not self.conversations.collab.sidecar.has_waiting_ask(child.id)
            and self._claim(child.id)
        ):
            child.yielded = False

    async def _prepare_bot_child(
        self,
        target: Target,
        child_id: str,
        workspace: str | None,
        isolated_root: Path | None,
        session_id: str | None,
        *,
        zh: bool,
    ) -> tuple[dict[str, str], str, BotProjectRecord | None]:
        assert target.bot is not None
        bot = target.bot
        project: BotProjectRecord | None = None
        if bot.scoped_memory:
            if target.resumed is not None and not target.cwd.is_dir():
                project = target.resumed.bot_project
            elif (scope := await asyncio.to_thread(resolve_project, str(target.cwd))) is not None:
                project = BotProjectRecord(key=scope.key, identity=scope.identity, root=scope.root)
        if target.resumed is not None:
            layout = 3 if bot.scoped_memory else None
            if target.resumed.bot_memory_layout != layout:
                raise ValueError(f"session_id belongs to another memory layout of bot {bot.id!r}")
            before = target.resumed.bot_project.key if target.resumed.bot_project else None
            if before != (project.key if project else None):
                raise ValueError(f"session_id belongs to another project of bot {bot.id!r}")
        mem_dirs = self.conversations.bot_memory_dirs(
            bot,
            include_general=target.include_general,
            project=project.key if project is not None else None,
        )
        # Specialist is strictly a depth-2 leaf: never attach SwarmSpec.
        env = await self.conversations.collab.register_worker_channel(
            invocation_id=child_id,
            workspace_id=workspace or "",
            conversation_id="",
            isolated_root=isolated_root,
            bot_memory=mem_dirs,
            resume_session=(target.provider, session_id) if session_id else None,
        )
        legacy_persona = get_adapter(bot.provider).persona_filename if bot.provider else None
        bot_context = build_bot_context(
            bot,
            persona_filename=legacy_persona,
            general_memory_root=(
                memory_root(self.conversations.root) if target.include_general else None
            ),
            worker_command=worker_cli_command(env.get(ENV_PYTHON)),
            resolved_skills=list(target.resolved_skills),
            project=project.key if project is not None else None,
            zh=zh,
        )
        return env, bot_context, project

    async def _register_child_channel(
        self,
        child: _Child,
        workspace: str | None,
        request: InvocationRequest,
        hold: Any,
    ) -> tuple[InvocationRequest, Any, dict[str, str], BotProjectRecord | None]:
        iso_root = Path(hold.info.path) if hold.info else None
        if child.target.bot is not None:
            env, bot_context, bot_project = await self._prepare_bot_child(
                child.target,
                child.id,
                workspace,
                iso_root,
                child.request.session_id,
                zh=chinese_task(request.prompt),
            )
            return (
                replace(request, bot_context=bot_context),
                replace(hold, request=replace(hold.request, bot_context=bot_context)),
                env,
                bot_project,
            )
        env = await self.conversations.collab.register_worker_channel(
            invocation_id=child.id,
            workspace_id=workspace or "",
            conversation_id="",
            isolated_root=iso_root,
        )
        return request, hold, env, None

    def _refuse_frozen(self, target: Target) -> None:
        """A queued worker may have been accepted before the user froze its CLI."""
        provider_health.check_frozen(
            self.conversations.root,
            target.provider,
            target.account,
            provider_health.model_option(target.options),
            resume=target.resumed is not None,
        )

    async def _launch(self, group: _Group, child: _Child) -> None:
        conversations = self.conversations
        req, target = child.request, child.target
        workspace = group.workspace
        writing = req.access == "write"
        async with conversations.writer_locks[workspace] if writing else nullcontext():
            isolated = req.isolation
            if writing and not isolated:
                others = conversations.running_writer_cwds(None, workspace=workspace)
                if others and await asyncio.to_thread(shares_work_tree, target.cwd, others):
                    if req.session_id:
                        raise ValueError(
                            "Another writer owns this checkout. Resume after it finishes."
                        )
                    isolated = True
            if req.session_id and group_session(conversations, group.spec, req.session_id).id != (
                target.resumed.id if target.resumed else None
            ):
                raise ValueError("Worker session changed since dispatch")
            if target.cwd.resolve() != target.cwd:
                raise ValueError("Worker directory was redirected")
            acquired = None
            hold = None
            try:
                if not target.cwd.is_dir() and target.resumed:
                    acquired = await conversations.acquire_resumed_isolation(
                        target.cwd, target.resumed, None, manager_workspace=workspace
                    )
                request = InvocationRequest(
                    provider=target.provider,
                    account=target.account,
                    prompt=req.prompt,
                    cwd=target.cwd,
                    session_id=req.session_id,
                    provider_options=target.options,
                    read_only=not writing,
                    swarm_role="worker",
                )
                request = await conversations.probe_launch(request)
                if acquired and target.resumed:
                    hold = conversations.bind_resumed_isolation(request, acquired, target.resumed)
                    acquired = None
                else:
                    hold = await conversations.acquire_task_isolation(
                        request,
                        None,
                        isolation_requested=isolated,
                        isolation_ref=child.isolation_ref,
                        resumed_task=target.resumed,
                        manager_workspace=workspace,
                    )
                request, hold, env, bot_project = await self._register_child_channel(
                    child, workspace, request, hold
                )
                root = group.spec.root_invocation_id
                parent_task = self._task(root)
                cancel = self.manager.cancel_event_of(root)
                if not cancel or cancel.is_set() or child.cancelled:
                    raise ValueError("Parent stopped")
                bot = target.bot
                started = conversations.start_task(
                    request,
                    req.prompt.splitlines()[0][:30],
                    None,
                    manager_workspace=workspace,
                    role=req.role,
                    seat=target.seat,
                    access=req.access,
                    hold=hold,
                    reserved_id=child.id,
                    worker_channel_env=env,
                    bot=bot.id if bot is not None else None,
                    bot_dir=str(bot.local_dir()) if bot is not None else None,
                    bot_memory_mode="auto" if bot is not None else None,
                    bot_general_memory=target.include_general if bot is not None else None,
                    bot_memory_layout=(3 if bot.scoped_memory else None) if bot else None,
                    bot_project=bot_project,
                    keep_warm=False,
                    lineage=TaskLineage(
                        child.id,
                        root,
                        2,
                        parent_invocation_id=root,
                        dispatched_by=_dispatcher_name(parent_task),
                        dispatched_by_invocation_id=root,
                        swarm_role="worker",
                    ),
                )
            except BaseException:
                conversations.collab.revoke_worker_channel(child.id)
                if hold:
                    await conversations.give_back_isolation(hold)
                elif acquired:
                    await conversations.give_back_resumed(acquired)
                raise
            child.conversation = started.conversation_id
            conversations.collab.sidecar.bind_conversation(
                child.id, started.conversation_id, workspace_id=workspace
            )

    async def _cancel(self, child: _Child) -> None:
        if child.queued:
            child.cancelled = True
        if child.id in self.manager.active_ids():
            self.conversations.collab.revoke_worker_channel(child.id)
            await self.manager.cancel(child.id)
        await self.conversations.wait_settled(child.id)
        self.manager.mark_result_read(child.id)

    async def settle(self, handle: str) -> None:
        """Also runs from the collector if preparing a continuation failed outside the callback."""
        group = self.groups.get(handle)
        if not group:
            return
        await asyncio.gather(*(self._cancel(c) for c in group.children.values() if not c.received))
        snapshot = self.snapshot(handle)
        if snapshot:
            self.finished[handle] = {**snapshot, "phase": "finished"}
        self.groups.pop(handle, None)
        for child in group.children.values():
            self.parents.pop(child.id, None)
            if child.conversation:
                # The sub-boss already received it; keep it out of the top boss's inbox.
                self.conversations.delivered_tasks.add(child.id)

    async def _report(self, child: _Child) -> dict[str, object]:
        task = self._task(child.id)
        report: dict[str, object] = {
            "event": "child_result",
            "invocation_id": child.id,
            "title": child.request.prompt.splitlines()[0][:30],
            "status": "cancelled"
            if child.cancelled
            else "failed"
            if child.error or not task
            else task.status,
        }
        if child.target.bot is not None:
            report["bot"] = child.target.bot.id  # also when it failed before a task was saved
        if child.error:
            report["error"] = child.error
        if task:
            report.update(elapsed_ms=task.elapsed_ms, output=task.output)
            if task.session_id:
                report["session_id"] = task.session_id
            if ref := self.conversations.task_message_id(child.id):
                report["message_id"] = ref
            if task.error:
                report["error"] = task.error
            if task.capture_incomplete:
                report["capture_incomplete"] = True
            if task.isolation_path:
                # Group dispatch acknowledges the queue before a worktree exists.
                report.update(
                    isolation_path=task.isolation_path, isolation_branch=task.isolation_branch
                )
            if summary := self.conversations.isolation_summaries.get(child.id):
                report["isolation"] = {"uncommitted": summary.uncommitted, "error": summary.error}
            warnings = list(self.conversations.settlement_warnings.get(child.id, []))
            result = await self.manager.wait(child.id)
            if result and result.warnings:
                warnings.extend(result.warnings)
            if warnings:
                report["warnings"] = warnings
        project_report(report, self.conversations)
        return report

    async def _events(self, group: _Group) -> list[dict[str, object]]:
        events: list[dict[str, object]] = []
        for child in group.children.values():
            if child.received:
                continue
            if child.queued:
                running, limit = self.conversations.capacity()
                if running >= limit:
                    continue
                try:
                    self._refuse_frozen(child.target)
                    await self._launch(group, child)
                except CapacityError:
                    continue
                except (OSError, ValueError, KeyError) as exc:
                    child.error = mask_secrets(str(exc)) or "start_failed"
            if child.id in self.manager.active_ids():
                if child.answers:
                    await self._deliver_answers(child)
                for item in self._pending(child):
                    key = str(item.get("ask_id") or item.get("prompt_id") or item.get("code"))
                    if key not in child.notified:
                        events.append({"invocation_id": child.id, **item})
                        child.notified.add(key)
                self._sync_prompt_slot(child)
                continue
            await self.conversations.wait_settled(child.id)
            events.append(await self._report(child))
            self.manager.mark_result_read(child.id)
            child.received = True
        return events

    async def turn_complete(self, handle: str, result: InvocationResult) -> TurnContinuation | None:
        group = self.groups[handle]
        if all(c.received for c in group.children.values()):
            return None
        cancel = self.manager.cancel_event_of(handle)
        assert cancel
        if result.status != InvocationStatus.SUCCEEDED or cancel.is_set():
            await self.settle(handle)
            error = self.manager.cancel_error_of(handle)
            if result.status == InvocationStatus.SUCCEEDED and error.code == HOST_CLOSED:
                # Its workers were cut short, so this turn was not the lead's last word.
                return TurnContinuation(
                    terminal_result=replace(result, status=InvocationStatus.CANCELLED, error=error)
                )
            return None
        if not result.session_id:
            await self.settle(handle)
            return TurnContinuation(
                terminal_result=replace(
                    result,
                    status=InvocationStatus.FAILED,
                    error=InvocationError(
                        "swarm_no_session", "CLI provided no session for worker updates"
                    ),
                )
            )
        try:
            return await self._sleep(group, result, cancel)
        except BaseException:
            await asyncio.shield(self.settle(handle))
            raise

    async def _sleep(
        self, group: _Group, result: InvocationResult, cancel: asyncio.Event
    ) -> TurnContinuation:
        conversations = self.conversations
        handle = group.spec.root_invocation_id
        request = self.manager.request_of(handle)
        assert request and result.session_id
        await conversations.collab.wait_for_steers(handle)
        conversations.record_turn(handle, result, waiting_children=True)
        conversations.collab.revoke_worker_channel(handle)
        conversations.release_run_slot(handle)
        group.sleeping = True
        self.manager.set_awaiting_delegates(handle, True, doing="waiting_children")
        events: list[dict[str, object]] = []
        probed = False
        probed_launch: object = None
        while not cancel.is_set():
            events.extend(await self._events(group))
            pending_asks = sum(
                self.conversations.collab.sidecar.pending_ask_count(child.id)
                for child in group.children.values()
            )
            # Keep the completed turn's output visible while this invocation still waits.
            conversations.timelines.phase(handle, "waiting_children", pending_asks)
            conversations.set_swarm_phase(handle, "waiting_children", pending_asks=pending_asks)
            head = conversations.collab.queue.peek_next(handle)
            guided = head is not None and head.queue_id in group.guidance_ids
            if (events or guided) and not cancel.is_set():
                if not probed:
                    ready, probed_launch = await _probe_or_cancel(conversations, request, cancel)
                    if not ready:
                        break
                    probed = True
                    # Re-check events and queue head: queued guidance may have been withdrawn
                    # while probing, so never wake the sub-boss with an empty update.
                    continue
                if self._claim(handle):
                    break
            else:
                probed = False
                probed_launch = None
            await _pause(cancel)
        if cancel.is_set():
            await self.settle(handle)
            return TurnContinuation(
                terminal_result=replace(
                    result,
                    status=InvocationStatus.CANCELLED,
                    error=error
                    if (error := self.manager.cancel_error_of(handle)).code == HOST_CLOSED
                    else InvocationError("cancelled", "Cancelled while waiting for workers"),
                )
            )
        group.sleeping = False
        active = [c.id for c in group.children.values() if not c.received]
        batch: dict[str, object] = {"events": events, "pending": active}
        if events and (
            conflicts := await wait_conflicts(
                conversations, set(group.children), team=group.conflicts
            )
        ):
            batch.update(
                file_conflicts=conflicts[:MAX_WAIT_FILE_CONFLICTS],
                file_conflicts_total=len(conflicts),
            )
        data = json.dumps(batch, ensure_ascii=False)
        message = (
            REPORT_NOTICE + "\n<swarm_updates>" + escape(data, quote=False) + "</swarm_updates>\n"
            "Answer questions, review results, or rework with --session-id. Permission requests "
            "may only be denied or escalated via ask with both IDs. End this turn while workers "
            "are running; deliver a summary after all results are verified."
        )
        # Only sleeping steers are at the front, newest first. Leave ordinary queued
        # turns to settlement, and keep supervisor instructions outside untrusted child data.
        queue = conversations.collab.queue
        guidance: list[str] = []
        while (item := queue.peek_next(handle)) and item.queue_id in group.guidance_ids:
            queue.pop_next(handle)
            guidance.append(mask_secrets(item.message))
        group.guidance_ids.clear()
        if guidance:
            instructions = json.dumps(guidance[::-1], ensure_ascii=False)
            message += (
                "\nSupervisor guidance (in order sent)\n<supervisor_guidance>"
                + escape(instructions, quote=False)
                + "</supervisor_guidance>"
            )
        env = await conversations.collab.register_worker_channel(
            invocation_id=handle,
            workspace_id=group.workspace or "",
            conversation_id=group.spec.group_conversation_id,
            isolated_root=group.isolated_root,
            allowed_refs=group.refs,
            swarm=group.spec,
            resume_session=(request.provider, result.session_id),
        )
        next_request = replace(
            request,
            prompt=message,
            session_id=result.session_id,
            context_data="",
            launch_probe=probed_launch,
        )
        await conversations.append_turn_task(handle, next_request, message)
        conversations.timelines.phase(handle, "processing_updates")
        conversations.set_swarm_phase(handle, "processing_updates")
        return TurnContinuation(request=next_request, extra_env=env)


async def _probe_or_cancel(
    conversations: Conversations, request: InvocationRequest, cancel: asyncio.Event
) -> tuple[bool, object]:
    """Probe the CLI off the event loop before taking a slot; stop waiting at once on cancel."""
    if get_adapter(request.provider).launch_probe(request) is None:
        return True, None
    probe_task = asyncio.create_task(conversations.probe_launch(request))
    cancel_task = asyncio.create_task(cancel.wait())
    try:
        done, pending = await asyncio.wait(
            (probe_task, cancel_task), return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        if probe_task in done and not cancel.is_set():
            return True, probe_task.result().launch_probe
        with suppress(asyncio.CancelledError):
            await probe_task
        return False, None
    finally:
        if not cancel_task.done():
            cancel_task.cancel()
        with suppress(asyncio.CancelledError):
            await cancel_task


async def _pause(cancel: asyncio.Event) -> None:
    # Account locks may be released by another service process.
    with suppress(TimeoutError):
        await asyncio.wait_for(cancel.wait(), 0.15)
