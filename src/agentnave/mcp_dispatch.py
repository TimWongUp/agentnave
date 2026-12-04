"""Start or resume one CLI task, or start a batch with decision-model seat selection."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidatorFunctionWrapHandler,
    WrapValidator,
)

from agentnave import mcp_runtime as runtime
from agentnave.conversations_store import normalize_role
from agentnave.mcp_isolated import IsolationInput
from agentnave.mcp_payloads import BatchStartPayload, NotStartedPayload, TaskStartPayload
from agentnave.mcp_recommend import (
    choose_auto_seat,
    forwarded_decision_brief,
    recommendation_payload,
)
from agentnave.mcp_runtime import (
    ManagerModel,
    ManagerSessionId,
    Runtime,
    _conversations,
    _manager,
    _short_title,
    _title_from_prompt,
    _unreceived,
)
from agentnave.mcp_tasks import (
    TaskLaunch,
    _known_invocation,
    _known_round,
    launch_task,
    waited_dispatch,
)
from agentnave.members import (
    OrchestrationRole,
    ProviderName,
    SettingsFileError,
    orchestration_decision,
)
from agentnave.models import ACCOUNT_ID, InvocationRequest, ProviderOption
from agentnave.orchestration_roles import AUTO_SEAT, ReviewSlot
from agentnave.review_slots import is_legacy_review_role, is_review_slot
from agentnave.seat_recommendation import (
    Recommendation,
    RecommendationError,
    recommend_many,
)
from agentnave.transport.references import ForwardMode, ForwardSpecs

MAX_TASKS = 8


def _own_seat(value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
    """While the user's own seats are effective, any identifier reaches the seat checks of
    start_agent, which name unknown ones; review slots and legacy review aliases also pass
    directly; otherwise the published enum decides alone.

    Effective decision seats are listed by list_members.
    """
    if isinstance(value, str):
        stripped = value.strip()
        if is_review_slot(stripped) or is_legacy_review_role(stripped):
            return stripped
        if orchestration_decision(runtime.HOST):
            if not 1 <= len(value) <= 128:
                raise ValueError("seat must be a seat identifier from list_members")
            return value
    return handler(value)


class StartTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: Annotated[str, Field(min_length=1, description="Self-contained task brief.")]
    access: Literal["read", "write"] | None = None
    seat: Annotated[OrchestrationRole | ReviewSlot | None, WrapValidator(_own_seat)] = None
    cwd: Annotated[str | None, Field(min_length=1)] = None
    session_id: Annotated[str | None, Field(min_length=1)] = None
    provider: ProviderName | None = None
    provider_options: dict[str, ProviderOption] | None = None
    account: Annotated[str | None, Field(pattern=ACCOUNT_ID)] = None
    conversation_id: str | None = None
    role: str | None = None
    isolation: IsolationInput | None = None
    forward: ForwardSpecs | None = None
    forward_mode: ForwardMode = "auto"
    board_keys: Annotated[list[str] | None, Field(max_length=64)] = None
    authorized_refs: Annotated[list[str] | None, Field(max_length=32)] = None
    enable_worker_channel: bool = False


@dataclass(frozen=True)
class Dispatch:
    cwd: str | None
    title: str | None
    manager_model: str | None
    manager_session_id: str | None

    def launch(self, task: StartTask, seat: str | None, *, automatic: bool = False) -> TaskLaunch:
        return TaskLaunch(
            prompt=task.prompt,
            provider=task.provider,
            cwd=task.cwd or self.cwd,
            session_id=task.session_id,
            provider_options=task.provider_options,
            account=task.account,
            conversation_id=task.conversation_id,
            title=self.title if self.title is not None else _title_from_prompt(task.prompt),
            role=task.role,
            seat=seat,
            forward=task.forward,
            forward_mode=task.forward_mode,
            access=task.access,
            isolation=IsolationInput() if automatic else task.isolation,
            manager_model=self.manager_model,
            manager_session_id=self.manager_session_id,
            isolation_auto=automatic,
            board_keys=task.board_keys,
            authorized_refs=task.authorized_refs,
            enable_worker_channel=task.enable_worker_channel,
        )


async def start_agent(
    tasks: Annotated[list[StartTask], Field(min_length=1, max_length=MAX_TASKS)],
    cwd: Annotated[str | None, Field(min_length=1, description="Default task directory.")] = None,
    title: Annotated[str | None, AfterValidator(_short_title)] = None,
    manager_session_id: ManagerSessionId = None,
    manager_model: ManagerModel = None,
    wait: bool = False,
    *,
    ctx: Context[Runtime],
) -> Annotated[CallToolResult, dict[str, Any]]:
    """Start or resume private CLI subagents. Pass 1–8 tasks with a prompt and an absolute cwd
    (shared cwd is the default). Set access to read for investigation or write for edits.
    Use a seat from list_members or seat="auto" in decision mode. The external decision model receives
    briefs (shortened when long), so omit secrets.

    A single task can resume a native session_id in this workspace and inherit its cwd.
    Re-pass access on resume. Set isolation only on a new task to create a Git worktree.
    The optional title is up to 48 columns and defaults to the brief's first line.
    wait=true collects the single invocation for up to 270 seconds.

    Multiple tasks require decision mode and access on each item. Omit seat, provider,
    provider_options, account, conversation_id, session_id and wait. Insufficient slots
    reject the call. With two or more writers, each gets a worktree. Results follow input
    order and identify items that failed to start. See agentnave-manager for optional fields.
    """
    dispatch = Dispatch(cwd, title, manager_model, manager_session_id)
    payload: TaskStartPayload | BatchStartPayload
    if len(tasks) == 1:
        payload = await _start_one(ctx, tasks[0], dispatch, wait)
    else:
        if wait:
            raise ToolError("wait=true is only supported for one task. Nothing was started.")
        payload = await _start_batch(ctx, tasks, dispatch)
    return CallToolResult(content=[], structured_content=dict(payload))


async def _start_one(
    ctx: Context[Runtime], task: StartTask, dispatch: Dispatch, wait: bool
) -> TaskStartPayload:
    session_id = task.session_id
    if task.isolation is not None and session_id is not None:
        raise ToolError(
            "isolation cannot be combined with session_id; omit isolation when resuming a thread."
        )
    if session_id is not None and (
        _known_invocation(_manager(ctx), session_id) or _known_round(ctx, session_id)
    ):
        raise ToolError(
            "session_id is an AgentNave handle, not a native session. Use the session_id from "
            "the finished wait result or read_conversation."
        )
    requested = cast(str | None, task.seat)
    recommendation: Recommendation | None = None
    if requested == AUTO_SEAT:
        recommendation = await choose_auto_seat(
            forwarded_decision_brief(ctx, task.prompt, task.forward, dispatch.manager_session_id),
            task.access,
            task.provider,
            task.cwd or dispatch.cwd,
            session_id,
            task.isolation is not None,
        )
        requested = recommendation.seat
    payload = await launch_task(ctx, dispatch.launch(task, requested))
    if recommendation is not None:
        payload["recommendation"] = recommendation_payload(recommendation, payload)
    invocation_id = payload.get("invocation_id")
    if invocation_id is None:
        return payload
    return await waited_dispatch(payload, invocation_id, wait, dispatch.manager_session_id, ctx)


def _unusable(index: int, problem: str) -> ToolError:
    return ToolError(f"tasks[{index}]: {problem}. Nothing was started. Correct and retry.")


def _check_batch_tasks(tasks: list[StartTask], cwd: str | None) -> None:
    """Reject the whole batch on invalid fields, cwd or role before making a decision."""
    single_only = {
        "seat",
        "provider",
        "provider_options",
        "account",
        "conversation_id",
        "session_id",
    }
    for index, one in enumerate(tasks):
        if one.access is None:
            raise _unusable(index, "access is required for each task in a batch")
        if invalid := single_only & one.model_fields_set:
            raise _unusable(index, f"only valid with one task: {', '.join(sorted(invalid))}")
        where = one.cwd or cwd
        if where is None:
            raise _unusable(index, "cwd is required: pass it here or at the top level")
        try:
            InvocationRequest(provider="codex", prompt="-", cwd=Path(where))
            normalize_role(one.role)
        except ValueError as exc:
            raise _unusable(index, str(exc)) from exc


def _check_capacity(ctx: Context[Runtime], wanted: int) -> None:
    try:
        running, limit = _conversations(ctx).capacity()
    except SettingsFileError as exc:
        raise ToolError(f"{exc}. Nothing was started. Correct and retry.") from exc
    if wanted > min(limit, MAX_TASKS):
        raise ToolError(
            f"too_many_tasks: {wanted} tasks given; at most {min(limit, MAX_TASKS)} at once "
            f"(the App limit is {limit}, and {MAX_TASKS} is the most one call takes). "
            "Nothing was started."
        )
    if running + wanted > limit:
        raise ToolError(
            f"capacity: {running} CLI runs are active or held by serial rounds for their next "
            f"seat, and this would start {wanted}; the AgentNave App limits this server to "
            f"{limit} at once. Nothing was started. Wait for some to finish, then retry."
        )


def _not_started(
    code: str, message: str, recommendation: Recommendation | None = None
) -> NotStartedPayload:
    payload: NotStartedPayload = {
        "status": "not_started",
        "error": {"code": code, "message": message},
    }
    if recommendation is not None:
        payload["recommendation"] = recommendation_payload(recommendation)
    return payload


async def _start_batch(
    ctx: Context[Runtime], tasks: list[StartTask], dispatch: Dispatch
) -> BatchStartPayload:
    if not orchestration_decision(runtime.HOST):
        raise ToolError(
            "not_enabled: Seat recommendation is not enabled for this boss; start tasks one "
            "at a time."
        )
    _check_capacity(ctx, len(tasks))
    _check_batch_tasks(tasks, dispatch.cwd)
    manager_session_id = dispatch.manager_session_id
    briefed: list[tuple[str, Literal["read", "write"], bool]] = []
    by_index: dict[int, Recommendation | RecommendationError | ToolError] = {}
    indices: list[int] = []
    for index, one in enumerate(tasks):
        try:
            brief = forwarded_decision_brief(ctx, one.prompt, one.forward, manager_session_id)
        except ToolError as exc:
            by_index[index] = exc
        else:
            indices.append(index)
            assert one.access is not None  # checked for the batch before any decision
            briefed.append((brief, one.access, one.isolation is not None))
    try:
        found = (
            await recommend_many(
                briefed,
                runtime.HOST,
                runtime.task_excluded_providers(),
            )
            if briefed
            else []
        )
    except RecommendationError as exc:
        raise ToolError(f"{exc.code}: {exc.message}") from None
    by_index.update(zip(indices, found, strict=True))
    # Writers started together get a directory each, unless the task asked for its own.
    isolate = sum(one.access == "write" for one in tasks) >= 2
    results: list[TaskStartPayload | NotStartedPayload] = []
    for index, one in enumerate(tasks):
        chosen = by_index[index]
        if isinstance(chosen, ToolError):
            results.append(_not_started("invalid_forward", str(chosen)))
        elif isinstance(chosen, RecommendationError):
            results.append(_not_started(chosen.code, chosen.message))
        else:
            results.append(await _started(ctx, one, chosen, isolate, dispatch))
    conversations = _conversations(ctx)
    ctx.request_context.lifespan_context.refresh_inbox()
    payload: BatchStartPayload = {"results": results}
    if any(item["status"] != "not_started" for item in results):
        if unreceived := _unreceived(conversations, manager_session_id):
            payload["unreceived"] = unreceived
        payload["next"] = runtime.wait_guidance(
            ctx=ctx, boss_key=conversations.boss_key_of(manager_session_id)
        )
    return payload


async def _started(
    ctx: Context[Runtime],
    one: StartTask,
    chosen: Recommendation,
    isolate: bool,
    dispatch: Dispatch,
) -> TaskStartPayload | NotStartedPayload:
    """Start one chosen seat through start_agent's path; a failure belongs to this task alone."""
    automatic = isolate and one.access == "write" and one.isolation is None
    try:
        payload = await launch_task(ctx, dispatch.launch(one, chosen.seat, automatic=automatic))
    except (ToolError, ValueError, OSError) as exc:
        return _not_started("start_failed", str(exc), chosen)
    payload["recommendation"] = recommendation_payload(chosen, payload)
    if payload.get("reason") == "native_seat":
        # The seat is resolved again at start, so the guidance follows what start chose.
        message = f"the chosen seat {chosen.seat} ({chosen.role}) is the host's own CLI, so nothing was started. "
        payload["error"] = {"code": "native_seat", "message": message + payload.get("message", "")}
    return payload
