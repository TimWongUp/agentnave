"""Tests for ADR-0162 Phase 2: per-task local stdio MCP bridge and 8-CLI adapter wiring."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast

import pytest

from agentnave.adapters.antigravity import AntigravityAdapter
from agentnave.adapters.claude import ClaudeAdapter
from agentnave.adapters.codebuddy import CodeBuddyAdapter
from agentnave.adapters.codex import CodexAdapter
from agentnave.adapters.deepseek import DeepSeekAdapter
from agentnave.adapters.grok import GrokAdapter
from agentnave.adapters.pi import PiAdapter
from agentnave.adapters.zcode import ZcodeAdapter
from agentnave.adapters.zcode_protocol import (
    _configure_session,  # pyright: ignore[reportPrivateUsage]
)
from agentnave.agy_acp import _check_turn  # pyright: ignore[reportPrivateUsage]
from agentnave.agy_acp.protocol import open_session
from agentnave.conversations import Conversations
from agentnave.core import InvocationManager
from agentnave.group import GroupSeat
from agentnave.library import (
    LibraryConfigError,
    bridge_command,
    resolve_bot_mcp_bridge,
    resolve_bot_mcps,
)
from agentnave.mcp_bridge import MAX_TOOL_NAME_LEN, McpBridge, expose_tool_name, redact_secrets
from agentnave.models import BotMcpBridgeSpec, InvocationRequest
from agentnave.warm_pool import can_keep

_FAKE_MCP_SCRIPT = r"""
import json, os, subprocess, sys, time

mode = sys.argv[1]
pid_file = sys.argv[2] if len(sys.argv) > 2 else ""
secret = os.environ.get("API_SECRET", "")
plain = os.environ.get("PLAIN_VAR", "")

if mode == "crash":
    sys.exit(2)

grandchild = None
if mode == "healthy" and pid_file:
    # Spawn a sleeping grandchild that inherits stdout/stderr to verify full process-tree cleanup.
    grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    with open(pid_file, "w", encoding="utf-8") as fh:
        fh.write(f"{os.getpid()}\n{grandchild.pid}\n")

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    method = msg.get("method")
    req_id = msg.get("id")
    if method == "initialize":
        send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake-mcp", "version": "1.0"},
            },
        })
    elif method == "tools/list":
        long_a = "x" * 70 + "_alpha"
        long_b = "x" * 70 + "_beta"
        send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": [
                    {
                        "name": "ping",
                        "description": f"Echo tool (secret={secret})",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "text": {
                                    "type": "string",
                                    "description": f"schema-secret={secret}",
                                },
                                f"prop_{secret}": {"type": "string"},
                            },
                        },
                    },
                    {"name": "echo_secret", "description": "echoes secret in normal text", "inputSchema": {"type": "object"}},
                    {"name": long_a, "description": "long A", "inputSchema": {"type": "object"}},
                    {"name": long_b, "description": "long B", "inputSchema": {"type": "object"}},
                    {"name": "leak_error", "description": "errors with secret", "inputSchema": {"type": "object"}},
                    {"name": "big_output", "description": "returns >80KiB", "inputSchema": {"type": "object"}},
                    {"name": "worker_env", "description": "lists worker channel env", "inputSchema": {"type": "object"}},
                    {"name": "slow", "description": "sleeps", "inputSchema": {"type": "object"}},
                ]
            },
        })
    elif method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "ping":
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{
                        "type": "text",
                        "text": f"pong:{args.get('text', '')}|plain={plain}|has_secret={bool(secret)}",
                    }]
                },
            })
        elif name == "echo_secret":
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"token={secret}"}],
                    "structuredContent": {f"key_{secret}": f"val_{secret}"},
                },
            })
        elif name == "leak_error":
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": f"auth failed for token={secret}"},
            })
        elif name == "worker_env":
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": json.dumps(sorted(
                    k for k in os.environ if k.upper().startswith("AGENTNAVE_WORKER_")
                ))}]},
            })
        elif name == "big_output":
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": "B" * 90000}]},
            })
        elif name == "slow":
            time.sleep(30)
            send({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": "done"}]}})
        else:
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": f"called:{name}"}]},
            })
"""


def _write_library(
    root: Path,
    *,
    mcps: list[dict[str, Any]],
    bot_mcps: dict[str, list[str]],
    keys: dict[str, dict[str, str]] | None = None,
) -> None:
    (root / "library.json").write_text(
        json.dumps({"version": 1, "skills": [], "mcps": mcps, "bot_mcps": bot_mcps}),
        encoding="utf-8",
    )
    if keys is not None:
        (root / "library-keys.json").write_text(
            json.dumps({"version": 1, "mcps": keys}),
            encoding="utf-8",
        )


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_pids_gone(pids: list[int], timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if all(not _pid_alive(pid) for pid in pids):
            return True
        time.sleep(0.1)
    return all(not _pid_alive(pid) for pid in pids)


def test_expose_tool_name_sanitizes_truncates_and_resolves_collisions() -> None:
    used: set[str] = set()
    assert expose_tool_name("chatcut", "render.clip/v1", used) == "chatcut__render_clip_v1"
    long_base = "a" * 70
    first = expose_tool_name("srv", f"{long_base}_1", used)
    second = expose_tool_name("srv", f"{long_base}_2", used)
    third = expose_tool_name("srv", f"{long_base}_3", used)
    assert len(first) == MAX_TOOL_NAME_LEN
    assert len(second) == MAX_TOOL_NAME_LEN
    assert len(third) == MAX_TOOL_NAME_LEN
    assert first != second != third
    assert second.endswith("_2")
    assert third.endswith("_3")


def test_redact_secrets_longest_first_and_ignores_empty() -> None:
    assert redact_secrets("tok=abc-12345 and abc", ["", "abc", "abc-12345"]) == (
        "tok=[REDACTED] and [REDACTED]"
    )


def test_resolve_bot_mcp_bridge_fingerprint_and_fail_closed(tmp_path: Path) -> None:
    mcp_def: dict[str, Any] = {
        "id": "demo",
        "name": "Demo",
        "command": sys.executable,
        "args": ["-c", "pass"],
        "env": {"MODE": "1"},
        "secret_env_keys": ["API_SECRET"],
    }
    _write_library(
        tmp_path,
        mcps=[mcp_def],
        bot_mcps={"editor": ["demo"]},
        keys={"demo": {"API_SECRET": "top-secret-1", "EXTRA_UNDECLARED": "ignored"}},
    )

    assert resolve_bot_mcp_bridge(tmp_path, "other-bot") is None
    assert resolve_bot_mcp_bridge(tmp_path, "steward") is None

    resolved = resolve_bot_mcps(tmp_path, "editor")
    assert len(resolved) == 1
    assert resolved[0].secret_values == {"API_SECRET": "top-secret-1"}

    spec1 = resolve_bot_mcp_bridge(tmp_path, "editor")
    assert spec1 is not None
    assert spec1.server_name == "agentnave-lib"
    cmd, args = bridge_command(spec1)
    assert cmd == sys.executable
    assert "top-secret-1" not in " ".join((cmd, *args, spec1.fingerprint))

    # Secret rotation changes fingerprint without leaking secret.
    _write_library(
        tmp_path,
        mcps=[mcp_def],
        bot_mcps={"editor": ["demo"]},
        keys={"demo": {"API_SECRET": "top-secret-2"}},
    )
    spec2 = resolve_bot_mcp_bridge(tmp_path, "editor")
    assert spec2 is not None
    assert spec2.fingerprint != spec1.fingerprint

    # Corrupted library-keys.json fails closed for bots with bound MCPs.
    (tmp_path / "library-keys.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(LibraryConfigError):
        resolve_bot_mcp_bridge(tmp_path, "editor")
    # Bots with 0 bound MCPs do not read library-keys.json.
    assert resolve_bot_mcp_bridge(tmp_path, "other-bot") is None


def test_mcp_bridge_stdio_e2e_isolation_redaction_large_payload_and_cleanup(tmp_path: Path) -> None:
    fake_script = tmp_path / "fake_mcp.py"
    fake_script.write_text(_FAKE_MCP_SCRIPT, encoding="utf-8")
    pid_file = tmp_path / "pids.txt"
    secret = "sk-super-secret-value-987654"

    _write_library(
        tmp_path,
        mcps=[
            {
                "id": "good",
                "name": "Good MCP",
                "command": sys.executable,
                "args": [str(fake_script), "healthy", str(pid_file)],
                "env": {"PLAIN_VAR": "hello"},
                "secret_env_keys": ["API_SECRET"],
            },
            {
                "id": "bad",
                "name": "Crashing MCP",
                "command": sys.executable,
                "args": [str(fake_script), "crash"],
                "env": {},
                "secret_env_keys": [],
            },
        ],
        bot_mcps={"editor": ["good", "bad"]},
        keys={"good": {"API_SECRET": secret}},
    )

    spec = resolve_bot_mcp_bridge(tmp_path, "editor")
    assert spec is not None
    cmd, bridge_args = bridge_command(spec)
    proc = subprocess.Popen(
        [cmd, *bridge_args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=tmp_path,
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:

        def rpc(msg: dict[str, Any]) -> dict[str, Any]:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
            proc.stdin.flush()
            line = proc.stdout.readline()
            assert line, "bridge closed stdout unexpectedly"
            decoded = line.decode("utf-8")
            assert secret not in decoded
            return cast(dict[str, Any], json.loads(decoded))

        # 1. Initialize returns immediately without waiting for downstreams.
        init = rpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            }
        )
        assert init["result"]["serverInfo"]["name"] == "agentnave-lib"
        proc.stdin.write(
            (json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n").encode()
        )
        proc.stdin.flush()

        # 2. tools/list starts downstreams concurrently; bad MCP is isolated, good tools are exposed.
        listed = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = {tool["name"]: tool for tool in listed["result"]["tools"]}
        assert "good__ping" in tools
        assert "[REDACTED]" in tools["good__ping"]["description"]
        assert secret not in tools["good__ping"]["description"]
        schema_props = tools["good__ping"]["inputSchema"]["properties"]
        schema_desc = schema_props["text"]["description"]
        assert "[REDACTED]" in schema_desc
        assert secret not in schema_desc
        assert "prop_[REDACTED]" in schema_props
        assert secret not in json.dumps(schema_props)
        assert all(len(name) <= MAX_TOOL_NAME_LEN for name in tools)
        long_names = [name for name in tools if name.startswith("good__xxx")]
        assert len(long_names) == 2
        assert any(name.endswith("_2") for name in long_names)

        # 3. Healthy tool receives plain env + secret env and returns result.
        called = rpc(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "good__ping", "arguments": {"text": "hi"}},
            }
        )
        assert called["result"]["content"][0]["text"] == "pong:hi|plain=hello|has_secret=True"

        # 4. Downstream error echoing secret is redacted.
        errored = rpc(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "good__leak_error", "arguments": {}},
            }
        )
        assert errored["result"]["isError"] is True
        err_text = errored["result"]["content"][0]["text"]
        assert "[REDACTED]" in err_text
        assert secret not in err_text

        # 5. Large >80 KiB payload succeeds (not tripped by asyncio 64 KiB readline limit).
        big = rpc(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "good__big_output", "arguments": {}},
            }
        )
        assert len(big["result"]["content"][0]["text"]) == 90000

        # 6. Unknown tool returns JSON-RPC invalid params error.
        unknown = rpc(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "nope", "arguments": {}},
            }
        )
        assert unknown["error"]["code"] == -32602

        # 7. Closing stdin terminates bridge + downstream + grandchild cleanly.
        assert pid_file.is_file()
        child_pids = [
            int(line) for line in pid_file.read_text(encoding="utf-8").splitlines() if line
        ]
        assert len(child_pids) == 2
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
        assert _wait_pids_gone(child_pids, timeout=6.0)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_mcp_bridge_stdin_eof_cancels_inflight_call_and_cleans_children(tmp_path: Path) -> None:
    fake_script = tmp_path / "fake_mcp.py"
    fake_script.write_text(_FAKE_MCP_SCRIPT, encoding="utf-8")
    pid_file = tmp_path / "pids.txt"
    _write_library(
        tmp_path,
        mcps=[
            {
                "id": "good",
                "name": "Good",
                "command": sys.executable,
                "args": [str(fake_script), "healthy", str(pid_file)],
                "env": {},
                "secret_env_keys": [],
            }
        ],
        bot_mcps={"editor": ["good"]},
    )
    spec = resolve_bot_mcp_bridge(tmp_path, "editor")
    assert spec is not None
    cmd, bridge_args = bridge_command(spec)
    proc = subprocess.Popen(
        [cmd, *bridge_args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=tmp_path,
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write(
            (
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}) + "\n"
            ).encode()
        )
        proc.stdin.flush()
        assert proc.stdout.readline()
        child_pids = [
            int(line) for line in pid_file.read_text(encoding="utf-8").splitlines() if line
        ]
        # Start a 30s slow call, then close stdin (cross-platform MCP shutdown signal).
        proc.stdin.write(
            (
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "good__slow", "arguments": {}},
                    }
                )
                + "\n"
            ).encode()
        )
        proc.stdin.flush()
        time.sleep(0.2)
        proc.stdin.close()
        assert proc.wait(timeout=8) == 0
        assert _wait_pids_gone(child_pids, timeout=6.0)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_mcp_bridge_downstream_never_receives_a_worker_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in ("ENDPOINT", "AUTH", "DROPBOX", "PYTHON", "FUTURE_FIELD"):
        monkeypatch.setenv(f"AGENTNAVE_WORKER_{key}", f"sentinel-parent-{key.lower()}")
    fake_script = tmp_path / "fake_mcp.py"
    fake_script.write_text(_FAKE_MCP_SCRIPT, encoding="utf-8")
    _write_library(
        tmp_path,
        mcps=[
            {
                "id": "good",
                "name": "Good",
                "command": sys.executable,
                "args": [str(fake_script), "healthy"],
                # Even a configured binding is dropped: third-party servers hold no channel.
                "env": {"PLAIN_VAR": "hello", "AGENTNAVE_WORKER_AUTH": "sentinel-configured"},
                "secret_env_keys": ["AGENTNAVE_WORKER_ENDPOINT"],
            }
        ],
        bot_mcps={"editor": ["good"]},
        keys={"good": {"AGENTNAVE_WORKER_ENDPOINT": "sentinel-secret"}},
    )
    resolved = resolve_bot_mcps(tmp_path, "editor")

    async def _run() -> None:
        bridge = McpBridge(resolved, call_timeout=10)
        try:
            listed = await bridge.handle_message(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
            )
            assert listed is not None and "good__worker_env" in {
                tool["name"] for tool in listed["result"]["tools"]
            }
            reply = await bridge.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "good__worker_env", "arguments": {}},
                }
            )
            assert reply is not None
            assert json.loads(reply["result"]["content"][0]["text"]) == []
            ping = await bridge.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "good__ping", "arguments": {"text": "x"}},
                }
            )
            assert ping is not None
            assert "plain=hello" in ping["result"]["content"][0]["text"]
        finally:
            await bridge.close()

    asyncio.run(_run())


def test_mcp_bridge_redacts_short_secrets_and_terminates_on_call_timeout(tmp_path: Path) -> None:
    fake_script = tmp_path / "fake_mcp.py"
    fake_script.write_text(_FAKE_MCP_SCRIPT, encoding="utf-8")
    pid_file = tmp_path / "pids.txt"
    short_secret = "k9"
    _write_library(
        tmp_path,
        mcps=[
            {
                "id": "good",
                "name": "Good",
                "command": sys.executable,
                "args": [str(fake_script), "healthy", str(pid_file)],
                "env": {},
                "secret_env_keys": ["API_SECRET"],
            }
        ],
        bot_mcps={"editor": ["good"]},
        keys={"good": {"API_SECRET": short_secret}},
    )
    resolved = resolve_bot_mcps(tmp_path, "editor")

    async def _run() -> None:
        bridge = McpBridge(resolved, call_timeout=0.3)
        try:
            listed = await bridge.handle_message(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
            )
            assert listed is not None
            # 1. Short (2-char) secret is redacted even in normal non-error tool output.
            ok_call = await bridge.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "good__echo_secret", "arguments": {}},
                }
            )
            assert ok_call is not None
            text = ok_call["result"]["content"][0]["text"]
            assert text == "token=[REDACTED]"
            assert short_secret not in text
            structured = ok_call["result"]["structuredContent"]
            assert structured == {"key_[REDACTED]": "val_[REDACTED]"}
            assert short_secret not in json.dumps(ok_call)

            child_pids = [
                int(line) for line in pid_file.read_text(encoding="utf-8").splitlines() if line
            ]
            assert len(child_pids) == 2

            # 2. Timed-out tool call terminates downstream + grandchild immediately.
            timed_out = await bridge.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "good__slow", "arguments": {}},
                }
            )
            assert timed_out is not None
            assert timed_out["result"]["isError"] is True
            assert "timed out" in timed_out["result"]["content"][0]["text"]
            assert _wait_pids_gone(child_pids, timeout=6.0)

            # 3. Subsequent call fails fast against the terminated downstream.
            after = await bridge.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "good__ping", "arguments": {}},
                }
            )
            assert after is not None
            assert after["result"]["isError"] is True
        finally:
            await bridge.close()

    asyncio.run(_run())


@pytest.mark.skipif(os.name == "nt", reason="POSIX SIGTERM handling")
def test_mcp_bridge_sigterm_cancels_inflight_call_and_cleans_children(tmp_path: Path) -> None:
    fake_script = tmp_path / "fake_mcp.py"
    fake_script.write_text(_FAKE_MCP_SCRIPT, encoding="utf-8")
    pid_file = tmp_path / "pids.txt"
    _write_library(
        tmp_path,
        mcps=[
            {
                "id": "good",
                "name": "Good",
                "command": sys.executable,
                "args": [str(fake_script), "healthy", str(pid_file)],
                "env": {},
                "secret_env_keys": [],
            }
        ],
        bot_mcps={"editor": ["good"]},
    )
    spec = resolve_bot_mcp_bridge(tmp_path, "editor")
    assert spec is not None
    cmd, bridge_args = bridge_command(spec)
    proc = subprocess.Popen(
        [cmd, *bridge_args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=tmp_path,
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write(
            (
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}) + "\n"
            ).encode()
        )
        proc.stdin.flush()
        assert proc.stdout.readline()
        child_pids = [
            int(line) for line in pid_file.read_text(encoding="utf-8").splitlines() if line
        ]
        # Start a 30s slow tool call, then send SIGTERM immediately.
        proc.stdin.write(
            (
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "good__slow", "arguments": {}},
                    }
                )
                + "\n"
            ).encode()
        )
        proc.stdin.flush()
        time.sleep(0.2)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=6) == 0
        assert _wait_pids_gone(child_pids, timeout=6.0)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_all_eight_adapters_attach_mcp_bridge_without_secrets(tmp_path: Path) -> None:
    spec_a = BotMcpBridgeSpec(bot_id="editor", data_dir=tmp_path, fingerprint="a" * 64)
    spec_b = BotMcpBridgeSpec(bot_id="editor", data_dir=tmp_path, fingerprint="b" * 64)

    # 1. Claude
    claude_cmd = ClaudeAdapter().prepare(
        InvocationRequest("claude", "hi", tmp_path, mcp_bridge=spec_a)
    )
    try:
        idx = claude_cmd.argv.index("--mcp-config")
        cfg_path = Path(claude_cmd.argv[idx + 1])
        assert cfg_path in claude_cmd.cleanup_paths
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert cfg["mcpServers"]["agentnave-lib"]["command"] == sys.executable
        assert "--bot" in cfg["mcpServers"]["agentnave-lib"]["args"]
    finally:
        for p in claude_cmd.cleanup_paths:
            p.unlink(missing_ok=True)
    claude_plain = ClaudeAdapter().prepare(InvocationRequest("claude", "hi", tmp_path))
    assert "--mcp-config" not in claude_plain.argv
    assert claude_plain.cleanup_paths == ()

    # 2. CodeBuddy
    cb_cmd = CodeBuddyAdapter().prepare(
        InvocationRequest("codebuddy", "hi", tmp_path, mcp_bridge=spec_a)
    )
    try:
        idx = cb_cmd.argv.index("--mcp-config")
        cfg_path = Path(cb_cmd.argv[idx + 1])
        assert cfg_path in cb_cmd.cleanup_paths
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert "agentnave-lib" in cfg["mcpServers"]
    finally:
        for p in cb_cmd.cleanup_paths:
            p.unlink(missing_ok=True)

    # 3. Codex (preserves keep_alive & invalidates launch_inputs on fingerprint change)
    codex_a = CodexAdapter().prepare(
        InvocationRequest(
            "codex",
            "hi",
            tmp_path,
            provider_options={"approve_for_me": True},
            mcp_bridge=spec_a,
        )
    )
    codex_b = CodexAdapter().prepare(
        InvocationRequest(
            "codex",
            "hi",
            tmp_path,
            provider_options={"approve_for_me": True},
            mcp_bridge=spec_b,
        )
    )
    assert can_keep(codex_a)
    assert codex_a.cleanup_paths == ()
    assert any("mcp_servers.agentnave-lib=" in arg for arg in codex_a.argv)
    assert codex_a.launch_inputs is not None and codex_b.launch_inputs is not None
    assert codex_a.launch_inputs({}) != codex_b.launch_inputs({})

    # 4. Antigravity (preserves keep_alive & invalidates launch_inputs on fingerprint change)
    agy_a = AntigravityAdapter().prepare(
        InvocationRequest(
            "antigravity",
            "hi",
            tmp_path,
            provider_options={"dangerously_skip_permissions": True},
            mcp_bridge=spec_a,
        )
    )
    agy_b = AntigravityAdapter().prepare(
        InvocationRequest(
            "antigravity",
            "hi",
            tmp_path,
            provider_options={"dangerously_skip_permissions": True},
            mcp_bridge=spec_b,
        )
    )
    assert can_keep(agy_a)
    assert agy_a.cleanup_paths == ()
    assert agy_a.stdin is not None
    turn = json.loads(agy_a.stdin.decode("utf-8"))
    assert turn["mcp_servers"][0]["name"] == "agentnave-lib"
    assert turn["mcp_servers"][0]["env"] == []
    _check_turn(turn, frozenset())
    assert agy_a.launch_inputs is not None and agy_b.launch_inputs is not None
    assert agy_a.launch_inputs({}) != agy_b.launch_inputs({})

    # 5. DeepSeek
    dsh_cmd = DeepSeekAdapter().prepare(
        InvocationRequest(
            "deepseek",
            "hi",
            tmp_path,
            provider_options={"provider": "deepseek-official", "model": "deepseek-chat"},
            mcp_bridge=spec_a,
        )
    )
    try:
        idx = dsh_cmd.argv.index("--patch")
        patch_path = Path(dsh_cmd.argv[idx + 1])
        assert patch_path in dsh_cmd.cleanup_paths
        patch_text = patch_path.read_text(encoding="utf-8")
        assert "- insert:" in patch_text
        assert "@deepseek-ai/dsh-mcp-client" in patch_text
        assert '"serverName": "agentnave-lib"' in patch_text
    finally:
        for p in dsh_cmd.cleanup_paths:
            p.unlink(missing_ok=True)

    # 6. ZCode
    zcode_cmd = ZcodeAdapter().prepare(
        InvocationRequest("zcode", "hi", tmp_path, mcp_bridge=spec_a)
    )
    assert zcode_cmd.stdin is not None
    zpayload = json.loads(zcode_cmd.stdin.decode("utf-8"))
    assert zpayload["mcp_servers"][0]["name"] == "agentnave-lib"

    # 7. Pi
    pi_cmd = PiAdapter().prepare(InvocationRequest("pi", "hi", tmp_path, mcp_bridge=spec_a))
    try:
        idx = pi_cmd.argv.index("-e")
        ext_path = Path(pi_cmd.argv[idx + 1])
        assert ext_path in pi_cmd.cleanup_paths
        ext_text = ext_path.read_text(encoding="utf-8")
        assert 'pi.registerMcpServer("agentnave-lib"' in ext_text
        assert '"exposure": "direct"' in ext_text
    finally:
        for p in pi_cmd.cleanup_paths:
            p.unlink(missing_ok=True)

    # 8. Grok
    grok_cmd = GrokAdapter().prepare(InvocationRequest("grok", "hi", tmp_path, mcp_bridge=spec_a))
    try:
        idx = grok_cmd.argv.index("--agent")
        agent_path = Path(grok_cmd.argv[idx + 1])
        assert agent_path in grok_cmd.cleanup_paths
        agent_text = agent_path.read_text(encoding="utf-8")
        assert "name: agentnave-lib" in agent_text
        assert 'mcpServers: [{"name": "agentnave-lib"' in agent_text
    finally:
        for p in grok_cmd.cleanup_paths:
            p.unlink(missing_ok=True)
    with pytest.raises(ValueError, match="agent"):
        GrokAdapter().prepare(
            InvocationRequest(
                "grok",
                "hi",
                tmp_path,
                provider_options={"agent": "custom"},
                mcp_bridge=spec_a,
            )
        )


def test_agy_and_zcode_protocols_forward_mcp_servers_on_new_and_resume() -> None:
    mcps = [
        {
            "name": "agentnave-lib",
            "command": sys.executable,
            "args": ["-m", "agentnave.mcp_bridge"],
            "env": [],
        }
    ]

    class FakeAgyConn:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, Any]]] = []

        def reject(self, _msg: dict[str, Any]) -> None:
            pass

        def call(
            self, method: str, params: dict[str, Any], *_args: Any, **_kwargs: Any
        ) -> dict[str, Any]:
            self.calls.append((method, params))
            if method == "initialize":
                return {"protocolVersion": 1, "agentInfo": {"version": "1.6.1"}}
            return {"sessionId": "sid-123"}

    conn_new = FakeAgyConn()
    open_session(cast(Any, conn_new), "/tmp", None, mcp_servers=mcps)
    assert conn_new.calls[1] == ("session/new", {"cwd": "/tmp", "mcpServers": mcps})

    conn_res = FakeAgyConn()
    open_session(cast(Any, conn_res), "/tmp", "sid-123", mcp_servers=mcps)
    assert conn_res.calls[1] == (
        "session/resume",
        {"cwd": "/tmp", "mcpServers": mcps, "sessionId": "sid-123"},
    )

    class FakeZcodeConn:
        def __init__(self) -> None:
            self.session_id = "sess_1"
            self.calls: list[tuple[str, dict[str, Any]]] = []

        def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            self.calls.append((method, params))
            return {}

    for resume, expected_method in ((False, "session/create"), (True, "session/resume")):
        zconn = FakeZcodeConn()
        _configure_session(
            cast(Any, zconn),
            {
                "session_id": "sess_1",
                "cwd": "/tmp",
                "resume": resume,
                "options": {},
                "mcp_servers": mcps,
            },
        )
        assert zconn.calls[0][0] == expected_method
        assert zconn.calls[0][1]["mcpServers"] == mcps


def test_conversations_attaches_mcp_bridge_and_respects_boundaries(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    work_dir = tmp_path / "work"
    data_dir.mkdir()
    work_dir.mkdir()
    _write_library(
        data_dir,
        mcps=[
            {
                "id": "demo",
                "name": "Demo",
                "command": sys.executable,
                "args": ["-c", "pass"],
                "env": {},
                "secret_env_keys": [],
            }
        ],
        bot_mcps={"editor": ["demo"]},
    )

    seen_requests: list[InvocationRequest] = []

    class CaptureManager(InvocationManager):
        def prepare(self, request: InvocationRequest) -> Any:
            seen_requests.append(request)
            raise RuntimeError("stop-before-launch")

    conversations = Conversations(CaptureManager(), data_dir)

    # 1. Specialist task gets mcp_bridge attached.
    with pytest.raises(RuntimeError, match="stop-before-launch"):
        conversations.start_task(
            InvocationRequest("claude", "hello", work_dir),
            "test",
            None,
            bot="editor",
        )
    assert len(seen_requests) == 1
    assert seen_requests[-1].mcp_bridge is not None
    assert seen_requests[-1].mcp_bridge.bot_id == "editor"

    # 2. Import mode skips mcp_bridge.
    with pytest.raises(RuntimeError, match="stop-before-launch"):
        conversations.start_task(
            InvocationRequest("claude", "hello", work_dir),
            "test",
            None,
            bot="editor",
            bot_memory_mode="import",
        )
    assert seen_requests[-1].mcp_bridge is None

    # 3. Steward and 0-MCP specialists get no mcp_bridge.
    for bot_id in ("steward", "other"):
        with pytest.raises(RuntimeError, match="stop-before-launch"):
            conversations.start_task(
                InvocationRequest("claude", "hello", work_dir),
                "test",
                None,
                bot=bot_id,
            )
        assert seen_requests[-1].mcp_bridge is None

    # 4. GroupSeat hook attaches bridge for specialist seats only.
    seat_spec = conversations._seat_mcp_bridge(  # pyright: ignore[reportPrivateUsage]
        GroupSeat("s1", "claude", {}, work_dir, bot_id="editor")
    )
    assert seat_spec is not None and seat_spec.bot_id == "editor"
    assert (
        conversations._seat_mcp_bridge(  # pyright: ignore[reportPrivateUsage]
            GroupSeat("s2", "claude", {}, work_dir, bot_id="steward")
        )
        is None
    )

    # 5. Corrupted library.json fails closed for specialists.
    (data_dir / "library.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError, match="library.json"):
        conversations.start_task(
            InvocationRequest("claude", "hello", work_dir),
            "test",
            None,
            bot="editor",
        )
    # Non-specialist tasks are unaffected by corrupted library.json.
    with pytest.raises(RuntimeError, match="stop-before-launch"):
        conversations.start_task(
            InvocationRequest("claude", "hello", work_dir),
            "test",
            None,
        )
    assert seen_requests[-1].mcp_bridge is None
    asyncio.run(conversations.close())


_HALF_EMOJI_MCP = r"""
import json, sys

for raw in sys.stdin:
    msg = json.loads(raw)
    method, req_id = msg.get("method"), msg.get("id")
    if req_id is None:
        continue
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "cut", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "cut", "description": "cut \ud83d end",
                             "inputSchema": {"type": "object"}}]}
    else:
        result = {"content": [{"type": "text", "text": "reply \ud83d end"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}), flush=True)
"""


def test_mcp_bridge_survives_half_an_emoji_in_a_tool_description_and_result(tmp_path: Path) -> None:
    script = tmp_path / "cut_mcp.py"
    script.write_text(_HALF_EMOJI_MCP, encoding="utf-8")
    _write_library(
        tmp_path,
        mcps=[{"id": "cut", "name": "Cut", "command": sys.executable, "args": [str(script)]}],
        bot_mcps={"editor": ["cut"]},
    )
    requests: list[dict[str, Any]] = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "cut__cut", "arguments": {}},
        },
        {"jsonrpc": "2.0", "id": 3, "method": "ping"},
    ]
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import asyncio, sys; from pathlib import Path; "
            "from agentnave.mcp_bridge import serve_stdio; "
            "sys.exit(asyncio.run(serve_stdio(Path(sys.argv[1]), 'editor')))",
            str(tmp_path),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdin is not None and process.stdout is not None
    replies: list[dict[str, Any]] = []
    try:
        for item in requests:
            process.stdin.write(json.dumps(item).encode() + b"\n")
            process.stdin.flush()
            line = process.stdout.readline()
            assert line, "the bridge exited"
            replies.append(json.loads(line.decode("utf-8")))
    finally:
        process.kill()
        process.communicate(timeout=10)
    assert replies[0]["result"]["tools"][0]["description"] == "cut \ufffd end"
    assert replies[1]["result"]["content"][0]["text"] == "reply \ufffd end"
    assert replies[2]["result"] == {}
