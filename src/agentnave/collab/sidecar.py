"""Process-private thin Sidecar loopback server + sandbox File-Drop poller (ADR-0143)."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import secrets
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from agentnave.collab.dropbox import (
    claim_dropbox_requests,
    cleanup_invocation_dropbox,
    ensure_dropbox_dir,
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
DROPBOX_POLL_INTERVAL = 0.2

ENV_ENDPOINT = "AGENTNAVE_WORKER_ENDPOINT"
ENV_TOKEN = "AGENTNAVE_WORKER_TOKEN"
ENV_INVOCATION = "AGENTNAVE_WORKER_INVOCATION"
ENV_DROPBOX = "AGENTNAVE_WORKER_DROPBOX"

type FetchRefCallback = Callable[[WorkerBinding, str, AllowedRef], dict[str, object]]
type AskNotifyCallback = Callable[[str, MailRecord], None]


@dataclass(frozen=True, slots=True)
class AllowedRef:
    """Slice-scoped authorization entry for one message_id (ADR-0143 V1)."""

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


def _merge_allowed(existing: AllowedRef | None, incoming: AllowedRef) -> AllowedRef:
    if existing is None:
        return incoming
    full = existing.full or incoming.full
    max_chars: int | None
    if full or existing.max_chars is None or incoming.max_chars is None:
        max_chars = None
    else:
        max_chars = max(existing.max_chars, incoming.max_chars)
    return AllowedRef(
        message_id=existing.message_id,
        full=full,
        sections=existing.sections | incoming.sections,
        line_ranges=tuple(dict.fromkeys((*existing.line_ranges, *incoming.line_ranges))),
        max_chars=max_chars,
    )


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
    # A card/auto slice without explicit sections or line_range does not grant full-body access.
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
) -> dict[str, AllowedRef]:
    """Build per-message_id slice-preserving allowlist from explicit refs and forwards."""
    result: dict[str, AllowedRef] = {}
    for raw in authorized_refs:
        cleaned = raw.strip()
        if not cleaned:
            continue
        with suppress(ValueError):
            entry = _allowed_from_string(cleaned)
            result[entry.message_id] = _merge_allowed(result.get(entry.message_id), entry)
    for item in forwards:
        with suppress(ValueError):
            entry = (
                _allowed_from_string(item) if isinstance(item, str) else _allowed_from_slice(item)
            )
            result[entry.message_id] = _merge_allowed(result.get(entry.message_id), entry)
    return result


@dataclass(frozen=True, slots=True)
class ChannelSpec:
    allowed_refs: Mapping[str, AllowedRef]
    isolated_root: Path | None


@dataclass
class WorkerBinding:
    invocation_id: str
    workspace_id: str
    conversation_id: str
    token: str
    allowed_refs: dict[str, AllowedRef]
    dropbox_dir: Path
    managed_parent: Path
    isolated_root: Path | None = None
    note_count: int = 0
    ask_count: int = 0
    milestone_count: int = 0
    active: bool = True
    ask_waiters: dict[str, asyncio.Future[str]] = field(
        default_factory=lambda: dict[str, asyncio.Future[str]]()
    )
    inflight_tasks: set[asyncio.Task[None]] = field(
        default_factory=lambda: set[asyncio.Task[None]]()
    )


class SidecarError(ValueError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _check_utf8_bound(value: object, limit: int, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SidecarError(400, "invalid_argument", f"{label} must be a non-empty string")
    encoded = value.encode("utf-8")
    if len(encoded) > limit:
        raise SidecarError(
            400, "too_large", f"{label} exceeds {limit} UTF-8 bytes (got {len(encoded)})"
        )
    return value


class WorkerSidecar:
    """Process-private loopback HTTP + File-Drop service exposing only 4 pure-data primitives."""

    def __init__(
        self,
        mail_db: MailDB,
        *,
        data_root: Path,
        fetch_ref: FetchRefCallback,
        on_ask: AskNotifyCallback | None = None,
    ) -> None:
        self.mail_db = mail_db
        self.data_root = data_root
        self._fetch_ref = fetch_ref
        self._on_ask = on_ask
        self._bindings: dict[str, WorkerBinding] = {}
        self._retained_specs: dict[str, ChannelSpec] = {}
        self._latest_milestones: dict[str, dict[str, object]] = {}
        self._server: asyncio.Server | None = None
        self._endpoint: str | None = None
        self._poll_task: asyncio.Task[None] | None = None

    @property
    def endpoint(self) -> str | None:
        return self._endpoint

    def has_binding(self, invocation_id: str) -> bool:
        return invocation_id in self._bindings or invocation_id in self._latest_milestones

    def binding_dropbox(self, invocation_id: str) -> tuple[Path, Path] | None:
        binding = self._bindings.get(invocation_id)
        if binding is None:
            return None
        return (binding.dropbox_dir, binding.managed_parent)

    def take_channel_spec(self, invocation_id: str) -> ChannelSpec | None:
        if binding := self._bindings.get(invocation_id):
            return ChannelSpec(dict(binding.allowed_refs), binding.isolated_root)
        return self._retained_specs.pop(invocation_id, None)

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
        self._retained_specs.clear()
        if self._poll_task is not None:
            self._poll_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._poll_task
            self._poll_task = None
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
        allowed_refs: Mapping[str, AllowedRef] | None = None,
        isolated_root: Path | None = None,
    ) -> dict[str, str]:
        endpoint = await self.ensure_started()
        token = secrets.token_urlsafe(32)
        register_ephemeral_secret(token)
        dropbox_dir, managed_parent = ensure_dropbox_dir(
            data_root=self.data_root,
            invocation_id=invocation_id,
            isolated_root=isolated_root,
        )
        resolved_refs = (
            dict(allowed_refs) if allowed_refs is not None else build_allowed_refs(authorized_refs)
        )
        self._bindings[invocation_id] = WorkerBinding(
            invocation_id=invocation_id,
            workspace_id=workspace_id,
            conversation_id=conversation_id,
            token=token,
            allowed_refs=resolved_refs,
            dropbox_dir=dropbox_dir,
            managed_parent=managed_parent,
            isolated_root=isolated_root,
        )
        return {
            ENV_ENDPOINT: endpoint,
            ENV_TOKEN: token,
            ENV_INVOCATION: invocation_id,
            ENV_DROPBOX: str(dropbox_dir),
        }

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

    def revoke(self, invocation_id: str, *, retain_spec: bool = False) -> None:
        binding = self._bindings.pop(invocation_id, None)
        if binding is None:
            if not retain_spec:
                self._retained_specs.pop(invocation_id, None)
            return
        if retain_spec:
            self._retained_specs[invocation_id] = ChannelSpec(
                dict(binding.allowed_refs), binding.isolated_root
            )
        else:
            self._retained_specs.pop(invocation_id, None)
        binding.active = False
        for task in list(binding.inflight_tasks):
            task.cancel()
        binding.inflight_tasks.clear()
        for future in binding.ask_waiters.values():
            if not future.done():
                future.set_result("")
        binding.ask_waiters.clear()
        try:
            self.mail_db.close_pending_asks(invocation_id)
        except Exception:
            _LOG.debug(
                "Failed closing pending asks during revoke for %s", invocation_id, exc_info=True
            )
        finally:
            unregister_ephemeral_secret(binding.token)
            with suppress(OSError, ValueError):
                cleanup_invocation_dropbox(binding.dropbox_dir, binding.managed_parent)

    def deliver_ask_reply(self, invocation_id: str, ask_id: str, reply_text: str) -> None:
        binding = self._bindings.get(invocation_id)
        if binding is None:
            return
        future = binding.ask_waiters.pop(ask_id, None)
        if future is not None and not future.done():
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

    def _authenticate(self, invocation_id: str, token: str) -> WorkerBinding:
        binding = self._bindings.get(invocation_id)
        if binding is None or not binding.active:
            raise SidecarError(401, "unauthorized", "Unknown or revoked worker invocation")
        if not token or not hmac.compare_digest(binding.token, token):
            raise SidecarError(401, "unauthorized", "Invalid worker token")
        return binding

    async def dispatch_action(
        self, invocation_id: str, token: str, payload: dict[str, object]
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
            return await self._handle_fetch_ref(binding, payload)
        raise SidecarError(400, "unsupported_action", f"Unsupported worker action: {action!r}")

    async def _handle_ask(
        self, binding: WorkerBinding, payload: dict[str, object]
    ) -> dict[str, object]:
        if binding.ask_count >= MAX_ASKS_PER_INVOCATION:
            raise SidecarError(
                429,
                "quota_exceeded",
                f"Worker ask limit reached ({MAX_ASKS_PER_INVOCATION} per invocation)",
            )
        if len(binding.ask_waiters) >= MAX_PENDING_ASKS_PER_INVOCATION:
            raise SidecarError(
                429,
                "quota_exceeded",
                f"Too many concurrent pending asks (limit {MAX_PENDING_ASKS_PER_INVOCATION})",
            )
        question = _check_utf8_bound(payload.get("question"), MAX_ASK_BYTES, "question")
        context = payload.get("context")
        ask_body: dict[str, object] = {"question": mask_secrets(question)}
        if isinstance(context, str) and context.strip():
            _check_utf8_bound(context, MAX_ASK_BYTES, "context")
            ask_body["context"] = mask_secrets(context)
        record = await asyncio.to_thread(
            self.mail_db.insert_mail,
            workspace_id=binding.workspace_id,
            conversation_id=binding.conversation_id,
            invocation_id=binding.invocation_id,
            kind="ask",
            status="pending",
            content_source="peer_data",
            payload=ask_body,
        )
        binding.ask_count += 1
        loop = asyncio.get_running_loop()
        waiter: asyncio.Future[str] = loop.create_future()
        binding.ask_waiters[record.id] = waiter
        if self._on_ask is not None:
            self._on_ask(binding.invocation_id, record)
        wait_reply = payload.get("wait_reply", True)
        if not wait_reply:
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
            if waiter.done():
                binding.ask_waiters.pop(record.id, None)
        if not reply and not binding.active:
            return {"ok": True, "ask_id": record.id, "status": "closed"}
        return {"ok": True, "ask_id": record.id, "status": "replied", "reply": reply}

    async def _handle_milestone(
        self, binding: WorkerBinding, payload: dict[str, object]
    ) -> dict[str, object]:
        if binding.milestone_count >= MAX_MILESTONES_PER_INVOCATION:
            raise SidecarError(
                429,
                "quota_exceeded",
                f"Worker milestone limit reached ({MAX_MILESTONES_PER_INVOCATION} per invocation)",
            )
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
        record = await asyncio.to_thread(
            self.mail_db.insert_mail,
            workspace_id=binding.workspace_id,
            conversation_id=binding.conversation_id,
            invocation_id=binding.invocation_id,
            kind="milestone",
            status="recorded",
            content_source="peer_data",
            payload=body,
        )
        binding.milestone_count += 1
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
        if binding.note_count >= MAX_NOTES_PER_INVOCATION:
            raise SidecarError(
                429,
                "quota_exceeded",
                f"Worker note limit reached ({MAX_NOTES_PER_INVOCATION} per invocation)",
            )
        text = _check_utf8_bound(payload.get("body"), MAX_NOTE_BYTES, "body")
        record = await asyncio.to_thread(
            self.mail_db.insert_mail,
            workspace_id=binding.workspace_id,
            conversation_id=binding.conversation_id,
            invocation_id=binding.invocation_id,
            kind="note",
            status="recorded",
            content_source="peer_data",
            payload={"body": mask_secrets(text)},
        )
        binding.note_count += 1
        return {
            "ok": True,
            "note_id": record.id,
            "remaining": MAX_NOTES_PER_INVOCATION - binding.note_count,
        }

    async def _handle_fetch_ref(
        self, binding: WorkerBinding, payload: dict[str, object]
    ) -> dict[str, object]:
        raw_ref = _check_utf8_bound(payload.get("ref"), 300, "ref").strip()
        try:
            parsed = parse_reference(raw_ref)
        except ValueError as exc:
            raise SidecarError(400, "invalid_ref", str(exc)) from exc
        allowed = binding.allowed_refs.get(parsed.message_id)
        if allowed is None or not allowed.allows(parsed):
            raise SidecarError(
                403,
                "ref_not_authorized",
                f"Reference {raw_ref} is not authorized by this invocation's allowlist",
            )
        try:
            item = await asyncio.to_thread(self._fetch_ref, binding, raw_ref, allowed)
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
        inv_id = headers.get("x-agentnave-invocation", "").strip()
        try:
            result = await self.dispatch_action(inv_id, token, payload)
            return 200, result
        except SidecarError as exc:
            return exc.status, {"ok": False, "code": exc.code, "error": exc.message}

    async def _poll_dropboxes(self) -> None:
        while True:
            await asyncio.sleep(DROPBOX_POLL_INTERVAL)
            for binding in list(self._bindings.values()):
                if not binding.active:
                    continue
                claimed = await asyncio.to_thread(
                    claim_dropbox_requests,
                    binding.dropbox_dir,
                    binding.managed_parent,
                    max_bytes=MAX_REQUEST_BYTES,
                )
                for req_id, raw, err in claimed:
                    if not binding.active:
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
                            binding.dropbox_dir,
                            binding.managed_parent,
                            req_id,
                            resp,
                        )
                        continue
                    task = asyncio.create_task(self._run_dropbox_request(binding, req_id, raw, err))
                    binding.inflight_tasks.add(task)
                    task.add_done_callback(binding.inflight_tasks.discard)

    async def _run_dropbox_request(
        self, binding: WorkerBinding, req_id: str, raw: bytes | None, err: str | None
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
                if inv_id != binding.invocation_id:
                    raise SidecarError(
                        401, "unauthorized", "Invocation mismatch in dropbox request"
                    )
                response = await self.dispatch_action(
                    inv_id, token, cast(dict[str, object], payload)
                )
        except SidecarError as exc:
            response = {"ok": False, "code": exc.code, "error": exc.message}
        except asyncio.CancelledError:
            return
        except Exception:
            response = {"ok": False, "code": "bad_request", "error": "Malformed dropbox request"}
        if not binding.active:
            return
        encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
        await asyncio.to_thread(
            write_dropbox_response, binding.dropbox_dir, binding.managed_parent, req_id, encoded
        )
