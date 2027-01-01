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
from agentnave.bots import general_memory_authorized
from agentnave.conversations_store import normalize_role
from agentnave.extensions import disabled_message, extension_enabled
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
    check_implementers,
    check_sub_boss_retry,
    launch_task,
)
from agentnave.members import (
    OrchestrationRole,
    ProviderName,
    SettingsFileError,
    decision_picker,
    orchestration_enabled,
)
from agentnave.models import (
    ACCOUNT_ID,
    InvocationRequest,
    ProviderOption,
    validate_invocation_inputs,
)
from agentnave.orchestration_roles import AUTO_SEAT, ReviewSlot
from agentnave.private_naming import naming_batch
from agentnave.review_family import MAX_IMPLEMENTERS
from agentnave.seat_recommendation import (
    BatchTaskSpec,
    Recommendation,
    RecommendationError,
    recommend_many,
)
from agentnave.transport.references import ForwardMode, ForwardSpecs

MAX_TASKS = 8


def _own_seat(value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
    """Custom IDs are listed by list_members and validated at dispatch."""
    if isinstance(value, str):
        stripped = value.strip()
        if stripped == AUTO_SEAT and not decision_picker(runtime.HOST):
            raise ValueError(
                "seat='auto' requires picker=decision and active dispatch; with picker=boss name a seat from list_members"
            )
        if not 1 <= len(stripped) <= 128:
            raise ValueError("seat must be a seat identifier from list_members")
        return stripped
    return handler(value)


class StartTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: Annotated[str, Field(min_length=1)]
    access: Literal["read", "write"] | None = Field(default=None, description=runtime.ACCESS)
    seat: Annotated[OrchestrationRole | ReviewSlot | None, WrapValidator(_own_seat)] = None
    bot: Annotated[str | None, Field(min_length=1, max_length=128)] = None
    cwd: Annotated[str | None, Field(min_length=1)] = None
    session_id: Annotated[str | None, Field(min_length=1)] = None
    provider: ProviderName | None = None
    provider_options: Annotated[
        dict[str, ProviderOption] | None,
        Field(
            description=(
                "Only what the user named, usually model and effort; fast costs more, so set it "
                "only when the user explicitly asks for it (App seats bring their own); "
                "list_members(provider=...) shows each CLI's models and other keys."
            )
        ),
    ] = None
    account: Annotated[str | None, Field(pattern=ACCOUNT_ID)] = None
    conversation_id: str | None = None
    role: Annotated[str | None, Field(description="New non-bot task title")] = None
    isolation: IsolationInput | None = None
    forward: Annotated[
        ForwardSpecs | None,
        Field(description=("Finished wait message_id as data; session_id ok.")),
    ] = None
    forward_mode: ForwardMode = "auto"
    authorized_refs: Annotated[list[str] | None, Field(max_length=32)] = None
    enable_worker_channel: bool = False
    swarm_role: Literal["worker", "sub_boss"] | None = None
    implementers: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=256)]] | None,
        Field(
            max_length=MAX_IMPLEMENTERS,
            description=(
                "Review slot only: models or task ids that wrote the change, so another model "
                "family reviews it."
            ),
        ),
    ] = None


@dataclass(frozen=True)
class Dispatch:
    cwd: str | None
    title: str | None
    manager_model: str | None
    manager_session_id: str | None
    earlier_writers: list[Path] = field(default_factory=list[Path])
    earlier_undeclared_writers: list[Path] = field(default_factory=list[Path])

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
            authorized_refs=task.authorized_refs,
            enable_worker_channel=task.enable_worker_channel,
            sub_boss=task.swarm_role == "sub_boss",
            swarm_role=task.swarm_role,
            explicit_cwd=task.cwd is not None,
            earlier_writers=self.earlier_writers,
            earlier_undeclared_writers=self.earlier_undeclared_writers,
            implementers=task.implementers,
        )


async def start_agent(
    tasks: Annotated[list[StartTask], Field(min_length=1, max_length=MAX_TASKS)],
    cwd: Annotated[str | None, Field(min_length=1)] = None,
    title: Annotated[
        str | None,
        Field(description="<=48 cols (CJK=2)."),
        AfterValidator(_short_title),
    ] = None,
    manager_session_id: ManagerSessionId = None,
    manager_model: ManagerModel = None,
    wait: bool = False,
    *,
    ctx: Context[Runtime],
) -> Annotated[CallToolResult, dict[str, Any]]:
    """1-8 tasks: self-contained prompt, abs cwd, access, seat or bot (id/name). No secrets.
    seat="auto" (picker=decision): external model.
    session_id resumes non-bots; conversation_id: 1 task only; `forward`=data; sub_boss=swarm.
    isolation:{}/parallel writes isolate. wait=true gathers. See agn-manager.
    """
    from agentnave.update_guard import UpdateGuardError, ensure_new_work_allowed

    try:
        ensure_new_work_allowed(_conversations(ctx).root, action="启动或续接派发任务")
    except UpdateGuardError as exc:
        raise ToolError(str(exc)) from exc
    for index, task in enumerate(tasks):
        retry = task.swarm_role == "sub_boss" and task.conversation_id is not None
        try:
            normalize_role(
                task.role, required=task.bot is None and task.session_id is None and not retry
            )
        except ValueError as exc:
            raise _unusable(index, f"{exc} (item {index + 1})") from exc
        if task.swarm_role == "sub_boss":
            if runtime.current_t3_mode(runtime.HOST) != "none" or not orchestration_enabled(
                runtime.HOST
            ):
                raise ToolError(
                    "sub_boss requires active non-T3 dispatch (unavailable when off or meetings-only)"
                )
            if task.bot is not None:
                raise ToolError("sub_boss requires an ordinary task, not a bot.")
    dispatch = Dispatch(cwd, title, manager_model, manager_session_id)
    payload: TaskStartPayload | BatchStartPayload
    with naming_batch():
        if len(tasks) == 1:
            payload = await _start_one(ctx, tasks[0], dispatch)
            started = [payload]
        else:
            payload = await _start_batch(ctx, tasks, dispatch)
            started = payload["results"]
    handles = [item["invocation_id"] for item in started if "invocation_id" in item]
    gather = wait and len(handles) == len(started)
    if len(tasks) > 1 and (gather or not handles):
        ctx.request_context.lifespan_context.refresh_inbox()  # point_at_wait does it otherwise
    if handles:
        if gather:
            await wait_for_handles(
                ctx, payload, handles, manager_session_id, tool_name="start_agent"
            )
        else:
            point_at_wait(ctx, payload, manager_session_id)
            if "next" in payload and (
                any(task.swarm_role == "sub_boss" for task in tasks)
                or any(h in _conversations(ctx).collab.swarm.groups for h in handles)
            ):
                payload["next"] = (
                    "For separate batches use wait(ids=[batch invocation_ids], gather=true). "
                    "For independent leads collect as ready (gather=false) via the inbox: "
                    + payload["next"]
                )
    return CallToolResult(content=[], structured_content=dict(payload))


def _bot_task_conflict(task: StartTask, *, matched_bot: str | None = None) -> str | None:
    if task.bot is None and matched_bot is None:
        return None
    subject = f"auto-matched specialist {matched_bot!r}" if task.bot is None else "bot"
    if not extension_enabled("specialists"):
        return disabled_message("specialists", "Specialist dispatch")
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
    given = [
        name
        for name in ("provider", "account", "provider_options")
        if getattr(task, name) is not None
    ]
    # An auto-matched item asked for seat="auto" itself; a named specialist takes no seat at all.
    if task.bot is not None and task.seat is not None:
        given.append("seat")
    if given:
        return (
            f"{subject} cannot be combined with {', '.join(given)}; a specialist runs only on the "
            "seat the user saved with it"
        )
    return None


async def _launch_specialist_from_dispatch(
    ctx: Context[Runtime],
    task: StartTask,
    dispatch: Dispatch,
    *,
    bot_identifier: str,
) -> TaskStartPayload:
    if conflict := _bot_task_conflict(task, matched_bot=bot_identifier):
        raise ToolError(conflict)
    conversations = _conversations(ctx)
    return await _launch_bot_with_reselection(
        ctx,
        _resolve_specialist(bot_identifier, conversations.root),
        prompt=task.prompt,
        cwd=task.cwd or dispatch.cwd,
        title=dispatch.title if dispatch.title is not None else _title_from_prompt(task.prompt),
        session_id=None,
        access=task.access or "read",
        manager_session_id=dispatch.manager_session_id,
        manager_model=dispatch.manager_model,
        include_general=general_memory_authorized(conversations.host, conversations.root),
        boss_bot=True,
        isolation=task.isolation,
        earlier_writers=dispatch.earlier_writers,
        forward=task.forward,
        forward_mode=task.forward_mode,
        authorized_refs=task.authorized_refs,
    )


async def _start_one(
    ctx: Context[Runtime], task: StartTask, dispatch: Dispatch
) -> TaskStartPayload:
    if conflict := _bot_task_conflict(task):
        raise ToolError(conflict)
    session_id = task.session_id
    if task.swarm_role == "sub_boss" and task.conversation_id is not None:
        if session_id is not None:
            raise ToolError("Resume a sub_boss with session_id alone; omit conversation_id.")
        check_sub_boss_retry(_conversations(ctx), task.conversation_id, dispatch.manager_session_id)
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
        where = task.cwd or dispatch.cwd
        if where is None:
            raise ToolError("cwd is required for a new task; pass an absolute existing directory")
        if problem := _new_task_problem(task, where):
            raise ToolError(problem)
        _check_capacity(ctx, 1)
        return await _launch_specialist_from_dispatch(ctx, task, dispatch, bot_identifier=task.bot)

    if requested == AUTO_SEAT:
        where = task.cwd or dispatch.cwd
        access = check_auto_seat(task.access, task.provider, where, session_id)
        assert where is not None  # checked above
        if problem := _new_task_problem(task, where):
            raise ToolError(problem)
        _check_capacity(ctx, 1)
        auto_kwargs = {"sub_boss": True} if task.swarm_role == "sub_boss" else {}
        recommendation = await choose_auto_seat(
            forwarded_decision_brief(ctx, task.prompt, task.forward, dispatch.manager_session_id),
            access,
            task.isolation is not None,
            **auto_kwargs,
        )
        if recommendation.bot is not None:
            payload = await _launch_specialist_from_dispatch(
                ctx, task, dispatch, bot_identifier=recommendation.bot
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


def _auto(task: StartTask, decision: bool) -> bool:
    """Whether the decision model picks this batch item's seat."""
    if task.bot is not None or task.session_id is not None:
        return False
    seat = cast(str | None, task.seat)
    return decision and (seat == AUTO_SEAT or (seat is None and task.provider is None))


def _new_task_problem(task: StartTask, cwd: str) -> str | None:
    """Check cwd and implementers before any decision or start."""
    try:
        InvocationRequest(provider="codex", prompt="-", cwd=Path(cwd))
        check_implementers(task.implementers, cast(str | None, task.seat), task.role, None)
    except ValueError as exc:
        return str(exc)
    return None


def _check_batch_tasks(
    ctx: Context[Runtime], tasks: list[StartTask], cwd: str | None, decision: bool
) -> None:
    """Reject the whole batch on invalid fields or cwd before making a decision."""
    seen_sessions: set[str] = set()
    for index, one in enumerate(tasks):
        if conflict := _bot_task_conflict(one):
            raise _unusable(index, conflict)
        if one.conversation_id is not None:
            raise _unusable(index, "only valid with one task: conversation_id")
        if one.session_id is not None:
            if one.isolation is not None:
                raise _unusable(
                    index,
                    "isolation cannot be combined with session_id; omit isolation when resuming a thread",
                )
            if cast(str | None, one.seat) == AUTO_SEAT:
                raise _unusable(
                    index,
                    "seat='auto' cannot be combined with session_id; omit seat to resume the thread on its own seat",
                )
            if _known_invocation(_manager(ctx), one.session_id) or _known_round(
                ctx, one.session_id
            ):
                raise _unusable(
                    index,
                    "session_id is an AgentNave handle, not a native session. Use the session_id "
                    "from the finished wait result or read_conversation",
                )
            sid = one.session_id.strip()
            if not sid:
                raise _unusable(index, "session_id must not be empty")
            if sid in seen_sessions:
                raise _unusable(index, f"duplicate session_id {sid!r} in the same batch")
            seen_sessions.add(sid)
            where = one.cwd or cwd
            try:
                if where is not None:
                    validate_invocation_inputs(
                        "codex",
                        "-",
                        Path(where),
                        one.session_id,
                        require_cwd_dir=False,
                    )
                check_implementers(
                    one.implementers, cast(str | None, one.seat), one.role, one.session_id
                )
            except ValueError as exc:
                raise _unusable(index, str(exc)) from exc
            continue
        where = one.cwd or cwd
        if where is None:
            raise _unusable(index, "cwd is required: pass it here or at the top level")
        if problem := _new_task_problem(one, where):
            raise _unusable(index, problem)
        if _auto(one, decision):
            if one.access is None:
                raise _unusable(index, "seat='auto' needs access (read or write)")
            if one.provider is not None:
                raise _unusable(index, "seat='auto' cannot be combined with provider")
        elif one.bot is None and one.seat is None and one.provider is None:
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
    ctx: Context[Runtime], tasks: list[StartTask], dispatch: Dispatch, decision: bool
) -> dict[int, _Choice]:
    """The decision model's seats for the batch items it picks, from one request."""
    by_index: dict[int, _Choice] = {}
    briefed: list[BatchTaskSpec] = []
    indices: list[int] = []
    for index, one in enumerate(tasks):
        if not _auto(one, decision):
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
            briefed.append((brief, one.access, one.isolation is not None))
    if not briefed:
        return by_index
    try:
        found = await recommend_many(
            briefed,
            runtime.HOST,
            runtime.task_excluded_providers(),
            indices=indices,
            sub_boss_positions=frozenset(
                i for i, index in enumerate(indices) if tasks[index].swarm_role == "sub_boss"
            ),
        )
    except RecommendationError as exc:
        raise ToolError(f"{exc.code}: {exc.message}") from None
    by_index.update(zip(indices, found, strict=True))
    return by_index


async def _start_batch(
    ctx: Context[Runtime], tasks: list[StartTask], dispatch: Dispatch
) -> BatchStartPayload:
    decision = decision_picker(runtime.HOST)
    _check_capacity(ctx, len(tasks))
    _check_batch_tasks(ctx, tasks, dispatch.cwd, decision)
    chosen = await _recommended(ctx, tasks, dispatch, decision)
    results: list[TaskStartPayload | NotStartedPayload] = [
        await _started(ctx, one, chosen.get(index), dispatch) for index, one in enumerate(tasks)
    ]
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
        try:
            payload = await _launch_specialist_from_dispatch(
                ctx, one, dispatch, bot_identifier=bot_id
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
