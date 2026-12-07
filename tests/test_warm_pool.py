"""Processes kept after a turn for the next resume of the same session (ADR-0120)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentnave import warm_pool
from agentnave.adapters.base import PreparedCommand
from agentnave.core import InvocationManager, TurnContinuation
from agentnave.models import InvocationRequest, InvocationResult, InvocationStatus
from agentnave.processes import spawn_process
from agentnave.warm_pool import KeptProcess, WarmPool

# Speaks the keep-alive contract: one JSON turn per stdin line, Codex exec events per turn.
_TURNS = """
import json, os, signal, sys, time
if "slow-exit" in sys.argv:
    signal.signal(signal.SIGTERM, lambda *_: (time.sleep(1), sys.exit(0)))
count, session = 0, None
for raw in sys.stdin:
    turn = json.loads(raw)
    count += 1
    session = turn.get("session_id") or session or f"thread-{os.getpid()}"
    print(json.dumps({"type": "thread.started", "thread_id": session}), flush=True)
    if turn["prompt"].startswith("sleep:"):
        time.sleep(float(turn["prompt"].split(":", 1)[1]))
    if turn["prompt"] == "slow":
        time.sleep(60)
    if turn["prompt"] == "fail":
        print(json.dumps({"type": "turn.failed", "error": {"message": "boom"}}), flush=True)
        continue
    text = f"{os.getpid()}:{count}"
    item = {"type": "agent_message", "text": text}
    print(json.dumps({"type": "item.completed", "item": item}), flush=True)
    print(json.dumps({"type": "turn.completed"}), flush=True)
"""


# A one-off command: reports one turn and exits, like a cold `exec resume`.
_ONE_OFF = """
import json, os
print(json.dumps({"type": "thread.started", "thread_id": "one-off"}), flush=True)
item = {"type": "agent_message", "text": f"one-off:{os.getpid()}"}
print(json.dumps({"type": "item.completed", "item": item}), flush=True)
print(json.dumps({"type": "turn.completed"}), flush=True)
"""


def _one_off(tmp_path: Path, session_id: str | None, prompt: str) -> PreparedCommand:
    return PreparedCommand(
        (sys.executable, "-c", _ONE_OFF), tmp_path, _line(session_id, prompt), keep_alive=False
    )


def _turn(tmp_path: Path, prompt: str, session_id: str | None, *variant: str) -> PreparedCommand:
    line = json.dumps({"session_id": session_id, "prompt": prompt}).encode() + b"\n"
    return PreparedCommand(
        (sys.executable, "-c", _TURNS, *variant), tmp_path, line, keep_alive=True
    )


async def _run(
    manager: InvocationManager,
    tmp_path: Path,
    prompt: str = "work",
    session_id: str | None = None,
    *variant: str,
) -> InvocationResult:
    request = InvocationRequest("codex", prompt, tmp_path, session_id=session_id)
    invocation_id = manager.start(request, prepared=_turn(tmp_path, prompt, session_id, *variant))
    result = await manager.wait(invocation_id, 30)
    assert result is not None
    return result


def _line(session_id: str | None, prompt: str) -> bytes:
    return json.dumps({"session_id": session_id, "prompt": prompt}).encode() + b"\n"


async def _run_prepared(
    manager: InvocationManager, request: InvocationRequest, prepared: PreparedCommand
) -> InvocationResult:
    result = await manager.wait(manager.start(request, prepared=prepared), 30)
    assert result is not None
    return result


def _pid(result: InvocationResult) -> int:
    assert result.status is InvocationStatus.SUCCEEDED, result
    return int(result.output.split(":")[0])


def _turn_number(result: InvocationResult) -> int:
    return int(result.output.split(":")[1])


async def _gone(pid: int) -> bool:
    """Whether the process has exited, waiting up to five seconds (POSIX only)."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        await asyncio.sleep(0.05)
    return False


posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX process liveness check")


@pytest.mark.asyncio
async def test_resume_within_keep_period_reuses_the_process(tmp_path: Path) -> None:
    manager = InvocationManager()
    try:
        first = await _run(manager, tmp_path)
        assert first.session_id is not None
        # Kept, but no longer a run: nothing counts it against the running limit.
        assert manager.active_ids() == set()
        second = await _run(manager, tmp_path, "again", first.session_id)
        assert (_pid(second), _turn_number(second)) == (_pid(first), 2)
        assert second.session_id == first.session_id
        third = await _run(manager, tmp_path, "more", first.session_id)
        assert (_pid(third), _turn_number(third)) == (_pid(first), 3)
    finally:
        await manager.shutdown()
    if os.name == "posix":
        assert await _gone(_pid(first))


@pytest.mark.asyncio
async def test_changed_launch_inputs_start_a_new_process(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("a")

    def inputs(_env: Mapping[str, str]) -> object:
        return config.read_text()

    manager = InvocationManager()
    try:
        kept = replace(_turn(tmp_path, "work", None), launch_inputs=inputs)
        # The same launch reuses the process while its inputs stay the same ...
        first = await _run_prepared(manager, InvocationRequest("codex", "work", tmp_path), kept)
        same = replace(kept, stdin=_line(first.session_id, "again"))
        request = InvocationRequest("codex", "again", tmp_path, session_id=first.session_id)
        assert _pid(await _run_prepared(manager, request, same)) == _pid(first)
        # ... and a changed config file starts a new one.
        config.write_text("b")
        changed = await _run_prepared(manager, request, same)
        assert _pid(changed) != _pid(first)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_launch_inputs_are_read_once_for_choosing_and_launching(tmp_path: Path) -> None:
    readings = iter(["a", "a", "b"])

    def inputs(_env: Mapping[str, str]) -> object:
        return next(readings)

    manager = InvocationManager()
    try:
        kept = replace(_turn(tmp_path, "work", None), launch_inputs=inputs)
        first = await _run_prepared(manager, InvocationRequest("codex", "work", tmp_path), kept)
        request = InvocationRequest("codex", "again", tmp_path, session_id=first.session_id)
        unkept = replace(_turn(tmp_path, "again", first.session_id, "unkept"), keep_alive=False)
        resume = replace(kept, stdin=_line(first.session_id, "again"), unkept=unkept)
        # One reading serves both the choice and the launch: a later one cannot end the kept
        # process the choice took ...
        assert _pid(await _run_prepared(manager, request, resume)) == _pid(first)
        # ... and a reading that differs from the kept process's runs the one-off command.
        other = await _run_prepared(manager, request, resume)
        assert _pid(other) != _pid(first) and _turn_number(other) == 1
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_session_continued_elsewhere_is_not_served_by_the_kept_process(
    tmp_path: Path,
) -> None:
    log = tmp_path / "rollout.jsonl"
    log.write_text("turn 1")

    def state(_env: Mapping[str, str], _session_id: str) -> object:
        return log.read_text()

    manager = InvocationManager()
    try:
        kept = replace(_turn(tmp_path, "work", None), session_state=state)
        first = await _run_prepared(manager, InvocationRequest("codex", "work", tmp_path), kept)
        request = InvocationRequest("codex", "again", tmp_path, session_id=first.session_id)
        unkept = replace(_turn(tmp_path, "again", first.session_id, "unkept"), keep_alive=False)
        resume = replace(kept, stdin=_line(first.session_id, "again"), unkept=unkept)
        # Another service's one-off run wrote to the session since this one kept its process.
        log.write_text("turn 1, turn 2 elsewhere")
        resumed = await _run_prepared(manager, request, resume)
        assert _pid(resumed) != _pid(first) and _turn_number(resumed) == 1
        if os.name == "posix":
            assert await _gone(_pid(first))
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_resume_without_a_kept_process_runs_the_unkept_command(tmp_path: Path) -> None:
    manager = InvocationManager()
    try:
        first = await _run(manager, tmp_path)
        request = InvocationRequest("codex", "again", tmp_path, session_id=first.session_id)
        unkept = replace(_turn(tmp_path, "again", first.session_id, "unkept"), keep_alive=False)
        resume = replace(_turn(tmp_path, "again", first.session_id), unkept=unkept)
        # A kept process serves the resume ...
        assert _pid(await _run_prepared(manager, request, resume)) == _pid(first)
        # ... and with none kept for the session, the one-off command runs, unkept.
        other = InvocationRequest("codex", "again", tmp_path, session_id="never-kept")
        cold = replace(resume, unkept=replace(unkept, stdin=_line("never-kept", "again")))
        result = await _run_prepared(manager, other, cold)
        assert _pid(result) != _pid(first) and _turn_number(result) == 1
        if os.name == "posix":
            assert await _gone(_pid(result))
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_kept_process_ends_when_the_keep_period_runs_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(InvocationManager, "keep_seconds", 0.3)
    manager = InvocationManager()
    try:
        first = await _run(manager, tmp_path)
        await asyncio.sleep(0.6)
        if os.name == "posix":
            assert await _gone(_pid(first))
        resumed = await _run(manager, tmp_path, "again", first.session_id)
        assert _pid(resumed) != _pid(first)
        assert _turn_number(resumed) == 1
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_repeated_resumes_have_no_hard_lifetime_cutoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(InvocationManager, "keep_seconds", 2.0)
    manager = InvocationManager()
    try:
        first = await _run(manager, tmp_path)
        assert first.session_id is not None
        # Each resume resets the idle keep period; there is no hard age cutoff (ADR-0120).
        second = await _run(manager, tmp_path, "sleep:0.6", first.session_id)
        assert (_pid(second), _turn_number(second)) == (_pid(first), 2)
        third = await _run(manager, tmp_path, "sleep:0.6", first.session_id)
        assert (_pid(third), _turn_number(third)) == (_pid(first), 3)
        fourth = await _run(manager, tmp_path, "again", first.session_id)
        assert (_pid(fourth), _turn_number(fourth)) == (_pid(first), 4)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_serves_and_take_reject_a_process_past_its_keep_period(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1000.0
    monkeypatch.setattr(warm_pool, "time", SimpleNamespace(monotonic=lambda: now))
    pool = WarmPool(keep_seconds=5)
    supervised = await spawn_process(
        (sys.executable, "-c", "import time; time.sleep(60)"), tmp_path
    )
    kept = KeptProcess.adopt(supervised, (), _turn(tmp_path, "work", None))
    try:
        assert pool.keep("codex", "session", kept, memory_snapshot={kept.pid or 0: 1024})
        assert pool.serves("codex", "session", ())
        # Its keep timer is still pending, but monotonic time already passed keep_until.
        now = 1006.0
        assert not pool.serves("codex", "session", ())
        assert pool.take("codex", "session") is None
        await pool.ended("codex", "session")
        assert not kept.alive()
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_resume_falls_back_when_the_kept_process_idle_expires_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = InvocationManager()
    try:
        prepared = _turn(tmp_path, "work", None)
        first = await _run_prepared(manager, InvocationRequest("codex", "work", tmp_path), prepared)
        assert first.session_id is not None

        # `serves` still says yes, but by the time `_launch` calls `take`, the idle period is over.
        def serves(
            _self: WarmPool,
            _provider: str,
            _session_id: str,
            _signature: tuple[object, ...],
        ) -> bool:
            return True

        monkeypatch.setattr(WarmPool, "serves", serves)
        later = SimpleNamespace(monotonic=lambda: time.monotonic() + warm_pool.KEEP_SECONDS + 1)
        monkeypatch.setattr(warm_pool, "time", later)
        request = InvocationRequest("codex", "again", tmp_path, session_id=first.session_id)
        resume = replace(
            prepared,
            stdin=_line(first.session_id, "again"),
            unkept=_one_off(tmp_path, first.session_id, "again"),
        )
        result = await _run_prepared(manager, request, resume)
        assert result.status is InvocationStatus.SUCCEEDED, result
        # The one-off command ran instead of a new app-server asked to resume a session.
        assert result.output.startswith("one-off:")
        if os.name == "posix":
            assert await _gone(_pid(first))
            assert await _gone(int(result.output.split(":")[1]))
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_resume_started_differently_ends_the_kept_process(tmp_path: Path) -> None:
    manager = InvocationManager()
    try:
        first = await _run(manager, tmp_path)
        other = await _run(manager, tmp_path, "again", first.session_id, "other-launch")
        assert _pid(other) != _pid(first)
        if os.name == "posix":
            assert await _gone(_pid(first))
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_more_kept_than_the_limit_ends_the_least_recently_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(InvocationManager, "max_kept", 2)
    manager = InvocationManager()
    try:
        oldest = await _run(manager, tmp_path)
        middle = await _run(manager, tmp_path)
        # Using the oldest again makes the middle one the least recently used.
        reused = await _run(manager, tmp_path, "again", oldest.session_id)
        assert _pid(reused) == _pid(oldest)
        newest = await _run(manager, tmp_path)
        if os.name == "posix":
            assert await _gone(_pid(middle))
        assert _pid(await _run(manager, tmp_path, "x", middle.session_id)) != _pid(middle)
        assert _pid(await _run(manager, tmp_path, "x", newest.session_id)) == _pid(newest)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_cancelled_or_failed_turn_does_not_keep_the_process(tmp_path: Path) -> None:
    manager = InvocationManager()
    try:
        first = await _run(manager, tmp_path)
        assert first.session_id is not None
        request = InvocationRequest("codex", "slow", tmp_path, session_id=first.session_id)
        slow = manager.start(request, prepared=_turn(tmp_path, "slow", first.session_id))
        await asyncio.sleep(0.3)
        cancelled = await manager.cancel(slow)
        assert cancelled.status is InvocationStatus.CANCELLED
        if os.name == "posix":
            assert await _gone(_pid(first))
        resumed = await _run(manager, tmp_path, "again", first.session_id)
        failed = await _run(manager, tmp_path, "fail", resumed.session_id)
        assert failed.status is InvocationStatus.FAILED
        after = await _run(manager, tmp_path, "again", resumed.session_id)
        assert _pid(after) != _pid(resumed)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@posix_only
async def test_parent_cancelled_while_waiting_on_children_ends_its_kept_process(
    tmp_path: Path,
) -> None:
    """A delegating bot's first turn keeps its process; cancelling the bot while it waits for
    its children (ADR-0144 §8) must not leave that process in the pool."""
    manager = InvocationManager()
    waiting = asyncio.Event()
    first: list[InvocationResult] = []

    async def wait_for_children(invocation_id: str, result: InvocationResult) -> TurnContinuation:
        first.append(result)
        waiting.set()
        cancel = manager.cancel_event_of(invocation_id)
        assert cancel is not None
        await cancel.wait()
        return TurnContinuation(terminal_result=replace(result, status=InvocationStatus.CANCELLED))

    try:
        request = InvocationRequest("codex", "work", tmp_path)
        parent = manager.start(
            request, prepared=_turn(tmp_path, "work", None), on_turn_complete=wait_for_children
        )
        await asyncio.wait_for(waiting.wait(), 30)
        assert len(manager._pool) == 1  # pyright: ignore[reportPrivateUsage]
        cancelled = await manager.cancel(parent)
        assert cancelled.status is InvocationStatus.CANCELLED
        assert len(manager._pool) == 0  # pyright: ignore[reportPrivateUsage]
        assert await _gone(_pid(first[0]))
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@posix_only
async def test_evicting_a_waiting_parents_session_ends_its_kept_process(tmp_path: Path) -> None:
    manager = InvocationManager()
    first: list[InvocationResult] = []

    async def fall_asleep(invocation_id: str, result: InvocationResult) -> None:
        first.append(result)
        await manager.evict_warm_session(invocation_id)

    try:
        request = InvocationRequest("codex", "work", tmp_path)
        parent = manager.start(
            request, prepared=_turn(tmp_path, "work", None), on_turn_complete=fall_asleep
        )
        result = await manager.wait(parent, 30)
        assert result is not None and result.status is InvocationStatus.SUCCEEDED
        assert len(manager._pool) == 0  # pyright: ignore[reportPrivateUsage]
        assert await _gone(_pid(first[0]))
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@posix_only
async def test_shutdown_ends_kept_processes(tmp_path: Path) -> None:
    manager = InvocationManager()
    first = await _run(manager, tmp_path)
    second = await _run(manager, tmp_path)
    await manager.shutdown()
    assert await _gone(_pid(first))
    assert await _gone(_pid(second))


@pytest.mark.asyncio
async def test_unkept_resume_of_a_kept_session_ends_the_kept_process(tmp_path: Path) -> None:
    manager = InvocationManager()
    try:
        first = await _run(manager, tmp_path)
        request = InvocationRequest("codex", "again", tmp_path, session_id=first.session_id)
        unkept = replace(_turn(tmp_path, "again", first.session_id), keep_alive=False)
        result = await manager.wait(manager.start(request, prepared=unkept), 30)
        assert result is not None and _pid(result) != _pid(first)
        if os.name == "posix":
            assert await _gone(_pid(first))
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_isolated_run_does_not_keep_the_process(tmp_path: Path) -> None:
    manager = InvocationManager()
    try:
        request = InvocationRequest("codex", "work", tmp_path)
        invocation_id = manager.start(
            request, prepared=_turn(tmp_path, "work", None), isolated=True
        )
        first = await manager.wait(invocation_id, 30)
        assert first is not None and first.session_id is not None
        if os.name == "posix":
            assert await _gone(_pid(first))
        resumed = await _run(manager, tmp_path, "again", first.session_id)
        assert _pid(resumed) != _pid(first)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@posix_only
async def test_resume_waits_for_the_sessions_ending_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(InvocationManager, "keep_seconds", 0.2)
    manager = InvocationManager()
    try:
        # The kept process takes a second to exit once it is told to.
        first = await _run(manager, tmp_path, "work", None, "slow-exit")
        await asyncio.sleep(0.4)  # its keep period ran out: it is ending now
        resumed = await _run(manager, tmp_path, "again", first.session_id, "slow-exit")
        assert _pid(resumed) != _pid(first)
        try:
            os.kill(_pid(first), 0)
        except ProcessLookupError:
            pass
        else:
            pytest.fail("the new process started while the old one was still ending")
    finally:
        await manager.shutdown()


def test_parse_ps_trees_sums_descendants_and_pgid_without_double_counting() -> None:
    sample = "\n".join(
        [
            # Supervisor root 100, child 101 in same pgid, grandchild 102 in a new pgid,
            # and reparented child 103 (ppid=1) still in pgid 100.
            "100 1 100 100",
            "101 100 100 200",
            "102 101 102 300",
            "103 1 100 400",
            # Unrelated process tree 200.
            "200 1 200 500",
            "bad line ignored",
        ]
    )
    totals = warm_pool.parse_ps_trees(sample, {100, 999})
    assert totals == {100: (100 + 200 + 300 + 400) * 1024}


@pytest.mark.asyncio
async def test_memory_budget_evicts_lru_and_preserves_existing_when_candidate_exceeds_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gib = 1024 * 1024 * 1024
    assigned: dict[int, int] = {}
    oversize_next = False

    def fake_sampler(pids: Iterable[int]) -> dict[int, int]:
        out: dict[int, int] = {}
        for pid in pids:
            if pid not in assigned:
                assigned[pid] = 3 * gib if oversize_next else 800 * 1024 * 1024
            out[pid] = assigned[pid]
        return out

    monkeypatch.setattr(InvocationManager, "max_kept", 6)
    monkeypatch.setattr(InvocationManager, "max_memory_bytes", 2 * gib)
    monkeypatch.setattr(warm_pool, "sample_process_trees_bytes", fake_sampler)
    manager = InvocationManager()
    try:
        s1 = await _run(manager, tmp_path)
        s2 = await _run(manager, tmp_path)
        # Reusing s1 makes s2 least recently used.
        assert _pid(await _run(manager, tmp_path, "again", s1.session_id)) == _pid(s1)
        # s3 (800 MiB) pushes total to 2400 MiB > 2 GiB, evicting LRU s2 while keeping s1 and s3.
        s3 = await _run(manager, tmp_path)
        assert s2.session_id is not None
        await manager._pool.ended("codex", s2.session_id)  # pyright: ignore[reportPrivateUsage]
        if os.name == "posix":
            assert await _gone(_pid(s2))
        assert _pid(await _run(manager, tmp_path, "check", s1.session_id)) == _pid(s1)
        assert _pid(await _run(manager, tmp_path, "check", s3.session_id)) == _pid(s3)

        # A single candidate larger than the whole 2 GiB budget is rejected without evicting s1/s3.
        oversize_next = True
        giant = await _run(manager, tmp_path)
        assert giant.status is InvocationStatus.SUCCEEDED
        assert giant.session_id is not None
        await manager._pool.ended("codex", giant.session_id)  # pyright: ignore[reportPrivateUsage]
        if os.name == "posix":
            assert await _gone(_pid(giant))
        assert _pid(await _run(manager, tmp_path, "still-warm", s1.session_id)) == _pid(s1)
        assert _pid(await _run(manager, tmp_path, "still-warm", s3.session_id)) == _pid(s3)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_single_candidate_sample_miss_refuses_keep_without_evicting_existing(
    tmp_path: Path,
) -> None:
    pool = WarmPool(keep_seconds=60, limit=6, max_memory_bytes=2000)
    p1 = KeptProcess.adopt(
        await spawn_process((sys.executable, "-c", "import time; time.sleep(60)"), tmp_path),
        (),
        _turn(tmp_path, "work", None),
    )
    p2 = KeptProcess.adopt(
        await spawn_process((sys.executable, "-c", "import time; time.sleep(60)"), tmp_path),
        (),
        _turn(tmp_path, "work", None),
    )
    try:
        assert p1.pid is not None and p2.pid is not None
        assert pool.keep("codex", "s1", p1, memory_snapshot={p1.pid: 600})
        # Batch snapshot succeeds (non-None) but omits candidate p2: reject p2, keep p1.
        assert not pool.keep("codex", "s2", p2, memory_snapshot={p1.pid: 600})
        assert len(pool) == 1
        assert pool.serves("codex", "s1", ())
        await pool.ended("codex", "s2")
        assert not p2.alive()
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_batch_sample_unavailable_or_error_falls_back_to_three_without_failing_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_sampler(_pids: object) -> dict[int, int] | None:
        raise RuntimeError("ps exploded")

    monkeypatch.setattr(InvocationManager, "max_kept", 6)
    monkeypatch.setattr(warm_pool, "sample_process_trees_bytes", broken_sampler)
    manager = InvocationManager()
    try:
        results = [await _run(manager, tmp_path) for _ in range(4)]
        assert all(r.status is InvocationStatus.SUCCEEDED for r in results)
        # Fallback bills budget // 3 per process, capping kept entries at 3 (oldest evicted).
        assert results[0].session_id is not None
        await manager._pool.ended("codex", results[0].session_id)  # pyright: ignore[reportPrivateUsage]
        if os.name == "posix":
            assert await _gone(_pid(results[0]))
        for kept_res in results[1:]:
            assert _pid(await _run(manager, tmp_path, "again", kept_res.session_id)) == _pid(
                kept_res
            )
        assert _pid(await _run(manager, tmp_path, "cold", results[0].session_id)) != _pid(
            results[0]
        )
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_ending_processes_count_against_memory_budget_and_serialize_concurrent_admits(
    tmp_path: Path,
) -> None:
    # Two 600-byte processes in a 1000-byte budget: p2 evicts p1 into _ending.
    # While p1 is still alive in _ending (600 bytes), p3 (500 bytes) sees cand+ending = 1100 > 1000
    # and is rejected without evicting healthy p2.
    pool = WarmPool(keep_seconds=60, limit=6, max_memory_bytes=1000)
    procs = [
        KeptProcess.adopt(
            await spawn_process(
                (sys.executable, "-c", "import time; time.sleep(60)"),
                tmp_path,
            ),
            (),
            _turn(tmp_path, "work", None),
        )
        for _ in range(3)
    ]
    try:
        p1, p2, p3 = procs
        assert p1.pid and p2.pid and p3.pid
        assert pool.keep("codex", "s1", p1, memory_snapshot={p1.pid: 600})
        assert pool.keep("codex", "s2", p2, memory_snapshot={p1.pid: 600, p2.pid: 600})
        assert len(pool) == 1 and pool.serves("codex", "s2", ())
        # p1 is currently in _ending and still alive.
        assert p1.alive()
        assert not pool.keep(
            "codex", "s3", p3, memory_snapshot={p1.pid: 600, p2.pid: 600, p3.pid: 500}
        )
        assert len(pool) == 1 and pool.serves("codex", "s2", ())
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_concurrent_admit_calls_serialize_under_memory_budget(tmp_path: Path) -> None:
    pool = WarmPool(
        keep_seconds=60,
        limit=6,
        max_memory_bytes=1000,
        memory_sampler=lambda pids: {pid: 400 for pid in pids},
    )
    procs = [
        KeptProcess.adopt(
            await spawn_process((sys.executable, "-c", "import time; time.sleep(60)"), tmp_path),
            (),
            _turn(tmp_path, "work", None),
        )
        for _ in range(4)
    ]
    try:
        await asyncio.gather(*(pool.admit("codex", f"s{i}", proc) for i, proc in enumerate(procs)))
        # Budget 1000 with 400 each fits at most 2 processes even under concurrent admission.
        assert len(pool) <= 2
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_close_waits_for_inflight_admit_and_ends_its_process(tmp_path: Path) -> None:
    entered = threading.Event()
    release = threading.Event()

    def slow_sampler(pids: Iterable[int]) -> dict[int, int]:
        entered.set()
        release.wait(timeout=5)
        return {pid: 100 for pid in pids}

    pool = WarmPool(keep_seconds=60, limit=6, max_memory_bytes=1000, memory_sampler=slow_sampler)
    proc = KeptProcess.adopt(
        await spawn_process((sys.executable, "-c", "import time; time.sleep(60)"), tmp_path),
        (),
        _turn(tmp_path, "work", None),
    )
    admit_task = asyncio.create_task(pool.admit("codex", "s1", proc))
    assert await asyncio.to_thread(entered.wait, 5)
    close_task = asyncio.create_task(pool.close())
    await asyncio.sleep(0.05)
    assert not close_task.done()
    release.set()
    assert await admit_task is False
    await close_task
    assert len(pool) == 0
    assert not proc.alive()


@pytest.mark.asyncio
async def test_ending_tree_still_counted_after_root_reports_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = WarmPool(keep_seconds=60, limit=6, max_memory_bytes=1000)
    p1 = KeptProcess.adopt(
        await spawn_process((sys.executable, "-c", "import time; time.sleep(60)"), tmp_path),
        (),
        _turn(tmp_path, "work", None),
    )
    p2 = KeptProcess.adopt(
        await spawn_process((sys.executable, "-c", "import time; time.sleep(60)"), tmp_path),
        (),
        _turn(tmp_path, "work", None),
    )
    p3 = KeptProcess.adopt(
        await spawn_process((sys.executable, "-c", "import time; time.sleep(60)"), tmp_path),
        (),
        _turn(tmp_path, "work", None),
    )
    try:
        assert p1.pid and p2.pid and p3.pid
        assert pool.keep("codex", "s1", p1, memory_snapshot={p1.pid: 600})
        orig_alive = KeptProcess.alive

        def root_exited(self: KeptProcess) -> bool:
            return False if self is p1 else orig_alive(self)

        # Even before on_exit or _prune_stale moves p1 into _ending, _tracked_pids includes p1
        # and keep() still counts its sampled process-group RSS after moving it to _ending.
        monkeypatch.setattr(KeptProcess, "alive", root_exited)
        assert p1.pid in pool._tracked_pids(p2)  # pyright: ignore[reportPrivateUsage]
        assert not pool.keep("codex", "s2", p2, memory_snapshot={p1.pid: 600, p2.pid: 500})
        # Once p1 is in _ending, a subsequent admission still tracks and counts it too.
        assert p1.pid in pool._tracked_pids(p3)  # pyright: ignore[reportPrivateUsage]
        assert not pool.keep("codex", "s3", p3, memory_snapshot={p1.pid: 600, p3.pid: 500})
        assert len(pool) == 0
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_cancel_during_admit_sampling_ends_process_without_keeping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    release = threading.Event()

    def slow_sampler(pids: Iterable[int]) -> dict[int, int]:
        entered.set()
        release.wait(timeout=5)
        return {pid: 100 for pid in pids}

    monkeypatch.setattr(warm_pool, "sample_process_trees_bytes", slow_sampler)
    manager = InvocationManager()
    try:
        request = InvocationRequest("codex", "work", tmp_path)
        invocation_id = manager.start(request, prepared=_turn(tmp_path, "work", None))
        assert await asyncio.to_thread(entered.wait, 10)
        cancel_task = asyncio.create_task(manager.cancel(invocation_id))
        await asyncio.sleep(0.05)
        release.set()
        first = await cancel_task
        assert first.status is InvocationStatus.SUCCEEDED
        assert first.session_id is not None
        if os.name == "posix":
            assert await _gone(_pid(first))
        second = await _run(manager, tmp_path, "again", first.session_id)
        assert _pid(second) != _pid(first)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_wall_clock_advance_expires_entry_when_monotonic_pauses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mono = 1000.0
    wall = 2000.0
    monkeypatch.setattr(
        warm_pool, "time", SimpleNamespace(monotonic=lambda: mono, time=lambda: wall)
    )
    pool = WarmPool(keep_seconds=5)
    kept = KeptProcess.adopt(
        await spawn_process((sys.executable, "-c", "import time; time.sleep(60)"), tmp_path),
        (),
        _turn(tmp_path, "work", None),
    )
    try:
        assert kept.pid is not None
        assert pool.keep("codex", "s1", kept, memory_snapshot={kept.pid: 1024})
        assert pool.serves("codex", "s1", ())
        # Simulate macOS/Linux host sleep: monotonic pauses while wall clock advances past TTL.
        wall += 6.0
        assert not pool.serves("codex", "s1", ())
        assert pool.take("codex", "s1") is None
        await pool.ended("codex", "s1")
        assert not kept.alive()
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_cancelled_admit_task_ends_its_process(tmp_path: Path) -> None:
    entered = threading.Event()
    release = threading.Event()

    def slow_sampler(pids: Iterable[int]) -> dict[int, int]:
        entered.set()
        release.wait(timeout=5)
        return {pid: 100 for pid in pids}

    pool = WarmPool(keep_seconds=60, limit=6, max_memory_bytes=1000, memory_sampler=slow_sampler)
    proc = KeptProcess.adopt(
        await spawn_process((sys.executable, "-c", "import time; time.sleep(60)"), tmp_path),
        (),
        _turn(tmp_path, "work", None),
    )
    try:
        admit_task = asyncio.create_task(pool.admit("codex", "s1", proc))
        assert await asyncio.to_thread(entered.wait, 5)
        admit_task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await admit_task
        await pool.ended("codex", "s1")
        assert len(pool) == 0
        assert not proc.alive()
    finally:
        await pool.close()
