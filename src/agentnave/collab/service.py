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

from agentnave import provider_health
from agentnave.collab.board import (
    confirm_fact,
    handoff_board_overview,
    list_board,
    mount_confirmed_facts,
    propose_fact,
    transition_fact,
)
from agentnave.collab.mail_db import FactStatus, MailDB, MailRecord
from agentnave.collab.queue import QueuedTurn, TurnQueue
from agentnave.collab.sidecar import (
    ENV_AUTH,
    AllowedRef,
    AllowedRefMap,
    BotMemoryDirs,
    SwarmSpec,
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
from agentnave.members import orchestration_enabled
from agentnave.models import InvocationRequest, InvocationResult, InvocationStatus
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
    python_exe: str | None = None,
    *,
    windows: bool | None = None,
    allow_ask: bool = True,
    zh: bool = False,
    sub_boss: bool = False,
) -> str:
    exe = (python_exe or sys.executable).strip()
    is_win = _IS_WINDOWS if windows is None else windows
    commands = (
        "ask|ask-status|milestone|note|fetch-ref" if allow_ask else "milestone|note|fetch-ref"
    )
    if sub_boss:
        commands = "list-seats|recommend-seat|dispatch|status|reply|answer-prompt|cancel|ask|ask-status|fetch-ref"
    if exe and is_win:
        usage = (
            f'PowerShell: `& "{exe}" -m agentnave.collab.worker_cli <{commands}>` '
            f'/ cmd.exe: `"{exe}" -m agentnave.collab.worker_cli <{commands}>`'
        )
    else:
        usage = f"`{worker_cli_command(exe, windows=is_win)} <{commands}>`"
    if sub_boss:
        return f"Group channel {usage}. dispatch BRIEF --access read|write (--seat ID|auto --role TITLE | --bot ID | --session-id ID). See --help. Permission requests: deny or ask parent."
    if zh:
        return f"仅本轮受控数据通道（AGENTNAVE_WORKER_PYTHON） {usage}"
    return f"This turn's data-only channel (AGENTNAVE_WORKER_PYTHON) {usage}"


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
        from agentnave.swarm import SwarmCoordinator

        self.swarm = SwarmCoordinator(conversations)
        self.mail_db = MailDB(root)
        self.queue = TurnQueue()
        self.sidecar = WorkerSidecar(
            self.mail_db,
            data_root=root,
            fetch_ref=self._fetch_authorized_ref,
            on_ask=self._on_worker_ask,
            on_swarm_action=self.swarm.handle_action,
            on_ask_wait_start=self.swarm.yield_child,
            on_ask_wait_end=self.swarm.resume_child,
            on_ask_read=self._on_ask_read,
        )
        self.continuations: dict[str, dict[str, object]] = {}
        # Non-consumed mirror of old_invocation_id -> next_invocation_id for live run-card
        # tracking after wait() pops `continuations`; cleaned up when invocations are forgotten.
        self._continuation_links: dict[str, str] = {}
        self.in_flight_steers: dict[str, tuple[int, asyncio.Event]] = {}
        self._restarting_steers: set[str] = set()
        # queue_id -> next invocation, read once by the steer that asked for the restart; wait
        # may consume `continuations` first, so the steer receipt cannot rely on it.
        self._restart_outcomes: dict[str, str] = {}
        self._boss_bot_invocations: set[str] = set()

    def restart_safe(self) -> bool:
        active = self._conversations.manager.active_ids()
        return (
            self.swarm.restart_safe()
            and self.queue.restart_safe()
            and self.sidecar.restart_safe()
            and not self.in_flight_steers
            and not self._restarting_steers
            and not self._restart_outcomes
            and not self._boss_bot_invocations.intersection(active)
            and not set(self._continuation_links.values()).intersection(active)
        )

    def continuation_next(self, invocation_id: str) -> str | None:
        cont = self.continuations.get(invocation_id)
        if isinstance(cont, dict):
            nxt = cont.get("next_invocation_id")
            if isinstance(nxt, str) and nxt:
                return nxt
        return self._continuation_links.get(invocation_id)

    def is_continuing(self, invocation_id: str) -> bool:
        return (
            invocation_id in self._restarting_steers
            or self.queue.is_transitioning(invocation_id)
            or self.queue.pending_count(invocation_id) > 0
        )

    def forget_continuation_link(self, invocation_id: str) -> None:
        active = self._conversations.manager.active_ids()
        for prev, nxt in list(self._continuation_links.items()):
            if nxt == invocation_id or (prev == invocation_id and nxt not in active):
                del self._continuation_links[prev]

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

    async def close(self) -> None:
        await self.sidecar.close()

    def on_warm_admit(self, kept: KeptProcess) -> None:
        if token := kept.prepared.extra_env.get(ENV_AUTH):
            self.sidecar.attach_kept_process(token, kept)

    def on_warm_end(self, kept: KeptProcess) -> None:
        if token := kept.prepared.extra_env.get(ENV_AUTH):
            self.sidecar.detach_kept_process(token, kept)

    def _on_worker_ask(self, invocation_id: str, record: MailRecord) -> None:
        if self.swarm.is_child(invocation_id):
            return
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
        exists, owner = self._conversations.db.conversation_workspace(conv_id)
        if not exists:
            raise ValueError(f"Unknown or inaccessible message reference {ref.message_id}")
        linked = self._conversations.db.linked_sources(binding.workspace_id, None)
        allowed_workspaces = {binding.workspace_id, *linked}
        if owner not in allowed_workspaces:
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
        resume_session: tuple[str, str] | None = None,
        swarm: SwarmSpec | None = None,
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
            swarm=swarm,
            reuse_token=reuse_token,
            defer_activate=reuse_token is not None,
        )

    def revoke_worker_channel(self, invocation_id: str, *, retain_spec: bool = False) -> None:
        self.sidecar.revoke(invocation_id, retain_spec=retain_spec)

    def mount_board(
        self, workspace_id: str | None, board_keys: Sequence[str] | None, *, zh: bool = False
    ) -> tuple[str | None, list[str]]:
        if not workspace_id or not board_keys:
            return None, []
        return mount_confirmed_facts(
            self.mail_db, workspace_id=workspace_id, board_keys=board_keys, zh=zh
        )

    def handoff_overview(self, source_workspace: str) -> dict[str, object] | None:
        return handoff_board_overview(self.mail_db, source_workspace)

    def _require_task_owner(
        self, invocation_id: str, manager_session_id: str
    ) -> tuple[Record, TaskRecord | None, str, str]:
        session = self._conversations.require_workspace(manager_session_id)
        if session is None:
            raise ValueError("manager_session_id is required")
        located = self._conversations.task_invocations.get(invocation_id)
        if located is None:
            raise KeyError(f"Unknown or non-task invocation_id {invocation_id}")
        conv_id, task_id = located
        record = self._conversations.records.get(conv_id)
        if record is None:
            raise KeyError(f"Conversation {conv_id} for invocation {invocation_id} is unavailable")
        if record.state.manager_session != session:
            raise ValueError(
                self._conversations.not_yours_error("Task", record.state.manager_session)
            )
        task = next((item for item in record.state.tasks if item.id == task_id), None)
        boss_key = self._conversations.boss_key_of(manager_session_id) or session
        return record, task, session, boss_key

    def reply_ask(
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
        waiting = self.sidecar.deliver_ask_reply(
            invocation_id, ask_id, replied.reply_text or message
        )
        receipt: dict[str, object] = {
            "invocation_id": invocation_id,
            "mode": "reply",
            "ask_id": ask_id,
            "delivery_status": "replied" if waiting else "stored",
        }
        if not waiting:
            receipt["next"] = (
                f"No worker is waiting. Reply saved for retrieval with ask-status {ask_id} "
                "during this worker turn."
            )
        return receipt

    def _on_ask_read(self, invocation_id: str, ask_id: str) -> None:
        removed = self.queue.cancel_by_ask_id(invocation_id, ask_id, "already_read_via_ask_status")
        if removed and (group := self.swarm.groups.get(invocation_id)) is not None:
            group.guidance_ids.difference_update(removed)

    async def _deliver_unwaited_ask_reply(
        self,
        *,
        record: Record,
        invocation_id: str,
        workspace_id: str,
        manager_session_id: str,
        boss_key: str,
        ask_id: str,
        message: str,
        stored_receipt: dict[str, object],
    ) -> dict[str, object]:
        if invocation_id not in self._conversations.manager.active_ids():
            return stored_receipt
        formatted = f"[Supervisor reply to ask {ask_id}]\n{message}"

        def enqueue_reply(exc: ValueError | None = None) -> dict[str, object]:
            if self.sidecar.was_ask_read(invocation_id, ask_id):
                return {
                    "invocation_id": invocation_id,
                    "mode": "reply",
                    "ask_id": ask_id,
                    "delivery_status": "replied",
                }
            group = self.swarm.groups.get(invocation_id)
            wake_lead = group is not None and invocation_id not in self._restarting_steers
            from agentnave.update_guard import UpdateGuardError, ensure_new_work_allowed

            try:
                ensure_new_work_allowed(self._conversations.root, action="排队送达答复")
            except UpdateGuardError as uexc:
                return {**stored_receipt, "fallback_reason": str(uexc)}
            try:
                queued = self.queue.enqueue(
                    invocation_id=invocation_id,
                    workspace_id=workspace_id,
                    manager_session_id=manager_session_id,
                    authorized_by=boss_key,
                    message=formatted,
                    source="reply_fallback",
                    front=wake_lead,
                    ask_id=ask_id,
                )
            except ValueError as qexc:
                return {**stored_receipt, "fallback_reason": str(qexc)}
            target = "the team lead's next wake" if wake_lead else "the next turn"
            receipt: dict[str, object] = {
                "invocation_id": invocation_id,
                "mode": "reply",
                "ask_id": ask_id,
                "delivery_status": "queued",
                "queue_id": queued.queue_id,
                "queue_depth": self.queue.pending_count(invocation_id),
                "takes_effect": "next_wake" if wake_lead else "next_turn",
                "next": (
                    f"No worker was waiting; reply queued for {target} "
                    "(cancelled automatically if read via ask-status first). Call wait for updates."
                ),
            }
            if exc is not None:
                receipt["fallback_reason"] = str(exc)
            if wake_lead and group is not None:
                group.guidance_ids.add(queued.queue_id)
            return receipt

        if (
            self._conversations.manager.supports_steer(invocation_id)
            and invocation_id not in self._restarting_steers
        ):
            task_id = self._conversations.task_invocations[invocation_id][1]
            with self._track_in_flight_steer(invocation_id):
                try:
                    audit = await self._conversations.manager.steer(
                        invocation_id, formatted, task_id=task_id
                    )
                except (
                    SteerAwaitingDelegatesError,
                    SteerUnsupportedError,
                    SteerBlockedByPromptError,
                    SteerRejectedError,
                ) as exc:
                    return enqueue_reply(exc)
                except ValueError as exc:
                    # Task ended or cancelled while attempting live steer; reply is already saved.
                    return {**stored_receipt, "fallback_reason": str(exc)}
                history_saved = self._conversations.save_steer(record, task_id, audit)
            receipt = _steer_receipt(invocation_id, audit, history_saved)
            receipt["mode"] = "reply"
            receipt["ask_id"] = ask_id
            return receipt
        return enqueue_reply()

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
        record, task, workspace_id, boss_key = self._require_task_owner(
            invocation_id, manager_session_id
        )
        if self.swarm.is_child(invocation_id):
            raise ValueError("Send guidance to the worker's team lead")
        restarting = invocation_id in self._restarting_steers
        if boss_bot_only:
            if not self.is_boss_bot_invocation(invocation_id):
                raise ValueError(
                    "send_to_agent in this mode only accepts invocations from start_bot"
                )
            if not restarting:
                self._require_running(invocation_id)
        elif task is not None and task.bot_memory_mode == "import":
            raise ValueError("send_to_agent does not accept private memory import invocations")
        if mode == "cancel_queue":
            voided = self.queue.cancel_all(invocation_id, "cancelled_by_boss")
            if group := self.swarm.groups.get(invocation_id):
                group.guidance_ids.clear()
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
            receipt = self.reply_ask(
                invocation_id=invocation_id,
                workspace_id=workspace_id,
                boss_key=boss_key,
                ask_id=ask_id,
                message=message,
            )
            if (
                not boss_bot_only
                and receipt.get("delivery_status") == "stored"
                and ask_id is not None
            ):
                return await self._deliver_unwaited_ask_reply(
                    record=record,
                    invocation_id=invocation_id,
                    workspace_id=workspace_id,
                    manager_session_id=manager_session_id,
                    boss_key=boss_key,
                    ask_id=ask_id,
                    message=message,
                    stored_receipt=receipt,
                )
            return receipt
        if not boss_bot_only and not restarting:
            self._require_running(invocation_id)

        def enqueue(exc: ValueError | None = None) -> dict[str, object]:
            group = self.swarm.groups.get(invocation_id)
            wake = (
                isinstance(exc, SteerAwaitingDelegatesError)
                and group is not None
                and group.sleeping
            )
            queued = self.queue.enqueue(
                invocation_id=invocation_id,
                workspace_id=workspace_id,
                manager_session_id=manager_session_id,
                authorized_by=boss_key,
                message=message,
                source="queue" if exc is None else "steer_fallback",
                front=wake,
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
            if wake and group is not None:
                group.guidance_ids.add(queued.queue_id)
                receipt.update(
                    takes_effect="next_wake",
                    next="Guidance queued for the team lead's next wake. Call wait for updates.",
                )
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
                SteerAwaitingDelegatesError,
                SteerUnsupportedError,
                SteerBlockedByPromptError,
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
        except (SteerAwaitingDelegatesError, SteerBlockedByPromptError) as exc:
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
        lead = spec.swarm if spec is not None else None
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
            queued: QueuedTurn | None = None
            reserved_id: str | None = None
            try:
                # Probe while the message is still queued, so cancel_queue can withdraw it meanwhile.
                probed = await self._conversations.probe_launch(
                    self._build_continuation_request(
                        record, task, session_id, head.message if head is not None else ""
                    )
                )
                queued = self.queue.pop_next(invocation_id)
                if queued is None:
                    return
                next_request = replace(
                    self._build_continuation_request(record, task, session_id, queued.message),
                    launch_probe=probed.launch_probe,
                )
                if queued.source != "steer_restart":  # that one is still the running task
                    provider_health.check_frozen(
                        self._conversations.root,
                        next_request.provider,
                        next_request.account,
                        provider_health.model_option(next_request.provider_options),
                        resume=True,
                    )
                    if lead is not None and not orchestration_enabled(lead.host):
                        raise ValueError("sub_boss is unavailable when off or meetings-only")
                worker_env: dict[str, str] | None = None
                next_general_memory = task.bot_general_memory
                bot_config = None
                resolved_skills = ()
                if task.bot is not None:
                    from agentnave.bot_roots import check_bot_continuation
                    from agentnave.bot_seats import check_session_seat
                    from agentnave.bots import (
                        find_bot,
                        general_memory_authorized,
                        verify_bot_skills,
                    )

                    bot_config = find_bot(task.bot, root=self._conversations.root)
                    check_bot_continuation(
                        bot_config, task.bot_memory_layout, self._conversations.root
                    )
                    check_session_seat(bot_config, next_request.provider, next_request.account)
                    if task.bot_memory_mode != "import":
                        resolved_skills = tuple(verify_bot_skills(bot_config))
                    authorized = general_memory_authorized(
                        self._conversations.host, self._conversations.root
                    )
                    had_general = task.bot_general_memory is not False or (
                        spec is not None
                        and spec.bot_memory is not None
                        and spec.bot_memory[1] is not None
                    )
                    if had_general and not authorized:
                        raise ValueError(
                            "General memory authorization was revoked for this host; "
                            "cannot continue a bot session that previously received general memory"
                        )
                    next_general_memory = authorized
                if spec is not None:
                    reserved_id = str(uuid.uuid4())
                    ws_id = record.state.manager_session or queued.workspace_id
                    iso_root = (
                        Path(task.isolation_path) if task.isolation_path else spec.isolated_root
                    )
                    if iso_root is not None and not iso_root.is_dir():
                        iso_root = None
                    next_bot_memory = spec.bot_memory
                    if task.bot is not None and next_bot_memory is not None:
                        from agentnave.bot_memory import BotMemoryScope
                        from agentnave.bots import memory_root

                        next_bot_memory = BotMemoryScope(
                            next_bot_memory[0],
                            memory_root(self._conversations.root) if next_general_memory else None,
                            scoped=task.bot_memory_layout == 3,
                            project=task.bot_project.key if task.bot_project is not None else None,
                        )
                    if lead is not None:
                        # Same authority, own group: a continued lead still dispatches (ADR-0160).
                        lead = replace(
                            lead,
                            root_invocation_id=reserved_id,
                            group_conversation_id=record.state.id,
                        )
                    worker_env = await self.register_worker_channel(
                        invocation_id=reserved_id,
                        workspace_id=ws_id,
                        conversation_id=record.state.id,
                        allowed_refs=spec.allowed_refs,
                        isolated_root=iso_root,
                        bot_memory=next_bot_memory,
                        allow_ask=spec.allow_ask,
                        resume_session=(next_request.provider, session_id),
                        swarm=lead,
                    )
                    if lead is not None:  # nothing awaits from here to the start
                        self.swarm.track(lead, iso_root, spec.allowed_refs)
                        self.swarm.bind(reserved_id, record.state.id, ws_id)
                if bot_config is not None:
                    from agentnave.adapters import get_adapter
                    from agentnave.bots import build_bot_context, memory_root
                    from agentnave.collab.sidecar import ENV_PYTHON

                    legacy_persona = (
                        get_adapter(bot_config.provider).persona_filename
                        if bot_config.provider is not None
                        else None
                    )
                    fresh_context = build_bot_context(
                        bot_config,
                        persona_filename=legacy_persona,
                        general_memory_root=(
                            memory_root(self._conversations.root) if next_general_memory else None
                        ),
                        worker_command=(
                            worker_cli_command(worker_env.get(ENV_PYTHON))
                            if worker_env is not None
                            else None
                        ),
                        resolved_skills=resolved_skills,
                        project=task.bot_project.key if task.bot_project is not None else None,
                        importing=task.bot_memory_mode == "import",
                    )
                    next_request = replace(next_request, bot_context=fresh_context)
                started = self._conversations.start_task(
                    next_request,
                    None,
                    record.state.id,
                    manager_model=task.manager_model,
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
                    bot_general_memory=next_general_memory,
                    bot_memory_layout=task.bot_memory_layout,
                    bot_project=task.bot_project,
                    lineage=TaskLineage(reserved_id, reserved_id, 1, swarm_role="sub_boss")
                    if lead is not None and reserved_id is not None
                    else None,
                    on_turn_complete=self.swarm.turn_complete if lead is not None else None,
                    explicit_model=task.explicit_model,
                )
                if reserved_id is not None:
                    self.sidecar.bind_conversation(
                        started.invocation_id,
                        started.conversation_id,
                        workspace_id=record.state.manager_session,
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
                self._continuation_links[invocation_id] = started.invocation_id
            except Exception as exc:
                if reserved_id is not None:
                    self.swarm.forget(reserved_id)
                    self.revoke_worker_channel(reserved_id)
                _LOG.warning(
                    "Auto-continuation of queued turn failed for %s: %s", invocation_id, exc
                )
                reason = f"auto_resume_failed: {exc}"
                if queued is not None:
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
            return replace(
                original,
                prompt=message,
                session_id=session_id,
                worker_channel=None,
                context_data="",
                mcp_bridge=None,  # start_task reads what the user assigns now
            )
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
            swarm_role=task.swarm_role,
        )
