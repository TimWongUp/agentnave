"""Shared background-task waiting reminder and cancel-settlement helpers (ADR-0114)."""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast

from agentnave.models import InvocationError

BACKGROUND_TASKS_PENDING = "background_tasks_pending"
BACKGROUND_WAIT_REMINDER_SECONDS = 6.0 * 60.0
# Bounded preview of the reply already written, shown on running updates (ADR-0114 §4).
REPLY_PREVIEW_CHARS = 1400
_REPLY_PREVIEW_HEAD = 800
_REPLY_PREVIEW_TAIL = 500
# Placeholder key for a background wait reported without task ids.
_ANONYMOUS = ""
_MAX_TASK_IDS_IN_MESSAGE = 5
_MAX_TASK_ID_CHARS = 64


@dataclass(frozen=True, slots=True)
class BackgroundTasksState:
    """Normalized background-task waiting snapshot reported by a helper or runtime.

    ``waiting`` drives the per-task reminder timer (reply already written while this
    turn's background work is still running). ``only_background`` marks that the main
    turn is idle and only background tasks remain, so ``cancel`` can settle directly
    with ``reply`` without sending keys to the terminal.
    """

    waiting: bool
    only_background: bool = False
    task_ids: tuple[str, ...] = ()
    reply: str | None = None
    session_id: str | None = None
    model: str | None = None


def _clean_task_ids(task_ids: Sequence[str]) -> tuple[str, ...]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in task_ids:
        item = " ".join(raw.split())[:_MAX_TASK_ID_CHARS]
        if item and item not in seen:
            seen.add(item)
            cleaned.append(item)
    return tuple(cleaned)


def _describe_tasks(task_ids: Sequence[str], count: int | None = None) -> str:
    cleaned = _clean_task_ids(task_ids)
    effective_count = count if count is not None and count > 0 else len(cleaned)
    if cleaned:
        shown = ", ".join(cleaned[:_MAX_TASK_IDS_IN_MESSAGE])
        if len(cleaned) > _MAX_TASK_IDS_IN_MESSAGE:
            shown += f", +{len(cleaned) - _MAX_TASK_IDS_IN_MESSAGE} more"
        return f"{effective_count} background task(s) ({shown})"
    if effective_count > 0:
        return f"{effective_count} background task(s)"
    return "background task(s)"


def background_tasks_pending_error(
    task_ids: Sequence[str] = (),
    *,
    count: int | None = None,
    threshold_seconds: float = BACKGROUND_WAIT_REMINDER_SECONDS,
) -> InvocationError:
    """Build the metadata-only execution_blocked error (never includes reply body)."""
    summary = _describe_tasks(task_ids, count=count)
    minutes = max(1, round(threshold_seconds / 60))
    return InvocationError(
        BACKGROUND_TASKS_PENDING,
        f"The main turn already wrote its reply and stopped; only {summary} still "
        f"running after {minutes} minute(s). Check background_reply in this update: if the work "
        "is done (for example a leftover polling script or a server left running), cancel to "
        "settle as succeeded with the full reply already written and stop the leftover "
        "processes; if it is really waiting on a long test or build, keep waiting.",
    )


def reply_preview(reply: str) -> str:
    """A bounded preview keeping the opening summary and the closing conclusion."""
    if len(reply) <= REPLY_PREVIEW_CHARS:
        return reply
    return f"{reply[:_REPLY_PREVIEW_HEAD]}\n...\n{reply[-_REPLY_PREVIEW_TAIL:]}"


def background_cancel_warning(task_ids: Sequence[str] = ()) -> str:
    """Explain settlement and background-task disposition when cancelling a helper."""
    summary = _describe_tasks(task_ids)
    return (
        f"Cancelled while only {summary} remained; settled with the reply already written "
        "and terminated the helper process group."
    )


def parse_background_tasks_event(event: dict[str, object]) -> BackgroundTasksState:
    """Decode the helper-emitted agentnave_background_tasks event into a state snapshot."""
    raw_ids = event.get("task_ids")
    ids: list[str] = []
    if isinstance(raw_ids, list):
        for item in cast(list[object], raw_ids):
            if isinstance(item, str) and item:
                ids.append(item)
    raw_reply = event.get("reply")
    reply = raw_reply if isinstance(raw_reply, str) and raw_reply.strip() else None
    raw_session = event.get("session_id") or event.get("conversation_id")
    session_id = raw_session if isinstance(raw_session, str) and raw_session else None
    raw_model = event.get("model")
    model = raw_model if isinstance(raw_model, str) and raw_model else None
    waiting = bool(event.get("waiting"))
    only_background = waiting and bool(event.get("only_background")) and reply is not None
    return BackgroundTasksState(
        waiting=waiting,
        only_background=only_background,
        task_ids=_clean_task_ids(ids),
        reply=reply if only_background else None,
        session_id=session_id,
        model=model,
    )


class BackgroundWaitTracker:
    """Time each background task a run waits on after writing its reply (ADR-0114 §4).

    Every task id keeps the moment it was first seen waiting, so a steer or another sub-turn
    briefly leaving the wait, or another task finishing, never restarts it; only ids missing
    from a non-empty list are dropped. A wait without task ids uses one anonymous placeholder,
    cleared when the wait ends. Each id is reminded at most once per turn.
    """

    def __init__(self) -> None:
        self.waiting: bool = False
        self.task_ids: tuple[str, ...] = ()
        self._task_since: dict[str, float] = {}
        self._reminded_keys: set[str] = set()

    def _active(self) -> tuple[str, ...]:
        if not self.waiting:
            return ()
        return self.task_ids or (_ANONYMOUS,)

    def update(self, state: BackgroundTasksState, now: float | None = None) -> bool:
        """Apply a new state snapshot; return True when the reminder deadline may have changed."""
        current = time.monotonic() if now is None else now
        if not state.waiting:
            changed = self.waiting
            self.waiting = False
            self.task_ids = ()
            self._task_since.pop(_ANONYMOUS, None)
            return changed
        changed = not self.waiting
        self.waiting = True
        self.task_ids = state.task_ids
        if state.task_ids:
            for key in [key for key in self._task_since if key not in state.task_ids]:
                del self._task_since[key]
                changed = True
        for key in self._active():
            if key not in self._task_since:
                self._task_since[key] = current
                changed = True
        return changed

    def waiting_since(self) -> float | None:
        """When the oldest task still waited on started waiting."""
        starts = [self._task_since[key] for key in self._active() if key in self._task_since]
        return min(starts) if starts else None

    def remaining_seconds(self, threshold: float, now: float | None = None) -> float | None:
        """Seconds until the next reminder is due, or None when no waited task is unreminded."""
        starts = [
            self._task_since[key]
            for key in self._active()
            if key not in self._reminded_keys and key in self._task_since
        ]
        if not starts:
            return None
        current = time.monotonic() if now is None else now
        return max(0.0, min(starts) + threshold - current)

    def due(self) -> BackgroundTasksState | None:
        """The tasks currently waited on, for a reminder; None when not waiting."""
        if not self.waiting:
            return None
        return BackgroundTasksState(waiting=True, task_ids=self.task_ids)

    def claim(self, task_ids: Sequence[str]) -> bool:
        """Mark these tasks reminded; True when at least one had not been reminded yet."""
        keys = set(task_ids) or {_ANONYMOUS}
        fresh = keys - self._reminded_keys
        self._reminded_keys |= keys
        return bool(fresh)
