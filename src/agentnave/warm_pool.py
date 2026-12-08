"""Provider processes kept after a turn for the next resume of the same session (ADR-0120).

A kept process still belongs to the supervisor that started it; the pool decides when it ends:
when its idle keep period runs out, when keeping a new process exceeds the pool's memory budget
or count cap (the one used longest ago goes first), when it exits on its own, or when the service
closes.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field

from agentnave.adapters.base import PreparedCommand
from agentnave.processes import ProviderCompletion, SupervisedProcess, terminate_process_tree

KEEP_SECONDS = 900.0
MAX_KEPT = 6
# Per-server-instance idle process-tree RSS admission budget (ADR-0120).
MAX_MEMORY_BYTES = 2 * 1024 * 1024 * 1024
_MEMORY_SAMPLE_TIMEOUT_SECONDS = 1.5

logger = logging.getLogger(__name__)

type LaunchSignature = tuple[object, ...]
type MemorySampler = Callable[[Iterable[int]], dict[int, int] | None]


def fallback_memory_bytes(budget: int) -> int:
    """Conservative per-tree estimate when batch memory sampling is unavailable (max 3 kept)."""
    return max(1, budget // 3)


def parse_ps_trees(stdout: str, root_pids: set[int]) -> dict[int, int]:
    """Sum RSS in bytes for each root PID's process group and descendant subtree (deduplicated)."""
    rss_by_pid: dict[int, int] = {}
    children_by_ppid: dict[int, list[int]] = {}
    pids_by_pgid: dict[int, list[int]] = {}
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
            pgid = int(parts[2])
            rss_kib = int(parts[3])
        except ValueError:
            continue
        if pid <= 0 or rss_kib < 0:
            continue
        rss_by_pid[pid] = rss_kib * 1024
        children_by_ppid.setdefault(ppid, []).append(pid)
        if pgid > 0:
            pids_by_pgid.setdefault(pgid, []).append(pid)

    totals: dict[int, int] = {}
    for root in root_pids:
        seeds: list[int] = []
        if root in rss_by_pid:
            seeds.append(root)
        seeds.extend(pids_by_pgid.get(root, ()))
        if not seeds:
            continue
        seen: set[int] = set()
        stack = list(seeds)
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            stack.extend(children_by_ppid.get(current, ()))
        totals[root] = sum(rss_by_pid.get(pid, 0) for pid in seen)
    return totals


def sample_process_trees_bytes(root_pids: Iterable[int]) -> dict[int, int] | None:
    """Sample RSS bytes for each supervisor root's process tree on POSIX; None when unavailable."""
    roots = {pid for pid in root_pids if pid > 0}
    if not roots:
        return {}
    if os.name != "posix":
        return None
    try:
        completed = subprocess.run(
            ["ps", "-A", "-o", "pid=,ppid=,pgid=,rss="],
            capture_output=True,
            text=True,
            timeout=_MEMORY_SAMPLE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0 or not completed.stdout.strip():
        return None
    return parse_ps_trees(completed.stdout, roots)


def _child_env(prepared: PreparedCommand) -> dict[str, str]:
    env = {name: value for name, value in os.environ.items() if name not in prepared.unset_env}
    return {**env, **prepared.extra_env}


def session_state(prepared: PreparedCommand, session_id: str | None) -> object:
    """The native session's stored state as the Adapter reads it, or None."""
    if prepared.session_state is None or session_id is None:
        return None
    return prepared.session_state(_child_env(prepared), session_id)


def launch_signature(
    prepared: PreparedCommand, account: str | None, session_id: str | None = None
) -> LaunchSignature:
    """What a reused process must have been started with, and the state of the session it
    serves: anything else needs a new one. The session state comes last (see KeptProcess)."""
    inputs = None
    if prepared.launch_inputs is not None:
        inputs = prepared.launch_inputs(_child_env(prepared))
    return (
        prepared.argv,
        str(prepared.cwd),
        tuple(sorted(prepared.unset_env)),
        tuple(sorted(prepared.extra_env.items())),
        account,
        inputs,
        session_state(prepared, session_id),
    )


def can_keep(prepared: PreparedCommand) -> bool:
    """Files and directories made for one run are removed when it ends, so such a run's process
    cannot outlive it."""
    return prepared.keep_alive and not prepared.cleanup_paths and prepared.temp_dir_env is None


@dataclass(slots=True)
class _TurnBytes:
    limit: int
    observe: Callable[[bytes], None]
    on_exceeded: Callable[[], None]
    data: bytearray = field(default_factory=bytearray)
    exceeded: bool = False

    def take(self, chunk: bytes) -> None:
        self.observe(chunk)
        remaining = self.limit - len(self.data)
        if remaining > 0:
            self.data.extend(chunk[:remaining])
        if len(chunk) > remaining and not self.exceeded:
            self.exceeded = True
            self.on_exceeded()


class StderrDrain:
    """Reads a process's stderr for its whole life, so an idle provider never blocks on a full
    pipe; only what it writes during a turn is retained, up to that turn's limit."""

    def __init__(self, stream: asyncio.StreamReader) -> None:
        self._turn: _TurnBytes | None = None
        self._task = asyncio.create_task(self._read(stream))

    async def _read(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(64 * 1024):
            if self._turn is not None:
                self._turn.take(chunk)

    def begin(
        self, limit: int, observe: Callable[[bytes], None], on_exceeded: Callable[[], None]
    ) -> None:
        self._turn = _TurnBytes(limit, observe, on_exceeded)

    def end(self) -> tuple[bytes, bool]:
        turn, self._turn = self._turn, None
        return (bytes(turn.data), turn.exceeded) if turn is not None else (b"", False)

    async def finish(self) -> tuple[bytes, bool]:
        """The turn's bytes once the stream has closed; cancelling this leaves the reader."""
        await asyncio.wait({self._task})
        return self.end()

    async def close(self) -> None:
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)


@dataclass(eq=False, slots=True)
class KeptProcess:
    supervised: SupervisedProcess
    signature: LaunchSignature
    stderr: StderrDrain
    prepared: PreparedCommand
    # Called once when the process ends, however it ends (ADR-0146 channel slots).
    on_end: Callable[[KeptProcess], None] | None = None
    _ended: bool = False
    turn_seq: int = 0

    @property
    def pid(self) -> int | None:
        return self.supervised.process.pid

    @classmethod
    def adopt(
        cls,
        supervised: SupervisedProcess,
        signature: LaunchSignature,
        prepared: PreparedCommand,
        *,
        on_end: Callable[[KeptProcess], None] | None = None,
    ) -> KeptProcess:
        stream = supervised.process.stderr
        if stream is None:
            raise RuntimeError("provider subprocess pipes were not created")
        return cls(supervised, signature, StderrDrain(stream), prepared, on_end)

    def settle(self, session_id: str) -> None:
        """Record the session's stored state as this process leaves it, so a resume finds out
        when something else (another service's one-off run) has continued the session since;
        what the process was started with stays as it was then."""
        self.signature = (*self.signature[:-1], session_state(self.prepared, session_id))

    def alive(self) -> bool:
        return self.supervised.process.returncode is None and not self.supervised.completion.done()

    async def end(self) -> None:
        """Stop the process tree through its supervisor, as any other run's cleanup does."""
        try:
            try:
                if self.supervised.process.returncode is None:
                    await terminate_process_tree(
                        self.supervised.process, completion=self.supervised.completion
                    )
            finally:
                await self.stderr.close()
                # A process kept and then ended has nobody left to collect its stdin writer.
                stdin = self.supervised.process.stdin
                if stdin is not None:
                    stdin.close()
                    with suppress(BrokenPipeError, ConnectionResetError):
                        await stdin.wait_closed()
        finally:
            if not self._ended:
                self._ended = True
                if self.on_end is not None:
                    try:
                        self.on_end(self)
                    except Exception:
                        logger.debug("Kept process end callback failed", exc_info=True)


@dataclass(slots=True)
class _Entry:
    kept: KeptProcess
    timer: asyncio.TimerHandle
    on_exit: Callable[[asyncio.Task[ProviderCompletion]], None]
    keep_until: float
    keep_until_wall: float | None = None

    def release(self) -> None:
        self.timer.cancel()
        self.kept.supervised.completion.remove_done_callback(self.on_exit)


def _wall_now() -> float | None:
    wall = getattr(time, "time", None)
    if callable(wall):
        value = wall()
        if isinstance(value, (int, float)):
            return float(value)
    return None


def _is_expired(entry: _Entry, now: float, wall: float | None) -> bool:
    return now >= entry.keep_until or (
        wall is not None and entry.keep_until_wall is not None and wall >= entry.keep_until_wall
    )


class WarmPool:
    """Kept processes by (provider, native session): one per session, bounded by idle TTL,
    memory budget, and count cap (ADR-0120)."""

    def __init__(
        self,
        keep_seconds: float = KEEP_SECONDS,
        limit: int = MAX_KEPT,
        max_memory_bytes: int = MAX_MEMORY_BYTES,
        memory_sampler: MemorySampler | None = None,
    ) -> None:
        self.keep_seconds = keep_seconds
        self.limit = limit
        self.max_memory_bytes = max_memory_bytes
        self._memory_sampler = memory_sampler
        # Least recently used first.
        self._entries: OrderedDict[tuple[str, str], _Entry] = OrderedDict()
        self._ending: dict[asyncio.Task[None], tuple[tuple[str, str], KeptProcess]] = {}
        self._admit_lock = asyncio.Lock()
        self._sample_fallback_logged = False
        self._closed = False

    def __len__(self) -> int:
        return len(self._entries)

    def take(self, provider: str, session_id: str) -> KeptProcess | None:
        """Remove and return the session's kept process; its keep period stops.
        An entry whose idle deadline already passed is ended and not returned."""
        key = (provider, session_id)
        entry = self._entries.pop(key, None)
        if entry is None:
            return None
        entry.release()
        if _is_expired(entry, time.monotonic(), _wall_now()) or not entry.kept.alive():
            self._end(key, entry.kept)
            return None
        return entry.kept

    def serves(self, provider: str, session_id: str, signature: LaunchSignature) -> bool:
        """Whether a kept process started this way can serve the session's next turn: same
        signature, alive, and still within its idle keep period (its timer may run late when
        the loop is busy or after host sleep)."""
        entry = self._entries.get((provider, session_id))
        return (
            entry is not None
            and entry.kept.signature == signature
            and not _is_expired(entry, time.monotonic(), _wall_now())
            and entry.kept.alive()
        )

    def peek_env(self, provider: str, session_id: str, key: str) -> str | None:
        """An environment value of the session's kept process while it can still be reused,
        without taking it."""
        entry = self._entries.get((provider, session_id))
        if (
            entry is None
            or _is_expired(entry, time.monotonic(), _wall_now())
            or not entry.kept.alive()
        ):
            return None
        return entry.kept.prepared.extra_env.get(key)

    async def ended(self, provider: str, session_id: str) -> None:
        """Wait until no process of the session is still ending, so a new one never shares the
        native session with an old one on its way out."""
        key = (provider, session_id)
        ending = [task for task, (owner, _kept) in self._ending.items() if owner == key]
        if ending:
            await asyncio.gather(*ending, return_exceptions=True)

    async def release(self, provider: str, session_id: str) -> None:
        """End the session's kept process, if any, for a run that resumes it elsewhere."""
        async with self._admit_lock:
            kept = self.take(provider, session_id)
        if kept is not None:
            await kept.end()
        await self.ended(provider, session_id)

    async def admit(
        self,
        provider: str,
        session_id: str,
        kept: KeptProcess,
        *,
        should_keep: Callable[[], bool] | None = None,
    ) -> bool:
        """Sample process-tree memory off the event loop and admit `kept` under the pool lock."""
        key = (provider, session_id)
        settled = False
        try:
            async with self._admit_lock:
                if (
                    self._closed
                    or (should_keep is not None and not should_keep())
                    or not kept.alive()
                    or self.limit <= 0
                    or self.max_memory_bytes <= 0
                ):
                    settled = True
                    self._end(key, kept)
                    return False
                pids = self._tracked_pids(kept)
                snapshot = await asyncio.to_thread(self._safe_sample, pids)
                if (
                    self._closed
                    or (should_keep is not None and not should_keep())
                    or not kept.alive()
                ):
                    settled = True
                    self._end(key, kept)
                    return False
                admitted = self.keep(provider, session_id, kept, memory_snapshot=snapshot)
                settled = True
                return admitted
        finally:
            if not settled:
                self._end(key, kept)

    def _tracked_pids(self, candidate: KeptProcess) -> set[int]:
        pids: set[int] = set()
        if candidate.pid is not None and candidate.pid > 0:
            pids.add(candidate.pid)
        for entry in self._entries.values():
            # Include entries even if the root just reported exit before _prune_stale moves them
            # to _ending, so still-living process-group descendants are sampled and accounted for.
            if entry.kept.pid is not None and entry.kept.pid > 0:
                pids.add(entry.kept.pid)
        for _owner, ending in self._ending.values():
            # Include all trees still tearing down: descendants in the process group may remain
            # alive during supervisor cleanup even after the root process reports exit.
            if ending.pid is not None and ending.pid > 0:
                pids.add(ending.pid)
        return pids

    def _safe_sample(self, pids: set[int]) -> dict[int, int] | None:
        sampler = self._memory_sampler or sample_process_trees_bytes
        try:
            snapshot = sampler(pids)
        except Exception:
            snapshot = None
        if snapshot is None and pids and not self._sample_fallback_logged:
            self._sample_fallback_logged = True
            logger.warning(
                "WarmPool memory sampling unavailable; falling back to budget/3 per process"
            )
        return snapshot

    def _prune_stale(self, now: float, wall: float | None) -> None:
        stale = [
            key
            for key, entry in self._entries.items()
            if _is_expired(entry, now, wall) or not entry.kept.alive()
        ]
        for key in stale:
            entry = self._entries.pop(key)
            entry.release()
            self._end(key, entry.kept)

    def _resolve_memory(
        self,
        kept: KeptProcess,
        snapshot: Mapping[int, int] | None,
        fallback: int,
    ) -> tuple[int, dict[tuple[str, str], int], int] | None:
        """Return (candidate_bytes, existing_bytes_by_key, ending_bytes) or None to reject."""
        if snapshot is None:
            cand_bytes = fallback
            existing = {k: fallback for k in self._entries}
            ending_bytes = sum(
                fallback for _owner, proc in self._ending.values() if proc is not kept
            )
            return cand_bytes, existing, ending_bytes

        cand_pid = kept.pid
        cand_read = snapshot.get(cand_pid) if cand_pid is not None else None
        if cand_read is None or cand_read > self.max_memory_bytes:
            return None

        existing: dict[tuple[str, str], int] = {}
        for k, entry in self._entries.items():
            pid = entry.kept.pid
            measured = snapshot.get(pid) if pid is not None else None
            existing[k] = fallback if measured is None else measured

        ending_bytes = 0
        for _owner, proc in self._ending.values():
            if proc is kept:
                continue
            pid = proc.pid
            measured = snapshot.get(pid) if pid is not None else None
            if measured is not None:
                ending_bytes += measured
            elif proc.alive():
                ending_bytes += fallback
        return cand_read, existing, ending_bytes

    def keep(
        self,
        provider: str,
        session_id: str,
        kept: KeptProcess,
        *,
        memory_snapshot: Mapping[int, int] | None = None,
    ) -> bool:
        """Keep a process for its session's next turn, restarting its idle keep period.
        Returns True when admitted into the pool, False when ended instead."""
        key = (provider, session_id)
        if self._closed or not kept.alive() or self.limit <= 0 or self.max_memory_bytes <= 0:
            self._end(key, kept)
            return False

        now = time.monotonic()
        wall = _wall_now()
        previous = self._entries.pop(key, None)
        if previous is not None:
            previous.release()
            if previous.kept is not kept:
                self._end(key, previous.kept)
        self._prune_stale(now, wall)

        fallback = fallback_memory_bytes(self.max_memory_bytes)
        accounting = self._resolve_memory(kept, memory_snapshot, fallback)
        if accounting is None:
            self._end(key, kept)
            return False
        cand_bytes, existing_bytes, ending_bytes = accounting
        if cand_bytes + ending_bytes > self.max_memory_bytes:
            self._end(key, kept)
            return False

        kept_total = sum(existing_bytes.values())
        while self._entries and (
            len(self._entries) + 1 > self.limit
            or kept_total + ending_bytes + cand_bytes > self.max_memory_bytes
        ):
            oldest_key, oldest = self._entries.popitem(last=False)
            oldest.release()
            kept_total -= existing_bytes.pop(oldest_key, 0)
            self._end(oldest_key, oldest.kept)

        def on_exit(_completion: asyncio.Task[ProviderCompletion]) -> None:
            self._expire(key, kept)

        keep_until = now + self.keep_seconds
        keep_until_wall = (wall + self.keep_seconds) if wall is not None else None
        timer = asyncio.get_running_loop().call_later(self.keep_seconds, self._expire, key, kept)
        kept.supervised.completion.add_done_callback(on_exit)
        self._entries[key] = _Entry(kept, timer, on_exit, keep_until, keep_until_wall)
        return True

    def _drain_entries(self) -> None:
        while self._entries:
            key, entry = self._entries.popitem(last=False)
            entry.release()
            self._end(key, entry.kept)

    async def close(self) -> None:
        """End every kept process and wait for all of them, including those already ending."""
        self._closed = True
        self._drain_entries()
        async with self._admit_lock:
            self._drain_entries()
        while self._ending:
            await asyncio.gather(*list(self._ending), return_exceptions=True)

    def _expire(self, key: tuple[str, str], kept: KeptProcess) -> None:
        entry = self._entries.get(key)
        if entry is None or entry.kept is not kept:
            return
        del self._entries[key]
        entry.release()
        self._end(key, kept)

    def _end(self, key: tuple[str, str], kept: KeptProcess) -> None:
        task = asyncio.create_task(kept.end())
        self._ending[task] = (key, kept)
        task.add_done_callback(lambda done: self._ending.pop(done, None))
