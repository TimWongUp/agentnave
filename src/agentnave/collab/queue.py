"""In-memory authorized inter-turn queue with restart_safe integration (ADR-0143)."""

from __future__ import annotations

import uuid
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from agentnave.native_prompts import mask_secrets

MAX_QUEUE_PER_TASK = 8
MAX_QUEUE_MESSAGE_BYTES = 16 * 1024

type QueueSource = Literal["queue", "steer_fallback", "steer_restart", "reply_fallback"]


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class QueuedTurn:
    queue_id: str
    invocation_id: str
    workspace_id: str
    manager_session_id: str
    authorized_by: str
    message: str
    queued_at: str
    source: QueueSource = "queue"
    ask_id: str | None = None

    def summary(self, *, reason: str | None = None) -> dict[str, object]:
        masked = mask_secrets(self.message)
        preview = masked[:200] + ("…" if len(masked) > 200 else "")
        data: dict[str, object] = {
            "queue_id": self.queue_id,
            "invocation_id": self.invocation_id,
            "authorized_by": self.authorized_by,
            "queued_at": self.queued_at,
            "source": self.source,
            "preview": preview,
        }
        if reason is not None:
            data["reason"] = reason
        return data


class TurnQueue:
    """Process-local authorized follow-up queue for running private tasks."""

    def __init__(self) -> None:
        self._queues: dict[str, deque[QueuedTurn]] = {}
        self._transitioning: set[str] = set()
        self._voided: dict[str, list[dict[str, object]]] = {}

    def enqueue(
        self,
        *,
        invocation_id: str,
        workspace_id: str,
        manager_session_id: str,
        authorized_by: str,
        message: str,
        source: QueueSource = "queue",
        front: bool = False,
        ask_id: str | None = None,
    ) -> QueuedTurn:
        encoded = message.encode("utf-8")
        if not encoded or not message.strip():
            raise ValueError("Queued message must not be empty")
        if len(encoded) > MAX_QUEUE_MESSAGE_BYTES:
            raise ValueError(
                f"Queued message exceeds {MAX_QUEUE_MESSAGE_BYTES} UTF-8 bytes (got {len(encoded)})"
            )
        bucket = self._queues.setdefault(invocation_id, deque())
        if len(bucket) >= MAX_QUEUE_PER_TASK:
            raise ValueError(
                f"Task {invocation_id} already has {MAX_QUEUE_PER_TASK} queued messages"
            )
        item = QueuedTurn(
            queue_id=uuid.uuid4().hex[:12],
            invocation_id=invocation_id,
            workspace_id=workspace_id,
            manager_session_id=manager_session_id,
            authorized_by=authorized_by,
            message=message,
            queued_at=_now(),
            source=source,
            ask_id=ask_id,
        )
        if front:
            bucket.appendleft(item)
        else:
            bucket.append(item)
        return item

    def peek_next(self, invocation_id: str) -> QueuedTurn | None:
        bucket = self._queues.get(invocation_id)
        return bucket[0] if bucket else None

    def pop_next(self, invocation_id: str) -> QueuedTurn | None:
        bucket = self._queues.get(invocation_id)
        if not bucket:
            return None
        item = bucket.popleft()
        if not bucket:
            self._queues.pop(invocation_id, None)
        return item

    def transfer(self, old_invocation_id: str, new_invocation_id: str) -> None:
        """Carry remaining queued items forward to the newly started continuation invocation."""
        bucket = self._queues.pop(old_invocation_id, None)
        if not bucket:
            return
        moved = deque(
            QueuedTurn(
                queue_id=item.queue_id,
                invocation_id=new_invocation_id,
                workspace_id=item.workspace_id,
                manager_session_id=item.manager_session_id,
                authorized_by=item.authorized_by,
                message=item.message,
                queued_at=item.queued_at,
                source=item.source,
                ask_id=item.ask_id,
            )
            for item in bucket
        )
        self._queues[new_invocation_id] = moved

    def record_voided(self, invocation_id: str, items: list[dict[str, object]]) -> None:
        if items:
            self._voided.setdefault(invocation_id, []).extend(items)

    def cancel_all(self, invocation_id: str, reason: str) -> list[dict[str, object]]:
        bucket = self._queues.pop(invocation_id, None)
        if not bucket:
            return []
        voided = [item.summary(reason=reason) for item in bucket]
        self._voided.setdefault(invocation_id, []).extend(voided)
        return voided

    def cancel_by_ask_id(self, invocation_id: str, ask_id: str, reason: str) -> list[str]:
        """Remove any queued delivery for ask_id so a reply already read is not sent again."""
        bucket = self._queues.get(invocation_id)
        if not bucket:
            return []
        kept: deque[QueuedTurn] = deque()
        removed_ids: list[str] = []
        voided: list[dict[str, object]] = []
        for item in bucket:
            if item.ask_id == ask_id:
                removed_ids.append(item.queue_id)
                voided.append(item.summary(reason=reason))
            else:
                kept.append(item)
        if not removed_ids:
            return []
        if kept:
            self._queues[invocation_id] = kept
        else:
            self._queues.pop(invocation_id, None)
        self._voided.setdefault(invocation_id, []).extend(voided)
        return removed_ids

    def take_voided(self, invocation_id: str) -> list[dict[str, object]]:
        return self._voided.pop(invocation_id, [])

    def peek_voided(self, invocation_id: str) -> list[dict[str, object]]:
        return list(self._voided.get(invocation_id, ()))

    def pending_count(self, invocation_id: str) -> int:
        return len(self._queues.get(invocation_id, ()))

    def mark_transitioning(self, invocation_id: str) -> None:
        self._transitioning.add(invocation_id)

    def clear_transitioning(self, invocation_id: str) -> None:
        self._transitioning.discard(invocation_id)

    def is_transitioning(self, invocation_id: str) -> bool:
        return invocation_id in self._transitioning

    def restart_safe(self) -> bool:
        return not self._queues and not self._transitioning
