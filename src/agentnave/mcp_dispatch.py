"""Start or resume one CLI task, or start a batch; optionally wait until all of them end."""

from __future__ import annotations

from dataclasses import dataclass, field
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
from agentnave.bots import general_memory_authorized, resolve_bot_identifier
from agentnave.conversations_store import normalize_role
from agentnave.mcp_bots import (
    _launch_bot_with_reselection,  # pyright: ignore[reportPrivateUsage]
    _resolve_specialist,  # pyright: ignore[reportPrivateUsage]
)
from agentnave.mcp_gather import point_at_wait, wait_for_handles
from agentnave.mcp_isolated import IsolationInput
from agentnave.mcp_payloads import BatchStartPayload, NotStartedPayload, TaskStartPayload
from agentnave.mcp_recommend import (
    check_auto_seat,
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
)
from agentnave.mcp_tasks import (
    TaskLaunch,
    _known_invocation,
    _known_round,
    launch_task,
)
from agentnave.members import (
    OrchestrationRole,
    ProviderName,
    SettingsFileError,
    orchestration_decision,
    orchestration_enabled,
)
from agentnave.models import ACCOUNT_ID, InvocationRequest, ProviderOption
from agentnave.orchestration_roles import AUTO_SEAT, ReviewSlot
from agentnave.review_slots import is_legacy_review_role, is_review_slot
from agentnave.seat_recommendation import (
    BatchTaskSpec,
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
    bot: Annotated[
        str | None,
        Field(min_length=1, max_length=128, description="Specialist id or unique name."),
    ] = None
    cwd: Annotated[str | None, Field(min_length=1)] = None
    session_id: Annotated[str | None, Field(min_length=1)] = None
    provider: ProviderName | None = None
    provider_options: Annotated[
        dict[str, ProviderOption] | None,
        Field(
            description=(
                "Only what the user named, usually model and effort; "
                "list_members(provider=...) shows each CLI's models and other keys."
            )
        ),
    ] = None
    account: Annotated[str | None, Field(pattern=ACCOUNT_ID)] = None
    conversation_id: str | None = None
    role: str | None = None
    isolation: IsolationInput | None = None
    forward: Annotated[
        ForwardSpecs | None,
        Field(
            description=(
                "Pass wait message_id as data: successful tasks or committed meeting entries "
                "in your workspace or a claimed source. Combine with session_id."
            )
        ),
    ] = None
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
    earlier_writers: list[Path] = field(default_factory=list[Path])

    def launch(self, task: StartTask, seat: str | None) -> TaskLaunch:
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
            isolation=task.isolation,
            manager_model=self.manager_model,
            manager_session_id=self.manager_session_id,
            board_keys=task.board_keys,
            authorized_refs=task.authorized_refs,
            enable_worker_channel=task.enable_worker_channel,
            earlier_writers=self.earlier_writers,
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
    """Dispatch 1-8 tasks (`prompt`, abs `cwd`; top-level default).
    Set `access` and `seat` (`auto` may pick a specialist; external model sees brief,
    omit secrets) or `bot`. `session_id` resumes one non-bot.
    Use `forward` for data, also on resume; prompt only new decisions and requirements.
    `isolation: {}` or concurrent writes use worktrees. `wait=true` waits <=270s.
    Advanced: `agentnave-manager`.
    """
    from agentnave.update_guard import UpdateGuardError, ensure_new_work_allowed

    try:
        ensure_new_work_allowed(_conversations(ctx).root, action="启动或续接子代理")
    except UpdateGuardError as exc:
        raise ToolError(str(exc)) from exc
    dispatch = Dispatch(cwd, title, manager_model, manager_session_id)
    payload: TaskStartPayload | BatchStartPayload
    if len(tasks) == 1:
        payload = await _start_one(ctx, tasks[0], dispatch)
        started = [payload]
    else:
        payload = await _start_batch(ctx, tasks, dispatch)
        started = payload["results"]
    handles = [item["invocation_id"] for item in started if "invocation_id" in item]
    if handles:
        if wait and len(handles) == len(started):
            await wait_for_handles(
                ctx, payload, handles, manager_session_id, tool_name="start_agent"
            )
        else:
            point_at_wait(ctx, payload, manager_session_id)
    return CallToolResult(content=[], structured_content=dict(payload))


def _bot_task_conflict(task: StartTask, *, matched_bot: str | None = None) -> str | None:
    if task.bot is None and matched_bot is None:
        return None
    subject = f"auto-matched specialist {matched_bot!r}" if task.bot is None else "bot"
    if (refusal := runtime.meetings_only_refusal("start_agent")) is not None:
        return refusal
    if not orchestration_enabled(runtime.HOST):
        return (
            "start_agent cannot dispatch specialists when orchestration is off for this host; "
            "use start_bot for direct specialist invocation, or enable orchestration in the "
            "AgentNave App"
        )
    if task.session_id is not None:
        return (
            f"{subject} cannot be combined with session_id in start_agent; "
            "use start_bot(bot=..., session_id=...) to resume a specialist thread"
        )
    if task.conversation_id is not None:
        return f"{subject} cannot be combined with conversation_id in start_agent; use start_bot"
    if task.provider is not None:
        return (
            f"{subject} cannot be combined with provider; a specialist runs in a clean environment "
            "selected by its seat or legacy binding"
        )
    if task.account is not None:
        return f"{subject} cannot be combined with account; a specialist runs in its own clean environment"
    if task.provider_options is not None:
        return (
            f"{subject} cannot be combined with provider_options; pass seat to choose the "
            "specialist's execution configuration"
        )
    seat = cast(str | None, task.seat)
    if seat is not None and (is_review_slot(seat.strip()) or is_legacy_review_role(seat.strip())):
        return f"{subject} cannot be combined with review slot {seat!r}"
    return None


async def _launch_specialist_from_dispatch(
    ctx: Context[Runtime],
    task: StartTask,
    dispatch: Dispatch,
    *,
    bot_identifier: str,
    seat: str | None,
    recommendation: Recommendation | None,
    allow_seat_fallback: bool = False,
) -> TaskStartPayload:
    if conflict := _bot_task_conflict(task, matched_bot=bot_identifier):
        raise ToolError(conflict)
    conversations = _conversations(ctx)
    config = _resolve_specialist(bot_identifier, conversations.root)
    effective_access: Literal["read", "write"] = task.access or "read"
    pinned = (
        recommendation is not None
        and recommendation.provider is not None
        and recommendation.account is not None
        and recommendation.model is not None
    )
    target_seat = (recommendation.seat or None) if pinned and recommendation is not None else seat
    include_general = general_memory_authorized(conversations.host, conversations.root)
    return await _launch_bot_with_reselection(
        ctx,
        config,
        seat=target_seat,
        prompt=task.prompt,
        cwd=task.cwd or dispatch.cwd,
        title=dispatch.title if dispatch.title is not None else _title_from_prompt(task.prompt),
        session_id=None,
        access=effective_access,
        manager_session_id=dispatch.manager_session_id,
        manager_model=dispatch.manager_model,
        include_general=include_general,
        provider=recommendation.provider if pinned and recommendation is not None else None,
        account=recommendation.account if pinned and recommendation is not None else None,
        model=recommendation.model if pinned and recommendation is not None else None,
        effort=recommendation.effort if pinned and recommendation is not None else None,
        allow_seat_fallback=allow_seat_fallback and bool(target_seat),
        boss_bot=True,
        isolation=task.isolation,
        earlier_writers=dispatch.earlier_writers,
        forward=task.forward,
        forward_mode=task.forward_mode,
        board_keys=task.board_keys,
        authorized_refs=task.authorized_refs,
    )


async def _start_one(
    ctx: Context[Runtime], task: StartTask, dispatch: Dispatch
) -> TaskStartPayload:
    if conflict := _bot_task_conflict(task):
        raise ToolError(conflict)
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
    if task.bot is not None:
        conversations = _conversations(ctx)
        config = _resolve_specialist(task.bot, conversations.root)
        where = task.cwd or dispatch.cwd
        if where is None:
            raise ToolError("cwd is required for a new task; pass an absolute existing directory")
        if problem := _new_task_problem(task, where):
            raise ToolError(problem)
        _check_capacity(ctx, 1)
        if requested == AUTO_SEAT or (
            requested is None
            and config.legacy_binding() is None
            and orchestration_decision(runtime.HOST)
        ):
            access = check_auto_seat(task.access, task.provider, where, session_id)
            recommendation = await choose_auto_seat(
                forwarded_decision_brief(
                    ctx, task.prompt, task.forward, dispatch.manager_session_id
                ),
                access,
                task.isolation is not None,
                bot=config.id,
            )
            requested = recommendation.seat or None
        payload = await _launch_specialist_from_dispatch(
            ctx,
            task,
            dispatch,
            bot_identifier=config.id,
            seat=requested,
            recommendation=recommendation,
            allow_seat_fallback=recommendation is not None and bool(recommendation.seat),
        )
        if recommendation is not None:
            payload["recommendation"] = recommendation_payload(recommendation, payload)
        return payload

    if requested == AUTO_SEAT:
        where = task.cwd or dispatch.cwd
        access = check_auto_seat(task.access, task.provider, where, session_id)
        assert where is not None  # checked above
        if problem := _new_task_problem(task, where):
            raise ToolError(problem)
        _check_capacity(ctx, 1)
        recommendation = await choose_auto_seat(
            forwarded_decision_brief(ctx, task.prompt, task.forward, dispatch.manager_session_id),
            access,
            task.isolation is not None,
        )
        if recommendation.bot is not None:
            payload = await _launch_specialist_from_dispatch(
                ctx,
                task,
                dispatch,
                bot_identifier=recommendation.bot,
                seat=recommendation.seat or None,
                recommendation=recommendation,
                allow_seat_fallback=bool(recommendation.seat),
            )
            payload["recommendation"] = recommendation_payload(recommendation, payload)
            return payload
        requested = recommendation.seat
    payload = await launch_task(ctx, dispatch.launch(task, requested))
    if recommendation is not None:
        payload["recommendation"] = recommendation_payload(recommendation, payload)
    return payload


def _unusable(index: int, problem: str) -> ToolError:
    return ToolError(f"tasks[{index}]: {problem}. Nothing was started. Correct and retry.")


def _bot_has_legacy_binding(identifier: str, root: Path) -> bool:
    try:
        return resolve_bot_identifier(identifier, root=root).legacy_binding() is not None
    except ValueError:
        return False


def _auto(task: StartTask, decision: bool, root: Path) -> bool:
    """Whether the decision model picks this batch item's seat."""
    seat = cast(str | None, task.seat)
    if task.bot is not None:
        if not decision:
            return False
        if seat == AUTO_SEAT:
            return True
        return seat is None and not _bot_has_legacy_binding(task.bot, root)
    return decision and (seat == AUTO_SEAT or (seat is None and task.provider is None))


def _new_task_problem(task: StartTask, cwd: str) -> str | None:
    """What a new task's cwd or role gets wrong, checked before any decision or start."""
    try:
        InvocationRequest(provider="codex", prompt="-", cwd=Path(cwd))
        normalize_role(task.role)
    except ValueError as exc:
        return str(exc)
    return None


def _check_batch_tasks(tasks: list[StartTask], cwd: str | None, decision: bool, root: Path) -> None:
    """Reject the whole batch on invalid fields, cwd or role before making a decision."""
    for index, one in enumerate(tasks):
        if conflict := _bot_task_conflict(one):
            raise _unusable(index, conflict)
        if continued := {"session_id", "conversation_id"} & one.model_fields_set:
            raise _unusable(index, f"only valid with one task: {', '.join(sorted(continued))}")
        where = one.cwd or cwd
        if where is None:
            raise _unusable(index, "cwd is required: pass it here or at the top level")
        if problem := _new_task_problem(one, where):
            raise _unusable(index, problem)
        if _auto(one, decision, root):
            if one.access is None:
                raise _unusable(index, "seat='auto' needs access (read or write)")
            if one.provider is not None:
                raise _unusable(index, "seat='auto' cannot be combined with provider")
        elif one.bot is not None:
            if cast(str | None, one.seat) == AUTO_SEAT:
                raise _unusable(index, "seat='auto' requires decision mode")
        elif one.seat is None and one.provider is None:
            raise _unusable(index, "pass provider, or seat")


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


type _Choice = Recommendation | RecommendationError | ToolError


async def _recommended(
    ctx: Context[Runtime], tasks: list[StartTask], dispatch: Dispatch, decision: bool, root: Path
) -> dict[int, _Choice]:
    """The decision model's seats for the batch items it picks, from one request."""
    by_index: dict[int, _Choice] = {}
    briefed: list[BatchTaskSpec] = []
    indices: list[int] = []
    for index, one in enumerate(tasks):
        if not _auto(one, decision, root):
            continue
        try:
            brief = forwarded_decision_brief(
                ctx, one.prompt, one.forward, dispatch.manager_session_id
            )
        except ToolError as exc:
            by_index[index] = exc
        else:
            indices.append(index)
            assert one.access is not None  # checked for the batch before any decision
            briefed.append((brief, one.access, one.isolation is not None, one.bot))
    if not briefed:
        return by_index
    try:
        found = await recommend_many(briefed, runtime.HOST, runtime.task_excluded_providers())
    except RecommendationError as exc:
        raise ToolError(f"{exc.code}: {exc.message}") from None
    by_index.update(zip(indices, found, strict=True))
    return by_index


async def _start_batch(
    ctx: Context[Runtime], tasks: list[StartTask], dispatch: Dispatch
) -> BatchStartPayload:
    decision = orchestration_decision(runtime.HOST)
    root = _conversations(ctx).root
    _check_capacity(ctx, len(tasks))
    _check_batch_tasks(tasks, dispatch.cwd, decision, root)
    chosen = await _recommended(ctx, tasks, dispatch, decision, root)
    results: list[TaskStartPayload | NotStartedPayload] = [
        await _started(ctx, one, chosen.get(index), dispatch) for index, one in enumerate(tasks)
    ]
    ctx.request_context.lifespan_context.refresh_inbox()
    return {"results": results}


async def _started(
    ctx: Context[Runtime], one: StartTask, chosen: _Choice | None, dispatch: Dispatch
) -> TaskStartPayload | NotStartedPayload:
    """Start one batch item through start_agent's path; a failure belongs to this item alone."""
    if isinstance(chosen, ToolError):
        return _not_started("invalid_forward", str(chosen))
    if isinstance(chosen, RecommendationError):
        return _not_started(chosen.code, chosen.message)
    bot_id = one.bot or (chosen.bot if chosen is not None else None)
    if bot_id is not None:
        seat = (chosen.seat or None) if chosen is not None else cast(str | None, one.seat)
        try:
            payload = await _launch_specialist_from_dispatch(
                ctx,
                one,
                dispatch,
                bot_identifier=bot_id,
                seat=seat,
                recommendation=chosen,
                allow_seat_fallback=chosen is not None and bool(chosen.seat),
            )
        except (ToolError, ValueError, OSError) as exc:
            return _not_started("start_failed", str(exc), chosen)
        if chosen is not None:
            payload["recommendation"] = recommendation_payload(chosen, payload)
        return payload
    seat = chosen.seat if chosen is not None else cast(str | None, one.seat)
    try:
        payload = await launch_task(ctx, dispatch.launch(one, seat))
    except (ToolError, ValueError, OSError) as exc:
        return _not_started("start_failed", str(exc), chosen)
    if chosen is not None:
        payload["recommendation"] = recommendation_payload(chosen, payload)
    if payload.get("reason") == "native_seat":
        # The seat is resolved again at start, so the guidance follows what start chose.
        named = f"{chosen.seat} ({chosen.role})" if chosen is not None else payload.get("seat")
        message = f"the chosen seat {named} is the host's own CLI, so nothing was started. "
        payload["error"] = {"code": "native_seat", "message": message + payload.get("message", "")}
    return payload
