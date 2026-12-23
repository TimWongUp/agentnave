"""One turn's state, built from the transcript and hook events, and its stream-json result."""

from __future__ import annotations

import glob
import json
import os
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast

from agentnave.json_text import json_text
from agentnave.native_sessions import clean_model

# Seconds to wait for the second half of a (Stop hook, system/turn_duration) pair before
# falling back to transcript background-task tracking (ADR-0114 section 4).
PAIR_TIMEOUT = 4.0
# Seconds to hold turn end when a steer was just pasted to PTY and awaits transcript confirmation.
STEER_END_GRACE = 3.0
# Seconds to wait for a confirmed queued steer to start its follow-up sub-turn after Stop+duration.
QUEUED_STEER_GRACE = 8.0
# Bound unconfirmed steers kept for late ACK matching across long tool executions within one turn.
_MAX_UNCONFIRMED_STEERS = 64
_MAX_BG_REPLY_CHARS = 512 * 1024
_PASTED_CONTENT = re.compile(r"<pasted_content\b[^>]*>(.*?)</pasted_content\b[^>]*>", re.S)

# Background task types reported by Claude Code's Stop.background_tasks that wake the main turn.
# session_crons and internal tasks (dream, auto-mode scan) do not wake the main turn.
_WAKING_TASK_TYPES = frozenset(
    {
        "shell",
        "bash",
        "local_bash",
        "monitor",
        "subagent",
        "agent",
        "local_agent",
        "remote_agent",
        "in_process_teammate",
        "mcp",
        "mcp_task",
        "mcp_tool",
        "remote_mcp",
        "workflow",
        "local_workflow",
    }
)
_TERMINAL_TASK_STATUSES = frozenset(
    {"completed", "done", "failed", "killed", "stopped", "cancelled", "canceled"}
)
_RUNNING_NOTIFICATION_STATUSES = frozenset({"running", "in_progress", "event", "progress"})
_NON_BG_TASK_TOOLS = frozenset(
    {"TaskStop", "TaskOutput", "TaskGet", "TaskList", "TaskCreate", "TaskUpdate"}
)
_INTERRUPTED_TEXTS = frozenset(
    {"[Request interrupted by user]", "[Request interrupted by user for tool use]"}
)
_STATUS_TAG = re.compile(r"<status>\s*([^<\s]+)\s*</status>", re.IGNORECASE)
_STOP_MISSING_WARNING = (
    "Claude Stop hook did not arrive after turn_duration; "
    "fell back to transcript background-task tracking"
)
_DURATION_MISSING_WARNING = (
    "Claude turn_duration did not arrive after Stop hook; "
    "fell back to transcript background-task tracking"
)
_QUEUED_STEER_TIMEOUT_WARNING = (
    "Claude queued steer did not start a follow-up sub-turn; ending turn"
)


def object_dict(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def emit(event: dict[str, object]) -> None:
    # UTF-8 bytes whatever the console code page, without escaping, which would double CJK output.
    sys.stdout.buffer.write((json_text(event) + "\n").encode())
    sys.stdout.buffer.flush()


def emit_steer_ack(
    steer_id: str,
    status: Literal["accepted", "rejected"],
    *,
    reason: str | None = None,
    provider_ref: str | None = None,
) -> None:
    emit(
        {
            "type": "agentnave_steer_ack",
            "steer_id": steer_id,
            "status": status,
            "reason": reason,
            "provider_ref": provider_ref,
        }
    )


def steer_fingerprint(text: str) -> str:
    """Whitespace- and Unicode-Cf-normalized text used to match steered transcript rows."""
    stripped = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return " ".join(stripped.split())


def _steer_fingerprints(text: str) -> tuple[str, ...]:
    """Candidate fingerprints for a transcript row: exact text first, then unwrapped pasted text."""
    exact = steer_fingerprint(text)
    if not exact:
        return ()
    if "<pasted_content" not in text:
        return (exact,)
    unwrapped = steer_fingerprint(_PASTED_CONTENT.sub(r"\1", text))
    if unwrapped and unwrapped != exact:
        return (exact, unwrapped)
    return (exact,)


def _user_text_blocks(content: object) -> list[str]:
    if isinstance(content, str):
        return [content] if content else []
    if not isinstance(content, list):
        return []
    return [
        text
        for raw in cast(list[object], content)
        if (block := object_dict(raw)).get("type") == "text"
        and isinstance((text := block.get("text")), str)
        and text
    ]


def _is_non_human_payload(origin: object, text: str) -> bool:
    if isinstance(origin, str):
        kind = origin.strip().lower()
        if kind and kind != "human":
            return True
    else:
        kind = object_dict(origin).get("kind")
        if isinstance(kind, str) and kind.strip().lower() not in ("", "human"):
            return True
    return text.lstrip().startswith("<task-notification>")


def transcript_event(row: dict[str, object], session_id: str) -> dict[str, object] | None:
    if row.get("isSidechain") or row.get("isMeta"):
        return None
    if row.get("type") not in ("assistant", "user") or not isinstance(row.get("message"), dict):
        return None
    return {
        "type": row["type"],
        "message": row["message"],
        "session_id": session_id,
        "parent_tool_use_id": None,
    }


# Claude Code's three wordings (timed, a message arrived, server-side task) all open this way.
_MCP_MOVED = re.compile(r'MCP tool "[^"]*" [^\n]*?was moved to the background as task (\w+)')


def _result_text(content: object) -> str:
    if isinstance(content, str):
        return content
    blocks = cast(list[object], content) if isinstance(content, list) else []
    return str(object_dict(blocks[0]).get("text", "")) if blocks else ""


def _user_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "".join(
        str(block.get("text", ""))
        for raw in cast(list[object], content)
        if (block := object_dict(raw)).get("type") == "text"
    )


def _assistant_text(message: dict[str, object]) -> str:
    content = message.get("content")
    blocks = cast(list[object], content) if isinstance(content, list) else []
    return "".join(
        str(object_dict(block).get("text", ""))
        for block in blocks
        if object_dict(block).get("type") == "text"
    )


def is_user_prompt(event: dict[str, object]) -> bool:
    if event.get("type") != "user":
        return False
    content = cast(dict[str, object], event["message"]).get("content")
    return isinstance(content, str) or (
        isinstance(content, list)
        and any(
            isinstance(b, dict) and cast(dict[str, object], b).get("type") != "tool_result"
            for b in cast(list[object], content)
        )
    )


def _has_tool_result(event: dict[str, object]) -> bool:
    if event.get("type") != "user":
        return False
    content = cast(dict[str, object], event["message"]).get("content")
    return isinstance(content, list) and any(
        isinstance(b, dict) and cast(dict[str, object], b).get("type") == "tool_result"
        for b in cast(list[object], content)
    )


def is_task_notification(row: dict[str, object], event: dict[str, object]) -> bool:
    """Whether a user transcript row is a system-injected <task-notification> wake."""
    if event.get("type") != "user":
        return False
    if row.get("turnOrigin") == "human":
        return False
    if row.get("turnOrigin") == "task_notification":
        return True
    if object_dict(row.get("origin")).get("kind") == "task-notification":
        return True
    text = _user_text(cast(dict[str, object], event["message"]).get("content")).lstrip()
    return text.startswith("<task-notification>")


def _waking_background_tasks(event: dict[str, object]) -> tuple[bool, tuple[str, ...]]:
    """Return (has_background_tasks_field, waking_task_ids) from a Stop hook payload."""
    if "background_tasks" not in event or not isinstance(event.get("background_tasks"), list):
        return False, ()
    found: list[str] = []
    seen: set[str] = set()
    for index, raw in enumerate(cast(list[object], event["background_tasks"])):
        item = object_dict(raw)
        if not item:
            continue
        status = str(item.get("status") or "").strip().lower()
        if status in _TERMINAL_TASK_STATUSES:
            continue
        kind = str(item.get("type") or "").strip().lower().replace("-", "_").replace(" ", "_")
        if kind not in _WAKING_TASK_TYPES:
            continue
        task_id = next(
            (
                val
                for key in ("id", "task_id", "tool_use_id")
                if isinstance((val := item.get(key)), str) and val
            ),
            f"{kind}:{index}",
        )
        if task_id not in seen:
            seen.add(task_id)
            found.append(task_id)
    return True, tuple(found)


@dataclass(frozen=True, slots=True)
class _StopSignal:
    prompt_id: str | None
    has_bg_field: bool
    waking_tasks: tuple[str, ...]
    received_at: float


@dataclass(frozen=True, slots=True)
class _DurationSignal:
    prompt_id: str | None
    received_at: float


@dataclass(slots=True)
class _InFlightSteer:
    steer_id: str
    fingerprint: str
    sent_at: float


@dataclass(slots=True)
class _HoldEnd:
    has_duration: bool
    since: float
    deadline: float
    reason: Literal["unconfirmed", "queued", "removed"]


def _match_signal[T: (_StopSignal, _DurationSignal)](
    queue: list[T], prompt_id: str | None
) -> int | None:
    if not queue:
        return None
    if prompt_id:
        for idx, item in enumerate(queue):
            if item.prompt_id == prompt_id:
                return idx
        for idx, item in enumerate(queue):
            if item.prompt_id is None:
                return idx
        return None
    return 0


@dataclass
class Turn:
    session_id: str
    assistant: dict[str, object] = field(default_factory=dict[str, object])
    denials: list[dict[str, object]] = field(default_factory=list[dict[str, object]])
    warnings: list[str] = field(default_factory=list[str])
    error: str | None = None
    user_seen: bool = False
    done: bool = False
    transcript_finished: bool = False
    pending_prompts: set[str] = field(default_factory=set[str])
    # Background tool calls tracked from the transcript (used for older Claude versions
    # without Stop.background_tasks, or when Stop/turn_duration pairing times out).
    background: set[str] = field(default_factory=set[str])
    # MCP tool calls seen, whose results alone may announce a move to the background.
    mcp_calls: set[str] = field(default_factory=set[str])
    # The permission mode Claude Code reported for the prompt, and whether the mode check
    # held the prompt back to restart in the fallback mode.
    mode: str = ""
    mode_blocked: bool = False
    # Live model reported by SessionStart before the first assistant message arrives.
    model: str | None = None
    _emitted_init_model: tuple[str, str] | None = None
    # Replies committed at the end of each sub-turn within this dispatch, concatenated in order.
    subturn_replies: list[str] = field(default_factory=list[str])
    _current_reply: str = ""
    _bg_aliases: dict[str, str] = field(default_factory=dict[str, str])
    _tool_names: dict[str, str] = field(default_factory=dict[str, str])
    _task_stops: dict[str, str] = field(default_factory=dict[str, str])
    _parents: dict[str, str | None] = field(default_factory=dict[str, str | None])
    _prompt_ids: dict[str, str] = field(default_factory=dict[str, str])
    _pending_stops: list[_StopSignal] = field(default_factory=list[_StopSignal])
    _pending_durations: list[_DurationSignal] = field(default_factory=list[_DurationSignal])
    _stop_bg_active: tuple[str, ...] | None = None
    _bg_wait_active: bool = False
    _subturn_idle: bool = False
    _unconfirmed_steers: list[_InFlightSteer] = field(default_factory=list[_InFlightSteer])
    _queued_steers: list[str] = field(default_factory=list[str])
    _seen_steer_delivery_ids: set[str] = field(default_factory=set[str])
    _last_removed_steer: tuple[str, float] | None = None
    _hold_end: _HoldEnd | None = None
    _active_subturns: int = 0
    _seen_subturn_prompt_ids: set[str] = field(default_factory=set[str])
    _settled_prompt_ids: set[str] = field(default_factory=set[str])

    def register_steer_sent(self, steer_id: str, paste: str, now: float | None = None) -> None:
        current = time.monotonic() if now is None else now
        self._unconfirmed_steers.append(_InFlightSteer(steer_id, steer_fingerprint(paste), current))
        if len(self._unconfirmed_steers) > _MAX_UNCONFIRMED_STEERS:
            del self._unconfirmed_steers[: len(self._unconfirmed_steers) - _MAX_UNCONFIRMED_STEERS]

    def cancel_unsent_steer(self, steer_id: str) -> bool:
        for idx, item in enumerate(self._unconfirmed_steers):
            if item.steer_id == steer_id:
                self._unconfirmed_steers.pop(idx)
                return True
        return False

    def is_steer_confirmed(self, steer_id: str) -> bool:
        return not any(item.steer_id == steer_id for item in self._unconfirmed_steers)

    def has_ending_hold(self) -> bool:
        return self._hold_end is not None

    def _has_fresh_unconfirmed_steer(self, now: float) -> bool:
        return any(now - item.sent_at < STEER_END_GRACE for item in self._unconfirmed_steers)

    def has_pending_steer(self, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else now
        return bool(self._queued_steers) or self._has_fresh_unconfirmed_steer(current)

    def _start_subturn(self, prompt_id: str | None) -> bool:
        if prompt_id:
            if prompt_id in self._seen_subturn_prompt_ids:
                return False
            self._seen_subturn_prompt_ids.add(prompt_id)
        self._active_subturns += 1
        return True

    def _confirm_steer(
        self,
        fingerprint: str,
        *,
        provider_ref: Literal["queue_enqueue", "queued_command", "subturn_user"],
        now: float,
    ) -> bool:
        if not fingerprint:
            return False
        # Match newest-first so a fresh retry with the same text is never hijacked by an older
        # unconfirmed steer that timed out.
        for idx in range(len(self._unconfirmed_steers) - 1, -1, -1):
            item = self._unconfirmed_steers[idx]
            if item.fingerprint == fingerprint:
                self._unconfirmed_steers.pop(idx)
                # Drop older stale entries with the same fingerprint so they cannot claim a later
                # dequeued user row.
                self._unconfirmed_steers = [
                    other
                    for other in self._unconfirmed_steers
                    if not (
                        other.fingerprint == fingerprint and now - other.sent_at >= STEER_END_GRACE
                    )
                ]
                emit_steer_ack(item.steer_id, "accepted", provider_ref=provider_ref)
                if provider_ref == "queue_enqueue":
                    self._queued_steers.append(fingerprint)
                    # Preserve any active end hold by upgrading it to queued-steer grace.
                    if self._hold_end is not None:
                        self._hold_end = _HoldEnd(
                            self._hold_end.has_duration,
                            now,
                            now + QUEUED_STEER_GRACE,
                            "queued",
                        )
                elif provider_ref == "queued_command":
                    if self._hold_end is not None:
                        if self._active_subturns == 0:
                            self._hold_end = _HoldEnd(
                                self._hold_end.has_duration,
                                now,
                                now + STEER_END_GRACE,
                                "removed",
                            )
                        else:
                            self._hold_end = None
                else:
                    self._hold_end = None
                return True
        return False

    def _confirm_steer_text(
        self,
        text: str,
        *,
        provider_ref: Literal["queue_enqueue", "queued_command", "subturn_user"],
        now: float,
    ) -> bool:
        return any(
            self._confirm_steer(candidate, provider_ref=provider_ref, now=now)
            for candidate in _steer_fingerprints(text)
        )

    def _matched_queued_fingerprint(self, text: str) -> str | None:
        return next((fp for fp in _steer_fingerprints(text) if fp in self._queued_steers), None)

    def _is_duplicate_attachment(
        self, fingerprints: tuple[str, ...], delivery_id: str | None, now: float
    ) -> bool:
        if delivery_id and delivery_id in self._seen_steer_delivery_ids:
            return True
        if self._last_removed_steer is not None:
            prev_fp, prev_at = self._last_removed_steer
            if prev_fp in fingerprints and now - prev_at <= 1.0:
                self._last_removed_steer = None
                if delivery_id:
                    self._seen_steer_delivery_ids.add(delivery_id)
                return True
        return False

    def _consume_queued_steer(
        self,
        fingerprint: str,
        delivery_id: str | None = None,
        *,
        from_remove: bool = False,
        from_attachment: bool = False,
        now: float | None = None,
    ) -> bool:
        if not fingerprint:
            return False
        if delivery_id and delivery_id in self._seen_steer_delivery_ids:
            return False
        current = time.monotonic() if now is None else now
        if from_attachment and self._last_removed_steer is not None:
            prev_fp, prev_at = self._last_removed_steer
            if prev_fp == fingerprint and current - prev_at <= 1.0:
                self._last_removed_steer = None
                if delivery_id:
                    self._seen_steer_delivery_ids.add(delivery_id)
                return False
        try:
            self._queued_steers.remove(fingerprint)
        except ValueError:
            return False
        if delivery_id:
            self._seen_steer_delivery_ids.add(delivery_id)
        elif from_remove:
            self._last_removed_steer = (fingerprint, current)
        return True

    def _on_queue_emptied(self, now: float) -> None:
        if (
            self._hold_end is not None
            and self._hold_end.reason == "queued"
            and not self._queued_steers
        ):
            # Keep a short grace window after remove/popAll so an immediately following user or
            # assistant row is not killed on the same loop tick.
            self._hold_end = _HoldEnd(
                self._hold_end.has_duration,
                now,
                min(self._hold_end.deadline, now + STEER_END_GRACE),
                "removed",
            )

    def _note_warning(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)

    def _index_row(self, row: dict[str, object]) -> None:
        if row.get("isSidechain"):
            return
        uid = row.get("uuid")
        if isinstance(uid, str) and uid:
            parent = row.get("parentUuid")
            self._parents[uid] = parent if isinstance(parent, str) and parent else None
            pid = row.get("promptId")
            if isinstance(pid, str) and pid:
                self._prompt_ids[uid] = pid

    def _resolve_prompt_id(self, row: dict[str, object]) -> str | None:
        pid = row.get("promptId")
        if isinstance(pid, str) and pid:
            return pid
        cursor = row.get("parentUuid")
        seen: set[str] = set()
        while isinstance(cursor, str) and cursor and cursor not in seen and len(seen) < 512:
            seen.add(cursor)
            if cursor in self._prompt_ids:
                return self._prompt_ids[cursor]
            cursor = self._parents.get(cursor)
        return None

    def _commit_subturn_reply(self) -> None:
        if self._current_reply:
            self.subturn_replies.append(self._current_reply)
            self._current_reply = ""

    def reply_text(self) -> str:
        parts = list(self.subturn_replies)
        if self._current_reply:
            parts.append(self._current_reply)
        elif not parts and self.assistant:
            fallback = _assistant_text(self.assistant)
            if fallback:
                parts.append(fallback)
        return "\n\n".join(parts)

    def has_reply(self) -> bool:
        return bool(self.reply_text().strip()) or bool(self.assistant)

    def _register_bg(self, key: str, *aliases: str) -> None:
        if not key:
            return
        canonical = self._bg_aliases.get(key)
        if canonical is None:
            for alias in aliases:
                if alias and alias in self._bg_aliases:
                    canonical = self._bg_aliases[alias]
                    break
        if canonical is None:
            canonical = key
            self.background.add(canonical)
        self._bg_aliases[canonical] = canonical
        self._bg_aliases[key] = canonical
        for alias in aliases:
            if alias:
                self._bg_aliases[alias] = canonical

    def _settle_bg(self, identifier: str) -> None:
        if not identifier:
            return
        canonical = self._bg_aliases.get(identifier, identifier)
        self.background.discard(canonical)
        for alias in [k for k, v in self._bg_aliases.items() if v == canonical]:
            del self._bg_aliases[alias]

    def transcript(self, row: dict[str, object], now: float | None = None) -> None:
        self._index_row(row)
        current = time.monotonic() if now is None else now
        if not row.get("isSidechain") and row.get("type") == "queue-operation":
            op = row.get("operation")
            data = object_dict(row.get("data"))
            raw_payload = row.get("content")
            if raw_payload is None:
                raw_payload = data.get("content")
            if raw_payload is None:
                raw_payload = row.get("prompt")
            raw_content = _user_text(raw_payload)
            origin = row.get("origin") if row.get("origin") is not None else data.get("origin")
            if op == "enqueue":
                if not _is_non_human_payload(origin, raw_content):
                    self._confirm_steer_text(raw_content, provider_ref="queue_enqueue", now=current)
            elif op == "remove":
                raw_delivery = row.get("deliveryId") or row.get("commandUuid")
                delivery_id = (
                    raw_delivery if isinstance(raw_delivery, str) and raw_delivery else None
                )
                matched_fp = self._matched_queued_fingerprint(raw_content)
                if matched_fp:
                    self._consume_queued_steer(
                        matched_fp, delivery_id, from_remove=True, now=current
                    )
                elif not steer_fingerprint(raw_content) and self._queued_steers:
                    self._queued_steers.pop(0)
                self._on_queue_emptied(current)
            elif op == "popAll":
                self._queued_steers.clear()
                self._last_removed_steer = None
                self._on_queue_emptied(current)
        event = transcript_event(row, self.session_id)
        if event is not None:
            emit(event)
            if event["type"] == "user":
                msg_content = cast(dict[str, object], event["message"]).get("content")
                user_text = _user_text(msg_content)
                if self.user_seen and user_text.strip() in _INTERRUPTED_TEXTS:
                    self.error = "Claude turn was interrupted"
                    return
                row_pid = row.get("promptId")
                prompt_id = row_pid if isinstance(row_pid, str) and row_pid else None
                if is_task_notification(row, event):
                    self._commit_subturn_reply()
                    if self.user_seen:
                        self._start_subturn(prompt_id)
                    self._subturn_idle = False
                    self._hold_end = None
                elif _has_tool_result(event):
                    # Tool results (even with accompanying text/image blocks) belong to the
                    # current sub-turn and must not increment _active_subturns. Still match
                    # any accompanying top-level text block (never tool_result.content) in case
                    # Claude injected a mid-turn absorbed steer alongside tool output.
                    self._subturn_idle = False
                    if self.user_seen:
                        non_empty = [t for t in _user_text_blocks(msg_content) if t.strip()]
                        matched_any = False
                        for candidate_text in non_empty:
                            if row.get("turnOrigin") != "human" and _is_non_human_payload(
                                row.get("origin"), candidate_text
                            ):
                                continue
                            if matched_fp := self._matched_queued_fingerprint(candidate_text):
                                self._consume_queued_steer(matched_fp, now=current)
                                matched_any = True
                            elif self._confirm_steer_text(
                                candidate_text, provider_ref="subturn_user", now=current
                            ):
                                matched_any = True
                        if (
                            not matched_any
                            and len(non_empty) > 1
                            and not (
                                row.get("turnOrigin") != "human"
                                and _is_non_human_payload(row.get("origin"), user_text)
                            )
                        ):
                            if matched_fp := self._matched_queued_fingerprint(user_text):
                                self._consume_queued_steer(matched_fp, now=current)
                            else:
                                self._confirm_steer_text(
                                    user_text, provider_ref="subturn_user", now=current
                                )
                elif is_user_prompt(event):
                    if not self.user_seen:
                        self.user_seen = True
                        self._start_subturn(prompt_id)
                    else:
                        self._commit_subturn_reply()
                        self._start_subturn(prompt_id)
                        self._subturn_idle = False
                        self._hold_end = None
                        # Prefer consuming an already-enqueued steer before matching unconfirmed
                        # entries so a stale lost steer can never claim a dequeued retry.
                        if matched_fp := self._matched_queued_fingerprint(user_text):
                            self._consume_queued_steer(matched_fp, now=current)
                        else:
                            self._confirm_steer_text(
                                user_text, provider_ref="subturn_user", now=current
                            )
                else:
                    self._subturn_idle = False
            elif event["type"] == "assistant":
                self.assistant = cast(dict[str, object], event["message"])
                self._subturn_idle = False
                if (
                    self._hold_end is not None
                    and self._hold_end.reason == "removed"
                    and self._active_subturns == 0
                ):
                    # A removed/absorbed steer began producing assistant output without a new
                    # user row; treat it as an active continuation sub-turn.
                    self._hold_end = None
                    self._active_subturns = 1
                if text := _assistant_text(self.assistant):
                    self._current_reply = text
            self.track_background(event, row)
        # A notification or mid-turn absorbed human steer arriving while Claude is busy is
        # attached to the running turn instead of starting a new user row.
        attachment = object_dict(row.get("attachment"))
        if not row.get("isSidechain") and attachment.get("type") == "queued_command":
            prompt_text = _user_text(attachment.get("prompt"))
            self.settle(prompt_text)
            raw_delivery = attachment.get("delivery_id") or attachment.get("source_uuid")
            delivery_id = raw_delivery if isinstance(raw_delivery, str) and raw_delivery else None
            fingerprints = _steer_fingerprints(prompt_text)
            if not self._is_duplicate_attachment(fingerprints, delivery_id, current):
                if matched_fp := self._matched_queued_fingerprint(prompt_text):
                    self._consume_queued_steer(
                        matched_fp,
                        delivery_id,
                        from_attachment=True,
                        now=current,
                    )
                elif (
                    attachment.get("humanTurn") is not False
                    and not _is_non_human_payload(attachment.get("origin"), prompt_text)
                    and self._confirm_steer_text(
                        prompt_text, provider_ref="queued_command", now=current
                    )
                    and delivery_id
                ):
                    self._seen_steer_delivery_ids.add(delivery_id)
            self._on_queue_emptied(current)
        if (
            not row.get("isSidechain")
            and row.get("type") == "system"
            and row.get("subtype") == "turn_duration"
        ):
            self._on_turn_duration(self._resolve_prompt_id(row), current)

    def track_background(
        self, event: dict[str, object], row: dict[str, object] | None = None
    ) -> None:
        content = cast(dict[str, object], event["message"]).get("content")
        if event["type"] == "user":
            # Notifications arrive as the message itself or its text blocks; a tool's output
            # may quote one and must not settle anything.
            self.settle(_user_text(content))
            ok_ids = self._track_tool_results(content)
            if row is not None:
                self._track_tool_use_result(row, ok_ids)
            return
        for raw in cast(list[object], content) if isinstance(content, list) else []:
            block = object_dict(raw)
            if block.get("type") != "tool_use":
                continue
            call_id = block.get("id")
            if not isinstance(call_id, str) or not call_id:
                continue
            tool_name = str(block.get("name", ""))
            self._tool_names[call_id] = tool_name
            tool_input = object_dict(block.get("input"))
            if tool_name.startswith("mcp__"):
                self.mcp_calls.add(call_id)
            if tool_name == "TaskStop":
                target = tool_input.get("task_id") or tool_input.get("shell_id")
                if isinstance(target, str) and target:
                    self._task_stops[call_id] = target
            if tool_input.get("run_in_background"):
                self._register_bg(call_id)

    def _track_tool_results(self, content: object) -> list[str]:
        ok_ids: list[str] = []
        for raw in cast(list[object], content) if isinstance(content, list) else []:
            block = object_dict(raw)
            if block.get("type") != "tool_result":
                continue
            call_id = str(block.get("tool_use_id") or "")
            # A denied or failed call never started, so no notification will follow.
            if block.get("is_error"):
                self._settle_bg(call_id)
                self._task_stops.pop(call_id, None)
                continue
            if call_id:
                ok_ids.append(call_id)
            if call_id in self._task_stops:
                self._settle_bg(self._task_stops.pop(call_id))
                continue
            # Claude may move a long MCP call to the background itself; only that call's
            # own result opens with the notice, and the notification carries just the task
            # id. Other tools' output may quote the notice and must not count.
            if call_id in self.mcp_calls and (
                moved := _MCP_MOVED.match(_result_text(block.get("content")))
            ):
                self._register_bg(moved.group(1), call_id)
        return ok_ids

    def _track_tool_use_result(self, row: dict[str, object], ok_ids: list[str]) -> None:
        """Track background launches announced in toolUseResult (#504): async Agent calls,
        backgroundTaskId (including timedOutAfterMs auto-backgrounding), and Monitor taskId."""
        result = object_dict(row.get("toolUseResult"))
        if not result or not ok_ids:
            return
        names = {self._tool_names.get(call_id, "") for call_id in ok_ids}
        if result.get("isAsync"):
            extra = [
                str(value)
                for key in ("backgroundTaskId", "taskId", "agentId")
                if isinstance(value := result.get(key), str) and value
            ]
            for call_id in ok_ids:
                self._register_bg(call_id, *extra)
        bg_id = result.get("backgroundTaskId")
        if isinstance(bg_id, str) and bg_id and not (names & _NON_BG_TASK_TOOLS):
            self._register_bg(bg_id, *ok_ids)
        task_id = result.get("taskId")
        status = str(result.get("status") or "").strip().lower()
        if (
            isinstance(task_id, str)
            and task_id
            and status not in _TERMINAL_TASK_STATUSES
            and not (names & _NON_BG_TASK_TOOLS)
        ):
            self._register_bg(task_id, *ok_ids)

    def settle(self, text: str) -> None:
        """Forget the background calls a terminal task notification names."""
        if not text:
            return
        status_match = _STATUS_TAG.search(text)
        if status_match and status_match.group(1).lower() in _RUNNING_NOTIFICATION_STATUSES:
            return
        settled_ids: set[str] = set()
        for tool_use in re.findall(r"<tool-use-id>([^<]+)</tool-use-id>", text):
            settled_ids.add(tool_use)
            self._settle_bg(tool_use)
        for task in re.findall(r"<task-id>([^<]+)</task-id>", text):
            settled_ids.add(task)
            self._settle_bg(task)
        if settled_ids and self._stop_bg_active is not None:
            remaining = tuple(tid for tid in self._stop_bg_active if tid not in settled_ids)
            self._stop_bg_active = remaining
            if not remaining:
                self._bg_wait_active = False

    def _settle_subturn(
        self,
        stop: _StopSignal | None,
        *,
        has_duration: bool,
        now: float | None = None,
        prompt_id: str | None = None,
    ) -> None:
        if not self.user_seen:
            return
        if prompt_id:
            self._settled_prompt_ids.add(prompt_id)
        self._active_subturns = max(0, self._active_subturns - 1)
        if stop is not None and stop.has_bg_field:
            self._stop_bg_active = stop.waking_tasks
            active = stop.waking_tasks
        else:
            self._stop_bg_active = None
            active = tuple(sorted(self.background))
        if self._active_subturns > 0:
            # Another sub-turn is already running (its preceding user row already committed the
            # previous reply); do not slice the active sub-turn's partial reply or end the turn.
            self.done = False
            self.transcript_finished = False
            self._hold_end = None
            self._bg_wait_active = False
            self._subturn_idle = False
            return
        self._commit_subturn_reply()
        if active:
            self.done = False
            self.transcript_finished = False
            self._hold_end = None
            self._subturn_idle = True
            if self.reply_text().strip():
                self._bg_wait_active = True
            return
        self._bg_wait_active = False
        self._subturn_idle = False
        current = time.monotonic() if now is None else now
        if self._queued_steers:
            self.done = False
            self.transcript_finished = False
            self._hold_end = _HoldEnd(has_duration, current, current + QUEUED_STEER_GRACE, "queued")
            return
        if self._has_fresh_unconfirmed_steer(current):
            self.done = False
            self.transcript_finished = False
            self._hold_end = _HoldEnd(
                has_duration, current, current + STEER_END_GRACE, "unconfirmed"
            )
            return
        self._hold_end = None
        self.done = True
        self.transcript_finished = has_duration

    def _on_stop(self, signal: _StopSignal) -> None:
        if signal.prompt_id and signal.prompt_id in self._settled_prompt_ids:
            return
        idx = _match_signal(self._pending_durations, signal.prompt_id)
        if idx is not None:
            dur = self._pending_durations.pop(idx)
            pid = signal.prompt_id or dur.prompt_id
            self._settle_subturn(signal, has_duration=True, now=signal.received_at, prompt_id=pid)
            return
        self._pending_stops.append(signal)

    def _on_turn_duration(self, prompt_id: str | None, now: float | None = None) -> None:
        if prompt_id and prompt_id in self._settled_prompt_ids:
            return
        current = time.monotonic() if now is None else now
        idx = _match_signal(self._pending_stops, prompt_id)
        if idx is not None:
            stop = self._pending_stops.pop(idx)
            pid = prompt_id or stop.prompt_id
            self._settle_subturn(stop, has_duration=True, now=current, prompt_id=pid)
            return
        self._pending_durations.append(_DurationSignal(prompt_id, current))

    def poll_timeout(self, now: float | None = None) -> None:
        """Fall back to transcript tracking when one half of Stop/turn_duration never arrives."""
        current = time.monotonic() if now is None else now
        while self._pending_durations and current - self._pending_durations[0].received_at >= (
            PAIR_TIMEOUT
        ):
            dur = self._pending_durations.pop(0)
            if self.user_seen:
                self._note_warning(_STOP_MISSING_WARNING)
                self._settle_subturn(None, has_duration=True, now=current, prompt_id=dur.prompt_id)
        while self._pending_stops and current - self._pending_stops[0].received_at >= PAIR_TIMEOUT:
            stop = self._pending_stops.pop(0)
            if self.user_seen:
                self._note_warning(_DURATION_MISSING_WARNING)
                self._settle_subturn(
                    None, has_duration=False, now=current, prompt_id=stop.prompt_id
                )
        if self._hold_end is not None and not self.done:
            hold = self._hold_end
            expired = current >= hold.deadline or (
                hold.reason == "unconfirmed" and not self._has_fresh_unconfirmed_steer(current)
            )
            if expired:
                if hold.reason == "queued" and self._queued_steers:
                    self._queued_steers.clear()
                    self._note_warning(_QUEUED_STEER_TIMEOUT_WARNING)
                self._hold_end = None
                if (
                    self._active_subturns == 0
                    and not self.active_background_ids()
                    and not self._queued_steers
                ):
                    if hold.reason != "unconfirmed" and self._has_fresh_unconfirmed_steer(current):
                        self._hold_end = _HoldEnd(
                            hold.has_duration, current, current + STEER_END_GRACE, "unconfirmed"
                        )
                    else:
                        self.done = True
                        self.transcript_finished = hold.has_duration
                        self._bg_wait_active = False
                        self._subturn_idle = False

    def active_background_ids(self) -> tuple[str, ...]:
        if self._stop_bg_active is not None:
            return self._stop_bg_active
        return tuple(sorted(self.background))

    def background_state_event(self, now: float | None = None) -> dict[str, object]:
        active_ids = self.active_background_ids()
        reply = self.reply_text()
        waiting = (
            not self.done
            and self.error is None
            and self._bg_wait_active
            and bool(active_ids)
            and bool(reply.strip())
        )
        only_background = (
            waiting
            and self._subturn_idle
            and not self.pending_prompts
            and not self.has_pending_steer(now)
        )
        return {
            "type": "agentnave_background_tasks",
            "waiting": waiting,
            "only_background": only_background,
            "task_ids": list(active_ids) if waiting else [],
            "reply": reply[:_MAX_BG_REPLY_CHARS] if only_background else None,
            "session_id": self.session_id or None,
        }

    def hook(self, event: dict[str, object], now: float | None = None) -> None:
        name = event.get("hook_event_name")
        if name == "SessionStart":
            event_sid = event.get("session_id")
            if isinstance(event_sid, str) and event_sid and event_sid != self.session_id:
                return
            model = clean_model(event.get("model"))
            if model is not None:
                self.model = model
                if not self.assistant and self._emitted_init_model != (self.session_id, model):
                    self._emitted_init_model = (self.session_id, model)
                    emit(
                        {
                            "type": "system",
                            "subtype": "init",
                            "session_id": self.session_id,
                            "model": model,
                        }
                    )
        if name == "UserPromptSubmit":
            self.mode = str(event.get("permission_mode") or "")
            self.mode_blocked = bool(event.get("agentnave_mode_blocked"))
        # Only Claude's own refusals count: a boss refusal is the boss's decision, not a
        # permission the tier lacks.
        if name == "PermissionDenied":
            self.denials.append(
                {"tool_name": event.get("tool_name"), "tool_input": event.get("tool_input")}
            )
        if name == "Stop":
            raw_pid = event.get("prompt_id")
            prompt_id = raw_pid if isinstance(raw_pid, str) and raw_pid else None
            has_bg, waking = _waking_background_tasks(event)
            current = time.monotonic() if now is None else now
            self._on_stop(_StopSignal(prompt_id, has_bg, waking, current))
        if name == "StopFailure":
            self.error = str(event.get("error") or "Claude StopFailure")
            detail = event.get("error_details") or event.get("last_assistant_message")
            if self.error in ("authentication_failed", "invalid_api_key"):
                self.error += ": authentication failed"
            elif detail:
                self.error += f": {str(detail)[:300]}"

    def result(self) -> dict[str, object]:
        return {
            "type": "result",
            "subtype": "error_during_execution" if self.error else "success",
            "is_error": self.error is not None,
            "result": self.reply_text(),
            "session_id": self.session_id or None,
            "stop_reason": self.assistant.get("stop_reason"),
            "permission_denials": self.denials,
            "errors": [self.error] if self.error else [],
            "warnings": self.warnings,
        }


class Transcript:
    def __init__(self, session_id: str) -> None:
        # This process is one task's own child: its environment carries that task's account
        # (CLAUDE_CONFIG_DIR) or, for the default account, what the service inherited.
        root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
        self.pattern = str(root / "*" / (glob.escape(session_id) + ".jsonl"))
        self.path = self.find()
        self.offset = self.path.stat().st_size if self.path is not None else 0

    def find(self) -> Path | None:
        paths = glob.glob(self.pattern)
        return Path(paths[0]) if paths else None

    def read(self) -> list[dict[str, object]]:
        self.path = self.path or self.find()
        if self.path is None:
            return []
        rows, self.offset = self.rows(self.path, self.offset)
        return rows

    @staticmethod
    def rows(path: Path, offset: int) -> tuple[list[dict[str, object]], int]:
        """Complete JSON object lines from offset on, and the offset after them."""
        rows: list[dict[str, object]] = []
        with path.open("rb") as source:
            source.seek(offset)
            while line := source.readline():
                if not line.endswith(b"\n"):
                    break
                offset = source.tell()
                try:
                    value: object = json.loads(line)
                except ValueError:
                    continue
                if isinstance(value, dict):
                    rows.append(cast(dict[str, object], value))
        return rows, offset


# Box-drawing runs (Claude Code's dialog borders) read as words to `.split()` and drown the
# excerpt in line characters; blank them before flattening the screen.
_BORDER_RUN = re.compile(r"[\u2500-\u259f\u23ba-\u23bd]+")


def blocked(turn: Turn, reason: str, screen: str = "") -> None:
    turn.error = f"permission required: Claude interactive runtime blocked: {reason}"
    excerpt = " ".join(_BORDER_RUN.sub(" ", screen).split())[-600:]
    if excerpt:
        # Keep the screen out of `.error`: phrases like "usage limit" or "API Usage Billing" that
        # scroll past could make provider_health cool the account as a quota or billing block.
        warning = f"Claude interactive runtime screen: {excerpt}"
        if warning not in turn.warnings:
            turn.warnings.append(warning)


def unauthenticated(turn: Turn) -> None:
    """The login screen: this account has no stored login. Worded so that the run is blocked on
    authentication and the account cools down, as a `-p` run that reports it would."""
    turn.error = (
        "authentication required: Claude Code is not logged in for this account (the login "
        "screen was shown); sign in with `claude auth login` using this account's "
        "configuration directory"
    )


def drop_empty_session(transcript: Transcript) -> bool:
    """Removes the file of a session this run created without any conversation in it; whether
    the session has no conversation to resume."""
    path = transcript.find()
    if path is None:
        return True
    if any(row.get("type") in ("user", "assistant") for row in Transcript.rows(path, 0)[0]):
        return False
    path.unlink(missing_ok=True)
    return True
