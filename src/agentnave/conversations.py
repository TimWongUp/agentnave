"""Saved conversations, reviewable shows, and tray view snapshots."""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO, Literal, cast
from uuid import uuid4

from agentnave import accounts, provider_health
from agentnave.account_limits import (
    AccountSlotClaim,
    acquire_slot,
    check_account,
    claim_known_slots,
)
from agentnave.adapters import get_adapter
from agentnave.adapters.base import PreparedCommand
from agentnave.bots import STEWARD_BOT_ID
from agentnave.collab.dropbox import cleanup_invocation_dropbox
from agentnave.collab.service import worker_channel_instruction
from agentnave.collab.sidecar import ENV_PYTHON
from agentnave.conversations_store import (
    _CONNECTION_ID,
    _LIVE_SECONDS,
    _MANAGER_STARTED_AT,
    _MAX_FORWARD,
    _RELAY_SESSION,
    _ROLE_MAX_LENGTH,
    _STALE_LIVE_SECONDS,
    _UNRECEIVED_ROUND_SECONDS,
    Access,
    CommittedEntry,
    ConversationStore,
    Decision,
    ForwardError,
    TaskStart,
    _entry_source,
    _find,
    _host_label,
    _json,
    _project,
    _task_source,
    entry_message_id,
    forwarded_prompt,
    naming_peers,
    normalize_access,
    normalize_role,
    settle_bot_memory,
    task_message_id,
)
from agentnave.core import TurnCompleteCallback
from agentnave.dispatch_prompt import chinese_task
from agentnave.group import (
    Entry,
    Group,
    GroupSeat,
    Round,
    SeatState,
)
from agentnave.handoff import linked_source_prefix
from agentnave.host import HostName, RetiredHostName
from agentnave.isolated import ClaimedIsolation, CreatedIsolation, IsolationLease
from agentnave.isolated.prompts import TaskIsolationInfo
from agentnave.library import LibraryConfigError, resolve_bot_mcp_bridge
from agentnave.locks import release_and_remove
from agentnave.member_names import seat_identity, task_identity
from agentnave.members import (
    CapacityError,
    ProviderName,
    SettingsFileError,
    apply_member,
    apply_permission,
    read_max_running,
    read_members,
    read_permissions,
    validate_provider_options,
)
from agentnave.models import (
    BotMcpBridgeSpec,
    InvocationRequest,
    InvocationResult,
    InvocationStatus,
    ProviderOption,
    RoundOrder,
)
from agentnave.store import (
    BotProjectRecord,
    Conversation,
    EntryRecord,
    Record,
    Review,
    RoundRecord,
    SeatRecord,
    SessionRecord,
    StoredBotMemoryMode,
    TaskLineage,
    TaskRecord,
    now,
)
from agentnave.task_isolation import (
    IsolationHold,
    acquire_isolation,
    hold_from_acquired,
    may_touch_isolated_dirs,
    needs_resumed_rebuild,
    rebuild_resumed_isolation,
    release_acquired,
    release_hold,
)
from agentnave.task_start import check_foreign_session, latest_session_task
from agentnave.threaded import to_thread_keeping, to_thread_uninterrupted
from agentnave.transport.artifacts import isolation_facts
from agentnave.transport.attachments import (
    WORKTREE_ATTACH,
    drop_registered_package,
    worktree_package,
    write_package,
)
from agentnave.transport.forward import Forwarded, plan_forwards, slice_forward
from agentnave.transport.references import ForwardMode, ForwardSpecs, parse_reference


def _missing_forward(message_id: str) -> ForwardError:
    return ForwardError(f"forward id {message_id} does not exist")


@dataclass
class _TaskStartup:
    record: Record | None = None
    native_lock: IO[bytes] | None = None
    hold: IsolationHold | None = None
    owns_hold: bool = False
    cleanup_paths: tuple[Path, ...] = ()
    started: bool = False
    slot: AccountSlotClaim | None = None
    reserved_id: str | None = None
    attachment: Path | None = None
    transport_warnings: tuple[str, ...] = ()
    worker_channel_env: dict[str, str] | None = None
    on_turn_complete: TurnCompleteCallback | None = None
    on_cancel: Callable[[str], None] | None = None
    keep_warm: bool = True
    # The record was bound under native_lock, ownership checked; start_task reuses the binding.
    bound: bool = False


def _saved_seat_options(seat: SeatRecord) -> dict[str, ProviderOption]:
    """A seat saved before ADR-0136 drops the options its CLI no longer takes. An isolated one
    also carries restricted_tools and none of the App's settings; it takes them now, as a new
    isolated seat does."""
    provider = cast(ProviderName, seat.provider)
    try:
        retired = get_adapter(provider).retired_options
    except ValueError:  # a retired CLI: only its own seat fails, when it is dispatched
        return dict(seat.provider_options)
    options = {k: v for k, v in seat.provider_options.items() if k not in retired}
    if seat.provider_options.get("restricted_tools") is not True:
        return options
    permissions, document = read_permissions(), read_members()
    try:
        options, _ = apply_member(
            document, "discussion", provider, options, frozenset(), permissions=permissions
        )
    except SettingsFileError:
        raise
    except ValueError:  # the CLI left the App's lists: its permission tier still applies
        apply_permission(permissions, provider, {}, options, [])
    return options


class Conversations(ConversationStore):
    """Saved groups and private task history, with review and tray view snapshots.

    Writes take the conversation's OS lock; idle conversations release it once saved.
    Running processes never survive a restart.
    """

    def _seat_mcp_bridge(self, seat: GroupSeat) -> BotMcpBridgeSpec | None:
        if seat.bot_id is None or seat.bot_id == STEWARD_BOT_ID:
            return None
        try:
            return resolve_bot_mcp_bridge(self.root, seat.bot_id)
        except LibraryConfigError as exc:
            raise ValueError(str(exc)) from None

    def open_show(
        self,
        title: str,
        cwd: Path | None,
        seats: list[GroupSeat],
        *,
        review: bool,
        isolated: bool,
        manager_session_id: str | None = None,
        host: HostName | RetiredHostName | Literal["bot-room"] | None = None,
    ) -> Record:
        manager_session = self.new_manager_session(manager_session_id)
        seats = [
            replace(seat, role=normalize_role(seat.role), access=normalize_access(seat.access))
            for seat in seats
        ]
        conversation_id = uuid4().hex
        directory = self._seats_directory(conversation_id)
        if isolated:
            # Own seat directories keep seats apart; the meeting prompt keeps them to answering
            # (ADR-0136).
            cwd = directory
            seats = [replace(seat, cwd=directory / seat.id) for seat in seats]
        elif cwd is None:
            raise ValueError("cwd is required unless isolated is true")
        try:
            if isolated:
                directory.mkdir(parents=True, mode=0o700)
                for seat in seats:
                    seat.cwd.mkdir(parents=True, mode=0o700)
            group = self.open(cwd, seats, conversation_id)
            group.isolated = isolated
            state = Conversation(
                id=conversation_id,
                title=title,
                kind="show",
                host=host,
                cwd=str(group.cwd),
                review=review,
                isolated=isolated,
                seats=[
                    SeatRecord(
                        id=seat.id,
                        provider=seat.provider,
                        provider_options=dict(seat.provider_options),
                        account=seat.account,
                        account_label=accounts.label_of(seat.account),
                        cwd=str(seat.cwd),
                        role=seat.role,
                        access=normalize_access(seat.access),
                        bot=seat.bot_id,
                        bot_dir=seat.bot_dir,
                        room_id=seat.room_id,
                    )
                    for seat in group.seats.values()
                ],
                sessions={seat_id: SessionRecord() for seat_id in group.seats},
            )
            if manager_session is not None:
                self.validate_manager_workspace(manager_session_id, manager_session)
            record = self._create(state, manager_session)
            self._release_idle(record)
            return record
        except BaseException:
            self._groups.pop(conversation_id, None)
            if isolated:
                shutil.rmtree(directory, ignore_errors=True)
            raise

    def _group(self, group_id: str) -> Group:
        record = self.writable(group_id)
        if group_id not in self._groups:
            if record.state.kind != "show":
                raise KeyError(f"conversation {group_id} is not a meeting")
            state = record.state
            assert state.cwd is not None
            group = Group(
                state.id,
                Path(state.cwd),
                {
                    seat.id: GroupSeat(
                        seat.id,
                        seat.provider,
                        _saved_seat_options(seat),
                        Path(seat.cwd),
                        seat.role,
                        seat.access,
                        seat.account,
                        seat.account_label,
                        bot_id=seat.bot,
                        bot_dir=seat.bot_dir,
                        room_id=seat.room_id,
                    )
                    for seat in state.seats
                },
                [
                    Entry(
                        round=item.round,
                        kind=item.kind,
                        seat_id=item.seat,
                        text=item.text,
                        manager_host=item.manager_host,
                        manager_model=item.manager_model,
                        reported_model=item.reported_model,
                        manager_reported_model=item.manager_reported_model,
                        forward_id=item.forward_id,
                        forward_source=item.forward_source,
                        checkpoint=item.checkpoint,
                        capture_incomplete=item.capture_incomplete,
                        forward_mode=item.forward_mode,
                        forward_max_chars=item.forward_max_chars,
                        bot_offer=item.bot_offer,
                    )
                    for item in state.entries
                ],
                {
                    seat_id: SeatState(saved.session_id, saved.cursor)
                    for seat_id, saved in state.sessions.items()
                },
                max((round_.number for round_ in state.rounds), default=0),
                isolated=state.isolated,
            )
            self.adopt(group)
        return super()._group(group_id)

    def check_group_owner(self, group_id: str, manager_session_id: str | None) -> None:
        """Reject a foreign workspace before acquiring any write lock or persisting crash recovery."""
        existing = self.record(group_id)
        session = self._manager_session(manager_session_id)
        if session is not None and session != existing.state.manager_session:
            raise ValueError(self._not_yours("Group", existing.state.manager_session))

    def has_running_round(self, group_id: str) -> bool:
        group = self._groups.get(group_id)
        return group is not None and group.active is not None

    def run(
        self,
        group_id: str,
        seat_ids: list[str],
        order: RoundOrder,
        prompt: str,
        instructions: dict[str, str],
        *,
        manager_host: str | None = None,
        manager_model: str | None = None,
        manager_session_id: str | None = None,
        manager_reported_model: str | None = None,
        forward: ForwardSpecs | None = None,
        forward_mode: ForwardMode = "auto",
        board_context: str | None = None,
        allow_pass: bool = False,
        is_winding_down: bool = False,
        speaker_label: str | None = None,
        bot_contexts: Mapping[str, str] | None = None,
        bot_dirs: Mapping[str, str] | None = None,
        seat_channels: dict[str, tuple[str, dict[str, str]]] | None = None,
        seat_hooks: dict[str, tuple[TurnCompleteCallback, Callable[[str], None]]] | None = None,
    ) -> Round:
        with self._writing(group_id):
            group = self._group(group_id)
            state = self.records[group_id].state
            # The identity may come from the argument or the injected environment alike.
            session = self._manager_session(manager_session_id)
            if session is not None and session != state.manager_session:
                raise ValueError(self._not_yours("Group", state.manager_session))
            if state.pending_review():
                raise ValueError("answers are waiting for review; call decide_answers first")
            if group.active is not None:
                raise ValueError("this group already has a running round; wait for or cancel it")
            provider_health.check(
                self.root,
                (
                    (
                        seat.provider,
                        seat.account,
                        provider_health.model_option(seat.provider_options),
                    )
                    for seat in state.seats
                    if seat.id in seat_ids
                ),
            )
            # A parallel round starts every seat at once; a serial one runs a seat at a time.
            self._check_capacity(len(seat_ids) if order == "parallel" else 1)
            manager_reported = self._manager_model(state.manager_session) or manager_reported_model
            added = [
                Entry(
                    group.rounds + 1,
                    "forward",
                    text=item.text,
                    manager_host=manager_host or self.host.name,
                    manager_model=manager_model,
                    manager_reported_model=manager_reported,
                    forward_id=item.message_id,
                    forward_source=item.source,
                    capture_incomplete=item.capture_incomplete,
                    forward_mode=forward_mode,
                    forward_max_chars=item.max_chars,
                )
                for item in self._resolve_forwards(forward, session)
            ]
            previous_seats = dict(group.seats) if (bot_contexts or bot_dirs) else None
            if bot_contexts or bot_dirs:
                for sid in set(bot_contexts or ()) | set(bot_dirs or ()):
                    if sid in group.seats:
                        group.seats[sid] = replace(
                            group.seats[sid],
                            bot_context=(
                                bot_contexts[sid]
                                if bot_contexts and sid in bot_contexts
                                else group.seats[sid].bot_context
                            ),
                            bot_dir=(
                                bot_dirs[sid]
                                if bot_dirs and sid in bot_dirs
                                else group.seats[sid].bot_dir
                            ),
                        )
            group.entries.extend(added)
            try:
                return super().run(
                    group_id,
                    seat_ids,
                    order,
                    prompt,
                    instructions,
                    manager_host=manager_host or self.host.name,
                    manager_model=manager_model,
                    manager_reported_model=manager_reported,
                    board_context=board_context,
                    allow_pass=allow_pass,
                    is_winding_down=is_winding_down,
                    speaker_label=speaker_label,
                    seat_channels=seat_channels,
                    seat_hooks=seat_hooks,
                )
            except BaseException:
                # An input rejection happens before the task entry is appended; keep the rollback
                # conservative so a later failure could never drop committed entries.
                if previous_seats is not None:
                    group.seats.clear()
                    group.seats.update(previous_seats)
                if added and group.entries[-len(added) :] == added:
                    del group.entries[-len(added) :]
                raise

    def retry(
        self, group_id: str, seat_ids: list[str], *, manager_session_id: str | None = None
    ) -> Round:
        with self._writing(group_id):
            self._group(group_id)
            state = self.records[group_id].state
            session = self._manager_session(manager_session_id)
            if session is not None and session != state.manager_session:
                raise ValueError(self._not_yours("Group", state.manager_session))
            self._validate_retry(group_id, seat_ids)
            provider_health.check(
                self.root,
                (
                    (
                        seat.provider,
                        seat.account,
                        provider_health.model_option(seat.provider_options),
                    )
                    for seat in state.seats
                    if seat.id in seat_ids
                ),
            )
            self._check_capacity(len(seat_ids))
            return super().retry(group_id, seat_ids)

    def _claim_accounts(self, seats: list[GroupSeat]) -> list[AccountSlotClaim | None]:
        return claim_known_slots([(seat.provider, seat.account) for seat in seats])

    def _release_seat_channel(self, invocation_id: str) -> None:
        self.collab.revoke_worker_channel(invocation_id)

    def post(
        self,
        conversation_id: str,
        text: str,
        *,
        checkpoint: bool = False,
        manager_model: str | None = None,
        manager_session_id: str | None = None,
    ) -> None:
        with self._writing(conversation_id):
            group = self._group(conversation_id)
            state = self.records[conversation_id].state
            session = self._manager_session(manager_session_id)
            if session is not None and session != state.manager_session:
                raise ValueError(self._not_yours("Group", state.manager_session))
            if group.active is not None or state.pending_review():
                raise ValueError("post only between rounds, with no answers pending review")
            group.entries.append(
                Entry(
                    group.rounds,
                    "host",
                    text=text,
                    checkpoint=checkpoint,
                    manager_host=self.host.name,
                    manager_model=manager_model,
                    manager_reported_model=self._manager_model(state.manager_session),
                )
            )
            try:
                self._save(group)
            except OSError:
                group.entries.pop()
                raise

    def decide(self, round_id: str, decisions: dict[str, Decision]) -> RoundRecord:
        """Validate the whole batch, save it, then let the round (or saved history) apply it."""
        record = next((item for item in self.records.values() if _find(item.state, round_id)), None)
        if record is None and (saved_in := self.db.round_conversation(round_id)) is not None:
            record = self.load(saved_in)
        if record is None or _find(record.state, round_id) is None:
            raise KeyError(f"unknown round_id: {round_id}")
        with self._writing(record.state.id) as record:
            saved = _find(record.state, round_id)
            if saved is None:
                raise KeyError(f"unknown round_id: {round_id}")
            if not decisions:
                raise ValueError("decisions must name at least one seat")
            live = self._rounds.get(round_id)
            # A round of this process keeps its reviews in memory; a restored one only on disk.
            current: dict[str, Review | None] = (
                self.reviews.setdefault(round_id, {})
                if live is not None
                else {seat.seat_id: seat.review for seat in saved.seats}
            )
            for seat_id, decision in decisions.items():
                review = current.get(seat_id)
                if review is None:
                    raise ValueError(f"seat {seat_id} has no answer to review in this round")
                if review not in ("pending", decision):
                    raise ValueError(f"seat {seat_id} was already decided: {review}")
                if live is not None and live.cancelling and review == "pending":
                    # Cancel keeps undecided answers private; a late publish must not slip in.
                    raise ValueError(
                        "this round is being cancelled; undecided answers stay private"
                    )
            if live is not None:
                before = dict(current)
                current.update(decisions)
                try:
                    self._save(live.group)
                except OSError:
                    current.clear()
                    current.update(before)
                    raise
                live.notify()
            else:
                for seat in saved.seats:
                    if seat.seat_id in decisions:
                        seat.review = decisions[seat.seat_id]
                added: list[EntryRecord] = []
                if not saved.pending_review():
                    added = record.state.commit_ended(saved)  # what the stopped round left
                self._persist(record)
                group = self._groups.get(record.state.id)
                if group is not None:
                    group.entries.extend(
                        Entry(
                            round=item.round,
                            kind=item.kind,
                            seat_id=item.seat,
                            text=item.text,
                            manager_host=item.manager_host,
                            manager_model=item.manager_model,
                            reported_model=item.reported_model,
                            manager_reported_model=item.manager_reported_model,
                            forward_id=item.forward_id,
                            forward_source=item.forward_source,
                            checkpoint=item.checkpoint,
                            capture_incomplete=item.capture_incomplete,
                            forward_mode=item.forward_mode,
                            forward_max_chars=item.forward_max_chars,
                            bot_offer=item.bot_offer,
                        )
                        for item in added
                    )
            self._ensure_live_writer(record)
            result = _find(record.state, round_id)
            assert result is not None
            return result

    def workspace_id(self, manager_session_id: str | None) -> str | None:
        return self._manager_session(manager_session_id)

    def reading_workspace(self, manager_session_id: str | None) -> str | None:
        """The calling boss's workspace for reading history; one it handed over still reads as
        its own, also after it passed one it had claimed. None without a boss identity."""
        boss = self._boss(manager_session_id)
        if boss is None:
            return None
        workspace, away = self.db.resolve(boss[0])
        return away.id if away is not None else workspace

    def invocation_workspaces(self) -> dict[str, str | None]:
        """The workspace each private task or meeting seat run of this server works for."""

        def owner(conversation_id: str) -> str | None:
            record = self.records.get(conversation_id)
            return record.state.manager_session if record is not None else None

        found = {
            invocation_id: owner(conversation_id)
            for invocation_id, (conversation_id, _) in self.task_invocations.items()
        }
        for round_ in (*self._completed_rounds.values(), *self._rounds.values()):
            for run in round_.runs:
                if run.invocation_id is not None:
                    found[run.invocation_id] = owner(round_.group.id)
        return found

    def running_writer_cwds(
        self, manager_session_id: str | None, *, workspace: str | None = None
    ) -> list[Path]:
        """Where this boss's running private write tasks work; every boss's without an identity,
        as with the inbox. workspace names the boss's workspace directly instead."""
        if workspace is None:
            try:
                workspace = self.inbox_key(manager_session_id)
            except ValueError:
                workspace = None
        found: list[Path] = []
        for listing in self.manager.list_invocations():
            location = self.task_invocations.get(listing.invocation_id)
            if listing.status is not None or listing.read_only or location is None:
                continue
            record = self.records.get(location[0])
            if record is None or (
                workspace is not None and record.state.manager_session != workspace
            ):
                continue
            task = next((item for item in record.state.tasks if item.id == location[1]), None)
            if task is not None and task.access == "write":
                found.append(listing.cwd)
        # Write seats of running rounds, such as a bot room seat sleeping on its children. A
        # Bot room seat has no read/write setting and runs on the Bot's own permission tier, so
        # it always counts as a writer (ADR-0152).
        for round_ in list(self._rounds.values()):
            if round_.finished:
                continue
            record = self.records.get(round_.group.id)
            if workspace is not None and (
                record is None or record.state.manager_session != workspace
            ):
                continue
            for run in round_.runs:
                seat = round_.group.seats.get(run.seat_id)
                if (
                    run.status == "running"
                    and seat is not None
                    and (seat.access == "write" or seat.room_id is not None)
                ):
                    found.append(seat.cwd)
        return found

    def inbox_key(self, manager_session_id: str | None) -> str | None:
        """Normalized workspace key used to scope inbox waits for this boss chat."""
        return self._manager_session(manager_session_id, strict=False)

    def inbox(self, manager_session_id: str | None) -> tuple[list[str], list[str]]:
        """This server's task invocations and rounds whose end no caller has received yet.

        With a boss identity (argument or host_session_id) only that boss's
        conversations count; without one, every handle of this server. Oldest first.
        """
        session = self.inbox_key(manager_session_id)

        def mine(conversation_id: str) -> bool:
            if session is None:
                return True
            record = self.records.get(conversation_id)
            return record is not None and record.state.manager_session == session

        known = {listing.invocation_id for listing in self.manager.list_invocations()}
        self.delivered_tasks &= known
        tasks = [
            invocation_id
            for invocation_id, (conversation_id, _) in self.task_invocations.items()
            if invocation_id in known
            and invocation_id not in self.delivered_tasks
            and not self.collab.swarm.is_child(invocation_id)
            and mine(conversation_id)
        ]
        rounds = {**self._completed_rounds, **self._rounds}
        self.delivered_rounds &= set(rounds)
        pending = sorted(
            (
                round_
                for round_id, round_ in rounds.items()
                if round_id not in self.delivered_rounds and mine(round_.group.id)
            ),
            key=lambda round_: round_.started_at,
        )
        return tasks, [round_.id for round_ in pending]

    # Forwards

    def _resolve_forwards(
        self, forward: ForwardSpecs | None, manager_session: str | None
    ) -> list[Forwarded]:
        """Validate and read every referenced message; reject the whole batch on any problem."""
        if not forward:
            return []
        if len(forward) > _MAX_FORWARD:
            raise ForwardError(f"forward accepts at most {_MAX_FORWARD} message ids")
        keys = [item if isinstance(item, str) else item.model_dump_json() for item in forward]
        repeated = sorted({item for item in keys if keys.count(item) > 1})
        if repeated:
            raise ForwardError("forward message ids must be unique: " + ", ".join(repeated))
        if manager_session is None:
            raise ForwardError(
                "forwarding needs a known manager session; pass manager_session_id or "
                "configure AGENTNAVE_HOST_SESSION_ID"
            )
        boss = self._bosses.get(manager_session)
        linked = self.db.linked_sources(manager_session, boss[0] if boss else None)
        try:
            selected: list[Forwarded] = []
            for item in forward:
                value = item if isinstance(item, str) else item.message_id
                ref = parse_reference(value)
                source = self._resolve_forward(ref.message_id, manager_session, linked)
                if isinstance(item, str) and not (ref.anchor or ref.sha):
                    selected.append(source)
                else:
                    index = self.db.message_index(
                        source.message_id, source.text, source.capture_incomplete
                    )
                    selected.append(slice_forward(source, item, index))
            return selected
        except ForwardError:
            raise
        except ValueError as exc:
            raise ForwardError(f"Invalid forward: {exc}") from exc

    def _resolve_forward(
        self, message_id: str, manager_session: str, linked: set[str] | frozenset[str] = frozenset()
    ) -> Forwarded:
        parts = message_id.split(":")
        if len(parts) != 3 or parts[1] not in ("t", "e"):
            raise ForwardError(f"forward id {message_id} is not a workspace message id")
        conversation_id, kind, local = parts
        # Only the referenced conversation, read again if another server saved it since.
        record = self.load(conversation_id)
        if record is None or (kind == "e" and record.state.kind != "show"):
            raise _missing_forward(message_id)
        source_workspace = record.state.manager_session
        prefix = ""
        if source_workspace != manager_session:
            if source_workspace is None or source_workspace not in linked:
                raise ForwardError(f"forward id {message_id} is not in this manager workspace")
            prefix = linked_source_prefix(self.db, source_workspace)
        if kind == "t":
            task = next((item for item in record.state.tasks if item.id == local), None)
            if task is None:
                raise _missing_forward(message_id)
            if task.status == "running" or task.id in self.running_tasks:
                raise ForwardError(f"forward id {message_id} is still running")
            if task.status != "succeeded":
                raise ForwardError(
                    f"forward id {message_id} is not a succeeded task: {task.status}"
                )
            return Forwarded(
                message_id,
                task.output,
                prefix
                + _task_source(task, task_identity(record.state, task, naming_peers(record))),
                capture_incomplete=task.capture_incomplete,
            )
        if not local.isascii() or not local.isdigit():
            raise _missing_forward(message_id)
        index = int(local)
        if index >= len(record.state.entries):
            raise _missing_forward(message_id)
        entry = record.state.entries[index]
        if entry.kind == "absent":
            raise ForwardError(f"forward id {message_id} is an absent entry, not a message")
        if entry.kind not in ("answer", "host", "task", "forward"):
            raise ForwardError(f"forward id {message_id} is not a committed message")
        return Forwarded(
            message_id,
            entry.text or "",
            prefix + _entry_source(record.state, entry),
            capture_incomplete=entry.capture_incomplete,
        )

    def task_message_id(self, invocation_id: str) -> str | None:
        """The saved task's message id, once it reached a terminal state."""
        found = self.task_invocations.get(invocation_id)
        if found is None:
            return None
        conversation_id, task_id = found
        record = self.records.get(conversation_id)
        if record is None:
            return None
        task = next((item for item in record.state.tasks if item.id == task_id), None)
        if task is None or task.status == "running":
            return None
        return task_message_id(conversation_id, task_id)

    def round_conversation(self, round_id: str) -> str | None:
        for record in self.records.values():
            if _find(record.state, round_id) is not None:
                return record.state.id
        return None

    def committed_entries(self, conversation_id: str, number: int) -> list[CommittedEntry]:
        """Entries of one round in append order; ids stay stable across restarts."""
        record = self.record(conversation_id)
        return [
            CommittedEntry(
                entry_message_id(conversation_id, index),
                entry.kind,
                entry.round,
                entry.seat,
                seat_identity(
                    record.state, entry.seat, reported=entry.reported_model, number=entry.round
                )
                if entry.seat is not None
                else None,
            )
            for index, entry in enumerate(record.state.entries)
            if entry.round == number
        ]

    # Tasks

    def capacity(self) -> tuple[int, int]:
        """CLI runs active or held for a serial round's next seat, and the App's limit."""
        active = self.manager.active_ids()
        # A bot asleep while its delegated children run holds no CLI process (ADR-0144 §8).
        running = self.manager.running_cli_ids()
        # A serial round between seats, or waiting on a review, keeps a slot for its next seat.
        held = sum(
            1
            for round_ in self._rounds.values()
            if round_.order == "serial"
            and not round_.finished
            and not round_.cancelling
            and any(run.status == "pending" for run in round_.runs)
            and not any(run.invocation_id in active for run in round_.runs)
        )
        return len(running) + held, read_max_running()

    def _check_capacity(self, needed: int) -> None:
        """Refuse work that would run more CLI processes at once than the App allows."""
        running, limit = self.capacity()
        if running + needed > limit:
            raise CapacityError(
                f"{running} CLI runs are active or held by serial rounds for their next seat, and "
                f"this would start {needed}; the AgentNave App limits this server to {limit} at "
                "once. Wait for some to finish, then retry"
            )

    def resume_task(
        self,
        session_id: str,
        provider: ProviderName | None,
        manager_session_id: str | None,
        *,
        workspace: str | None = None,
    ) -> TaskRecord | None:
        manager_session = (
            workspace if workspace is not None else self._manager_session(manager_session_id)
        )
        return latest_session_task(
            self.session_records(session_id),
            session_id,
            provider,
            manager_session,
        )

    def task_workspace(self, task: TaskRecord) -> str | None:
        """The workspace of the conversation that holds this task record."""
        return next(
            (
                record.state.manager_session
                for record in self.records.values()
                if any(item is task for item in record.state.tasks)
            ),
            None,
        )

    async def probe_launch(self, request: InvocationRequest) -> InvocationRequest:
        """Ask the CLI what its launch needs, off the event loop, before the synchronous
        start_task. Call it before taking slots or directories: cancelling here holds nothing."""
        probe = get_adapter(request.provider).launch_probe(request)
        if probe is None:
            return request
        running = asyncio.ensure_future(asyncio.to_thread(probe))
        self._launch_probes += 1
        # Counted until the thread ends: a cancelled dispatch leaves it, and its CLI, running.
        running.add_done_callback(self._launch_probe_ended)
        return replace(request, launch_probe=await asyncio.shield(running))

    def _launch_probe_ended(self, _running: asyncio.Future[object]) -> None:
        self._launch_probes -= 1

    def start_task(
        self,
        request: InvocationRequest,
        title: str | None,
        conversation_id: str | None,
        *,
        manager_model: str | None = None,
        manager_session_id: str | None = None,
        role: str | None = None,
        seat: str | None = None,
        forward: ForwardSpecs | None = None,
        forward_mode: ForwardMode = "auto",
        access: str | None = None,
        isolation_requested: bool = False,
        isolation_ref: str | None = None,
        hold: IsolationHold | None = None,
        manager_workspace: str | None = None,
        board_keys: list[str] | None = None,
        reserved_id: str | None = None,
        worker_channel_env: dict[str, str] | None = None,
        bot: str | None = None,
        bot_dir: str | None = None,
        bot_memory_mode: StoredBotMemoryMode | None = None,
        bot_general_memory: bool | None = None,
        bot_memory_layout: Literal[3] | None = None,
        bot_project: BotProjectRecord | None = None,
        lineage: TaskLineage | None = None,
        on_turn_complete: TurnCompleteCallback | None = None,
        on_cancel: Callable[[str], None] | None = None,
        keep_warm: bool = True,
        explicit_model: bool = False,
    ) -> TaskStart:
        """Start one private task.

        hold is an isolated directory the caller acquired ahead (see acquire_task_isolation);
        the caller then also gives it back when this raises. Without one, it is acquired here.
        keep_warm=False: a one-off run nobody resumes never keeps its process (ADR-0146).
        """
        role = normalize_role(role)
        declared = normalize_access(access)
        if isolation_requested and request.session_id is not None:
            raise ValueError("isolation cannot be combined with session_id")
        # A delegated child inherits its parent's already validated workspace (ADR-0144 §8).
        inherited = lineage is not None and lineage.parent_invocation_id is not None
        if manager_workspace is not None and not inherited:
            self.validate_manager_workspace(manager_session_id, manager_workspace)
        manager_session = manager_workspace or (
            self.new_manager_session(manager_session_id)
            if conversation_id is None and request.session_id is None
            else self._manager_session(manager_session_id)
        )
        if isolation_requested and manager_session is None:
            raise ValueError(
                "isolation needs a known manager session; pass manager_session_id or "
                "configure AGENTNAVE_HOST_SESSION_ID"
            )
        forwarded = self._resolve_forwards(forward, manager_session)
        prompt = request.prompt  # Keep the manager's own text as the saved task prompt.
        self.manager.check_start(request)
        self._check_capacity(1)
        startup = _TaskStartup(
            hold=hold,
            owns_hold=hold is None,
            reserved_id=reserved_id,
            worker_channel_env=worker_channel_env,
            on_turn_complete=on_turn_complete,
            on_cancel=on_cancel,
            keep_warm=keep_warm,
        )
        try:
            if conversation_id:
                startup.record = self.writable(conversation_id)
                if startup.record.state.manager_session != manager_session:
                    raise ValueError(
                        self._not_yours("Task conversation", startup.record.state.manager_session)
                    )
                if startup.record.state.kind != "task":
                    raise ValueError("Tasks need a task conversation")
            # Taken before anything is saved or prepared; the run holds it until it ends. A
            # request whose options no CLI takes is refused first, so it creates nothing.
            validate_provider_options(request)
            startup.slot = acquire_slot(request.provider, request.account)
            if startup.hold is None:
                startup.hold = self._acquire_hold(
                    request,
                    manager_session,
                    isolation_requested=isolation_requested,
                    isolation_ref=isolation_ref,
                )
            request = replace(startup.hold.request, dispatch_role=role)
            if forwarded:
                request = self._prepare_forward_delivery(
                    startup,
                    request,
                    forwarded,
                    forward_mode,
                    conversation_id,
                    manager_session,
                    title,
                )
            if board_keys:
                board_block, board_warnings = self.collab.mount_board(
                    manager_session, board_keys, zh=chinese_task(request.prompt)
                )
                if board_warnings:
                    startup.transport_warnings = (*startup.transport_warnings, *board_warnings)
                if board_block is not None:
                    request = replace(
                        request,
                        context_data="\n\n".join(filter(None, (board_block, request.context_data))),
                    )
            if worker_channel_env and not request.bot_context:
                # A bot's context already carries the channel usage (build_bot_context).
                instruction = worker_channel_instruction(
                    worker_channel_env.get(ENV_PYTHON),
                    allow_ask=self.collab.sidecar.allows_ask(reserved_id),
                    sub_boss=request.swarm_role == "sub_boss",
                    zh=chinese_task(request.prompt),
                )
                request = replace(request, worker_channel=instruction)
            if (
                bot is not None
                and bot != STEWARD_BOT_ID
                and bot_memory_mode != "import"
                and request.mcp_bridge is None
            ):
                try:
                    bridge = resolve_bot_mcp_bridge(self.root, bot)
                except LibraryConfigError as exc:
                    raise ValueError(str(exc)) from None
                if bridge is not None:
                    request = replace(request, mcp_bridge=bridge)
            prepared = self.manager.prepare(request)
            # Later turns copy this request and must not reuse the answer.
            request = replace(request, launch_probe=None)
            startup.cleanup_paths = tuple(Path(path) for path in prepared.cleanup_paths)
            # Held by the run until it ends: no other server can resume this session meanwhile.
            if startup.native_lock is None:
                startup.native_lock = self.manager.reserve(request)
            record = (
                startup.record
                if startup.bound and startup.record is not None
                else self._bind_task_record(
                    startup, request, conversation_id, manager_session, title
                )
            )
            info = startup.hold.info
            task = self._new_task_record(
                request,
                prompt,
                manager_model,
                manager_session,
                role,
                seat,
                declared,
                info,
                forwarded,
                bot=bot,
                bot_dir=bot_dir,
                bot_memory_mode=bot_memory_mode,
                bot_general_memory=bot_general_memory,
                bot_memory_layout=bot_memory_layout,
                bot_project=bot_project,
                explicit_model=explicit_model,
                reported_model=self._resumed_reported_model(record, request, manager_session),
            )
            if lineage is not None:
                for name, value in lineage.fields().items():
                    setattr(task, name, value)
            task.isolation_owned = info is not None and startup.hold.owns_isolation
            record.state.tasks.append(task)
            self._persist(record)
            return self._start_prepared_task(startup, record, task, request, prepared)
        finally:
            self._cleanup_task_startup(startup)

    def _start_prepared_task(
        self,
        startup: _TaskStartup,
        record: Record,
        task: TaskRecord,
        request: InvocationRequest,
        prepared: PreparedCommand,
    ) -> TaskStart:
        hold, slot = startup.hold, startup.slot
        assert hold is not None and slot is not None
        invocation_id = self._launch_prepared_task(startup, record, task, request, prepared)
        self.hold_run_slot(invocation_id, slot)
        if startup.worker_channel_env is not None:
            self.manager.on_run_end(
                invocation_id,
                lambda: self.collab.revoke_worker_channel(invocation_id, retain_spec=True),
            )
        startup.native_lock = None  # the run releases it when it ends
        startup.started = True
        hold.consumed = True
        self.running_tasks[task.id] = invocation_id
        self.task_invocations[invocation_id] = (record.state.id, task.id)
        self._bind_timeline(invocation_id, record, task)
        self._settlement_events[invocation_id] = asyncio.Event()
        self._ensure_live_writer(record)
        collector = asyncio.create_task(self._collect(record, task.id, invocation_id))
        self.collectors.add(collector)
        collector.add_done_callback(self.collectors.discard)
        return TaskStart(
            invocation_id,
            record.state.id,
            task.access,
            hold.info,
            (*hold.warnings, *startup.transport_warnings),
        )

    def _prepare_forward_delivery(
        self,
        startup: _TaskStartup,
        request: InvocationRequest,
        forwarded: list[Forwarded],
        mode: ForwardMode,
        conversation_id: str | None,
        session: str | None,
        title: str | None,
    ) -> InvocationRequest:
        inline, material = plan_forwards(forwarded, mode)
        if not material or mode == "inline":
            if material:
                startup.transport_warnings = (
                    "Forward exceeded the inline budget; delivered an overview.",
                )
            return replace(request, context_data=forwarded_prompt(inline, request.prompt))
        hold = startup.hold
        assert hold is not None
        package = None
        if hold.info is not None and hold.lease is not None:
            reserved_id = startup.reserved_id or str(uuid4())
            package = worktree_package(Path(hold.info.path), material, reserved_id)
            if package is not None:
                startup.reserved_id = reserved_id
        if package is None:
            # Bind under the native lock before opening the receiving conversation's data root.
            startup.native_lock = self.manager.reserve(request)
            record = self._bind_task_record(startup, request, conversation_id, session, title)
            startup.bound = True
            try:
                package = write_package(self.root, ("attachments", record.state.id), material)
            except (OSError, ValueError):
                startup.transport_warnings = (
                    "Forward attachment unavailable; delivered the budgeted inline overview.",
                )
        startup.attachment = package
        prompt = forwarded_prompt(inline, request.prompt)
        if package is not None:
            label = (
                "转发数据附件索引"
                if chinese_task(request.prompt)
                else "Forwarded data attachment index"
            )
            prompt = f"{label}: {package / 'INDEX.md'}\n\n{prompt}"
        return replace(request, context_data=prompt)

    def _resumed_reported_model(
        self,
        record: Record,
        request: InvocationRequest,
        manager_session: str | None,
    ) -> str | None:
        """Carry forward the native model last reported by this session unless a new model was requested."""
        if request.session_id is None:
            return None
        requested = str(request.provider_options.get("model", "")).strip()
        records_by_id: dict[str, Record] = {
            item.state.id: item
            for item in self.session_records(request.session_id)
            if item.state.kind == "task" and item.state.manager_session == manager_session
        }
        if record.state.kind == "task" and record.state.manager_session == manager_session:
            records_by_id[record.state.id] = record
        prior = sorted(
            (
                (item.state, index, task)
                for item in records_by_id.values()
                for index, task in enumerate(item.state.tasks)
                if task.provider == request.provider and task.session_id == request.session_id
            ),
            key=lambda entry: (entry[2].time, entry[0].created, entry[0].id, entry[1]),
            reverse=True,
        )
        for _, _, task in prior:
            prior_model = task.model.strip()
            if requested and prior_model != requested:
                return None
            if task.reported_model:
                return task.reported_model
            if prior_model != requested:
                return None
        return None

    def _new_task_record(
        self,
        request: InvocationRequest,
        prompt: str,
        manager_model: str | None,
        manager_session: str | None,
        role: str | None,
        seat: str | None,
        declared: Access | None,
        info: TaskIsolationInfo | None,
        forwarded: list[Forwarded],
        *,
        bot: str | None = None,
        bot_dir: str | None = None,
        bot_memory_mode: StoredBotMemoryMode | None = None,
        bot_general_memory: bool | None = None,
        bot_memory_layout: Literal[3] | None = None,
        bot_project: BotProjectRecord | None = None,
        explicit_model: bool = False,
        reported_model: str | None = None,
    ) -> TaskRecord:
        return TaskRecord(
            id=uuid4().hex,
            provider=request.provider,
            model=str(request.provider_options.get("model", "")),
            effort=str(request.provider_options["effort"])
            if "effort" in request.provider_options
            else None,
            explicit_model=explicit_model,
            account=request.account,
            account_label=accounts.label_of(request.account),
            reported_model=reported_model,
            cwd=str(request.cwd),
            prompt=prompt,
            manager_host=self.host.name,
            manager_model=manager_model,
            manager_reported_model=self._manager_model(manager_session),
            session_id=request.session_id,
            time=now(),
            role=role,
            seat=seat,
            bot=bot,
            bot_dir=bot_dir,
            bot_memory_mode=bot_memory_mode,
            bot_general_memory=bot_general_memory,
            bot_memory_layout=bot_memory_layout,
            bot_project=bot_project,
            access=declared,
            isolation_id=info.id if info is not None else None,
            isolation_path=info.path if info is not None else None,
            isolation_branch=info.branch if info is not None else None,
            isolation_base_oid=info.base_oid if info is not None else None,
            isolation_main_root=str(info.main_root)
            if info is not None and info.main_root is not None
            else None,
            isolation_source_root=str(info.source_root)
            if info is not None and info.source_root is not None
            else None,
            forward=[item.message_id for item in forwarded],
        )

    def _launch_prepared_task(
        self,
        startup: _TaskStartup,
        record: Record,
        task: TaskRecord,
        request: InvocationRequest,
        prepared: PreparedCommand,
    ) -> str:
        on_settled = self._task_settlement(startup)
        try:
            return self.manager.start(
                request,
                prepared=prepared,
                claim=startup.native_lock,
                on_settled=on_settled,
                # Settlement exists only for a run in an isolated dir.
                isolated=on_settled is not None,
                reserved_id=startup.reserved_id,
                extra_env=startup.worker_channel_env,
                on_turn_complete=startup.on_turn_complete,
                on_cancel=startup.on_cancel,
                keep_warm=startup.keep_warm,
            )
        except Exception:
            if startup.hold is not None and startup.hold.rebuilt:
                if startup.hold.created is None or not startup.hold.created.rebuilt_from_collapsed:
                    task.isolation_auto_released = True
            elif startup.hold is not None and startup.hold.created is not None:
                task.isolation_id = None
                task.isolation_path = None
                task.isolation_branch = None
                task.isolation_base_oid = None
                task.isolation_main_root = None
                task.isolation_source_root = None
                task.isolation_auto_released = False
                task.isolation_owned = False
            task.status = "failed"
            task.error = "start_failed"
            self._persist(record)
            raise

    def _acquire_hold(
        self,
        request: InvocationRequest,
        manager_session: str | None,
        *,
        isolation_requested: bool,
        isolation_ref: str | None,
    ) -> IsolationHold:
        resumed_task = (
            self.resume_task(
                request.session_id,
                cast(ProviderName, request.provider),
                None,
                workspace=manager_session,
            )
            if request.session_id is not None and not isolation_requested
            else None
        )
        if not may_touch_isolated_dirs(
            request.cwd, requested=isolation_requested, resumed_task=resumed_task
        ):
            return IsolationHold(request)
        hold = acquire_isolation(
            self.isolated,
            request,
            manager_session,
            requested=isolation_requested,
            ref=isolation_ref,
            resumed_task=resumed_task,
        )
        if (lease := hold.lease) is not None:
            self.active_lease_paths.add(lease.path)
        return hold

    async def acquire_resumed_isolation(
        self,
        cwd: Path,
        resumed_task: TaskRecord | None,
        manager_session_id: str | None,
        *,
        manager_workspace: str | None = None,
    ) -> CreatedIsolation | ClaimedIsolation | None:
        """Rebuild an auto-released isolated dir before InvocationRequest checks cwd."""
        if not needs_resumed_rebuild(cwd, resumed_task):
            return None
        assert resumed_task is not None
        self._check_capacity(1)
        manager_session = manager_workspace or self._manager_session(manager_session_id)
        acquired = await to_thread_keeping(
            lambda item: release_acquired(self.isolated, item),
            rebuild_resumed_isolation,
            self.isolated,
            cwd,
            resumed_task,
            manager_session,
        )
        self.active_lease_paths.add(acquired.lease.path)
        return acquired

    def bind_resumed_isolation(
        self,
        request: InvocationRequest,
        acquired: CreatedIsolation | ClaimedIsolation,
        resumed_task: TaskRecord,
    ) -> IsolationHold:
        return hold_from_acquired(request, acquired, resumed_task)

    async def give_back_resumed(self, acquired: CreatedIsolation | ClaimedIsolation) -> None:
        self.active_lease_paths.discard(acquired.lease.path)
        await to_thread_uninterrupted(release_acquired, self.isolated, acquired)

    async def acquire_task_isolation(
        self,
        request: InvocationRequest,
        manager_session_id: str | None,
        *,
        isolation_requested: bool,
        isolation_ref: str | None,
        resumed_task: TaskRecord | None = None,
        manager_workspace: str | None = None,
    ) -> IsolationHold:
        """Acquire the task's isolated directory on a worker thread, so waiting calls and other
        tasks keep running; pass the result to start_task and give it back on failure."""
        manager_session = manager_workspace or self._manager_session(manager_session_id)
        if isolation_requested:
            if request.session_id is not None:
                raise ValueError("isolation cannot be combined with session_id")
            if manager_session is None:
                raise ValueError(
                    "isolation needs a known manager session; pass manager_session_id or "
                    "configure AGENTNAVE_HOST_SESSION_ID"
                )
        if not may_touch_isolated_dirs(
            request.cwd, requested=isolation_requested, resumed_task=resumed_task
        ):
            return IsolationHold(request)
        self.manager.check_start(request)
        self._check_capacity(1)
        # start_task takes the slot; refuse a full account before making a directory for it.
        check_account(request.provider, request.account)
        hold = await to_thread_keeping(
            lambda held: release_hold(self.isolated, held),
            acquire_isolation,
            self.isolated,
            request,
            manager_session,
            requested=isolation_requested,
            ref=isolation_ref,
            resumed_task=resumed_task,
        )
        if (lease := hold.lease) is not None:
            self.active_lease_paths.add(lease.path)
        return hold

    async def give_back_isolation(self, hold: IsolationHold) -> None:
        """Release a hold whose task never started, off the event loop."""
        if (lease := hold.lease) is not None:
            self.active_lease_paths.discard(lease.path)
        await to_thread_uninterrupted(release_hold, self.isolated, hold)

    def _task_settlement(
        self, startup: _TaskStartup
    ) -> Callable[[str, InvocationStatus], None] | None:
        hold = startup.hold
        if hold is None or hold.info is None or hold.lease is None:
            return None
        info = hold.info
        lease: IsolationLease = hold.lease
        owns_isolation = hold.owns_isolation
        workspace_id = startup.record.state.manager_session if startup.record is not None else None

        def settle(invocation_id: str, status: InvocationStatus) -> None:
            # Runs on a worker thread after the process tree ended; the lease goes last.
            # Only read-only rounds: a write task's deliverable may sit in an ignored path.
            # Defer auto_release when queued follow-up turns are waiting for this worktree (M3).
            auto_release = (
                owns_isolation
                and hold.request.read_only
                and status == InvocationStatus.SUCCEEDED
                and self.collab.queue.pending_count(invocation_id) == 0
            )
            try:
                registered_dropbox = (
                    self.collab.sidecar.binding_dropbox(invocation_id)
                    if startup.worker_channel_env is not None
                    else None
                )
                if registered_dropbox is not None:
                    cleanup_invocation_dropbox(*registered_dropbox)
                attachment_cleaned = (
                    startup.attachment is None
                    or startup.attachment.parent.name != WORKTREE_ATTACH
                    or drop_registered_package(startup.attachment)
                )
                summary, warnings = self.isolated.settle_task(
                    info.id,
                    workspace_id=workspace_id,
                    lease=lease,
                    auto_release=auto_release and attachment_cleaned,
                    fallback_path=info.path,
                    fallback_branch=info.branch,
                )
                self.isolation_summaries[invocation_id] = summary
                if not attachment_cleaned:
                    warnings.append("Could not remove this invocation's worktree attachment.")
                if warnings:
                    self.settlement_warnings[invocation_id] = warnings
            finally:
                self.active_lease_paths.discard(lease.path)
                if not lease.closed:
                    lease.release()

        return settle

    def _cleanup_task_startup(self, startup: _TaskStartup) -> None:
        """Run every cleanup step even when one fails; the error already in flight stays."""

        def drop_files() -> None:
            for path in startup.cleanup_paths:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    logging.getLogger(__name__).exception("Removing %s failed", path)

        def give_back() -> None:
            hold = startup.hold
            if hold is None or not startup.owns_hold or startup.started:
                return
            if (lease := hold.lease) is not None:
                self.active_lease_paths.discard(lease.path)
            release_hold(self.isolated, hold)

        def release_lock() -> None:
            if startup.native_lock is not None:
                release_and_remove(startup.native_lock, Path(startup.native_lock.name))

        steps: list[Callable[[], object]] = []
        if not startup.started:
            if startup.worker_channel_env and startup.reserved_id:
                rid = startup.reserved_id
                steps.append(lambda: self.collab.revoke_worker_channel(rid))
            if startup.slot is not None:
                steps.append(startup.slot.release)
            steps.append(drop_files)
            if (package := startup.attachment) is not None:
                steps.append(lambda: drop_registered_package(package))
        steps.append(give_back)
        if (record := startup.record) is not None:
            steps.append(lambda: self._release_idle(record))
        steps.append(release_lock)
        for step in steps:
            try:
                step()
            except Exception:
                logging.getLogger(__name__).exception("Task startup cleanup step failed")

    def _bind_task_record(
        self,
        startup: _TaskStartup,
        request: InvocationRequest,
        conversation_id: str | None,
        manager_session: str | None,
        title: str | None,
    ) -> Record:
        if startup.record is None and conversation_id:
            startup.record = self.writable(conversation_id)
        if startup.record is not None and startup.record.state.manager_session != manager_session:
            raise ValueError(
                self._not_yours("Task conversation", startup.record.state.manager_session)
            )
        if request.session_id:
            # Under the native-session lock, include other chats' active bindings.
            bound = self.session_records(request.session_id)
            check_foreign_session(
                bound,
                request.session_id,
                cast(ProviderName, request.provider),
                manager_session,
            )

            def resumes(task: TaskRecord) -> bool:
                return task.provider == request.provider and task.session_id == request.session_id

            if startup.record is None:
                # Another server may have created or extended this session's conversation.
                startup.record = max(
                    (
                        item
                        for item in bound
                        if item.state.kind == "task"
                        and item.state.manager_session == manager_session
                        and any(map(resumes, item.state.tasks))
                    ),
                    # Continue the most recent binding, independent of directory order.
                    key=lambda item: (
                        max(task.time for task in item.state.tasks if resumes(task)),
                        item.state.created,
                        item.state.id,
                    ),
                    default=None,
                )
                if startup.record is not None:
                    # Keep a native session together within this manager chat.
                    startup.record = self.writable(startup.record.state.id)
        if startup.record is None:
            conversation_id = uuid4().hex
            startup.record = self._create(
                Conversation(
                    id=conversation_id,
                    title=title or f"{request.provider} 任务",
                    kind="task",
                ),
                manager_session,
            )
        if startup.record.state.kind != "task":
            raise ValueError("Tasks need a task conversation")
        return startup.record

    def set_swarm_phase(
        self,
        handle: str,
        phase: Literal["waiting_children", "processing_updates"],
        *,
        pending_asks: int | None = None,
    ) -> None:
        location = self.task_invocations.get(handle)
        if not location or (record := self.records.get(location[0])) is None:
            return
        owned = record.lock is None
        try:
            if owned:
                record.acquire()
            task = next((t for t in record.state.tasks if t.id == location[1]), None)
            if task is None or task.swarm_role is None or task.status != "running":
                return
            if task.swarm_phase == phase and (
                pending_asks is None or task.swarm_pending_asks == pending_asks
            ):
                return
            task.swarm_phase = phase
            if pending_asks is not None:
                task.swarm_pending_asks = pending_asks
            elif phase == "processing_updates":
                task.swarm_pending_asks = 0
            self._persist(record)
        except (OSError, ValueError, AssertionError):
            return
        finally:
            if owned:
                record.release()

    def record_turn(
        self, invocation_id: str, result: InvocationResult, *, waiting_children: bool = False
    ) -> list[str]:
        """Save one finished turn of a run that goes on under the same invocation id, and settle
        that turn's bot memory; returns the memory notes (ADR-0144 §8)."""
        located = self.task_invocations.get(invocation_id)
        record = self.records.get(located[0]) if located is not None else None
        if located is None or record is None:
            return []
        task = next(item for item in record.state.tasks if item.id == located[1])
        error = result.error
        task.status = "running" if waiting_children else result.status.value
        task.swarm_phase = "waiting_children" if waiting_children else None
        task.swarm_pending_asks = 0 if waiting_children else None
        task.output = result.output
        task.capture_incomplete = result.capture_incomplete
        task.session_id = result.session_id or task.session_id
        task.elapsed_ms = self._turn_elapsed_ms(invocation_id, result)
        task.reported_model = result.reported_model or task.reported_model
        task.error = f"{error.code}: {error.message}" if error else None
        task.prompts = self._prompt_audit(task.prompts, invocation_id)
        try:
            self._persist(record)
        except OSError:
            logging.getLogger(__name__).warning("Could not save turn of %s", invocation_id)
        if task.bot and result.status is InvocationStatus.SUCCEEDED and result.output:
            return settle_bot_memory(
                task.bot,
                result.output,
                self.root,
                by=_memory_author(task, invocation_id),
                layout=task.bot_memory_layout,
                project=task.bot_project,
            )
        return []

    def _turn_elapsed_ms(self, invocation_id: str, result: InvocationResult) -> int:
        """How long the turn that produced result ran: a later turn of a run that goes on
        under one invocation id counts neither earlier turns nor the wait between them."""
        turn = self.manager.turn_duration_ms(invocation_id)
        return result.duration_ms if turn is None else turn

    @staticmethod
    def _finish_swarm_wait(task: TaskRecord) -> None:
        # Only a successful lead turn can enter this phase. Close it in the same
        # save as its successor (including a cancellation while waiting).
        if task.swarm_role == "sub_boss" and task.swarm_phase == "waiting_children":
            task.status = "succeeded"
            task.swarm_phase = None
            task.swarm_pending_asks = None

    async def append_turn_task(
        self, invocation_id: str, request: InvocationRequest, prompt: str
    ) -> TaskRecord:
        """Add the task record of the next turn a run takes under the same invocation id."""
        located = self.task_invocations.get(invocation_id)
        if located is None or (record := self.records.get(located[0])) is None:
            raise KeyError(f"invocation {invocation_id} has no saved task")
        await self.timelines.drain(invocation_id)
        previous = next(item for item in record.state.tasks if item.id == located[1])
        self._finish_swarm_wait(previous)
        task = self._next_turn_record(previous, prompt, request.session_id)
        record.state.tasks.append(task)
        self._persist(record)
        self.running_tasks.pop(previous.id, None)
        self.running_tasks[task.id] = invocation_id
        self.task_invocations[invocation_id] = (record.state.id, task.id)
        self._bind_timeline(invocation_id, record, task)
        return task

    @staticmethod
    def _next_turn_record(previous: TaskRecord, prompt: str, session_id: str | None) -> TaskRecord:
        return previous.model_copy(
            update={
                "id": uuid4().hex,
                "prompt": prompt,
                "status": "running",
                "output": "",
                "capture_incomplete": False,
                "session_id": session_id,
                "elapsed_ms": 0,
                "error": None,
                "prompts": [],
                "steers": [],
                "time": now(),
                "turn_index": (previous.turn_index or 1) + 1,
                "isolation_facts": None,
                "forward": [],
                "swarm_phase": "processing_updates" if previous.swarm_role == "sub_boss" else None,
                "swarm_pending_asks": 0,
            },
            deep=True,
        )

    async def _collect(self, record: Record, task_id: str, invocation_id: str) -> None:
        event = self._settlement_events.get(invocation_id)
        try:
            result = await self.manager.wait(invocation_id)
            assert result is not None
            await self.collab.wait_for_steers(invocation_id)
            await self.collab.swarm.settle(invocation_id)
            await self.timelines.drain(invocation_id)
            # A delegating bot's later turns append their own task records (ADR-0144 §8).
            if (located := self.task_invocations.get(invocation_id)) is not None:
                task_id = located[1]
            current = next(item for item in record.state.tasks if item.id == task_id)
            # Its last turn is saved already: the run ended while it waited on its children,
            # so its end gets a record of its own rather than overwrite that turn.
            self._finish_swarm_wait(current)
            closing = current.status != "running"
            if closing:
                ending = self._next_turn_record(current, "", current.session_id)
                record.state.tasks.append(ending)
                self.running_tasks.pop(task_id, None)
                task_id = ending.id
                self.task_invocations[invocation_id] = (record.state.id, task_id)

            def finish(status: str, error: str | None) -> None:
                task = next(item for item in record.state.tasks if item.id == task_id)
                task.status = status
                task.output = "" if closing else result.output
                task.capture_incomplete = result.capture_incomplete and not closing
                task.session_id = result.session_id or task.session_id
                task.elapsed_ms = 0 if closing else self._turn_elapsed_ms(invocation_id, result)
                task.reported_model = result.reported_model or task.reported_model
                task.error = error
                if task.swarm_role is not None:
                    task.swarm_phase = None
                    task.swarm_pending_asks = None
                task.prompts = self._prompt_audit(task.prompts, invocation_id)
                summary = self.isolation_summaries.get(invocation_id)
                if summary is not None:
                    task.isolation_facts = isolation_facts(summary)
                    if summary.auto_released:
                        task.isolation_auto_released = True

            error = result.error
            # Keep the provider's own message like a seat does; older records hold only the code.
            finish(result.status.value, f"{error.code}: {error.message}" if error else None)
            try:
                self._persist(record)
            except OSError:
                # The rollback dropped the result; keep it in memory, marked as not saved, so a
                # resumed native session still joins this conversation.
                finish("interrupted", "history_write_failed; use wait for the invocation result")
                record.saved = record.state.model_copy(deep=True)
            self.running_tasks.pop(task_id, None)
            self._ensure_live_writer(record)
            self._release_idle(record)
            settled_task = next(item for item in record.state.tasks if item.id == task_id)
            if (
                settled_task.bot
                and result.status is InvocationStatus.SUCCEEDED
                and result.output
                and not closing
            ):
                notes = settle_bot_memory(
                    settled_task.bot,
                    result.output,
                    self.root,
                    by=_memory_author(settled_task, invocation_id),
                    layout=settled_task.bot_memory_layout,
                    project=settled_task.bot_project,
                )
                if notes:
                    existing = self.settlement_warnings.get(invocation_id)
                    self.settlement_warnings[invocation_id] = (
                        [*existing, *notes] if existing else notes
                    )
            await self.collab.on_task_settled(record, settled_task, invocation_id, result)
        finally:
            await self.timelines.drain(invocation_id)
            if event is not None:
                event.set()


def _memory_author(task: TaskRecord, invocation_id: str) -> str:
    return f"{'import' if task.bot_memory_mode == 'import' else 'task'}:{invocation_id}"


__all__ = [
    "Conversations",
    "normalize_role",
    "normalize_access",
    "TaskStart",
    "ForwardError",
    "CommittedEntry",
    "task_message_id",
    "entry_message_id",
    "forwarded_prompt",
    "_host_label",
    "_task_source",
    "_entry_source",
    "_project",
    "_json",
    "ConversationStore",
    "_find",
    "Decision",
    "Access",
    "_ROLE_MAX_LENGTH",
    "_MAX_FORWARD",
    "_UNRECEIVED_ROUND_SECONDS",
    "_LIVE_SECONDS",
    "_STALE_LIVE_SECONDS",
    "_RELAY_SESSION",
    "_CONNECTION_ID",
    "_MANAGER_STARTED_AT",
]
