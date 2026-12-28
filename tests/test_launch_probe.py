"""What an adapter asks its CLI before a launch runs off the event loop and holds nothing."""

from __future__ import annotations

import ast
import asyncio
import json
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from conftest import write_group_seats
from fake_cli import write_fake_cli
from mcp import Client
from mcp_types import CallToolResult

import agentnave
from agentnave import mcp_runtime
from agentnave.adapters import deepseek
from agentnave.adapters.base import AdapterHooks
from agentnave.host import Host
from agentnave.mcp_server import mcp
from agentnave.models import InvocationResult

_DSH = """
import json, pathlib, sys, time
if "hold" in sys.stdin.read():
    while not pathlib.Path("go").exists():
        time.sleep(0.02)
for event in (
    {"type": "session", "sessionId": "dsh-1"},
    {"type": "final", "text": "done"},
    {"type": "status", "phase": "turn_end", "reason": {"kind": "completed"}},
):
    print(json.dumps(event), flush=True)
"""


class _Probe:
    """Stands in for `dsh --dump-config`; off the event loop it waits until released."""

    def __init__(self) -> None:
        self.loop_thread = threading.get_ident()
        self.calls = 0
        self.on_loop = 0
        self.release = threading.Event()
        self.result: tuple[tuple[str, str] | None, dict[str, str]] = (("gw", "gw/flash"), {})

    def __call__(self, _executable: str) -> tuple[tuple[str, str] | None, dict[str, str]]:
        self.calls += 1
        if threading.get_ident() == self.loop_thread:
            self.on_loop += 1
        else:
            assert self.release.wait(20)
        return self.result

    async def started(self, calls: int = 1) -> None:
        async with asyncio.timeout(10):
            while self.calls < calls:
                await asyncio.sleep(0.01)


@pytest.fixture
def probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Probe]:
    def installed(_adapter: AdapterHooks) -> bool:
        return True

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_fake_cli(bin_dir, "dsh", _DSH)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(deepseek, "_bundled_paths", lambda: ())
    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    monkeypatch.setattr(AdapterHooks, "is_installed", installed)
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(exist_ok=True)
    limits = {"version": 1, "max_running": 1, "account_concurrency": {"deepseek": 1}}
    (root / "settings.json").write_text(json.dumps(limits), encoding="utf-8")
    fake = _Probe()
    monkeypatch.setattr(deepseek, "profile_routes", fake)
    yield fake
    fake.release.set()


@pytest.fixture
def runtimes(monkeypatch: pytest.MonkeyPatch) -> list[mcp_runtime.Runtime]:
    created: list[mcp_runtime.Runtime] = []
    original = mcp_runtime.Runtime.__init__

    def init(self: mcp_runtime.Runtime) -> None:
        original(self)
        created.append(self)

    monkeypatch.setattr(mcp_runtime.Runtime, "__init__", init)
    return created


def _dispatch(
    client: Client, cwd: Path, prompt: str, **options: Any
) -> asyncio.Task[CallToolResult]:
    task = {"role": "check", "provider": "deepseek", "prompt": prompt, "provider_options": options}
    arguments = {"tasks": [task], "cwd": str(cwd)}
    return asyncio.create_task(client.call_tool("start_agent", arguments))


async def _finish(rt: mcp_runtime.Runtime, started: CallToolResult) -> InvocationResult:
    assert not started.is_error, started.content
    invocation_id = cast(dict[str, Any], started.structured_content)["invocation_id"]
    result = await rt.conversations.manager.wait(invocation_id, 20)
    assert result is not None and result.output == "done", result
    await rt.conversations.wait_settled(invocation_id)
    return result


@pytest.mark.asyncio
async def test_the_server_answers_while_dsh_reports_its_routes(
    tmp_path: Path, probe: _Probe, runtimes: list[mcp_runtime.Runtime]
) -> None:
    async with Client(mcp) as client:
        [rt] = runtimes
        start = _dispatch(client, tmp_path, "one", model="gw/flash")
        await probe.started()
        assert probe.on_loop == 0
        async with asyncio.timeout(5):
            listed = await client.call_tool("list", {})
        assert not listed.is_error and not start.done()
        assert rt.conversations.capacity()[0] == 0 and not rt.conversations.records
        assert not rt.conversations.restart_safe()  # An update must not swap the server now.
        probe.release.set()
        await _finish(rt, await start)
        # One answer serves one launch: neither asked again nor kept for the next turn.
        assert probe.calls == 1
        [request] = [record.request for record in rt.conversations.manager._records.values()]  # pyright: ignore[reportPrivateUsage]
        assert request.launch_probe is None


@pytest.mark.asyncio
async def test_cancelling_during_the_probe_starts_and_holds_nothing(
    tmp_path: Path, probe: _Probe, runtimes: list[mcp_runtime.Runtime]
) -> None:
    async with Client(mcp) as client:
        [rt] = runtimes
        start = _dispatch(client, tmp_path, "cancelled")
        await probe.started()
        start.cancel()
        with pytest.raises(asyncio.CancelledError):
            await start
        await asyncio.sleep(0)
        assert not rt.conversations.restart_safe()  # The thread and its dsh are still running.
        probe.release.set()
        async with asyncio.timeout(5):
            while not rt.conversations.restart_safe():
                await asyncio.sleep(0.01)
        # The only run slot and the only account slot are free for the next dispatch.
        await _finish(rt, await _dispatch(client, tmp_path, "next"))
        prompts = [
            task.prompt
            for record in rt.conversations.records.values()
            for task in record.state.tasks
        ]
        assert prompts == ["next"] and probe.on_loop == 0


@pytest.mark.asyncio
async def test_a_queued_message_can_be_withdrawn_while_its_launch_probes(
    tmp_path: Path, probe: _Probe, runtimes: list[mcp_runtime.Runtime]
) -> None:
    async with Client(mcp) as client:
        [rt] = runtimes
        collab = rt.conversations.collab
        probe.release.set()
        arguments = {
            "tasks": [{"role": "check", "provider": "deepseek", "prompt": "hold"}],
            "cwd": str(tmp_path),
            "manager_session_id": "boss",
        }
        started = await client.call_tool("start_agent", arguments)
        assert not started.is_error, started.content
        invocation_id = cast(dict[str, Any], started.structured_content)["invocation_id"]
        await collab.send_to_agent(
            invocation_id=invocation_id, mode="queue", manager_session_id="boss", message="later"
        )
        probe.release.clear()
        (tmp_path / "go").touch()
        await probe.started(2)
        withdrawn = await collab.send_to_agent(
            invocation_id=invocation_id, mode="cancel_queue", manager_session_id="boss"
        )
        assert [item["preview"] for item in cast(Any, withdrawn["voided"])] == ["later"]
        probe.release.set()
        await rt.conversations.wait_settled(invocation_id)
        async with asyncio.timeout(5):
            while not rt.conversations.restart_safe():
                await asyncio.sleep(0.01)
        prompts = [
            task.prompt
            for record in rt.conversations.records.values()
            for task in record.state.tasks
        ]
        assert prompts == ["hold"] and invocation_id not in collab.continuations


@pytest.mark.asyncio
async def test_two_dispatches_probing_at_once_still_share_one_slot(
    tmp_path: Path, probe: _Probe, runtimes: list[mcp_runtime.Runtime]
) -> None:
    async with Client(mcp) as client:
        [rt] = runtimes
        starts = [_dispatch(client, tmp_path, prompt) for prompt in ("a", "b")]
        await probe.started(2)
        probe.release.set()
        results = await asyncio.gather(*starts)
        [refused] = [result for result in results if result.is_error]
        [started] = [result for result in results if not result.is_error]
        assert "limits this server to 1 at once" in str(refused.content)
        await _finish(rt, started)
        assert len(rt.conversations.records) == 1


@pytest.mark.asyncio
async def test_an_unreadable_default_model_is_still_refused_without_a_trace(
    tmp_path: Path, probe: _Probe, runtimes: list[mcp_runtime.Runtime]
) -> None:
    probe.result = (None, {})
    probe.release.set()
    async with Client(mcp) as client:
        [rt] = runtimes
        refused = await _dispatch(client, tmp_path, "x", effort="high")
        assert refused.is_error
        assert "Unable to read deepseek's default model" in str(refused.content)
        assert not rt.conversations.records and rt.conversations.capacity()[0] == 0
        assert probe.on_loop == 0
        await _finish(rt, await _dispatch(client, tmp_path, "next"))


def test_every_task_start_probes_first() -> None:
    """start_task is synchronous, so a caller that skips the probe blocks the server."""
    starters: list[str] = []
    for path in Path(agentnave.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.AsyncFunctionDef):
                continue
            called = {
                call.func.attr: call.lineno
                for call in ast.walk(node)
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            }
            if "start_task" in called:
                starters.append(f"{path.name}:{node.name}")
                assert called.get("probe_launch", 10**9) < called["start_task"], starters[-1]
    assert len(starters) >= 5, starters


_SLOW_DSH = """
import json, pathlib, sys, time
if "--dump-config" in sys.argv:
    time.sleep(0.4)
    print(json.dumps({"plugins": [
        {"id": "agent-default-model", "config": {"provider": "gw", "model": "gw/flash"}}
    ]}), flush=True)
    sys.exit(0)
prompt = sys.stdin.read()
if "dispatch_child" in prompt and "<swarm_updates>" not in prompt:
    from agentnave.collab import worker_cli
    res = worker_cli.call_channel(
        {"action": "dispatch", "role": "probe", "seat": "worker-easy", "prompt": "child_work", "access": "read"},
        timeout=12,
    )
    assert res.get("status") == "queued_for_launch", res
    text = "dispatched"
elif "<swarm_updates>" in prompt:
    text = "sub_boss_done"
elif "child_work" in prompt:
    pathlib.Path("child_done").touch()
    text = "done"
else:
    text = "done"
for event in (
    {"type": "session", "sessionId": "dsh-slow-1"},
    {"type": "final", "text": text},
    {"type": "status", "phase": "turn_end", "reason": {"kind": "completed"}},
):
    print(json.dumps(event), flush=True)
"""


def _install_slow_dsh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str = _SLOW_DSH
) -> None:
    def installed(_adapter: AdapterHooks) -> bool:
        return True

    bin_dir = tmp_path / "slow-bin"
    bin_dir.mkdir(exist_ok=True)
    write_fake_cli(bin_dir, "dsh", script)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(deepseek, "_bundled_paths", lambda: ())
    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    monkeypatch.setattr(AdapterHooks, "is_installed", installed)


async def _measure_ticks_while(coro: Any) -> tuple[Any, int]:
    """Run coro while a 20 ms ticker counts event-loop turns; a 400 ms sync block stalls it."""
    ticks = 0
    stop = False

    async def ticker() -> None:
        nonlocal ticks
        while not stop:
            await asyncio.sleep(0.02)
            ticks += 1

    tick_task = asyncio.create_task(ticker())
    try:
        result = await coro
    finally:
        stop = True
        await tick_task
    return result, ticks


@pytest.mark.asyncio
async def test_meeting_with_slow_dsh_keeps_event_loop_responsive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtimes: list[mcp_runtime.Runtime]
) -> None:
    _install_slow_dsh(tmp_path, monkeypatch)
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(exist_ok=True)
    limits = {"version": 1, "max_running": 4, "account_concurrency": {"deepseek": 4}}
    (root / "settings.json").write_text(json.dumps(limits), encoding="utf-8")

    async with Client(mcp) as client:
        [rt] = runtimes
        args = {
            "title": "DeepSeek 会议",
            "cwd": str(tmp_path),
            "members": [
                {"id": "d1", "provider": "deepseek"},
                {"id": "d2", "provider": "deepseek"},
            ],
            "seats": ["d1", "d2"],
            "order": "serial",
            "prompt": "讨论方案",
        }
        started, open_ticks = await _measure_ticks_while(client.call_tool("run_round", args))
        assert not started.is_error, started.content
        round_id = cast(dict[str, Any], started.structured_content)["round"]["round_id"]
        # Opening and launching seat 1 must not stall the event loop during the 0.4s dsh probe.
        assert open_ticks >= 5, f"event loop stalled during run_round: ticks={open_ticks}"

        async def wait_round() -> None:
            round_ = rt.conversations.round(round_id)
            assert round_.task is not None
            await round_.task

        _, serial_ticks = await _measure_ticks_while(wait_round())
        # Seat 2's probe in serial _drive must also keep the event loop advancing.
        assert serial_ticks >= 5, f"event loop stalled during serial seat 2: ticks={serial_ticks}"
        round_ = rt.conversations.round(round_id)
        assert [run.status for run in round_.runs] == ["succeeded", "succeeded"]


@pytest.mark.asyncio
async def test_meeting_cancel_during_probe_holds_no_slots_or_leases(
    tmp_path: Path, probe: _Probe, runtimes: list[mcp_runtime.Runtime]
) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    limits = {"version": 1, "max_running": 1, "account_concurrency": {"deepseek": 1}}
    (root / "settings.json").write_text(json.dumps(limits), encoding="utf-8")

    async with Client(mcp) as client:
        [rt] = runtimes
        args = {
            "title": "取消探测测试",
            "cwd": str(tmp_path),
            "members": [
                {"id": "d1", "provider": "deepseek"},
                {"id": "d2", "provider": "deepseek"},
            ],
            "seats": ["d1"],
            "prompt": "开始",
        }
        task = asyncio.create_task(client.call_tool("run_round", args))
        await probe.started(1)
        assert probe.on_loop == 0
        assert not rt.conversations.restart_safe()
        assert not rt.conversations.run_slots
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)
        assert not rt.conversations.restart_safe()
        probe.release.set()
        async with asyncio.timeout(5):
            while rt.conversations._launch_probes:  # pyright: ignore[reportPrivateUsage]
                await asyncio.sleep(0.01)
        assert not rt.conversations._rounds  # pyright: ignore[reportPrivateUsage]
        assert rt.conversations.restart_safe()
        assert not rt.conversations.run_slots
        assert probe.on_loop == 0
        # The single account slot is still free for a normal dispatch.
        await _finish(rt, await _dispatch(client, tmp_path, "after-cancel"))


@pytest.mark.asyncio
async def test_swarm_continuation_with_slow_dsh_keeps_event_loop_responsive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtimes: list[mcp_runtime.Runtime]
) -> None:
    _install_slow_dsh(tmp_path, monkeypatch)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(exist_ok=True)
    limits = {"version": 1, "max_running": 4, "account_concurrency": {"deepseek": 4}}
    (root / "settings.json").write_text(json.dumps(limits), encoding="utf-8")
    write_group_seats(
        root / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "enabled_roles": ["worker"],
            "worker": {"easy": {"provider": "deepseek", "model": "gw/flash"}},
        },
    )

    async with Client(mcp) as client:
        [rt] = runtimes
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "role": "check",
                        "provider": "deepseek",
                        "prompt": "dispatch_child",
                        "access": "read",
                        "swarm_role": "sub_boss",
                    }
                ],
                "cwd": str(tmp_path),
                "manager_session_id": "boss",
            },
        )
        assert not started.is_error, started.content
        inv_id = cast(dict[str, Any], started.structured_content)["invocation_id"]
        async with asyncio.timeout(10):
            while not (tmp_path / "child_done").exists():
                await asyncio.sleep(0.01)
        result, ticks = await _measure_ticks_while(rt.conversations.manager.wait(inv_id, 20))
        assert result is not None and result.output == "sub_boss_done", result
        # Sub-boss continuation probes dsh off the event loop (0.4s sleep -> multiple 20ms ticks).
        assert ticks >= 5, f"event loop stalled during sub_boss continuation: ticks={ticks}"
        await rt.conversations.wait_settled(inv_id)


@pytest.mark.asyncio
async def test_swarm_continuation_cancel_during_probe_releases_immediately(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    probe: _Probe,
    runtimes: list[mcp_runtime.Runtime],
) -> None:
    bin_dir = tmp_path / "bin"
    write_fake_cli(bin_dir, "dsh", _SLOW_DSH)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    limits = {"version": 1, "max_running": 4, "account_concurrency": {"deepseek": 4}}
    (root / "settings.json").write_text(json.dumps(limits), encoding="utf-8")
    write_group_seats(
        root / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "enabled_roles": ["worker"],
            "worker": {"easy": {"provider": "deepseek", "model": "gw/flash"}},
        },
    )

    async with Client(mcp) as client:
        [rt] = runtimes
        probe.release.set()
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "role": "check",
                        "provider": "deepseek",
                        "prompt": "dispatch_child",
                        "access": "read",
                        "swarm_role": "sub_boss",
                    }
                ],
                "cwd": str(tmp_path),
                "manager_session_id": "boss",
            },
        )
        assert not started.is_error, started.content
        inv_id = cast(dict[str, Any], started.structured_content)["invocation_id"]
        # Wait until child has probed (call 2), then hold the sub_boss continuation probe (call 3).
        await probe.started(2)
        probe.release.clear()
        await probe.started(3)
        assert probe.on_loop == 0
        assert inv_id not in rt.conversations.run_slots
        assert not rt.conversations.restart_safe()
        async with asyncio.timeout(5):
            cancelled = await rt.conversations.manager.cancel(inv_id)
        assert cancelled.status.value == "cancelled"
        assert inv_id not in rt.conversations.run_slots
        await rt.conversations.wait_settled(inv_id)
        assert not rt.conversations.restart_safe()
        probe.release.set()
        async with asyncio.timeout(5):
            while not rt.conversations.restart_safe():
                await asyncio.sleep(0.01)
        assert probe.on_loop == 0


_HOLD_CHILD_DSH = """
import json, pathlib, sys, time
prompt = sys.stdin.read()
if "dispatch_hold" in prompt and "<swarm_updates>" not in prompt:
    from agentnave.collab import worker_cli
    res = worker_cli.call_channel(
        {"action": "dispatch", "role": "probe", "seat": "worker-easy", "prompt": "hold_child", "access": "read"},
        timeout=12,
    )
    assert res.get("status") == "queued_for_launch", res
    text = "dispatched"
elif "hold_child" in prompt and "<swarm_updates>" not in prompt:
    pathlib.Path("child_running").touch()
    while not pathlib.Path("release_child").exists():
        time.sleep(0.02)
    text = "child_finished"
elif "<swarm_updates>" in prompt:
    pathlib.Path("sub_boss_turns").write_text(
        (pathlib.Path("sub_boss_turns").read_text("utf-8") if pathlib.Path("sub_boss_turns").exists() else "")
        + prompt + "\\n===\\n",
        encoding="utf-8",
    )
    text = "sub_boss_done"
else:
    text = "done"
for event in (
    {"type": "session", "sessionId": "dsh-hold-1"},
    {"type": "final", "text": text},
    {"type": "status", "phase": "turn_end", "reason": {"kind": "completed"}},
):
    print(json.dumps(event), flush=True)
"""


@pytest.mark.asyncio
async def test_swarm_continuation_withdrawn_guidance_during_probe_does_not_wake(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    probe: _Probe,
    runtimes: list[mcp_runtime.Runtime],
) -> None:
    bin_dir = tmp_path / "bin"
    write_fake_cli(bin_dir, "dsh", _HOLD_CHILD_DSH)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    limits = {"version": 1, "max_running": 4, "account_concurrency": {"deepseek": 4}}
    (root / "settings.json").write_text(json.dumps(limits), encoding="utf-8")
    write_group_seats(
        root / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "enabled_roles": ["worker"],
            "worker": {"easy": {"provider": "deepseek", "model": "gw/flash"}},
        },
    )

    async with Client(mcp) as client:
        [rt] = runtimes
        probe.release.set()
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "role": "check",
                        "provider": "deepseek",
                        "prompt": "dispatch_hold",
                        "access": "read",
                        "swarm_role": "sub_boss",
                    }
                ],
                "cwd": str(tmp_path),
                "manager_session_id": "boss",
            },
        )
        assert not started.is_error, started.content
        inv_id = cast(dict[str, Any], started.structured_content)["invocation_id"]
        async with asyncio.timeout(10):
            while not (tmp_path / "child_running").exists():
                await asyncio.sleep(0.01)
            while not rt.conversations.collab.swarm.groups[inv_id].sleeping:
                await asyncio.sleep(0.01)

        # Hold the probe triggered by queued guidance, then withdraw the guidance mid-probe.
        probe.release.clear()
        await rt.conversations.collab.send_to_agent(
            invocation_id=inv_id,
            mode="steer",
            fallback="queue",
            manager_session_id="boss",
            message="temporary guidance",
        )
        await probe.started(3)
        withdrawn = await rt.conversations.collab.send_to_agent(
            invocation_id=inv_id, mode="cancel_queue", manager_session_id="boss"
        )
        assert len(cast(list[Any], withdrawn["voided"])) == 1
        probe.release.set()
        await asyncio.sleep(0.15)
        # Sub-boss must stay asleep with no empty wake turn.
        assert not (tmp_path / "sub_boss_turns").exists()
        assert inv_id not in rt.conversations.run_slots

        # Now let the child finish; sub-boss wakes once with the real child_result.
        (tmp_path / "release_child").touch()
        result = await rt.conversations.manager.wait(inv_id, 20)
        assert result is not None and result.output == "sub_boss_done", result
        turns = (tmp_path / "sub_boss_turns").read_text(encoding="utf-8")
        assert "child_finished" in turns and "temporary guidance" not in turns
        await rt.conversations.wait_settled(inv_id)
