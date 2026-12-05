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
        Literal["queue", "steer", "reply", "cancel_queue"],
        Field(
            description=(
                "queue: enqueue an authorized follow-up turn; steer: deliver a live steer frame "
                "only when the adapter supports it and no native prompt is pending; reply: answer "
                "a worker ask_id (never a native permission prompt); cancel_queue: clear queued turns."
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
                "For mode='steer': 'error' (default) refuses unsupported or prompt-blocked steer; "
                "'queue' falls back to enqueueing the message for the next turn."
            )
        ),
    ] = "error",
    *,
    ctx: Context[Runtime],
) -> dict[str, object]:
    """Send a boss-authorized queued turn, capability-declared live steer, worker ask reply, or queue cancellation."""
    if manager_session_id is None:
        manager_session_id = host_session_id(runtime.HOST)
    if not manager_session_id or not manager_session_id.strip():
        raise ToolError("send_to_agent requires manager_session_id.")
    try:
        result = await _conversations(ctx).collab.send_to_agent(
            invocation_id=invocation_id,
            mode=mode,
            manager_session_id=manager_session_id,
            message=message,
            ask_id=ask_id,
            fallback=fallback,
        )
    except (KeyError, ValueError, OSError) as exc:
        raise ToolError(f"send_to_agent failed: {exc}") from exc
    ctx.request_context.lifespan_context.refresh_inbox()
    return result


async def workspace_board(
    action: Annotated[
        Literal["list", "get", "propose", "confirm", "reject", "invalidate", "delete"],
        Field(description="Board operation: read (list/get) or boss-authorized write."),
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
