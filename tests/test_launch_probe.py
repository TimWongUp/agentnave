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
    task = {"provider": "deepseek", "prompt": prompt, "provider_options": options}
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
            "tasks": [{"provider": "deepseek", "prompt": "hold"}],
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
