"""Whole-batch readiness of a gather wait (ADR-0007 2026-12-14 revision).

A gather wait wakes only when all work in its scope has ended, something needs the boss's
decision (a prompt, a worker ask, an answer under review), or something went wrong (an unread
blocker, a lost seat, a failed or blocked end, a scoring error). A part of the batch ending
normally wakes nothing. Every check here reads state without consuming any of it.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agentnave.inbox_events import round_events, task_events
from agentnave.models import InvocationStatus

if TYPE_CHECKING:
    from agentnave.conversations import Conversations
    from agentnave.mcp_runtime import Runtime
    from agentnave.score_tasks import ScoreManager

# Readiness is re-read on every inbox change, and at least this often.
TICK_SECONDS = 5.0
_FAILED_ENDS = frozenset({InvocationStatus.FAILED, InvocationStatus.BLOCKED})


@dataclass(frozen=True)
class WaitScope:
    """The task invocations, meeting rounds and score jobs one wait covers."""

    tasks: list[str]
    rounds: list[str]
    scores: list[str]


def wait_scope(
    conversations: Conversations,
    ids: list[str] | None,
    manager_session_id: str | None,
    scores: ScoreManager | None = None,
) -> WaitScope:
    """This chat's undelivered inbox, or the given handles split by kind; unknown ids are
    left to the wait itself to reject."""
    listings = {item.invocation_id for item in conversations.manager.list_invocations()}
    if ids is None:
        tasks, rounds = conversations.inbox(manager_session_id)
        score_ids: list[str] = []
        if scores is not None:
            try:
                key = conversations.inbox_key(manager_session_id)
            except ValueError:
                key = None
            score_ids = scores.inbox(key)
        return WaitScope(tasks, rounds, score_ids)
    tasks = [handle for handle in ids if handle in listings]
    score_ids = [
        handle
        for handle in ids
        if handle not in listings and scores is not None and scores.known(handle)
    ]
    rounds = [handle for handle in ids if handle not in listings and handle not in score_ids]
    return WaitScope(tasks, rounds, score_ids)


def _task_state(conversations: Conversations, handle: str, status: InvocationStatus | None) -> str:
    if status is None:
        return "wake" if task_events(conversations, handle, None, None) else "running"
    return "wake" if status in _FAILED_ENDS else "ended"


def _round_state(conversations: Conversations, handle: str) -> str:
    try:
        round_ = conversations.round(handle)
    except KeyError:
        return "ended"
    if "pending" in conversations.reviews.get(handle, {}).values():
        return "wake"
    if round_.finished:
        return "wake" if round_.error else "ended"
    # A round being cancelled still works until it finishes and is collected then.
    return "wake" if round_events(conversations, round_) else "running"


def _score_state(scores: ScoreManager, handle: str) -> str:
    if not scores.is_finished(handle):
        return "running"
    return "wake" if scores.job_status(handle) == "error" else "ended"


def _states(
    conversations: Conversations, scope: WaitScope, scores: ScoreManager | None
) -> dict[str, str]:
    status = {item.invocation_id: item.status for item in conversations.manager.list_invocations()}
    found = {
        handle: _task_state(conversations, handle, status.get(handle)) for handle in scope.tasks
    }
    found.update((handle, _round_state(conversations, handle)) for handle in scope.rounds)
    if scores is not None:
        found.update((handle, _score_state(scores, handle)) for handle in scope.scores)
    return found


def gather_ready(
    conversations: Conversations,
    ids: list[str] | None,
    manager_session_id: str | None,
    scores: ScoreManager | None = None,
) -> bool:
    """Whether a gather wait over this scope wakes now. An empty scope is ready."""
    scope = wait_scope(conversations, ids, manager_session_id, scores)
    states = _states(conversations, scope, scores).values()
    return "wake" in states or "running" not in states


def still_running(
    conversations: Conversations, scope: WaitScope, scores: ScoreManager | None
) -> WaitScope:
    """The part of a scope still at work: what an elapsed gather wait shows, leaving every
    normal end for the wait that collects the whole batch."""
    states = _states(conversations, scope, scores)
    return WaitScope(
        [handle for handle in scope.tasks if states.get(handle) == "running"],
        [handle for handle in scope.rounds if states.get(handle) == "running"],
        [handle for handle in scope.scores if states.get(handle) == "running"],
    )


async def until_gather_ready(
    runtime: Runtime,
    ids: list[str] | None,
    manager_session_id: str | None,
    deadline: float,
) -> bool:
    """Wait, consuming nothing, until gather_ready (True) or the deadline passes (False)."""
    changed = asyncio.Event()
    runtime.inbox_watchers.add(changed)
    try:
        while True:
            changed.clear()
            if gather_ready(runtime.conversations, ids, manager_session_id, runtime.scores):
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(changed.wait(), min(remaining, TICK_SECONDS))
    finally:
        runtime.inbox_watchers.discard(changed)
