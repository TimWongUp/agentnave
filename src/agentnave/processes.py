# pyright cannot resolve the Windows-only `winreg` module on the Linux/macOS CI; the registry
# lookup below is the only place it is used, and its unchecked values are narrowed by hand.
# pyright: reportAttributeAccessIssue=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportMissingImports=false
"""Platform subprocess supervision and process-tree cleanup."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from agentnave.adapters.base import provider_bin_dirs
from agentnave.host import NATIVE_SESSION_ENV
from agentnave.t3_env import t3_injected_env
from agentnave.temp_dir import sanitize_temp_env, usable_temp_dir
from agentnave.windows_supervisor import server_identity
from agentnave.worker_env import without_worker_channel


@dataclass(frozen=True, slots=True)
class ProviderCompletion:
    kind: str
    returncode: int | None = None
    message: str | None = None


@dataclass(frozen=True, slots=True)
class SupervisedProcess:
    process: asyncio.subprocess.Process
    completion: asyncio.Task[ProviderCompletion]


async def spawn_process(
    argv: tuple[str, ...],
    cwd: Path,
    *,
    unset_env: tuple[str, ...] = (),
    extra_env: dict[str, str] | None = None,
) -> SupervisedProcess:
    if os.name == "nt":
        return await _spawn_windows_process(argv, cwd, unset_env=unset_env, extra_env=extra_env)
    if os.name != "posix":
        raise OSError(f"AgentNave does not support process supervision on {os.name}")
    status_read, status_write = os.pipe()
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            str(Path(__file__).with_name("supervisor.py")),
            str(status_write),
            *argv,
            cwd=cwd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            pass_fds=(status_write,),
            env={
                **provider_environment(argv, unset_env=unset_env),
                **(extra_env or {}),
                "AGENTNAVE_SERVER_PID": str(os.getpid()),
            },
        )
    except BaseException:
        os.close(status_read)
        raise
    finally:
        os.close(status_write)
    completion = asyncio.create_task(_read_completion(status_read))
    return SupervisedProcess(process, completion)


# Claude Code withholds these from its own children, MCP servers included, so a subagent's
# login would otherwise depend on which host started the service (ADR-0058).
WITHHELD_CREDENTIALS = ("CLAUDE_CODE_OAUTH_TOKEN",)
# Outer terminal-pane wrappers (herdr) and T3 Code sessions export bindings that nested CLIs must
# not inherit (ADR-0114, ADR-0121). The server itself keeps reading T3CODE_HOME from os.environ.
STRIP_ENV_PREFIXES = ("HERDR_", "T3CODE_", "T3_ACP_MCP_")
# Electron hosts set this for their own helpers; an Electron-based CLI would then run as Node.
ELECTRON_ENV = "ELECTRON_RUN_AS_NODE"
INHERITED_HOST_ENV = (
    "AGENTNAVE_HOST",
    "AGENTNAVE_HOST_APP",
    "AGENTNAVE_HOST_SESSION_ID",
    "AGENTNAVE_EXCLUDED_PROVIDERS",
    "AGENTNAVE_MANAGER_SESSION",
    "AGENTNAVE_MANAGER_STARTED_AT",
    "AGENTNAVE_TRAY_PRIVATE_CLIENT",
)


def provider_environment(
    argv: tuple[str, ...], *, unset_env: tuple[str, ...] = ()
) -> dict[str, str]:
    """Inherited environment with PATH completed for the provider only.

    Hosts may pass a minimal PATH; `#!/usr/bin/env node` style CLIs then fail even
    when their absolute path was found. Put the executable's directory first, then the
    inherited PATH (so the host's toolchain choice wins), then the existing common
    install directories.
    """
    env = without_worker_channel(os.environ)
    # Judged on the untouched copy: GEMINI_HOME's origin depends on markers removed with it.
    for name in t3_injected_env(env):
        env.pop(name, None)
    # The boss's identity stays with the boss: a provider's own MCP entry, or its own
    # ancestry, names the host its relay serves (ADR-0096).
    for name in INHERITED_HOST_ENV:
        env.pop(name, None)
    # WorkBuddy/CodeBuddy set these to their own live HTTP listener. A nested CLI
    # must choose its own address, as their native nested-CLI launcher also does.
    env.pop("SERVER__PORT", None)
    env.pop("SERVER__HOST", None)
    for name in (*NATIVE_SESSION_ENV.values(), *WITHHELD_CREDENTIALS, *unset_env):
        env.pop(name, None)
    for name in [
        key
        for key in env
        if (folded := key.upper() if os.name == "nt" else key).startswith(STRIP_ENV_PREFIXES)
        or folded == ELECTRON_ENV
    ]:
        env.pop(name, None)
    # A host may have deleted the temp directory it handed down; Node CLIs then fail with ENOENT.
    sanitize_temp_env(env)
    # A provider may load global MCP entries too; those relays are not boss connections.
    env["AGENTNAVE_DISPATCHED"] = "1"
    if os.name == "nt":
        env.update(_system_proxy(env))
        return env
    inherited = [entry for entry in env.get("PATH", "").split(os.pathsep) if entry]
    leading = [os.path.dirname(argv[0])] if argv and os.path.isabs(argv[0]) else []
    path: list[str] = []
    for entry in (*leading, *inherited, *provider_bin_dirs()):
        if entry not in path:
            path.append(entry)
    env["PATH"] = os.pathsep.join(path)
    return env


def _system_proxy(env: dict[str, str]) -> dict[str, str]:
    """The Windows system proxy, for CLIs that only read `HTTPS_PROXY`.

    Windows keeps its proxy in the registry, where only WinINET clients look. Go and Node
    CLIs connect directly instead and then wait out a network timeout: Antigravity lists no
    models at all behind a proxy until these variables are set.
    """
    if any(name in env for name in ("HTTPS_PROXY", "https_proxy")):
        return {}
    try:
        # `winreg` only exists on Windows; pyright on the Linux/macOS CI cannot resolve it, so
        # this block carries its own ignores rather than relaxing the file's type checks.
        import winreg  # pyright: ignore[reportMissingImports]

        key = winreg.OpenKey(  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
            winreg.HKEY_CURRENT_USER,  # pyright: ignore[reportAttributeAccessIssue]
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        )
        with key:
            enabled = winreg.QueryValueEx(key, "ProxyEnable")[0]  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
            if not enabled:
                return {}
            server = winreg.QueryValueEx(key, "ProxyServer")[0]  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
    except OSError:
        return {}
    if not isinstance(server, str) or not server:
        return {}
    parts = dict(part.split("=", 1) for part in server.split(";") if "=" in part)
    entry = parts.get("https") or parts.get("http") or server.split(";")[0]
    if "://" not in entry:
        entry = f"http://{entry}"
    return {"HTTPS_PROXY": entry, "HTTP_PROXY": entry}


_EXIT_TAIL_SECONDS = 0.2


def _reader_gone(completion: asyncio.Future[ProviderCompletion]) -> bool:
    """A cancelled or failed status reader carries no exit signal, so it must not cut the grace."""
    return completion.done() and (completion.cancelled() or completion.exception() is not None)


async def terminate_process_tree(
    process: asyncio.subprocess.Process,
    grace_seconds: float = 2.0,
    *,
    completion: asyncio.Future[ProviderCompletion] | None = None,
) -> None:
    """Terminate a provider tree through its platform supervisor."""
    # On POSIX, if the supervisor itself died abnormally (supervision_lost), asyncio may already
    # have reaped it and set returncode while its process group still holds live children.
    supervisor_lost = (
        os.name != "nt"
        and completion is not None
        and completion.done()
        and not _reader_gone(completion)
        and completion.result().kind == "supervisor_error"
    )
    if process.returncode is not None and not supervisor_lost:
        return
    if os.name == "nt":
        # Terminating the supervisor closes its kill-on-close Job Object. Windows
        # has no portable graceful tree signal equivalent to POSIX SIGTERM.
        process.terminate()
        await process.wait()
        return
    kill_errors: tuple[type[OSError], ...] = (
        (ProcessLookupError, PermissionError) if supervisor_lost else (ProcessLookupError,)
    )
    process_group = process.pid
    try:
        os.killpg(process_group, signal.SIGTERM)
    except kill_errors:
        await process.wait()
        return
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, grace_seconds)
    if completion is not None and not completion.done():
        await asyncio.wait({completion}, timeout=grace_seconds)
    if completion is not None and completion.done() and not _reader_gone(completion):
        await asyncio.sleep(min(_EXIT_TAIL_SECONDS, max(0.0, grace_seconds)))
    else:
        # No delivered exit (no reader, reader gone, or timeout): use the rest of the grace.
        await asyncio.sleep(max(0.0, deadline - loop.time()))
    with suppress(*kill_errors):
        os.killpg(process_group, signal.SIGKILL)
    if supervisor_lost:
        # The supervisor was already reaped before this sweep, so process.wait() returns
        # immediately; wait briefly until the kernel confirms the killed group is gone.
        kill_deadline = loop.time() + 1.0
        while loop.time() < kill_deadline:
            try:
                os.killpg(process_group, 0)
            except (ProcessLookupError, PermissionError):
                break
            await asyncio.sleep(0.01)
    await process.wait()


async def _spawn_windows_process(
    argv: tuple[str, ...],
    cwd: Path,
    *,
    unset_env: tuple[str, ...] = (),
    extra_env: dict[str, str] | None = None,
) -> SupervisedProcess:
    status_fd, status_name = tempfile.mkstemp(
        prefix="agentnave-", suffix=".json", dir=usable_temp_dir()
    )
    os.close(status_fd)
    status_path = Path(status_name)
    ready_fd, ready_name = tempfile.mkstemp(
        prefix="agentnave-", suffix=".ready", dir=usable_temp_dir()
    )
    os.close(ready_fd)
    ready_path = Path(ready_name)
    ready_path.unlink()
    try:
        process = await asyncio.create_subprocess_exec(
            # This stdlib-only helper needs a real process, not a venv redirector
            # whose PID would hide the supervisor from termination and parent waits.
            getattr(sys, "_base_executable", None) or sys.executable,
            "-I",
            str(Path(__file__).with_name("windows_supervisor.py")),
            str(status_path),
            str(ready_path),
            str(os.getpid()),
            str(server_identity()),
            *argv,
            cwd=cwd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={**provider_environment(argv, unset_env=unset_env), **(extra_env or {})},
        )
    except BaseException:
        status_path.unlink(missing_ok=True)
        ready_path.unlink(missing_ok=True)
        raise
    completion = asyncio.create_task(_read_windows_completion(process, status_path))
    try:
        await _wait_windows_supervisor_ready(process, ready_path)
        return SupervisedProcess(process, completion)
    except BaseException:
        cleanup = asyncio.create_task(_cancel_windows_startup(process, completion, ready_path))
        # A second cancellation must not abandon ownership before Job assignment.
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                continue
        cleanup.result()
        raise
    finally:
        # The supervisor may not have closed the marker yet. Leaving an empty file behind is
        # harmless; raising here would abandon the provider that has just started.
        with suppress(PermissionError):
            ready_path.unlink(missing_ok=True)


async def _cancel_windows_startup(
    process: asyncio.subprocess.Process,
    completion: asyncio.Task[ProviderCompletion],
    ready_path: Path,
) -> None:
    # The provider may still be suspended outside its Job. Wait for ownership first.
    await _wait_windows_supervisor_ready(process, ready_path)
    if process.returncode is None:
        with suppress(ProcessLookupError):
            process.terminate()
    if process.stdin is not None:
        process.stdin.close()
    await asyncio.gather(
        completion,
        _discard_output(process.stdout),
        _discard_output(process.stderr),
        return_exceptions=True,
    )


async def _discard_output(stream: asyncio.StreamReader | None) -> None:
    if stream is not None:
        while await stream.read(65_536):
            pass


async def _wait_windows_supervisor_ready(
    process: asyncio.subprocess.Process, ready_path: Path
) -> None:
    """Do not expose the supervisor until its provider belongs to the Job Object."""
    while process.returncode is None and not ready_path.exists():
        await asyncio.sleep(0.01)


async def _read_windows_completion(
    process: asyncio.subprocess.Process, status_path: Path
) -> ProviderCompletion:
    try:
        await process.wait()
        try:
            data = status_path.read_bytes()
        except OSError:
            return ProviderCompletion(
                "supervisor_error", message="failed to read supervisor status"
            )
        if len(data) > 16_384:
            return ProviderCompletion("supervisor_error", message="status message too large")
        return _parse_completion(bytearray(data))
    finally:
        status_path.unlink(missing_ok=True)


async def _read_completion(status_fd: int) -> ProviderCompletion:
    loop = asyncio.get_running_loop()
    data = bytearray()
    completion: asyncio.Future[ProviderCompletion] = loop.create_future()
    reader_registered = False

    def finish(result: ProviderCompletion) -> None:
        if completion.done():
            return
        loop.remove_reader(status_fd)
        completion.set_result(result)

    def read_ready() -> None:
        try:
            chunk = os.read(status_fd, 4096)
        except BlockingIOError:
            return
        except OSError:
            finish(
                ProviderCompletion("supervisor_error", message="failed to read supervisor status")
            )
            return
        if chunk:
            data.extend(chunk)
            if len(data) > 16_384:
                finish(ProviderCompletion("supervisor_error", message="status message too large"))
            elif b"\n" in data:
                finish(_parse_completion(data))
            return
        finish(_parse_completion(data))

    try:
        os.set_blocking(status_fd, False)
        loop.add_reader(status_fd, read_ready)
        reader_registered = True
        return await completion
    finally:
        if reader_registered:
            loop.remove_reader(status_fd)
        os.close(status_fd)


def _parse_completion(data: bytearray) -> ProviderCompletion:
    if not data:
        return ProviderCompletion("supervisor_error", message="supervisor exited without status")
    try:
        raw = cast(object, json.loads(bytes(data).split(b"\n", 1)[0]))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return ProviderCompletion("supervisor_error", message="invalid supervisor status")
    if not isinstance(raw, dict):
        return ProviderCompletion("supervisor_error", message="invalid supervisor status")
    payload = cast(dict[object, object], raw)
    kind = payload.get("kind")
    returncode = payload.get("returncode")
    message = payload.get("message")
    return ProviderCompletion(
        kind if isinstance(kind, str) else "supervisor_error",
        returncode if isinstance(returncode, int) else None,
        message if isinstance(message, str) else None,
    )
