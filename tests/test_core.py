from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from agentnave import core, provider_health
from agentnave.adapters.base import ParsedProviderResult, PreparedCommand
from agentnave.adapters.claude import ClaudeAdapter
from agentnave.adapters.codex import CodexAdapter
from agentnave.adapters.grok import GrokAdapter
from agentnave.adapters.pi import PiAdapter
from agentnave.adapters.zcode import ZcodeAdapter
from agentnave.background_tasks import BackgroundTasksState
from agentnave.core import (
    _MAX_STDOUT_BYTES,  # pyright: ignore[reportPrivateUsage]
    _RETRY_STALL_QUIET_SECONDS,  # pyright: ignore[reportPrivateUsage]
    _RETRY_STALL_SECONDS,  # pyright: ignore[reportPrivateUsage]
    HANDED_OUT_INSTRUCTIONS,
    NO_QUESTIONS_INSTRUCTIONS,
    QUESTIONS_ALLOWED_INSTRUCTIONS,
    READ_ONLY_INSTRUCTIONS,
    SUBAGENT_INSTRUCTIONS,
    TASK_SEPARATOR,
    InvocationManager,
    _InvocationRecord,  # pyright: ignore[reportPrivateUsage]
    _read_limited,  # pyright: ignore[reportPrivateUsage]
    _retry_streak_start,  # pyright: ignore[reportPrivateUsage]
    _stall_guard,  # pyright: ignore[reportPrivateUsage]
)
from agentnave.dispatch_prompt import chinese_task
from agentnave.locks import lock_file, release_and_remove
from agentnave.models import (
    InvocationError,
    InvocationPhase,
    InvocationRequest,
    InvocationResult,
    InvocationStatus,
    ProviderActivity,
)
from agentnave.native_prompts import NativePrompt, PromptChannel, readable_input
from agentnave.processes import (
    ProviderCompletion,
    _wait_windows_supervisor_ready,  # pyright: ignore[reportPrivateUsage]
)
from agentnave.progress_stall import ProgressTracker, progress_stall_guard


def test_doing_since_changes_only_with_displayed_state(tmp_path: Path) -> None:
    record = _InvocationRecord(  # pyright: ignore[reportPrivateUsage]
        InvocationRequest("antigravity", "work", tmp_path)
    )  # pyright: ignore[reportPrivateUsage]
    record.last_activity = ProviderActivity("lifecycle", "thinking", "reasoning")
    record.update_doing(10)
    assert (record.doing, record.doing_since) == ("thinking", 10)
    record.last_activity = ProviderActivity("tool", "tool", "DONE", "read_file")
    record.update_doing(20)
    assert (record.doing, record.doing_since) == ("thinking", 10)
    record.last_activity = ProviderActivity("tool", "tool", "ACTIVE", "read_file")
    record.update_doing(30)
    assert (record.doing, record.doing_since) == ("tool:read_file", 30)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "host", "cleared"),
    [
        ("codebuddy", "workbuddy-desktop", True),
        ("codebuddy", "cli", False),
        ("claude", "workbuddy-desktop", False),
    ],
)
async def test_workbuddy_product_config_does_not_change_child_codebuddy_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, host: str, cleared: bool
) -> None:
    product_keys = (
        "ACC_PRODUCT_CONFIG",
        "ACC_PRODUCT_CONFIG_V2",
        "ACC_PRODUCT_CONFIG_V3",
        "ACC_PRODUCT_CONFIG_PATH",
    )
    inherited: dict[str, str] = dict.fromkeys(product_keys, "host-product-config")
    inherited.update(CODEBUDDY_HOST=host, CODEBUDDY_CONFIG_DIR=str(tmp_path))
    for key, value in inherited.items():
        monkeypatch.setenv(key, value)
    script = (
        "import json,os; "
        f"values={{key:os.environ.get(key) for key in {tuple(inherited)!r}}}; "
        "print(json.dumps({'type':'result','result':json.dumps(values),'session_id':'probe'}))"
    )
    manager = InvocationManager()
    request = InvocationRequest(provider, "Check inherited config", tmp_path)
    prepared = replace(manager.prepare(request), argv=(sys.executable, "-c", script))
    try:
        result = await manager.wait(manager.start(request, prepared=prepared), 10)
        assert result is not None and result.status is InvocationStatus.SUCCEEDED
        expected = {**inherited, **(dict.fromkeys(product_keys) if cleared else {})}
        assert json.loads(result.output) == expected
        assert {key: os.environ[key] for key in inherited} == inherited
    finally:
        await manager.shutdown()


_FAKE_CODEBUDDY = """
import json, os, sys
with open(os.environ["CB_ARGV"], "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
first = json.loads(sys.stdin.readline())
prompt = first["message"]["content"][0]["text"]
def out(event):
    print(json.dumps(event), flush=True)
out({"type": "system", "subtype": "init", "session_id": "cb-session"})
out({"type": "assistant", "session_id": "cb-session",
     "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}]}})
done = False
for line in sys.stdin:
    frame = json.loads(line)
    request = frame["request"]
    text = request["content_blocks"][0]["text"]
    rid = frame["request_id"]
    assert request == {"subtype": "steer", "content_blocks": [{"type": "text", "text": text}],
                       "client_user_message_id": rid}
    if text == "error":
        out({"type": "control_response",
             "response": {"subtype": "error", "request_id": rid, "error": "Session not found"}})
        continue
    if done or text in ("idle", "stale"):
        reason = "idle" if done else text
        out({"type": "control_response", "response": {"subtype": "success", "request_id": rid,
             "response": {"session_id": "cb-session", "steered": False, "reason": reason}}})
        continue
    out({"type": "control_response", "response": {"subtype": "success", "request_id": rid,
         "response": {"session_id": "cb-session", "steered": True}}})
    out({"type": "result", "subtype": "success", "is_error": False,
         "result": prompt + "->" + text, "session_id": "cb-session"})
    done = True
"""


@pytest.mark.asyncio
async def test_codebuddy_live_steer_acks_and_result_ends_the_kept_open_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fake_cli import write_fake_cli

    from agentnave.core import SteerRejectedError

    write_fake_cli(tmp_path, "codebuddy", _FAKE_CODEBUDDY)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    argv_log = tmp_path / "argv.jsonl"
    monkeypatch.setenv("CB_ARGV", str(argv_log))
    manager = InvocationManager()

    async def running_tool(invocation: str) -> None:
        async with asyncio.timeout(10):
            while (activity := manager.snapshot(invocation).last_activity) is None or (
                activity.kind != "tool"
            ):
                await asyncio.sleep(0.02)

    try:
        invocation = manager.start(InvocationRequest("codebuddy", "first", tmp_path))
        assert manager.supports_steer(invocation)
        await running_tool(invocation)
        for message, reason in (
            ("idle", "idle"),
            ("stale", "stale"),
            ("error", "Session not found"),
        ):
            with pytest.raises(SteerRejectedError, match=reason):
                await manager.steer(invocation, message)
        entry = await manager.steer(invocation, "switch")
        assert entry["delivery_status"] == "delivered_to_runtime"
        assert entry["provider_ref"] == "cb-session"
        # The CLI never exits on its own while stdin stays open; its result ends the run.
        result = await manager.wait(invocation, 10)
        assert result is not None and result.status is InvocationStatus.SUCCEEDED, result
        assert result.session_id == "cb-session"
        assert result.output.endswith("->switch")
        assert [audit["delivery_status"] for audit in manager.steer_audit(invocation)] == [
            "delivered_to_runtime"
        ]

        resumed = manager.start(InvocationRequest("codebuddy", "again", tmp_path, "cb-session"))
        await running_tool(resumed)
        entry = await manager.steer(resumed, "more")
        assert entry["delivery_status"] == "delivered_to_runtime"
        result = await manager.wait(resumed, 10)
        assert result is not None and result.status is InvocationStatus.SUCCEEDED, result
    finally:
        await manager.shutdown()
    first, second = (json.loads(line) for line in argv_log.read_text().splitlines())
    assert first[:5] == [
        "--print",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
    ]
    assert "--resume=cb-session" not in first and "--resume=cb-session" in second


@pytest.mark.asyncio
async def test_failed_codex_resume_does_not_reuse_old_turn_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    session = "01a14d5a-d23d-7263-b50d-ca6b5ac429dd"
    folder = tmp_path / "sessions" / "2026" / "01" / "01"
    folder.mkdir(parents=True)
    (folder / f"rollout-2026-01-01T00-00-00-{session}.jsonl").write_text(
        json.dumps(
            {
                "type": "turn_context",
                "timestamp": "2026-01-01T00:00:00Z",
                "payload": {"model": "old-model"},
            }
        )
        + "\n"
    )
    manager = InvocationManager()
    try:
        invocation = manager.start(
            InvocationRequest("codex", "resume", tmp_path, session),
            prepared=PreparedCommand((str(tmp_path / "missing-provider"),), tmp_path),
        )
        result = await manager.wait(invocation)
        assert result is not None and result.status is InvocationStatus.FAILED
        assert result.session_id == session
        assert result.reported_model is None
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_cancelled_run_keeps_the_session_named_at_launch(tmp_path: Path) -> None:
    manager = InvocationManager()
    try:
        invocation = manager.start(
            InvocationRequest("grok", "work", tmp_path),
            prepared=PreparedCommand(
                (sys.executable, "-c", "import time; time.sleep(30)"),
                tmp_path,
                session_id="named-at-launch",
            ),
        )
        result = await manager.cancel(invocation)
        assert result.status is InvocationStatus.CANCELLED
        assert result.session_id == "named-at-launch"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_spawn_stagger_and_cancel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = InvocationManager()
    manager.spawn_interval = (0.3, 0.3)
    original_spawn = core.spawn_process
    spawned: list[tuple[str, float]] = []
    first_started = asyncio.Event()

    async def tracked_spawn(*args: Any, **kwargs: Any) -> Any:
        spawned.append((args[0][-1], time.monotonic()))
        first_started.set()
        return await original_spawn(*args, **kwargs)

    monkeypatch.setattr(core, "spawn_process", tracked_spawn)

    def start(provider: str, label: str) -> str:
        request = InvocationRequest(provider, label, tmp_path)
        command = PreparedCommand((sys.executable, "-c", label), tmp_path)
        return manager.start(request, prepared=command)

    try:
        first = start("claude", "pass # first")
        await asyncio.wait_for(first_started.wait(), 2)
        # Queue behind the first spawn at once, so a slow runner cannot outlast the interval.
        cancelled = start("claude", "pass # cancelled")
        second = start("claude", "pass # second")
        other = start("codex", "pass # other")
        await asyncio.sleep(0.03)
        result = await asyncio.wait_for(manager.cancel(cancelled), 0.2)
        assert result.status is InvocationStatus.CANCELLED
        await asyncio.gather(*(manager.wait(item, 5) for item in (first, second, other)))
        times = dict(spawned)
        assert "pass # cancelled" not in times
        assert times["pass # second"] - times["pass # first"] >= 0.3
        assert times["pass # other"] < times["pass # second"]
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_self_gated_launch_skips_stagger_while_other_providers_keep_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = InvocationManager()
    manager.spawn_interval = (0.35, 0.35)
    original_spawn = core.spawn_process
    spawned: list[tuple[str, float]] = []

    async def tracked_spawn(*args: Any, **kwargs: Any) -> Any:
        spawned.append((args[0][-1], time.monotonic()))
        return await original_spawn(*args, **kwargs)

    monkeypatch.setattr(core, "spawn_process", tracked_spawn)

    def start(provider: str, label: str, *, self_gated: bool = False) -> str:
        gate_target = tmp_path / f"gate-{label.replace(' ', '_')}"
        command = PreparedCommand(
            (sys.executable, "-c", label),
            tmp_path,
            launch_gate_dir=(lambda _env, target=gate_target: target) if self_gated else None,
        )
        return manager.start(InvocationRequest(provider, label, tmp_path), prepared=command)

    try:
        # Self-gated launches (agy ACP) do not wait for spawn_interval.
        g1 = start("antigravity", "pass # gated1", self_gated=True)
        g2 = start("antigravity", "pass # gated2", self_gated=True)
        # Non-agy providers keep the exact legacy spawn_interval stagger.
        c1 = start("codex", "pass # codex1")
        c2 = start("codex", "pass # codex2")
        await asyncio.gather(*(manager.wait(item, 5) for item in (g1, g2, c1, c2)))
        times = dict(spawned)
        assert times["pass # gated2"] - times["pass # gated1"] < 0.25
        assert times["pass # codex2"] - times["pass # codex1"] >= 0.35
    finally:
        await manager.shutdown()


class FakeAdapter(ClaudeAdapter):
    name = "claude"

    def prepare(self, request: InvocationRequest) -> PreparedCommand:
        request = replace(
            request,
            prompt=request.prompt.split(TASK_SEPARATOR, 1)[0],
        )
        seconds = "30" if request.prompt == "sleep" else "0"
        if request.prompt == "child_holds_pipes":
            marker = request.cwd / "descendant-survived"
            code = (
                "import subprocess,sys; "
                "subprocess.Popen([sys.executable, '-c', "
                f"\"import pathlib,time; time.sleep(0.5); pathlib.Path({str(marker)!r}).write_text('survived')\"] )"
            )
        elif request.prompt in {"at_output_limit", "large_output"}:
            marker = request.cwd / "provider-survived"
            size = 1024 * 1024 + (request.prompt == "large_output")
            code = (
                "import pathlib,sys,time; "
                f"sys.stdout.buffer.write(b'x' * {size}); sys.stdout.flush(); "
                f"time.sleep(0.5); pathlib.Path({str(marker)!r}).write_text('survived')"
            )
        elif request.prompt == "kill_supervisor":
            if os.name == "nt":
                code = (
                    "import ctypes,os,time; "
                    "handle=ctypes.windll.kernel32.OpenProcess(1,False,os.getppid()); "
                    "ctypes.windll.kernel32.TerminateProcess(handle,1); time.sleep(0.1)"
                )
            else:
                code = (
                    "import os,signal,time; os.kill(os.getppid(), signal.SIGKILL); time.sleep(0.1)"
                )
        elif request.prompt in {"progress", "multiple_blockers", "late_blocker"}:
            delay = 1.0 if request.prompt == "late_blocker" else 0
            errors = ["authentication_failed"]
            if request.prompt == "multiple_blockers":
                errors += ["permission_denied", "authentication_failed"]
            wire = (
                "\n".join(
                    json.dumps({"type": "system", "subtype": "api_retry", "error": error})
                    for error in errors
                )
                + "\n"
            )
            written = request.cwd / "blocker-written"
            code = (
                f"import pathlib,sys,time; time.sleep({delay}); "
                f"sys.stdout.write({wire!r}); sys.stdout.flush(); "
                f"pathlib.Path({str(written)!r}).touch(); time.sleep(30)"
            )
        elif request.prompt == "retry_then_exit":
            wire = (
                json.dumps({"type": "system", "subtype": "api_retry", "error": "server_error"})
                + "\n"
            )
            code = (
                f"import sys; sys.stdout.write({wire!r}); "
                "sys.stdout.write('completed'); sys.stdout.flush()"
            )
        elif request.prompt == "streaming_message":
            events = [
                {"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": text}}}
                for text in ("x" * 600, "中文")
            ]
            wire = (
                "\n".join(json.dumps(event, ensure_ascii=False) for event in events) + "\n"
            ).encode()
            split = wire.index("中文".encode()) + 1
            code = (
                "import sys,time; "
                f"sys.stdout.buffer.write({wire[:split]!r}); sys.stdout.flush(); time.sleep(0.02); "
                f"sys.stdout.buffer.write({wire[split:]!r}); sys.stdout.flush(); time.sleep(30)"
            )
        elif request.prompt == "interleaved_tools":
            events = [
                {
                    "type": "assistant",
                    "message": {"content": [{"type": "tool_use", "id": tool_id, "name": name}]},
                }
                for tool_id, name in (("a", "Bash"), ("b", "Read"))
            ]
            events.append(
                {
                    "type": "user",
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "a"}]},
                }
            )
            wire = "\n".join(json.dumps(event) for event in events) + "\n"
            code = (
                f"import sys,time; sys.stdout.write({wire!r}); sys.stdout.flush(); time.sleep(30)"
            )
        else:
            code = f"import sys,time; time.sleep({seconds}); sys.stdout.write('completed')"
        return PreparedCommand((sys.executable, "-c", code), request.cwd)

    def parse(self, returncode: int, stdout: bytes, stderr: bytes) -> ParsedProviderResult:
        assert not stderr
        if returncode != 0:
            return ParsedProviderResult(
                InvocationStatus.FAILED,
                "",
                "provider-session",
                "provider stream ended before completion",
            )
        return ParsedProviderResult(InvocationStatus.SUCCEEDED, stdout.decode(), "provider-session")


@pytest.fixture
def fake_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    def adapter_for(_provider: str) -> FakeAdapter:
        return FakeAdapter()

    monkeypatch.setattr("agentnave.core.get_adapter", adapter_for)


@pytest.mark.asyncio
async def test_active_native_session_cannot_be_resumed_twice(
    tmp_path: Path, fake_adapter: None
) -> None:
    manager = InvocationManager()
    manager.session_locks = tmp_path / "native-session-locks"
    request = InvocationRequest("claude", "sleep", tmp_path, "existing-session")
    first = manager.start(request)
    try:
        with pytest.raises(ValueError, match="active invocation"):
            manager.start(request)
        # A different provider's identical session identifier is independent.
        other = manager.start(InvocationRequest("grok", "complete", tmp_path, request.session_id))
        assert await manager.wait(other) is not None
        await manager.cancel(first)
        assert not list(manager.session_locks.glob("*.lock"))
        resumed = manager.start(
            InvocationRequest("claude", "complete", tmp_path, request.session_id)
        )
        assert await manager.wait(resumed) is not None
        assert not list(manager.session_locks.glob("*.lock"))
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_unexpected_execution_error_is_a_readable_terminal_result(
    tmp_path: Path, fake_adapter: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_parse(
        _self: FakeAdapter, _returncode: int, _stdout: bytes, _stderr: bytes
    ) -> ParsedProviderResult:
        raise RuntimeError("PRIVATE INTERNAL DETAIL")

    monkeypatch.setattr(FakeAdapter, "parse", broken_parse)
    manager = InvocationManager()
    invocation_id = manager.start(InvocationRequest("claude", "complete", tmp_path, "existing"))
    try:
        result = await manager.wait_for_update(invocation_id, 3)
        assert isinstance(result, InvocationResult)
        assert result.status is InvocationStatus.FAILED
        assert result.error is not None and result.error.code == "internal_error"
        assert result.session_id == "existing"
        assert "PRIVATE INTERNAL DETAIL" not in str(result)
        assert await manager.wait(invocation_id) == result
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_finished_invocations_expire_without_expiring_active_work(
    tmp_path: Path, fake_adapter: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agentnave.core._FINISHED_RETENTION_SECONDS", 0.1)
    manager = InvocationManager()
    active = manager.start(InvocationRequest("claude", "sleep", tmp_path))
    finished = manager.start(InvocationRequest("claude", "complete", tmp_path))
    try:
        result = await manager.wait(finished)
        assert result is not None and result.output == "completed"
        assert await manager.wait_for_update(finished, 0) == result
        # Expiry runs even when there are no new requests, and reading did not remove it.
        await asyncio.sleep(0.2)
        with pytest.raises(KeyError, match="unknown invocation_id"):
            await manager.wait(finished)
        assert await manager.wait(active, 0) is None
        cancelled = await manager.cancel(active)
        assert cancelled.status is InvocationStatus.CANCELLED
        await asyncio.sleep(0.2)
        with pytest.raises(KeyError, match="unknown invocation_id"):
            await manager.cancel(active)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_wait_preserves_distinct_blockers_in_one_stdout_burst(
    tmp_path: Path, fake_adapter: None
) -> None:
    manager = InvocationManager()
    invocation_id = manager.start(InvocationRequest("claude", "multiple_blockers", tmp_path))
    try:
        async with asyncio.timeout(3):
            first = await manager.wait_for_update(invocation_id, 600)
            second = await manager.wait_for_update(invocation_id, 600)
        assert isinstance(first, InvocationError)
        assert isinstance(second, InvocationError)
        assert [first.code, second.code] == ["authentication_failed", "permission_denied"]
        assert await manager.wait_for_update(invocation_id, 0.02) is None
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_wait_any_returns_ready_subset_without_consuming_other_blockers(
    tmp_path: Path, fake_adapter: None
) -> None:
    manager = InvocationManager()
    fast = manager.start(InvocationRequest("claude", "progress", tmp_path))
    burst = manager.start(InvocationRequest("claude", "multiple_blockers", tmp_path))
    late = manager.start(InvocationRequest("claude", "late_blocker", tmp_path))
    done = manager.start(InvocationRequest("claude", "complete", tmp_path))
    watched = [fast, burst, late]
    try:
        async with asyncio.timeout(5):
            while any(manager.snapshot(item).last_event_age_ms is None for item in (fast, burst)):
                await asyncio.sleep(0.01)
            first = await manager.wait_for_any(watched, 600)
            second = await manager.wait_for_any(watched, 600)
            third = await manager.wait_for_any(watched, 600)
            finished = await manager.wait(done)
            terminal = await manager.wait_for_any([late, done], 600)
        codes = [
            {key: cast(InvocationError, value).code for key, value in updates.items()}
            for updates in (first, second, third)
        ]
        # Every ready invocation is returned together, but each gives up only one blocker.
        assert codes[0] == {fast: "authentication_failed", burst: "authentication_failed"}
        assert codes[1] == {burst: "permission_denied"}
        # Earlier returns did not swallow the later blocker of the slower invocation.
        assert codes[2] == {late: "authentication_failed"}
        assert await manager.wait_for_any(watched, 0.05) == {}
        assert terminal == {done: finished}
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_wait_any_leaves_blocker_unread_when_it_lands_after_the_window(
    tmp_path: Path, fake_adapter: None
) -> None:
    manager = InvocationManager()
    late = manager.start(InvocationRequest("claude", "late_blocker", tmp_path))
    try:
        async with asyncio.timeout(5):
            while manager.snapshot(late).phase is not InvocationPhase.RUNNING:
                await asyncio.sleep(0.01)
            waiting = asyncio.create_task(manager.wait_for_any([late], 0.05))
            await asyncio.sleep(0)
            # Stall the loop until both the window and the blocker are due.
            started = time.monotonic()
            while not (tmp_path / "blocker-written").exists() or time.monotonic() - started < 0.1:
                assert time.monotonic() - started < 5
                time.sleep(0.01)
            assert await waiting == {}
            later = await manager.wait_for_any([late], 600)
        assert cast(InvocationError, later[late]).code == "authentication_failed"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_blocker_wakes_long_wait_once_and_cancellation_still_works(
    tmp_path: Path, fake_adapter: None
) -> None:
    manager = InvocationManager()
    invocation_id = manager.start(InvocationRequest("claude", "progress", tmp_path))
    try:
        async with asyncio.timeout(3):
            notice = await manager.wait_for_update(invocation_id, 600)
        assert isinstance(notice, InvocationError)
        assert notice.code == "authentication_failed"
        # No duplicate notice, and neither wait cancels the CLI.
        assert await manager.wait_for_update(invocation_id, 0.02) is None
        assert manager.snapshot(invocation_id).phase.value == "running"
        result = await manager.cancel(invocation_id)
        assert result.status is InvocationStatus.CANCELLED
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_wait_update_timeout_keeps_streaming_public_tail(
    tmp_path: Path, fake_adapter: None
) -> None:
    manager = InvocationManager()
    invocation_id = manager.start(InvocationRequest("claude", "streaming_message", tmp_path))
    try:
        deadline = time.monotonic() + 10
        while True:
            assert await manager.wait_for_update(invocation_id, 0.05) is None
            output, age = manager.recent_output(invocation_id)
            if output.endswith("中文") or time.monotonic() > deadline:
                break
        assert output == "x" * 600 + "中文"
        assert age is not None
        waiting = asyncio.create_task(manager.wait_for_update(invocation_id, 600))
        await asyncio.sleep(0)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert await manager.wait_for_update(invocation_id, 0.01) is None
        # Cancelled before a final answer, the reply seen so far is kept in the result.
        cancelled = await manager.cancel(invocation_id)
        assert cancelled.status is InvocationStatus.CANCELLED
        assert cancelled.output == "x" * 600 + "中文"
    finally:
        await manager.shutdown()


@pytest.mark.skipif(os.name != "posix", reason="POSIX supervisor")
def test_supervisor_ends_provider_group_when_server_dies(tmp_path: Path) -> None:
    import subprocess

    import agentnave.supervisor

    marker = tmp_path / "provider.pid"
    provider = f"import os,time; open({str(marker)!r},'w').write(str(os.getpid())); time.sleep(60)"
    server = (
        "import os,subprocess,sys,time\n"
        "read, write = os.pipe()\n"
        f"subprocess.Popen([sys.executable, '-I', {agentnave.supervisor.__file__!r}, str(write),"
        f" sys.executable, '-c', {provider!r}], pass_fds=(write,), start_new_session=True)\n"
        "time.sleep(60)\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", server])
    try:
        deadline = time.monotonic() + 10
        while not marker.exists() or not marker.read_text():
            assert time.monotonic() < deadline, "provider did not start"
            time.sleep(0.05)
        pid = int(marker.read_text())
        parent.kill()  # SIGKILL: the server dies without any cleanup
        parent.wait()
        deadline = time.monotonic() + 8
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            assert time.monotonic() < deadline, "provider outlived its dead server"
            time.sleep(0.1)
    finally:
        if parent.poll() is None:
            parent.kill()


@pytest.mark.asyncio
async def test_provider_cwd_cannot_shadow_supervisor_module(
    tmp_path: Path, fake_adapter: None
) -> None:
    shadow_package = tmp_path / "agentnave"
    shadow_package.mkdir()
    (shadow_package / "__init__.py").write_text("")
    marker = tmp_path / "shadow-supervisor-ran"
    (shadow_package / "supervisor.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('hijacked')\n"
    )
    manager = InvocationManager()
    invocation_id = manager.start(InvocationRequest("claude", "work", tmp_path))

    result = await manager.wait(invocation_id)

    assert result is not None
    assert result.status is InvocationStatus.SUCCEEDED
    assert not marker.exists()
    await manager.shutdown()


@pytest.mark.asyncio
async def test_provider_completion_does_not_depend_on_default_thread_pool(
    tmp_path: Path, fake_adapter: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unavailable_to_thread(*_args: object, **_kwargs: object) -> object:
        await asyncio.Future()

    monkeypatch.setattr(asyncio, "to_thread", unavailable_to_thread)
    manager = InvocationManager()
    invocation_id = manager.start(InvocationRequest("claude", "work", tmp_path))

    result = await asyncio.wait_for(manager.wait(invocation_id), 2)

    assert result is not None
    assert result.status is InvocationStatus.SUCCEEDED
    assert result.output == "completed"
    await manager.shutdown()


@pytest.mark.asyncio
async def test_windows_supervisor_is_not_exposed_before_job_is_ready(tmp_path: Path) -> None:
    class PendingProcess:
        returncode: int | None = None

    ready_path = tmp_path / "job-ready"
    process = cast(asyncio.subprocess.Process, PendingProcess())
    waiting = asyncio.create_task(_wait_windows_supervisor_ready(process, ready_path))

    await asyncio.sleep(0.02)
    assert not waiting.done()

    ready_path.touch()
    await asyncio.wait_for(waiting, 1)


@pytest.mark.asyncio
async def test_wait_timeout_does_not_cancel_invocation(tmp_path: Path, fake_adapter: None) -> None:
    manager = InvocationManager()
    invocation_id = manager.start(InvocationRequest("claude", "sleep", tmp_path))

    assert await manager.wait(invocation_id, 0.01) is None
    # Cancel a started process: one cancelled before spawning never reports a session.
    while manager.snapshot(invocation_id).phase is not InvocationPhase.RUNNING:
        await asyncio.sleep(0.01)
    result = await manager.cancel(invocation_id)

    assert result.status is InvocationStatus.CANCELLED
    assert result.output == ""
    assert result.session_id == "provider-session"
    await manager.shutdown()


@pytest.mark.asyncio
async def test_running_snapshot_reports_phase_elapsed_and_event_activity(
    tmp_path: Path, fake_adapter: None
) -> None:
    manager = InvocationManager()
    invocation_id = manager.start(InvocationRequest("claude", "progress", tmp_path))
    try:
        snapshot = manager.snapshot(invocation_id)
        async with asyncio.timeout(3):
            while snapshot.last_event_age_ms is None:
                await asyncio.sleep(0.01)
                snapshot = manager.snapshot(invocation_id)

        assert snapshot.phase.value == "running"
        assert snapshot.elapsed_ms >= 0
        assert snapshot.last_event_age_ms is not None
        assert snapshot.last_activity is not None
        assert snapshot.last_activity.kind == "retry"
        assert snapshot.last_activity.message == "authentication_failed"
        assert snapshot.last_activity_age_ms is not None
        assert manager.progress(invocation_id)[0] == "retrying"
    finally:
        await manager.cancel(invocation_id)
        await manager.shutdown()


@pytest.mark.asyncio
async def test_snapshot_joins_split_unicode_deltas(tmp_path: Path, fake_adapter: None) -> None:
    manager = InvocationManager()
    invocation_id = manager.start(InvocationRequest("claude", "streaming_message", tmp_path))
    try:
        snapshot = manager.snapshot(invocation_id)
        for _ in range(50):
            await manager.wait(invocation_id, 0.02)
            snapshot = manager.snapshot(invocation_id)
            if snapshot.last_activity and (snapshot.last_activity.message or "").endswith("中文"):
                break
        assert snapshot.last_activity is not None
        assert snapshot.last_activity.message == "x" * 510 + "中文"
        doing, output_at = manager.progress(invocation_id)
        assert doing == "writing" and output_at is not None
        assert output_at == manager.progress(invocation_id)[1]  # stable between reads
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_snapshot_retains_tool_name_across_interleaved_calls(
    tmp_path: Path, fake_adapter: None
) -> None:
    manager = InvocationManager()
    invocation_id = manager.start(InvocationRequest("claude", "interleaved_tools", tmp_path))
    try:
        snapshot = manager.snapshot(invocation_id)
        for _ in range(50):
            await manager.wait(invocation_id, 0.02)
            snapshot = manager.snapshot(invocation_id)
            if snapshot.last_activity and snapshot.last_activity.state == "completed":
                break
        assert snapshot.last_activity is not None
        assert snapshot.last_activity.tool_call_id == "a"
        assert snapshot.last_activity.tool_name == "Bash"
        assert snapshot.last_activity.state == "completed"
        # An ended call returns its result to the model, which works on it next.
        assert manager.progress(invocation_id)[0] == "thinking"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_completion_cleans_group_when_provider_leaves_descendant(
    tmp_path: Path, fake_adapter: None
) -> None:
    manager = InvocationManager()
    invocation_id = manager.start(InvocationRequest("claude", "child_holds_pipes", tmp_path))

    result = await asyncio.wait_for(manager.wait(invocation_id), 3)

    assert result is not None
    assert result.status is InvocationStatus.SUCCEEDED
    await asyncio.sleep(0.6)
    assert not (tmp_path / "descendant-survived").exists()
    await manager.shutdown()


@pytest.mark.asyncio
async def test_grok_image_tool_output_does_not_terminate_invocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class ImageGrokAdapter(GrokAdapter):
        def prepare(self, request: InvocationRequest) -> PreparedCommand:
            prepared = super().prepare(request)
            code = (
                "import json,time; "
                "print(json.dumps({'type':'text','data':'检查中'})); "
                "event={'type':'tool_call_update','toolCallId':'image',"
                "'toolName':'read_file','status':'completed','content':[{'type':'content','content':"
                "{'type':'image','data':'x'*(1024*1024),'mimeType':'image/png'}}]}; "
                "[print(json.dumps(event),flush=True) for _ in range(10)]; "
                "time.sleep(0.1); "
                "print(json.dumps({'type':'text','data':'图片已核对'})); "
                "print(json.dumps({'type':'end','stopReason':'end_turn',"
                "'sessionId':'image-session'}))"
            )
            return replace(prepared, argv=(sys.executable, "-c", code))

    def adapter_for(_provider: str) -> ImageGrokAdapter:
        return ImageGrokAdapter()

    monkeypatch.setattr("agentnave.core.get_adapter", adapter_for)
    manager = InvocationManager()
    invocation_id = manager.start(InvocationRequest("grok", "inspect images", tmp_path))
    try:
        result = await asyncio.wait_for(manager.wait(invocation_id), 5)
        assert result is not None
        assert result.status is InvocationStatus.SUCCEEDED
        assert result.output == "图片已核对"
        assert result.session_id == "image-session"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_claude_long_tool_stream_does_not_terminate_invocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class LongClaudeAdapter(ClaudeAdapter):
        def prepare(self, request: InvocationRequest) -> PreparedCommand:
            prepared = super().prepare(request)
            code = (
                "import json; "
                "s='long-session'; "
                "print(json.dumps({'type':'system','subtype':'init','session_id':s})); "
                "result={'type':'user','session_id':s,'message':{'content':[{'type':'tool_result',"
                "'tool_use_id':'read','content':'x'*(1024*1024)}]}}; "
                "[print(json.dumps(result)) for _ in range(10)]; "
                "delta={'type':'stream_event','session_id':s,'event':{'type':'content_block_delta',"
                "'delta':{'type':'text_delta','text':'y'}}}; "
                "[print(json.dumps(delta)) for _ in range(20000)]; "
                "print(json.dumps({'type':'result','subtype':'success','result':'读完了',"
                "'session_id':s}))"
            )
            return replace(prepared, argv=(sys.executable, "-c", code))

    def adapter_for(_provider: str) -> LongClaudeAdapter:
        return LongClaudeAdapter()

    monkeypatch.setattr("agentnave.core.get_adapter", adapter_for)
    manager = InvocationManager()
    invocation_id = manager.start(InvocationRequest("claude", "read files", tmp_path))
    try:
        result = await asyncio.wait_for(manager.wait(invocation_id), 10)
        assert result is not None
        assert result.status is InvocationStatus.SUCCEEDED
        assert result.output == "读完了"
        assert result.session_id == "long-session"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt, exceeds", [("at_output_limit", False), ("large_output", True)])
async def test_output_limit_terminates_provider_without_unbounded_capture(
    tmp_path: Path, fake_adapter: None, prompt: str, exceeds: bool
) -> None:
    manager = InvocationManager()
    invocation_id = manager.start(InvocationRequest("claude", prompt, tmp_path))

    result = await asyncio.wait_for(manager.wait(invocation_id), 3)

    assert result is not None
    assert result.capture_incomplete is True
    if exceeds:
        assert result.status is InvocationStatus.FAILED
        assert result.error is not None
        assert result.error.code == "output_limit_exceeded"
        assert result.error.details is not None
        assert "stdout" in result.error.details
        assert result.output == ""
    else:
        assert result.status is InvocationStatus.SUCCEEDED
        assert result.error is None
        assert result.output == "x" * (1024 * 1024)
    await asyncio.sleep(0.6)
    assert (tmp_path / "provider-survived").exists() is not exceeds
    await manager.shutdown()


@pytest.mark.asyncio
async def test_output_limit_found_while_draining_after_exit_still_fails(
    tmp_path: Path, fake_adapter: None, monkeypatch: pytest.MonkeyPatch
) -> None:

    original = core._read_limited  # pyright: ignore[reportPrivateUsage]

    async def exceeded_without_signal(*args: Any, **kwargs: Any) -> Any:
        captured = await original(*args, **kwargs)
        return replace(captured, exceeded=True)

    monkeypatch.setattr(core, "_read_limited", exceeded_without_signal)
    manager = InvocationManager()
    result = await manager.wait(manager.start(InvocationRequest("claude", "work", tmp_path)))

    assert result is not None and result.error is not None
    assert result.status is InvocationStatus.FAILED
    assert result.error.code == "output_limit_exceeded"
    assert result.error.details is not None
    assert "stdout" in result.error.details and "stderr" in result.error.details
    await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", ["stdout", "stderr", "stdout_event"])
async def test_output_limit_diagnostics_preserve_session_and_redact_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stream: str
) -> None:
    monkeypatch.setattr("agentnave.core._MAX_STDOUT_BYTES", 1024)
    monkeypatch.setattr("agentnave.core._MAX_STDERR_BYTES", 512)
    monkeypatch.setattr("agentnave.core._MAX_EVENT_BYTES", 2048)
    monkeypatch.setenv("TEST_API_KEY", "environment-credential-value")
    events = [
        {"type": "thread.started", "thread_id": "diagnostic-session"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "已有回复"}},
    ]
    wire = b"".join(json.dumps(event).encode() + b"\n" for event in events)
    if stream == "stderr":
        payload = (
            b"token="
            + b"cut-credential" * 400
            + b"\n"
            + b"warning: retry\n" * 80
            + b"Authorization: Bearer unlabelled-bearer-value\n"
            + b'{"api_key":"json-credential-value"}\n'
            + b"connection environment-credential-value failed\n"
            + b"diagnostic-tail-marker\n"
        )
    else:
        size = 3000 if stream == "stdout_event" else 1100
        payload = (
            json.dumps(
                {"type": "item.completed", "item": {"type": "agent_message", "text": "x" * size}}
            ).encode()
            + b"\ndiagnostic-tail-marker\n"
        )

    class NoisyCodexAdapter(CodexAdapter):
        def prepare(self, request: InvocationRequest) -> PreparedCommand:
            code = (
                f"import sys,time; sys.stdout.buffer.write({wire!r}); sys.stdout.flush(); "
                f"sys.{'stderr' if stream == 'stderr' else 'stdout'}.buffer.write({payload!r}); "
                "sys.stdout.flush(); sys.stderr.flush(); time.sleep(30)"
            )
            return replace(super().prepare(request), argv=(sys.executable, "-c", code))

    def adapter_for(_provider: str) -> NoisyCodexAdapter:
        return NoisyCodexAdapter()

    monkeypatch.setattr("agentnave.core.get_adapter", adapter_for)
    if stream == "stderr":
        original = core._read_limited  # pyright: ignore[reportPrivateUsage]

        async def reader_holds_pipe(*args: Any, **kwargs: Any) -> Any:
            captured = await original(*args, **kwargs)
            if kwargs.get("diagnostics") is not None and captured.exceeded:
                await asyncio.Event().wait()
            return captured

        monkeypatch.setattr(core, "_read_limited", reader_holds_pipe)
        monkeypatch.setattr(core, "_PIPE_DRAIN_SECONDS", 0.01)
    manager = InvocationManager()
    try:
        result = await asyncio.wait_for(
            manager.wait(manager.start(InvocationRequest("codex", "work", tmp_path))), 5
        )
        assert result is not None and result.error is not None
        assert result.error.code == "output_limit_exceeded"
        assert result.session_id == "diagnostic-session"
        assert result.output == "已有回复"
        details = result.error.details
        assert details is not None and len(details) <= 16_384
        assert ("stderr" if stream == "stderr" else "stdout") in details
        assert ("event_limit" if stream == "stdout_event" else "capture_limit") in details
        assert "diagnostic-tail-marker" in details
        for secret in (
            "unlabelled-bearer-value",
            "json-credential-value",
            "environment-credential-value",
            "cut-credential",
        ):
            assert secret not in details
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="POSIX supervisor lifecycle assertion")
async def test_supervisor_still_owns_process_group_when_cleanup_starts(
    tmp_path: Path, fake_adapter: None, monkeypatch: pytest.MonkeyPatch
) -> None:

    observed_returncodes: list[int | None] = []
    original = core.terminate_process_tree

    async def observe_cleanup(
        process: asyncio.subprocess.Process,
        grace_seconds: float = 2.0,
        *,
        completion: asyncio.Future[ProviderCompletion] | None = None,
    ) -> None:
        observed_returncodes.append(process.returncode)
        await original(process, grace_seconds, completion=completion)

    monkeypatch.setattr(core, "terminate_process_tree", observe_cleanup)
    manager = InvocationManager()
    invocation_id = manager.start(InvocationRequest("claude", "work", tmp_path))

    result = await manager.wait(invocation_id)

    assert result is not None
    assert result.status is InvocationStatus.SUCCEEDED
    assert observed_returncodes == [None]
    await manager.shutdown()


@pytest.mark.asyncio
async def test_supervisor_loss_is_reported_as_infrastructure_failure(
    tmp_path: Path, fake_adapter: None
) -> None:
    manager = InvocationManager()
    prompt = "sleep" if os.name == "nt" else "kill_supervisor"
    invocation_id = manager.start(InvocationRequest("claude", prompt, tmp_path))
    if os.name == "nt":
        async with asyncio.timeout(3):
            record = manager._records[invocation_id]  # pyright: ignore[reportPrivateUsage]
            while record.process is None:
                await asyncio.sleep(0.01)
            record.process.terminate()

    result = await asyncio.wait_for(manager.wait(invocation_id), 3)

    assert result is not None
    assert result.status is InvocationStatus.FAILED
    assert result.error is not None
    assert result.error.code == "supervision_lost"
    await manager.shutdown()


@pytest.mark.asyncio
async def test_shutdown_cancels_every_active_invocation(tmp_path: Path, fake_adapter: None) -> None:
    manager = InvocationManager()
    invocation_ids = [
        manager.start(InvocationRequest("claude", "sleep", tmp_path)) for _ in range(2)
    ]
    await asyncio.sleep(0.01)

    await manager.shutdown()

    results = [await manager.wait(item) for item in invocation_ids]
    assert all(result is not None for result in results)
    assert all(result.status is InvocationStatus.CANCELLED for result in results if result)


@pytest.mark.asyncio
async def test_activity_observer_stops_at_capture_limit() -> None:
    stream = asyncio.StreamReader()
    stream.feed_data(b"{}\n{}\n")
    stream.feed_eof()
    exceeded = asyncio.Event()
    observed: list[bytes] = []
    captured = await _read_limited(stream, 3, exceeded, observed.append)
    assert captured.data == b"{}\n"
    assert captured.exceeded and exceeded.is_set()
    assert observed == [b"{}"]


@pytest.mark.asyncio
@pytest.mark.parametrize("oversized_line", [False, True])
async def test_grok_filtered_capture_still_bounds_memory(
    tmp_path: Path, oversized_line: bool
) -> None:
    prepared = GrokAdapter().prepare(InvocationRequest("grok", "work", tmp_path))
    try:
        stream = asyncio.StreamReader()
        line = json.dumps({"type": "text", "data": "x" * 50}).encode()
        stream.feed_data(b"x" * 129 if oversized_line else line + b"\n" + line)
        stream.feed_eof()
        exceeded = asyncio.Event()
        captured = await _read_limited(stream, 128, exceeded, capture_line=prepared.capture_line)
        assert exceeded.is_set() and captured.exceeded
        assert len(captured.data) <= 128
    finally:
        for path in prepared.cleanup_paths:
            path.unlink()


@pytest.mark.asyncio
@pytest.mark.parametrize("final_oversized", [False, True])
async def test_pi_filtered_capture_skips_only_non_result_oversized_lines(
    tmp_path: Path, final_oversized: bool
) -> None:
    prepared = PiAdapter().prepare(InvocationRequest("pi", "work", tmp_path))
    assert prepared.capture_line is not None
    big = "x" * 70_000
    final: dict[str, object] = {
        "role": "assistant",
        "content": [{"type": "text", "text": big}],
        "stopReason": "error",
    }
    events: list[dict[str, object]] = [
        {
            "type": "message_end",
            "message": {"role": "assistant", "content": [], "stopReason": "stop"},
        },
        *([{"type": "message_end", "message": final}] if final_oversized else []),
        {"type": "agent_end", "messages": [big * 3]},
        {"type": "agent_settled", "aborted": False},
    ]
    stream = asyncio.StreamReader()
    stream.feed_data(
        b"".join(json.dumps(event, separators=(",", ":")).encode() + b"\n" for event in events)
    )
    stream.feed_eof()
    exceeded = asyncio.Event()
    captured = await _read_limited(
        stream,
        1024,
        exceeded,
        capture_line=prepared.capture_line,
        skip_oversized_line=prepared.skip_oversized_line,
    )
    assert exceeded.is_set() is final_oversized
    if not final_oversized:
        assert PiAdapter().parse(0, captured.data, b"").status is InvocationStatus.SUCCEEDED


@pytest.mark.asyncio
@pytest.mark.parametrize("reply_oversized", [False, True])
async def test_codex_filtered_capture_drops_tool_output_but_not_replies(
    tmp_path: Path, reply_oversized: bool
) -> None:
    prepared = CodexAdapter().prepare(InvocationRequest("codex", "review", tmp_path))
    event_limit = 256 * 1024

    def command(output: str) -> dict[str, object]:
        item = {"id": "item_1", "type": "command_execution", "aggregated_output": output}
        return {"type": "item.completed", "item": item}

    answer = "x" * (event_limit + 1) if reply_oversized else "审查完成" * 1000
    events: list[dict[str, object]] = [
        {"type": "thread.started", "thread_id": "codex-session"},
        *(command("d" * 200_000) for _ in range(8)),
        command("d" * (event_limit + 1)),
        {
            "type": "item.completed",
            "item": {"id": "item_2", "type": "agent_message", "text": answer},
        },
        {"type": "turn.completed", "usage": {"input_tokens": 9, "output_tokens": 2}},
    ]
    stream = asyncio.StreamReader()
    lines = [
        json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode() for event in events
    ]
    # The skipped tool event may use spaces between keys and values.
    lines[9] = json.dumps(events[9]).encode()
    stream.feed_data(b"".join(line + b"\n" for line in lines))
    stream.feed_eof()
    exceeded = asyncio.Event()
    observed: list[bytes] = []
    captured = await _read_limited(
        stream,
        _MAX_STDOUT_BYTES,
        exceeded,
        observed.append,
        prepared.capture_line,
        prepared.skip_oversized_line,
        event_limit=event_limit,
    )

    assert exceeded.is_set() is reply_oversized
    if not reply_oversized:
        assert len(observed) == len(events) - 1
        result = CodexAdapter().parse(0, captured.data, b"")
        assert result.status is InvocationStatus.SUCCEEDED
        assert (result.output, result.session_id) == (answer, "codex-session")
        # Retained replies are never larger than the provider's own line (no ASCII escaping).
        assert prepared.capture_line is not None
        assert len(prepared.capture_line(lines[10])) <= len(lines[10]) + 1
    # A terminal event is never skipped, even when a nested field names a tool type.
    assert prepared.skip_oversized_line is not None
    assert not prepared.skip_oversized_line(
        b'{"error":{"type":"command_execution","message":"'
        + b"x" * 300
        + b'"},"type":"turn.failed"}'
    )


@pytest.mark.asyncio
async def test_zcode_protocol_model_resume_and_provider_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise the real bridge over a fake app-server, including native bidirectional RPC."""
    script = tmp_path / ("zcode.py" if os.name == "nt" else "zcode")
    script.write_text(
        f"#!{sys.executable}\n"
        + r"""
import json, sys
session = None
resume = False
selected = False
thought = False
for line in sys.stdin:
    m = json.loads(line)
    method, p = m.get('method'), m.get('params', {})
    if method is None:
        assert m['error']['code'] == -32601
        continue
    result = {}
    if method in ('session/create', 'session/resume'):
        session = p['sessionId']
        resume = method.endswith('resume')
        print(json.dumps({'id':'prefs','method':'session/requestRuntimePreferences','params':{}}), flush=True)
        if resume:
            # A log line and the previous prompt's late end must not finish this one.
            print('zcode: resuming session', flush=True)
            print(json.dumps({'method':'state.updated','params':{'sessionId':session,'reason':'prompt_completed'}}),flush=True)
        result = {'settings':{'model':{'available':[{'ref':{'providerId':'route','modelId':'model'}}]}}}
    elif method == 'session/setModel':
        assert p['model'] == {'providerId':'route','modelId':'model','options':{'reasoningLevel':'low'}}
        assert p['persistAsWorkspaceLastUsed'] is False
        selected = True
    elif method == 'session/setThoughtLevel':
        assert p['thoughtLevel'] == 'low'
        thought = True
    elif method == 'session/send':
        assert selected and thought
        if resume:
            assert p['content'] == 'continue'
        else:
            assert "AgentNave MCP" in p['content'] and "no delegation" in p['content'].lower()
            assert "AgentNave · Worker" in p['content']
    print(json.dumps({'id':m['id'],'result':result}), flush=True)
    if method == 'session/send':
        failed = 'fail-task' in p['content']
        if failed:
            print(json.dumps({'method':'session/event','params':{'sessionId':session,'type':'model.streaming','payload':{'kind':'text_delta','delta':'answer'}}}),flush=True)
            print(json.dumps({'method':'session/event','params':{'sessionId':session,'type':'turn.failed','payload':{'error':{'type':'auth','message':'authentication required'},'turnPhase':'model'}}}),flush=True)
        else:
            print(json.dumps({'method':'session/event','params':{'sessionId':session,'type':'turn.completed','payload':{'response':'resumed' if resume else 'answer'}}}),flush=True)
        print(json.dumps({'method':'state.updated','params':{'sessionId':session,'reason':'prompt_failed' if failed else 'prompt_completed'}}),flush=True)
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    if os.name == "nt":
        (tmp_path / "zcode.cmd").write_text(f'@"{sys.executable}" -X utf8 "%~dp0zcode.py" %*\n')
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    manager = InvocationManager()
    try:
        options = {"model": "route/model", "effort": "low"}
        invocation = manager.start(
            InvocationRequest("zcode", "task", tmp_path, provider_options=options)
        )
        result = await manager.wait(invocation, 10)
        assert result is not None and result.status is InvocationStatus.SUCCEEDED
        assert result.output == "answer" and result.session_id
        resumed = manager.start(
            InvocationRequest(
                "zcode",
                "continue",
                tmp_path,
                session_id=result.session_id,
                provider_options=options,
            )
        )
        continued = await manager.wait(resumed, 10)
        assert continued is not None and continued.status is InvocationStatus.SUCCEEDED
        assert continued.session_id == result.session_id and continued.output == "resumed"
        failed = manager.start(
            InvocationRequest("zcode", "fail-task", tmp_path, provider_options=options)
        )
        failure = await manager.wait(failed, 10)
        assert failure is not None and failure.status is InvocationStatus.BLOCKED
        assert failure.output == "answer" and failure.session_id
        assert failure.error is not None and "authentication required" in failure.error.message
    finally:
        await manager.shutdown()


def _stall_ready_with_every_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Arm a stall guard that finishes in the same wait tick as the real trigger.

    The guard is what the retry policy would produce; holding it on a gate until the wait
    has already seen the cancel or the exit reproduces the interleaving where both futures
    are ready when the manager looks at them.
    """
    gate = asyncio.Event()
    real_wait = asyncio.wait

    async def armed_guard(_record: object) -> None:
        await gate.wait()

    async def wait_with_armed_guard(futures: Any, **kwargs: Any) -> Any:
        futures = tuple(futures)
        done, pending = await real_wait(futures, **kwargs)
        if len(futures) != 4:
            return done, pending
        gate.set()
        await real_wait((futures[3],))
        return {*done, futures[3]}, pending - {futures[3]}

    monkeypatch.setattr(core, "_stall_guard", armed_guard)
    monkeypatch.setattr(core.asyncio, "wait", wait_with_armed_guard)


@pytest.mark.asyncio
async def test_completed_provider_wins_when_the_stall_guard_fires_in_the_same_tick(
    tmp_path: Path, fake_adapter: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stall_ready_with_every_signal(monkeypatch)
    manager = InvocationManager()
    invocation = manager.start(InvocationRequest("claude", "retry_then_exit", tmp_path))
    try:
        result = await manager.wait(invocation)
        assert result is not None
        assert result.status is InvocationStatus.SUCCEEDED
        assert result.output.endswith("completed")
        assert result.session_id == "provider-session"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_explicit_cancel_wins_when_the_stall_guard_fires_in_the_same_tick(
    tmp_path: Path, fake_adapter: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stall_ready_with_every_signal(monkeypatch)
    manager = InvocationManager()
    invocation = manager.start(InvocationRequest("claude", "sleep", tmp_path))
    try:
        result = await manager.cancel(invocation)
        assert result.status is InvocationStatus.CANCELLED
        assert result.error is not None and result.error.code == "cancelled"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_a_stall_guard_that_fires_before_the_provider_exits_still_fails(
    tmp_path: Path, fake_adapter: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stalled_guard(_record: object) -> None:
        return

    monkeypatch.setattr(core, "_stall_guard", stalled_guard)
    manager = InvocationManager()
    invocation = manager.start(InvocationRequest("claude", "sleep", tmp_path))
    try:
        result = await manager.wait(invocation)
        assert result is not None and result.status is InvocationStatus.FAILED
        assert result.error is not None and result.error.code == "provider_error"
    finally:
        await manager.shutdown()


def test_a_provider_that_keeps_retrying_is_stopped_after_the_window() -> None:
    stuck = SimpleNamespace(
        retry_since=time.monotonic() - _RETRY_STALL_SECONDS - 1,
        retry_at=time.monotonic(),
        prompts=PromptChannel(),
    )
    asyncio.run(asyncio.wait_for(_stall_guard(cast(Any, stuck), interval=0.01), timeout=2))


def test_a_recovered_provider_is_not_stopped() -> None:
    # One retry long ago, then silence: the provider recovered, so the streak is over.
    once = time.monotonic() - _RETRY_STALL_SECONDS - 1
    recovered = SimpleNamespace(retry_since=once, retry_at=once, prompts=PromptChannel())
    with pytest.raises(TimeoutError):
        asyncio.run(
            asyncio.wait_for(
                _stall_guard(cast(Any, recovered), interval=0.01),
                timeout=0.2,
            )
        )


def test_a_quiet_provider_is_not_stopped() -> None:
    idle = SimpleNamespace(retry_since=None, retry_at=None, prompts=PromptChannel())
    with pytest.raises(TimeoutError):
        asyncio.run(
            asyncio.wait_for(
                _stall_guard(cast(Any, idle), interval=0.01),
                timeout=0.2,
            )
        )


def test_a_retry_after_a_quiet_gap_starts_a_new_streak() -> None:
    quiet = _RETRY_STALL_QUIET_SECONDS
    # First retry ever.
    assert _retry_streak_start(None, None, 100.0) == 100.0
    # Still inside the window: the same streak continues.
    assert _retry_streak_start(10.0, 90.0, 100.0) == 10.0
    # Silent for longer than the window: this is a new run.
    assert _retry_streak_start(10.0, 100.0 - quiet - 1, 100.0) == 100.0


@pytest.mark.parametrize(
    "task",
    [
        "Fix src/core.py（核对异常）",
        "Check a/b：需要修改",
        "Inspect src/a.py、核对日志",
    ],
)
def test_chinese_brief_after_path_punctuation(task: str) -> None:
    assert chinese_task(task)
    assert not chinese_task("Inspect src/中文/file.py and `中文`")


def test_read_only_tasks_get_the_read_only_instruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[str] = []

    class Capture:
        account_env = None
        name = "codex"

        def __init__(self, can_ask: bool = False) -> None:
            self._can_ask = can_ask

        def can_answer_questions(self, request: InvocationRequest) -> bool:
            return self._can_ask

        def extra_task_instructions(self, request: InvocationRequest) -> str | None:
            return None

        def prepare(self, request: InvocationRequest) -> PreparedCommand:
            prompts.append(request.prompt)
            return PreparedCommand(("fake",), request.cwd)

    can_ask = False

    def capture(_: str) -> Capture:
        return Capture(can_ask)

    monkeypatch.setattr("agentnave.core.get_adapter", capture)
    manager = InvocationManager()
    manager.prepare(InvocationRequest("codex", "task", tmp_path, read_only=True))
    initial = InvocationRequest("codex", "task", tmp_path)
    first = manager.prepare(initial)
    can_ask = True
    manager.prepare(InvocationRequest("claude", "task", tmp_path))
    assert READ_ONLY_INSTRUCTIONS in prompts[0] and prompts[0].startswith(
        f"task{TASK_SEPARATOR}Worker\n"
    )
    assert "leave files unchanged" in prompts[0] and "Don't commit, push" in prompts[0]
    assert READ_ONLY_INSTRUCTIONS not in prompts[1] and SUBAGENT_INSTRUCTIONS in prompts[1]
    assert (
        "AgentNave" in prompts[1]
        and "Stop and report" in prompts[1]
        and "## Summary" not in prompts[1]
    )
    assert NO_QUESTIONS_INSTRUCTIONS in prompts[1]
    assert QUESTIONS_ALLOWED_INSTRUCTIONS not in prompts[1]
    assert "meetings, handoff" in prompts[1] and "existing permissions" in prompts[1]
    assert "hard-to-undo" in prompts[1] and "shared memory" in prompts[1]
    assert "caches and temporary files" in prompts[0] and "post comments" in prompts[0]
    assert QUESTIONS_ALLOWED_INSTRUCTIONS in prompts[2]
    assert NO_QUESTIONS_INSTRUCTIONS not in prompts[2]
    manager._remember_bot_context(  # pyright: ignore[reportPrivateUsage]
        initial,
        InvocationResult(InvocationStatus.SUCCEEDED, "codex", "", "session", 1),
        bot_context_sent=False,
        dispatch_state=first.dispatch_state,
    )
    resumed = replace(initial, session_id="session")
    manager.prepare(resumed)
    assert prompts[-1] == f"task{TASK_SEPARATOR}Worker\n{QUESTIONS_ALLOWED_INSTRUCTIONS}"
    can_ask = False
    manager.prepare(replace(resumed, context_data="Data only"))
    assert prompts[-1] == f"task{TASK_SEPARATOR}Worker\nData only"
    manager._remember_bot_context(  # pyright: ignore[reportPrivateUsage]
        resumed,
        InvocationResult(InvocationStatus.FAILED, "codex", "", "session", 1),
        bot_context_sent=False,
        dispatch_state=first.dispatch_state,
    )
    manager.prepare(resumed)
    assert prompts[-1] == prompts[1]


def test_antigravity_isolated_account_macos_keychain_browser_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.adapters import get_adapter

    agy = get_adapter("antigravity")
    claude = get_adapter("claude")
    codex = get_adapter("codex")
    # Only antigravity replaces HOME for named accounts.
    assert agy.account_env == "HOME"
    assert claude.account_env == "CLAUDE_CONFIG_DIR"
    assert codex.account_env == "CODEX_HOME"

    monkeypatch.setattr("agentnave.adapters.antigravity.sys.platform", "darwin")
    zh = agy.extra_task_instructions(
        InvocationRequest("antigravity", "打开页面截图", tmp_path, account="a3")
    )
    en = agy.extra_task_instructions(
        InvocationRequest("antigravity", "open page screenshot", tmp_path, account="a3")
    )
    default_acct = agy.extra_task_instructions(
        InvocationRequest("antigravity", "打开页面截图", tmp_path, account=None)
    )
    assert zh is not None and "Playwright" in zh and "--use-mock-keychain" in zh
    assert en is not None and "Playwright" in en and "--use-mock-keychain" in en
    assert default_acct is not None and "--use-mock-keychain" not in default_acct
    assert (
        claude.extra_task_instructions(InvocationRequest("claude", "task", tmp_path, account="a1"))
        is None
    )
    assert (
        codex.extra_task_instructions(InvocationRequest("codex", "task", tmp_path, account="a1"))
        is None
    )

    monkeypatch.setattr("agentnave.adapters.antigravity.sys.platform", "linux")
    linux_note = agy.extra_task_instructions(
        InvocationRequest("antigravity", "打开页面截图", tmp_path, account="a3")
    )
    assert linux_note is not None and "--use-mock-keychain" not in linux_note


@pytest.mark.claude_tui
def test_adapter_can_answer_questions_declarations(tmp_path: Path) -> None:
    from agentnave.adapters import get_adapter

    claude = get_adapter("claude")
    assert claude.can_answer_questions(InvocationRequest("claude", "task", tmp_path))
    from pathlib import PureWindowsPath
    from types import SimpleNamespace

    agy = get_adapter("antigravity")
    agy_req = InvocationRequest("antigravity", "task", tmp_path)
    extra = agy.extra_task_instructions(agy_req)
    assert extra is not None and f"`{tmp_path}`" in extra
    assert "After finishing a phase or changing direction" in extra
    zh_extra = agy.extra_task_instructions(replace(agy_req, prompt="检查 src/core.py"))
    assert (
        zh_extra
        and f"工作目录 `{tmp_path}`" in zh_extra
        and "Cwd" in zh_extra
        and "pwd" in zh_extra
        and "每完成一个阶段或换方向时，在调用工具前用一句话说明刚得到什么、接下来做什么。"
        in zh_extra
    )
    # Windows backslash paths must stay literal (never double-escaped); control chars drop only
    # the path anchor while preserving the task progress instruction.
    win_extra = agy.extra_task_instructions(
        cast(
            InvocationRequest,
            SimpleNamespace(
                prompt="task",
                cwd=PureWindowsPath(r"D:\Code\agentnave"),
                meeting=False,
                user_direct=False,
            ),
        )
    )
    assert (
        win_extra is not None
        and r"`D:\Code\agentnave`" in win_extra
        and "After finishing a phase or changing direction" in win_extra
    )
    bad_cwd_extra = agy.extra_task_instructions(
        cast(
            InvocationRequest,
            SimpleNamespace(
                prompt="检查路径",
                cwd=PureWindowsPath("C:\\bad\npath"),
                meeting=False,
                user_direct=False,
            ),
        )
    )
    assert bad_cwd_extra == (
        "每完成一个阶段或换方向时，在调用工具前用一句话说明刚得到什么、接下来做什么。"
    )
    assert "bad" not in bad_cwd_extra and "\n" not in bad_cwd_extra
    # Meeting seats and user-direct Bot rooms exclude the progress instruction; bad cwd then yields None.
    for excluded in (replace(agy_req, meeting=True), replace(agy_req, user_direct=True)):
        seat_extra = agy.extra_task_instructions(excluded)
        assert seat_extra is not None and f"`{tmp_path}`" in seat_extra
        assert "After finishing a phase or changing direction" not in seat_extra
    for flags in (
        {"meeting": True, "user_direct": False},
        {"meeting": False, "user_direct": True},
    ):
        assert (
            agy.extra_task_instructions(
                cast(
                    InvocationRequest,
                    SimpleNamespace(
                        prompt="检查路径",
                        cwd=PureWindowsPath("C:\\bad\npath"),
                        **flags,
                    ),
                )
            )
            is None
        )
    prepared = InvocationManager().prepare(agy_req)
    assert prepared.stdin is not None
    assert extra in json.loads(prepared.stdin.decode("utf-8"))["prompt"]
    meeting_prepared = InvocationManager().prepare(replace(agy_req, meeting=True))
    assert meeting_prepared.stdin is not None
    meeting_prompt = json.loads(meeting_prepared.stdin.decode("utf-8"))["prompt"]
    assert f"`{tmp_path}`" in meeting_prompt
    assert "After finishing a phase or changing direction" not in meeting_prompt
    assert claude.extra_task_instructions(InvocationRequest("claude", "task", tmp_path)) is None
    agy = get_adapter("antigravity")
    for options in ({"mode": "auto"}, {"dangerously_skip_permissions": True}):
        assert agy.can_answer_questions(
            InvocationRequest("antigravity", "task", tmp_path, provider_options=options)
        )
    for provider in (
        "codebuddy",
        "codex",
        "deepseek",
        "grok",
        "pi",
        "zcode",
    ):
        adapter = get_adapter(provider)
        assert not adapter.can_answer_questions(InvocationRequest(provider, "task", tmp_path))


@pytest.mark.asyncio
async def test_pending_prompts_wake_once_and_cancel_denies_before_stopping(tmp_path: Path) -> None:
    script = """
import json, sys, time
json.loads(sys.stdin.readline())
print(json.dumps({'type':'system', 'subtype':'init'}), flush=True)
for prompt_id in ['a' * 32, 'b' * 32]:
    print(json.dumps({'type':'agentnave_prompt', 'prompt_id':prompt_id,
                     'kind':'permission', 'tool_name':'Bash', 'tool_input':'echo safe'}), flush=True)
while line := sys.stdin.readline():
    pass
"""
    manager = InvocationManager()
    sent: list[dict[str, object]] = []
    adapter = ClaudeAdapter()
    original = adapter.encode_prompt_answer

    # Capture what the real stdin writer is asked to deliver, including cancel's deny.
    def encode(answer: dict[str, object]) -> bytes:
        sent.append(answer)
        return original(answer)

    from unittest.mock import patch

    def encode_hook(_self: ClaudeAdapter, answer: dict[str, object]) -> bytes:
        return encode(answer)

    with patch.object(ClaudeAdapter, "encode_prompt_answer", encode_hook):
        invocation = manager.start(
            InvocationRequest("claude", "work", tmp_path),
            prepared=PreparedCommand(
                (sys.executable, "-c", script),
                tmp_path,
                b'{"prompt":"work"}\n',
                keep_stdin_open=True,
            ),
        )
        try:
            notices = [
                await manager.wait_for_update(invocation, 3),
                await manager.wait_for_update(invocation, 3),
            ]
            assert all(isinstance(notice, NativePrompt) for notice in notices)
            assert await manager.wait_for_update(invocation, 0) is None
            assert manager.progress(invocation)[0] is None
            await manager.answer_prompt(invocation, "a" * 32, "allow")
            with pytest.raises(ValueError, match="already answered"):
                await manager.answer_prompt(invocation, "a" * 32, "deny")
            result = await manager.cancel(invocation)
            assert result.status is InvocationStatus.CANCELLED
            assert [answer["decision"] for answer in sent] == ["allow", "deny"]
            assert manager.pending_prompts(invocation) == []
            history = manager.prompt_history(invocation)
            assert history[1]["answer"] is not None
            assert cast(dict[str, object], history[1]["answer"])["actor"] == "service_cancel"
            with pytest.raises(ValueError, match="ended"):
                await manager.answer_prompt(invocation, "b" * 32, "allow")
        finally:
            await manager.shutdown()


@pytest.mark.asyncio
async def test_pending_prompt_resets_retry_stall_clock() -> None:
    channel = PromptChannel()
    channel.receive(NativePrompt("c" * 32, "permission", "Bash"))
    record = SimpleNamespace(
        retry_since=time.monotonic() - _RETRY_STALL_SECONDS - 1,
        retry_at=time.monotonic(),
        prompts=channel,
    )
    guard = asyncio.create_task(_stall_guard(cast(Any, record), interval=0.001))
    async with asyncio.timeout(5):
        while record.retry_since is not None:
            await asyncio.sleep(0.001)
    assert not guard.done() and record.retry_at is None
    guard.cancel()


def test_closed_prompt_is_never_reported_again() -> None:
    channel = PromptChannel()
    prompt = NativePrompt("d" * 32, "permission", "Bash")
    assert channel.receive(prompt)
    assert not channel.receive(NativePrompt("d" * 32, "permission", "", status="closed"))
    assert prompt.status == "closed" and prompt.closed_at
    assert channel.take() is None
    assert not channel.receive(NativePrompt("d" * 32, "permission", "Bash"))


@pytest.mark.parametrize(
    ("tool_input", "masked"),
    [
        ({"command": "curl -H 'Authorization: Bearer abcdefgh12345678' x"}, "Authorization: ****"),
        ({"command": "API_KEY=supersecret123 run"}, "API_KEY=****"),
        ({"env": {"GITHUB_TOKEN": "ghp_" + "a" * 36}}, '"GITHUB_TOKEN": "****"'),
        ({"command": "git clone https://me:pa55word@host/x.git"}, "https://****@host"),
        ({"command": "echo env-secret-value-1"}, "echo ****"),
        ({"file_path": "/repo/token-utils/a.md"}, "/repo/token-utils/a.md"),
        ({"command": 'PASSWORD="two words" run'}, 'PASSWORD=\\"****\\" run'),
        ({"password": "two words"}, '"password": "****"'),
        ({"command": 'PASSWORD="it\'s two" run'}, 'PASSWORD=\\"****\\" run'),
        ({"command": "API_KEY_FOR_A_VERY_LONG_PRIVATE_GATEWAY_SERVICE_NAME=xyz-1234 run"}, "=****"),
    ],
)
def test_prompt_content_hides_credentials_but_stays_json(
    tool_input: dict[str, object], masked: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SERVICE_TOKEN", "env-secret-value-1")
    prompt = NativePrompt("e" * 32, "permission", "Bash", tool_input=json.dumps(tool_input))
    assert masked in prompt.payload()["tool_input"]
    assert json.loads(prompt.history()["tool_input"])  # type: ignore[arg-type]


def test_prompt_content_hides_credentials_before_cutting_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SERVICE_TOKEN", "env-secret-value-1")
    prompt = NativePrompt(
        "e" * 32, "permission", "Bash", tool_input="x" * 3990 + "env-secret-value-1"
    )
    assert prompt.tool_input.endswith("****") and "env-sec" not in prompt.tool_input
    # Quotes and backslashes in a secret are escaped once the input is JSON-encoded.
    monkeypatch.setenv("SERVICE_PASSWORD", 'demo"pass\\word123')
    encoded = json.dumps({"command": "echo 'demo\"pass\\word123'"})
    assert "pass" not in NativePrompt("f" * 32, "permission", "Bash", tool_input=encoded).tool_input
    # A command carrying JSON of its own escapes the secret a second time.
    twice = json.dumps(
        {"command": "curl -d " + json.dumps(json.dumps({"v": 'demo"pass\\word123'}))}
    )
    assert "pass" not in NativePrompt("f" * 32, "permission", "Bash", tool_input=twice).tool_input
    mixed = json.dumps(json.dumps('demo"pass\\word123', ensure_ascii=False), ensure_ascii=True)
    assert "pass" not in NativePrompt("f" * 32, "permission", "Bash", tool_input=mixed).tool_input


def test_short_prompt_input_is_not_marked_as_cut() -> None:
    whole = NativePrompt("e" * 32, "permission", "Bash", tool_input="x" * 4000)
    assert "tool_input_truncated" not in whole.payload() and not whole.full_input
    assert "tool_input_truncated" not in whole.history()


def test_prompt_input_cut_by_the_helper_stays_marked_when_masking_shortens_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SERVICE_TOKEN", "s" * 5000)
    prompt = NativePrompt("e" * 32, "permission", "Bash", "s" * 5000, input_chars=300_000)
    assert prompt.truncated == {"shown_chars": 4, "total_chars": 300_000}


def test_readable_prompt_input_only_adds_line_breaks() -> None:
    text = json.dumps({"command": "one\ntwo\\n" + "x" * 5000 + "\nend"})
    lines = readable_input(text).split("\n")
    assert "".join(lines) == text and max(map(len, lines)) == 1000
    assert lines[0] == '{"command": "one\\n'


def test_provider_health_cooldown_keeps_deadline_and_clears_success(tmp_path: Path) -> None:
    now = datetime.now(UTC)
    # A quota failure that names no reset time cools the model for an hour; a repeat keeps it.
    provider_health.record(tmp_path, "claude", "quota", "a")
    guess = provider_health.active(tmp_path)[("claude", None, "a")]
    assert guess["until"] is not None
    assert (
        timedelta(minutes=59)
        < datetime.fromisoformat(guess["until"]) - now
        <= timedelta(hours=1, seconds=1)
    )
    provider_health.record(tmp_path, "claude", "quota", "a")
    assert provider_health.active(tmp_path)[("claude", None, "a")] == guess
    provider_health.record(tmp_path, "claude", "quota", "a", now + timedelta(days=20))
    health = provider_health.active(tmp_path)[("claude", None, "a")]
    assert health["until"] is not None
    assert (
        timedelta(days=7, hours=23)
        < datetime.fromisoformat(health["until"]) - now
        <= timedelta(days=8, seconds=1)
    )
    provider_health.record(tmp_path, "claude", "quota", "a", now + timedelta(days=20))
    assert provider_health.active(tmp_path)[("claude", None, "a")] == health
    provider_health.check(tmp_path, [("claude", None, "b")])
    with pytest.raises(ValueError):
        provider_health.check(tmp_path, [("claude", None, "a")])
    provider_health.record(tmp_path, "claude", "auth", "a")
    provider_health.record(tmp_path, "claude", "billing", "b")
    assert provider_health.active(tmp_path)[("claude", None, "a")] == {
        "code": "auth",
        "until": None,
    }
    billing = provider_health.active(tmp_path)[("claude", None, "b")]["until"]
    assert billing is not None and timedelta(minutes=29) < datetime.fromisoformat(
        billing
    ) - now <= timedelta(minutes=30, seconds=1)
    provider_health.clear(tmp_path, "claude", "a")
    assert set(provider_health.active(tmp_path)) == {("claude", None, "b")}
    provider_health.clear(tmp_path, "claude")
    assert provider_health.active(tmp_path) == {}


def test_a_clean_account_cools_down_with_the_account_it_shares(tmp_path: Path) -> None:
    from agentnave.members import data_root

    root = data_root()
    root.mkdir(parents=True)

    def account(id_: str, **more: object) -> dict[str, object]:
        return {
            "id": id_,
            "provider": "claude",
            "label": id_,
            "dir": str(tmp_path / id_),
            "managed": True,
            **more,
        }

    (root / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    account("work"),
                    account("clean-work", kind="clean", shares="work"),
                    account("clean-default", kind="clean"),
                ],
            }
        )
    )
    # A quota stop of a clean account is recorded on the account it shares, not on itself.
    provider_health.record(root, "claude", "quota", "m", account="clean-work")
    provider_health.record(root, "claude", "quota", "m", account="clean-default")
    assert set(provider_health.active(root)) == {("claude", "work", "m"), ("claude", None, "m")}
    # The original's stop cools the clean account too, as the default account's does the other.
    for account_id in ("work", "clean-work", "clean-default", None):
        with pytest.raises(ValueError):
            provider_health.check(root, [("claude", account_id, "m")])
    provider_health.check(root, [("claude", "clean-work", "other-model")])
    # Only quota is shared: a login failure of the original leaves the clean account's own login.
    provider_health.clear(root, "claude", account="work")
    provider_health.clear(root, "claude")
    provider_health.record(root, "claude", "auth", account="work")
    provider_health.check(root, [("claude", "clean-work", "m")])
    provider_health.record(root, "claude", "auth", account="clean-work")
    assert ("claude", "clean-work", None) in provider_health.active(root)
    # Clearing a clean account's cooldown clears the original's quota record with it, while the
    # original's own login failure stays.
    provider_health.record(root, "claude", "quota", "m", account="clean-work")
    assert provider_health.clear(root, "claude", account="clean-work")
    assert set(provider_health.active(root)) == {("claude", "work", None)}
    # So does a success of the clean account on that model.
    provider_health.clear(root, "claude", account="work")
    provider_health.record(root, "claude", "auth", account="work")
    provider_health.record(root, "claude", "quota", "m", account="clean-work")
    provider_health.clear(root, "claude", "m", all_models=False, account="clean-work")
    assert set(provider_health.active(root)) == {("claude", "work", None)}


def test_provider_quota_extends_only_for_later_explicit_reset(tmp_path: Path) -> None:
    # Claude names no quota group, so its quota stays on the model.
    now = datetime.now(UTC)
    provider_health.record(tmp_path, "claude", "quota", "a", now + timedelta(hours=1))
    first = provider_health.active(tmp_path)[("claude", None, "a")]
    provider_health.record(tmp_path, "claude", "quota", "a", now + timedelta(minutes=30))
    provider_health.record(tmp_path, "claude", "quota", "a")
    assert provider_health.active(tmp_path)[("claude", None, "a")] == first
    provider_health.record(tmp_path, "claude", "quota", "a", now + timedelta(hours=2))
    assert provider_health.active(tmp_path)[("claude", None, "a")]["until"] != first["until"]


def test_adapters_parse_explicit_quota_resets() -> None:
    now = datetime.now(UTC)
    epoch = int((now + timedelta(hours=3)).timestamp())
    claude = json.dumps(
        {"type": "result", "is_error": True, "errors": [f"usage limit reached|{epoch}"]}
    ).encode()
    codex = json.dumps(
        {"type": "turn.failed", "error": {"message": "usage limit reached", "resets_at": epoch}}
    ).encode()
    assert ClaudeAdapter().quota_reset(claude, b"", now) == datetime.fromtimestamp(epoch, UTC)
    assert CodexAdapter().quota_reset(codex, b"", now) == datetime.fromtimestamp(epoch, UTC)
    assert CodexAdapter().quota_reset(
        b'{"type":"turn.failed","error":{"message":"quota exceeded; try again in 2 hours"}}',
        b"",
        now,
    ) == now + timedelta(hours=2)
    assert (
        ClaudeAdapter().quota_reset(b'{"type":"result","errors":["quota exceeded"]}', b"", now)
        is None
    )


@pytest.mark.parametrize("first", ["quota", "billing"])
def test_billing_quota_merge_preserves_longer_deadline(tmp_path: Path, first: str) -> None:
    reset = datetime.now(UTC) + timedelta(days=5)
    order = ("quota", "billing") if first == "quota" else ("billing", "quota")
    for category in order:
        provider_health.record(tmp_path, "claude", cast(provider_health.Code, category), "x", reset)
    entry = provider_health.active(tmp_path)[("claude", None, "x")]
    assert entry["code"] == "billing" and entry["until"] is not None
    assert datetime.fromisoformat(entry["until"]) == reset
    assert "reset" not in entry


@pytest.mark.parametrize("legacy", [True, False])
def test_clear_model_also_clears_cli_default(tmp_path: Path, legacy: bool) -> None:
    path = tmp_path / "provider-health.json"
    default = {"code": "auth", "until": None}
    item = default if legacy else {"default": default, "models": {"other": default}}
    path.write_text(json.dumps({"version": 1, "providers": {"claude": item}}))
    assert provider_health.clear(tmp_path, "claude", "chosen")
    health = provider_health.active(tmp_path)
    assert ("claude", None, None) not in health
    assert (("claude", None, "other") in health) is not legacy


def test_success_clears_cli_default_and_matching_model(tmp_path: Path) -> None:
    provider_health.record(tmp_path, "claude", "auth")
    provider_health.record(tmp_path, "claude", "auth", "chosen")
    provider_health.record(tmp_path, "claude", "auth", "other")
    result = core.InvocationResult(InvocationStatus.SUCCEEDED, "claude", "ok", None, 0)
    provider_health.observe_result(tmp_path, result, None, [], "chosen")
    assert set(provider_health.active(tmp_path)) == {("claude", None, "other")}


def test_each_account_cools_down_on_its_own_and_clears_apart(tmp_path: Path) -> None:
    path = tmp_path / "provider-health.json"
    legacy = {"code": "auth", "until": None}
    path.write_text(json.dumps({"version": 1, "providers": {"claude": legacy}}))
    # A named account that cannot sign in is out for every model; the default one is untouched.
    provider_health.record(tmp_path, "claude", "auth", "opus", account="work")
    provider_health.record(tmp_path, "claude", "quota", "opus", account="a2")
    health = provider_health.active(tmp_path)
    assert set(health) == {
        ("claude", None, None),
        ("claude", "work", None),
        ("claude", "a2", "opus"),
    }
    assert provider_health.matching(health, "claude", "sonnet", "work") is not None
    assert provider_health.matching(health, "claude", "sonnet", "a2") is None
    with pytest.raises(ValueError, match="account work"):
        provider_health.check(tmp_path, [("claude", "work", "sonnet")])
    provider_health.check(tmp_path, [("claude", "a2", "sonnet")])
    # Clearing the default account keeps the named ones, and clearing a named one the rest.
    assert provider_health.clear(tmp_path, "claude")
    document = json.loads(path.read_text())["providers"]["claude"]
    assert "default" not in document and set(document["accounts"]) == {"work", "a2"}
    assert provider_health.clear(tmp_path, "claude", account="work")
    assert set(json.loads(path.read_text())["providers"]["claude"]["accounts"]) == {"a2"}
    # A run that succeeds as an account clears that account's records only.
    result = core.InvocationResult(InvocationStatus.SUCCEEDED, "claude", "ok", None, 0)
    provider_health.observe_result(tmp_path, result, None, [], "opus", account="a2")
    assert provider_health.active(tmp_path) == {}


def _refused(root: Path, account: str | None, model: str | None) -> str | None:
    try:
        provider_health.check(root, [("codex", account, model)])
    except ValueError as exc:
        return str(exc)
    return None


def test_a_freeze_stops_only_what_it_names(tmp_path: Path) -> None:
    until = datetime.now(UTC) + timedelta(hours=2)
    # One account: the default account, the others and other CLIs stay open.
    provider_health.freeze(tmp_path, "codex", until, account="a1")
    refused = _refused(tmp_path, "a1", "gpt")
    assert refused is not None and "account a1 is frozen by the user until" in refused
    assert "clear_provider_cooldown(provider='codex', account='a1')" in refused
    assert _refused(tmp_path, None, "gpt") is None and _refused(tmp_path, "a2", None) is None
    # One model on every account, under either name the CLI takes; the other models stay open.
    assert provider_health.unfreeze(tmp_path, "codex", account="a1")
    provider_health.freeze(tmp_path, "codex", until, "gpt")
    for account in (None, "a1"):
        for model in ("gpt", "codex/gpt"):
            refused = _refused(tmp_path, account, model)
            assert refused is not None and "(all accounts) model gpt" in refused
        assert _refused(tmp_path, account, "other") is None
        assert _refused(tmp_path, account, None) is None
    # The whole CLI: every account, whatever the model.
    provider_health.freeze(tmp_path, "codex", until + timedelta(hours=1))
    for account in (None, "a1", "a2"):
        for model in (None, "gpt", "other"):
            refused = _refused(tmp_path, account, model)
            assert refused is not None and "codex CLI (all accounts) is frozen" in refused
            assert "quota" not in refused.replace("not a quota or sign-in failure", "")
    provider_health.check(tmp_path, [("claude", None, "gpt")])


def test_a_clean_account_is_not_frozen_with_the_account_it_shares(tmp_path: Path) -> None:
    from agentnave.members import data_root

    root = data_root()
    root.mkdir(parents=True)
    accounts = [
        {"id": "work", "provider": "codex", "label": "W", "dir": str(tmp_path / "w")},
        {
            "id": "clean",
            "provider": "codex",
            "label": "C",
            "dir": str(tmp_path / "c"),
            "kind": "clean",
            "shares": "work",
        },
    ]
    document = {"version": 1, "accounts": [{**item, "managed": False} for item in accounts]}
    (root / "accounts.json").write_text(json.dumps(document))
    until = datetime.now(UTC) + timedelta(hours=1)
    provider_health.freeze(root, "codex", until, account="work")
    assert _refused(root, "work", None) is not None and _refused(root, "clean", None) is None
    provider_health.freeze(root, "codex", until)
    assert _refused(root, "clean", None) is not None


def test_observed_records_and_freezes_do_not_touch_each_other(tmp_path: Path) -> None:
    now = datetime.now(UTC)
    until = now + timedelta(hours=2)
    provider_health.record(tmp_path, "codex", "auth", account="a1")
    provider_health.record(tmp_path, "codex", "quota", "gpt", now + timedelta(hours=5))
    observed = provider_health.active(tmp_path)
    assert len(observed) == 2
    saved = provider_health.freeze(tmp_path, "codex", until)
    provider_health.freeze(tmp_path, "codex", until, "gpt", account="a1")
    freezes = {k: v for k, v in provider_health.active(tmp_path).items() if k not in observed}
    assert len(freezes) == 2 and saved == until.isoformat().replace("+00:00", "Z")

    def frozen_now() -> dict[provider_health.Key, provider_health.Health]:
        return {k: v for k, v in provider_health.active(tmp_path).items() if v["code"] == "frozen"}

    # New blockers, a later reset, a success and a quota clear all leave the freezes alone.
    provider_health.record(tmp_path, "codex", "billing")
    provider_health.record(tmp_path, "codex", "quota", "gpt", now + timedelta(days=3))
    result = core.InvocationResult(InvocationStatus.SUCCEEDED, "codex", "ok", None, 0)
    for account in (None, "a1"):
        provider_health.observe_result(tmp_path, result, None, [], "gpt", account=account)
    provider_health.mark_quota_cleared(tmp_path, "codex")
    provider_health.clear(tmp_path, "codex")
    assert frozen_now() == freezes == provider_health.active(tmp_path)

    # Lifting the freezes brings back whatever was observed meanwhile, under its own rules.
    provider_health.record(tmp_path, "codex", "auth", account="a1")
    kept = {k: v for k, v in provider_health.active(tmp_path).items() if k not in freezes}
    assert provider_health.unfreeze(tmp_path, "codex", "gpt", account="a1")
    assert provider_health.unfreeze(tmp_path, "codex")
    assert provider_health.active(tmp_path) == kept != {}
    refused = _refused(tmp_path, "a1", "gpt")
    assert refused is not None and "recently reported auth" in refused
    assert "quota_cleared" in json.loads((tmp_path / "provider-health.json").read_text())


def test_a_freeze_ends_on_its_own_and_only_accepts_times_it_can_keep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    for until, words in (
        (now - timedelta(seconds=1), "not in the future"),
        (now.replace(tzinfo=None) + timedelta(hours=1), "time zone"),
        (now + timedelta(days=8, minutes=1), "more than 8 days"),
    ):
        with pytest.raises(ValueError, match=words):
            provider_health.freeze(tmp_path, "codex", until)
    assert not (tmp_path / "provider-health.json").exists()

    provider_health.record(tmp_path, "codex", "auth", "gpt")
    provider_health.freeze(tmp_path, "codex", now + timedelta(hours=1))
    # A repeat is the user's latest word, also when it ends earlier.
    provider_health.freeze(tmp_path, "codex", now + timedelta(minutes=30))

    class Later(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return now + timedelta(minutes=31)

    monkeypatch.setattr(provider_health, "datetime", Later)
    assert set(provider_health.active(tmp_path)) == {("codex", None, "gpt")}
    assert _refused(tmp_path, "a1", "gpt") is None and _refused(tmp_path, None, "other") is None


def test_a_freeze_at_the_limit_outlives_a_clock_that_steps_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    provider_health.freeze(tmp_path, "codex", now + timedelta(days=8))

    class Earlier(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return now - timedelta(minutes=5)

    monkeypatch.setattr(provider_health, "datetime", Earlier)
    assert _refused(tmp_path, None, "gpt") is not None
    # Editing another CLI's freeze meanwhile keeps this one in the file.
    provider_health.freeze(tmp_path, "claude", now + timedelta(hours=1))
    assert provider_health.unfreeze(tmp_path, "claude")
    monkeypatch.undo()
    assert _refused(tmp_path, None, "gpt") is not None


@pytest.mark.parametrize("model", ["*", "codex/*"])
def test_a_wildcard_is_not_a_model_to_freeze(tmp_path: Path, model: str) -> None:
    until = datetime.now(UTC) + timedelta(hours=1)
    provider_health.freeze(tmp_path, "codex", until)
    before = (tmp_path / "provider-health.json").read_bytes()
    with pytest.raises(ValueError, match="omit model"):
        provider_health.freeze(tmp_path, "codex", until, model)
    assert (tmp_path / "provider-health.json").read_bytes() == before


@pytest.mark.parametrize("document", [{"version": 1}, {"version": 1, "providers": []}])
def test_a_freeze_is_not_reported_saved_in_a_file_nobody_can_read(
    tmp_path: Path, document: dict[str, Any]
) -> None:
    path = tmp_path / "provider-health.json"
    path.write_text(json.dumps(document))
    until = datetime.now(UTC) + timedelta(hours=1)
    assert provider_health.freeze(tmp_path, "codex", until) is None
    assert provider_health.unfreeze(tmp_path, "codex") is False
    assert provider_health.mark_quota_cleared(tmp_path, "codex") is False
    assert json.loads(path.read_text()) == document


def test_recent_tools_count_each_call_once_and_keep_five(tmp_path: Path) -> None:
    def feed(record: _InvocationRecord, adapter: Any, *events: dict[str, Any]) -> None:
        for event in events:
            record.observe_event(json.dumps(event).encode(), adapter)

    # With a call id: start, update and end of one call are one entry.
    record = _InvocationRecord(InvocationRequest("claude", "work", tmp_path))
    started = {"type": "stream_event", "event": {"type": "content_block_start"}}
    nested = cast(dict[str, Any], started["event"])
    for number in range(7):
        nested["content_block"] = {"type": "tool_use", "id": f"t{number}", "name": f"Tool{number}"}
        feed(record, ClaudeAdapter(), started)
        if number == 6:
            feed(record, ClaudeAdapter(), started)
        result = {"type": "tool_result", "tool_use_id": f"t{number}"}
        feed(
            record,
            ClaudeAdapter(),
            {"type": "user", "message": {"content": [result]}},
            {"type": "assistant", "message": {"content": [{**nested["content_block"]}]}},
        )
    assert list(record.recent_tools) == [f"Tool{number}" for number in range(2, 7)]

    # Without one: repeated updates merge, an ended event never counts, a new call does.
    record = _InvocationRecord(InvocationRequest("zcode", "work", tmp_path))
    running = {"type": "tool", "name": "Read", "status": "running"}
    feed(
        record,
        ZcodeAdapter(),
        running,
        running,
        {"type": "tool", "name": "Read", "status": "result"},
        running,
        {"type": "tool", "name": "Bash", "status": "running"},
        {"type": "tool", "name": "", "status": "running"},
    )
    assert list(record.recent_tools) == ["Read", "Read", "Bash"]


def test_claude_session_init_yields_to_main_response_models(tmp_path: Path) -> None:
    record = _InvocationRecord(InvocationRequest("claude", "work", tmp_path))
    adapter = ClaudeAdapter()
    init = {"type": "system", "subtype": "init", "session_id": "s", "model": "initial"}
    record.observe_event(json.dumps(init).encode(), adapter)
    assert record.reported_model == "initial"
    start = {"type": "message_start", "message": {"model": "streaming"}}
    record.observe_event(json.dumps({"type": "stream_event", "event": start}).encode(), adapter)
    assert record.reported_model == "streaming"
    record.observe_event(b'{"type":"assistant","message":{"model":"final"}}', adapter)
    record.observe_event(json.dumps({**init, "parent_tool_use_id": "child"}).encode(), adapter)
    assert record.reported_model == "final"


def test_next_turn_forgets_native_model_but_keeps_session(tmp_path: Path) -> None:
    record = _InvocationRecord(InvocationRequest("claude", "first", tmp_path))
    record.session_id = "same-session"
    record.reported_model = "old-native-model"
    record.reset_for_next_turn(
        InvocationRequest("claude", "next", tmp_path, provider_options={"model": "different"}),
        session_id=None,
        extra_secrets=(),
        keep_stdin_open=False,
        prompt_encode=None,
        prompt_changed=None,
    )
    assert record.reported_model is None
    assert record.session_id == "same-session"


def test_stream_blocker_without_model_records_cli_cooldown(tmp_path: Path) -> None:
    record = _InvocationRecord(InvocationRequest("claude", "work", tmp_path), health_root=tmp_path)
    adapter = ClaudeAdapter()
    model_event: dict[str, object] = {
        "type": "assistant",
        "message": {"model": "reported", "content": []},
    }
    record.observe_event(json.dumps(model_event).encode(), adapter)
    assert record.reported_model == "reported"
    event = {"type": "system", "subtype": "api_retry", "error": "authentication_failed"}
    record.observe_event(json.dumps(event).encode(), adapter)
    assert provider_health.active(tmp_path)[("claude", None, None)]["code"] == "auth"


def test_terminal_blocker_keeps_cooldown_but_not_running_blocker(tmp_path: Path) -> None:
    # A failed Codex turn is the final outcome: its quota cooldown is recorded, but the blocker
    # is not announced as a running blocker before the task settles.
    notified: list[bool] = []
    failed = _InvocationRecord(
        InvocationRequest("codex", "work", tmp_path),
        health_root=tmp_path,
        on_inbox_change=lambda: notified.append(True),
    )
    turn_failed = {"type": "turn.failed", "error": {"message": "usage limit reached"}}
    failed.observe_event(json.dumps(turn_failed).encode(), CodexAdapter())
    assert failed.terminal_event.is_set()
    assert [health["code"] for health in provider_health.active(tmp_path).values()] == ["quota"]
    assert not failed.pending_attention and not failed.attention_event.is_set()
    assert notified == []

    # A blocker while the run is still going is announced as before.
    running = _InvocationRecord(
        InvocationRequest("claude", "work", tmp_path),
        on_inbox_change=lambda: notified.append(True),
    )
    retry = {"type": "system", "subtype": "api_retry", "error": "authentication_failed"}
    running.observe_event(json.dumps(retry).encode(), ClaudeAdapter())
    assert not running.terminal_event.is_set()
    assert [item.code for item in running.pending_attention] == ["authentication_failed"]
    assert notified == [True]


def test_retry_after_in_json_array_and_before_other_fields() -> None:
    now = datetime.now(UTC)
    claude = {"type": "result", "is_error": True, "errors": ["quota exceeded; Retry-After: 120"]}
    codex = {
        "type": "turn.failed",
        "error": {
            "headers": {"Retry-After": "120", "x-request-id": "1"},
            "message": "quota exceeded",
        },
    }
    for adapter, event in ((ClaudeAdapter(), claude), (CodexAdapter(), codex)):
        assert adapter.quota_reset(json.dumps(event).encode(), b"", now) == now + timedelta(
            seconds=120
        )
    date = "Wed, 21 Oct 2037 07:28:00 GMT"
    codex["error"] = {"headers": {"Retry-After": date, "next": "value"}}
    assert CodexAdapter().quota_reset(json.dumps(codex).encode(), b"", now) == datetime(
        2037, 10, 21, 7, 28, tzinfo=UTC
    )
    codex["error"] = {"headers": {"Retry-After": "120.5"}}
    assert CodexAdapter().quota_reset(json.dumps(codex).encode(), b"", now) is None


def test_provider_health_bad_data_and_busy_lock_fail_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "provider-health.json"
    for content in ("{", "[]", '{"version":true,"providers":{}}', '{"version":2,"providers":{}}'):
        path.write_text(content)
        assert provider_health.active(tmp_path) == {}
    provider_health.record(tmp_path, "claude", "quota")
    assert json.loads(path.read_text())["version"] == 2
    now = datetime.now(UTC)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "providers": {
                    "expired": {"code": "quota", "until": (now - timedelta(seconds=1)).isoformat()},
                    "future": {"code": "auth", "until": (now + timedelta(days=2)).isoformat()},
                    "naive": {"code": "quota", "until": "2026-11-08T08:30:00"},
                    "invalid": {"code": "rate_limit", "until": "invalid"},
                    "claude": {
                        "code": "billing",
                        "until": (now + timedelta(minutes=5)).isoformat(),
                    },
                },
            }
        )
    )
    assert set(provider_health.active(tmp_path)) == {("claude", None, None), ("future", None, None)}
    lock = tmp_path / "locks" / "provider-health.lock"
    handle = lock_file(lock, "busy")
    before = path.read_bytes()
    try:
        provider_health.clear(tmp_path, "claude")
        provider_health.record(tmp_path, "grok", "auth")
        assert provider_health.freeze(tmp_path, "grok", now + timedelta(hours=1)) is None
        assert provider_health.unfreeze(tmp_path, "grok") is False
        assert path.read_bytes() == before
    finally:
        release_and_remove(handle, lock)
    provider_health.clear(tmp_path, "absent")
    assert set(json.loads(path.read_text())["providers"]) == {
        "expired",
        "future",
        "naive",
        "invalid",
        "claude",
    }

    def fail_write(_path: Path, _data: bytes) -> None:
        raise OSError("disk unavailable")

    monkeypatch.setattr(provider_health, "write_file", fail_write)
    provider_health.record(tmp_path, "grok", "auth")
    assert set(provider_health.active(tmp_path)) == {("claude", None, None), ("future", None, None)}


@pytest.mark.parametrize(
    ("code", "message", "reported", "expected"),
    [
        ("provider_error", "retrying", {"insufficient_quota"}, "quota"),
        ("invalid_api_key", "", set[str](), "auth"),
        ("billing_error", "", set[str](), "billing"),
        ("permission_denied", "login required", set[str](), None),
        ("provider_failed", "not logged in; login required", set[str](), "auth"),
        ("provider_error", "insufficient balance", set[str](), "billing"),
        ("provider_error", "429 rate limit exceeded", set[str](), None),
        ("provider_error", "429: weekly limit exceeded", set[str](), "quota"),
        ("rate_limit", "too many requests", set[str](), None),
        ("provider_failed", "network timeout; retrying", set[str](), None),
    ],
)
def test_provider_health_classifies_only_account_blockers(
    code: str, message: str, reported: set[str], expected: provider_health.Code | None
) -> None:
    assert provider_health.classify(InvocationStatus.FAILED, code, message, reported) == expected
    assert provider_health.classify(InvocationStatus.SUCCEEDED, code, message, reported) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("reported", [True, False])
async def test_health_survives_retry_stall_and_success_clears_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reported: bool
) -> None:
    event = (
        {"type": "system", "subtype": "api_retry", "error": "authentication_failed"}
        if reported
        else {
            "type": "result",
            "is_error": True,
            "errors": ["weekly limit reached; try again in 2 hours"],
        }
    )
    manager = InvocationManager()
    manager.health_root = tmp_path

    observed_during_stall: dict[provider_health.Key, provider_health.Health] = {}

    async def stalled(record: Any) -> None:
        nonlocal observed_during_stall
        while record.last_event_at is None:
            await asyncio.sleep(0.001)
        observed_during_stall = provider_health.active(tmp_path)

    monkeypatch.setattr(core, "_stall_guard", stalled)
    try:
        script = f"import time; print({json.dumps(event)!r}, flush=True); time.sleep(30)"
        invocation = manager.start(
            InvocationRequest("claude", "work", tmp_path, provider_options={"model": "test"}),
            prepared=PreparedCommand((sys.executable, "-c", script), tmp_path),
        )
        result = await manager.wait(invocation)
        assert result is not None and result.status is InvocationStatus.FAILED
        assert result.error is not None and result.error.code == "provider_error"
        expected = "auth" if reported else "quota"
        assert observed_during_stall[("claude", None, "test")]["code"] == expected
        assert provider_health.active(tmp_path)[("claude", None, "test")]["code"] == expected

        # Success on the same model clears its breaker.
        async def no_stall(_record: Any) -> None:
            await asyncio.Event().wait()

        monkeypatch.setattr(core, "_stall_guard", no_stall)
        script = 'print(\'{"type":"result","result":"ok","is_error":false}\')'
        successful = manager.start(
            InvocationRequest("claude", "work", tmp_path, provider_options={"model": "test"}),
            prepared=PreparedCommand((sys.executable, "-c", script), tmp_path),
        )
        result = await manager.wait(successful)
        assert result is not None and result.status is InvocationStatus.SUCCEEDED
        assert provider_health.active(tmp_path) == {}
    finally:
        await manager.shutdown()


def test_prepare_appends_extra_instructions_after_read_only_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / ("claude.cmd" if os.name == "nt" else "claude")
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    manager = InvocationManager()
    writable = manager.prepare(
        InvocationRequest("claude", "edit file", tmp_path, extra_instructions="Extra rule.")
    )
    assert writable.stdin is not None
    body, prefix = writable.stdin.decode("utf-8").split(TASK_SEPARATOR, 1)
    assert body == "edit file"
    assert prefix.endswith("Extra rule.")
    assert READ_ONLY_INSTRUCTIONS not in prefix

    readonly = manager.prepare(
        InvocationRequest(
            "claude", "inspect file", tmp_path, read_only=True, extra_instructions="Extra rule."
        )
    )
    assert readonly.stdin is not None
    ro_prefix = readonly.stdin.decode("utf-8").split(TASK_SEPARATOR, 1)[1]
    assert ro_prefix.index(READ_ONLY_INSTRUCTIONS) < ro_prefix.index("Extra rule.")


def test_handed_out_note_and_no_shared_memory_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / ("claude.cmd" if os.name == "nt" else "claude")
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    manager = InvocationManager()

    def prefix(request: InvocationRequest) -> str:
        stdin = manager.prepare(request).stdin
        assert stdin is not None
        return stdin.decode("utf-8").split(TASK_SEPARATOR, 1)[1]

    handed = prefix(InvocationRequest("claude", "task", tmp_path))
    assert HANDED_OUT_INSTRUCTIONS in handed and "<user_memory>" not in handed
    assert "Lead with the conclusion" in handed and "commit hash, test results" in handed
    chinese = prefix(InvocationRequest("claude", "执行任务", tmp_path))
    assert "先写结论，再写依据。" in chinese and "提交号、测试结果和没验证的部分" in chinese
    read = prefix(InvocationRequest("claude", "核对任务", tmp_path, read_only=True))
    assert "先写结论，再写依据。" in read and "提交号" not in read
    direct = prefix(
        InvocationRequest(
            "claude",
            "hi",
            tmp_path,
            user_direct=True,
            bot_context="<bot_materials>x</bot_materials>",
        )
    )
    # The user's shared memory sits in the account's global rules; a run never carries it.
    assert HANDED_OUT_INSTRUCTIONS not in direct and "<user_memory>" not in direct
    assert "<bot_materials>x</bot_materials>" in direct


@pytest.mark.asyncio
@pytest.mark.parametrize("provider,delay", [("claude", 0.2), ("claude", 60), ("codex", 0.2)])
async def test_terminal_quota_first_update_is_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, delay: float
) -> None:
    message = "usage limit reached"
    event = (
        {"type": "result", "is_error": True, "result": message}
        if provider == "claude"
        else {"type": "turn.failed", "error": {"message": message}}
    )
    script = f"import time; print({json.dumps(event)!r}, flush=True); time.sleep({delay})"
    manager = InvocationManager()
    manager.health_root = tmp_path
    monkeypatch.setattr(ClaudeAdapter, "usage_query", Mock(return_value=None))
    monkeypatch.setattr(CodexAdapter, "usage_query", Mock(return_value=None))
    monkeypatch.setattr(provider_health, "same_cli_alternatives", Mock(return_value=["other"]))
    request = InvocationRequest(provider, "work", tmp_path)
    prepared = replace(
        manager.prepare(request), argv=(sys.executable, "-c", script), keep_alive=False
    )
    try:
        handle = manager.start(request, prepared=prepared)
        update = await manager.wait_for_update(handle, 10)
        assert isinstance(update, InvocationResult)
        assert update.status is InvocationStatus.FAILED
        assert update.error and message in update.error.message
        assert update.error.message.count(provider_health.QUOTA_RESUME_HINT) == 1
        assert update.error.message.count("Same-CLI alternatives: other.") == 1
        assert not manager.unread_blockers(handle)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["authentication_failed", "insufficient_quota"])
async def test_claude_retry_wakes_before_exit(tmp_path: Path, code: str) -> None:
    event = {"type": "system", "subtype": "api_retry", "error": code}
    script = f"import time; print({json.dumps(event)!r}, flush=True); time.sleep(60)"
    manager = InvocationManager()
    request = InvocationRequest("claude", "work", tmp_path)
    prepared = replace(manager.prepare(request), argv=(sys.executable, "-c", script))
    try:
        handle = manager.start(request, prepared=prepared)
        update = await manager.wait_for_update(handle, 5)
        assert isinstance(update, InvocationError) and update.code == code
        assert await manager.wait(handle, 0) is None
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_codex_terminal_event_ends_sleeping_process(tmp_path: Path) -> None:
    events = [
        {"type": "thread.started", "thread_id": "session-1"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
        {"type": "turn.completed", "usage": {"output_tokens": 1}},
    ]
    script = f"import time; print({json.dumps(chr(10).join(map(json.dumps, events)))}, flush=True); time.sleep(60)"
    manager = InvocationManager()
    request = InvocationRequest("codex", "work", tmp_path)
    # A run that is not kept (isolated runs stay on exec): the grace applies (ADR-0120).
    prepared = replace(
        manager.prepare(request), argv=(sys.executable, "-c", script), keep_alive=False
    )
    started = time.monotonic()
    try:
        # 0.5s terminal grace + ~0.2s POSIX exit tail (no full 2s process-tree grace).
        result = await manager.wait(manager.start(request, prepared=prepared), 30)
        assert result is not None and result.status is InvocationStatus.SUCCEEDED
        assert (result.output, result.session_id) == ("ok", "session-1")
        elapsed = time.monotonic() - started
        assert core._TERMINAL_GRACE_SECONDS == 0.5  # pyright: ignore[reportPrivateUsage]
        assert 0.5 <= elapsed < 3.0
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_concurrent_new_task_rejects_foreign_session_without_affecting_valid_runs(
    tmp_path: Path,
) -> None:
    def claude_cmd(output: str, session_id: str, gate: Path | None = None) -> PreparedCommand:
        wait = (
            f"import pathlib,time\nwhile not pathlib.Path({str(gate)!r}).exists():\n"
            "    time.sleep(0.01)\n"
            if gate is not None
            else ""
        )
        payload = json.dumps(
            {"type": "result", "subtype": "success", "result": output, "session_id": session_id}
        )
        return PreparedCommand((sys.executable, "-c", f"{wait}print({payload!r})"), tmp_path)

    def codex_cmd(output: str, session_id: str, gate: Path) -> PreparedCommand:
        events = "\n".join(
            [
                json.dumps({"type": "thread.started", "thread_id": session_id}),
                json.dumps(
                    {"type": "item.completed", "item": {"type": "agent_message", "text": output}}
                ),
                json.dumps({"type": "turn.completed"}),
            ]
        )
        code = (
            f"import pathlib,time\nwhile not pathlib.Path({str(gate)!r}).exists():\n"
            "    time.sleep(0.01)\n"
            f"print({events!r})"
        )
        return PreparedCommand((sys.executable, "-c", code), tmp_path)

    gate = tmp_path / "go"
    resume_gate = tmp_path / "resume-go"
    manager = InvocationManager()
    try:
        first = manager.start(
            InvocationRequest("claude", "task 1", tmp_path),
            prepared=claude_cmd("owner output", "shared-session"),
        )
        second = manager.start(
            InvocationRequest("claude", "task 2", tmp_path),
            prepared=claude_cmd("mixed output", "shared-session", gate),
        )
        other_provider = manager.start(
            InvocationRequest("codex", "task 3", tmp_path),
            prepared=codex_cmd("codex output", "shared-session", gate),
        )
        first_result = await asyncio.wait_for(manager.wait(first), 10)
        assert first_result is not None and first_result.status is InvocationStatus.SUCCEEDED
        assert (first_result.output, first_result.session_id) == ("owner output", "shared-session")

        gate.touch()
        second_result = await asyncio.wait_for(manager.wait(second), 10)
        assert second_result is not None and second_result.status is InvocationStatus.FAILED
        assert second_result.error is not None and second_result.error.code == "foreign_session"
        assert second_result.output == "mixed output"
        assert second_result.session_id is None

        other_result = await asyncio.wait_for(manager.wait(other_provider), 10)
        assert other_result is not None and other_result.status is InvocationStatus.SUCCEEDED
        assert (other_result.output, other_result.session_id) == ("codex output", "shared-session")

        sequential = manager.start(
            InvocationRequest("claude", "task 4", tmp_path),
            prepared=claude_cmd("sequential output", "shared-session"),
        )
        seq_result = await asyncio.wait_for(manager.wait(sequential), 10)
        assert seq_result is not None and seq_result.status is InvocationStatus.SUCCEEDED
        assert (seq_result.output, seq_result.session_id) == (
            "sequential output",
            "shared-session",
        )

        resuming = manager.start(
            InvocationRequest("claude", "resume", tmp_path, "shared-session"),
            prepared=claude_cmd("resumed output", "shared-session", resume_gate),
        )
        hijacker = manager.start(
            InvocationRequest("claude", "hijack", tmp_path, "other-session"),
            prepared=claude_cmd("hijacked output", "shared-session"),
        )
        hijacker_result = await asyncio.wait_for(manager.wait(hijacker), 10)
        assert hijacker_result is not None and hijacker_result.status is InvocationStatus.FAILED
        assert hijacker_result.error is not None and hijacker_result.error.code == "foreign_session"
        assert hijacker_result.output == "hijacked output"
        assert hijacker_result.session_id is None

        resume_gate.touch()
        resumed_result = await asyncio.wait_for(manager.wait(resuming), 10)
        assert resumed_result is not None and resumed_result.status is InvocationStatus.SUCCEEDED
        assert (resumed_result.output, resumed_result.session_id) == (
            "resumed output",
            "shared-session",
        )
    finally:
        await manager.shutdown()


def test_blocker_hint_only_for_quota_codes() -> None:
    assert provider_health.QUOTA_RESUME_HINT in provider_health.blocker_hint("insufficient_quota")
    assert provider_health.blocker_hint("authentication_failed") == ""
    assert provider_health.blocker_hint("provider_failed") == ""
    assert provider_health.blocker_hint("background_tasks_pending") == ""


def test_background_wait_tracker_and_provider_health_exclusion() -> None:
    from agentnave.background_tasks import (
        BACKGROUND_TASKS_PENDING,
        BackgroundTasksState,
        BackgroundWaitTracker,
    )

    tracker = BackgroundWaitTracker()
    assert tracker.remaining_seconds(30.0, now=10.0) is None
    assert tracker.update(BackgroundTasksState(True, True, ("mon-1",), "secret body"), now=10.0)
    assert tracker.remaining_seconds(30.0, now=20.0) == 20.0
    # Intermediate Monitor event keeps the same task set: timer does not reset.
    assert not tracker.update(BackgroundTasksState(True, False, ("mon-1",)), now=25.0)
    assert tracker.remaining_seconds(30.0, now=25.0) == 15.0
    # A new task starting keeps the older task's clock: the oldest one sets the deadline.
    assert tracker.update(BackgroundTasksState(True, True, ("mon-1", "sh-2"), "secret"), now=26.0)
    assert tracker.remaining_seconds(30.0, now=26.0) == 14.0
    # A steer briefly leaves the wait; the same task coming back keeps its original start.
    assert tracker.update(BackgroundTasksState(False), now=27.0)
    assert tracker.remaining_seconds(30.0, now=27.0) is None
    assert tracker.update(BackgroundTasksState(True, True, ("mon-1", "sh-2"), "secret"), now=28.0)
    assert tracker.waiting_since() == 10.0
    # mon-1 ending never restarts sh-2's clock.
    assert tracker.update(BackgroundTasksState(True, True, ("sh-2",), "secret"), now=30.0)
    assert tracker.remaining_seconds(30.0, now=30.0) == 26.0
    assert tracker.waiting_since() == 26.0
    fired = tracker.due()
    assert fired is not None and fired.task_ids == ("sh-2",)
    assert tracker.claim(fired.task_ids)
    assert not tracker.claim(("sh-2",))  # one reminder per task
    assert tracker.remaining_seconds(30.0, now=60.0) is None
    # A task new in this turn may be reminded once more after its own threshold.
    assert tracker.update(BackgroundTasksState(True, True, ("sh-2", "sh-3"), "secret"), now=70.0)
    assert tracker.remaining_seconds(30.0, now=80.0) == 20.0
    assert tracker.claim(("sh-3",))
    # Waits without task ids share one anonymous placeholder, dropped when the wait ends.
    anon = BackgroundWaitTracker()
    assert anon.update(BackgroundTasksState(True, True, (), "r"), now=0.0)
    assert anon.update(BackgroundTasksState(False), now=5.0)
    assert anon.update(BackgroundTasksState(True, True, (), "r"), now=8.0)
    assert anon.remaining_seconds(30.0, now=8.0) == 30.0

    # Excluded from account health classification, without masking a later real quota error.
    assert (
        provider_health.classify(
            InvocationStatus.BLOCKED,
            BACKGROUND_TASKS_PENDING,
            "usage limit quota login",
            [BACKGROUND_TASKS_PENDING],
        )
        is None
    )
    assert (
        provider_health.classify(
            InvocationStatus.FAILED,
            "provider_error",
            "usage limit reached",
            [BACKGROUND_TASKS_PENDING],
        )
        == "quota"
    )


@pytest.mark.asyncio
async def test_background_reminder_and_cancel_when_only_background_remains(
    tmp_path: Path,
) -> None:
    from agentnave.adapters.claude import ClaudeAdapter
    from agentnave.background_tasks import BACKGROUND_TASKS_PENDING

    script = tmp_path / "bg_helper.py"
    script.write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "gate = Path(sys.argv[1])\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'session_id': 'sid-bg'}), flush=True)\n"
        "print(json.dumps({'type': 'agentnave_background_tasks', 'waiting': True, "
        "'only_background': True, 'task_ids': ['bg-1'], 'reply': 'SECRET_BODY_REPLY', "
        "'session_id': 'sid-bg'}), flush=True)\n"
        "while not gate.exists():\n"
        "    time.sleep(0.05)\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': 'FINAL_REPLY', "
        "'session_id': 'sid-bg'}), flush=True)\n",
        encoding="utf-8",
    )
    adapter = ClaudeAdapter()
    manager = InvocationManager()
    manager.health_root = tmp_path
    manager.background_wait_reminder_seconds = 0.15
    try:
        # Case 1: reminder fires once without reply body, task keeps running and finishes.
        gate1 = tmp_path / "gate1"
        cmd1 = PreparedCommand(
            (sys.executable, str(script), str(gate1)),
            tmp_path,
            capture_line=adapter.prepare(InvocationRequest("claude", "w", tmp_path)).capture_line,
        )
        inv1 = manager.start(InvocationRequest("claude", "work", tmp_path), prepared=cmd1)
        update = await asyncio.wait_for(manager.wait_for_update(inv1, 5.0), 5.0)
        assert isinstance(update, InvocationError)
        assert update.code == BACKGROUND_TASKS_PENDING
        assert "bg-1" in update.message and "SECRET_BODY_REPLY" not in update.message
        assert provider_health.active(tmp_path) == {}
        # A second bridge call is ignored (at most once per invocation).
        assert not manager.notify_background_tasks_pending(inv1, task_ids=("bg-1",))
        gate1.touch()
        result1 = await asyncio.wait_for(manager.wait(inv1), 5.0)
        assert result1 is not None and result1.status is InvocationStatus.SUCCEEDED
        assert result1.output == "FINAL_REPLY"

        # Case 2: cancel while only background tasks remain settles with reply already written.
        gate2 = tmp_path / "gate2"
        cmd2 = PreparedCommand(
            (sys.executable, str(script), str(gate2)),
            tmp_path,
            capture_line=adapter.prepare(InvocationRequest("claude", "w", tmp_path)).capture_line,
        )
        inv2 = manager.start(InvocationRequest("claude", "work", tmp_path), prepared=cmd2)
        alert = await asyncio.wait_for(manager.wait_for_update(inv2, 5.0), 5.0)
        assert isinstance(alert, InvocationError) and alert.code == BACKGROUND_TASKS_PENDING
        settled = await asyncio.wait_for(manager.cancel(inv2), 5.0)
        assert settled.status is InvocationStatus.SUCCEEDED
        assert settled.output == "SECRET_BODY_REPLY"
        assert settled.session_id == "sid-bg"
        assert any("process group" in warning for warning in settled.warnings)
        assert provider_health.active(tmp_path) == {}

        # Case 3: Antigravity adapter decodes background state + model and settles cancel cleanly.
        from agentnave.adapters.antigravity import AntigravityAdapter

        agy_script = tmp_path / "agy_bg.py"
        agy_script.write_text(
            "import json, time\n"
            "print(json.dumps({'event': 'init', 'conversation_id': 'agy-cid'}), flush=True)\n"
            "print(json.dumps({'event': 'agentnave_background_tasks', 'conversation_id': 'agy-cid', "
            "'waiting': True, 'only_background': True, 'task_ids': [], 'reply': 'agy written reply', "
            "'model': 'gemini-3.8-flash-high'}), flush=True)\n"
            "time.sleep(30)\n",
            encoding="utf-8",
        )
        agy_adapter = AntigravityAdapter()
        agy_cmd = PreparedCommand(
            (sys.executable, str(agy_script)),
            tmp_path,
            capture_line=agy_adapter.prepare(
                InvocationRequest(
                    "antigravity",
                    "w",
                    tmp_path,
                    provider_options={"dangerously_skip_permissions": True},
                )
            ).capture_line,
            model_from_result_only=True,
        )
        inv3 = manager.start(InvocationRequest("antigravity", "work", tmp_path), prepared=agy_cmd)
        agy_alert = await asyncio.wait_for(manager.wait_for_update(inv3, 5.0), 5.0)
        assert isinstance(agy_alert, InvocationError)
        assert agy_alert.code == BACKGROUND_TASKS_PENDING
        assert "agy written reply" not in agy_alert.message
        agy_settled = await asyncio.wait_for(manager.cancel(inv3), 5.0)
        assert agy_settled.status is InvocationStatus.SUCCEEDED
        assert agy_settled.output == "agy written reply"
        assert agy_settled.session_id == "agy-cid"
        assert agy_settled.reported_model == "gemini-3.8-flash-high"
        assert any("process group" in warning for warning in agy_settled.warnings)

        # Case 4: reminder must not fire once an invocation enters STOPPING.
        stopping_cmd = PreparedCommand(
            (
                sys.executable,
                "-c",
                "import signal, sys, time; signal.signal(signal.SIGTERM, lambda *_: None); "
                "print('ready', flush=True); time.sleep(0.3)",
            ),
            tmp_path,
        )
        inv4 = manager.start(InvocationRequest("claude", "work", tmp_path), prepared=stopping_cmd)
        deadline = time.monotonic() + 5.0
        while manager.snapshot(inv4).phase is InvocationPhase.PREPARING:
            assert time.monotonic() < deadline
            await asyncio.sleep(0.01)
        cancel_task = asyncio.create_task(manager.cancel(inv4))
        while manager.snapshot(inv4).phase is not InvocationPhase.STOPPING:
            assert time.monotonic() < deadline
            await asyncio.sleep(0.005)
        assert not manager.notify_background_tasks_pending(inv4, task_ids=("bg-1",))
        assert manager.unread_blockers(inv4) == []
        await asyncio.wait_for(cancel_task, 5.0)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_running_update_shows_only_background_and_a_masked_reply_preview(
    tmp_path: Path,
) -> None:
    from agentnave.background_tasks import BACKGROUND_TASKS_PENDING, REPLY_PREVIEW_CHARS
    from agentnave.conversations import Conversations
    from agentnave.mcp_runtime import update_payload

    token = "sk-" + "a" * 24
    reply = "## Summary\nDone " + token + "\n" + "x" * 3000 + "\nTAIL conclusion"
    script = tmp_path / "bg_preview.py"
    script.write_text(
        "import json, time\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'session_id': 'sid-p'}), "
        "flush=True)\n"
        "print(json.dumps({'type': 'agentnave_background_tasks', 'waiting': True, "
        f"'only_background': True, 'task_ids': ['bg-1'], 'reply': {reply!r}, "
        "'session_id': 'sid-p'}), flush=True)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    adapter = ClaudeAdapter()
    manager = InvocationManager()
    manager.health_root = tmp_path
    manager.background_wait_reminder_seconds = 0.3
    conversations = Conversations(manager, tmp_path / "data")
    try:
        command = PreparedCommand(
            (sys.executable, str(script)),
            tmp_path,
            capture_line=adapter.prepare(InvocationRequest("claude", "w", tmp_path)).capture_line,
        )
        handle = manager.start(InvocationRequest("claude", "work", tmp_path), prepared=command)
        deadline = time.monotonic() + 5.0
        while (status := manager.background_status(handle)) is None:
            assert time.monotonic() < deadline
            await asyncio.sleep(0.02)
        assert status.only_background and status.task_ids == ("bg-1",)
        assert status.waiting_ms is not None and status.waiting_ms >= 0
        preview = status.reply_preview
        assert preview is not None and len(preview) <= REPLY_PREVIEW_CHARS
        assert preview.startswith("## Summary") and preview.endswith("TAIL conclusion")
        assert "\n...\n" in preview and token not in preview

        running = update_payload(manager, conversations, handle, None)
        assert running.get("only_background") is True
        assert running.get("background_tasks") == ["bg-1"]
        assert running.get("background_reply") == preview
        quiet = update_payload(manager, conversations, handle, None, include_progress=False)
        assert quiet.get("only_background") is True and "background_reply" not in quiet

        alert = await asyncio.wait_for(manager.wait_for_update(handle, 5.0), 5.0)
        assert isinstance(alert, InvocationError) and alert.code == BACKGROUND_TASKS_PENDING
        assert "background_reply" in alert.message and token not in alert.message
        blocked = update_payload(manager, conversations, handle, alert)
        assert blocked.get("reason") == "execution_blocked"
        assert blocked.get("background_reply") == preview

        settled = await asyncio.wait_for(manager.cancel(handle), 5.0)
        assert settled.status is InvocationStatus.SUCCEEDED
        assert settled.output == reply  # the full, untruncated reply
        assert manager.background_status(handle) is None
    finally:
        await manager.shutdown()
        await conversations.close()


@pytest.mark.asyncio
async def test_background_reminder_repeats_only_for_a_new_task(tmp_path: Path) -> None:
    from agentnave.background_tasks import BACKGROUND_TASKS_PENDING

    gate = tmp_path / "gate"
    script = tmp_path / "bg_two.py"
    script.write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "def bg(waiting, ids):\n"
        "    print(json.dumps({'type': 'agentnave_background_tasks', 'waiting': waiting, "
        "'only_background': waiting, 'task_ids': ids, 'reply': 'r'}), flush=True)\n"
        "bg(True, ['bg-1'])\n"
        "while not Path(sys.argv[1]).exists():\n"
        "    time.sleep(0.02)\n"
        "bg(False, [])\n"  # a steer briefly leaves the wait
        "bg(True, ['bg-1', 'bg-2'])\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    adapter = ClaudeAdapter()
    manager = InvocationManager()
    manager.health_root = tmp_path
    manager.background_wait_reminder_seconds = 0.3
    try:
        command = PreparedCommand(
            (sys.executable, str(script), str(gate)),
            tmp_path,
            capture_line=adapter.prepare(InvocationRequest("claude", "w", tmp_path)).capture_line,
        )
        handle = manager.start(InvocationRequest("claude", "work", tmp_path), prepared=command)
        first = await asyncio.wait_for(manager.wait_for_update(handle, 5.0), 5.0)
        assert isinstance(first, InvocationError) and first.code == BACKGROUND_TASKS_PENDING
        assert "bg-1" in first.message
        gate.touch()
        second = await asyncio.wait_for(manager.wait_for_update(handle, 5.0), 5.0)
        assert isinstance(second, InvocationError) and second.code == BACKGROUND_TASKS_PENDING
        assert "bg-2" in second.message
        # Both tasks are now reminded: nothing more arrives, and a bridge call is ignored.
        assert await manager.wait_for_update(handle, 0.6) is None
        assert not manager.notify_background_tasks_pending(handle, task_ids=("bg-1", "bg-2"))
    finally:
        await manager.shutdown()


def _stall_script(tmp_path: Path, lines: list[str], gate: Path | None = None) -> PreparedCommand:
    """A fake Claude CLI that prints the given events, then (once gate exists) a message."""
    body = (
        "import json, pathlib, sys, time\n"
        f"for line in {lines!r}:\n"
        "    print(line, flush=True)\n"
        f"gate = {str(gate)!r} if {gate is not None!r} else None\n"
        "while True:\n"
        "    if gate and pathlib.Path(gate).exists():\n"
        "        pathlib.Path(gate).unlink()\n"
        "        print(json.dumps({'type': 'stream_event', 'event': {'delta': "
        "{'type': 'text_delta', 'text': 'moving'}}}), flush=True)\n"
        "    time.sleep(0.05)\n"
    )
    script = tmp_path / "stall.py"
    script.write_text(body, encoding="utf-8")
    capture = ClaudeAdapter().prepare(InvocationRequest("claude", "w", tmp_path)).capture_line
    return PreparedCommand((sys.executable, str(script)), tmp_path, capture_line=capture)


@pytest.mark.asyncio
async def test_progress_stall_reminds_once_then_again_after_new_progress(tmp_path: Path) -> None:
    tool = json.dumps(
        {
            "type": "assistant",
            "message": {"content": [{"type": "tool_use", "id": "a", "name": "Bash"}]},
        }
    )
    gate = tmp_path / "gate"
    manager = InvocationManager()
    manager.health_root = tmp_path
    manager.progress_stall_seconds = 0.4
    try:
        invocation = manager.start(
            InvocationRequest("claude", "work", tmp_path),
            prepared=_stall_script(tmp_path, [tool], gate),
        )
        alert = await asyncio.wait_for(manager.wait_for_update(invocation, 5), 6)
        assert isinstance(alert, InvocationError) and alert.code == "progress_stalled"
        assert "Bash" in alert.message and "wait_seconds=0" in alert.message
        # The same silence is reported once; the task keeps running and is not in cooldown.
        assert await manager.wait_for_update(invocation, 1.0) is None
        assert provider_health.active(tmp_path) == {}
        assert manager.snapshot(invocation).phase is InvocationPhase.RUNNING
        # New substantive progress restarts the clock and re-arms the reminder.
        gate.touch()
        again = await asyncio.wait_for(manager.wait_for_update(invocation, 5), 6)
        assert isinstance(again, InvocationError) and again.code == "progress_stalled"
        assert provider_health.active(tmp_path) == {}
        assert (await manager.cancel(invocation)).status is InvocationStatus.CANCELLED
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_progress_stall_ignores_retry_events(tmp_path: Path) -> None:
    retry = json.dumps({"type": "system", "subtype": "api_retry", "error": "server_error"})
    script = tmp_path / "retrying.py"
    script.write_text(
        f"import time\nwhile True:\n    print({retry!r}, flush=True)\n    time.sleep(0.1)\n",
        encoding="utf-8",
    )
    capture = ClaudeAdapter().prepare(InvocationRequest("claude", "w", tmp_path)).capture_line
    manager = InvocationManager()
    manager.progress_stall_seconds = 0.5
    try:
        invocation = manager.start(
            InvocationRequest("claude", "work", tmp_path),
            prepared=PreparedCommand((sys.executable, str(script)), tmp_path, capture_line=capture),
        )
        alert = await asyncio.wait_for(manager.wait_for_update(invocation, 5), 6)
        assert isinstance(alert, InvocationError) and alert.code == "progress_stalled"
        assert "retrying" in alert.message
        await manager.cancel(invocation)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_progress_stall_clock_waits_for_a_prompt_or_background_wait(
    tmp_path: Path,
) -> None:
    tracker = ProgressTracker()
    record = _InvocationRecord(InvocationRequest("claude", "work", tmp_path))
    assert record.counts_silence()
    record.prompts.receive(NativePrompt("d" * 32, "permission", "Bash"))
    assert not record.counts_silence()
    record = _InvocationRecord(InvocationRequest("claude", "work", tmp_path))
    record.observe_background_tasks(BackgroundTasksState(waiting=True, task_ids=("bg-1",)))
    assert not record.counts_silence()

    counting = [False]
    fired: list[float] = []
    guard = asyncio.create_task(
        progress_stall_guard(
            tracker, 0.2, lambda: counting[0], lambda quiet: fired.append(quiet) or True
        )
    )
    await asyncio.sleep(0.6)
    assert fired == []
    counting[0] = True
    async with asyncio.timeout(5):
        while not fired:
            await asyncio.sleep(0.02)
    # Quiet time is measured from when counting resumed, not from before the prompt.
    assert 0.2 <= fired[0] < 0.6
    guard.cancel()


def test_a_prompt_change_restarts_the_progress_clock(tmp_path: Path) -> None:
    # A prompt can open and close inside one guard poll; the change itself must restart the clock.
    manager = InvocationManager()
    record = _InvocationRecord(InvocationRequest("claude", "work", tmp_path))
    manager._records["prompted"] = record  # pyright: ignore[reportPrivateUsage]
    record.progress.at = 1.0
    manager._prompts_changed("prompted")  # pyright: ignore[reportPrivateUsage]
    assert record.progress.at is not None and record.progress.at > 1.0


def test_a_background_wait_that_starts_and_ends_restarts_the_progress_clock(
    tmp_path: Path,
) -> None:
    record = _InvocationRecord(InvocationRequest("claude", "work", tmp_path))
    for waiting in (True, False):
        record.progress.at = 1.0
        record.observe_background_tasks(BackgroundTasksState(waiting=waiting, task_ids=("bg",)))
        assert record.progress.at is not None and record.progress.at > 1.0


@pytest.mark.asyncio
async def test_next_turn_model_lookup_excludes_previous_transcript(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cutoffs: list[datetime] = []

    class Lookup(FakeAdapter):
        def session_model(
            self, session_id: str | None, *, since: datetime, home: Path | None = None
        ) -> str | None:
            cutoffs.append(since)
            return "first-model" if since == cutoffs[0] else None

    def adapter_for(_provider: str) -> Lookup:
        return Lookup()

    request = InvocationRequest("claude", "first", tmp_path)
    turns: list[str | None] = []

    async def next_turn(handle: str, result: InvocationResult) -> core.TurnContinuation | None:
        turns.append(result.reported_model)
        if len(turns) == 1:
            return core.TurnContinuation(
                request=replace(
                    request,
                    prompt="next",
                    session_id=result.session_id,
                    provider_options={"model": "other"},
                )
            )
        return None

    monkeypatch.setattr(core, "get_adapter", adapter_for)
    manager = InvocationManager()
    try:
        result = await asyncio.wait_for(
            manager.wait(manager.start(request, on_turn_complete=next_turn)), 5
        )
        assert result is not None and result.status == InvocationStatus.SUCCEEDED
        assert turns == ["first-model", None]
        assert len(cutoffs) == 2 and cutoffs[1] > cutoffs[0]
        assert result.reported_model is None and result.session_id == "provider-session"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_session_model_runs_off_event_loop_during_settlement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_threads: list[int] = []

    class ModelLookupAdapter(FakeAdapter):
        def session_model(
            self, session_id: str | None, *, since: datetime, home: Path | None = None
        ) -> str | None:
            assert session_id == "provider-session"
            seen_threads.append(threading.get_ident())
            return "resolved-model"

    def adapter_for(_provider: str) -> ModelLookupAdapter:
        return ModelLookupAdapter()

    monkeypatch.setattr("agentnave.core.get_adapter", adapter_for)
    manager = InvocationManager()
    try:
        result = await asyncio.wait_for(
            manager.wait(manager.start(InvocationRequest("claude", "work", tmp_path))), 5
        )
        assert result is not None and result.status is InvocationStatus.SUCCEEDED
        assert result.reported_model == "resolved-model"
        assert seen_threads and seen_threads[0] != threading.get_ident()
    finally:
        await manager.shutdown()
