"""MCP tool that starts several new tasks at once, the decision model choosing every seat."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from agentnave import mcp_runtime as runtime
from agentnave.conversations_store import normalize_role
from agentnave.mcp_isolated import IsolationInput
from agentnave.mcp_payloads import NotStartedPayload, StartAgentsPayload, TaskStartPayload
from agentnave.mcp_recommend import forwarded_decision_brief, recommendation_payload
from agentnave.mcp_runtime import (
    ManagerModel,
    ManagerSessionId,
    Runtime,
    _conversations,
    _short_title,
    _unreceived,
)
from agentnave.mcp_tasks import TaskLaunch, launch_task
from agentnave.members import SettingsFileError, orchestration_decision
from agentnave.models import InvocationRequest
from agentnave.seat_recommendation import (
    Recommendation,
    RecommendationError,
    recommend_many,
)
from agentnave.transport.references import ForwardMode, ForwardSpecs

MAX_TASKS = 8


class StartTask(BaseModel):
    """One task of start_agents."""

    model_config = ConfigDict(extra="forbid")

    access: Annotated[
        Literal["read", "write"],
        Field(
            description=(
                "Access this task needs (read for investigation, write for edits); only seats "
                "with this access are candidates, except read with isolation, which picks among "
                "write seats and stays read-only."
            )
        ),
    ]
    prompt: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "Self-contained brief: the deliverable and why; what is known, ruled out, and "
                "already decided (spell out decided edits: files and places) vs. left to its "
                "judgment; done criteria; editable scope and what not to touch. For "
                "investigations, where to look and when to stop, with the commands and stop-loss "
                "you know, posing an undetermined cause as a question. This chat is "
                "not inherited. Sent to an external decision model (head/tail only when long): "
                "omit secrets."
            ),
        ),
    ]
    role: Annotated[str | None, Field(description="Desk label, as in start_agent.")] = None
    cwd: Annotated[
        str | None,
        Field(min_length=1, description="Existing absolute directory; omit for the top-level cwd."),
    ] = None
    isolation: Annotated[
        IsolationInput | None,
        Field(
            description=(
                "New isolated Git worktree (optional ref), as in start_agent; >=2 write tasks "
                "get one automatically. Merge and release retained ones with isolated_dirs."
            )
        ),
    ] = None
    forward: Annotated[
        ForwardSpecs | None,
        Field(description="Message_ids to inject before this task, as in start_agent."),
    ] = None
    forward_mode: ForwardMode = "auto"
    board_keys: Annotated[
        list[str] | None,
        Field(max_length=64, description="Optional confirmed workspace_board keys (or ['*'])."),
    ] = None
    authorized_refs: Annotated[
        list[str] | None,
        Field(max_length=32, description="Optional allowlist of refs for worker_cli fetch-ref."),
    ] = None
    enable_worker_channel: bool = False


def _unusable(index: int, problem: str) -> ToolError:
    return ToolError(f"tasks[{index}]: {problem}. Nothing was started. Correct and retry.")


def _directories(tasks: list[StartTask], cwd: str | None) -> list[str]:
    """Every task's directory, checked as a started task's is; nothing starts on a bad one."""
    found: list[str] = []
    for index, one in enumerate(tasks):
        where = one.cwd or cwd
        if where is None:
            raise _unusable(index, "cwd is required: pass it here or at the top level")
        try:
            InvocationRequest(provider="codex", prompt="-", cwd=Path(where))
            normalize_role(one.role)
        except ValueError as exc:
            raise _unusable(index, str(exc)) from exc
        found.append(where)
    return found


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


async def start_agents(
    tasks: Annotated[
        list[StartTask],
        Field(
            min_length=2,
            max_length=MAX_TASKS,
            description=(
                "Two or more new tasks, at most the App's run limit and "
                f"{MAX_TASKS}; each seat is chosen by the decision model in one request. "
                "Too many for the free capacity rejects the whole call."
            ),
        ),
    ],
    cwd: Annotated[
        str | None,
        Field(
            min_length=1,
            description="Existing absolute directory for every task that gives none of its own.",
        ),
    ] = None,
    title: Annotated[
        str | None,
        Field(
            description=(
                "New workspace title on this chat's first dispatch (<=48 cols, CJK=2), as in "
                "start_agent."
            )
        ),
        AfterValidator(_short_title),
    ] = None,
    manager_model: ManagerModel = None,
    manager_session_id: ManagerSessionId = None,
    *,
    ctx: Context[Runtime],
) -> StartAgentsPayload:
    """Start several new private CLI tasks at once with self-contained prompts (this chat is not
    inherited), an existing absolute cwd, and title on this chat's first dispatch; the decision
    model picks every seat in one request (faster than start_agent(seat='auto') per task).
    Prompts go to that external model (head/tail only when long; omit secrets). Cheap checks run
    first and a bad task rejects the whole call.

    Each task sets access="read" or "write" (no per-task model, effort, or permission overrides;
    parallel writes are your decision). With >=2 write tasks, each gets a new isolated worktree
    automatically (explicit isolation wins; failures return start_failed, never unisolated);
    after verifying, merge and release retained worktrees with isolated_dirs. For fact-finding,
    name the exact target and require file:line evidence; compare full sets for "all X" answers.

    results match tasks order: started items return start_agent receipts (invocation_id goes to
    wait; follow top-level next; succeeded does not mean done—verify artifacts and follow_up);
    unstarted items report error.code (no_candidates, bad_response, native_seat, start_failed) and
    optional recommendation without affecting peers; native_seat includes subagent guidance.
    Whole-batch decision failures (not_enabled, config_error, no_key, network, rate_limited, auth,
    rejected, bad_response) start nothing; only network retries once with no fallback.
    """
    if not orchestration_decision(runtime.HOST):
        raise ToolError(
            "not_enabled: Seat recommendation is not enabled for this boss; start tasks one "
            "at a time with start_agent."
        )
    _check_capacity(ctx, len(tasks))
    directories = _directories(tasks, cwd)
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
    for index, (one, where) in enumerate(zip(tasks, directories, strict=True)):
        chosen = by_index[index]
        if isinstance(chosen, ToolError):
            results.append(_not_started("invalid_forward", str(chosen)))
        elif isinstance(chosen, RecommendationError):
            results.append(_not_started(chosen.code, chosen.message))
        else:
            results.append(
                await _started(
                    ctx, one, where, chosen, isolate, title, manager_model, manager_session_id
                )
            )
    conversations = _conversations(ctx)
    ctx.request_context.lifespan_context.refresh_inbox()
    payload: StartAgentsPayload = {"results": results}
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
    where: str,
    chosen: Recommendation,
    isolate: bool,
    title: str | None,
    manager_model: str | None,
    manager_session_id: str | None,
) -> TaskStartPayload | NotStartedPayload:
    """Start one chosen seat through start_agent's path; a failure belongs to this task alone."""
    automatic = isolate and one.access == "write" and one.isolation is None
    try:
        payload = await launch_task(
            ctx,
            TaskLaunch(
                prompt=one.prompt,
                provider=None,
                cwd=where,
                session_id=None,
                provider_options=None,
                conversation_id=None,
                title=title,
                role=one.role,
                seat=chosen.seat,
                forward=one.forward,
                forward_mode=one.forward_mode,
                access=one.access,
                isolation=IsolationInput() if automatic else one.isolation,
                manager_model=manager_model,
                manager_session_id=manager_session_id,
                isolation_auto=automatic,
                board_keys=one.board_keys,
                authorized_refs=one.authorized_refs,
                enable_worker_channel=one.enable_worker_channel,
            ),
        )
    except (ToolError, ValueError, OSError) as exc:
        return _not_started("start_failed", str(exc), chosen)
    payload["recommendation"] = recommendation_payload(chosen, payload)
    if payload.get("reason") == "native_seat":
        # The seat is resolved again at start, so the guidance follows what start chose.
        message = f"the chosen seat {chosen.seat} ({chosen.role}) is the host's own CLI, so nothing was started. "
        payload["error"] = {"code": "native_seat", "message": message + payload.get("message", "")}
    return payload
