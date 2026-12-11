"""Process-private thin Sidecar loopback server + sandbox File-Drop poller (ADR-0143)."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import secrets
import sys
import threading
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, NamedTuple, cast

from agentnave.bot_memory import DEFAULT_RECALL_LIMIT, recall_memories
from agentnave.bots import (
    MAX_PROPOSE_PERSONA_BYTES,
    validate_short_text,
    validate_slug,
)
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
from agentnave.native_prompts import (
    mask_secrets,
    register_ephemeral_secret,
    unregister_ephemeral_secret,
)
from agentnave.transport.references import ForwardSliceSpec, Reference, parse_reference

_LOG = logging.getLogger(__name__)

MAX_REQUEST_BYTES = 32 * 1024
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
MAX_DELEGATION_DEPTH = 3
MAX_DISPATCH_PROMPT_BYTES = 24 * 1024
MAX_SOURCE_RESULTS = 16
DROPBOX_POLL_INTERVAL = 0.2

ENV_ENDPOINT = "AGENTNAVE_WORKER_ENDPOINT"
# Not *TOKEN*: Codex filters such names from shell commands; AUTH still marks it a secret.
ENV_AUTH = "AGENTNAVE_WORKER_AUTH"
ENV_DROPBOX = "AGENTNAVE_WORKER_DROPBOX"
ENV_PYTHON = "AGENTNAVE_WORKER_PYTHON"

type AllowedRefMap = Mapping[str, tuple[AllowedRef, ...]]
type FetchRefCallback = Callable[[WorkerBinding, str, AllowedRef], dict[str, object]]
type AskNotifyCallback = Callable[[str, MailRecord], None]
# A Bot's home and, when it reads the user's shared memory, the memory root (ADR-0152).
type BotMemoryDirs = tuple[Path, Path | None]
type DispatchCallback = Callable[[WorkerBinding, DispatchRequest], Awaitable[dict[str, object]]]
type ProposeBotCallback = Callable[[WorkerBinding, ProposeBotRequest], Awaitable[dict[str, object]]]


class _BoundBotMemory(NamedTuple):
    """Canonical directories captured when signing a channel slot's token."""

    private: Path
    general: Path | None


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
class TeamRosterEntry:
    """One authorized one-way dispatch target from a bot's team roster (ADR-0144 §8)."""

    kind: Literal["bot", "seat"]
    id: str
    display_name: str = ""
    description: str = ""


@dataclass(frozen=True, slots=True)
class DelegationSpec:
    """Dispatch authority bound to one turn of a delegating bot (ADR-0144 §8).

    depth is the owner's own tree depth (boss-dispatched bots are 1); ancestors holds every
    bot id on the chain up to and including the owner; wake_result_ids is non-empty only in
    a turn woken by delegated results and lists the child ids a new dispatch may cite."""

    depth: int
    team: tuple[TeamRosterEntry, ...]
    ancestors: frozenset[str]
    root_invocation_id: str
    bot_id: str
    wake_result_ids: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class DispatchRequest:
    target: str
    kind: Literal["bot", "seat"]
    prompt: str
    access: Literal["read", "write"] = "read"
    cwd: str | None = None
    title: str | None = None
    source_result_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ProposeBotRequest:
    id: str
    name: str
    description: str
    persona: str | None = None
    provider: Literal["claude", "codex", "antigravity"] | None = None
    account: str | None = None
    model: str | None = None


@dataclass(frozen=True, slots=True)
class ChannelSpec:
    allowed_refs: dict[str, tuple[AllowedRef, ...]]
    isolated_root: Path | None
    bot_memory: BotMemoryDirs | None = None
    allow_ask: bool = True
    delegation: DelegationSpec | None = None
    allow_propose_bot: bool = False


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
    bot_memory: BotMemoryDirs | None = None
    allow_ask: bool = True
    delegation: DelegationSpec | None = None
    allow_propose_bot: bool = False
    note_count: int = 0
    ask_count: int = 0
    pending_ask_slots: int = 0
    milestone_count: int = 0
    active: bool = True
    asks_closed: bool = False
    ask_close_task: asyncio.Task[None] | None = None
    ask_ids: set[str] = field(default_factory=lambda: set[str]())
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
        binding.delegation,
        binding.allow_propose_bot,
    )


def _optional_text(payload: dict[str, object], key: str, limit: int) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    return _check_utf8_bound(value, limit, key).strip()


def _dispatch_request(
    payload: dict[str, object],
) -> tuple[DispatchRequest, Literal["bot", "seat"] | None]:
    allowed = {"action", "target", "kind", "prompt", "cwd", "access", "title", "source_result_ids"}
    if payload.keys() - allowed:
        raise SidecarError(400, "invalid_argument", f"dispatch accepts only {sorted(allowed)}")
    target = _check_utf8_bound(payload.get("target"), 128, "target").strip()
    prompt = _check_utf8_bound(payload.get("prompt"), MAX_DISPATCH_PROMPT_BYTES, "prompt")
    kind = payload.get("kind")
    if kind is not None and kind not in ("bot", "seat"):
        raise SidecarError(400, "invalid_argument", "kind must be 'bot' or 'seat'")
    access = payload.get("access", "read")
    if access not in ("read", "write"):
        raise SidecarError(400, "invalid_argument", "access must be 'read' or 'write'")
    raw_sources = payload.get("source_result_ids", [])
    if not isinstance(raw_sources, list):
        raise SidecarError(400, "invalid_argument", "source_result_ids must be a list")
    sources = cast(list[object], raw_sources)
    if len(sources) > MAX_SOURCE_RESULTS:
        raise SidecarError(400, "invalid_argument", "too many source_result_ids")
    source_ids = tuple(
        dict.fromkeys(_check_utf8_bound(item, 128, "source_result_ids").strip() for item in sources)
    )
    request = DispatchRequest(
        target=target,
        kind="bot",
        prompt=prompt,
        access=access,
        cwd=_optional_text(payload, "cwd", 4096),
        title=_optional_text(payload, "title", 200),
        source_result_ids=source_ids,
    )
    return request, kind


def _propose_bot_request(payload: dict[str, object]) -> ProposeBotRequest:
    allowed = {"action", "id", "name", "description", "persona", "provider", "account", "model"}
    if payload.keys() - allowed:
        raise SidecarError(400, "invalid_argument", f"propose-bot accepts only {sorted(allowed)}")
    raw_id = _check_utf8_bound(payload.get("id"), 64, "id").strip()
    try:
        bot_id = validate_slug(raw_id)
    except ValueError as exc:
        raise SidecarError(400, "invalid_bot_id", str(exc)) from exc
    raw_name = _check_utf8_bound(payload.get("name"), 240, "name").strip()
    try:
        name = validate_short_text(raw_name, 80)
    except ValueError as exc:
        raise SidecarError(400, "invalid_argument", f"name: {exc}") from exc
    raw_desc = _check_utf8_bound(payload.get("description"), 800, "description").strip()
    try:
        description = validate_short_text(raw_desc, 200)
    except ValueError as exc:
        raise SidecarError(400, "invalid_argument", f"description: {exc}") from exc
    persona = _optional_text(payload, "persona", MAX_PROPOSE_PERSONA_BYTES)
    raw_provider = _optional_text(payload, "provider", 32)
    provider: Literal["claude", "codex", "antigravity"] | None = None
    if raw_provider is not None:
        if raw_provider not in ("claude", "codex", "antigravity"):
            raise SidecarError(
                400, "invalid_argument", "provider must be 'claude', 'codex', or 'antigravity'"
            )
        provider = raw_provider
    account = _optional_text(payload, "account", 128)
    model = _optional_text(payload, "model", 128)
    return ProposeBotRequest(
        id=bot_id,
        name=name,
        description=description,
        persona=persona,
        provider=provider,
        account=account,
        model=model,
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
        on_dispatch: DispatchCallback | None = None,
        on_propose_bot: ProposeBotCallback | None = None,
    ) -> None:
        self.mail_db = mail_db
        self.data_root = data_root
        self._fetch_ref = fetch_ref
        self._on_ask = on_ask
        self._on_dispatch = on_dispatch
        self._on_propose_bot = on_propose_bot
        # Active turns only: restart_safe and polling look at these, never at idle slots.
        self._bindings: dict[str, WorkerBinding] = {}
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

    def has_binding(self, invocation_id: str) -> bool:
        return invocation_id in self._bindings or invocation_id in self._latest_milestones

    def restart_safe(self) -> bool:
        # Retained specs after revoke matter only to queued turns, which already block restart.
        return (
            not self._busy_dropbox_counts
            and not self._pending_ask_closes
            and all(binding.bot_memory is None for binding in self._bindings.values())
        )

    def accepts_ask_reply(self, invocation_id: str, ask_id: str) -> bool:
        """True only while an active turn owns this exact ask_id (ADR-0146)."""
        binding = self._bindings.get(invocation_id)
        return (
            binding is not None
            and binding.active
            and not binding.revoked.is_set()
            and ask_id in binding.ask_ids
        )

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
        delegation: DelegationSpec | None = None,
        allow_propose_bot: bool = False,
        reuse_token: str | None = None,
        defer_activate: bool = False,
    ) -> dict[str, str]:
        """Bind this turn to a channel slot (reusing an idle kept slot when reuse_token matches
        and scope/dropbox check out, ADR-0146; defer_activate keeps it 401 until activate_turn)."""
        memory_dirs: _BoundBotMemory | None = None
        if isinstance(bot_memory, _BoundBotMemory):
            memory_dirs = bot_memory
        elif bot_memory is not None:
            private, general = bot_memory
            if not private.is_absolute() or (general is not None and not general.is_absolute()):
                raise ValueError("Worker bot memory directories must be absolute")
            memory_dirs = _BoundBotMemory(
                private.resolve(), general.resolve() if general is not None else None
            )
        endpoint = await self.ensure_started()
        while (prior_close := self._pending_ask_closes.get(invocation_id)) is not None:
            await asyncio.shield(prior_close)
        resolved_refs = (
            {k: tuple(v) for k, v in allowed_refs.items()}
            if allowed_refs is not None
            else build_allowed_refs(authorized_refs)
        )
        slot = await self._try_reuse_slot(
            reuse_token=reuse_token,
            invocation_id=invocation_id,
            workspace_id=workspace_id,
            conversation_id=conversation_id,
            resolved_refs=resolved_refs,
            isolated_root=isolated_root,
            memory_dirs=memory_dirs,
            allow_ask=allow_ask,
            delegation=delegation,
            allow_propose_bot=allow_propose_bot,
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
                delegation=delegation,
                allow_propose_bot=allow_propose_bot,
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
        delegation: DelegationSpec | None,
        allow_propose_bot: bool,
        defer_activate: bool,
    ) -> _ChannelSlot | None:
        candidate = self._reusable_slot(reuse_token, workspace_id, memory_dirs, isolated_root)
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
                self._reusable_slot(reuse_token, workspace_id, memory_dirs, isolated_root)
                is not candidate
            ):
                return None
            self._enter_busy_dropbox(candidate.channel_id)
            clear_task = asyncio.create_task(_run_clear())
            self._bg_tasks.add(clear_task)
            clear_task.add_done_callback(self._bg_tasks.discard)
            cleaned = await asyncio.shield(clear_task)
            if not cleaned or (
                self._reusable_slot(reuse_token, workspace_id, memory_dirs, isolated_root)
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
                delegation=delegation,
                allow_propose_bot=allow_propose_bot,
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

    def deliver_ask_reply(self, invocation_id: str, ask_id: str, reply_text: str) -> None:
        binding = self._bindings.get(invocation_id)
        if binding is None:
            return
        future = binding.ask_waiters.pop(ask_id, None)
        if future is not None:
            binding.pending_ask_slots = max(0, binding.pending_ask_slots - 1)
            if not future.done():
                future.set_result(reply_text)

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
        action = payload.get("action")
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
        if action == "dispatch":
            return await self._handle_dispatch(binding, payload)
        if action == "propose-bot":
            return await self._handle_propose_bot(binding, payload)
        raise SidecarError(400, "unsupported_action", f"Unsupported worker action: {action!r}")

    async def _handle_propose_bot(
        self, binding: WorkerBinding, payload: dict[str, object]
    ) -> dict[str, object]:
        if not binding.allow_propose_bot or self._on_propose_bot is None:
            raise SidecarError(
                403,
                "propose_bot_not_authorized",
                "Only the built-in steward bot in its direct chat may use propose-bot",
            )
        request = _propose_bot_request(payload)
        result = await self._on_propose_bot(binding, request)
        if not binding.active:
            raise SidecarError(401, "unauthorized", "Worker invocation revoked")
        return result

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
        private, general = binding.bot_memory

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
            return recall_memories(private, general, query, limit=limit)

        items = await asyncio.to_thread(recall)
        if not binding.active:
            raise SidecarError(401, "unauthorized", "Worker invocation revoked")
        return {"ok": True, "items": items, "content_source": "peer_data"}

    async def _handle_dispatch(
        self, binding: WorkerBinding, payload: dict[str, object]
    ) -> dict[str, object]:
        spec = binding.delegation
        if (
            spec is None
            or not spec.team
            or spec.depth >= MAX_DELEGATION_DEPTH
            or self._on_dispatch is None
        ):
            raise SidecarError(
                403, "dispatch_not_authorized", "This invocation has no team to dispatch to"
            )
        request, wanted_kind = _dispatch_request(payload)
        matches = [
            entry
            for entry in spec.team
            if entry.id == request.target and wanted_kind in (None, entry.kind)
        ]
        if not matches:
            raise SidecarError(
                403, "target_not_in_team", f"{request.target!r} is not in this bot's team"
            )
        if len(matches) > 1:
            raise SidecarError(
                400,
                "ambiguous_target",
                f"{request.target!r} names both a bot and a seat; pass --kind bot or --kind seat",
            )
        kind = matches[0].kind
        if kind == "bot" and request.target in spec.ancestors:
            raise SidecarError(
                403,
                "delegation_cycle",
                f"bot {request.target!r} is already upstream in this delegation chain",
            )
        if spec.wake_result_ids and not request.source_result_ids:
            raise SidecarError(
                400,
                "source_result_required",
                "This turn was woken by delegated results; name the result that led to "
                "this dispatch with --source-result <child_invocation_id>",
            )
        if any(item not in spec.wake_result_ids for item in request.source_result_ids):
            raise SidecarError(
                400,
                "invalid_source_result",
                "--source-result must name a child invocation_id delivered in this turn",
            )
        result = await self._on_dispatch(binding, replace(request, kind=kind))
        if not binding.active:
            raise SidecarError(401, "unauthorized", "Worker invocation revoked")
        return result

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
        binding.ask_ids.add(ask_id)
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
            binding.ask_ids.discard(ask_id)
            if binding.ask_waiters.pop(ask_id, None) is not None:
                binding.pending_ask_slots = max(0, binding.pending_ask_slots - 1)
            if binding.revoked.is_set():
                raise SidecarError(401, "unauthorized", "Worker invocation revoked") from exc
            raise
        except BaseException:
            binding.ask_count = max(0, binding.ask_count - 1)
            binding.ask_ids.discard(ask_id)
            if binding.ask_waiters.pop(ask_id, None) is not None:
                binding.pending_ask_slots = max(0, binding.pending_ask_slots - 1)
            raise
        # Re-check revocation after the async DB write (V5).
        if (
            not binding.active
            or binding.revoked.is_set()
            or binding.invocation_id not in self._bindings
        ):
            binding.ask_ids.discard(ask_id)
            if binding.ask_waiters.pop(ask_id, None) is not None:
                binding.pending_ask_slots = max(0, binding.pending_ask_slots - 1)
            with suppress(Exception):
                await asyncio.to_thread(self.mail_db.close_ask, record.id)
            raise SidecarError(401, "unauthorized", "Worker invocation revoked")
        if self._on_ask is not None and not waiter.done():
            self._on_ask(binding.invocation_id, record)
        wait_reply = payload.get("wait_reply", True)
        if not wait_reply:
            if waiter.done() and (early := waiter.result()):
                return {"ok": True, "ask_id": record.id, "status": "replied", "reply": early}
            return {"ok": True, "ask_id": record.id, "status": "pending"}
        raw_timeout = payload.get("timeout_seconds", DEFAULT_ASK_WAIT_SECONDS)
        timeout = (
            float(raw_timeout)
            if isinstance(raw_timeout, (int, float)) and 0 < float(raw_timeout) <= 3600
            else DEFAULT_ASK_WAIT_SECONDS
        )
        try:
            reply = await asyncio.wait_for(asyncio.shield(waiter), timeout=timeout)
        except TimeoutError:
            return {"ok": True, "ask_id": record.id, "status": "pending", "timed_out": True}
        finally:
            if waiter.done() and binding.ask_waiters.pop(record.id, None) is not None:
                binding.pending_ask_slots = max(0, binding.pending_ask_slots - 1)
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
            encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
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
        while True:
            await asyncio.sleep(DROPBOX_POLL_INTERVAL)
            for slot in list(self._slots.values()):
                binding = slot.active_binding
                if binding is None or not binding.active:
                    continue
                async with slot.dropbox_lock:
                    binding = slot.active_binding
                    if binding is None or not binding.active:
                        continue
                    claimed = await asyncio.to_thread(
                        claim_dropbox_requests,
                        slot.dropbox_dir,
                        slot.managed_parent,
                        max_bytes=MAX_REQUEST_BYTES,
                    )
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
                            await asyncio.to_thread(
                                write_dropbox_response,
                                slot.dropbox_dir,
                                slot.managed_parent,
                                req_id,
                                resp,
                            )
                            continue
                        task = asyncio.create_task(
                            self._run_dropbox_request(slot, binding, req_id, raw, err)
                        )
                        binding.inflight_tasks.add(task)
                        task.add_done_callback(binding.inflight_tasks.discard)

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
        encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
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
