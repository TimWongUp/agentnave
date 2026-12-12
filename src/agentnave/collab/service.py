"""Collaboration hub coordinating MailDB, WorkerSidecar, TurnQueue, and board mounting (ADR-0143)."""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import sys
import uuid
from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import contextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from agentnave.bot_delegation import BotDelegationCoordinator
from agentnave.bots import read_bots
from agentnave.collab.board import (
    confirm_fact,
    handover_board_overview,
    list_board,
    mount_confirmed_facts,
    propose_fact,
    transition_fact,
)
from agentnave.collab.mail_db import FactStatus, MailDB, MailRecord
from agentnave.collab.queue import TurnQueue
from agentnave.collab.sidecar import (
    ENV_AUTH,
    AllowedRef,
    AllowedRefMap,
    BotMemoryDirs,
    DelegationSpec,
    DispatchRequest,
    ProposeBotRequest,
    SidecarError,
    WorkerBinding,
    WorkerSidecar,
)
from agentnave.core import (
    SteerAwaitingDelegatesError,
    SteerBlockedByPromptError,
    SteerRejectedError,
    SteerUnsupportedError,
    WorkerAskNotice,
)
from agentnave.models import InvocationRequest, InvocationResult, InvocationStatus
from agentnave.native_prompts import mask_secrets
from agentnave.store import TaskLineage
from agentnave.transport.read_api import reading_scope
from agentnave.transport.references import check_version, extract, parse_reference

if TYPE_CHECKING:
    from agentnave.conversations import Conversations
    from agentnave.store import Record, TaskRecord
    from agentnave.warm_pool import KeptProcess

_LOG = logging.getLogger(__name__)
_IS_WINDOWS = os.name == "nt"


def worker_cli_command(python_exe: str | None = None, *, windows: bool | None = None) -> str:
    """Return a shell-quoted invocation of worker_cli using the service's own Python."""
    exe = (python_exe or sys.executable).strip()
    if not exe:
        return "python -m agentnave.collab.worker_cli"
    is_win = _IS_WINDOWS if windows is None else windows
    if is_win:
        return f'& "{exe}" -m agentnave.collab.worker_cli'
    return f"{shlex.quote(exe)} -m agentnave.collab.worker_cli"


def worker_channel_instruction(
    python_exe: str | None = None, *, windows: bool | None = None, allow_ask: bool = True
) -> str:
    exe = (python_exe or sys.executable).strip()
    is_win = _IS_WINDOWS if windows is None else windows
    commands = "ask|milestone|note|fetch-ref" if allow_ask else "milestone|note|fetch-ref"
    if exe and is_win:
        usage = (
            f'PowerShell: `& "{exe}" -m agentnave.collab.worker_cli <{commands}>` '
            f'or cmd.exe: `"{exe}" -m agentnave.collab.worker_cli <{commands}>`'
        )
    else:
        usage = f"`{worker_cli_command(exe, windows=is_win)} <{commands}>`"
    needs = (
        "clarification, progress milestones, short peer notes, or authorized refs"
        if allow_ask
        else "progress milestones, short peer notes, or authorized refs"
    )
    return (
        "Controlled worker channel (pure data only; never use main AgentNave MCP): "
        f"run {usage} (interpreter path also in `AGENTNAVE_WORKER_PYTHON`) "
        f"when you need {needs}."
    )


def _steer_receipt(
    invocation_id: str, audit: dict[str, object], history_saved: bool
) -> dict[str, object]:
    receipt: dict[str, object] = {
        "invocation_id": invocation_id,
        "mode": "steer",
        "delivery_status": audit["delivery_status"],
        "steer_id": audit["steer_id"],
        "sent_at": audit["sent_at"],
        "history_saved": history_saved,
    }
    if audit["delivery_status"] == "delivery_unknown":
        receipt.update(
            takes_effect="unknown",
            auto_fallback=False,
            next="Do NOT resend or queue blindly; call wait to inspect the task.",
        )
    else:
        receipt.update(
            takes_effect="current_turn",
            accepted_at=audit["accepted_at"],
            next="Call wait to receive the updated result.",
        )
    if not history_saved:
        receipt["warnings"] = ["Could not save the steer in history; will retry at settlement."]
    return receipt


class CollabHub:
    """Process-local coordinator for layer-2 controlled collaboration."""

    def __init__(self, conversations: Conversations, root: Path) -> None:
        self._conversations = conversations
        self.mail_db = MailDB(root)
        self.queue = TurnQueue()
        self.sidecar = WorkerSidecar(
            self.mail_db,
            data_root=root,
            fetch_ref=self._fetch_authorized_ref,
            on_ask=self._on_worker_ask,
            on_dispatch=self._on_worker_dispatch,
            on_propose_bot=self._on_worker_propose_bot,
        )
        self.continuations: dict[str, dict[str, object]] = {}
        self.delegation = BotDelegationCoordinator(conversations, root)
        self.in_flight_steers: dict[str, tuple[int, asyncio.Event]] = {}
        self._restarting_steers: set[str] = set()
        # queue_id -> next invocation, read once by the steer that asked for the restart; wait
        # may consume `continuations` first, so the steer receipt cannot rely on it.
        self._restart_outcomes: dict[str, str] = {}
        self._boss_bot_invocations: set[str] = set()

    def restart_safe(self) -> bool:
        return (
            self.queue.restart_safe()
            and self.sidecar.restart_safe()
            and self.delegation.restart_safe()
            and not self.in_flight_steers
            and not self._restarting_steers
            and not self._restart_outcomes
            and not self._boss_bot_invocations.intersection(
                self._conversations.manager.active_ids()
            )
        )

    def register_boss_bot_invocation(self, invocation_id: str) -> None:
        self._boss_bot_invocations.add(invocation_id)

    def forget_boss_bot_invocation(self, invocation_id: str) -> None:
        self._boss_bot_invocations.discard(invocation_id)

    def is_boss_bot_invocation(self, invocation_id: str) -> bool:
        return invocation_id in self._boss_bot_invocations

    async def wait_for_steers(self, invocation_id: str) -> None:
        while (pending := self.in_flight_steers.get(invocation_id)) is not None:
            await pending[1].wait()

    @contextmanager
    def _track_in_flight_steer(self, invocation_id: str) -> Generator[None]:
        pending = self.in_flight_steers.get(invocation_id)
        count, cleared = pending if pending is not None else (0, asyncio.Event())
        self.in_flight_steers[invocation_id] = (count + 1, cleared)
        try:
            yield
        finally:
            count, cleared = self.in_flight_steers[invocation_id]
            if count == 1:
                del self.in_flight_steers[invocation_id]
                cleared.set()
            else:
                self.in_flight_steers[invocation_id] = (count - 1, cleared)

    async def _on_worker_dispatch(
        self, binding: WorkerBinding, request: DispatchRequest
    ) -> dict[str, object]:
        return await self.delegation.dispatch(binding, request)

    async def _on_worker_propose_bot(
        self, binding: WorkerBinding, request: ProposeBotRequest
    ) -> dict[str, object]:
        from agentnave.accounts import AccountsFile
        from agentnave.bots import _read_config  # pyright: ignore[reportPrivateUsage]

        root = self._conversations.root
        try:
            bots_doc = read_bots(root)
        except ValueError as exc:
            raise SidecarError(409, "bots_config_invalid", str(exc)) from exc
        if bots_doc is not None and not bots_doc.steward_enabled:
            raise SidecarError(403, "steward_disabled", "Steward is disabled in bots.json")
        if bots_doc is not None and any(bot.id == request.id for bot in bots_doc.bots):
            raise SidecarError(
                409,
                "bot_id_taken",
                f"Bot id {request.id!r} already exists in bots.json; choose another id",
            )
        provider = request.provider
        if provider == "antigravity" and sys.platform == "win32":
            raise SidecarError(
                400, "invalid_argument", "Antigravity clean accounts are unsupported on Windows"
            )
        if request.account is not None:
            try:
                accounts_doc = _read_config("accounts.json", AccountsFile, root)
            except ValueError as exc:
                raise SidecarError(409, "accounts_config_invalid", str(exc)) from exc
            clean_matches = [
                acc
                for acc in (accounts_doc.accounts if accounts_doc is not None else ())
                if acc.id == request.account
                and acc.kind == "clean"
                and (provider is None or acc.provider == provider)
            ]
            if not clean_matches:
                raise SidecarError(
                    400,
                    "invalid_account",
                    f"Account {request.account!r} is not a registered clean account"
                    + (f" for {provider}" if provider else ""),
                )
            matched = clean_matches[0]
            if matched.provider == "antigravity" and sys.platform == "win32":
                raise SidecarError(
                    400, "invalid_argument", "Antigravity clean accounts are unsupported on Windows"
                )
            provider = matched.provider
        if not binding.conversation_id:
            raise SidecarError(
                409, "no_conversation", "Steward propose-bot requires an active direct chat room"
            )
        offer_id = uuid.uuid4().hex
        offer: dict[str, object] = {
            "offer_id": offer_id,
            "id": request.id,
            "name": request.name,
            "description": request.description,
        }
        if request.persona is not None:
            offer["persona"] = mask_secrets(request.persona)
        if provider is not None:
            offer["provider"] = provider
        if request.account is not None:
            offer["account"] = request.account
        if request.model is not None:
            offer["model"] = request.model
        try:
            self._conversations.append_bot_offer(binding.conversation_id, "steward", offer)
        except (KeyError, ValueError, OSError) as exc:
            raise SidecarError(409, "offer_persist_failed", str(exc)) from exc
        return {
            "ok": True,
            "offer_id": offer_id,
            "offer": offer,
            "next": "Proposal card posted to the direct chat. Do not create files yourself; "
            "wait for the user to click Create, Edit, or Ignore.",
        }

    async def close(self) -> None:
        await self.sidecar.close()

    def on_warm_admit(self, kept: KeptProcess) -> None:
        if token := kept.prepared.extra_env.get(ENV_AUTH):
            self.sidecar.attach_kept_process(token, kept)

    def on_warm_end(self, kept: KeptProcess) -> None:
        if token := kept.prepared.extra_env.get(ENV_AUTH):
            self.sidecar.detach_kept_process(token, kept)

    def _on_worker_ask(self, invocation_id: str, record: MailRecord) -> None:
        question = str(record.payload.get("question", ""))
        context = record.payload.get("context")
        notice = WorkerAskNotice(
            ask_id=record.id,
            question=question,
            context=str(context) if isinstance(context, str) else None,
            created_at=record.created_at,
        )
        self._conversations.manager.notify_worker_ask(invocation_id, notice)

    def _fetch_authorized_ref(
        self, binding: WorkerBinding, raw_ref: str, allowed: AllowedRef
    ) -> dict[str, object]:
        ref = parse_reference(raw_ref)
        conv_id = ref.conversation_id
        owners = self._conversations.db.conversation_workspaces([conv_id])
        if conv_id not in owners:
            raise ValueError(f"Unknown or inaccessible message reference {ref.message_id}")
        linked = self._conversations.db.linked_sources(binding.workspace_id, None)
        allowed_workspaces = {binding.workspace_id, *linked}
        if owners[conv_id] not in allowed_workspaces:
            raise ValueError(f"Reference {ref.message_id} is outside this workspace")
        source = next(self._conversations.db.public_sources(conv_id, ref.message_id), None)
        if source is None:
            raise ValueError(f"Reference {ref.message_id} is not public or does not exist")
        index = self._conversations.db.message_index(*source[:3])
        check_version(ref, index)
        truncated = False
        if allowed.max_chars is not None and ref.anchor is not None and ref.anchor.startswith("L"):
            first_s, _, last_s = ref.anchor[1:].partition("-")
            req_first = int(first_s)
            req_last = int(last_s or first_s)
            parent_range = allowed.matching_line_range(req_first, req_last)
            if parent_range is None:
                raise ValueError(f"Line range {ref.anchor} is outside authorized slice")
            lo, hi = parent_range
            _, _, parent_text = extract(source.text, index, f"L{lo}-{hi}")
            if len(parent_text) > allowed.max_chars:
                parent_text = parent_text[: allowed.max_chars]
                truncated = True
            parent_lines = parent_text.splitlines(keepends=True)
            rel_start = req_first - lo
            rel_end = req_last - lo + 1
            text = "".join(parent_lines[rel_start:rel_end])
            first, last = req_first, req_last
        else:
            first, last, text = extract(source.text, index, ref.anchor)
            if allowed.max_chars is not None and len(text) > allowed.max_chars:
                text = text[: allowed.max_chars]
                truncated = True
        return {
            "message_id": source.message_id,
            "conversation_id": conv_id,
            "kind": source.kind,
            "status": source.status,
            "line_start": first,
            "line_end": last,
            "content_sha": index.content_sha,
            "text": text,
            "content_source": "peer_data",
            **({"truncated": True} if truncated else {}),
            **({"capture_incomplete": True} if source.capture_incomplete else {}),
        }

    async def register_worker_channel(
        self,
        *,
        invocation_id: str,
        workspace_id: str,
        conversation_id: str,
        authorized_refs: Iterable[str] = (),
        allowed_refs: AllowedRefMap | None = None,
        isolated_root: Path | None = None,
        bot_memory: BotMemoryDirs | None = None,
        allow_ask: bool = True,
        delegation: DelegationSpec | None = None,
        allow_propose_bot: bool = False,
        resume_session: tuple[str, str] | None = None,
    ) -> dict[str, str]:
        """resume_session is the (provider, native session) this turn resumes: its kept
        process, if any, keeps its channel slot (ADR-0146)."""
        reuse_token = (
            self._conversations.manager.warm_channel_auth(*resume_session)
            if resume_session is not None and isolated_root is None
            else None
        )
        return await self.sidecar.register(
            invocation_id=invocation_id,
            workspace_id=workspace_id,
            conversation_id=conversation_id,
            authorized_refs=frozenset(authorized_refs),
            allowed_refs=allowed_refs,
            isolated_root=isolated_root,
            bot_memory=bot_memory,
            allow_ask=allow_ask,
            delegation=delegation,
            allow_propose_bot=allow_propose_bot,
            reuse_token=reuse_token,
            defer_activate=reuse_token is not None,
        )

    def revoke_worker_channel(self, invocation_id: str, *, retain_spec: bool = False) -> None:
        self.sidecar.revoke(invocation_id, retain_spec=retain_spec)

    def mount_board(
        self, workspace_id: str | None, board_keys: Sequence[str] | None
    ) -> tuple[str | None, list[str]]:
        if not workspace_id or not board_keys:
            return None, []
        return mount_confirmed_facts(self.mail_db, workspace_id=workspace_id, board_keys=board_keys)

    def handover_overview(self, source_workspace: str) -> dict[str, object] | None:
        return handover_board_overview(self.mail_db, source_workspace)

    def _require_task_owner(
        self, invocation_id: str, manager_session_id: str
    ) -> tuple[Record, str, str]:
        session = self._conversations.require_workspace(manager_session_id)
        if session is None:
            raise ValueError("manager_session_id is required")
        located = self._conversations.task_invocations.get(invocation_id)
        if located is None:
            raise KeyError(f"Unknown or non-task invocation_id {invocation_id}")
        conv_id, _task_id = located
        record = self._conversations.records.get(conv_id)
        if record is None:
            raise KeyError(f"Conversation {conv_id} for invocation {invocation_id} is unavailable")
        if record.state.manager_session != session:
            raise ValueError(
                self._conversations.not_yours_error("Task", record.state.manager_session)
            )
        boss_key = self._conversations.boss_key_of(manager_session_id) or session
        return record, session, boss_key

    def _reply_ask(
        self,
        *,
        invocation_id: str,
        workspace_id: str,
        boss_key: str,
        ask_id: str | None,
        message: str,
    ) -> dict[str, object]:
        if not ask_id or not ask_id.strip():
            raise ValueError("send_to_agent(mode='reply') requires ask_id")
        mail = self.mail_db.get_mail(ask_id)
        if mail is None or mail.invocation_id != invocation_id or mail.workspace_id != workspace_id:
            raise KeyError(f"Unknown ask_id {ask_id} for invocation {invocation_id}")
        if mail.kind != "ask":
            raise ValueError(f"Message {ask_id} is not a worker ask")
        if not self.sidecar.accepts_ask_reply(invocation_id, ask_id):
            if mail.status == "pending":
                with suppress(Exception):
                    self.mail_db.close_ask(ask_id)
                raise ValueError(f"Ask {ask_id} is already closed")
            raise ValueError(f"Ask {ask_id} is already {mail.status}")
        replied = self.mail_db.reply_ask(ask_id, message, boss_key)
        self.sidecar.deliver_ask_reply(invocation_id, ask_id, replied.reply_text or message)
        return {
            "invocation_id": invocation_id,
            "mode": "reply",
            "ask_id": ask_id,
            "delivery_status": "replied",
        }

    async def send_to_agent(
        self,
        *,
        invocation_id: str,
        mode: Literal["queue", "steer", "reply", "cancel_queue"],
        manager_session_id: str,
        message: str | None = None,
        ask_id: str | None = None,
        fallback: Literal["error", "queue"] = "error",
        boss_bot_only: bool = False,
    ) -> dict[str, object]:
        if invocation_id in self.delegation.delegated_invocations:
            raise ValueError("Cannot send directly to a bot's delegated child")
        record, workspace_id, boss_key = self._require_task_owner(invocation_id, manager_session_id)
        restarting = invocation_id in self._restarting_steers
        if boss_bot_only:
            if not self.is_boss_bot_invocation(invocation_id):
                raise ValueError(
                    "send_to_agent in this mode only accepts invocations from start_bot"
                )
            if not restarting:
                self._require_running(invocation_id)
        if mode == "cancel_queue":
            voided = self.queue.cancel_all(invocation_id, "cancelled_by_boss")
            return {
                "invocation_id": invocation_id,
                "mode": mode,
                "delivery_status": "cancelled",
                "voided": voided,
                "queue_depth": 0,
            }
        if not message or not message.strip():
            raise ValueError(f"send_to_agent(mode={mode!r}) requires a non-empty message")
        if mode == "reply":
            return self._reply_ask(
                invocation_id=invocation_id,
                workspace_id=workspace_id,
                boss_key=boss_key,
                ask_id=ask_id,
                message=message,
            )
        if not boss_bot_only and not restarting:
            self._require_running(invocation_id)

        def enqueue(exc: ValueError | None = None) -> dict[str, object]:
            queued = self.queue.enqueue(
                invocation_id=invocation_id,
                workspace_id=workspace_id,
                manager_session_id=manager_session_id,
                authorized_by=boss_key,
                message=message,
                source="queue" if exc is None else "steer_fallback",
            )
            receipt: dict[str, object] = {
                "invocation_id": invocation_id,
                "mode": mode,
                "delivery_status": "queued",
                "queue_id": queued.queue_id,
                "queue_depth": self.queue.pending_count(invocation_id),
                "takes_effect": "next_turn",
                "next": "Call wait to receive the current result and any queued continuation.",
            }
            if exc is None:
                receipt["authorized_by"] = queued.authorized_by
            else:
                receipt.update(fallback_used="queue", fallback_reason=str(exc))
            return receipt

        if mode == "queue":
            return enqueue()
        if not self._conversations.manager.supports_steer(invocation_id):
            return await self._steer_by_restart(
                invocation_id=invocation_id,
                workspace_id=workspace_id,
                manager_session_id=manager_session_id,
                boss_key=boss_key,
                message=message,
                fallback=fallback,
                enqueue=enqueue,
            )
        task_id = self._conversations.task_invocations[invocation_id][1]
        with self._track_in_flight_steer(invocation_id):
            try:
                audit = await self._conversations.manager.steer(
                    invocation_id, message, task_id=task_id
                )
            except (
                SteerUnsupportedError,
                SteerBlockedByPromptError,
                SteerAwaitingDelegatesError,
                SteerRejectedError,
            ) as exc:
                if fallback == "queue":
                    self._require_task_owner(invocation_id, manager_session_id)
                    return enqueue(exc)
                raise
            history_saved = self._conversations.save_steer(record, task_id, audit)
        return _steer_receipt(invocation_id, audit, history_saved)

    async def _steer_by_restart(
        self,
        *,
        invocation_id: str,
        workspace_id: str,
        manager_session_id: str,
        boss_key: str,
        message: str,
        fallback: Literal["error", "queue"],
        enqueue: Callable[[ValueError | None], dict[str, object]],
    ) -> dict[str, object]:
        if invocation_id in self._restarting_steers:
            receipt = enqueue(None)
            receipt["restart_in_progress"] = True
            receipt["note"] = (
                "A steer-triggered turn restart is already in progress; "
                "appended to the normal queue for the turn after the restarted turn."
            )
            receipt["next"] = (
                "Call wait to receive the cancelled turn result, the restarted turn, "
                "and queued follow-ups."
            )
            return receipt
        try:
            self._conversations.manager.check_steer_preconditions(
                invocation_id, require_live_steer=False
            )
        except (SteerBlockedByPromptError, SteerAwaitingDelegatesError) as exc:
            if fallback == "queue":
                self._require_task_owner(invocation_id, manager_session_id)
                return enqueue(exc)
            raise
        queued = self.queue.enqueue(
            invocation_id=invocation_id,
            workspace_id=workspace_id,
            manager_session_id=manager_session_id,
            authorized_by=boss_key,
            message=message,
            source="steer_restart",
            front=True,
        )
        self._restarting_steers.add(invocation_id)
        try:
            await self._conversations.manager.cancel(invocation_id, mark_read=False)
            await self._conversations.wait_settled(invocation_id)
        finally:
            self._restarting_steers.discard(invocation_id)
            next_invocation_id = self._restart_outcomes.pop(queued.queue_id, None)
        if next_invocation_id is None:
            reason = next(
                (
                    item.get("reason")
                    for item in self.queue.peek_voided(invocation_id)
                    if item.get("queue_id") == queued.queue_id
                ),
                None,
            )
            return {
                "invocation_id": invocation_id,
                "mode": "steer",
                "delivery_status": "voided",
                "queue_id": queued.queue_id,
                "reason": reason or "restart_not_started",
                "next": (
                    "The current turn was stopped but could not be restarted with this message; "
                    "call wait for the cancelled turn result, then start a new task."
                ),
            }
        return {
            "invocation_id": invocation_id,
            "mode": "steer",
            "delivery_status": "restarted",
            "queue_id": queued.queue_id,
            "takes_effect": "restarted_turn",
            "next_invocation_id": next_invocation_id,
            "authorized_by": queued.authorized_by,
            "next": (
                "Current turn was stopped to restart the same session with this message; "
                "call wait to receive the cancelled turn result and the restarted turn."
            ),
        }

    def _require_running(self, invocation_id: str) -> None:
        if invocation_id not in self._conversations.manager.active_ids():
            raise ValueError(f"Invocation {invocation_id} is no longer running")

    def workspace_board(
        self,
        *,
        action: Literal["list", "get", "propose", "confirm", "reject", "invalidate", "delete"],
        manager_session_id: str,
        fact_id: str | None = None,
        fact_key: str | None = None,
        value: str | None = None,
        evidence_ref: str | None = None,
        status: FactStatus | None = None,
        notes: str | None = None,
    ) -> dict[str, object]:
        workspace_id = self._conversations.require_workspace(manager_session_id)
        if workspace_id is None:
            raise ValueError("workspace_board requires a valid manager_session_id")
        boss_key = self._conversations.boss_key_of(manager_session_id) or workspace_id
        if action == "list":
            return list_board(
                self.mail_db, workspace_id=workspace_id, fact_key=fact_key, status=status
            )
        if action == "get":
            if not fact_id:
                raise ValueError("workspace_board(action='get') requires fact_id")
            fact = self.mail_db.get_fact(fact_id)
            scope = reading_scope(self._conversations, manager_session_id)
            if fact is None or (
                fact.workspace_id != workspace_id and fact.workspace_id not in scope
            ):
                raise KeyError(f"Unknown fact_id {fact_id}")
            return {"fact": fact.to_dict()}
        if action == "propose":
            if not fact_key or value is None or not evidence_ref:
                raise ValueError(
                    "workspace_board(action='propose') requires fact_key, value, and evidence_ref"
                )
            return propose_fact(
                self.mail_db,
                workspace_id=workspace_id,
                fact_key=fact_key,
                value=value,
                evidence_ref=evidence_ref,
                proposed_by=boss_key,
                notes=notes,
            )
        if not fact_id:
            raise ValueError(f"workspace_board(action={action!r}) requires fact_id")
        if action == "confirm":
            return confirm_fact(
                self.mail_db,
                workspace_id=workspace_id,
                fact_id=fact_id,
                confirmed_by=boss_key,
                notes=notes,
            )
        return transition_fact(
            self.mail_db, workspace_id=workspace_id, fact_id=fact_id, action=action, notes=notes
        )

    async def on_task_settled(
        self,
        record: Record,
        task: TaskRecord,
        invocation_id: str,
        result: InvocationResult,
    ) -> None:
        """Revoke worker channel and either auto-continue queued turns or void them explicitly."""
        await self.wait_for_steers(invocation_id)
        spec = self.sidecar.take_channel_spec(invocation_id)
        self.revoke_worker_channel(invocation_id)
        try:
            if self.queue.pending_count(invocation_id) == 0:
                return
            head = self.queue.peek_next(invocation_id)
            can_continue = result.status == InvocationStatus.SUCCEEDED or (
                result.status == InvocationStatus.CANCELLED
                and head is not None
                and head.source == "steer_restart"
            )
            if not can_continue:
                self.queue.cancel_all(invocation_id, f"prior_turn_{result.status.value}")
                return
            session_id = result.session_id or task.session_id
            if not session_id:
                self.queue.cancel_all(invocation_id, "no_resumable_session_id")
                return
            self.queue.mark_transitioning(invocation_id)
            queued = self.queue.pop_next(invocation_id)
            if queued is None:
                self.queue.clear_transitioning(invocation_id)
                return
            reserved_id: str | None = None
            try:
                next_request = self._build_continuation_request(
                    record, task, session_id, queued.message
                )
                worker_env: dict[str, str] | None = None
                on_turn_complete = on_cancel = None
                lineage: TaskLineage | None = None
                if spec is not None:
                    reserved_id = str(uuid.uuid4())
                    ws_id = record.state.manager_session or queued.workspace_id
                    iso_root = (
                        Path(task.isolation_path) if task.isolation_path else spec.isolated_root
                    )
                    if iso_root is not None and not iso_root.is_dir():
                        iso_root = None
                    # A team bot keeps its dispatch authority, re-bound to the new run (ADR-0144 §8).
                    delegation = (
                        replace(
                            spec.delegation,
                            wake_result_ids=frozenset(),
                            root_invocation_id=(
                                reserved_id
                                if spec.delegation.depth == 1
                                else spec.delegation.root_invocation_id
                            ),
                        )
                        if spec.delegation is not None
                        else None
                    )
                    worker_env = await self.register_worker_channel(
                        invocation_id=reserved_id,
                        workspace_id=ws_id,
                        conversation_id=record.state.id,
                        allowed_refs=spec.allowed_refs,
                        isolated_root=iso_root,
                        bot_memory=spec.bot_memory,
                        allow_ask=spec.allow_ask,
                        delegation=delegation,
                        resume_session=(next_request.provider, session_id),
                    )
                    if delegation is not None:
                        on_turn_complete, on_cancel = self.delegation.track(
                            reserved_id,
                            delegation,
                            workspace_id=ws_id,
                            conversation_id=record.state.id,
                            bot_memory=spec.bot_memory,
                            isolated_root=iso_root,
                            allow_ask=spec.allow_ask,
                            task_backed=True,
                        )
                        lineage = TaskLineage(
                            invocation_id=reserved_id,
                            root_invocation_id=delegation.root_invocation_id,
                            delegation_depth=delegation.depth,
                            parent_invocation_id=task.parent_invocation_id,
                            dispatched_by=task.dispatched_by,
                        )
                started = self._conversations.start_task(
                    next_request,
                    None,
                    record.state.id,
                    manager_session_id=queued.manager_session_id,
                    manager_workspace=record.state.manager_session,
                    role=task.role,
                    seat=task.seat,
                    access=task.access,
                    reserved_id=reserved_id,
                    worker_channel_env=worker_env,
                    bot=task.bot,
                    bot_dir=task.bot_dir,
                    bot_memory_mode=task.bot_memory_mode,
                    lineage=lineage,
                    on_turn_complete=on_turn_complete,
                    on_cancel=on_cancel,
                )
                if reserved_id is not None:
                    self.sidecar.bind_conversation(
                        started.invocation_id,
                        started.conversation_id,
                        workspace_id=record.state.manager_session,
                    )
                    self.delegation.bind_conversation(
                        started.invocation_id, started.conversation_id
                    )
                self.queue.transfer(invocation_id, started.invocation_id)
                if self.is_boss_bot_invocation(invocation_id):
                    self._boss_bot_invocations.add(started.invocation_id)
                if queued.source == "steer_restart":
                    self._restart_outcomes[queued.queue_id] = started.invocation_id
                self.continuations[invocation_id] = {
                    "next_invocation_id": started.invocation_id,
                    "queue_id": queued.queue_id,
                    "authorized_by": queued.authorized_by,
                    "source": queued.source,
                }
            except Exception as exc:
                if reserved_id is not None:
                    self.delegation.untrack(reserved_id)
                    self.revoke_worker_channel(reserved_id)
                _LOG.warning(
                    "Auto-continuation of queued turn failed for %s: %s", invocation_id, exc
                )
                reason = f"auto_resume_failed: {exc}"
                self.queue.record_voided(invocation_id, [queued.summary(reason=reason)])
                self.queue.cancel_all(invocation_id, reason)
            finally:
                self.queue.clear_transitioning(invocation_id)
        finally:
            self._restarting_steers.discard(invocation_id)

    def _build_continuation_request(
        self,
        record: Record,
        task: TaskRecord,
        session_id: str,
        message: str,
    ) -> InvocationRequest:
        inv_id = next(
            (
                inv
                for inv, (_cid, tid) in self._conversations.task_invocations.items()
                if tid == task.id
            ),
            "",
        )
        original = self._conversations.manager.request_of(inv_id) if inv_id else None
        if original is not None:
            return replace(original, prompt=message, session_id=session_id)
        return InvocationRequest(
            provider=cast(
                Literal[
                    "claude", "codex", "deepseek", "grok", "pi", "zcode", "codebuddy", "antigravity"
                ],
                task.provider,
            ),
            prompt=message,
            cwd=Path(task.cwd),
            session_id=session_id,
            account=task.account,
            read_only=(task.access == "read"),
        )
