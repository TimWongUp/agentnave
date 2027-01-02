"""start_agent(wait=true): wait for every task the call started, returning early when one of
them needs the boss (a prompt, a worker ask or a blocker) or ends failed or blocked
(ADR-0007 2026-12-14 revision)."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, cast

import anyio

from agentnave import mcp_runtime as runtime
from agentnave.mcp_isolated import refresh_unreleased_count
from agentnave.mcp_runtime import _conversations, _unreceived
from agentnave.mcp_tasks import _receive, blocking_wait_keys, finish_wait, hold_blocking_wait
from agentnave.mcp_wait_tasks import WaitArguments, start_wait_task, wait_task_request
from agentnave.transport.wait_delivery import DEFAULT_WAIT_DELIVERY, budget_wait
from agentnave.wait_gather import until_gather_ready
from agentnave.wait_guidance import AGY_WAIT_NEXT, CLAUDE_LONG_WAIT_NEXT

if TYPE_CHECKING:
    from mcp.server.mcpserver.context import Context

    from agentnave.mcp_payloads import (
        BatchStartPayload,
        InvocationPayload,
        TaskStartPayload,
        WaitPayload,
    )
    from agentnave.mcp_runtime import Runtime
    from agentnave.mcp_wait_tasks import WaitTask


async def until_gathered(
    handles: list[str],
    manager_session_id: str | None,
    ctx: Context[Runtime],
    window: float,
) -> None:
    """Wait, consuming nothing, until the batch is ready or the window ends (ADR-0084), so a
    call cancelled meanwhile loses no result. The wait counts as the boss waiting on these
    handles."""
    release = hold_blocking_wait(ctx, blocking_wait_keys(ctx, handles, manager_session_id))
    try:
        await until_gather_ready(
            ctx.request_context.lifespan_context,
            handles,
            manager_session_id,
            time.monotonic() + window,
        )
    finally:
        release()


async def gather_wait(
    handles: list[str], manager_session_id: str | None, ctx: Context[Runtime]
) -> WaitPayload:
    """Receive what these task handles have now: until every one has ended or one needs the
    boss. Run it shielded, since receiving consumes."""
    updates: list[InvocationPayload] = []
    pending = list(handles)
    while pending:
        found = await _receive(
            pending,
            True,
            None,
            manager_session_id,
            ctx,
            window=0.0,
            gather=True,
            attach_next=False,
        )
        if found["reason"] != "ready":
            if not updates:
                return found  # nothing arrived: the running snapshots, as a wait returns them
            break
        updates.extend(found["updates"])
        pending = found["pending_ids"]
        if any(update["status"] == "running" for update in found["updates"]):
            break  # a running task needs the boss now
    payload: WaitPayload = {
        "reason": "ready",
        "pending_ids": pending,
        "all_finished": not pending,
        "updates": updates,
        "rounds": [],
    }
    return payload


async def deliver_gathered(
    receipt: TaskStartPayload | BatchStartPayload,
    waited: WaitPayload,
    handles: list[str],
    manager_session_id: str | None,
    ctx: Context[Runtime],
    *,
    besides: WaitTask | None = None,
) -> None:
    """Put the gathered wait into the dispatch receipt, whole within the reply cap. `besides`
    is the wait task delivering it, when one does."""
    conversations = _conversations(ctx)
    await finish_wait(waited, ids=handles, seq=None, manager_session_id=manager_session_id, ctx=ctx)
    waited.pop("next", None)  # the receipt's next says it once
    receipt["wait"] = waited
    if unreceived := _unreceived(conversations, manager_session_id):
        receipt["unreceived"] = unreceived
    invocation_ids, round_ids = conversations.inbox(manager_session_id)
    inbox_key = conversations.inbox_key(manager_session_id)
    score_ids = ctx.request_context.lifespan_context.scores.inbox(inbox_key)
    pending = {*waited["pending_ids"], *invocation_ids, *round_ids, *score_ids}
    watched = ctx.request_context.lifespan_context.wait_tasks.watched(
        inbox_key, conversations.inbox_key, besides=besides
    )
    if watched is not None and pending - watched:
        batch_only = bool(waited["pending_ids"]) and pending <= set(waited["pending_ids"])
        receipt["next"] = runtime.wait_guidance(
            again=True,
            ctx=ctx,
            boss_key=conversations.boss_key_of(manager_session_id),
            gather=batch_only,
        )
    elif pending:  # other background waits deliver the rest
        receipt["next"] = runtime.already_waiting_next()
    else:
        receipt.pop("next", None)
        runtime.clear_wait_guidance(ctx, conversations.boss_key_of(manager_session_id))
    started = receipt.get("results", [receipt])
    for item in started:
        if "conversation_id" in item:
            await refresh_unreleased_count(
                cast("TaskStartPayload", item), conversations, manager_session_id
            )
    budget_wait(
        waited,
        DEFAULT_WAIT_DELIVERY,
        manager_session_id,
        ctx,
        outer=cast(dict[str, object], receipt),
    )


async def wait_for_handles(
    ctx: Context[Runtime],
    payload: TaskStartPayload | BatchStartPayload,
    handles: list[str],
    manager_session_id: str | None,
    *,
    tool_name: str,
) -> None:
    """Gather now, or hand the gathering to a background task where the host accepts one
    (ADR-0131); the receipt then arrives with the results."""
    request = wait_task_request(tool_name)
    if request is not None:
        arguments = WaitArguments(handles, True, None, manager_session_id, None, gather=True)
        request.task = start_wait_task(ctx, arguments, receipt=dict(payload))
        return
    background_watch = runtime.uses_background_watch()
    agy_background = runtime.uses_agy_background_wait()
    if background_watch or agy_background:
        conversations = _conversations(ctx)
        boss_key = conversations.boss_key_of(manager_session_id)
        if boss_key is not None or agy_background:
            # Verified watch hosts and background-wait Antigravity hosts self-wake in the
            # background, so do not block foreground for 270s (ADR-0064 / ADR-0114 2026-12-15).
            if background_watch:
                ctx.request_context.lifespan_context.refresh_inbox()
            if unreceived := _unreceived(conversations, manager_session_id):
                payload["unreceived"] = unreceived
            try:
                invocation_ids, round_ids = conversations.inbox(manager_session_id)
                inbox_key = conversations.inbox_key(manager_session_id)
            except ValueError:
                batch_only = True
            else:
                score_ids = ctx.request_context.lifespan_context.scores.inbox(inbox_key)
                pending = {*handles, *invocation_ids, *round_ids, *score_ids}
                batch_only = bool(handles) and pending <= set(handles)
            payload["notice"] = (
                "You will be notified on completion; do not duplicate the work or guess the outcome."
            )
            payload["next"] = runtime.wait_guidance(
                ctx=ctx,
                boss_key=boss_key,
                gather=batch_only,
            )
            return
    await until_gathered(handles, manager_session_id, ctx, runtime.WAIT_SECONDS)
    with anyio.CancelScope(shield=True):  # receiving consumes: finish it once begun
        waited = await gather_wait(handles, manager_session_id, ctx)
        await deliver_gathered(payload, waited, handles, manager_session_id, ctx)


def point_at_wait(
    ctx: Context[Runtime],
    payload: TaskStartPayload | BatchStartPayload,
    manager_session_id: str | None,
) -> None:
    """Attach inbox reminders and next-step wait guidance to a non-waiting dispatch receipt."""
    conversations = _conversations(ctx)
    ctx.request_context.lifespan_context.refresh_inbox()
    if unreceived := _unreceived(conversations, manager_session_id):
        payload["unreceived"] = unreceived
    boss_key = conversations.boss_key_of(manager_session_id)
    payload["next"] = runtime.wait_guidance(ctx=ctx, boss_key=boss_key)
    payload["notice"] = (
        "You will be notified on completion; do not duplicate the work or guess the outcome."
        if payload["next"] in (AGY_WAIT_NEXT, CLAUDE_LONG_WAIT_NEXT)
        or "inbox_watch" in payload["next"]
        else "Do not duplicate the work or guess the outcome while waiting."
    )
