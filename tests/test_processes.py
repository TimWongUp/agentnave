from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import cast

import pytest
from fake_cli import write_fake_cli

from agentnave import processes, supervisor, worker_env


@pytest.mark.asyncio
async def test_provider_does_not_inherit_host_listener(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inherited = {
        "SERVER__PORT": "51153",
        "SERVER__HOST": "127.0.0.1",
        "HERDR_PANE_ID": "pane-42",
        "HERDR_SESSION": "sess-9",
        "T3CODE_THREAD_ID": "thread-1",
        "T3CODE_HOME": str(tmp_path / "t3"),
        "T3_ACP_MCP_PORT": "4100",
        "ELECTRON_RUN_AS_NODE": "1",
        "TMPDIR": str(tmp_path / "deleted"),
        "TEMP": str(tmp_path),
        "CODEBUDDY_CONFIG_DIR": str(tmp_path),
    }
    for name, value in inherited.items():
        monkeypatch.setenv(name, value)
    script = (
        "import json,os; print(json.dumps({name: os.environ.get(name) "
        f"for name in {(*inherited, 'AGENTNAVE_DISPATCHED', 'AGENTNAVE_SERVER_PID')!r}}}))"
    )
    supervised = await processes.spawn_process((sys.executable, "-c", script), tmp_path)
    try:
        completion = await asyncio.wait_for(supervised.completion, 10)
    finally:
        await processes.terminate_process_tree(supervised.process)
    stdout, stderr = await supervised.process.communicate()

    assert completion.returncode == 0, stderr
    assert json.loads(stdout) == {
        "SERVER__PORT": None,
        "SERVER__HOST": None,
        "HERDR_PANE_ID": None,
        "HERDR_SESSION": None,
        "T3CODE_THREAD_ID": None,
        "T3CODE_HOME": None,
        "T3_ACP_MCP_PORT": None,
        "ELECTRON_RUN_AS_NODE": None,
        # Windows replaces a missing temp directory, POSIX lets the child pick its default.
        "TMPDIR": str(processes.usable_temp_dir()) if os.name == "nt" else None,
        "TEMP": str(tmp_path),
        "CODEBUDDY_CONFIG_DIR": str(tmp_path),
        # POSIX names the supervisor's own session, which the provider tree shares.
        "AGENTNAVE_DISPATCHED": "1" if os.name == "nt" else str(supervised.process.pid),
        "AGENTNAVE_SERVER_PID": None,
    }
    assert {name: os.environ[name] for name in inherited} == inherited


_INHERITED_CHANNEL = {
    "AGENTNAVE_WORKER_ENDPOINT": "sentinel-parent-endpoint",
    "AGENTNAVE_WORKER_AUTH": "sentinel-parent-auth",
    "AGENTNAVE_WORKER_DROPBOX": "sentinel-parent-dropbox",
    "AGENTNAVE_WORKER_PYTHON": "sentinel-parent-python",
    "AGENTNAVE_WORKER_FUTURE_FIELD": "sentinel-parent-future",
}


def test_provider_environment_strips_every_inherited_worker_channel_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in _INHERITED_CHANNEL.items():
        monkeypatch.setenv(name, value)
    env = processes.provider_environment(("agy",))
    assert not {name for name in env if name.upper().startswith("AGENTNAVE_WORKER_")}
    assert not set(_INHERITED_CHANNEL.values()) & set(env.values())
    assert {name: os.environ[name] for name in _INHERITED_CHANNEL} == _INHERITED_CHANNEL


@pytest.mark.parametrize(("os_name", "folds"), [("nt", True), ("posix", False)])
def test_worker_channel_names_fold_case_only_on_windows(
    monkeypatch: pytest.MonkeyPatch, os_name: str, folds: bool
) -> None:
    env = {"AGENTNAVE_WORKER_AUTH": "a", "Agentnave_Worker_Auth": "b", "AGENTNAVE_HOST": "c"}
    with monkeypatch.context() as patch:
        patch.setattr(os, "name", os_name)
        kept = worker_env.without_worker_channel(env)
    assert set(kept) == (
        {"AGENTNAVE_HOST"} if folds else {"Agentnave_Worker_Auth", "AGENTNAVE_HOST"}
    )


@pytest.mark.asyncio
async def test_spawned_child_holds_only_the_worker_channel_issued_to_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in _INHERITED_CHANNEL.items():
        monkeypatch.setenv(name, value)
    script = (
        "import json,os; print(json.dumps({k: v for k, v in os.environ.items() "
        "if k.upper().startswith('AGENTNAVE_WORKER_')}))"
    )

    async def child_channel(extra_env: dict[str, str] | None) -> dict[str, str]:
        supervised = await processes.spawn_process(
            (sys.executable, "-c", script), tmp_path, extra_env=extra_env
        )
        try:
            completion = await asyncio.wait_for(supervised.completion, 10)
        finally:
            await processes.terminate_process_tree(supervised.process)
        stdout, stderr = await supervised.process.communicate()
        assert completion.returncode == 0, stderr
        return cast(dict[str, str], json.loads(stdout))

    # A child without a channel of its own sees none of the parent's.
    assert await child_channel(None) == {}
    # A lawful child channel arrives intact through extra_env, with no inherited leftovers.
    issued = {
        "AGENTNAVE_WORKER_ENDPOINT": "sentinel-child-endpoint",
        "AGENTNAVE_WORKER_AUTH": "sentinel-child-auth",
        "AGENTNAVE_WORKER_DROPBOX": "sentinel-child-dropbox",
        "AGENTNAVE_WORKER_PYTHON": "sentinel-child-python",
    }
    assert await child_channel(issued) == issued


@pytest.mark.skipif(os.name != "posix", reason="POSIX status pipe")
@pytest.mark.asyncio
async def test_cancelled_spawn_closes_both_status_pipe_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[int] = []
    pipe = os.pipe
    entered = asyncio.Event()

    def track_pipe() -> tuple[int, int]:
        pair = pipe()
        opened.extend(pair)
        return pair

    async def spawn(*_args: object, **_kwargs: object) -> None:
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(processes.os, "pipe", track_pipe)
    monkeypatch.setattr(processes.asyncio, "create_subprocess_exec", spawn)
    task = asyncio.create_task(processes.spawn_process(("unused",), tmp_path))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    remaining: list[int] = []
    for fd in opened:
        try:
            os.fstat(fd)
        except OSError:
            continue
        remaining.append(fd)
        os.close(fd)
    assert remaining == []


@pytest.mark.asyncio
async def test_cancelled_windows_startup_reaps_supervisor_and_tempfiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class PendingProcess:
        returncode: int | None = None
        stdin = None
        stdout = None
        stderr = None

        def terminate(self) -> None:
            self.returncode = 1

        async def wait(self) -> int:
            while self.returncode is None:
                await asyncio.sleep(0)
            return self.returncode

    process = PendingProcess()
    entered = asyncio.Event()
    ready: Path | None = None

    async def spawn(*args: object, **_kwargs: object) -> asyncio.subprocess.Process:
        nonlocal ready
        ready = Path(str(args[4]))
        entered.set()
        return cast(asyncio.subprocess.Process, process)

    monkeypatch.setattr(processes, "server_identity", lambda: 1)
    monkeypatch.setattr(processes.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(processes.asyncio, "create_subprocess_exec", spawn)
    task = asyncio.create_task(processes._spawn_windows_process(("unused",), tmp_path))  # pyright: ignore[reportPrivateUsage]
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert process.returncode is None  # cannot kill it before the provider belongs to the Job
    task.cancel()  # repeated cancellation must not abandon the same ownership transfer
    await asyncio.sleep(0)
    assert not task.done()
    assert ready is not None
    ready.touch()
    try:
        with pytest.raises(asyncio.CancelledError):
            await task
        assert process.returncode == 1
        assert not list(tmp_path.glob("agentnave-*"))
    finally:
        process.terminate()
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_windows_startup_survives_a_ready_marker_still_open_in_the_supervisor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "input()", stdin=asyncio.subprocess.PIPE
    )
    unlink = Path.unlink
    refused: list[Path] = []

    async def spawn(*args: object, **_kwargs: object) -> asyncio.subprocess.Process:
        ready = Path(str(args[4]))
        ready.touch()

        def still_open(path: Path, missing_ok: bool = False) -> None:
            if path == ready:
                refused.append(path)
                raise PermissionError(13, "used by another process")
            unlink(path, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", still_open)
        return process

    monkeypatch.setattr(processes, "server_identity", lambda: 1)
    monkeypatch.setattr(processes.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(processes.asyncio, "create_subprocess_exec", spawn)
    try:
        started = await processes._spawn_windows_process(("unused",), tmp_path)  # pyright: ignore[reportPrivateUsage]
        assert started.process is process and process.returncode is None
        assert refused
    finally:
        process.kill()
        await process.communicate()
    await started.completion


@pytest.mark.asyncio
async def test_cancelled_windows_startup_drains_full_output_pipes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import sys,time; sys.stdout.buffer.write(b'x' * 1000000); sys.stdout.flush(); time.sleep(30)",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    entered = asyncio.Event()
    ready: Path | None = None

    async def spawn(*args: object, **_kwargs: object) -> asyncio.subprocess.Process:
        nonlocal ready
        ready = Path(str(args[4]))
        entered.set()
        return process

    monkeypatch.setattr(processes, "server_identity", lambda: 1)
    monkeypatch.setattr(processes.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(processes.asyncio, "create_subprocess_exec", spawn)
    task = asyncio.create_task(processes._spawn_windows_process(("unused",), tmp_path))  # pyright: ignore[reportPrivateUsage]
    try:
        await entered.wait()
        await asyncio.sleep(0.2)  # allow output to fill the pipe before ownership is acknowledged
        task.cancel()
        assert ready is not None
        ready.touch()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(task), 5)
        assert process.returncode is not None
        assert not list(tmp_path.glob("agentnave-*"))
    finally:
        if process.returncode is None:
            process.kill()
        await process.communicate()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group grace cleanup")
@pytest.mark.real_exit_tail
@pytest.mark.asyncio
async def test_terminate_process_tree_stops_early_when_cli_exits_on_sigterm(
    tmp_path: Path,
) -> None:
    assert processes._EXIT_TAIL_SECONDS == 0.2  # pyright: ignore[reportPrivateUsage]
    cli = write_fake_cli(
        tmp_path,
        "fake-cli",
        "import time\nprint('ready', flush=True)\ntime.sleep(60)\n",
    )
    supervised = await processes.spawn_process((str(cli),), tmp_path)
    try:
        assert supervised.process.stdout is not None
        assert await asyncio.wait_for(supervised.process.stdout.readline(), 5) == b"ready\n"
        started = time.monotonic()
        await processes.terminate_process_tree(
            supervised.process, grace_seconds=5.0, completion=supervised.completion
        )
        elapsed = time.monotonic() - started
        assert 0.18 <= elapsed < 2.0
        assert supervised.process.returncode is not None
        assert supervised.completion.done()
    finally:
        await processes.terminate_process_tree(
            supervised.process, grace_seconds=0.01, completion=supervised.completion
        )
        await asyncio.gather(supervised.completion, return_exceptions=True)


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group grace cleanup")
@pytest.mark.asyncio
async def test_terminate_process_tree_waits_grace_and_sigkills_sigterm_ignoring_grandchild(
    tmp_path: Path,
) -> None:
    grandchild_code = (
        "import os, signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "print(os.getpid(), flush=True)\n"
        "time.sleep(60)\n"
    )
    cli = write_fake_cli(
        tmp_path,
        "fake-cli",
        (
            "import signal, subprocess, sys\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            f"child = subprocess.Popen([sys.executable, '-c', {grandchild_code!r}])\n"
            "raise SystemExit(child.wait())\n"
        ),
    )
    supervised = await processes.spawn_process((str(cli),), tmp_path)
    grandchild_pid: int | None = None
    try:
        assert supervised.process.stdout is not None
        line = await asyncio.wait_for(supervised.process.stdout.readline(), 5)
        grandchild_pid = int(line.decode().strip())
        started = time.monotonic()
        await processes.terminate_process_tree(
            supervised.process, grace_seconds=0.5, completion=supervised.completion
        )
        elapsed = time.monotonic() - started
        assert 0.45 <= elapsed < 3.0
        assert supervised.process.returncode is not None
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            try:
                os.kill(grandchild_pid, 0)
            except ProcessLookupError:
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail(f"grandchild {grandchild_pid} survived SIGKILL")
    finally:
        if grandchild_pid is not None and sys.platform != "win32":
            with suppress(ProcessLookupError):
                os.kill(grandchild_pid, signal.SIGKILL)
        await processes.terminate_process_tree(
            supervised.process, grace_seconds=0.01, completion=supervised.completion
        )
        await asyncio.gather(supervised.completion, return_exceptions=True)


@pytest.mark.skipif(os.name != "posix", reason="POSIX supervisor")
def test_supervisor_does_not_launch_the_provider_for_a_dead_server(tmp_path: Path) -> None:
    marker = tmp_path / "launched"
    provider = (sys.executable, "-c", f"open({str(marker)!r}, 'w').close()")
    read, write = os.pipe()
    try:
        ran = subprocess.run(
            [sys.executable, "-I", supervisor.__file__, str(write), *provider],
            pass_fds=(write,),
            # Any other process: the supervisor was adopted before it could look.
            env={**os.environ, "AGENTNAVE_SERVER_PID": str(os.getppid())},
            timeout=10,
        )
    finally:
        os.close(read)
        os.close(write)
    assert ran.returncode == 0
    assert not marker.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX supervisor")
@pytest.mark.parametrize(
    ("argv", "wait"),
    [
        ((sys.executable, "-c", "import time; time.sleep(60)"), ""),
        (("/missing/cli",), "await spawned.completion"),
    ],
    ids=["before-launch", "after-launch-failed"],
)
def test_supervisor_group_ends_with_its_server(
    tmp_path: Path, argv: tuple[str, ...], wait: str
) -> None:
    assert sys.platform != "win32"
    server = (
        "import asyncio, os\n"
        "from pathlib import Path\n"
        "from agentnave import processes\n"
        "async def main():\n"
        f"    spawned = await processes.spawn_process({argv!r}, Path({str(tmp_path)!r}))\n"
        "    print(spawned.process.pid, flush=True)\n"
        f"    {wait}\n"
        "    os._exit(0)\n"
        "asyncio.run(main())\n"
    )
    ran = subprocess.run(
        [sys.executable, "-c", server], stdout=subprocess.PIPE, text=True, check=True, timeout=20
    )
    group = int(ran.stdout)
    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                os.killpg(group, 0)
            except ProcessLookupError:
                break
            except PermissionError:
                pass  # macOS: ended, not reaped yet
            assert time.monotonic() < deadline, "supervisor group outlived its dead server"
            time.sleep(0.1)
    finally:
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(group, signal.SIGKILL)


def test_supervisor_status_to_a_killed_server_does_not_stop_the_supervisor() -> None:
    # The server was SIGKILLed: its end of the status pipe is gone. The supervisor must go on
    # to end the process group instead of dying on the write.
    read, write = os.pipe()
    os.close(read)
    supervisor._write_status(write, {"kind": "exit", "returncode": 0})  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(OSError):
        os.close(write)  # already closed by the call
