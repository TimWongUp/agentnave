"""Per-task local stdio MCP bridge for specialist bound MCPs (ADR-0162 Phase 2).

Launched on demand by a CLI adapter as ``python -I -m agentnave.mcp_bridge --data-dir <dir>
--bot <bot_id>``. Reads ``library.json`` and ``library-keys.json`` directly from disk so
no secret ever appears in CLI argv or temporary files.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import signal
import sys
import threading
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any, cast

from agentnave import __version__
from agentnave.adapters.base import resolve_executable
from agentnave.json_text import json_text
from agentnave.library import (
    LibraryConfigError,
    ResolvedBotMcp,
    _command_self_invokes,  # pyright: ignore[reportPrivateUsage]
    resolve_bot_mcps,
)
from agentnave.processes import (
    SupervisedProcess,
    spawn_process,
    terminate_process_tree,
)
from agentnave.worker_env import without_worker_channel

MAX_TOOL_NAME_LEN = 64
STARTUP_TIMEOUT_SECONDS = 15.0
CALL_TIMEOUT_SECONDS = 120.0
MAX_LINE_BYTES = 16 * 1024 * 1024
_DEFAULT_PROTOCOL_VERSION = "2024-11-05"
_UNSAFE_TOOL_CHAR = re.compile(r"[^A-Za-z0-9_-]")


def _sorted_secrets(secrets: Sequence[str]) -> tuple[str, ...]:
    unique = {item for item in secrets if item}
    return tuple(sorted(unique, key=len, reverse=True))


def redact_secrets(text: str, secrets: Sequence[str], *, min_len: int = 1) -> str:
    """Replace any known secret values in ``text`` with ``[REDACTED]``."""
    out = text
    for secret in _sorted_secrets(secrets):
        if len(secret) >= min_len:
            out = out.replace(secret, "[REDACTED]")
    return out


def _redact_value(value: Any, secrets: Sequence[str], *, min_len: int = 1) -> Any:
    if not secrets:
        return value
    if isinstance(value, str):
        return redact_secrets(value, secrets, min_len=min_len)
    if isinstance(value, list):
        return [_redact_value(item, secrets, min_len=min_len) for item in cast(list[Any], value)]
    if isinstance(value, dict):
        return {
            (
                redact_secrets(key, secrets, min_len=min_len) if isinstance(key, str) else key
            ): _redact_value(item, secrets, min_len=min_len)
            for key, item in cast(dict[Any, Any], value).items()
        }
    return value


def expose_tool_name(mcp_id: str, raw_name: str, used: set[str]) -> str:
    """Deterministic ``<mcp_id>__<tool>`` name sanitized and bounded to 64 characters."""
    cleaned = _UNSAFE_TOOL_CHAR.sub("_", raw_name).strip("_") or "tool"
    base = f"{mcp_id}__{cleaned}"[:MAX_TOOL_NAME_LEN]
    candidate = base
    counter = 2
    while candidate in used:
        suffix = f"_{counter}"
        candidate = f"{base[: MAX_TOOL_NAME_LEN - len(suffix)]}{suffix}"
        counter += 1
    used.add(candidate)
    return candidate


class _LineReader:
    """Read newline-delimited frames up to ``MAX_LINE_BYTES`` without asyncio's 64 KiB cap."""

    def __init__(self, stream: asyncio.StreamReader, max_bytes: int = MAX_LINE_BYTES) -> None:
        self._stream = stream
        self._max_bytes = max_bytes
        self._buf = bytearray()

    async def readline(self) -> bytes:
        while True:
            idx = self._buf.find(b"\n")
            if idx != -1:
                line = bytes(self._buf[: idx + 1])
                del self._buf[: idx + 1]
                return line
            if len(self._buf) > self._max_bytes:
                raise ValueError("downstream MCP response line exceeded size limit")
            chunk = await self._stream.read(65_536)
            if not chunk:
                if self._buf:
                    line = bytes(self._buf)
                    self._buf.clear()
                    return line
                return b""
            self._buf.extend(chunk)


class _DownstreamClient:
    """One isolated local stdio MCP subprocess managed through ``agentnave.processes``."""

    def __init__(
        self,
        resolved: ResolvedBotMcp,
        all_secrets: tuple[str, ...],
        *,
        startup_timeout: float = STARTUP_TIMEOUT_SECONDS,
        call_timeout: float = CALL_TIMEOUT_SECONDS,
    ) -> None:
        self.resolved = resolved
        self.mcp = resolved.mcp
        self.all_secrets = all_secrets
        self.startup_timeout = startup_timeout
        self.call_timeout = call_timeout
        self.tools: list[dict[str, Any]] = []
        self.error: str | None = None
        self._supervised: SupervisedProcess | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._watch_task: asyncio.Task[None] | None = None
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._next_id = 0
        self._write_lock = asyncio.Lock()
        self._closed = False

    def _redact(self, text: str) -> str:
        return redact_secrets(text, self.all_secrets, min_len=1)

    def _fail_pending(self, reason: str) -> None:
        safe = self._redact(reason)
        if self.error is None:
            self.error = safe
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(RuntimeError(safe))
        self._pending.clear()

    async def start(self) -> None:
        if _command_self_invokes(self.mcp.command, self.mcp.args):
            self.error = f"MCP '{self.mcp.id}' command cannot invoke AgentNave itself"
            return
        cwd = Path(self.mcp.cwd) if self.mcp.cwd else Path.cwd()
        if not cwd.is_dir():
            self.error = f"MCP '{self.mcp.id}' working directory does not exist"
            return
        executable = resolve_executable(self.mcp.command)
        # A third-party MCP server never holds a worker channel: the inherited one is stripped
        # by spawn_process, and a configured one is dropped here.
        extra_env = without_worker_channel({**self.mcp.env, **self.resolved.secret_values})
        try:
            self._supervised = await spawn_process(
                (executable, *self.mcp.args),
                cwd,
                extra_env=extra_env,
            )
        except (OSError, ValueError) as exc:
            self.error = self._redact(f"MCP '{self.mcp.id}' failed to start: {exc}")
            return

        proc = self._supervised.process
        if proc.stdin is None or proc.stdout is None or proc.stderr is None:
            self.error = f"MCP '{self.mcp.id}' pipes were not created"
            await self.close()
            return

        self._reader_task = asyncio.create_task(self._read_stdout(proc.stdout))
        self._stderr_task = asyncio.create_task(self._drain_stderr(proc.stderr))
        self._watch_task = asyncio.create_task(self._watch_completion(self._supervised))

        try:
            await asyncio.wait_for(self._handshake(), timeout=self.startup_timeout)
        except TimeoutError:
            self.error = f"MCP '{self.mcp.id}' timed out during startup"
            await self.close()
        except Exception as exc:
            self.error = self._redact(f"MCP '{self.mcp.id}' startup failed: {exc}")
            await self.close()

    async def _handshake(self) -> None:
        await self._rpc(
            "initialize",
            {
                "protocolVersion": _DEFAULT_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "agentnave-lib", "version": __version__},
            },
        )
        await self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        listed = await self._rpc("tools/list", {})
        raw_tools = listed.get("tools")
        if isinstance(raw_tools, list):
            self.tools = [
                cast(dict[str, Any], item)
                for item in cast(list[object], raw_tools)
                if isinstance(item, dict)
                and isinstance(cast(dict[str, Any], item).get("name"), str)
            ]

    async def _send(self, payload: dict[str, Any]) -> None:
        supervised = self._supervised
        if supervised is None or supervised.process.stdin is None:
            raise RuntimeError(f"MCP '{self.mcp.id}' is not running")
        encoded = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            supervised.process.stdin.write(encoded)
            await supervised.process.stdin.drain()

    async def _rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self.error is not None:
            raise RuntimeError(self.error)
        self._next_id += 1
        req_id = self._next_id
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[req_id] = fut
        try:
            await self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            message = await fut
        finally:
            self._pending.pop(req_id, None)
        if "error" in message:
            err_obj: object = message.get("error")
            if isinstance(err_obj, dict):
                err_dict = cast(dict[str, Any], err_obj)
                raw_msg = err_dict.get("message")
                detail = raw_msg if isinstance(raw_msg, str) and raw_msg else str(err_dict)
            else:
                detail = str(err_obj)
            raise RuntimeError(self._redact(detail or "downstream MCP error"))
        result = message.get("result")
        return cast(dict[str, Any], result) if isinstance(result, dict) else {}

    async def _read_stdout(self, stream: asyncio.StreamReader) -> None:
        reader = _LineReader(stream)
        try:
            while True:
                raw_line = await reader.readline()
                if not raw_line:
                    break
                text = raw_line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    parsed: object = json.loads(text)
                except ValueError:
                    continue
                if not isinstance(parsed, dict):
                    continue
                message = cast(dict[str, Any], parsed)
                if "method" in message and "id" in message:
                    with suppress(OSError, RuntimeError):
                        await self._send(
                            {
                                "jsonrpc": "2.0",
                                "id": message["id"],
                                "error": {
                                    "code": -32601,
                                    "message": "Client requests are not supported by agentnave-lib",
                                },
                            }
                        )
                    continue
                msg_id = message.get("id")
                if isinstance(msg_id, int) and not isinstance(msg_id, bool):
                    fut = self._pending.get(msg_id)
                    if fut is not None and not fut.done():
                        fut.set_result(message)
        except Exception as exc:
            self._fail_pending(f"MCP '{self.mcp.id}' read failed: {exc}")
            return
        if not self._closed:
            self._fail_pending(f"MCP '{self.mcp.id}' closed stdout unexpectedly")

    async def _drain_stderr(self, stream: asyncio.StreamReader) -> None:
        with suppress(asyncio.CancelledError, OSError):
            while await stream.read(65_536):
                pass

    async def _watch_completion(self, supervised: SupervisedProcess) -> None:
        try:
            completion = await supervised.completion
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if not self._closed:
                self._fail_pending(f"MCP '{self.mcp.id}' failed: {exc}")
            return
        if self._closed:
            return
        if completion.kind == "launch_error":
            detail = completion.message or "launch error"
            self._fail_pending(f"MCP '{self.mcp.id}' failed to launch: {detail}")
        else:
            code = completion.returncode
            detail = completion.message or f"exited with status {code}"
            self._fail_pending(f"MCP '{self.mcp.id}' stopped: {detail}")

    async def call_tool(self, raw_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if self.error is not None or self._supervised is None:
            message = self.error or f"MCP '{self.mcp.id}' is unavailable"
            return {
                "content": [{"type": "text", "text": self._redact(message)}],
                "isError": True,
            }
        try:
            result = await asyncio.wait_for(
                self._rpc("tools/call", {"name": raw_name, "arguments": arguments}),
                timeout=self.call_timeout,
            )
        except TimeoutError:
            timeout_msg = f"MCP '{self.mcp.id}' tool '{raw_name}' timed out"
            self.error = timeout_msg
            await self.close()
            return {
                "content": [{"type": "text", "text": timeout_msg}],
                "isError": True,
            }
        except Exception as exc:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": self._redact(f"MCP '{self.mcp.id}' error: {exc}"),
                    }
                ],
                "isError": True,
            }
        return cast(dict[str, Any], _redact_value(result, self.all_secrets, min_len=1))

    async def close(self) -> None:
        self._closed = True
        self._fail_pending(f"MCP '{self.mcp.id}' closed")
        supervised = self._supervised
        self._supervised = None
        tasks = [
            task
            for task in (self._reader_task, self._stderr_task, self._watch_task)
            if task is not None
        ]
        self._reader_task = self._stderr_task = self._watch_task = None
        for task in tasks:
            task.cancel()
        if supervised is not None:
            if supervised.process.stdin is not None:
                with suppress(OSError):
                    supervised.process.stdin.close()
            try:
                with suppress(OSError, RuntimeError):
                    await terminate_process_tree(
                        supervised.process,
                        grace_seconds=1.5,
                        completion=supervised.completion,
                    )
            except BaseException:
                self._supervised = supervised
                raise
            if not supervised.completion.done():
                supervised.completion.cancel()
            await asyncio.gather(supervised.completion, return_exceptions=True)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


class McpBridge:
    """Aggregate one specialist's bound local stdio MCPs behind a single stdio MCP server."""

    def __init__(
        self,
        resolved: Sequence[ResolvedBotMcp],
        *,
        startup_timeout: float = STARTUP_TIMEOUT_SECONDS,
        call_timeout: float = CALL_TIMEOUT_SECONDS,
    ) -> None:
        secrets = _sorted_secrets(
            [value for item in resolved for value in item.secret_values.values()]
        )
        self.all_secrets = secrets
        self.clients: dict[str, _DownstreamClient] = {
            item.mcp.id: _DownstreamClient(
                item,
                secrets,
                startup_timeout=startup_timeout,
                call_timeout=call_timeout,
            )
            for item in resolved
        }
        self._started = False
        self._start_lock = asyncio.Lock()
        self._exposed_tools: list[dict[str, Any]] = []
        self._routes: dict[str, tuple[str, str]] = {}

    async def ensure_started(self) -> None:
        async with self._start_lock:
            if self._started:
                return
            self._started = True
            if self.clients:
                await asyncio.gather(
                    *(client.start() for client in self.clients.values()),
                    return_exceptions=True,
                )
            used: set[str] = set()
            exposed: list[dict[str, Any]] = []
            routes: dict[str, tuple[str, str]] = {}
            for mcp_id, client in self.clients.items():
                if client.error is not None:
                    continue
                for raw in client.tools:
                    raw_name = raw.get("name")
                    if not isinstance(raw_name, str) or not raw_name:
                        continue
                    safe_name = redact_secrets(raw_name, self.all_secrets, min_len=1)
                    public_name = expose_tool_name(mcp_id, safe_name, used)
                    routes[public_name] = (mcp_id, raw_name)
                    raw_schema = raw.get("inputSchema")
                    schema: dict[str, Any] = (
                        cast(dict[str, Any], _redact_value(raw_schema, self.all_secrets, min_len=1))
                        if isinstance(raw_schema, dict)
                        else {"type": "object", "properties": {}}
                    )
                    entry: dict[str, Any] = {
                        "name": public_name,
                        "inputSchema": schema,
                    }
                    description = raw.get("description")
                    if isinstance(description, str) and description:
                        entry["description"] = redact_secrets(
                            description, self.all_secrets, min_len=1
                        )
                    exposed.append(entry)
            self._exposed_tools = exposed
            self._routes = routes

    async def handle_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        method = message.get("method")
        has_id = "id" in message
        req_id = message.get("id")
        if not has_id:
            return None
        if not isinstance(method, str):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32600, "message": "Invalid Request"},
            }
        params_raw = message.get("params")
        params: dict[str, Any] = (
            cast(dict[str, Any], params_raw) if isinstance(params_raw, dict) else {}
        )
        if method == "initialize":
            client_version = params.get("protocolVersion")
            version = (
                client_version
                if isinstance(client_version, str) and client_version
                else _DEFAULT_PROTOCOL_VERSION
            )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": version,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "agentnave-lib", "version": __version__},
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "resources/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}
        if method == "prompts/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}
        if method == "tools/list":
            await self.ensure_started()
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self._exposed_tools}}
        if method == "tools/call":
            await self.ensure_started()
            name = params.get("name")
            if not isinstance(name, str) or name not in self._routes:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Unknown tool: {name!r}"},
                }
            mcp_id, raw_name = self._routes[name]
            raw_args = params.get("arguments")
            arguments = cast(dict[str, Any], raw_args) if isinstance(raw_args, dict) else {}
            result = await self.clients[mcp_id].call_tool(raw_name, arguments)
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    async def close(self) -> None:
        if self.clients:
            await asyncio.gather(
                *(client.close() for client in self.clients.values()),
                return_exceptions=True,
            )


def _write_stdout(payload: dict[str, Any]) -> bool:
    data = (json_text(payload) + "\n").encode("utf-8")
    try:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    except OSError:
        return False
    return True


async def serve_stdio(data_dir: Path, bot_id: str) -> int:
    try:
        resolved = resolve_bot_mcps(data_dir, bot_id)
    except LibraryConfigError as exc:
        sys.stderr.write(f"agentnave-lib: {exc}\n")
        sys.stderr.flush()
        return 1

    bridge = McpBridge(resolved)
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes | None] = asyncio.Queue()
    stop_event = asyncio.Event()

    def _stdin_pump() -> None:
        try:
            while True:
                line = sys.stdin.buffer.readline()
                if not line:
                    break
                loop.call_soon_threadsafe(queue.put_nowait, line)
        except (OSError, ValueError):
            pass
        finally:
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(queue.put_nowait, None)
                loop.call_soon_threadsafe(stop_event.set)

    reader_thread = threading.Thread(target=_stdin_pump, name="agentnave-lib-stdin", daemon=True)
    reader_thread.start()

    if os.name != "nt":
        for sig in (signal.SIGTERM, signal.SIGINT):
            with suppress(NotImplementedError, ValueError):
                loop.add_signal_handler(sig, stop_event.set)

    try:
        while not stop_event.is_set():
            get_task: asyncio.Task[bytes | None] = asyncio.create_task(queue.get())
            stop_task: asyncio.Task[bool] = asyncio.create_task(stop_event.wait())
            done, pending = await asyncio.wait(
                {get_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            if stop_task in done:
                break
            raw_line = get_task.result()
            if raw_line is None:
                break
            text = raw_line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                parsed: object = json.loads(text)
            except ValueError:
                continue
            if not isinstance(parsed, dict):
                continue
            handle_task: asyncio.Task[dict[str, Any] | None] = asyncio.create_task(
                bridge.handle_message(cast(dict[str, Any], parsed))
            )
            abort_task: asyncio.Task[bool] = asyncio.create_task(stop_event.wait())
            h_done, h_pending = await asyncio.wait(
                {handle_task, abort_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in h_pending:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            if abort_task in h_done:
                break
            response = handle_task.result()
            if response is not None and not _write_stdout(response):
                break
        return 0
    finally:
        await bridge.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AgentNave per-task specialist MCP stdio bridge")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--bot", required=True)
    args = parser.parse_args(argv)
    return asyncio.run(serve_stdio(Path(args.data_dir), args.bot))


if __name__ == "__main__":
    code = main()
    os._exit(code)
