"""Saved conversation records and their single-writer OS lock (ADR-0026)."""

from __future__ import annotations

import os
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, TYPE_CHECKING, ClassVar, Literal, NamedTuple

from pydantic import BaseModel, Field

from agentnave.host import HostName, HostSource, RetiredHostName
from agentnave.locks import lock_file
from agentnave.models import HOST_CLOSED, ProviderOption, RoundOrder
from agentnave.transport.artifacts import IsolationFacts
from agentnave.transport.references import ForwardMode

if TYPE_CHECKING:
    from agentnave.db import Database


def interrupted_reason(status: str, error: str | None) -> Literal["host_closed"] | None:
    """Why saved work was cut short when its host closed; None for every other end, a cancel
    included. Errors are saved as "code: message"."""
    cut = status == "cancelled" and (error or "").startswith(f"{HOST_CLOSED}:")
    return "host_closed" if cut else None


class InterruptedTask(NamedTuple):
    """What a new chat needs to pick up a task its host's closing cut short."""

    session_id: str | None
    isolation_id: str | None
    isolation_path: str | None
    isolation_branch: str | None
    workspace: str | None = None  # the one the task ran for, which alone may resume it


type Review = Literal["pending", "publish", "private"]
BOT_ROOM_HOST = "bot-room"


def now() -> str:
    return datetime.now(UTC).isoformat()


def write_file(path: Path, data: bytes) -> None:
    """Replace path atomically; readers see the old or the new bytes, never a partial file."""
    name: str | None = None
    try:
        fd, name = tempfile.mkstemp(prefix=f".{path.stem}-", dir=path.parent)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(name, path)
        name = None
    finally:
        if name is not None:
            Path(name).unlink(missing_ok=True)


class SeatRecord(BaseModel):
    id: str
    provider: str
    provider_options: dict[str, ProviderOption] = Field(default_factory=lambda: {})
    # The named account the seat's CLI runs as (None: the default account), and its display name
    # when the seat was opened; a seat never changes account, so its session stays in one home.
    account: str | None = None
    account_label: str | None = None
    cwd: str
    role: str | None = None
    access: Literal["read", "write"] | None = None  # declared, never enforced
    bot: str | None = None
    bot_dir: str | None = None
    room_id: str | None = None


class EntryRecord(BaseModel):
    round: int
    kind: Literal["task", "host", "answer", "absent", "forward", "bot_offer"]
    seat: str | None = None
    text: str | None = None
    time: str
    manager_host: str | None = None
    manager_model: str | None = None
    manager_reported_model: str | None = None
    manager_reported_effort: str | None = None
    reported_model: str | None = None
    # Set only on forward entries: the referenced workspace message and its origin.
    forward_id: str | None = None
    forward_source: str | None = None
    forward_mode: ForwardMode = "auto"
    forward_max_chars: int | None = None
    checkpoint: bool = False
    capture_incomplete: bool = False
    bot_offer: dict[str, object] | None = None


class SessionRecord(BaseModel):
    session_id: str | None = None
    cursor: int = 0


class SeatRunRecord(BaseModel):
    seat_id: str
    reported_model: str | None = None
    instruction: str | None = None
    status: Literal[
        "pending",
        "running",
        "succeeded",
        "failed",
        "blocked",
        "cancelled",
        "not_started",
        "interrupted",
    ] = "pending"
    output: str | None = None
    error: str | None = None
    # When the seat's result was first saved.
    finished: str | None = None
    # Set only in review conversations, once the answer succeeded.
    review: Review | None = None
    committed: bool = False
    skipped: bool = False
    session_id: str | None = None
    # The seat run's invocation; a bot seat's delegated children name it as their parent.
    invocation_id: str | None = None
    capture_incomplete: bool = False
    prompts: list[dict[str, object]] = Field(default_factory=list[dict[str, object]])


class RoundRecord(BaseModel):
    id: str
    number: int
    order: RoundOrder
    status: Literal["running", "finished", "failed", "cancelled", "interrupted"] = "running"
    seats: list[SeatRunRecord]
    error: str | None = None

    def pending_review(self) -> bool:
        return any(seat.review == "pending" for seat in self.seats)


# How a Bot task runs: "auto" may dispatch to its team, "import" only imports memory.
type BotMemoryMode = Literal["auto", "import"]
# Saved records may still hold modes retired with the review queue and Dream (ADR-0152).
type StoredBotMemoryMode = (
    BotMemoryMode | Literal["shared_pending_only", "private_pending_only", "disabled"]
)


@dataclass(frozen=True, slots=True)
class TaskLineage:
    """Where a task sits in a delegation or swarm tree (ADR-0144 §8, ADR-0160); saved on its TaskRecord."""

    invocation_id: str
    root_invocation_id: str
    delegation_depth: int
    parent_invocation_id: str | None = None
    dispatched_by: str | None = None
    dispatched_by_invocation_id: str | None = None
    source_result_ids: tuple[str, ...] = ()
    swarm_role: Literal["worker", "sub_boss"] | None = None

    def fields(self) -> dict[str, object]:
        return {
            "invocation_id": self.invocation_id,
            "parent_invocation_id": self.parent_invocation_id,
            "root_invocation_id": self.root_invocation_id,
            "dispatched_by": self.dispatched_by,
            "dispatched_by_invocation_id": self.dispatched_by_invocation_id,
            "delegation_depth": self.delegation_depth,
            "source_result_ids": list(self.source_result_ids),
            "swarm_role": self.swarm_role,
        }


class BotProjectRecord(BaseModel):
    """The verified Git common-dir project a specialist run was bound to (ADR-0153)."""

    key: str
    identity: str
    root: str


class TaskRecord(BaseModel):
    id: str
    provider: str
    model: str
    effort: str | None = None
    # The `fast` option the run was started with; None left the CLI's own setting alone.
    fast: bool | None = Field(default=None, exclude_if=lambda v: v is None)
    # True when the caller explicitly passed provider_options.model (or inherited one without switching seat).
    explicit_model: bool = False
    # As on a seat: a resumed thread keeps its account, whose directory holds the session.
    account: str | None = None
    acp_profile: str | None = Field(default=None, exclude_if=lambda v: v is None)
    account_label: str | None = None
    reported_model: str | None = None
    cwd: str
    prompt: str
    session_id: str | None = None
    status: str = "running"
    output: str = ""
    error: str | None = None
    elapsed_ms: int = 0
    time: str
    manager_host: str | None = None
    manager_model: str | None = None
    manager_reported_model: str | None = None
    manager_reported_effort: str | None = None
    role: str | None = None
    seat: str | None = None  # a catalog seat, or one of the user's own seats
    bot: str | None = None
    bot_dir: str | None = None
    bot_memory_mode: StoredBotMemoryMode | None = None
    bot_general_memory: bool | None = None
    # bots.json v3 scoping the run started under (ADR-0153): 3 with the project key it was bound
    # to (None: no verifiable project); None layout means legacy unscoped materials.
    bot_memory_layout: Literal[3] | None = None
    bot_project: BotProjectRecord | None = None
    # Delegation / swarm tree lineage (ADR-0144 §8, ADR-0160); None/empty on ordinary tasks.
    invocation_id: str | None = None
    parent_invocation_id: str | None = None
    root_invocation_id: str | None = None
    dispatched_by: str | None = None
    dispatched_by_invocation_id: str | None = None
    delegation_depth: int | None = None
    swarm_role: Literal["worker", "sub_boss"] | None = None
    swarm_phase: Literal["waiting_children", "processing_updates"] | None = None
    swarm_pending_asks: int | None = None
    source_result_ids: list[str] = Field(default_factory=lambda: [])
    # Turn of a run that goes on under one invocation id: 2, 3, ... (None: the first).
    turn_index: int | None = None
    access: Literal["read", "write"] | None = None  # declared, never enforced
    isolation_id: str | None = None
    isolation_path: str | None = None
    isolation_branch: str | None = None
    isolation_base_oid: str | None = None
    isolation_main_root: str | None = None
    isolation_source_root: str | None = None
    isolation_auto_released: bool = False
    isolation_facts: IsolationFacts | None = None
    usage: dict[str, int | float] | None = Field(default=None, exclude_if=lambda v: v is None)
    # Set when this thread created or rebuilt the directory; inherited on resume, never from
    # merely running inside it (ADR-0092).
    isolation_owned: bool = False
    # True: the provider process certainly never ran. None: it ran, or that is not known.
    never_started: bool | None = Field(default=None, exclude_if=lambda v: v is None)
    # Message ids this task had injected into its prompt; the saved prompt stays the manager's.
    forward: list[str] = Field(default_factory=lambda: [])
    capture_incomplete: bool = False
    prompts: list[dict[str, object]] = Field(default_factory=list[dict[str, object]])
    steers: list[dict[str, object]] = Field(default_factory=list[dict[str, object]])


class Conversation(BaseModel):
    id: str
    title: str
    kind: Literal["show", "task"]
    created: str = Field(default_factory=now)
    host: HostName | RetiredHostName | Literal["bot-room"] | None = None
    host_source: HostSource = "unknown"
    manager_session: str | None = None
    cwd: str | None = None
    review: bool = False
    isolated: bool = False
    seats: list[SeatRecord] = Field(default_factory=lambda: [])
    entries: list[EntryRecord] = Field(default_factory=lambda: [])
    sessions: dict[str, SessionRecord] = Field(default_factory=lambda: {})
    rounds: list[RoundRecord] = Field(default_factory=lambda: [])
    tasks: list[TaskRecord] = Field(default_factory=lambda: [])

    def pending_review(self) -> bool:
        return any(round_.pending_review() for round_ in self.rounds)

    def recover(self) -> None:
        """Mark work left running by an earlier writer as interrupted; never resume it."""
        for round_ in self.rounds:
            if round_.status == "running":
                round_.status = "interrupted"
            for seat in round_.seats:
                if seat.status == "running":
                    # The launch may have changed the native session: start a fresh one.
                    seat.status = "interrupted"
                    self.sessions[seat.seat_id] = SessionRecord()
                elif seat.status == "pending":
                    seat.status = "not_started"
                elif (
                    self.review
                    and seat.status == "succeeded"
                    and not seat.committed
                    and not seat.skipped
                ):
                    if round_.status in ("cancelled", "failed"):
                        if seat.review in (None, "pending"):
                            seat.review = (
                                "private"  # stopped rounds never publish undecided answers
                            )
                    elif seat.review is None:
                        seat.review = "pending"  # ended before its review began
            if not round_.pending_review():
                # Recovery reruns on every read until a writer saves it, so a seat without its
                # own end takes the last saved activity, not the time of this read.
                # Seats commit in seat order, so the latest time need not be the last entry;
                # saved times are UTC ISO strings and compare in time order.
                last = max((entry.time for entry in self.entries), default=self.created)
                self.commit_ended(round_, last)
        for run in [seat for round_ in self.rounds for seat in round_.seats] + self.tasks:
            for prompt in run.prompts:
                if prompt.get("status") == "pending":
                    prompt.update(status="closed", closed_at=now())
        for task in self.tasks:
            if task.status == "running":
                task.status = "interrupted"
                task.swarm_phase = None
                task.swarm_pending_asks = None
                task.error = "server_restarted; previous invocation cannot resume"

    def commit_ended(self, round_: RoundRecord, unfinished: str | None = None) -> list[EntryRecord]:
        """Commit what a stopped round left uncommitted, in seat order; call once no seat
        awaits review."""
        added: list[EntryRecord] = []
        for seat in round_.seats:
            if seat.committed or seat.status in ("pending", "running", "not_started"):
                continue
            seat.committed = True
            if seat.skipped:
                continue
            if seat.status != "succeeded":
                added.append(
                    EntryRecord(
                        round=round_.number,
                        kind="absent",
                        seat=seat.seat_id,
                        text=seat.status,
                        reported_model=seat.reported_model,
                        time=seat.finished or unfinished or now(),
                    )
                )
            elif seat.review != "private":
                added.append(
                    EntryRecord(
                        round=round_.number,
                        kind="answer",
                        seat=seat.seat_id,
                        text=seat.output,
                        capture_incomplete=seat.capture_incomplete,
                        reported_model=seat.reported_model,
                        time=seat.finished or unfinished or now(),
                    )
                )
        self.entries.extend(added)
        return added


class Record:
    """One saved conversation. Only the holder of its OS lock writes; others read.

    Its views row is the tray app's projection of the same state, written with every save and
    rewritten under the probe lock whenever it may differ from the current projection (first
    read, another writer's change, or a crashed writer's running work now shown as interrupted).
    """

    project: ClassVar[Callable[[Record], bytes] | None] = None

    def __init__(self, db: Database, locks: Path, state: Conversation, rev: int) -> None:
        self.db = db
        self.locks = locks
        self.state = state
        # What a failed save rolls back to, kept only while this process holds the lock.
        self.saved: Conversation | None = None
        # What the database holds, the base of the next save's changes; held like saved.
        self.stored: Conversation | None = None
        self.rev = rev  # the database revision behind self.state
        # The revision whose views row matched the projection; None to check it again.
        self.view_rev: int | None = None
        # Another server held it at the last refresh: recover once the lock comes free.
        self.contended = False
        self.lock: IO[bytes] | None = None

    @classmethod
    def create(cls, db: Database, locks: Path, state: Conversation) -> Record:
        record = cls(db, locks, state, 0)
        record.lock = record._lock()
        try:
            record.rev = db.save(None, state, record._projection())
        except BaseException:
            record.release()
            raise
        record.saved = state.model_copy(deep=True)
        record.stored = state.model_copy(deep=True)
        record.view_rev = record.rev
        return record

    @classmethod
    def read(cls, db: Database, locks: Path, conversation_id: str) -> Record:
        state, rev = db.load(conversation_id)
        return cls(db, locks, state, rev)

    def acquire(self) -> None:
        """Become the single writer until release, reloading what an earlier writer saved."""
        if self.lock is not None:
            return
        try:
            self.lock = self._lock()
        except ValueError:
            # A reader briefly holds the same probe lock; allow one bounded handoff.
            time.sleep(0.05)
            self.lock = self._lock()
        try:
            state, self.rev = self.db.load(self.state.id)
            self.saved = state.model_copy(deep=True)
            self.stored = state.model_copy(deep=True)
            state.recover()
            self.state = state
            self.contended = False
            if state != self.saved:
                self.save()  # persist what recovery changed
            elif self.view_rev != self.rev:
                self._write_view()
        except Exception:
            self.release()
            raise

    def needs_refresh(self, rev: int) -> bool:
        """Whether scan() must reload or rewrite this record at database revision rev."""
        if self.lock is not None:
            return self.view_rev != self.rev
        return self.rev != rev or self.contended or self.view_rev != self.rev

    def probe(self) -> bool:
        """Report whether this process could write an unchanged record right now."""
        if self.lock is not None:
            return True
        try:
            lock = self._lock()
        except ValueError:
            self._reload()
            self.contended = True
            return False
        self._unlock(lock)
        return True

    def refresh(self) -> bool:
        """Reload an unheld record and report whether this process could write it.

        An unchanged revision is not read again, unless another server held it at the last
        refresh and has since let go.
        """
        if self.lock is not None:
            if self.view_rev != self.rev:
                self._write_view()
            return True
        try:
            lock = self._lock()
        except ValueError:
            self._reload()
            self.contended = True
            return False
        # Read while holding the probe so a writer that just exited leaves no stale running view.
        try:
            if self._reload() or self.contended or self.view_rev != self.rev:
                self.contended = False
                self.state.recover()  # shown as interrupted; acquire() persists it
                self._write_view()
        finally:
            self._unlock(lock)
        return True

    def current_view(self) -> bytes | None:
        """The projection of self.rev as refresh() would write it; None while another server
        holds the record. The probe is let go first, so write it only over the same revisions of
        the record and of its view: whoever changes what is shown meanwhile raises one."""
        if self.lock is None:
            try:
                lock = self._lock()
            except ValueError:
                self._reload()
                self.contended = True
                return None
            try:
                self._reload()
                self.contended = False
                self.state.recover()
            finally:
                self._unlock(lock)
        return self._projection()

    def _reload(self) -> bool:
        rev = self.db.revision(self.state.id)
        if rev is None:
            raise FileNotFoundError(self.state.id)
        if rev == self.rev:
            return False
        self.state, self.rev = self.db.load(self.state.id)
        return True

    def save(self) -> None:
        assert self.saved is not None and self.stored is not None, "only the lock holder saves"
        try:
            self.rev = self.db.save(self.stored, self.state, self._projection())
        except OSError:
            # Memory must keep matching the database so a failed change is not applied.
            self.state = self.saved.model_copy(deep=True)
            raise
        self.saved = self.state.model_copy(deep=True)
        self.stored = self.state.model_copy(deep=True)
        self.view_rev = self.rev

    def _projection(self) -> bytes | None:
        return None if Record.project is None else Record.project(self)

    def _write_view(self) -> None:
        view = self._projection()
        if view is None:
            return
        try:
            self.db.save_view(self.state.id, view)
            self.view_rev = self.rev
        except OSError as exc:
            # Derived data: the saved state stands; the next save or scan writes the view again.
            self.view_rev = None
            print(
                f"agentnave: could not write views for {self.state.id}: {exc}",
                file=sys.stderr,
            )

    def release(self) -> None:
        if self.lock is not None:
            self.lock.close()
            self.lock = None
        self.saved = None
        self.stored = None

    def _lock(self) -> IO[bytes]:
        # An OS lock keeps two MCP hosts from writing one conversation at the same time.
        self.locks.mkdir(parents=True, mode=0o700, exist_ok=True)
        return lock_file(
            self.locks / f"{self.state.id}.lock",
            "Conversation is held by another AgentNave server; continue it from that "
            "host or once it becomes idle",
        )

    @staticmethod
    def _unlock(lock: IO[bytes]) -> None:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        lock.close()


class Unavailable(BaseModel):
    path: str
    reason: str
