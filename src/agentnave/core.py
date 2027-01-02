"""In-memory lifecycle manager for provider invocations."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
import re
import shutil
import tempfile
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Container, Coroutine, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Any

from agentnave import accounts, dirty_check, provider_health
from agentnave.adapters import ProviderAdapter, get_adapter
from agentnave.adapters.base import AdapterHooks, PreparedCommand, SteerAck, parse_json_object
from agentnave.background_tasks import (
    BACKGROUND_WAIT_REMINDER_SECONDS,
    BackgroundTasksState,
    BackgroundWaitTracker,
    background_cancel_warning,
    background_tasks_pending_error,
    reply_preview,
)
from agentnave.collab.sidecar import ENV_AUTH
from agentnave.dispatch_prompt import (
    READ_ONLY_INSTRUCTIONS,
    READ_ONLY_ZH,
    TASK_SEPARATOR,
    DispatchState,
    chinese_task,
)
from agentnave.launch_gate import LaunchGateLease, acquire_launch_gate
from agentnave.locks import lock_file, release_and_remove
from agentnave.models import (
    HOST_CLOSED,
    InvocationError,
    InvocationListing,
    InvocationPhase,
    InvocationRequest,
    InvocationResult,
    InvocationSnapshot,
    InvocationStatus,
    ProviderActivity,
)
from agentnave.native_prompts import NativePrompt, PromptChannel, mask_secrets, mask_values
from agentnave.processes import (
    ProviderCompletion,
    SupervisedProcess,
    provider_environment,
    spawn_process,
    terminate_process_tree,
)
from agentnave.progress_stall import (
    PROGRESS_STALL_SECONDS,
    ProgressTracker,
    progress_stall_guard,
    progress_stalled_error,
)
from agentnave.temp_dir import usable_temp_dir
from agentnave.timeline import Update
from agentnave.transport.sections import opening
from agentnave.usage_probe import run_usage_query
from agentnave.warm_pool import (
    KEEP_SECONDS,
    MAX_KEPT,
    MAX_MEMORY_BYTES,
    KeptProcess,
    LaunchSignature,
    WarmPool,
    can_keep,
    launch_signature,
)

_MAX_STDOUT_BYTES = 1024 * 1024
_MAX_EVENT_BYTES = 8 * 1024 * 1024
_MAX_STDERR_BYTES = 64 * 1024
_MAX_ERROR_DETAILS = 16_384
_DIAGNOSTIC_TAIL_BYTES = 4096
_SENSITIVE_DIAGNOSTIC = re.compile(
    r"authorization|bearer|cookie|password|passwd|secret|credential|private[ _-]?key|"
    r"api[ _-]?key|access[ _-]?token|refresh[ _-]?token|"
    r"(?:token|key)\b[\"']?\s*[:=]|"
    r"[a-z][a-z0-9+.-]*://[^/\s]*@|[A-Za-z0-9+/_=-]{40,}",
    re.IGNORECASE,
)
_CANCELLED_ERROR = InvocationError("cancelled", "invocation was cancelled")
_HOST_CLOSED_ERROR = InvocationError(
    HOST_CLOSED,
    "The host closed or the AgentNave service stopped before this run finished; nobody "
    "cancelled it. If a session_id was saved, resume it from the same supervisor chat.",
)
_OUTPUT_LIMIT_ERROR = InvocationError(
    "output_limit_exceeded", "provider output exceeded the AgentNave capture limit"
)
# A provider that keeps reporting retries without producing output is stuck (a network fault
# Codex retries forever); stop it instead of letting the invocation run with no end.
_RETRY_STALL_SECONDS = 300.0
# A single retry followed by silence is a recovered provider, not a stuck one: the streak only
# counts while retries keep arriving.
_RETRY_STALL_QUIET_SECONDS = 60.0
_RETRY_STALL_ERROR = InvocationError(
    "provider_error",
    "the provider kept retrying without producing output for 5 minutes; the invocation was stopped",
)
_FOREIGN_SESSION_ERROR = InvocationError(
    "foreign_session",
    "CLI returned a native session belonging to another concurrent task; "
    "output cannot be trusted, retry the task.",
)
_PIPE_DRAIN_SECONDS = 1.0
# After an Adapter's terminal event, the provider gets this long to exit on its own (ADR-0095).
_TERMINAL_GRACE_SECONDS = 0.5
_FINISHED_RETENTION_SECONDS = 7 * 24 * 60 * 60
_ENDED_TOOL_STATES = frozenset({"completed", "done", "failed", "error", "errored"})
_RECENT_TOOLS = 5


def _doing(activity: ProviderActivity | None) -> str | None:
    if activity is None:
        return None
    if activity.kind == "tool":
        return (
            "thinking"
            if (activity.state or "").lower() in _ENDED_TOOL_STATES
            else f"tool:{activity.tool_name or ''}"
        )
    if activity.kind == "lifecycle" and activity.state == "reasoning":
        return "thinking"
    if activity.kind == "message":
        return "writing"
    if activity.kind == "retry":
        return "retrying"
    return None


@dataclass(frozen=True, slots=True)
class BackgroundStatus:
    """A running invocation's background wait as a running update shows it (ADR-0114 §4)."""

    only_background: bool
    task_ids: tuple[str, ...]
    waiting_ms: int | None
    reply_preview: str | None


@dataclass(frozen=True, slots=True)
class WorkerAskNotice:
    """Controlled worker ask notification (physically separate from NativePrompt, ADR-0143)."""

    ask_id: str
    question: str
    context: str | None
    created_at: str
    content_source: str = "peer_data"

    def payload(self) -> dict[str, object]:
        data: dict[str, object] = {
            "ask_id": self.ask_id,
            "question": self.question,
            "created_at": self.created_at,
            "content_source": self.content_source,
        }
        if self.context:
            data["context"] = self.context
        return data


class SteerUnsupportedError(ValueError):
    """Raised when an invocation's adapter or runtime does not support live steer."""


class SteerBlockedByPromptError(ValueError):
    """Raised when a pending native prompt blocks live steer delivery."""


class SteerAwaitingDelegatesError(ValueError):
    """The invocation is parked between provider turns, waiting for its children."""


class SteerRejectedError(ValueError):
    """The provider explicitly confirmed the message was not delivered."""


type InvocationUpdate = InvocationResult | InvocationError | NativePrompt | WorkerAskNotice


@dataclass(frozen=True, slots=True)
class TurnContinuation:
    """Next turn to run under the same invocation_id, or an explicit terminal outcome."""

    request: InvocationRequest | None = None
    extra_env: dict[str, str] | None = None
    terminal_result: InvocationResult | None = None


type TurnCompleteCallback = Callable[[str, InvocationResult], Awaitable[TurnContinuation | None]]


def _extract_private_secrets(extra_env: Mapping[str, str] | None) -> tuple[str, ...]:
    secrets: list[str] = []
    for key, value in (extra_env or {}).items():
        if len(value) >= 6 and re.search(
            r"TOKEN|SECRET|PASSWORD|PASSWD|PASS|KEY|CREDENTIAL|AUTH|COOKIE|SESSION|BEARER|PRIVATE|CERT",
            key,
            re.I,
        ):
            secrets.append(value)
            collapsed = " ".join(value.split())
            if collapsed and collapsed != value and len(collapsed) >= 6:
                secrets.append(collapsed)
    return tuple(dict.fromkeys(secrets))


def _apply_extra_env(
    prepared: PreparedCommand, extra_env: dict[str, str] | None
) -> PreparedCommand:
    if not extra_env:
        return prepared
    unkept = prepared.unkept
    if unkept is not None:
        unkept = replace(unkept, extra_env={**unkept.extra_env, **extra_env})
    return replace(prepared, extra_env={**prepared.extra_env, **extra_env}, unkept=unkept)


def _keep_steer_stdin_open(prepared: PreparedCommand) -> PreparedCommand:
    unkept = prepared.unkept
    if unkept is not None and not unkept.keep_stdin_open:
        unkept = replace(unkept, keep_stdin_open=True)
    return replace(prepared, keep_stdin_open=True, unkept=unkept)


def _set_event() -> asyncio.Event:
    event = asyncio.Event()
    event.set()
    return event


def _apply_steer_ack(entry: dict[str, object], ack: SteerAck) -> None:
    if ack.status == "accepted":
        entry.update(
            delivery_status="delivered_to_runtime",
            accepted_at=datetime.now(UTC).isoformat(),
            provider_ref=ack.provider_ref,
        )
    else:
        entry.update(delivery_status="rejected", reason=ack.reason)


@dataclass(slots=True)
class _InvocationRecord:
    request: InvocationRequest
    health_root: Path | None = None
    reported_model: str | None = None
    reported_effort: str | None = None
    started_wall_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    started_at: float = field(default_factory=time.monotonic)
    phase: InvocationPhase = InvocationPhase.PREPARING
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[InvocationResult] | None = None
    cleanup_handle: asyncio.TimerHandle | None = None
    overlapping_writers: set[Path] | None = None
    process: asyncio.subprocess.Process | None = None
    last_event_at: float | None = None
    last_activity: ProviderActivity | None = None
    last_activity_at: float | None = None
    doing: str | None = None
    doing_since: float | None = None
    # When the current run of "retrying" activity began, so a stuck provider can be timed out.
    retry_since: float | None = None
    retry_at: float | None = None
    tool_names: dict[str, str] = field(default_factory=lambda: {})
    # Names of the latest tool calls, oldest first, one entry per call.
    recent_tools: deque[str] = field(default_factory=lambda: deque[str](maxlen=_RECENT_TOOLS))
    terminal_event: asyncio.Event = field(default_factory=asyncio.Event)
    attention_event: asyncio.Event = field(default_factory=asyncio.Event)
    pending_attention: deque[InvocationError] = field(
        default_factory=lambda: deque[InvocationError]()
    )
    reported_errors: set[str] = field(default_factory=lambda: set[str]())
    output_tail: str = ""
    progress_heads: deque[str] = field(default_factory=lambda: deque[str](maxlen=5))
    raw_progress_head: str = ""
    output_at: float | None = None
    output_event_type: str | None = None
    # Whether a caller has received the final result; lets the relay restart only when no
    # unread result would be lost.
    result_read: bool = False
    prompts: PromptChannel = field(default_factory=PromptChannel)
    start_seq: int = 0
    end_seq: int | None = None
    session_id: str | None = None
    # The session last reported through on_session_id, or the one this turn resumes.
    captured_session_id: str | None = None
    on_session_id: Callable[[str], None] | None = None
    # Why the run is being stopped; the first cause stands.
    cancel_error: InvocationError | None = None
    on_inbox_change: Callable[[], None] | None = None
    on_model_change: Callable[[], None] | None = None
    background_wait: BackgroundWaitTracker = field(default_factory=BackgroundWaitTracker)
    background_wait_changed: asyncio.Event = field(default_factory=asyncio.Event)
    background_only: bool = False
    background_reply: str | None = None
    progress: ProgressTracker = field(default_factory=ProgressTracker)
    # A process whose turn ended with it still running, until the run's outcome decides
    # whether it is kept for the next resume (ADR-0120).
    kept: KeptProcess | None = None
    # Runs in an isolated dir, which is released after the run: its process is never kept.
    isolated: bool = False
    # False for a one-off run nobody resumes (a delegated leaf child): never kept (ADR-0146).
    keep_warm: bool = True
    pending_worker_asks: deque[WorkerAskNotice] = field(
        default_factory=lambda: deque[WorkerAskNotice]()
    )
    supports_steer: bool = False
    stdin_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    steer_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    stdin_ready: asyncio.Event = field(default_factory=lambda: _set_event())
    turn_seq: int = 1
    steer_waiters: dict[str, asyncio.Future[SteerAck | None]] = field(
        default_factory=dict[str, asyncio.Future[SteerAck | None]]
    )
    unknown_steers: dict[str, dict[str, object]] = field(
        default_factory=dict[str, dict[str, object]]
    )
    steer_audit: list[dict[str, object]] = field(default_factory=lambda: [])
    private_secrets: tuple[str, ...] = ()
    timeline_sink: Callable[[Update, tuple[str, ...]], None] | None = None
    awaiting_delegates: bool = False
    waiting_launch_gate: bool = False
    # A later turn under the same invocation id: when it started and, once ended, its length.
    turn_started_at: float | None = None
    turn_ms: int | None = None

    def reset_for_next_turn(
        self,
        request: InvocationRequest,
        *,
        session_id: str | None,
        extra_secrets: tuple[str, ...],
        keep_stdin_open: bool,
        prompt_encode: Callable[[dict[str, object]], bytes] | None,
        prompt_changed: Callable[[], None] | None,
    ) -> None:
        self.request = request
        self.session_id = session_id or self.session_id
        self.captured_session_id = request.session_id
        self.reported_model = None
        self.reported_effort = None
        self.turn_started_at = time.monotonic()
        self.turn_ms = None
        self.phase = InvocationPhase.PREPARING
        self.end_seq = None
        self.awaiting_delegates = False
        self.waiting_launch_gate = False
        self.terminal_event = asyncio.Event()
        self.background_wait = BackgroundWaitTracker()
        self.background_wait_changed = asyncio.Event()
        self.background_only = False
        self.background_reply = None
        self.progress = ProgressTracker()
        self.prompts = PromptChannel()
        if keep_stdin_open:
            self.prompts.encode = prompt_encode
            self.prompts.changed = prompt_changed
        self.retry_since = None
        self.retry_at = None
        self.output_tail = ""
        self.raw_progress_head = ""
        self.output_event_type = None
        if extra_secrets:
            self.private_secrets = tuple(dict.fromkeys((*self.private_secrets, *extra_secrets)))

    def raise_worker_ask(self, notice: WorkerAskNotice) -> None:
        """Queue a controlled worker ask for the next wait and wake the inbox."""
        self.pending_worker_asks.append(notice)
        self.attention_event.set()
        if self.on_inbox_change is not None:
            self.on_inbox_change()

    def raise_attention(self, error: InvocationError) -> None:
        """Queue a running-time blocker for the next wait and wake the inbox."""
        self.pending_attention.append(error)
        self.attention_event.set()
        if self.on_inbox_change is not None:
            self.on_inbox_change()

    def accepts_reminders(self) -> bool:
        """Whether a one-shot reminder still makes sense: the run is live and unsettled."""
        return (
            not self.awaiting_delegates
            and self.phase != InvocationPhase.STOPPING
            and not self.terminal_event.is_set()
            and (self.task is None or not self.task.done())
        )

    def counts_silence(self) -> bool:
        """Whether quiet time counts toward the no-progress reminder (ADR-0116)."""
        return (
            not self.awaiting_delegates
            and not self.prompts.pending()
            and not self.background_wait.waiting
        )

    def observe_background_tasks(self, state: BackgroundTasksState) -> None:
        if state.session_id:
            self.capture_session(state.session_id)
        before_model = self.reported_model
        if state.model:
            self.reported_model = state.model
        if (
            self.reported_model
            and self.reported_model != before_model
            and self.on_model_change is not None
        ):
            self.on_model_change()
        self.background_only = state.only_background and bool(state.reply and state.reply.strip())
        self.background_reply = state.reply if self.background_only else None
        was_waiting = self.background_wait.waiting
        if self.background_wait.update(state):
            self.background_wait_changed.set()
        if was_waiting != self.background_wait.waiting:
            self.progress.hold()

    def capture_session(self, session_id: str) -> None:
        if session_id == self.captured_session_id:
            return
        if self.on_session_id is None:
            self.session_id = self.captured_session_id = session_id
        else:
            self.on_session_id(session_id)

    def finish_steers(self) -> None:
        self.terminal_event.set()
        self.stdin_ready.set()
        for waiter in self.steer_waiters.values():
            if not waiter.done():
                waiter.set_result(None)
        self.unknown_steers.clear()

    def _observe_timeline(
        self, adapter: ProviderAdapter, event: dict[str, object], activity: ProviderActivity | None
    ) -> None:
        sink = self.timeline_sink
        if sink is None:
            return
        try:
            for update in adapter.timeline(event, activity):
                sink(update, self.private_secrets)
        except Exception:
            # Malformed optional observations cannot abort stdout capture or settlement.
            with suppress(Exception):
                sink(Update("gap", data={"reason": "observation_failed"}), ())

    def observe_event(
        self,
        line: bytes,
        adapter: ProviderAdapter,
        on_late_steer_ack: Callable[[dict[str, object]], None] | None = None,
        on_launch_ready: Callable[[], None] | None = None,
    ) -> None:
        event = parse_json_object(line.decode(errors="replace"))
        if event is None:
            return
        if on_launch_ready is not None and adapter.launch_ready_event(event):
            on_launch_ready()
        if event.get("type") == "agentnave_timeline_delta":
            self._observe_timeline(adapter, event, None)
            return
        if self.supports_steer and (ack := adapter.steer_ack_event(event)) is not None:
            if not self.terminal_event.is_set():
                if ack.reason or ack.provider_ref:
                    ack = replace(
                        ack,
                        reason=(
                            mask_secrets(mask_values(ack.reason, self.private_secrets))[:500]
                            if ack.reason
                            else None
                        ),
                        provider_ref=(
                            mask_secrets(mask_values(ack.provider_ref, self.private_secrets))[:200]
                            if ack.provider_ref
                            else None
                        ),
                    )
                if (waiter := self.steer_waiters.get(ack.steer_id)) is not None:
                    if not waiter.done():
                        waiter.set_result(ack)
                elif (entry := self.unknown_steers.pop(ack.steer_id, None)) is not None:
                    _apply_steer_ack(entry, ack)
                    if on_late_steer_ack is not None:
                        on_late_steer_ack(entry)
            return
        self.last_event_at = time.monotonic()
        # A session named at launch counts once the CLI has shown any event.
        if session_id := adapter.event_session_id(event) or self.session_id:
            self.capture_session(session_id)
        if adapter.terminal_event(event):
            self.finish_steers()
        # Once the final outcome is known, the task's end is reported once by its settlement;
        # a blocker in that outcome is not announced as a running blocker first.
        finished = self.terminal_event.is_set()
        before_model = self.reported_model
        seen_model = adapter.event_model(event)
        seen_effort = adapter.event_effort(event)
        if seen_model:
            if seen_model != self.reported_model and not seen_effort:
                self.reported_effort = None
            self.reported_model = seen_model
        if seen_effort:
            self.reported_effort = seen_effort
        if (
            self.reported_model
            and self.reported_model != before_model
            and self.on_model_change is not None
        ):
            self.on_model_change()
        if (bg_state := adapter.background_tasks_event(event)) is not None:
            self.observe_background_tasks(bg_state)
        if self.prompts.encode is not None:
            prompt = adapter.prompt_event(event)
            if prompt is not None:
                if self.private_secrets:
                    prompt.scrub_secrets(self.private_secrets)
                if self.prompts.receive(prompt):
                    if self.timeline_sink is not None:
                        with suppress(Exception):
                            self.timeline_sink(
                                Update("phase", state="waiting", data={"phase": "waiting_answer"}),
                                (),
                            )
                    self.retry_since = self.retry_at = None
                    self.attention_event.set()
        activity = adapter.activity(event)
        self._observe_timeline(adapter, event, activity)
        if adapter.is_progress(event, activity):
            self.progress.note(self.last_event_at)
        if activity is not None:
            code = activity.blocking_error
            if code is not None and code not in self.reported_errors:
                self.reported_errors.add(code)
                category = provider_health.classify(
                    InvocationStatus.BLOCKED, code, activity.message, self.reported_errors
                )
                if self.health_root is not None and category:
                    provider_health.record(
                        self.health_root,
                        self.request.provider,
                        category,
                        provider_health.model_option(self.request.provider_options),
                        adapter.quota_reset(line, b"", datetime.now(UTC)),
                        account=self.request.account,
                    )
                if not finished:
                    message = "CLI reported an execution blocker; inspect or cancel the invocation."
                    if category == "quota":
                        message += provider_health.quota_hint(
                            self.health_root,
                            self.request.provider if self.health_root else None,
                            self.request.account,
                            provider_health.model_option(self.request.provider_options),
                        )
                    self.raise_attention(InvocationError(code, message))
            if activity.kind == "message" and activity.public_output:
                self._note_output(activity)
            previous = self.last_activity
            self._note_tool(activity, previous)
            if activity.kind == "tool" and activity.tool_call_id is not None:
                if activity.tool_name is not None:
                    self.tool_names[activity.tool_call_id] = activity.tool_name
                else:
                    activity = replace(
                        activity, tool_name=self.tool_names.get(activity.tool_call_id)
                    )
            if (
                activity.message_delta
                and previous is not None
                and previous.kind == "message"
                and previous.event_type == activity.event_type
            ):
                activity = replace(
                    activity, message=((previous.message or "") + (activity.message or ""))[-512:]
                )
            if self.private_secrets and activity.message:
                activity = replace(
                    activity, message=mask_values(activity.message, self.private_secrets)
                )
            self.last_activity = activity
            self.last_activity_at = self.last_event_at
            self.update_doing(self.last_event_at)
            if activity.kind == "retry":
                self.retry_since = _retry_streak_start(
                    self.retry_since, self.retry_at, self.last_event_at
                )
                self.retry_at = self.last_event_at
            else:
                self.retry_since = None
                self.retry_at = None

    def _note_output(self, activity: ProviderActivity) -> None:
        raw = activity.public_output
        assert raw is not None
        text = mask_values(raw, self.private_secrets) if self.private_secrets else raw
        append = (
            activity.message_delta
            and self.output_event_type == activity.event_type
            and bool(self.last_activity and self.last_activity.kind == "message")
        )
        if append:
            combined_tail = self.output_tail + text
            if self.private_secrets:
                combined_tail = mask_values(combined_tail, self.private_secrets)
            self.output_tail = combined_tail[-1000:]
            if self.progress_heads:
                if self.private_secrets:
                    if len(self.raw_progress_head) < 512:
                        self.raw_progress_head = (self.raw_progress_head + raw)[:512]
                        self.progress_heads[-1] = mask_values(
                            self.raw_progress_head, self.private_secrets
                        )[:200]
                elif len(self.progress_heads[-1]) < 200:
                    self.progress_heads[-1] = (self.progress_heads[-1] + text)[:200]
        else:
            self.output_tail = text[-1000:]
            if (
                activity.message_delta
                or not self.progress_heads
                or self.progress_heads[-1] != text[:200]
            ):
                self.progress_heads.append(text[:200])
            self.raw_progress_head = raw[:512] if self.private_secrets else ""
        self.output_at = self.last_event_at
        self.output_event_type = activity.event_type

    def _note_tool(self, activity: ProviderActivity, previous: ProviderActivity | None) -> None:
        """Remember the name of each tool call once, however many events report it."""
        if activity.kind != "tool" or not activity.tool_name:
            return
        if activity.tool_call_id is not None:
            if activity.tool_call_id in self.tool_names:
                return
        elif (activity.state or "").lower() in _ENDED_TOOL_STATES or (
            # Without an id, repeated updates of one call arrive back to back.
            previous is not None
            and previous.kind == "tool"
            and previous.tool_call_id is None
            and previous.tool_name == activity.tool_name
            and (previous.state or "").lower() not in _ENDED_TOOL_STATES
        ):
            return
        self.recent_tools.append(activity.tool_name)

    def update_doing(self, now: float) -> None:
        if self.waiting_launch_gate:
            doing: str | None = "waiting for shared launch gate"
        else:
            doing = None if self.prompts.pending() else _doing(self.last_activity)
        if doing != self.doing:
            self.doing, self.doing_since = doing, now if doing is not None else None

    def take_update(self) -> InvocationUpdate | None:
        """Return the final result, else consume the oldest unread blocker, prompt, or worker ask."""
        if self.task is not None and self.task.done():
            return self.task.result()
        prompt = self.prompts.take()
        if prompt is not None:
            return prompt
        if self.pending_worker_asks:
            ask = self.pending_worker_asks.popleft()
            if not self.pending_worker_asks and not self.pending_attention:
                self.attention_event.clear()
            return ask
        if not self.pending_attention:
            self.attention_event.clear()
            return None
        attention = self.pending_attention.popleft()
        if not self.pending_attention and not self.pending_worker_asks:
            self.attention_event.clear()
        return attention


@dataclass(frozen=True, slots=True)
class _CapturedStream:
    data: bytes
    exceeded: bool
    # Bytes read past the end of a kept process's turn; the process broke its contract.
    trailing: bytes = b""


def _retry_streak_start(since: float | None, last: float | None, now: float) -> float:
    """When the current run of retries began.

    A run that already went quiet is over: a retry arriving after more than the quiet window
    starts a new one, so a second unrelated hiccup is not counted as the first one continuing.
    """
    if since is None or (last is not None and now - last > _RETRY_STALL_QUIET_SECONDS):
        return now
    return since


async def _stall_guard(record: _InvocationRecord, interval: float = 15.0) -> None:
    """Complete once the provider has been retrying without output for too long."""
    while True:
        await asyncio.sleep(interval)
        if record.prompts.pending():
            record.retry_since = record.retry_at = None
            continue
        since, last = record.retry_since, record.retry_at
        if since is None or last is None:
            continue
        now = time.monotonic()
        if now - since >= _RETRY_STALL_SECONDS and now - last <= _RETRY_STALL_QUIET_SECONDS:
            return


@dataclass(slots=True)
class _StreamDiagnostics:
    """Bounded evidence that survives cancellation of a pipe reader during cleanup."""

    tail: bytes = b""
    leading_partial: bool = False
    total_bytes: int = 0
    exceeded_reason: str | None = None

    def observe(self, chunk: bytes) -> None:
        self.total_bytes += len(chunk)
        combined = self.tail + chunk
        if len(combined) > _DIAGNOSTIC_TAIL_BYTES:
            self.leading_partial = combined[-_DIAGNOSTIC_TAIL_BYTES - 1] != ord("\n")
        self.tail = combined[-_DIAGNOSTIC_TAIL_BYTES:]

    def safe_tail(self) -> str:
        tail = self.tail
        if self.leading_partial:
            # Never expose a credential's continuation without its identifying prefix.
            _, _, tail = tail.partition(b"\n")
        text = tail.decode(errors="replace")
        secrets = [
            value
            for key, value in os.environ.items()
            if value and re.search(r"TOKEN|SECRET|PASSWORD|PASSWD|KEY|CREDENTIAL|AUTH", key, re.I)
        ]
        lines: list[str] = []
        for line in text.splitlines():
            if _SENSITIVE_DIAGNOSTIC.search(line) or any(value in line for value in secrets):
                lines.append("[REDACTED]")
            else:
                lines.append("".join(char for char in line if char.isprintable()))
        return "\n".join(lines) or "[no complete diagnostic line retained]"


async def _background_reminder_guard(
    record: _InvocationRecord,
    threshold_seconds: float,
    notify: Callable[[BackgroundTasksState], bool],
) -> None:
    """Emit background_tasks_pending whenever a waited task passes threshold_seconds unreminded.

    Each reminder marks every task then waited on, so one task is reminded at most once; the
    guard runs until the run stops (ADR-0114 §4).
    """
    while True:
        tracker = record.background_wait  # a later turn of a kept process starts a new one
        record.background_wait_changed.clear()
        remaining = tracker.remaining_seconds(threshold_seconds)
        if remaining is None:
            await record.background_wait_changed.wait()
            continue
        if remaining > 0:
            with suppress(TimeoutError):
                await asyncio.wait_for(record.background_wait_changed.wait(), timeout=remaining)
            continue
        if (state := tracker.due()) is not None:
            notify(state)
            tracker.claim(state.task_ids)  # never spin when the run no longer takes reminders


@dataclass
class _RunIO:
    stdout_task: asyncio.Task[_CapturedStream]
    # None for a keep-alive run, whose stderr is drained by its process for its whole life.
    stderr_task: asyncio.Task[_CapturedStream] | None
    stdin_task: asyncio.Task[None]
    completion_task: asyncio.Task[ProviderCompletion]
    cancel_task: asyncio.Task[bool]
    exceeded_task: asyncio.Task[bool]
    stall_task: asyncio.Task[None]
    terminal_task: asyncio.Task[None]
    bg_reminder_task: asyncio.Task[None]
    progress_task: asyncio.Task[None]
    output_exceeded: asyncio.Event
    stdout_diagnostics: _StreamDiagnostics
    stderr_diagnostics: _StreamDiagnostics
    kept: KeptProcess | None = None

    @property
    def tasks(self) -> tuple[asyncio.Task[object], ...]:
        """The tasks this run ends; a keep-alive process's exit watch outlives the run."""
        tasks: list[asyncio.Task[object] | None] = [
            self.stdout_task,
            self.stderr_task,
            self.stdin_task,
            None if self.kept is not None else self.completion_task,
            self.cancel_task,
            self.exceeded_task,
            self.stall_task,
            self.terminal_task,
            self.bg_reminder_task,
            self.progress_task,
        ]
        return tuple(task for task in tasks if task is not None)


@dataclass(slots=True)
class _Launched:
    """The process a run got, the command it actually runs, and the scratch dir it owns."""

    supervised: SupervisedProcess
    kept: KeptProcess | None
    prepared: PreparedCommand
    scratch: str | None = None
    launch_gate: LaunchGateLease | None = None


async def _shield_cleanup(coro: Coroutine[Any, Any, None]) -> None:
    """Finish stopping a supervised process tree even across repeated task cancellations."""
    cleanup = asyncio.create_task(coro)
    cancelled = False
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            cancelled = True
    cleanup.result()
    if cancelled:
        raise asyncio.CancelledError


async def _terminal_grace(event: asyncio.Event) -> None:
    await event.wait()
    await asyncio.sleep(_TERMINAL_GRACE_SECONDS)


async def _turn_end(event: asyncio.Event, stdout_task: asyncio.Task[_CapturedStream]) -> None:
    """A keep-alive turn ends once its terminal event is read: the reader stops right there."""
    await event.wait()
    await asyncio.wait({stdout_task})


def _retain_line(line: bytes) -> bytes:
    return line + b"\n"


def _drain_turn_stderr(
    kept: KeptProcess, diagnostics: _StreamDiagnostics, exceeded: asyncio.Event
) -> None:
    """Retain what a kept process writes to stderr during this turn, with the usual limit."""

    def over_limit() -> None:
        diagnostics.exceeded_reason = "capture_limit"
        exceeded.set()

    kept.stderr.begin(_MAX_STDERR_BYTES, diagnostics.observe, over_limit)


def _start_run_io(
    record: _InvocationRecord,
    adapter: ProviderAdapter,
    prepared: PreparedCommand,
    supervised: SupervisedProcess,
    bg_reminder_task: asyncio.Task[None],
    progress_task: asyncio.Task[None],
    on_late_steer_ack: Callable[[dict[str, object]], None],
    kept: KeptProcess | None = None,
    on_launch_ready: Callable[[], None] | None = None,
) -> _RunIO:
    """Start one run's readers, stdin writer and guards. A kept process runs one turn: its
    stdout is read up to the turn's terminal event and its stdin stays open (ADR-0120)."""
    process = supervised.process
    assert process.stdout is not None and process.stderr is not None and process.stdin is not None
    output_exceeded = asyncio.Event()
    stdout_diagnostics = _StreamDiagnostics()
    stderr_diagnostics = _StreamDiagnostics()
    stdout_task = asyncio.create_task(
        _read_limited(
            process.stdout,
            _MAX_STDOUT_BYTES,
            output_exceeded,
            lambda line: record.observe_event(
                line, adapter, on_late_steer_ack, on_launch_ready=on_launch_ready
            ),
            prepared.capture_line or (_retain_line if kept is not None else None),
            prepared.skip_oversized_line,
            event_limit=_MAX_EVENT_BYTES,
            diagnostics=stdout_diagnostics,
            until=record.terminal_event if kept is not None else None,
        )
    )
    stderr_task = None
    if kept is not None:
        _drain_turn_stderr(kept, stderr_diagnostics, output_exceeded)
    else:
        stderr_task = asyncio.create_task(
            _read_limited(
                process.stderr,
                _MAX_STDERR_BYTES,
                output_exceeded,
                diagnostics=stderr_diagnostics,
            )
        )
    stdin_task = asyncio.create_task(
        _write_stdin(
            process.stdin,
            prepared.stdin,
            record.stdin_lock,
            keep_open=prepared.keep_stdin_open or kept is not None,
            on_done=record.stdin_ready.set,
        )
    )
    completion_task = supervised.completion
    cancel_task = asyncio.create_task(record.cancel_event.wait())
    exceeded_task = asyncio.create_task(output_exceeded.wait())
    stall_task = asyncio.create_task(_stall_guard(record))
    return _RunIO(
        stdout_task=stdout_task,
        stderr_task=stderr_task,
        stdin_task=stdin_task,
        completion_task=completion_task,
        cancel_task=cancel_task,
        exceeded_task=exceeded_task,
        stall_task=stall_task,
        terminal_task=asyncio.create_task(
            _terminal_grace(record.terminal_event)
            if kept is None
            else _turn_end(record.terminal_event, stdout_task)
        ),
        bg_reminder_task=bg_reminder_task,
        progress_task=progress_task,
        output_exceeded=output_exceeded,
        stdout_diagnostics=stdout_diagnostics,
        stderr_diagnostics=stderr_diagnostics,
        kept=kept,
    )


def _run_outcome(
    record: _InvocationRecord,
    io: _RunIO,
    done: Container[asyncio.Task[object]],
) -> tuple[InvocationStatus | None, InvocationError | None, int | None]:
    provider_returncode: int | None = None
    # A guard that fires in the same tick as a real signal must not mask it: the guard
    # only ends a run that would otherwise keep going. Cancellation and a provider that
    # already exited are outcomes, so they are settled before the stall error.
    if io.exceeded_task in done and io.output_exceeded.is_set():
        terminal = InvocationStatus.FAILED
        error = _OUTPUT_LIMIT_ERROR
    elif io.cancel_task in done and record.cancel_event.is_set():
        terminal = InvocationStatus.CANCELLED
        error = record.cancel_error or _CANCELLED_ERROR
    elif io.completion_task in done:
        completion = io.completion_task.result()
        if completion.kind == "exit" and completion.returncode is not None:
            provider_returncode = completion.returncode
            terminal = None
            error = None
        else:
            terminal = InvocationStatus.FAILED
            error = InvocationError(
                ("launch_error" if completion.kind == "launch_error" else "supervision_lost"),
                completion.message or "provider supervisor failed",
            )
    elif io.terminal_task in done and io.stall_task not in done:
        terminal = error = None
        provider_returncode = 0
    else:
        # The stall guard is the only trigger left, and the provider had not exited:
        # stop it as the retry policy did before the guard existed.
        terminal = InvocationStatus.FAILED
        error = _RETRY_STALL_ERROR
    return terminal, error, provider_returncode


def _output_limit_error(
    stdout: _CapturedStream,
    stderr: _CapturedStream,
    stdout_diagnostics: _StreamDiagnostics,
    stderr_diagnostics: _StreamDiagnostics,
) -> InvocationError:
    details: list[str] = []
    for name, captured, diagnostic, limit in (
        ("stdout", stdout, stdout_diagnostics, _MAX_STDOUT_BYTES),
        ("stderr", stderr, stderr_diagnostics, _MAX_STDERR_BYTES),
    ):
        if not captured.exceeded and diagnostic.exceeded_reason is None:
            continue
        reason = diagnostic.exceeded_reason or "capture_limit"
        if reason == "event_limit":
            limit = _MAX_EVENT_BYTES
        details.append(
            f"stream={name} reason={reason} limit_bytes={limit} "
            f"observed_raw_bytes={diagnostic.total_bytes}\n"
            f"tail (credential lines redacted):\n{diagnostic.safe_tail()}"
        )
    return replace(_OUTPUT_LIMIT_ERROR, details="\n\n".join(details)[:_MAX_ERROR_DETAILS])


SUBAGENT_INSTRUCTIONS = (
    "Stay within the task and existing permissions. No delegation, meetings, handoff or "
    "AgentNave MCP. Stop and report only when the parent must decide or grant permission, "
    "or before a hard-to-undo action that was not authorized."
)
SUB_BOSS_INSTRUCTIONS = (
    "Own team delivery under the supervisor's brief, settings and permissions. Implement if allowed "
    "or delegate only via this turn's controlled channel, then end the turn to await updates. "
    "Check your work, return results (for changes, add the candidate SHA and 'pending confirmation, "
    "unreviewed') and end the turn. Use fresh read-only review slots only after the supervisor "
    "confirms the candidate and requests review. Fix issues, recheck and deliver the review record "
    "(agn-manager/references/collab.md). "
    "Escalate disputes, blockers and permission needs via ask. No main MCP, native subagents, meetings or handoff."
)
SUB_BOSS_INSTRUCTIONS_ZH = (
    "按主管简报和权限负责整组交付。按编排设置自行实现或仅经本轮受控通道派发，派后结束本轮等唤醒。"
    "自查后交回成果（有改动时附候选提交号并注明「待确认，未评审」），结束本轮。主管确认候选并要求评审后，"
    "才派只读评审槽位新会话，负责整改、复核并交付评审记录（见 agn-manager/references/collab.md）。"
    "重大分歧、阻塞或需授权时用 ask 上报。"
    "禁用主 MCP 和宿主原生子代理，不开会、不交接。"
)
QUESTIONS_ALLOWED_INSTRUCTIONS = "Native questions available."
NO_QUESTIONS_INSTRUCTIONS = "No native question tools."
HANDED_OUT_INSTRUCTIONS = "Don't write to user shared memory."


def _dispatch_note(
    request: InvocationRequest, *, can_ask: bool, previous: DispatchState | None
) -> str:
    zh = chinese_task(request.prompt)
    parts: list[str] = []
    sub_boss = request.swarm_role == "sub_boss"
    full = (
        previous is None
        or previous.role != request.dispatch_role
        or previous.swarm_role != request.swarm_role
    )
    if full:
        if sub_boss:
            parts.append(SUB_BOSS_INSTRUCTIONS_ZH if zh else SUB_BOSS_INSTRUCTIONS)
        else:
            parts.append(
                "仅在任务与现有权限内执行，不再派发、开会、交接或调用 AgentNave MCP。需上级决策、额外授权或拟做未获授权且难撤回的操作时，停下报告。"
                if zh
                else SUBAGENT_INSTRUCTIONS
            )
        if not request.user_direct:
            parts.append("不写用户共享记忆。" if zh else HANDED_OUT_INSTRUCTIONS)
    if not request.meeting and not request.user_direct:
        if full:
            parts.append(
                "先写结论，再写依据。" if zh else "Lead with the conclusion, then give evidence."
            )
        if not request.read_only and (full or (previous and previous.read_only)):
            parts.append(
                "完成时写明提交号、测试结果和没验证的部分。"
                if zh
                else "Report the commit hash, test results and what remains unverified."
            )
    if full or previous is None or can_ask != previous.can_ask:
        if zh:
            parts.append("可用原生提问。" if can_ask else "不可用原生提问工具。")
        else:
            parts.append(QUESTIONS_ALLOWED_INSTRUCTIONS if can_ask else NO_QUESTIONS_INSTRUCTIONS)
    if request.read_only:
        if not full and previous and previous.read_only:
            parts.append(
                "本轮仍只读，不改文件、不外发。"
                if zh
                else "Still read-only. No edits or external messages."
            )
        else:
            parts.append("本轮" + READ_ONLY_ZH if zh else READ_ONLY_INSTRUCTIONS)
    elif previous and previous.read_only:
        parts.append(
            "本轮解除任务只读限制，仅在已授权范围内修改。"
            if zh
            else "This turn replaces the read-only brief. Edit only within authorized scope."
        )
    if previous and previous.channel and not request.worker_channel:
        parts.append(
            "本轮受控通道已关闭，勿复用旧命令。"
            if zh
            else "Worker channel closed. Do not reuse earlier commands."
        )
    return ("" if zh else " ").join(parts)


BOT_CONTEXT_UPDATED = (
    "The materials below have been updated and replace the earlier version in full."
)
_MAX_DELIVERED_BOT_CONTEXTS = 256


def _carried_context(request: InvocationRequest) -> str | None:
    """The bot materials a run carries, sent once per resumed session. The user's shared memory
    is never carried: it sits in the account's global rules (ADR-0152)."""
    return (request.bot_context or "").strip() or None


def _bot_context_digest(context: str | None) -> str | None:
    text = (context or "").strip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else None


class InvocationManager:
    """Own active child processes only for this Python process lifetime."""

    spawn_interval: tuple[float, float] = (1.0, 3.0)
    background_wait_reminder_seconds: float = BACKGROUND_WAIT_REMINDER_SECONDS
    progress_stall_seconds: float = PROGRESS_STALL_SECONDS
    keep_seconds: float = KEEP_SECONDS
    max_kept: int = MAX_KEPT
    max_memory_bytes: int = MAX_MEMORY_BYTES

    def __init__(self) -> None:
        self._records: dict[str, _InvocationRecord] = {}
        # Processes kept between turns; they are not runs, so no running limit counts them.
        self._pool = WarmPool(self.keep_seconds, self.max_kept, self.max_memory_bytes)
        self._seq = 0
        self._closed = False
        self._closing = False
        self.on_forget: Callable[[str], None] | None = None
        self.on_prompt_change: Callable[[str], None] | None = None
        self.on_model_change: Callable[[str], None] | None = None
        self.on_late_steer_ack: Callable[[str, dict[str, object]], None] | None = None
        self.on_inbox_change: Callable[[], None] | None = None
        # Told when a process is about to be kept between turns and when a kept one ends, so
        # its worker channel slot lives exactly as long (ADR-0146).
        self.on_warm_admit: Callable[[KeptProcess], None] | None = None
        self.on_warm_end: Callable[[KeptProcess], None] | None = None
        self.on_turn_channel_activate: Callable[[str], None] | None = None
        self.on_turn_channel_pause: Callable[[str], None] | None = None
        # Lock directory shared by every server on one data root; None claims in-process only.
        self.session_locks: Path | None = None
        self.health_root: Path | None = None
        self._spawn_locks: dict[str, asyncio.Lock] = {}
        self._last_spawn: dict[str, float] = {}
        # Bot context digest or ordinary turn access each (provider, account home, session) last received in a
        # succeeded turn, so a resume leaves out an unchanged copy. A volatile optimisation
        # cache, deliberately outside restart_safe: after a restart the next turn simply
        # resends the context once.
        self._delivered_bot_context: OrderedDict[tuple[str, str, str], str | DispatchState] = (
            OrderedDict()
        )

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def prepare(self, request: InvocationRequest) -> PreparedCommand:
        """Apply the shared task instructions before provider-specific encoding."""
        adapter = get_adapter(request.provider)
        # Resolve the named account once so the dedup cache and child env always agree on the
        # exact directory even if accounts.json is rewritten mid-prepare.
        account_env = accounts.env_for(adapter, request.account)
        if account_env and adapter.account_env and adapter.account_env in account_env:
            scope = accounts.normal_dir(account_env[adapter.account_env])
        else:
            scope = self._bot_context_account_scope(adapter, request.account)
        session = (request.session_id or "").strip()
        delivered = (
            self._delivered_bot_context.get((adapter.name, scope, session)) if session else None
        )
        carried = _carried_context(request)
        digest = _bot_context_digest(carried)
        can_ask = adapter.can_answer_questions(request)
        state = (
            None
            if carried or request.user_direct
            else DispatchState(
                request.dispatch_role,
                request.read_only,
                can_ask,
                bool(request.worker_channel),
                request.swarm_role,
            )
        )
        previous = delivered if state and isinstance(delivered, DispatchState) else None
        parts = [
            _dispatch_note(request, can_ask=can_ask, previous=previous),
            request.extra_instructions,
            adapter.extra_task_instructions(request),
            request.worker_channel,
        ]
        zh = chinese_task(request.prompt)
        bot_context_sent = bool(carried and delivered != digest)
        if bot_context_sent:
            if isinstance(delivered, str):
                parts.append(
                    "以下材料已更新，整体替换之前的版本。"
                    if zh
                    else "The materials below have been updated and replace the earlier version in full."
                )
            parts.append(carried)
        parts.append(request.context_data)
        note = "\n".join(filter(None, parts))
        if note:
            if zh:
                role = (
                    "用户直聊"
                    if request.user_direct
                    else "组长"
                    if request.swarm_role == "sub_boss"
                    else "员工"
                )
            else:
                role = (
                    "Direct chat"
                    if request.user_direct
                    else "Team lead"
                    if request.swarm_role == "sub_boss"
                    else "Worker"
                )
            note = f"{TASK_SEPARATOR}{role}\n{note}"
        prepared = replace(
            adapter.prepare(replace(request, prompt=request.prompt + note)),
            bot_context_sent=bot_context_sent,
            bot_context_account=scope,
            dispatch_state=state,
        )
        # A named account's directory goes to the child alone, through the whole command chain
        # (the interactive runtime and its permission-mode fallback run inside it); this
        # process's own environment is never touched.
        if account_env:
            unset = accounts.isolated_home_unset(account_env)
            unkept = prepared.unkept
            if unkept is not None:
                unkept = replace(
                    unkept,
                    extra_env={**unkept.extra_env, **account_env},
                    unset_env=(*unkept.unset_env, *unset),
                )
            return replace(
                prepared,
                extra_env={**prepared.extra_env, **account_env},
                unset_env=(*prepared.unset_env, *unset),
                unkept=unkept,
            )
        return prepared

    @staticmethod
    def _bot_context_account_scope(adapter: ProviderAdapter, account: str | None) -> str:
        """Resolved account home (or account id fallback) for scoping native session ids."""
        try:
            home = accounts.home_of(adapter, account)
        except (ValueError, OSError):
            home = None
        return home or account or ""

    def _remember_bot_context(
        self,
        request: InvocationRequest,
        result: InvocationResult,
        *,
        bot_context_sent: bool,
        account_scope: str | None = None,
        dispatch_state: DispatchState | None = None,
    ) -> None:
        """Only shorten a successful turn's own session. A replacement session may
        lack earlier instructions or bot materials omitted on resume."""
        session = (result.session_id or "").strip()
        requested = (request.session_id or "").strip()
        scope = (
            account_scope
            if account_scope is not None
            else self._bot_context_account_scope(get_adapter(request.provider), request.account)
        )
        cache = self._delivered_bot_context
        if requested and (session != requested or result.status is not InvocationStatus.SUCCEEDED):
            cache.pop((request.provider, scope, requested), None)
        if not session:
            return
        key = (request.provider, scope, session)
        if result.status is not InvocationStatus.SUCCEEDED:
            cache.pop(key, None)
            return
        delivered = dispatch_state or _bot_context_digest(_carried_context(request))
        if dispatch_state:
            # A first turn starts a new session. A resume must keep the same one.
            reliable = not requested or session == requested
        else:
            reliable = bot_context_sent or session == requested
        if delivered is None or not reliable:
            cache.pop(key, None)
            return
        cache[key] = delivered
        cache.move_to_end(key)
        while len(cache) > _MAX_DELIVERED_BOT_CONTEXTS:
            cache.popitem(last=False)

    def start(
        self,
        request: InvocationRequest,
        *,
        prepared: PreparedCommand | None = None,
        claim: IO[bytes] | None = None,
        on_settled: Callable[[str, InvocationStatus], None] | None = None,
        isolated: bool = False,
        reserved_id: str | None = None,
        extra_env: dict[str, str] | None = None,
        on_turn_complete: TurnCompleteCallback | None = None,
        keep_warm: bool = True,
        on_session_id: Callable[[str, str | None], None] | None = None,
    ) -> str:
        """Start one run; it owns claim (a reserve() result, taken here when omitted) from this
        call on and releases it once its process tree has ended. An isolated run (in an
        isolated dir) or one started with keep_warm=False never keeps its process (ADR-0120,
        ADR-0146). on_session_id is told, on the event loop, whenever the run's native session
        becomes known or changes, and what to go back to if that session proves foreign."""
        if claim is None:
            claim = self.reserve(request)
        try:
            adapter = get_adapter(request.provider)
            prepared = prepared if prepared is not None else self.prepare(request)
            request = replace(request, launch_probe=None)
            prepared = _apply_extra_env(prepared, extra_env)
            supports_steer = adapter.supports_steer(request)
            if supports_steer:
                prepared = _keep_steer_stdin_open(prepared)
            invocation_id = reserved_id or str(uuid.uuid4())
            private_secrets = _extract_private_secrets(prepared.extra_env)
            record = _InvocationRecord(
                request,
                health_root=self.health_root,
                start_seq=self._next_seq(),
                session_id=request.session_id or prepared.session_id,
                captured_session_id=request.session_id,
                on_inbox_change=self.on_inbox_change,
                on_model_change=lambda: self._model_changed(invocation_id),
                isolated=isolated,
                keep_warm=keep_warm,
                supports_steer=supports_steer,
                private_secrets=private_secrets,
            )
            record.on_session_id = lambda session_id: self._capture_session(
                invocation_id, record, session_id, on_session_id
            )
            if prepared.keep_stdin_open:
                record.prompts.encode = adapter.encode_prompt_answer
                record.prompts.changed = lambda: self._prompts_changed(invocation_id)
            self._records[invocation_id] = record
            record.task = asyncio.create_task(
                self._execute(
                    record,
                    adapter,
                    prepared,
                    invocation_id,
                    on_settled,
                    initial_claim=claim,
                    on_turn_complete=on_turn_complete,
                    on_session_id=on_session_id,
                )
            )
        except BaseException:
            if claim is not None:
                release_and_remove(claim, Path(claim.name))
            raise
        record.task.add_done_callback(lambda _: self._schedule_cleanup(invocation_id))
        if self.on_inbox_change is not None:
            record.task.add_done_callback(lambda _: self.on_inbox_change and self.on_inbox_change())
        return invocation_id

    def observe_timeline(
        self, invocation_id: str, sink: Callable[[Update, tuple[str, ...]], None]
    ) -> None:
        self._record(invocation_id).timeline_sink = sink

    def on_run_end(self, invocation_id: str, callback: Callable[[], None]) -> None:
        """Call back on the event loop once this run's task ends, however it ends."""
        task = self._record(invocation_id).task
        assert task is not None
        task.add_done_callback(lambda _: callback())

    def reserve(
        self, request: InvocationRequest, *, ignore_invocation_id: str | None = None
    ) -> IO[bytes] | None:
        """Claim the request's native session for one run, across every server sharing the
        lock directory; release_and_remove removes it once the run ends."""
        self.check_start(request, ignore_invocation_id=ignore_invocation_id)
        if request.session_id is None or self.session_locks is None:
            return None
        identity = json.dumps([request.provider, request.session_id]).encode()
        self.session_locks.mkdir(parents=True, mode=0o700, exist_ok=True)
        return lock_file(
            self.session_locks / (hashlib.sha256(identity).hexdigest() + ".lock"),
            "This native session already has an active invocation in another AgentNave "
            "server; wait for it or cancel it there",
        )

    def active_ids(self) -> set[str]:
        """CLI runs of this server still in progress: private tasks and seats alike."""
        return {
            invocation_id
            for invocation_id, record in self._records.items()
            if record.task is not None and not record.task.done()
        }

    def restart_safe(self) -> bool:
        return not any(record.steer_lock.locked() for record in self._records.values())

    def running_cli_ids(self) -> set[str]:
        """Active invocations currently occupying a CLI slot (excludes parents sleeping on children)."""
        return {
            invocation_id
            for invocation_id, record in self._records.items()
            if record.task is not None and not record.task.done() and not record.awaiting_delegates
        }

    def set_awaiting_delegates(
        self, invocation_id: str, awaiting: bool, *, doing: str | None = None
    ) -> None:
        record = self._records.get(invocation_id)
        if record is None:
            return
        record.awaiting_delegates = awaiting
        if awaiting:
            record.doing = doing
            record.doing_since = time.monotonic() if doing else None
            record.progress.hold()
        if self.on_inbox_change is not None:
            self.on_inbox_change()

    def mark_result_read(self, invocation_id: str) -> None:
        """Mark an ended run's result as received by its caller (a parent bot, ADR-0144 §8)."""
        record = self._records.get(invocation_id)
        if record is not None and record.task is not None and record.task.done():
            record.result_read = True

    def turn_duration_ms(self, invocation_id: str) -> int | None:
        """Length of the last ended later turn of a run; None for a run's first turn."""
        record = self._records.get(invocation_id)
        return record.turn_ms if record is not None else None

    def warm_channel_auth(self, provider: str, session_id: str | None) -> str | None:
        """The worker channel token of the process kept for this session, if one is kept."""
        if not session_id:
            return None
        return self._pool.peek_env(provider, session_id, ENV_AUTH)

    def cancel_event_of(self, invocation_id: str) -> asyncio.Event | None:
        record = self._records.get(invocation_id)
        return record.cancel_event if record is not None else None

    @property
    def closing(self) -> bool:
        """The service is shutting down: nothing new should start."""
        return self._closing

    def captured_session_id(self, invocation_id: str) -> str | None:
        """The native session this run is known by, as last given to on_session_id."""
        record = self._records.get(invocation_id)
        return record.captured_session_id if record is not None else None

    def cancel_error_of(self, invocation_id: str) -> InvocationError:
        """Why this run is being stopped: its host closed, or someone cancelled it."""
        record = self._records.get(invocation_id)
        return (record.cancel_error if record is not None else None) or _CANCELLED_ERROR

    def check_start(
        self, request: InvocationRequest, *, ignore_invocation_id: str | None = None
    ) -> None:
        if self._closed:
            raise RuntimeError("invocation manager is closed")
        if request.session_id is not None and any(
            inv_id != ignore_invocation_id
            and record.request.provider == request.provider
            and (
                record.request.session_id == request.session_id
                or record.session_id == request.session_id
            )
            and record.task is not None
            and not record.task.done()
            for inv_id, record in self._records.items()
        ):
            raise ValueError(
                "This native session already has an active invocation; wait or cancel it"
            )

    def _schedule_cleanup(self, invocation_id: str) -> None:
        record = self._records.get(invocation_id)
        if self._closed or record is None:
            return
        record.cleanup_handle = asyncio.get_running_loop().call_later(
            _FINISHED_RETENTION_SECONDS, self.forget_finished, {invocation_id}
        )

    async def wait(
        self, invocation_id: str, timeout_seconds: float | None = None
    ) -> InvocationResult | None:
        record = self._record(invocation_id)
        if record.task is None:
            raise RuntimeError("invocation task was not initialized")
        try:
            async with asyncio.timeout(timeout_seconds):
                return await asyncio.shield(record.task)
        except TimeoutError:
            return None

    async def wait_for_update(
        self, invocation_id: str, timeout_seconds: float
    ) -> InvocationUpdate | None:
        updates = await self.wait_for_any((invocation_id,), timeout_seconds)
        return updates.get(invocation_id)

    async def wait_for_any(
        self, invocation_ids: Sequence[str], timeout_seconds: float
    ) -> dict[str, InvocationUpdate]:
        """Return every listed invocation that has finished or has an unread blocker.

        Each scan runs without awaiting, so only blockers placed in the result are consumed.
        An empty result means the wait elapsed.
        """
        if not invocation_ids:
            raise ValueError("invocation_ids must not be empty")
        if len(set(invocation_ids)) != len(invocation_ids):
            raise ValueError("invocation_ids must not repeat")
        records = {invocation_id: self._record(invocation_id) for invocation_id in invocation_ids}
        tasks: list[asyncio.Task[InvocationResult]] = []
        for record in records.values():
            if record.task is None:
                raise RuntimeError("invocation task was not initialized")
            tasks.append(record.task)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds
        while True:
            updates: dict[str, InvocationUpdate] = {}
            for invocation_id, record in records.items():
                update = record.take_update()
                if update is not None:
                    updates[invocation_id] = update
                    record.result_read |= isinstance(update, InvocationResult)
            remaining = deadline - loop.time()
            if updates or remaining <= 0:
                return updates
            waiters = [
                asyncio.create_task(record.attention_event.wait()) for record in records.values()
            ]
            try:
                done, _ = await asyncio.wait(
                    (*tasks, *waiters), timeout=remaining, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                for waiter in waiters:
                    waiter.cancel()
                await asyncio.gather(*waiters, return_exceptions=True)
            # An expired window returns snapshots: a blocker landing now stays unread.
            if not done or loop.time() >= deadline:
                return {}

    def list_invocations(self) -> list[InvocationListing]:
        listings: list[InvocationListing] = []
        for invocation_id, record in self._records.items():
            result = (
                record.task.result() if record.task is not None and record.task.done() else None
            )
            listings.append(
                InvocationListing(
                    invocation_id,
                    record.request.provider,
                    record.request.cwd,
                    _duration_ms(record.started_at) if result is None else result.duration_ms,
                    record.last_event_at is not None,
                    phase=record.phase if result is None else None,
                    status=None if result is None else result.status,
                    session_id=None if result is None else result.session_id,
                    result_read=record.result_read,
                    error=None if result is None else result.error,
                    read_only=record.request.read_only,
                )
            )
        return listings

    def snapshot(self, invocation_id: str) -> InvocationSnapshot:
        record = self._record(invocation_id)
        now = time.monotonic()
        last_event_age_ms = (
            None
            if record.last_event_at is None
            else max(0, round((now - record.last_event_at) * 1000))
        )
        return InvocationSnapshot(
            record.phase,
            round((now - record.started_at) * 1000),
            last_event_age_ms,
            record.last_activity,
            None
            if record.last_activity_at is None
            else max(0, round((now - record.last_activity_at) * 1000)),
        )

    def unread_blockers(self, invocation_id: str) -> list[str]:
        """Codes of blockers no wait has returned yet, oldest first; reading them consumes none."""
        return [attention.code for attention in self._record(invocation_id).pending_attention]

    def progress_stalled(self, invocation_id: str) -> bool:
        """Whether the current silence of a live run was already reported (ADR-0116)."""
        record = self._record(invocation_id)
        return record.progress.reminded and record.accepts_reminders()

    def notify_background_tasks_pending(
        self,
        invocation_id: str,
        *,
        task_ids: Sequence[str] = (),
        count: int | None = None,
    ) -> bool:
        """Queue a background_tasks_pending execution_blocked alert (ADR-0114 §4).

        At most once per background task id in a turn. Never feeds account health
        classification or cooldown, never includes reply body, and leaves the invocation
        running so a terminal outcome delivers directly if it arrives first.
        """
        record = self._records.get(invocation_id)
        if record is None or not record.accepts_reminders():
            return False
        if not record.background_wait.claim(task_ids):
            return False
        record.raise_attention(
            background_tasks_pending_error(
                task_ids, count=count, threshold_seconds=self.background_wait_reminder_seconds
            )
        )
        return True

    def background_status(self, invocation_id: str) -> BackgroundStatus | None:
        """What a running invocation waits on in the background, or None when it waits on none.

        The reply preview is present only when the main turn is idle with a reply written;
        it is masked and bounded, while cancel still settles with the full reply.
        """
        record = self._records.get(invocation_id)
        if record is None or not record.background_wait.waiting or not record.accepts_reminders():
            return None
        since = record.background_wait.waiting_since()
        reply = record.background_reply if record.background_only else None
        return BackgroundStatus(
            only_background=record.background_only,
            task_ids=record.background_wait.task_ids,
            waiting_ms=None if since is None else max(0, round((time.monotonic() - since) * 1000)),
            reply_preview=(
                reply_preview(mask_secrets(mask_values(reply, record.private_secrets)))
                if reply
                else None
            ),
        )

    def notify_progress_stalled(self, invocation_id: str, quiet_seconds: float) -> bool:
        """Queue the one-shot progress_stalled execution_blocked alert (ADR-0116).

        Like the background reminder it never feeds account health or cooldown, is never
        recorded in reported_errors, and leaves the invocation running.
        """
        record = self._records.get(invocation_id)
        if record is None or not record.accepts_reminders():
            return False
        record.update_doing(time.monotonic())
        last_tool = record.recent_tools[-1] if record.recent_tools else None
        record.raise_attention(progress_stalled_error(quiet_seconds, record.doing, last_tool))
        return True

    def progress(self, invocation_id: str) -> tuple[str | None, str | None]:
        """What the CLI is doing now and when its reply last grew, as labels that change only
        with the work itself: thinking, tool:<name>, writing or retrying, and a wall time."""
        record = self._record(invocation_id)
        record.update_doing(time.monotonic())
        output_at: str | None = None
        if record.output_at is not None:
            wall = record.started_wall_at + timedelta(seconds=record.output_at - record.started_at)
            output_at = wall.replace(microsecond=0).isoformat()
        return record.doing, output_at

    def recent_tools(self, invocation_id: str) -> list[str]:
        return list(self._record(invocation_id).recent_tools)

    def progress_since(self, invocation_id: str) -> str | None:
        record = self._record(invocation_id)
        if record.doing_since is None:
            return None
        wall = record.started_wall_at + timedelta(seconds=record.doing_since - record.started_at)
        return wall.isoformat()

    def recent_output(self, invocation_id: str) -> tuple[str, int | None]:
        record = self._record(invocation_id)
        age = (
            None
            if record.output_at is None
            else max(0, round((time.monotonic() - record.output_at) * 1000))
        )
        tail = (
            mask_values(record.output_tail, record.private_secrets)
            if record.private_secrets
            else record.output_tail
        )
        return tail, age

    def public_progress(self, invocation_id: str) -> tuple[list[str], int | None]:
        record = self._record(invocation_id)
        _, age = self.recent_output(invocation_id)
        heads = [
            opening(
                mask_values(head, record.private_secrets) if record.private_secrets else head,
                200,
            )
            for head in record.progress_heads
        ]
        return heads, age

    def reported_model(self, invocation_id: str) -> str | None:
        record = self._records.get(invocation_id)
        return record.reported_model if record is not None else None

    def reported_effort(self, invocation_id: str) -> str | None:
        record = self._records.get(invocation_id)
        return record.reported_effort if record is not None else None

    def _model_changed(self, invocation_id: str) -> None:
        if self.on_model_change is not None:
            self.on_model_change(invocation_id)

    def _prompts_changed(self, invocation_id: str) -> None:
        if self.on_inbox_change is not None:
            self.on_inbox_change()
        record = self._record(invocation_id)
        # A prompt opening, closing or being answered pauses the silence clock; the guard only
        # polls, so a pause shorter than its interval must restart the clock here.
        record.progress.hold()
        record.update_doing(time.monotonic())
        if self.on_prompt_change is not None:
            self.on_prompt_change(invocation_id)

    def pending_prompts(self, invocation_id: str) -> list[NativePrompt]:
        return self._record(invocation_id).prompts.pending()

    def prompt_history(self, invocation_id: str) -> list[dict[str, object]]:
        return [
            {"invocation_id": invocation_id, **prompt.history()}
            for prompt in self._record(invocation_id).prompts.prompts.values()
        ]

    async def answer_prompt(
        self,
        invocation_id: str,
        prompt_id: str,
        decision: str | None = None,
        reason: str | None = None,
        answers: dict[str, str] | None = None,
    ) -> NativePrompt:
        record = self._record(invocation_id)
        async with record.stdin_lock:
            if (
                record.task is None
                or record.task.done()
                or record.phase == InvocationPhase.STOPPING
            ):
                raise ValueError("invocation has ended or is stopping; its prompts are closed")
            return await record.prompts.answer(prompt_id, decision, reason, answers)

    def notify_worker_ask(self, invocation_id: str, notice: WorkerAskNotice) -> None:
        record = self._records.get(invocation_id)
        if record is None or record.task is None or record.task.done():
            return
        record.raise_worker_ask(notice)

    def has_unread_worker_asks(self, invocation_id: str) -> bool:
        record = self._records.get(invocation_id)
        return bool(record and record.pending_worker_asks)

    def unread_worker_ask_ids(self, invocation_id: str) -> list[str]:
        """Ids of controlled worker asks no wait has returned yet, oldest first."""
        record = self._records.get(invocation_id)
        return [notice.ask_id for notice in record.pending_worker_asks] if record else []

    def supports_steer(self, invocation_id: str) -> bool:
        return self._record(invocation_id).supports_steer

    def request_of(self, invocation_id: str) -> InvocationRequest | None:
        record = self._records.get(invocation_id)
        return record.request if record is not None else None

    def steer_audit(self, invocation_id: str) -> list[dict[str, object]]:
        return list(self._record(invocation_id).steer_audit)

    def _record_cancelled_steer(
        self,
        invocation_id: str,
        record: _InvocationRecord,
        turn: asyncio.Event,
        steer_id: str,
        waiter: asyncio.Future[SteerAck | None],
        entry: dict[str, object],
    ) -> None:
        ack = waiter.result() if waiter.done() else None
        if ack is not None:
            if ack.status == "rejected":
                return
            _apply_steer_ack(entry, ack)
        elif not turn.is_set():
            record.unknown_steers[steer_id] = entry
        record.steer_audit.append(entry)
        self._late_steer_ack(invocation_id, entry)

    def check_steer_preconditions(
        self, invocation_id: str, *, require_live_steer: bool = True
    ) -> None:
        record = self._record(invocation_id)
        self._check_steer_preconditions(
            record, record.terminal_event, require_live_steer=require_live_steer
        )

    @staticmethod
    def _check_steer_preconditions(
        record: _InvocationRecord, turn: asyncio.Event, *, require_live_steer: bool = True
    ) -> None:
        if record.task is None or record.task.done() or record.cancel_event.is_set():
            raise ValueError("invocation has ended or is stopping")
        if record.awaiting_delegates:
            raise SteerAwaitingDelegatesError("Invocation is awaiting delegated children")
        if record.prompts.pending():
            raise SteerBlockedByPromptError(
                "A native CLI prompt is pending; answer it before sending a live steer"
            )
        if require_live_steer:
            if not record.supports_steer:
                raise SteerUnsupportedError(
                    f"Provider {record.request.provider} does not declare live steer support"
                )
            if record.terminal_event is not turn or turn.is_set():
                raise SteerRejectedError("Current turn has already ended")
        if record.phase == InvocationPhase.STOPPING:
            raise ValueError("invocation has ended or is stopping")

    async def steer(
        self, invocation_id: str, message: str, *, timeout: float = 5.0, task_id: str | None = None
    ) -> dict[str, object]:
        """Send one steer and wait for a matching ACK without timing out its audit entry."""
        record = self._record(invocation_id)
        turn = record.terminal_event
        async with record.steer_lock:
            self._check_steer_preconditions(record, turn)
            deadline = asyncio.get_running_loop().time() + timeout
            if not record.stdin_ready.is_set():
                try:
                    async with asyncio.timeout_at(deadline):
                        await record.stdin_ready.wait()
                except TimeoutError as exc:
                    self._check_steer_preconditions(record, turn)
                    raise SteerRejectedError("Current turn has not started yet") from exc
            try:
                async with asyncio.timeout_at(deadline):
                    await record.stdin_lock.acquire()
            except TimeoutError as exc:
                self._check_steer_preconditions(record, turn)
                if not record.stdin_ready.is_set():
                    raise SteerRejectedError("Current turn has not started yet") from exc
                raise SteerRejectedError("Runtime stdin channel is busy") from exc
            try:
                self._check_steer_preconditions(record, turn)
                if not record.stdin_ready.is_set():
                    raise SteerRejectedError("Current turn has not started yet")
                stdin = record.process.stdin if record.process is not None else None
                if record.phase != InvocationPhase.RUNNING or stdin is None or stdin.is_closing():
                    raise SteerUnsupportedError("Runtime stdin channel is not open for live steer")
                if asyncio.get_running_loop().time() >= deadline:
                    raise SteerRejectedError("Timed out before sending steer to runtime")
                steer_id = uuid.uuid4().hex
                encoded = get_adapter(record.request.provider).encode_steer(
                    message, steer_id=steer_id, turn_seq=record.turn_seq
                )
                waiter = asyncio.get_running_loop().create_future()
                record.steer_waiters[steer_id] = waiter
                entry: dict[str, object] = {
                    "steer_id": steer_id,
                    "task_id": task_id,
                    "sent_at": datetime.now(UTC).isoformat(),
                    "message": mask_secrets(mask_values(message, record.private_secrets))[:500],
                    "delivery_status": "delivery_unknown",
                }
                written = False
                try:
                    async with asyncio.timeout_at(deadline):
                        stdin.write(encoded)
                        written = True
                        await stdin.drain()
                except (OSError, TimeoutError):
                    wait_for_ack = False
                except BaseException:
                    record.steer_waiters.pop(steer_id, None)
                    if written:
                        self._record_cancelled_steer(
                            invocation_id, record, turn, steer_id, waiter, entry
                        )
                    raise
                else:
                    wait_for_ack = True
            finally:
                record.stdin_lock.release()
            try:
                if wait_for_ack:
                    async with asyncio.timeout_at(deadline):
                        await asyncio.shield(waiter)
            except TimeoutError:
                pass
            except BaseException:
                record.steer_waiters.pop(steer_id, None)
                self._record_cancelled_steer(invocation_id, record, turn, steer_id, waiter, entry)
                raise
            finally:
                record.steer_waiters.pop(steer_id, None)
            ack = waiter.result() if waiter.done() else None
            if ack is not None:
                if ack.status == "rejected":
                    raise SteerRejectedError(ack.reason or "provider rejected live steer")
                _apply_steer_ack(entry, ack)
            elif not turn.is_set():
                record.unknown_steers[steer_id] = entry
            record.steer_audit.append(entry)
            return entry

    async def cancel(self, invocation_id: str, *, mark_read: bool = True) -> InvocationResult:
        record = self._record(invocation_id)
        if record.cancel_error is None:
            record.cancel_error = _HOST_CLOSED_ERROR if self._closing else _CANCELLED_ERROR
        record.phase = InvocationPhase.STOPPING
        for prompt in record.prompts.pending():
            try:
                async with record.stdin_lock:
                    await record.prompts.answer(
                        prompt.prompt_id, "deny", "Invocation cancelled", None, cancel=True
                    )
            except (OSError, ValueError):
                logging.getLogger(__name__).exception(
                    "Could not deliver native prompt cancellation"
                )
        record.cancel_event.set()
        result = await self.wait(invocation_id)
        if result is None:
            raise RuntimeError("cancelled invocation did not terminate")
        if mark_read:
            record.result_read = True
        return result

    def begin_shutdown(self) -> None:
        """From here on, whatever stops a run is the service closing, not a cancel request.
        Called before meetings shut down, since they cancel their own seats."""
        self._closing = True

    async def shutdown(self) -> None:
        if self._closed:
            return
        self.begin_shutdown()
        self._closed = True
        for record in self._records.values():
            if record.cleanup_handle is not None:
                record.cleanup_handle.cancel()
        active = [
            invocation_id
            for invocation_id, record in self._records.items()
            if record.task is not None and not record.task.done()
        ]
        await asyncio.gather(*(self.cancel(item) for item in active), return_exceptions=True)
        await self._pool.close()

    def forget_finished(self, invocation_ids: set[str]) -> int:
        removed = 0
        for invocation_id in invocation_ids:
            record = self._records.get(invocation_id)
            if record is not None and record.task is not None and record.task.done():
                if record.cleanup_handle is not None:
                    record.cleanup_handle.cancel()
                del self._records[invocation_id]
                if self.on_forget is not None:
                    self.on_forget(invocation_id)
                removed += 1
        return removed

    def _record(self, invocation_id: str) -> _InvocationRecord:
        try:
            return self._records[invocation_id]
        except KeyError as exc:
            raise KeyError(f"unknown invocation_id: {invocation_id}") from exc

    def _has_overlapping_session(self, record: _InvocationRecord, session_id: str) -> bool:
        provider = record.request.provider
        for other in self._records.values():
            if other is record or other.request.provider != provider:
                continue
            if other.session_id != session_id:
                continue
            if other.end_seq is None or other.end_seq > record.start_seq:
                return True
        return False

    def _capture_session(
        self,
        invocation_id: str,
        record: _InvocationRecord,
        session_id: str,
        save: Callable[[str, str | None], None] | None,
    ) -> None:
        """Take a session a running CLI reported, unless another run of this server holds it;
        settlement then rejects this run as before."""
        if session_id != record.request.session_id and self._has_overlapping_session(
            record, session_id
        ):
            return
        record.session_id = record.captured_session_id = session_id
        if save is not None:
            save(invocation_id, session_id)

    def _settle_session(
        self, record: _InvocationRecord, result: InvocationResult
    ) -> InvocationResult:
        """Reject a task whose CLI returned another concurrent task's native session."""
        record.end_seq = self._next_seq()
        session_id = result.session_id
        if (
            session_id
            and session_id != record.request.session_id
            and self._has_overlapping_session(record, session_id)
        ):
            record.session_id = None
            if result.status in (InvocationStatus.FAILED, InvocationStatus.CANCELLED):
                return replace(result, session_id=None)
            return replace(
                result,
                status=InvocationStatus.FAILED,
                session_id=None,
                error=_FOREIGN_SESSION_ERROR,
            )
        if result.status is not InvocationStatus.CANCELLED:
            record.session_id = session_id or record.request.session_id
        return result

    def _track_writers(self, record: _InvocationRecord) -> None:
        # Register before the first await. A writer can start and finish between snapshots.
        if record.request.read_only:
            record.overlapping_writers = {
                self._records[key].request.cwd
                for key in self.running_cli_ids()
                if not self._records[key].request.read_only
            }
        else:
            for reader in self._records.values():
                if reader.overlapping_writers is not None:
                    reader.overlapping_writers.add(record.request.cwd)

    async def _execute(
        self,
        record: _InvocationRecord,
        adapter: ProviderAdapter,
        prepared: PreparedCommand,
        invocation_id: str,
        on_settled: Callable[[str, InvocationStatus], None] | None = None,
        *,
        initial_claim: IO[bytes] | None = None,
        on_turn_complete: TurnCompleteCallback | None = None,
        on_session_id: Callable[[str, str | None], None] | None = None,
    ) -> InvocationResult:
        outcome = InvocationStatus.FAILED
        current_prepared = prepared
        turn_wall_at = record.started_wall_at
        changes = dirty_check.Changes()
        held_claim = initial_claim
        locked_session = record.request.session_id if held_claim is not None else None
        try:
            while True:
                self._track_writers(record)
                before = (
                    await asyncio.to_thread(dirty_check.snapshot, record.request.cwd)
                    if record.request.read_only
                    else None
                )
                result = await self._run(record, adapter, current_prepared, invocation_id)
                # Close the worker channel immediately when the turn finishes — before async
                # WarmPool memory sampling or session_model I/O — so an idle process never keeps
                # channel access past its turn (ADR-0146).
                record.pending_worker_asks.clear()
                if not record.pending_attention:
                    record.attention_event.clear()
                if self.on_turn_channel_pause is not None:
                    self.on_turn_channel_pause(invocation_id)
                if record.turn_started_at is not None:
                    record.turn_ms = _duration_ms(record.turn_started_at)
                result = self._settle_session(record, result)
                if (
                    result.session_id is None
                    and record.captured_session_id != record.request.session_id
                ):
                    # Reported while running, but the ended run has none to resume: another
                    # run's, or an empty one its CLI dropped. Take it back.
                    record.captured_session_id = record.request.session_id
                    if on_session_id is not None:
                        on_session_id(invocation_id, record.request.session_id)
                outcome = result.status
                self._remember_bot_context(
                    record.request,
                    result,
                    bot_context_sent=current_prepared.bot_context_sent,
                    account_scope=current_prepared.bot_context_account,
                    dispatch_state=current_prepared.dispatch_state,
                )
                await self._keep_or_end(record, result)
                after = (
                    await asyncio.to_thread(dirty_check.snapshot, before.root)
                    if before is not None and not result.never_started
                    else None
                )
                writers, record.overlapping_writers = record.overlapping_writers, None
                if before is not None and after is not None:
                    await asyncio.to_thread(changes.observe, before, after, writers or set())
                if warning := changes.warning():
                    result = replace(result, warnings=(*result.warnings, warning))
                reported = record.reported_model
                if (
                    not reported
                    and not current_prepared.model_from_result_only
                    and getattr(adapter.session_model, "__func__", None)
                    is not AdapterHooks.session_model
                ):
                    reported = await asyncio.to_thread(
                        adapter.session_model,
                        result.session_id,
                        since=turn_wall_at,
                        home=Path(home)
                        if (home := current_prepared.extra_env.get(adapter.account_env or ""))
                        else None,
                    )
                record.reported_model = reported
                result = replace(result, reported_model=reported)
                if on_turn_complete is None:
                    return result
                if (
                    result.status is InvocationStatus.SUCCEEDED
                    and result.session_id
                    and result.session_id != locked_session
                ):
                    # Hold the new native session across this server's wait for children and
                    # the turns after it, so no other server resumes it meanwhile.
                    try:
                        claim = self.reserve(
                            replace(record.request, session_id=result.session_id),
                            ignore_invocation_id=invocation_id,
                        )
                    except (OSError, ValueError) as exc:
                        result = replace(
                            result,
                            status=InvocationStatus.FAILED,
                            error=InvocationError("session_locked", str(exc)),
                        )
                        outcome = result.status
                    else:
                        if held_claim is not None:
                            release_and_remove(held_claim, Path(held_claim.name))
                        held_claim = claim
                        locked_session = result.session_id if claim is not None else None
                continuation = await on_turn_complete(invocation_id, result)
                if continuation is None:
                    return result
                if continuation.terminal_result is not None:
                    outcome = continuation.terminal_result.status
                    return continuation.terminal_result
                next_request = continuation.request
                if next_request is None:
                    return result
                if next_request.session_id != locked_session:
                    if held_claim is not None:
                        release_and_remove(held_claim, Path(held_claim.name))
                        held_claim = None
                        locked_session = None
                    held_claim = self.reserve(next_request, ignore_invocation_id=invocation_id)
                    locked_session = next_request.session_id if held_claim is not None else None
                next_prepared = self.prepare(next_request)
                next_request = replace(next_request, launch_probe=None)
                next_prepared = _apply_extra_env(next_prepared, continuation.extra_env)
                if record.supports_steer:
                    next_prepared = _keep_steer_stdin_open(next_prepared)
                record.reset_for_next_turn(
                    next_request,
                    session_id=next_request.session_id or next_prepared.session_id,
                    extra_secrets=_extract_private_secrets(continuation.extra_env),
                    keep_stdin_open=next_prepared.keep_stdin_open,
                    prompt_encode=adapter.encode_prompt_answer,
                    prompt_changed=lambda: self._prompts_changed(invocation_id),
                )
                # Session transcript fallback must not rediscover the previous turn's model.
                turn_wall_at = datetime.now(UTC)
                current_prepared = next_prepared
        except Exception:
            record.end_seq = record.end_seq or self._next_seq()
            logging.getLogger(__name__).exception("Unexpected invocation failure")
            outcome = InvocationStatus.FAILED
            return InvocationResult(
                InvocationStatus.FAILED,
                record.request.provider,
                "",
                record.request.session_id,
                _duration_ms(record.started_at),
                InvocationError(
                    "internal_error", "Unexpected invocation failure; inspect server logs."
                ),
            )
        finally:
            if self.on_turn_channel_pause is not None:
                self.on_turn_channel_pause(invocation_id)
            record.overlapping_writers = None
            record.awaiting_delegates = False
            await self._keep_or_end(record, None)
            if (
                on_turn_complete is not None
                and record.session_id
                and (record.cancel_event.is_set() or outcome is not InvocationStatus.SUCCEEDED)
            ):
                # A turn kept its process before the run was cancelled or failed after it.
                await self._pool.release(record.request.provider, record.session_id)
            if held_claim is not None:
                release_and_remove(held_claim, Path(held_claim.name))
            if on_settled is not None:
                try:
                    # Off the event loop: settlement runs git and takes repository locks.
                    await asyncio.shield(asyncio.to_thread(on_settled, invocation_id, outcome))
                except Exception:
                    logging.getLogger(__name__).exception("Post-invocation settlement failed")

    async def _keep_or_end(
        self, record: _InvocationRecord, result: InvocationResult | None
    ) -> None:
        """Keep the process of a turn that succeeded for its session's next resume; a cancelled,
        failed or blocked run's process ends now, as every other run's does (ADR-0120)."""
        kept, record.kept = record.kept, None
        if kept is None:
            return
        if (
            result is not None
            and result.status is InvocationStatus.SUCCEEDED
            and result.session_id
            and not record.cancel_event.is_set()
            and not self._closed
            and kept.alive()
        ):
            try:
                kept.settle(result.session_id)
                if self.on_warm_admit is not None:
                    # A refused admission ends the process, which calls on_warm_end back.
                    self.on_warm_admit(kept)
                admitted = await self._pool.admit(
                    record.request.provider,
                    result.session_id,
                    kept,
                    should_keep=lambda: not record.cancel_event.is_set() and not self._closed,
                )
                if not admitted and (record.cancel_event.is_set() or self._closed):
                    await self._pool.ended(record.request.provider, result.session_id)
                return
            except Exception:
                logging.getLogger(__name__).exception(
                    "WarmPool admission failed; ending kept process"
                )
        await kept.end()

    async def _observe(
        self,
        record: _InvocationRecord,
        adapter: ProviderAdapter,
        result: InvocationResult,
        error_message: str | None,
        stdout: bytes,
        stderr: bytes,
    ) -> InvocationResult:
        """Record the result's account blocker; a quota one with no reset time asks the CLI."""
        model = provider_health.model_option(record.request.provider_options)
        now = datetime.now(UTC)
        reset = adapter.quota_reset(stdout, stderr, now)
        if (
            reset is None
            and self.health_root is not None
            and provider_health.blocker(result, error_message, record.reported_errors) == "quota"
        ):
            query = adapter.usage_query(model)
            if query is not None:
                try:
                    # The query asks the same account that ran out of quota.
                    env = accounts.env_for(adapter, record.request.account)
                except ValueError:
                    env = None  # the account was unregistered meanwhile: no answer to ask for
                if env is not None:
                    query = replace(
                        query, unset_env=(*query.unset_env, *accounts.isolated_home_unset(env))
                    )
                    reset = await run_usage_query(query, now, env)
        return provider_health.observe_result(
            self.health_root,
            result,
            error_message,
            record.reported_errors,
            model,
            reset,
            account=record.request.account,
        )

    async def _run(
        self,
        record: _InvocationRecord,
        adapter: ProviderAdapter,
        prepared: PreparedCommand,
        invocation_id: str,
    ) -> InvocationResult:
        started = record.started_at
        supervised = None
        kept = None
        tasks: list[asyncio.Task[object]] = []
        scratch = None
        launch_gate: LaunchGateLease | None = None
        prepared, signature = self._command_for(record, prepared)
        progress_task = asyncio.create_task(
            progress_stall_guard(
                record.progress,
                self.progress_stall_seconds,
                record.counts_silence,
                lambda quiet: self.notify_progress_stalled(invocation_id, quiet),
            )
        )
        tasks.append(progress_task)
        try:
            launched = await self._launch(record, prepared, signature, invocation_id)
            if launched is None:
                return _cancelled_before_spawn(record, prepared)
            supervised, kept = launched.supervised, launched.kept
            prepared, scratch, launch_gate = (
                launched.prepared,
                launched.scratch,
                launched.launch_gate,
            )
            process = supervised.process
            if kept is not None:
                kept.turn_seq += 1
            record.turn_seq = kept.turn_seq if kept is not None else 1
            record.process = process
            record.stdin_ready = asyncio.Event()
            if prepared.keep_stdin_open:
                record.prompts.writer = process.stdin
            record.phase = InvocationPhase.RUNNING
            record.progress.note()
            if process.stdout is None or process.stderr is None or process.stdin is None:
                raise RuntimeError("provider subprocess pipes were not created")

            bg_reminder_task = asyncio.create_task(
                _background_reminder_guard(
                    record,
                    self.background_wait_reminder_seconds,
                    lambda state: self.notify_background_tasks_pending(
                        invocation_id, task_ids=state.task_ids
                    ),
                )
            )
            io = _start_run_io(
                record,
                adapter,
                prepared,
                supervised,
                bg_reminder_task,
                progress_task,
                lambda entry: self._late_steer_ack(invocation_id, entry),
                kept,
                on_launch_ready=launch_gate.release if launch_gate is not None else None,
            )
            tasks.extend(task for task in io.tasks if task is not progress_task)

            return await self._collect_run(record, adapter, prepared, process, io)
        except (OSError, ValueError) as exc:
            return InvocationResult(
                InvocationStatus.FAILED,
                record.request.provider,
                "",
                record.request.session_id,
                _duration_ms(started),
                InvocationError("launch_error", str(exc)),
                never_started=supervised is None,
            )
        finally:
            record.finish_steers()
            try:
                try:
                    # A gated cold start that never reached launch-ready (failed/cancelled/exited
                    # before init) must never stay alive in WarmPool or outlive the gate lock.
                    if launch_gate is not None and not launch_gate.released:
                        if record.kept is not None:
                            kept, record.kept = record.kept, None
                        if kept is not None:
                            await _shield_cleanup(kept.end())
                        elif supervised is not None:
                            await _shield_cleanup(
                                terminate_process_tree(
                                    supervised.process, completion=supervised.completion
                                )
                            )
                    elif record.kept is not None:
                        pass  # the run's outcome decides whether the process is kept
                    elif kept is not None:
                        await kept.end()
                    elif supervised is not None and supervised.process.returncode is None:
                        await terminate_process_tree(
                            supervised.process, completion=supervised.completion
                        )
                finally:
                    try:
                        if launch_gate is not None:
                            launch_gate.release()
                    finally:
                        try:
                            for task in tasks:
                                if not task.done():
                                    task.cancel()
                            if tasks:
                                await asyncio.gather(*tasks, return_exceptions=True)
                        finally:
                            for path in prepared.cleanup_paths:
                                Path(path).unlink(missing_ok=True)
            finally:
                try:
                    if scratch is not None:
                        # Best effort: a file still held open on Windows must not fail the call.
                        shutil.rmtree(scratch, ignore_errors=True)
                finally:
                    record.process = None
                    record.tool_names.clear()
                    record.prompts.close()

    def _late_steer_ack(self, invocation_id: str, entry: dict[str, object]) -> None:
        if self.on_late_steer_ack is not None:
            try:
                self.on_late_steer_ack(invocation_id, entry)
            except Exception:
                logging.getLogger(__name__).exception(
                    "Late steer ACK callback failed for %s", invocation_id
                )

    def _command_for(
        self, record: _InvocationRecord, prepared: PreparedCommand
    ) -> tuple[PreparedCommand, LaunchSignature]:
        """The command to run and its launch signature, read once for both the choice and the
        launch: a run that will not keep its process, or a resume that no kept process can
        serve, runs the Adapter's one-off command instead, when it gave one (ADR-0120). The
        launch falls back to that command if the kept process is unusable by then."""
        request = record.request
        signature = launch_signature(prepared, request.account, request.session_id)
        unkept = prepared.unkept
        if unkept is None:
            return prepared, signature
        if (
            can_keep(prepared)
            and not record.isolated
            and record.keep_warm
            and (
                request.session_id is None
                or self._pool.serves(request.provider, request.session_id, signature)
            )
        ):
            return prepared, signature
        return unkept, launch_signature(unkept, request.account, request.session_id)

    async def _launch(
        self,
        record: _InvocationRecord,
        prepared: PreparedCommand,
        signature: LaunchSignature,
        invocation_id: str,
    ) -> _Launched | None:
        """The session's kept process when it was started the same way, else a new process. A
        new process runs the Adapter's one-off command when the kept process turned out
        unusable or the run cannot keep a long connection (ADR-0120). None: cancelled first."""
        request = record.request
        keepable = can_keep(prepared) and not record.isolated and record.keep_warm
        if record.cancel_event.is_set():
            return None
        if request.session_id is not None:
            kept = self._pool.take(request.provider, request.session_id)
            if kept is not None:
                if keepable and kept.signature == signature and kept.alive():
                    if self.on_turn_channel_activate is not None:
                        try:
                            self.on_turn_channel_activate(invocation_id)
                        except BaseException:
                            await kept.end()
                            raise
                    return _Launched(kept.supervised, kept, prepared)
                # Started differently or gone: it must not share the native session with a new
                # process.
                await kept.end()
            if prepared.unkept is not None:
                # No kept process serves this resume, so run the one-off command rather than
                # ask a process that starts a new thread to resume the session (ADR-0120).
                prepared = prepared.unkept
                signature = launch_signature(prepared, request.account, request.session_id)
                keepable = can_keep(prepared) and not record.isolated and record.keep_warm
            await self._pool.ended(request.provider, request.session_id)
        launch_gate: LaunchGateLease | None = None
        if prepared.launch_gate_dir is not None:
            child_env = {
                **provider_environment(prepared.argv, unset_env=prepared.unset_env),
                **prepared.extra_env,
            }
            gate_dir = prepared.launch_gate_dir(child_env)
            record.waiting_launch_gate = True
            record.update_doing(time.monotonic())
            try:
                launch_gate = await acquire_launch_gate(
                    self._launch_lock_root(), gate_dir, record.cancel_event
                )
            finally:
                record.waiting_launch_gate = False
                record.update_doing(time.monotonic())
            if launch_gate is None:
                return None
        elif not await self._wait_to_spawn(record):
            return None
        scratch = None
        supervised: SupervisedProcess | None = None
        kept: KeptProcess | None = None
        handed_off = False
        try:
            if record.cancel_event.is_set():
                return None
            if prepared.temp_dir_env:
                scratch = tempfile.mkdtemp(prefix="agentnave-invocation-", dir=usable_temp_dir())
            # Any prior mismatched kept process has already ended; safe to open this turn's channel.
            if self.on_turn_channel_activate is not None:
                self.on_turn_channel_activate(invocation_id)
            supervised = await spawn_process(
                prepared.argv,
                prepared.cwd,
                unset_env=prepared.unset_env,
                extra_env={
                    **prepared.extra_env,
                    **(
                        {prepared.temp_dir_env: scratch}
                        if prepared.temp_dir_env and scratch
                        else {}
                    ),
                },
            )
            if prepared.launch_gate_dir is None:
                self._last_spawn[request.provider] = time.monotonic()
            if keepable:
                kept = KeptProcess.adopt(supervised, signature, prepared, on_end=self.on_warm_end)
            handed_off = True
        except BaseException:
            if supervised is not None:
                await _shield_cleanup(
                    terminate_process_tree(supervised.process, completion=supervised.completion)
                )
            if scratch is not None:
                shutil.rmtree(scratch, ignore_errors=True)
            raise
        finally:
            if prepared.launch_gate_dir is None:
                self._spawn_locks[request.provider].release()
            elif not handed_off and launch_gate is not None:
                launch_gate.release()
        return _Launched(supervised, kept, prepared, scratch, launch_gate)

    async def _collect_run(
        self,
        record: _InvocationRecord,
        adapter: ProviderAdapter,
        prepared: PreparedCommand,
        process: asyncio.subprocess.Process,
        io: _RunIO,
    ) -> InvocationResult:
        started = record.started_at
        done, _ = await asyncio.wait(
            (
                io.completion_task,
                io.cancel_task,
                io.exceeded_task,
                io.stall_task,
                io.terminal_task,
            ),
            return_when=asyncio.FIRST_COMPLETED,
        )
        terminal, error, provider_returncode = _run_outcome(record, io, done)
        bg_cancel_reply = record.background_reply if record.background_only else None
        bg_cancel_tasks = record.background_wait.task_ids

        record.phase = InvocationPhase.STOPPING
        for guard in (io.bg_reminder_task, io.progress_task):
            if not guard.done():
                guard.cancel()
        stdout, stderr = await _end_streams(record, process, io, done, turn_ended=terminal is None)
        terminal, error = _drained_limit(terminal, error, stdout, stderr, io)
        parse_returncode = provider_returncode
        if parse_returncode is None:
            parse_returncode = process.returncode if process.returncode is not None else 1
        parsed = adapter.parse_prepared(prepared, parse_returncode, stdout.data, stderr.data)

        capture_incomplete = (
            stdout.exceeded
            or len(stdout.data) >= _MAX_STDOUT_BYTES
            or io.stdout_diagnostics.exceeded_reason is not None
        )

        def _scrub(res: InvocationResult) -> InvocationResult:
            if not record.private_secrets:
                return res
            err = res.error
            if err is not None:
                err = InvocationError(
                    err.code,
                    mask_values(err.message, record.private_secrets),
                    mask_values(err.details, record.private_secrets) if err.details else None,
                )
            return replace(
                res,
                output=mask_values(res.output, record.private_secrets),
                error=err,
                progress_heads=tuple(
                    mask_values(h, record.private_secrets) for h in res.progress_heads
                ),
            )

        # Without a final answer, an interrupted run keeps the reply text seen so far.
        partial = parsed.output or record.output_tail
        host_closed = error is not None and error.code == HOST_CLOSED
        if host_closed:
            # Nobody accepted the reply as final, so the run stays interrupted (ADR-0114 §4).
            partial = parsed.output or bg_cancel_reply or record.output_tail
        elif terminal is InvocationStatus.CANCELLED and bg_cancel_reply is not None:
            # Only background tasks remained: settle directly with the reply already written,
            # noting that the helper process group was terminated (ADR-0114 section 4).
            result = InvocationResult(
                InvocationStatus.SUCCEEDED,
                record.request.provider,
                bg_cancel_reply,
                parsed.session_id
                or record.session_id
                or prepared.session_id
                or record.request.session_id,
                _duration_ms(started),
                warnings=(*parsed.warnings, background_cancel_warning(bg_cancel_tasks)),
                capture_incomplete=capture_incomplete,
                usage=parsed.usage,
            )
            return _scrub(
                await self._observe(record, adapter, result, None, stdout.data, stderr.data)
            )

        if terminal is not None:
            result = InvocationResult(
                terminal,
                record.request.provider,
                partial,
                parsed.session_id
                or record.session_id
                or prepared.session_id
                or record.request.session_id,
                _duration_ms(started),
                error,
                capture_incomplete=capture_incomplete,
                progress_heads=tuple(record.progress_heads),
                # Only the supervisor reports this code here: it could not start the provider.
                never_started=error is not None and error.code == "launch_error",
                usage=parsed.usage,
            )
            return _scrub(
                await self._observe(
                    record, adapter, result, parsed.error_message, stdout.data, stderr.data
                )
            )

        if provider_returncode is None:
            raise RuntimeError("provider completion did not include an exit status")
        parsed_error = None
        if parsed.error_message is not None:
            raw_stderr = stderr.data.decode(errors="replace")
            details = mask_secrets(raw_stderr)[-_MAX_ERROR_DETAILS:] or None
            parsed_error = InvocationError("provider_error", parsed.error_message, details)
        result = InvocationResult(
            parsed.status,
            record.request.provider,
            parsed.output if parsed.status is InvocationStatus.SUCCEEDED else partial,
            parsed.session_id or prepared.session_id,
            _duration_ms(started),
            parsed_error,
            warnings=parsed.warnings,
            capture_incomplete=capture_incomplete,
            progress_heads=tuple(record.progress_heads)
            if parsed.status is not InvocationStatus.SUCCEEDED
            else (),
            usage=parsed.usage,
        )
        return _scrub(
            await self._observe(
                record, adapter, result, parsed.error_message, stdout.data, stderr.data
            )
        )

    def _launch_lock_root(self) -> Path:
        if self.session_locks is not None:
            base = self.session_locks.parent
        elif self.health_root is not None:
            base = self.health_root
        elif raw := os.environ.get("AGENTNAVE_DATA_DIR", "").strip():
            base = Path(raw).expanduser()
        else:
            base = Path.home() / ".agentnave"
        return base / "launch-gates"

    async def _wait_to_spawn(self, record: _InvocationRecord) -> bool:
        """Hold the provider lock through spawn; cancellation never reserves a slot."""
        provider = record.request.provider
        lock = self._spawn_locks.setdefault(provider, asyncio.Lock())
        acquire = asyncio.create_task(lock.acquire())
        cancelled = asyncio.create_task(record.cancel_event.wait())
        handed_off = False
        try:
            await asyncio.wait((acquire, cancelled), return_when=asyncio.FIRST_COMPLETED)
            if record.cancel_event.is_set():
                return False
            last = self._last_spawn.get(provider)
            if last is not None:
                delay = max(0.0, last + random.uniform(*self.spawn_interval) - time.monotonic())
                if delay:
                    with suppress(TimeoutError):
                        await asyncio.wait_for(record.cancel_event.wait(), delay)
            if record.cancel_event.is_set():
                return False
            handed_off = True  # The caller owns the lock through spawn.
            return True
        finally:
            if not acquire.done():
                acquire.cancel()
            cancelled.cancel()
            await asyncio.gather(acquire, cancelled, return_exceptions=True)
            if not handed_off and not acquire.cancelled() and acquire.result():
                lock.release()


def _cancelled_before_spawn(
    record: _InvocationRecord, prepared: PreparedCommand
) -> InvocationResult:
    error = record.cancel_error or _CANCELLED_ERROR
    # A session only named for the launch does not exist: never offer it for picking work up.
    named = None if error.code == HOST_CLOSED else prepared.session_id
    return InvocationResult(
        InvocationStatus.CANCELLED,
        record.request.provider,
        "",
        named or record.request.session_id,
        _duration_ms(record.started_at),
        error,
        never_started=True,
    )


def _drained_limit(
    terminal: InvocationStatus | None,
    error: InvocationError | None,
    stdout: _CapturedStream,
    stderr: _CapturedStream,
    io: _RunIO,
) -> tuple[InvocationStatus | None, InvocationError | None]:
    # The provider may exit before the readers notice the limit while draining.
    if terminal is None and (
        stdout.exceeded
        or stderr.exceeded
        or io.stdout_diagnostics.exceeded_reason is not None
        or io.stderr_diagnostics.exceeded_reason is not None
    ):
        terminal, error = InvocationStatus.FAILED, _OUTPUT_LIMIT_ERROR
    if error is _OUTPUT_LIMIT_ERROR:
        error = _output_limit_error(stdout, stderr, io.stdout_diagnostics, io.stderr_diagnostics)
    return terminal, error


async def _read_limited(
    stream: asyncio.StreamReader,
    limit: int,
    exceeded_event: asyncio.Event,
    observe_event: Callable[[bytes], None] | None = None,
    capture_line: Callable[[bytes], bytes] | None = None,
    skip_oversized_line: Callable[[bytes], bool] | None = None,
    *,
    event_limit: int | None = None,
    diagnostics: _StreamDiagnostics | None = None,
    until: asyncio.Event | None = None,
) -> _CapturedStream:
    """Read a stream to its end, or, with until, to the line that sets it (a kept process's
    turn end, which needs capture_line)."""
    diagnostics = diagnostics if diagnostics is not None else _StreamDiagnostics()
    if capture_line is not None:
        return await _read_filtered(
            stream,
            limit,
            exceeded_event,
            observe_event,
            capture_line,
            skip_oversized_line,
            limit if event_limit is None else event_limit,
            diagnostics,
            until,
        )
    data = bytearray()
    pending = bytearray()
    exceeded = False
    while chunk := await stream.read(64 * 1024):
        diagnostics.observe(chunk)
        if observe_event is not None:
            pending.extend(chunk[: max(0, limit - len(data))])
            while b"\n" in pending:
                line, _, remainder = pending.partition(b"\n")
                pending = bytearray(remainder)
                if line.strip():
                    observe_event(bytes(line))
        remaining = limit - len(data)
        if remaining > 0:
            data.extend(chunk[:remaining])
        if len(chunk) > remaining:
            exceeded = True
            diagnostics.exceeded_reason = "capture_limit"
            exceeded_event.set()
    if observe_event is not None and pending.strip():
        observe_event(bytes(pending))
    return _CapturedStream(bytes(data), exceeded)


async def _read_filtered(
    stream: asyncio.StreamReader,
    limit: int,
    exceeded_event: asyncio.Event,
    observe_event: Callable[[bytes], None] | None,
    capture_line: Callable[[bytes], bytes],
    skip_oversized_line: Callable[[bytes], bool] | None,
    event_limit: int,
    diagnostics: _StreamDiagnostics,
    until: asyncio.Event | None = None,
) -> _CapturedStream:
    data = bytearray()
    pending = bytearray()
    exceeded = False
    discarding = False

    def skippable(line: bytes | bytearray) -> bool:
        return skip_oversized_line is not None and skip_oversized_line(bytes(line[:256]))

    def capture(line: bytes) -> None:
        nonlocal exceeded
        if observe_event is not None and line.strip():
            observe_event(line)
        retained = capture_line(line)
        remaining = limit - len(data)
        data.extend(retained[:remaining])
        if len(retained) > remaining:
            exceeded = True
            diagnostics.exceeded_reason = "capture_limit"

    while chunk := await stream.read(64 * 1024):
        diagnostics.observe(chunk)
        if exceeded:
            continue
        pending.extend(chunk)
        while b"\n" in pending:
            line, _, remainder = pending.partition(b"\n")
            pending = bytearray(remainder)
            if discarding:
                discarding = False
            elif len(line) > event_limit:
                exceeded = not skippable(line)
                if exceeded:
                    diagnostics.exceeded_reason = "event_limit"
            else:
                capture(bytes(line))
            if exceeded:
                break
            if until is not None and until.is_set():
                return _CapturedStream(bytes(data), False, bytes(pending))
        # Bound a single unterminated event independently of retained result bytes.
        if len(pending) > event_limit:
            # Once discarding, pending holds only the tail of the line being dropped.
            if discarding or skippable(pending):
                discarding = True
                pending.clear()
            else:
                exceeded = True
                diagnostics.exceeded_reason = "event_limit"
        if exceeded:
            pending.clear()
            exceeded_event.set()
    if pending.strip() and not exceeded and not discarding:
        capture(bytes(pending))
        if exceeded:
            exceeded_event.set()
    return _CapturedStream(bytes(data), exceeded)


async def _write_stdin(
    writer: asyncio.StreamWriter,
    data: bytes | None,
    lock: asyncio.Lock,
    *,
    keep_open: bool = False,
    on_done: Callable[[], None] | None = None,
) -> None:
    async with lock:
        try:
            if data is not None:
                writer.write(data)
                await writer.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            if on_done is not None:
                on_done()
            if not keep_open:
                writer.close()
                with suppress(BrokenPipeError, ConnectionResetError):
                    await writer.wait_closed()


async def _end_streams(
    record: _InvocationRecord,
    process: asyncio.subprocess.Process,
    io: _RunIO,
    done: Container[asyncio.Task[object]],
    *,
    turn_ended: bool,
) -> tuple[_CapturedStream, _CapturedStream]:
    """A kept process whose turn ended is left running with this turn's output taken (its
    outcome decides whether it is kept, ADR-0120); any other run's process tree is stopped first
    and its pipes drained."""
    kept = io.kept
    if kept is not None and turn_ended and io.completion_task not in done:
        stdout = io.stdout_task.result()
        data, exceeded = kept.stderr.end()
        if not stdout.trailing:
            record.kept = kept
        return stdout, _CapturedStream(data, exceeded)
    await terminate_process_tree(
        process,
        0.2 if io.completion_task in done else 2.0,
        completion=io.completion_task,
    )
    if kept is None:
        assert io.stderr_task is not None
        return await _finish_streams(io.stdout_task, io.stderr_task)
    return await _finish_streams(io.stdout_task, asyncio.create_task(_kept_stderr(kept)))


async def _kept_stderr(kept: KeptProcess) -> _CapturedStream:
    data, exceeded = await kept.stderr.finish()
    return _CapturedStream(data, exceeded)


async def _finish_streams(
    stdout_task: asyncio.Task[_CapturedStream],
    stderr_task: asyncio.Task[_CapturedStream],
) -> tuple[_CapturedStream, _CapturedStream]:
    try:
        async with asyncio.timeout(_PIPE_DRAIN_SECONDS):
            return await asyncio.gather(stdout_task, stderr_task)
    except TimeoutError:
        for task in (stdout_task, stderr_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
        empty = _CapturedStream(b"", False)
        return (
            stdout_task.result() if stdout_task.done() and not stdout_task.cancelled() else empty,
            stderr_task.result() if stderr_task.done() and not stderr_task.cancelled() else empty,
        )


def _duration_ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)
