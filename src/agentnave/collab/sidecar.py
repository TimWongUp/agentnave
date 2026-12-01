"""Process-private thin Sidecar loopback server + sandbox File-Drop poller (ADR-0143)."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import secrets
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from agentnave.collab.dropbox import cleanup_invocation_dropbox, ensure_dropbox_dir
from agentnave.collab.mail_db import MailDB, MailRecord
from agentnave.native_prompts import (
    mask_secrets,
    register_ephemeral_secret,
    unregister_ephemeral_secret,
)
from agentnave.transport.references import parse_reference

_LOG = logging.getLogger(__name__)

MAX_REQUEST_BYTES = 32 * 1024
MAX_NOTE_BYTES = 1024
MAX_NOTES_PER_INVOCATION = 5
MAX_ASK_BYTES = 4096
MAX_MILESTONE_SUMMARY_BYTES = 2048
MAX_MILESTONE_ARTIFACTS = 32
DEFAULT_ASK_WAIT_SECONDS = 300.0
DROPBOX_POLL_INTERVAL = 0.2

ENV_ENDPOINT = "AGENTNAVE_WORKER_ENDPOINT"
ENV_TOKEN = "AGENTNAVE_WORKER_TOKEN"
ENV_INVOCATION = "AGENTNAVE_WORKER_INVOCATION"
ENV_DROPBOX = "AGENTNAVE_WORKER_DROPBOX"

type FetchRefCallback = Callable[[WorkerBinding, str], dict[str, object]]
type AskNotifyCallback = Callable[[str, MailRecord], None]


@dataclass
class WorkerBinding:
    invocation_id: str
    workspace_id: str
    conversation_id: str
    token: str
    authorized_refs: frozenset[str]
    dropbox_dir: Path
    managed_parent: Path
    note_count: int = 0
    active: bool = True
    ask_waiters: dict[str, asyncio.Future[str]] = field(
        default_factory=lambda: dict[str, asyncio.Future[str]]()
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
        self._latest_milestones: dict[str, dict[str, object]] = {}
        self._server: asyncio.Server | None = None
        self._endpoint: str | None = None
        self._poll_task: asyncio.Task[None] | None = None

    @property
    def endpoint(self) -> str | None:
        return self._endpoint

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
        normalized_refs = frozenset(ref.strip() for ref in authorized_refs if ref and ref.strip())
        self._bindings[invocation_id] = WorkerBinding(
            invocation_id=invocation_id,
            workspace_id=workspace_id,
            conversation_id=conversation_id,
            token=token,
            authorized_refs=normalized_refs,
            dropbox_dir=dropbox_dir,
            managed_parent=managed_parent,
        )
        return {
            ENV_ENDPOINT: endpoint,
            ENV_TOKEN: token,
            ENV_INVOCATION: invocation_id,
            ENV_DROPBOX: str(dropbox_dir),
        }

    def bind_conversation(self, invocation_id: str, conversation_id: str) -> None:
        binding = self._bindings.get(invocation_id)
        if binding is not None and conversation_id:
            binding.conversation_id = conversation_id

    def revoke(self, invocation_id: str) -> None:
        binding = self._bindings.pop(invocation_id, None)
        if binding is None:
            return
        binding.active = False
        unregister_ephemeral_secret(binding.token)
        for future in binding.ask_waiters.values():
            if not future.done():
                future.set_result("")
        binding.ask_waiters.clear()
        self.mail_db.close_pending_asks(invocation_id)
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
        record = self.mail_db.latest_milestone(invocation_id)
        return dict(record.payload) if record is not None else None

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
            return self._handle_milestone(binding, payload)
        if action == "note":
            return self._handle_note(binding, payload)
        if action == "fetch-ref":
            return self._handle_fetch_ref(binding, payload)
        raise SidecarError(400, "unsupported_action", f"Unsupported worker action: {action!r}")

    async def _handle_ask(
        self, binding: WorkerBinding, payload: dict[str, object]
    ) -> dict[str, object]:
        question = _check_utf8_bound(payload.get("question"), MAX_ASK_BYTES, "question")
        context = payload.get("context")
        ask_body: dict[str, object] = {"question": mask_secrets(question)}
        if isinstance(context, str) and context.strip():
            _check_utf8_bound(context, MAX_ASK_BYTES, "context")
            ask_body["context"] = mask_secrets(context)
        record = self.mail_db.insert_mail(
            workspace_id=binding.workspace_id,
            conversation_id=binding.conversation_id,
            invocation_id=binding.invocation_id,
            kind="ask",
            status="pending",
            content_source="peer_data",
            payload=ask_body,
        )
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

    def _handle_milestone(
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
        record = self.mail_db.insert_mail(
            workspace_id=binding.workspace_id,
            conversation_id=binding.conversation_id,
            invocation_id=binding.invocation_id,
            kind="milestone",
            status="recorded",
            content_source="peer_data",
            payload=body,
        )
        self._latest_milestones[binding.invocation_id] = {
            **record.payload,
            "milestone_id": record.id,
            "recorded_at": record.created_at,
        }
        return {"ok": True, "milestone_id": record.id, "milestone": record.payload}

    def _handle_note(self, binding: WorkerBinding, payload: dict[str, object]) -> dict[str, object]:
        if binding.note_count >= MAX_NOTES_PER_INVOCATION:
            raise SidecarError(
                429,
                "quota_exceeded",
                f"Worker note limit reached ({MAX_NOTES_PER_INVOCATION} per invocation)",
            )
        text = _check_utf8_bound(payload.get("body"), MAX_NOTE_BYTES, "body")
        record = self.mail_db.insert_mail(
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

    def _handle_fetch_ref(
        self, binding: WorkerBinding, payload: dict[str, object]
    ) -> dict[str, object]:
        raw_ref = _check_utf8_bound(payload.get("ref"), 300, "ref").strip()
        try:
            parsed = parse_reference(raw_ref)
        except ValueError as exc:
            raise SidecarError(400, "invalid_ref", str(exc)) from exc
        if (
            raw_ref not in binding.authorized_refs
            and parsed.message_id not in binding.authorized_refs
        ):
            raise SidecarError(
                403,
                "ref_not_authorized",
                f"Reference {raw_ref} is not in this invocation's authorized_refs allowlist",
            )
        try:
            item = self._fetch_ref(binding, raw_ref)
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
                await self._drain_dropbox(binding)

    async def _drain_dropbox(self, binding: WorkerBinding) -> None:
        inbox = binding.dropbox_dir / "inbox"
        outbox = binding.dropbox_dir / "outbox"
        if not inbox.is_dir():
            return
        for req_path in sorted(inbox.glob("*.json")):
            if req_path.is_symlink():
                with suppress(OSError):
                    req_path.unlink()
                continue
            await self._process_dropbox_file(binding, req_path, outbox)

    async def _process_dropbox_file(
        self, binding: WorkerBinding, req_path: Path, outbox: Path
    ) -> None:
        req_id = req_path.stem
        try:
            raw = req_path.read_bytes()
            if len(raw) > MAX_REQUEST_BYTES:
                response: dict[str, object] = {
                    "ok": False,
                    "code": "too_large",
                    "error": "Dropbox request exceeds maximum size",
                }
            else:
                envelope = cast(dict[str, object], json.loads(raw.decode("utf-8")))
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
        except Exception:
            response = {"ok": False, "code": "bad_request", "error": "Malformed dropbox request"}
        finally:
            with suppress(OSError):
                req_path.unlink()
        outbox.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = outbox / f".{req_id}.{os.getpid()}.tmp"
        final = outbox / f"{req_id}.json"
        try:
            tmp.write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")
            tmp.replace(final)
        except OSError:
            with suppress(OSError):
                tmp.unlink()
