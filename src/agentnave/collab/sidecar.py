"""Process-private thin Sidecar loopback server + sandbox File-Drop poller (ADR-0143)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import sys
import threading
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, NamedTuple, cast

from agentnave.bot_memory import DEFAULT_RECALL_LIMIT, BotMemoryScope, recall_memories
from agentnave.collab.dropbox import (
    SAFE_DROP_ID,
    claim_dropbox_requests,
    cleanup_invocation_dropbox,
    clear_dropbox_contents,
    ensure_dropbox_dir,
    validate_dropbox_tree,
    write_dropbox_response,
)
from agentnave.collab.mail_db import MailDB, MailRecord
from agentnave.collab.worker_cli import MUTATING_ACTIONS
from agentnave.extensions import extension_enabled
from agentnave.json_text import json_text
from agentnave.models import Host
from agentnave.native_prompts import (
    mask_secrets,
    register_ephemeral_secret,
    unregister_ephemeral_secret,
)
from agentnave.transport.references import ForwardSliceSpec, Reference, parse_reference

_LOG = logging.getLogger(__name__)

MAX_REQUEST_BYTES = 32 * 1024
MAX_REQUEST_IDS_PER_BINDING = 1024
MAX_NOTE_BYTES = 1024
MAX_NOTES_PER_INVOCATION = 5
MAX_ASKS_PER_INVOCATION = 10
MAX_PENDING_ASKS_PER_INVOCATION = 3
MAX_MILESTONES_PER_INVOCATION = 20
MAX_INFLIGHT_DROPBOX_TASKS = 8
MAX_ASK_BYTES = 4096
MAX_MILESTONE_SUMMARY_BYTES = 2048
MAX_MILESTONE_ARTIFACTS = 32
DEFAULT_ASK_WAIT_SECONDS = 300.0
DROPBOX_POLL_INTERVAL = 0.2

ENV_ENDPOINT = "AGENTNAVE_WORKER_ENDPOINT"
# Not *TOKEN*: Codex filters such names from shell commands; AUTH still marks it a secret.
ENV_AUTH = "AGENTNAVE_WORKER_AUTH"
ENV_DROPBOX = "AGENTNAVE_WORKER_DROPBOX"
ENV_PYTHON = "AGENTNAVE_WORKER_PYTHON"

MAX_SWARM_DEPTH = 2
SWARM_ACTIONS = frozenset(
    {
        "list-seats",
        "recommend-seat",
        "dispatch",
        "status",
        "reply",
        "answer-prompt",
        "cancel",
    }
)

type AllowedRefMap = Mapping[str, tuple[AllowedRef, ...]]
type FetchRefCallback = Callable[[WorkerBinding, str, AllowedRef], dict[str, object]]
type AskNotifyCallback = Callable[[str, MailRecord], None]
type SwarmActionCallback = Callable[
    [WorkerBinding, str, dict[str, object]], Awaitable[dict[str, object]]
]
type AskWaitStartCallback = Callable[[str], None]
type AskWaitEndCallback = Callable[[str], Awaitable[None]]
# A Bot's home and, when it reads the user's shared memory, the memory root (ADR-0152).
# Under bots.json v3 a BotMemoryScope also carries the bound project (ADR-0153).
type BotMemoryDirs = BotMemoryScope | _BoundBotMemory | tuple[Path, Path | None]


@dataclass(frozen=True, slots=True)
class SwarmSpec:
    """Server-owned authority of one sub-boss turn (ADR-0160). Never trust caller claims."""

    depth: int
    root_invocation_id: str
    group_conversation_id: str
    allowed_access: Literal["read", "write"]
    cwd_boundary: Path
    isolated: bool
    host: Host
    excluded_providers: frozenset[str] = frozenset()

    def scope_key(self) -> tuple[int, str, Literal["read", "write"], Path]:
        return (self.depth, self.group_conversation_id, self.allowed_access, self.cwd_boundary)


class _BoundBotMemory(NamedTuple):
    """Canonical directories captured when signing a channel slot's token."""

    private: Path
    general: Path | None
    scoped: bool = False
    project: str | None = None


@dataclass(frozen=True, slots=True)
class AllowedRef:
    """Independent slice-scoped authorization rule for one message_id (ADR-0143 V1)."""

    message_id: str
    full: bool = False
    sections: frozenset[str] = frozenset()
    line_ranges: tuple[tuple[int, int], ...] = ()
    max_chars: int | None = None

    def allows(self, ref: Reference) -> bool:
        if ref.message_id != self.message_id:
            return False
        if self.full:
            return True
        if ref.anchor is None:
            return False
        if ref.anchor.startswith("s"):
            return ref.anchor in self.sections
        if ref.anchor.startswith("L"):
            first_s, _, last_s = ref.anchor[1:].partition("-")
            first = int(first_s)
            last = int(last_s or first_s)
            return any(lo <= first <= last <= hi for lo, hi in self.line_ranges)
        return False

    def matching_line_range(self, first: int, last: int) -> tuple[int, int] | None:
        for lo, hi in self.line_ranges:
            if lo <= first <= last <= hi:
                return (lo, hi)
        return None


def _allowed_from_string(raw: str) -> AllowedRef:
    parsed = parse_reference(raw.strip())
    if parsed.anchor is None:
        return AllowedRef(message_id=parsed.message_id, full=True)
    if parsed.anchor.startswith("s"):
        return AllowedRef(message_id=parsed.message_id, sections=frozenset({parsed.anchor}))
    first_s, _, last_s = parsed.anchor[1:].partition("-")
    first = int(first_s)
    last = int(last_s or first_s)
    return AllowedRef(message_id=parsed.message_id, line_ranges=((first, last),))


def _allowed_from_slice(spec: ForwardSliceSpec) -> AllowedRef:
    parsed = parse_reference(spec.message_id.strip())
    if (
        spec.view == "full"
        and parsed.anchor is None
        and not spec.sections
        and spec.line_range is None
        and spec.max_chars is None
    ):
        return AllowedRef(message_id=parsed.message_id, full=True)
    sections: set[str] = set()
    ranges: list[tuple[int, int]] = []
    if parsed.anchor is not None:
        if parsed.anchor.startswith("s"):
            sections.add(parsed.anchor)
        elif parsed.anchor.startswith("L"):
            f_s, _, l_s = parsed.anchor[1:].partition("-")
            ranges.append((int(f_s), int(l_s or f_s)))
    if spec.sections:
        sections.update(spec.sections)
    if spec.line_range is not None:
        ranges.append(spec.line_range)
    return AllowedRef(
        message_id=parsed.message_id,
        full=False,
        sections=frozenset(sections),
        line_ranges=tuple(ranges),
        max_chars=spec.max_chars,
    )


def build_allowed_refs(
    authorized_refs: Iterable[str] = (),
    forwards: Iterable[str | ForwardSliceSpec] = (),
) -> dict[str, tuple[AllowedRef, ...]]:
    """Build per-message_id list of independent slice-preserving rules (never widening max_chars)."""
    grouped: dict[str, list[AllowedRef]] = {}
    for raw in authorized_refs:
        cleaned = raw.strip()
        if not cleaned:
            continue
        with suppress(ValueError):
            entry = _allowed_from_string(cleaned)
            bucket = grouped.setdefault(entry.message_id, [])
            if entry not in bucket:
                bucket.append(entry)
    for item in forwards:
        with suppress(ValueError):
            entry = (
                _allowed_from_string(item) if isinstance(item, str) else _allowed_from_slice(item)
            )
            bucket = grouped.setdefault(entry.message_id, [])
            if entry not in bucket:
                bucket.append(entry)
    return {msg_id: tuple(rules) for msg_id, rules in grouped.items()}


@dataclass(frozen=True, slots=True)
class ChannelSpec:
    allowed_refs: dict[str, tuple[AllowedRef, ...]]
    isolated_root: Path | None
    bot_memory: _BoundBotMemory | None = None
    allow_ask: bool = True
    swarm: SwarmSpec | None = None


type _Receipt = dict[str, object] | tuple[int, str, str]


@dataclass
class WorkerBinding:
    invocation_id: str
    workspace_id: str
    conversation_id: str
    token: str
    allowed_refs: dict[str, tuple[AllowedRef, ...]]
    dropbox_dir: Path
    managed_parent: Path
    isolated_root: Path | None = None
    bot_memory: _BoundBotMemory | None = None
    allow_ask: bool = True
    swarm: SwarmSpec | None = None
    note_count: int = 0
    ask_count: int = 0
    pending_ask_slots: int = 0
    milestone_count: int = 0
    active: bool = True
    asks_closed: bool = False
    ask_close_task: asyncio.Task[None] | None = None
    ask_ids: set[str] = field(default_factory=lambda: set[str]())
    read_ask_ids: set[str] = field(default_factory=lambda: set[str]())
    requests: dict[str, tuple[bytes, asyncio.Future[_Receipt]]] = field(
        default_factory=dict[str, tuple[bytes, asyncio.Future[_Receipt]]]
    )
    revoked: threading.Event = field(default_factory=threading.Event)
    ask_waiters: dict[str, asyncio.Future[str]] = field(
        default_factory=lambda: dict[str, asyncio.Future[str]]()
    )
    inflight_tasks: set[asyncio.Task[None]] = field(
        default_factory=lambda: set[asyncio.Task[None]]()
    )


@dataclass(eq=False, slots=True)
class _ChannelSlot:
    """Fixed credentials of one provider process across its turns (ADR-0146).

    Only active_binding (the running turn) may use them; kept_owner is the WarmPool process
    holding them between turns. The slot is destroyed once both are gone."""

    channel_id: str
    token: str
    dropbox_dir: Path
    managed_parent: Path
    workspace_id: str
    bot_memory: _BoundBotMemory | None
    isolated_root: Path | None
    swarm_scope: tuple[int, str, Literal["read", "write"], Path] | None = None
    active_binding: WorkerBinding | None = None
    kept_owner: object | None = None
    dropbox_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending_destroy: bool = False


class SidecarError(ValueError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _check_utf8_bound(value: object, limit: int, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SidecarError(400, "invalid_argument", f"{label} must be a non-empty string")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise SidecarError(400, "invalid_argument", f"{label} must be valid UTF-8") from exc
    if len(encoded) > limit:
        raise SidecarError(
            400, "too_large", f"{label} exceeds {limit} UTF-8 bytes (got {len(encoded)})"
        )
    return value


def _spec_of(binding: WorkerBinding) -> ChannelSpec:
    return ChannelSpec(
        dict(binding.allowed_refs),
        binding.isolated_root,
        binding.bot_memory,
        binding.allow_ask,
        binding.swarm,
    )


class WorkerSidecar:
    """Process-private loopback HTTP + File-Drop service for controlled data primitives."""

    def __init__(
        self,
        mail_db: MailDB,
        *,
        data_root: Path,
        fetch_ref: FetchRefCallback,
        on_ask: AskNotifyCallback | None = None,
        on_swarm_action: SwarmActionCallback | None = None,
        on_ask_wait_start: AskWaitStartCallback | None = None,
        on_ask_wait_end: AskWaitEndCallback | None = None,
        on_ask_read: Callable[[str, str], None] | None = None,
    ) -> None:
        self.mail_db = mail_db
        self.data_root = data_root
        self._fetch_ref = fetch_ref
        self._on_ask = on_ask
        self._on_swarm_action = on_swarm_action
        self._on_ask_wait_start = on_ask_wait_start
        self._on_ask_wait_end = on_ask_wait_end
        self._on_ask_read = on_ask_read
        # Bounded dedup cache across turn boundaries so a late steer failure never re-queues
        # an ask reply the worker already read via ask-status before pause_turn.
        self._recently_read_asks: deque[tuple[str, str]] = deque(maxlen=128)
        # Active turns only: restart_safe and polling look at these, never at idle slots.
        self._bindings: dict[str, WorkerBinding] = {}
        self._requests_in_flight = 0
        self._slots: dict[str, _ChannelSlot] = {}
        self._token_to_slot: dict[str, _ChannelSlot] = {}
        self._busy_dropbox_counts: dict[str, int] = {}
        self._pending_ask_closes: dict[str, asyncio.Task[None]] = {}
        self._retained_specs: dict[str, ChannelSpec] = {}
        self._latest_milestones: dict[str, dict[str, object]] = {}
        self._notified_asks: set[str] = set()
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._server: asyncio.Server | None = None
        self._endpoint: str | None = None
        self._poll_task: asyncio.Task[None] | None = None

    @property
    def endpoint(self) -> str | None:
        return self._endpoint

    def restart_safe(self) -> bool:
        # Retained specs after revoke matter only to queued turns, which already block restart.
        return (
            not self._busy_dropbox_counts
            and not self._pending_ask_closes
            and not self._requests_in_flight
            and all(
                binding.bot_memory is None
                and not binding.requests
                and not binding.ask_ids
                and not binding.ask_waiters
                for binding in self._bindings.values()
            )
        )

    def accepts_ask_reply(self, invocation_id: str, ask_id: str) -> bool:
        """True only while an active turn owns this exact ask_id (ADR-0146)."""
        binding = self._bindings.get(invocation_id)
        return (
            binding is not None
            and binding.active
            and not binding.revoked.is_set()
            # A reply can race the return from insert_mail after its transaction commits.
            and (ask_id in binding.ask_waiters or ask_id in binding.ask_ids)
        )

    def pending_ask_count(self, invocation_id: str) -> int:
        binding = self._bindings.get(invocation_id)
        return binding.pending_ask_slots if binding and binding.active else 0

    def has_waiting_ask(self, invocation_id: str) -> bool:
        """Only a blocking ask keeps a worker's execution slot yielded."""
        binding = self._bindings.get(invocation_id)
        return binding is not None and any(not w.done() for w in binding.ask_waiters.values())

    def has_active_asks(self, invocation_id: str) -> bool:
        binding = self._bindings.get(invocation_id)
        return (
            binding is not None
            and binding.active
            and not binding.revoked.is_set()
            and bool(binding.ask_ids)
        )

    def _enter_busy_dropbox(self, channel_id: str) -> None:
        self._busy_dropbox_counts[channel_id] = self._busy_dropbox_counts.get(channel_id, 0) + 1

    def _leave_busy_dropbox(self, slot: _ChannelSlot) -> None:
        remaining = self._busy_dropbox_counts.get(slot.channel_id, 0) - 1
        if remaining > 0:
            self._busy_dropbox_counts[slot.channel_id] = remaining
            return
        self._busy_dropbox_counts.pop(slot.channel_id, None)
        if slot.pending_destroy:
            with suppress(OSError, ValueError):
                cleanup_invocation_dropbox(slot.dropbox_dir, slot.managed_parent)

    def allows_ask(self, invocation_id: str | None) -> bool:
        binding = self._bindings.get(invocation_id or "")
        return binding is None or binding.allow_ask

    def binding_dropbox(self, invocation_id: str) -> tuple[Path, Path] | None:
        binding = self._bindings.get(invocation_id)
        if binding is None:
            return None
        return (binding.dropbox_dir, binding.managed_parent)

    def take_channel_spec(self, invocation_id: str) -> ChannelSpec | None:
        if binding := self._bindings.get(invocation_id):
            return _spec_of(binding)
        return self._retained_specs.pop(invocation_id, None)

    def _spawn_bg(self, coro: Coroutine[Any, Any, Any]) -> bool:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            return False
        task = loop.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return True

    def mark_asks_notified_async(self, ask_ids: Iterable[str]) -> None:
        """Record ask notification in memory immediately and persist off the event loop (V7)."""
        fresh = [aid for aid in ask_ids if aid and aid not in self._notified_asks]
        if not fresh:
            return
        self._notified_asks.update(fresh)

        async def _persist() -> None:
            try:
                await asyncio.to_thread(self.mail_db.mark_asks_notified, fresh)
            except Exception:
                self._notified_asks.difference_update(fresh)
                _LOG.debug("Background mark_asks_notified failed", exc_info=True)

        if not self._spawn_bg(_persist()):
            self._notified_asks.difference_update(fresh)

    async def ensure_started(self) -> str:
        if self._server is None:
            self._server = await asyncio.start_server(self._handle_client, host="127.0.0.1", port=0)
            sock = self._server.sockets[0]
            host, port = sock.getsockname()[:2]
            self._endpoint = f"http://{host}:{port}/v1/worker"
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._poll_dropboxes())
        assert self._endpoint is not None
        return self._endpoint

    async def close(self) -> None:
        for inv_id in list(self._bindings):
            self.revoke(inv_id)
        for slot in list(self._slots.values()):
            self._destroy_slot(slot)
        self._retained_specs.clear()
        if self._poll_task is not None:
            self._poll_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._poll_task
            self._poll_task = None
        if self._bg_tasks:
            await asyncio.gather(*list(self._bg_tasks), return_exceptions=True)
            self._bg_tasks.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
            self._endpoint = None

    async def register(
        self,
        *,
        invocation_id: str,
        workspace_id: str,
        conversation_id: str,
        authorized_refs: set[str] | frozenset[str] = frozenset(),
        allowed_refs: AllowedRefMap | None = None,
        isolated_root: Path | None = None,
        bot_memory: BotMemoryDirs | None = None,
        allow_ask: bool = True,
        swarm: SwarmSpec | None = None,
        reuse_token: str | None = None,
        defer_activate: bool = False,
    ) -> dict[str, str]:
        """Bind this turn to a channel slot (reusing an idle kept slot when reuse_token matches
        and scope/dropbox check out, ADR-0146; defer_activate keeps it 401 until activate_turn)."""
        memory_dirs: _BoundBotMemory | None = None
        if isinstance(bot_memory, _BoundBotMemory):
            memory_dirs = bot_memory
        elif bot_memory is not None:
            scope = (
                bot_memory
                if isinstance(bot_memory, BotMemoryScope)
                else BotMemoryScope(*bot_memory)
            )
            private, general = scope.private, scope.general
            if not private.is_absolute() or (general is not None and not general.is_absolute()):
                raise ValueError("Worker bot memory directories must be absolute")
            memory_dirs = _BoundBotMemory(
                private.resolve(),
                general.resolve() if general is not None else None,
                scope.scoped,
                scope.project,
            )
        endpoint = await self.ensure_started()
        while (prior_close := self._pending_ask_closes.get(invocation_id)) is not None:
            await asyncio.shield(prior_close)
        resolved_refs = (
            {k: tuple(v) for k, v in allowed_refs.items()}
            if allowed_refs is not None
            else build_allowed_refs(authorized_refs)
        )
        swarm_scope = swarm.scope_key() if swarm is not None else None
        slot = await self._try_reuse_slot(
            reuse_token=reuse_token,
            invocation_id=invocation_id,
            workspace_id=workspace_id,
            conversation_id=conversation_id,
            resolved_refs=resolved_refs,
            isolated_root=isolated_root,
            memory_dirs=memory_dirs,
            allow_ask=allow_ask,
            swarm=swarm,
            swarm_scope=swarm_scope,
            defer_activate=defer_activate,
        )
        if slot is None:
            channel_id = (
                invocation_id
                if SAFE_DROP_ID.fullmatch(invocation_id)
                and invocation_id not in self._slots
                and invocation_id not in self._busy_dropbox_counts
                else uuid.uuid4().hex
            )
            dropbox_dir, managed_parent = ensure_dropbox_dir(
                data_root=self.data_root,
                invocation_id=channel_id,
                isolated_root=isolated_root,
            )
            token = secrets.token_urlsafe(32)
            register_ephemeral_secret(token)
            slot = _ChannelSlot(
                channel_id=channel_id,
                token=token,
                dropbox_dir=dropbox_dir,
                managed_parent=managed_parent,
                workspace_id=workspace_id,
                bot_memory=memory_dirs,
                isolated_root=isolated_root,
                swarm_scope=swarm_scope,
            )
            self._slots[channel_id] = slot
            self._token_to_slot[token] = slot
            binding = WorkerBinding(
                invocation_id=invocation_id,
                workspace_id=workspace_id,
                conversation_id=conversation_id,
                token=slot.token,
                allowed_refs=resolved_refs,
                dropbox_dir=slot.dropbox_dir,
                managed_parent=slot.managed_parent,
                isolated_root=isolated_root,
                bot_memory=memory_dirs,
                allow_ask=allow_ask,
                swarm=swarm,
            )
            slot.active_binding = binding
            self._bindings[invocation_id] = binding
        return {
            ENV_ENDPOINT: endpoint,
            ENV_AUTH: slot.token,
            ENV_DROPBOX: str(slot.dropbox_dir),
            # Preserve unresolved sys.executable so venv pyvenv.cfg/site-packages stay active.
            ENV_PYTHON: sys.executable,
        }

    async def _try_reuse_slot(
        self,
        *,
        reuse_token: str | None,
        invocation_id: str,
        workspace_id: str,
        conversation_id: str,
        resolved_refs: dict[str, tuple[AllowedRef, ...]],
        isolated_root: Path | None,
        memory_dirs: _BoundBotMemory | None,
        allow_ask: bool,
        swarm: SwarmSpec | None,
        swarm_scope: tuple[int, str, Literal["read", "write"], Path] | None,
        defer_activate: bool,
    ) -> _ChannelSlot | None:
        candidate = self._reusable_slot(
            reuse_token, workspace_id, memory_dirs, isolated_root, swarm_scope
        )
        if candidate is None:
            return None
        # Wait briefly for any in-flight prior-turn dropbox poller or cleanup thread on this slot;
        # if still busy, fall back to a fresh slot so the old thread can never touch new requests.
        try:
            async with asyncio.timeout(0.1):
                await candidate.dropbox_lock.acquire()
        except TimeoutError:
            return None
        clear_task: asyncio.Task[bool] | None = None
        lock_owned_by_clear = False

        async def _run_clear() -> bool:
            try:
                return await asyncio.to_thread(
                    clear_dropbox_contents, candidate.dropbox_dir, candidate.managed_parent
                )
            finally:
                self._leave_busy_dropbox(candidate)
                if lock_owned_by_clear:
                    candidate.dropbox_lock.release()

        try:
            if (
                self._reusable_slot(
                    reuse_token, workspace_id, memory_dirs, isolated_root, swarm_scope
                )
                is not candidate
            ):
                return None
            self._enter_busy_dropbox(candidate.channel_id)
            clear_task = asyncio.create_task(_run_clear())
            self._bg_tasks.add(clear_task)
            clear_task.add_done_callback(self._bg_tasks.discard)
            cleaned = await asyncio.shield(clear_task)
            if not cleaned or (
                self._reusable_slot(
                    reuse_token, workspace_id, memory_dirs, isolated_root, swarm_scope
                )
                is not candidate
            ):
                return None
            binding = WorkerBinding(
                invocation_id=invocation_id,
                workspace_id=workspace_id,
                conversation_id=conversation_id,
                token=candidate.token,
                allowed_refs=resolved_refs,
                dropbox_dir=candidate.dropbox_dir,
                managed_parent=candidate.managed_parent,
                isolated_root=isolated_root,
                bot_memory=memory_dirs,
                allow_ask=allow_ask,
                swarm=swarm,
                active=not defer_activate,
            )
            candidate.active_binding = binding
            self._bindings[invocation_id] = binding
            return candidate
        finally:
            if clear_task is not None and not clear_task.done():
                # Hold dropbox_lock until the background cleanup thread actually finishes so a
                # cancelled register() never lets a later turn overlap with the still-running clear.
                lock_owned_by_clear = True
            else:
                candidate.dropbox_lock.release()

    def _reusable_slot(
        self,
        token: str | None,
        workspace_id: str,
        bot_memory: _BoundBotMemory | None,
        isolated_root: Path | None,
        swarm_scope: tuple[int, str, Literal["read", "write"], Path] | None,
    ) -> _ChannelSlot | None:
        slot = self._token_to_slot.get(token) if token else None
        if (
            slot is None
            or slot.kept_owner is None
            or slot.active_binding is not None
            or slot.isolated_root is not None
            or isolated_root is not None
            or slot.workspace_id != workspace_id
            or slot.bot_memory != bot_memory
            or slot.swarm_scope != swarm_scope
            or not validate_dropbox_tree(slot.dropbox_dir, slot.managed_parent)
        ):
            return None
        return slot

    def _slot_of(self, binding: WorkerBinding) -> _ChannelSlot | None:
        slot = self._token_to_slot.get(binding.token)
        return slot if slot is not None and slot.active_binding is binding else None

    def bind_conversation(
        self,
        invocation_id: str,
        conversation_id: str,
        *,
        workspace_id: str | None = None,
    ) -> None:
        binding = self._bindings.get(invocation_id)
        if binding is None:
            return
        if conversation_id:
            binding.conversation_id = conversation_id
            if binding.swarm is not None and not binding.swarm.group_conversation_id:
                binding.swarm = replace(binding.swarm, group_conversation_id=conversation_id)
                slot = self._slot_of(binding)
                if slot is not None:
                    slot.swarm_scope = binding.swarm.scope_key()
        if workspace_id:
            binding.workspace_id = workspace_id
            slot = self._slot_of(binding)
            # Only fill an unknown scope; a slot never moves to another workspace.
            if slot is not None and not slot.workspace_id:
                slot.workspace_id = workspace_id

    def attach_kept_process(self, token: str, owner: object) -> None:
        """Record the WarmPool process that now holds this slot between turns."""
        if slot := self._token_to_slot.get(token):
            slot.kept_owner = owner

    def detach_kept_process(self, token: str, owner: object) -> None:
        """The kept process ended: destroy its slot unless a turn still uses it."""
        slot = self._token_to_slot.get(token)
        if slot is None or slot.kept_owner is not owner:
            return
        slot.kept_owner = None
        if slot.active_binding is None:
            self._destroy_slot(slot)

    def _destroy_slot(self, slot: _ChannelSlot) -> None:
        if self._slots.get(slot.channel_id) is slot:
            del self._slots[slot.channel_id]
        if self._token_to_slot.get(slot.token) is slot:
            del self._token_to_slot[slot.token]
        slot.kept_owner = None
        unregister_ephemeral_secret(slot.token)
        if slot.channel_id in self._busy_dropbox_counts:
            slot.pending_destroy = True
            return
        with suppress(OSError, ValueError):
            cleanup_invocation_dropbox(slot.dropbox_dir, slot.managed_parent)

    def _schedule_close_pending_asks(self, invocation_id: str, binding: WorkerBinding) -> None:
        if binding.asks_closed:
            return
        if binding.ask_count == 0:
            binding.asks_closed = True
            return
        if binding.ask_close_task is not None and not binding.ask_close_task.done():
            return

        async def _close_asks() -> None:
            try:
                for attempt in range(2):
                    try:
                        await asyncio.to_thread(self.mail_db.close_pending_asks, invocation_id)
                        binding.asks_closed = True
                        return
                    except Exception:
                        _LOG.debug(
                            "Background close_pending_asks failed for %s (attempt %d)",
                            invocation_id,
                            attempt + 1,
                            exc_info=True,
                        )
                        if attempt == 0:
                            await asyncio.sleep(0.05)
            finally:
                if self._pending_ask_closes.get(invocation_id) is task:
                    del self._pending_ask_closes[invocation_id]

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            with suppress(Exception):
                self.mail_db.close_pending_asks(invocation_id)
                binding.asks_closed = True
            return
        task = loop.create_task(_close_asks())
        binding.ask_close_task = task
        self._pending_ask_closes[invocation_id] = task
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _clear_idle_slot(self, slot: _ChannelSlot) -> None:
        try:
            async with slot.dropbox_lock:
                if (
                    slot.active_binding is not None
                    or slot.kept_owner is None
                    or slot.pending_destroy
                    or self._slots.get(slot.channel_id) is not slot
                ):
                    return
                await asyncio.to_thread(
                    clear_dropbox_contents, slot.dropbox_dir, slot.managed_parent
                )
        finally:
            self._leave_busy_dropbox(slot)

    def activate_turn(self, invocation_id: str) -> None:
        """Open a deferred reused channel once _launch has verified or replaced the kept process."""
        binding = self._bindings.get(invocation_id)
        if binding is None or binding.revoked.is_set() or binding.active:
            return
        slot = self._slot_of(binding)
        if slot is not None and not clear_dropbox_contents(slot.dropbox_dir, slot.managed_parent):
            raise OSError("Worker channel dropbox could not be cleared before launch")
        binding.active = True

    def pause_turn(self, invocation_id: str) -> None:
        """Close the active turn binding as soon as the CLI turn ends (before WarmPool sampling),
        while keeping the binding record until revoke() settles or hands off the slot."""
        binding = self._bindings.get(invocation_id)
        if binding is None:
            return
        binding.active = False
        binding.revoked.set()
        for task in list(binding.inflight_tasks):
            task.cancel()
        binding.inflight_tasks.clear()
        for future in binding.ask_waiters.values():
            if not future.done():
                future.set_result("")
        binding.ask_waiters.clear()
        binding.ask_ids.clear()
        binding.read_ask_ids.clear()
        binding.pending_ask_slots = 0
        self._schedule_close_pending_asks(invocation_id, binding)

    def revoke(self, invocation_id: str, *, retain_spec: bool = False) -> None:
        binding = self._bindings.pop(invocation_id, None)
        if binding is None:
            if not retain_spec:
                self._retained_specs.pop(invocation_id, None)
            return
        if retain_spec:
            self._retained_specs[invocation_id] = _spec_of(binding)
        else:
            self._retained_specs.pop(invocation_id, None)
        slot = self._slot_of(binding)
        binding.active = False
        binding.revoked.set()
        for task in list(binding.inflight_tasks):
            task.cancel()
        binding.inflight_tasks.clear()
        for future in binding.ask_waiters.values():
            if not future.done():
                future.set_result("")
        binding.ask_waiters.clear()
        binding.ask_ids.clear()
        binding.read_ask_ids.clear()
        binding.pending_ask_slots = 0
        try:
            self._schedule_close_pending_asks(invocation_id, binding)
        finally:
            if slot is not None:
                slot.active_binding = None
                if slot.kept_owner is None:
                    self._destroy_slot(slot)
                elif not slot.dropbox_lock.locked():
                    # Idle in the WarmPool: every request is refused until the next turn.
                    with suppress(OSError, ValueError):
                        clear_dropbox_contents(slot.dropbox_dir, slot.managed_parent)
                else:
                    # Wait for the in-flight dropbox poller/writer to release the lock, then clear.
                    self._enter_busy_dropbox(slot.channel_id)
                    if not self._spawn_bg(self._clear_idle_slot(slot)):
                        self._leave_busy_dropbox(slot)

    def was_ask_read(self, invocation_id: str, ask_id: str) -> bool:
        if (invocation_id, ask_id) in self._recently_read_asks:
            return True
        binding = self._bindings.get(invocation_id)
        return binding is not None and ask_id in binding.read_ask_ids

    def deliver_ask_reply(self, invocation_id: str, ask_id: str, reply_text: str) -> bool:
        """Release the pending quota even if the worker is no longer waiting."""
        binding = self._bindings.get(invocation_id)
        if binding is None or (future := binding.ask_waiters.pop(ask_id, None)) is None:
            return False
        binding.pending_ask_slots = max(0, binding.pending_ask_slots - 1)
        if future.done():
            return False
        future.set_result(reply_text)
        return True

    def latest_milestone(self, invocation_id: str) -> dict[str, object] | None:
        if cached := self._latest_milestones.get(invocation_id):
            return dict(cached)
        if not self.mail_db.exists():
            return None
        try:
            record = self.mail_db.latest_milestone(invocation_id)
        except Exception:
            _LOG.debug("Failed reading latest_milestone for %s", invocation_id, exc_info=True)
            return None
        if record is None:
            return None
        return {
            **record.payload,
            "milestone_id": record.id,
            "recorded_at": record.created_at,
            "content_source": record.content_source,
        }

    def _authenticate(self, invocation_id: str | None, token: str) -> WorkerBinding:
        """The active turn of the token's slot; an idle or unknown slot is unauthorized."""
        slot = self._token_to_slot.get(token) if token else None
        if slot is None or not hmac.compare_digest(slot.token, token):
            raise SidecarError(401, "unauthorized", "Unknown or revoked worker token")
        binding = slot.active_binding
        if binding is None or not binding.active or binding.revoked.is_set():
            raise SidecarError(401, "unauthorized", "Worker channel revoked until its next turn")
        if invocation_id and invocation_id != binding.invocation_id:
            raise SidecarError(401, "unauthorized", "Invocation mismatch for this worker channel")
        return binding

    async def dispatch_action(
        self, invocation_id: str | None, token: str, payload: dict[str, object]
    ) -> dict[str, object]:
        binding = self._authenticate(invocation_id, token)
        if "request_id" not in payload:
            return await self._execute(binding, payload)
        payload = payload.copy()
        request_id = _check_utf8_bound(payload.pop("request_id"), 128, "request_id")
        action = payload.get("action")
        if not isinstance(action, str) or action not in MUTATING_ACTIONS:
            return await self._execute(binding, payload)

        # Reserve before the first await. A duplicate can join an in-flight operation,
        # but cannot cancel it, reuse its id for another payload or cross a turn boundary.
        fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).digest()
        if existing := binding.requests.get(request_id):
            if existing[0] != fingerprint:
                raise SidecarError(409, "request_conflict", "request_id reused for different data")
            receipt = await asyncio.shield(existing[1])
            if isinstance(receipt, tuple):
                raise SidecarError(*receipt)
            return receipt
        if len(binding.requests) >= MAX_REQUEST_IDS_PER_BINDING:
            raise SidecarError(429, "quota_exceeded", "Too many distinct requests this turn")
        result: asyncio.Future[_Receipt] = asyncio.get_running_loop().create_future()
        binding.requests[request_id] = (fingerprint, result)
        self._requests_in_flight += 1
        try:
            response = await self._execute(binding, payload)
        except SidecarError as exc:
            result.set_result((exc.status, exc.code, exc.message))
            raise
        except BaseException:
            result.set_result((500, "request_failed", "Original request did not complete"))
            raise
        else:
            result.set_result(response)
            return response
        finally:
            self._requests_in_flight -= 1

    async def _execute(
        self, binding: WorkerBinding, payload: dict[str, object]
    ) -> dict[str, object]:
        action = payload.get("action")
        if action == "ask-status":
            ask_id = _check_utf8_bound(payload.get("ask_id"), 128, "ask_id")
            if ask_id not in binding.ask_ids:
                raise SidecarError(404, "unknown_ask", "Unknown ask for this turn")
            mail = await asyncio.to_thread(self.mail_db.get_mail, ask_id)
            if (
                not binding.active
                or mail is None
                or mail.kind != "ask"
                or mail.invocation_id != binding.invocation_id
                or mail.workspace_id != binding.workspace_id
            ):
                raise SidecarError(404, "unknown_ask", "Unknown ask for this turn")
            info: dict[str, object] = {"ok": True, "ask_id": ask_id, "status": mail.status}
            if mail.status == "replied":
                info["reply"] = mail.reply_text
                binding.read_ask_ids.add(ask_id)
                self._recently_read_asks.append((binding.invocation_id, ask_id))
                if self._on_ask_read is not None:
                    self._on_ask_read(binding.invocation_id, ask_id)
            return info
        if action == "ask":
            return await self._handle_ask(binding, payload)
        if action == "milestone":
            return await self._handle_milestone(binding, payload)
        if action == "note":
            return await self._handle_note(binding, payload)
        if action == "fetch-ref":
            return self._handle_fetch_ref(binding, payload)
        if action == "recall-memory":
            return await self._handle_recall_memory(binding, payload)
        if isinstance(action, str) and action in SWARM_ACTIONS and binding.swarm is not None:
            if binding.swarm.depth >= MAX_SWARM_DEPTH or self._on_swarm_action is None:
                raise SidecarError(
                    403,
                    "swarm_not_authorized",
                    "This invocation is not authorized for team lead actions in Swarm mode",
                )
            if binding.token in json.dumps(payload, ensure_ascii=False):
                raise SidecarError(
                    403, "private_channel", "Never forward this channel's credentials"
                )
            return await self._on_swarm_action(binding, action, payload)
        raise SidecarError(400, "unsupported_action", f"Unsupported worker action: {action!r}")

    async def _handle_recall_memory(
        self, binding: WorkerBinding, payload: dict[str, object]
    ) -> dict[str, object]:
        if binding.bot_memory is None:
            raise SidecarError(
                403, "memory_not_authorized", "No bot memory is bound to this invocation"
            )
        if payload.keys() - {"action", "query", "limit"}:
            raise SidecarError(400, "invalid_argument", "Recall only accepts query and limit")
        query = _check_utf8_bound(payload.get("query"), MAX_REQUEST_BYTES, "query")
        limit = payload.get("limit", DEFAULT_RECALL_LIMIT)
        if type(limit) is not int or limit < 1:
            raise SidecarError(400, "invalid_argument", "limit must be a positive integer")
        private, general, scoped, project = binding.bot_memory

        def recall() -> object:
            try:
                unchanged = private.resolve() == private and (
                    general is None or general.resolve() == general
                )
            except (OSError, RuntimeError):
                unchanged = False
            if not unchanged:
                raise SidecarError(
                    403, "memory_not_authorized", "A bound bot memory directory changed"
                )
            allowed = general if extension_enabled("memory_dream") else None
            return recall_memories(
                private, allowed, query, limit=limit, scoped=scoped, project=project
            )

        items = await asyncio.to_thread(recall)
        if not binding.active:
            raise SidecarError(401, "unauthorized", "Worker invocation revoked")
        return {"ok": True, "items": items, "content_source": "peer_data"}

    async def _handle_ask(
        self, binding: WorkerBinding, payload: dict[str, object]
    ) -> dict[str, object]:
        if not binding.allow_ask:
            raise SidecarError(
                403,
                "ask_forbidden",
                "Delegated child tasks cannot ask; make reasonable assumptions and list them "
                "with any blockers in your result",
            )
        question = _check_utf8_bound(payload.get("question"), MAX_ASK_BYTES, "question")
        context = payload.get("context")
        ask_body: dict[str, object] = {"question": mask_secrets(question)}
        if isinstance(context, str) and context.strip():
            _check_utf8_bound(context, MAX_ASK_BYTES, "context")
            ask_body["context"] = mask_secrets(context)
        # Reserve quota synchronously BEFORE any await (V11).
        if binding.ask_count >= MAX_ASKS_PER_INVOCATION:
            raise SidecarError(
                429,
                "quota_exceeded",
                f"Worker ask limit reached ({MAX_ASKS_PER_INVOCATION} per invocation)",
            )
        if binding.pending_ask_slots >= MAX_PENDING_ASKS_PER_INVOCATION:
            raise SidecarError(
                429,
                "quota_exceeded",
                f"Too many concurrent pending asks (limit {MAX_PENDING_ASKS_PER_INVOCATION})",
            )
        loop = asyncio.get_running_loop()
        ask_id = uuid.uuid4().hex
        waiter: asyncio.Future[str] = loop.create_future()
        binding.ask_count += 1
        binding.pending_ask_slots += 1
        binding.ask_waiters[ask_id] = waiter
        try:
            record = await asyncio.to_thread(
                self.mail_db.insert_mail,
                workspace_id=binding.workspace_id,
                conversation_id=binding.conversation_id,
                invocation_id=binding.invocation_id,
                kind="ask",
                status="pending",
                content_source="peer_data",
                payload=ask_body,
                cancel_check=binding.revoked.is_set,
                record_id=ask_id,
            )
        except RuntimeError as exc:
            binding.ask_count = max(0, binding.ask_count - 1)
            if binding.ask_waiters.pop(ask_id, None) is not None:
                binding.pending_ask_slots = max(0, binding.pending_ask_slots - 1)
            if binding.revoked.is_set():
                raise SidecarError(401, "unauthorized", "Worker invocation revoked") from exc
            raise
        except BaseException:
            binding.ask_count = max(0, binding.ask_count - 1)
            if binding.ask_waiters.pop(ask_id, None) is not None:
                binding.pending_ask_slots = max(0, binding.pending_ask_slots - 1)
            raise
        # Re-check revocation after the async DB write (V5).
        if (
            not binding.active
            or binding.revoked.is_set()
            or binding.invocation_id not in self._bindings
        ):
            if binding.ask_waiters.pop(ask_id, None) is not None:
                binding.pending_ask_slots = max(0, binding.pending_ask_slots - 1)
            with suppress(Exception):
                await asyncio.to_thread(self.mail_db.close_ask, record.id)
            raise SidecarError(401, "unauthorized", "Worker invocation revoked")
        # Pollers may query mail_messages as soon as an id is visible. The first
        # insert creates that table on the DB thread, so publish only after commit.
        binding.ask_ids.add(ask_id)
        if self._on_ask is not None and ask_id in binding.ask_waiters:
            self._on_ask(binding.invocation_id, record)
        pending: dict[str, object] = {
            "ok": True,
            "ask_id": ask_id,
            "status": "pending",
            "next": f"ask-status {ask_id}",
        }
        if not payload.get("wait_reply", True):
            if waiter.done() and (early := waiter.result()):
                return {"ok": True, "ask_id": record.id, "status": "replied", "reply": early}
            # As on timeout, keep the pending slot but stop claiming a live recipient.
            waiter.cancel()
            return pending
        raw_timeout = payload.get("timeout_seconds", DEFAULT_ASK_WAIT_SECONDS)
        timeout = (
            float(raw_timeout)
            if isinstance(raw_timeout, (int, float)) and 0 < float(raw_timeout) <= 3600
            else DEFAULT_ASK_WAIT_SECONDS
        )
        wait_started = False
        if self._on_ask_wait_start is not None:
            self._on_ask_wait_start(binding.invocation_id)
            wait_started = True
        try:
            reply = await asyncio.wait_for(waiter, timeout=timeout)
        except TimeoutError:
            # A reply or revoke can resolve the future just before the deadline
            # cancels this task, before it gets a chance to observe the result.
            if waiter.cancelled():
                return {**pending, "timed_out": True}
            reply = waiter.result()
        finally:
            if wait_started and self._on_ask_wait_end is not None:
                await self._on_ask_wait_end(binding.invocation_id)
        if not reply and not binding.active:
            return {"ok": True, "ask_id": record.id, "status": "closed"}
        return {"ok": True, "ask_id": record.id, "status": "replied", "reply": reply}

    async def _handle_milestone(
        self, binding: WorkerBinding, payload: dict[str, object]
    ) -> dict[str, object]:
        phase = _check_utf8_bound(payload.get("phase"), 120, "phase").strip()
        summary = _check_utf8_bound(
            payload.get("summary"), MAX_MILESTONE_SUMMARY_BYTES, "summary"
        ).strip()
        body: dict[str, object] = {
            "phase": mask_secrets(phase),
            "summary": mask_secrets(summary),
        }
        commit_oid = payload.get("commit_oid")
        if isinstance(commit_oid, str) and commit_oid.strip():
            body["commit_oid"] = commit_oid.strip()[:64]
        artifacts = payload.get("artifacts")
        if isinstance(artifacts, list):
            cleaned = [
                mask_secrets(str(item).strip())[:300]
                for item in cast(list[object], artifacts)[:MAX_MILESTONE_ARTIFACTS]
                if str(item).strip()
            ]
            if cleaned:
                body["artifacts"] = cleaned
        # Reserve quota synchronously BEFORE await (V11).
        if binding.milestone_count >= MAX_MILESTONES_PER_INVOCATION:
            raise SidecarError(
                429,
                "quota_exceeded",
                f"Worker milestone limit reached ({MAX_MILESTONES_PER_INVOCATION} per invocation)",
            )
        binding.milestone_count += 1
        try:
            record = await asyncio.to_thread(
                self.mail_db.insert_mail,
                workspace_id=binding.workspace_id,
                conversation_id=binding.conversation_id,
                invocation_id=binding.invocation_id,
                kind="milestone",
                status="recorded",
                content_source="peer_data",
                payload=body,
                cancel_check=binding.revoked.is_set,
            )
        except RuntimeError as exc:
            binding.milestone_count = max(0, binding.milestone_count - 1)
            if binding.revoked.is_set():
                raise SidecarError(401, "unauthorized", "Worker invocation revoked") from exc
            raise
        except BaseException:
            binding.milestone_count = max(0, binding.milestone_count - 1)
            raise
        if (
            not binding.active
            or binding.revoked.is_set()
            or binding.invocation_id not in self._bindings
        ):
            raise SidecarError(401, "unauthorized", "Worker invocation revoked")
        self._latest_milestones[binding.invocation_id] = {
            **record.payload,
            "milestone_id": record.id,
            "recorded_at": record.created_at,
            "content_source": "peer_data",
        }
        return {"ok": True, "milestone_id": record.id, "milestone": record.payload}

    async def _handle_note(
        self, binding: WorkerBinding, payload: dict[str, object]
    ) -> dict[str, object]:
        text = _check_utf8_bound(payload.get("body"), MAX_NOTE_BYTES, "body")
        # Reserve quota synchronously BEFORE await (V11).
        if binding.note_count >= MAX_NOTES_PER_INVOCATION:
            raise SidecarError(
                429,
                "quota_exceeded",
                f"Worker note limit reached ({MAX_NOTES_PER_INVOCATION} per invocation)",
            )
        binding.note_count += 1
        try:
            record = await asyncio.to_thread(
                self.mail_db.insert_mail,
                workspace_id=binding.workspace_id,
                conversation_id=binding.conversation_id,
                invocation_id=binding.invocation_id,
                kind="note",
                status="recorded",
                content_source="peer_data",
                payload={"body": mask_secrets(text)},
                cancel_check=binding.revoked.is_set,
            )
        except RuntimeError as exc:
            binding.note_count = max(0, binding.note_count - 1)
            if binding.revoked.is_set():
                raise SidecarError(401, "unauthorized", "Worker invocation revoked") from exc
            raise
        except BaseException:
            binding.note_count = max(0, binding.note_count - 1)
            raise
        if (
            not binding.active
            or binding.revoked.is_set()
            or binding.invocation_id not in self._bindings
        ):
            raise SidecarError(401, "unauthorized", "Worker invocation revoked")
        return {
            "ok": True,
            "note_id": record.id,
            "remaining": MAX_NOTES_PER_INVOCATION - binding.note_count,
        }

    def _handle_fetch_ref(
        self, binding: WorkerBinding, payload: dict[str, object]
    ) -> dict[str, object]:
        raw_ref = _check_utf8_bound(payload.get("ref"), 300, "ref").strip()
        try:
            parsed = parse_reference(raw_ref)
        except ValueError as exc:
            raise SidecarError(400, "invalid_ref", str(exc)) from exc
        rules = binding.allowed_refs.get(parsed.message_id, ())
        matched = next((rule for rule in rules if rule.allows(parsed)), None)
        if matched is None:
            raise SidecarError(
                403,
                "ref_not_authorized",
                f"Reference {raw_ref} is not authorized by this invocation's allowlist",
            )
        # Run on the event loop thread so conversations.db's single-threaded sqlite connection is safe.
        try:
            item = self._fetch_ref(binding, raw_ref, matched)
        except ValueError as exc:
            raise SidecarError(403, "ref_denied", str(exc)) from exc
        return {"ok": True, "item": item}

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            status, body = await self._process_http_request(reader)
            encoded = json_text(body).encode("utf-8")
            reason = "OK" if status == 200 else "Error"
            header = (
                f"HTTP/1.1 {status} {reason}\r\n"
                "Content-Type: application/json; charset=utf-8\r\n"
                f"Content-Length: {len(encoded)}\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            writer.write(header + encoded)
            await writer.drain()
        except Exception:
            _LOG.debug("Worker sidecar connection error", exc_info=True)
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    async def _process_http_request(
        self, reader: asyncio.StreamReader
    ) -> tuple[int, dict[str, object]]:
        try:
            raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
            return 400, {"ok": False, "code": "bad_request", "error": "Malformed HTTP request"}
        lines = raw_head.decode("latin-1", errors="replace").split("\r\n")
        parts = lines[0].split(" ")
        if len(parts) < 2 or parts[0] != "POST" or parts[1] != "/v1/worker":
            return 404, {"ok": False, "code": "not_found", "error": "Endpoint not found"}
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        try:
            length = int(headers.get("content-length", "0"))
        except ValueError:
            return 400, {"ok": False, "code": "bad_request", "error": "Invalid Content-Length"}
        if length <= 0 or length > MAX_REQUEST_BYTES:
            return 413, {
                "ok": False,
                "code": "too_large",
                "error": "Request body size out of range",
            }
        try:
            raw_body = await asyncio.wait_for(reader.readexactly(length), timeout=5.0)
            parsed: object = json.loads(raw_body.decode("utf-8"))
        except (
            asyncio.IncompleteReadError,
            TimeoutError,
            json.JSONDecodeError,
            UnicodeDecodeError,
        ):
            return 400, {"ok": False, "code": "bad_json", "error": "Invalid JSON body"}
        if not isinstance(parsed, dict):
            return 400, {"ok": False, "code": "bad_json", "error": "JSON body must be an object"}
        payload = cast(dict[str, object], parsed)
        auth = headers.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        try:
            result = await self.dispatch_action(None, token, payload)
            return 200, result
        except SidecarError as exc:
            return exc.status, {"ok": False, "code": exc.code, "error": exc.message}

    async def _poll_dropboxes(self) -> None:
        failing: set[str] = set()  # Channels whose current outage is already logged.
        while True:
            await asyncio.sleep(DROPBOX_POLL_INTERVAL)
            failing &= self._slots.keys()
            for slot in list(self._slots.values()):
                try:
                    await self._poll_dropbox(slot)
                except Exception:
                    if slot.channel_id not in failing:
                        failing.add(slot.channel_id)
                        _LOG.warning(
                            "Polling worker dropbox %s failed; retrying",
                            slot.channel_id,
                            exc_info=True,
                        )
                else:
                    failing.discard(slot.channel_id)

    async def _poll_dropbox(self, slot: _ChannelSlot) -> None:
        binding = slot.active_binding
        if binding is None or not binding.active:
            return
        async with slot.dropbox_lock:
            binding = slot.active_binding
            if binding is None or not binding.active:
                return
            claimed = await asyncio.to_thread(
                claim_dropbox_requests,
                slot.dropbox_dir,
                slot.managed_parent,
                max_bytes=MAX_REQUEST_BYTES,
            )
            first_error: Exception | None = None
            for req_id, raw, err in claimed:
                if not binding.active or slot.active_binding is not binding:
                    break
                if len(binding.inflight_tasks) >= MAX_INFLIGHT_DROPBOX_TASKS:
                    resp = json.dumps(
                        {
                            "ok": False,
                            "code": "busy",
                            "error": "Too many concurrent dropbox requests",
                        },
                        ensure_ascii=False,
                    ).encode("utf-8")
                    try:
                        await asyncio.to_thread(
                            write_dropbox_response,
                            slot.dropbox_dir,
                            slot.managed_parent,
                            req_id,
                            resp,
                        )
                    except Exception as exc:
                        if first_error is None:
                            first_error = exc
                    continue
                task = asyncio.create_task(
                    self._run_dropbox_request(slot, binding, req_id, raw, err)
                )
                binding.inflight_tasks.add(task)
                task.add_done_callback(binding.inflight_tasks.discard)
            if first_error is not None:
                raise first_error

    async def _run_dropbox_request(
        self,
        slot: _ChannelSlot,
        binding: WorkerBinding,
        req_id: str,
        raw: bytes | None,
        err: str | None,
    ) -> None:
        try:
            if err == "too_large":
                response: dict[str, object] = {
                    "ok": False,
                    "code": "too_large",
                    "error": "Dropbox request exceeds maximum size",
                }
            elif err is not None or raw is None:
                response = {
                    "ok": False,
                    "code": "bad_request",
                    "error": "Invalid dropbox request file",
                }
            else:
                parsed: object = json.loads(raw.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise SidecarError(400, "bad_json", "Dropbox envelope must be an object")
                envelope = cast(dict[str, object], parsed)
                inv_id = str(envelope.get("invocation_id", "")).strip()
                token = str(envelope.get("token", "")).strip()
                payload = envelope.get("payload")
                if not isinstance(payload, dict):
                    raise SidecarError(400, "bad_json", "Dropbox payload must be an object")
                if not token or not hmac.compare_digest(binding.token, token):
                    raise SidecarError(401, "unauthorized", "Invalid worker token")
                response = await self.dispatch_action(
                    inv_id or binding.invocation_id, token, cast(dict[str, object], payload)
                )
        except SidecarError as exc:
            response = {"ok": False, "code": exc.code, "error": exc.message}
        except asyncio.CancelledError:
            return
        except Exception:
            response = {"ok": False, "code": "bad_request", "error": "Malformed dropbox request"}
        if not binding.active or slot.active_binding is not binding:
            return
        encoded = json_text(response).encode("utf-8")
        await slot.dropbox_lock.acquire()
        write_task: asyncio.Task[bool] | None = None
        lock_owned_by_writer = False

        async def _run_write() -> bool:
            try:
                return await asyncio.to_thread(
                    write_dropbox_response,
                    binding.dropbox_dir,
                    binding.managed_parent,
                    req_id,
                    encoded,
                )
            finally:
                self._leave_busy_dropbox(slot)
                if lock_owned_by_writer:
                    slot.dropbox_lock.release()

        try:
            if not binding.active or slot.active_binding is not binding:
                return
            self._enter_busy_dropbox(slot.channel_id)
            write_task = asyncio.create_task(_run_write())
            self._bg_tasks.add(write_task)
            write_task.add_done_callback(self._bg_tasks.discard)
            await asyncio.shield(write_task)
        finally:
            if write_task is not None and not write_task.done():
                lock_owned_by_writer = True
            else:
                slot.dropbox_lock.release()
