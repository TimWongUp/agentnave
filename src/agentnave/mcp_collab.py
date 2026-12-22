"""MCP tools for controlled worker messaging and workspace fact board (ADR-0143)."""

from __future__ import annotations

from typing import Annotated, Literal

from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from agentnave import mcp_runtime as runtime
from agentnave.collab.mail_db import FactStatus
from agentnave.host import host_session_id
from agentnave.mcp_runtime import ManagerSessionId, Runtime, _conversations


async def send_to_agent(
    invocation_id: Annotated[str, Field(min_length=1, description="Running task invocation_id.")],
    mode: Annotated[
        Literal["steer", "queue", "reply", "cancel_queue"],
        Field(
            description=(
                "steer: guide a running task (live on supporting CLIs; cancels the current turn "
                "and restarts the same session with this message on others); queue: start a "
                "follow-up only after the current turn succeeds, with no effect on the current "
                "turn; reply: answer a worker ask_id; cancel_queue: clear queued turns."
            )
        ),
    ],
    manager_session_id: ManagerSessionId = None,
    message: Annotated[
        str | None,
        Field(
            max_length=16384,
            description="Follow-up, steer, or ask reply text (required for queue/steer/reply).",
        ),
    ] = None,
    ask_id: Annotated[
        str | None,
        Field(min_length=1, max_length=128, description="Pending worker ask_id for mode='reply'."),
    ] = None,
    fallback: Annotated[
        Literal["error", "queue"],
        Field(
            description=(
                "For mode='steer', 'error' is the default. Use 'queue' to enqueue for the next "
                "turn when steer is blocked (pending native prompt) or "
                "rejected by a live-steer CLI. Does not apply when restarting an unsupported CLI "
                "or on an unknown delivery status."
            )
        ),
    ] = "error",
    *,
    ctx: Context[Runtime],
) -> dict[str, object]:
    """Steer a running task, queue a follow-up after success, reply to a worker ask, or clear its queue."""
    if manager_session_id is None:
        manager_session_id = host_session_id(runtime.HOST)
    if not manager_session_id or not manager_session_id.strip():
        raise ToolError("send_to_agent requires manager_session_id.")
    if mode in ("queue", "steer"):
        from agentnave.update_guard import UpdateGuardError, ensure_new_work_allowed

        try:
            ensure_new_work_allowed(_conversations(ctx).root, action="发送新的排队或引导消息")
        except UpdateGuardError as exc:
            raise ToolError(str(exc)) from exc
    if (refusal := runtime.meetings_only_refusal("send_to_agent", mode=mode)) is not None:
        raise ToolError(refusal)
    t3_bot_only = runtime.bot_scoped_messaging()
    if t3_bot_only and mode in ("queue", "steer") and not runtime.configured_bots():
        from agentnave.t3_mcp import t3_dispatch_refusal

        raise ToolError(
            t3_dispatch_refusal(
                "send_to_agent",
                {"invocation_id": invocation_id, "mode": mode},
            )
        )
    try:
        result = await _conversations(ctx).collab.send_to_agent(
            invocation_id=invocation_id,
            mode=mode,
            manager_session_id=manager_session_id,
            message=message,
            ask_id=ask_id,
            fallback=fallback,
            boss_bot_only=t3_bot_only,
        )
    except (KeyError, ValueError, OSError) as exc:
        raise ToolError(f"send_to_agent failed: {exc}") from exc
    ctx.request_context.lifespan_context.refresh_inbox()
    return result


async def workspace_board(
    action: Annotated[
        Literal["list", "get", "propose", "confirm", "reject", "invalidate", "delete"],
        Field(description="Board operation: read (list/get) or supervisor-authorized write."),
    ],
    manager_session_id: ManagerSessionId = None,
    fact_id: Annotated[
        str | None,
        Field(
            min_length=1,
            max_length=128,
            description="Fact id for get/confirm/reject/invalidate/delete.",
        ),
    ] = None,
    fact_key: Annotated[
        str | None,
        Field(min_length=1, max_length=120, description="Fact key for list filter or propose."),
    ] = None,
    value: Annotated[
        str | None,
        Field(max_length=4096, description="Fact value (<= 2048 UTF-8 bytes) for propose."),
    ] = None,
    evidence_ref: Annotated[
        str | None,
        Field(min_length=1, max_length=400, description="Required evidence reference for propose."),
    ] = None,
    status: Annotated[
        FactStatus | None,
        Field(description="Optional status filter for list."),
    ] = None,
    notes: Annotated[
        str | None,
        Field(max_length=1000, description="Optional short audit note."),
    ] = None,
    *,
    ctx: Context[Runtime],
) -> dict[str, object]:
    """Read or curate tiered workspace facts (proposed vs confirmed vs invalidated) with conflict retention."""
    if manager_session_id is None:
        manager_session_id = host_session_id(runtime.HOST)
    if not manager_session_id or not manager_session_id.strip():
        raise ToolError("workspace_board requires manager_session_id.")
    try:
        return _conversations(ctx).collab.workspace_board(
            action=action,
            manager_session_id=manager_session_id,
            fact_id=fact_id,
            fact_key=fact_key,
            value=value,
            evidence_ref=evidence_ref,
            status=status,
            notes=notes,
        )
    except (KeyError, ValueError, OSError) as exc:
        raise ToolError(f"workspace_board failed: {exc}") from exc
