"""The launcher relay swaps in a reinstalled server only while nothing would be lost."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import venv
from collections.abc import Generator
from pathlib import Path
from typing import Any, cast

import pytest
from fake_cli import CLAUDE_OVER_PRINT, write_fake_cli

from agentnave import relay as launcher
from agentnave.db import Database
from agentnave.host import Host as HostModel
from agentnave.host import host_session_id
from agentnave.native_sessions import boss_key

# A stand-in MCP server: refuses calls before the handshake, reports its pid and session, is busy
# while the file named in argv[1] exists, and fails to start while argv[1] + ".broken" exists.
# Like the real one, a first request carrying the 2026-07-28 envelope makes every request need it;
# listen streams are acknowledged at once and end with an error when stdin closes.
FAKE_SERVER = """
import json, os, sys, time
from pathlib import Path
if os.path.exists(sys.argv[1] + ".broken"):
    sys.exit(1)
ready = False
modern = None
listens = []
version = Path(sys.argv[1] + ".version").read_text()
schema = json.loads(Path(sys.argv[1] + ".tools").read_text()) if Path(sys.argv[1] + ".tools").exists() else {"type":"object"}
for line in sys.stdin:
    message = json.loads(line)
    method, ident = message.get("method"), message.get("id")
    enveloped = "io.modelcontextprotocol/protocolVersion" in message.get("params", {}).get("_meta", {})
    if modern is None and ident is not None:
        modern = ready = method != "initialize" and enveloped
    if modern and ident is not None and not enveloped:
        result = {"isError": True, "content": [{"type": "text", "text": "missing envelope"}]}
    elif method == "server/discover":
        result = {"_meta": {"io.modelcontextprotocol/serverInfo": {"name": "fake", "version": version}}}
    elif method == "subscriptions/listen":
        listens.append(ident)
        meta = {"io.modelcontextprotocol/subscriptionId": ident}
        print(json.dumps({"jsonrpc": "2.0", "method": "notifications/subscriptions/acknowledged", "params": {"_meta": meta}}), flush=True)
        continue
    elif method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools":{}}, "serverInfo": {"name": "fake", "version": version}}
    elif method == "notifications/initialized":
        ready = True
        continue
    elif not ready:
        result = {"isError": True, "content": [{"type": "text", "text": "not initialized"}]}
    elif method == "tools/list":
        if os.path.exists(sys.argv[1] + ".dies"):
            sys.exit(9)
        while os.path.exists(sys.argv[1] + ".stalled"):
            time.sleep(0.01)
        name = Path(sys.argv[1] + ".tool").read_text() if Path(sys.argv[1] + ".tool").exists() else "probe"
        result = {"tools":[{"name":name, "inputSchema":schema}] if schema is not None else []}
        if os.path.exists(sys.argv[1] + ".refuses"):
            result = {"isError": True, "content": []}
    elif message["params"]["name"] == "list_invocations":
        busy = [{"status": "succeeded", "result_read": False}] if os.path.exists(sys.argv[1]) else []
        result = {"structuredContent": {"invocations": busy, "restart_safe": True, "bots_version": 3}}
    else:
        session = os.environ.get("AGENTNAVE_MANAGER_SESSION")
        result = {"structuredContent": {"pid": os.getpid(), "session": session, "listens": len(listens)}}
    if modern:  # 2026-07-28 results carry serverInfo, as the SDK stamps them
        result.setdefault("_meta", {})["io.modelcontextprotocol/serverInfo"] = {"name": "fake", "version": version}
    print(json.dumps({"jsonrpc": "2.0", "id": ident, "result": result}), flush=True)
for ident in listens:
    print(json.dumps({"jsonrpc": "2.0", "id": ident, "error": {"code": -32000, "message": "Connection closed"}}), flush=True)
"""


class Host:
    def __init__(
        self, tmp_path: Path, env: dict[str, str] | None = None, *, script_text: str = FAKE_SERVER
    ) -> None:
        script = tmp_path / "server.py"
        script.write_text(script_text)
        self.busy = tmp_path / "busy"
        self.site = tmp_path / "site"
        self.install("1.0")
        to_relay, self.stdin = os.pipe()
        self.stdout, from_relay = os.pipe()
        self.reader = os.fdopen(self.stdout, "rb")
        self.writer = os.fdopen(self.stdin, "wb")
        self.code: list[int] = []
        relay_in, relay_out = os.fdopen(to_relay, "rb"), os.fdopen(from_relay, "wb")

        self.relay = launcher.Relay(
            [sys.executable, str(script), str(self.busy)],
            site=self.site,
            stdin=relay_in,
            stdout=relay_out,
            interval=0.05,
            env=env,
        )

        def run() -> None:
            self.code.append(self.relay.run())

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        self.sequence = 0
        self.notifications: list[dict[str, Any]] = []

    def install(self, version: str) -> None:
        for old in self.site.glob("agentnave-*.dist-info"):
            (old / "RECORD").unlink()
            old.rmdir()
        dist = self.site / f"agentnave-{version}.dist-info"
        dist.mkdir(parents=True)
        (dist / "RECORD").write_text(version)
        self.busy.with_suffix(".version").write_text(version)

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.sequence += 1
        self.send({"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params or {}})
        reply = json.loads(self.reader.readline())
        while "id" not in reply:
            self.notifications.append(reply)
            reply = json.loads(self.reader.readline())
        assert reply["id"] == self.sequence
        return reply["result"]

    def send(self, message: dict[str, Any]) -> None:
        self.writer.write(json.dumps(message).encode() + b"\n")
        self.writer.flush()

    def publish_connection(self) -> None:
        """Wait for any flushed reply to finish updating relay state, then publish."""
        with self.relay.out_lock:
            pass
        self.relay._publish_connection()  # pyright: ignore[reportPrivateUsage]

    @contextlib.contextmanager
    def activity_parked(self) -> Generator[None]:
        """Hold the relay's periodic activity probe so the connection file's content stays put.

        Every tick re-probes activity (a fresh ``checked_ms``) and then republishes, which
        replaces the file. Parking the loop thread at its next probe means its previous
        republish has finished and no other one starts until the block exits.
        """
        relay = self.relay
        probe = relay._probe_activity  # pyright: ignore[reportPrivateUsage]
        parked, release = threading.Event(), threading.Event()

        def gated() -> None:
            parked.set()
            assert release.wait(30), "activity probe was never released"
            probe()

        relay._probe_activity = gated  # pyright: ignore[reportPrivateUsage]
        try:
            assert parked.wait(10), "relay loop never reached its activity probe"
            yield
        finally:
            del relay._probe_activity  # pyright: ignore[reportPrivateUsage]
            release.set()

    def whoami(self) -> dict[str, Any]:
        return self.call("tools/call", {"name": "whoami"})["structuredContent"]

    def pid(self) -> int:
        return self.whoami()["pid"]


def _settle(host: Host, seconds: float = 0.5) -> int:
    time.sleep(seconds)
    return host.pid()


def test_relay_swaps_only_when_idle_and_not_blocked_by_open_group(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
    host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    first = host.pid()

    # An unread result keeps the old server.
    host.busy.touch()
    host.install("1.1")
    assert _settle(host) == first

    # Once nothing would be lost, the new install takes over with the host's handshake.
    host.busy.unlink()
    deadline = time.monotonic() + 10
    while (second := host.pid()) == first and time.monotonic() < deadline:
        time.sleep(0.1)
    assert second != first

    # Opening a group no longer pins: its state is saved and reloads in the new child.
    host.call("tools/call", {"name": "open_group"})
    host.install("1.2")
    deadline = time.monotonic() + 10
    while (third := host.pid()) == second and time.monotonic() < deadline:
        time.sleep(0.1)
    assert third != second

    host.writer.close()
    host.thread.join(10)
    assert host.code == [0]


if sys.platform != "win32":

    def test_suspending_the_host_group_leaves_the_server_running(tmp_path: Path) -> None:
        host = Host(tmp_path)
        host.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        try:
            assert os.getpgid(host.pid()) != os.getpgrp()
        finally:
            host.writer.close()
            host.thread.join(10)


def test_relay_swaps_for_hosts_without_handshake_and_hands_over_listen_streams(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    meta = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "modern", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }

    def whoami() -> dict[str, Any]:
        result = host.call("tools/call", {"name": "whoami", "_meta": meta})
        return result["structuredContent"]

    try:
        whoami()  # Before any server/discover, the stamped result already names the runtime.
        assert host.relay.runtime_version == "1.0"
        host.call("server/discover", {"_meta": meta})
        assert host.relay.runtime_version == "1.0"
        # The listen request is answered only when its stream ends, so it must not pin the child.
        listen = {"_meta": meta, "notifications": {"toolsListChanged": True}}
        host.send(
            {"jsonrpc": "2.0", "id": "listen:0", "method": "subscriptions/listen", "params": listen}
        )
        first = whoami()
        host.install("1.1")
        deadline = time.monotonic() + 10
        while (second := whoami())["pid"] == first["pid"] and time.monotonic() < deadline:
            time.sleep(0.1)
        assert second["pid"] != first["pid"]
        assert second["listens"] == first["listens"] == 1
        assert host.relay.runtime_version == "1.1"
        # One ack from the first child; the stream's end there and the second ack stay hidden.
        assert host.notifications == [
            {
                "jsonrpc": "2.0",
                "method": "notifications/subscriptions/acknowledged",
                "params": {"_meta": {"io.modelcontextprotocol/subscriptionId": "listen:0"}},
            }
        ]
    finally:
        host.writer.close()
        host.thread.join(10)
    assert host.code == [0]


def test_relay_retries_a_failed_start_and_keeps_the_session(tmp_path: Path) -> None:
    host = Host(tmp_path, env={**os.environ, "AGENTNAVE_MANAGER_SESSION": "a" * 32})
    host.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
    host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    first = host.whoami()

    # The new install cannot start at first; once it can, the relay retries without a reinstall.
    broken = tmp_path / "busy.broken"
    broken.touch()
    host.install("1.1")
    assert _settle(host) == first["pid"]
    broken.unlink()
    deadline = time.monotonic() + 10
    while (second := host.whoami())["pid"] == first["pid"] and time.monotonic() < deadline:
        time.sleep(0.1)
    assert second["pid"] != first["pid"]
    assert second["session"] == first["session"] == "a" * 32

    host.writer.close()
    host.thread.join(10)


def _connected(tmp_path: Path) -> Host:
    host = Host(tmp_path)
    host.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
    host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    host.call("tools/list")
    return host


def test_a_new_server_that_dies_before_taking_over_leaves_the_old_one_serving(
    tmp_path: Path,
) -> None:
    host = _connected(tmp_path)
    try:
        first = host.pid()
        dies = host.busy.with_suffix(".dies")
        dies.touch()
        host.install("1.1")
        deadline = time.monotonic() + 10
        while not host.relay.update_failed and time.monotonic() < deadline:
            time.sleep(0.02)
        assert host.relay.update_failed
        assert host.pid() == first
        # Another install starts over: no longer failed while it is only waiting for its turn.
        host.busy.touch()
        dies.unlink()
        host.install("1.2")
        while host.relay.update_failed and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not host.relay.update_failed
        assert host.pid() == first
        host.busy.unlink()
        while host.pid() == first and time.monotonic() < deadline:
            time.sleep(0.02)
        assert host.pid() != first
    finally:
        host.writer.close()
        host.thread.join(10)
    assert host.code == [0]


@pytest.mark.parametrize("obstacle", ["no_tools", "rolled_back"])
def test_a_new_server_that_does_not_take_over_leaves_the_hosts_streams_open(
    tmp_path: Path, obstacle: str
) -> None:
    host = Host(tmp_path)
    relay = host.relay
    meta = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "modern", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }

    def whoami() -> dict[str, Any]:
        # Also fails on the stream's end, which would arrive as an answer nobody asked for.
        result = host.call("tools/call", {"name": "whoami", "_meta": meta})
        return result["structuredContent"]

    attempts: list[bool] = []
    refuses = host.busy.with_suffix(".refuses")
    try:
        host.call("server/discover", {"_meta": meta})
        host.call("tools/list", {"_meta": meta})
        listen = {"_meta": meta, "notifications": {"toolsListChanged": True}}
        host.send(
            {"jsonrpc": "2.0", "id": "listen:0", "method": "subscriptions/listen", "params": listen}
        )
        first = whoami()
        if obstacle == "no_tools":
            refuses.touch()
        else:

            def follow() -> launcher.Install:
                if not relay.paused:
                    return relay.install
                attempts.append(True)  # asked again just before taking over: the App moved on
                return launcher.Install((), tmp_path / "elsewhere", None)

            relay.follow = follow
        host.install("1.1")
        deadline = time.monotonic() + 10
        while not (relay.update_failed or len(attempts) > 1) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert relay.update_failed or len(attempts) > 1
        assert whoami() == first
        relay.follow = None
        refuses.unlink(missing_ok=True)
        while (second := whoami())["pid"] == first["pid"] and time.monotonic() < deadline:
            time.sleep(0.05)
        assert second["pid"] != first["pid"]
        assert second["listens"] == 1
        assert [note["method"] for note in host.notifications] == [
            "notifications/subscriptions/acknowledged"
        ]
    finally:
        host.writer.close()
        host.thread.join(10)
    assert host.code == [0]


def test_requests_sent_during_a_swap_are_answered_in_order_even_if_the_host_leaves(
    tmp_path: Path,
) -> None:
    host = _connected(tmp_path)
    stalled = host.busy.with_suffix(".stalled")
    try:
        stalled.touch()
        host.install("1.1")
        deadline = time.monotonic() + 10
        # Its version file is read once the candidate runs; by then the relay holds messages.
        while not (host.relay.paused and host.relay.sequence >= 3) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert host.relay.paused
        for ident in range(100, 120):
            call = {"name": "whoami"}
            host.send({"jsonrpc": "2.0", "id": ident, "method": "tools/call", "params": call})
        while len(host.relay.held) < 20 and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        host.writer.close()
        stalled.unlink(missing_ok=True)
        host.thread.join(20)
    # Everything the relay wrote is in the pipe by now; close its end so reading stops there.
    host.relay.stdout.close()
    replies = [json.loads(line) for line in host.reader]
    assert [reply["id"] for reply in replies if "id" in reply] == list(range(100, 120))
    assert host.code == [0]


def _marker(kind: str) -> str:
    """This session's marker, or another session's; os.getsid does not exist on Windows."""
    if kind == "session":
        return "1" if os.name == "nt" else str(os.getsid(0))
    if kind == "other":
        # A session number that cannot be ours; a fixed value may match (CI runs in session 1).
        return "0" if os.name == "nt" else str(os.getsid(0) + 1)
    return kind


@pytest.mark.parametrize(
    ("marker", "dispatched"),
    [("", False), ("session", True), ("other", False)],
    ids=["boss", "dispatched", "left-session"],
)
def test_relay_observes_delivered_interfaces_across_updates_and_reconnects(
    tmp_path: Path, marker: str, dispatched: bool
) -> None:
    data = tmp_path / "data"
    host = Host(
        tmp_path,
        env={
            **os.environ,
            "AGENTNAVE_HOST": "codex",
            "AGENTNAVE_HOST_APP": "codex@work",
            "AGENTNAVE_DATA_DIR": str(data),
            "AGENTNAVE_DISPATCHED": _marker(marker),
        },
    )

    def observed(version: str) -> dict[str, Any]:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            for path in data.glob("connections/*.json"):
                if path.name in {"dead.json", "alive.json"}:
                    continue  # Never hold a handle on the samples the relay is pruning.
                try:
                    value = json.loads(path.read_bytes())
                except OSError:  # Being pruned; Windows refuses reads of files pending deletion.
                    continue
                if value["runtime_version"] == version:
                    return value
            time.sleep(0.02)
        raise AssertionError(f"missing connection observation for {version}")

    try:
        result = host.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        assert result["capabilities"]["tools"]["listChanged"] is True
        host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert not data.exists()  # A handshake alone does not initialize history.
        # A relay that died left its file; a live one keeps touching its own.
        (data / "connections").mkdir(parents=True)
        dead, alive = data / "connections" / "dead.json", data / "connections" / "alive.json"
        for path in (dead, alive):
            path.write_text('{"runtime_version": "other"}')
        os.utime(dead, (time.time() - 7200, time.time() - 7200))
        host.call("tools/list")
        initial = observed("1.0")
        # A server slow to start is first probed before the handshake; wait for one that answered.
        deadline = time.monotonic() + 10
        while not initial.get("activity", {}).get("verified") and time.monotonic() < deadline:
            time.sleep(0.02)
            initial = observed("1.0")
        assert initial["activity"]["verified"] is True
        assert not dead.exists() and alive.exists()
        alive.unlink()
        assert initial["runtime_tools_hash"] == initial["host_tools_hash"]
        expected_keys: set[str] = {
            "version",
            "host",
            "host_app",
            "started_ms",
            "runtime_version",
            "runtime_tools_hash",
            "host_tools_hash",
        }
        if dispatched:
            expected_keys.add("dispatched")

        def _assert_activity_shape(record: dict[str, Any]) -> None:
            if "activity" not in record:
                return
            raw_activity = record["activity"]
            assert isinstance(raw_activity, dict)
            activity = cast(dict[str, Any], raw_activity)
            assert set(activity) == {
                "verified",
                "restart_safe",
                "in_flight",
                "blockers",
                "checked_ms",
                "bots_version",
            }
            assert isinstance(activity["verified"], bool)
            assert isinstance(activity["restart_safe"], bool)
            assert isinstance(activity["in_flight"], int) and activity["in_flight"] >= 0
            assert isinstance(activity["blockers"], list)
            assert isinstance(activity["checked_ms"], int) and activity["checked_ms"] > 0
            assert type(activity["bots_version"]) is int and activity["bots_version"] == 3

        assert set(initial) - {"activity"} == expected_keys
        _assert_activity_shape(initial)
        assert initial["host_app"] == "codex@work"
        if dispatched:
            assert initial["dispatched"] is True
        # Unchanged observations only refresh the modification time; removal rewrites it.
        # The periodic probe changes activity on its own schedule, so park it meanwhile.
        path = host.relay.connection_path
        with host.activity_parked():
            # The last probe before parking may not be published yet: publish the latest state
            # first so the baseline below is what an unchanged publish must leave alone.
            host.relay._publish_connection()  # pyright: ignore[reportPrivateUsage]
            written = path.stat()
            before = path.read_bytes()
            os.utime(path, ns=(0, 0))
            host.relay._publish_connection()  # pyright: ignore[reportPrivateUsage]
            assert path.stat().st_ino == written.st_ino
            assert path.stat().st_mtime_ns > 0
            assert path.read_bytes() == before
            path.unlink()
            host.relay._publish_connection()  # pyright: ignore[reportPrivateUsage]
            rewritten = json.loads(path.read_bytes())
            assert rewritten == json.loads(before)
        _assert_activity_shape(rewritten)
        assert {k: v for k, v in rewritten.items() if k != "activity"} == {
            k: v for k, v in initial.items() if k != "activity"
        }

        first = host.pid()
        host.install("1.1")
        same = observed("1.1")
        assert host.pid() != first
        assert same["runtime_tools_hash"] == same["host_tools_hash"] == initial["host_tools_hash"]
        assert host.notifications == []

        host.busy.with_suffix(".tools").write_text(
            '{"type":"object","properties":{"new":{"type":"string"}}}'
        )
        host.install("1.2")
        # Changed parameters are announced, but a host that keeps the old list needs no reload.
        redefined = observed("1.2")
        assert redefined["runtime_tools_hash"] == redefined["host_tools_hash"]
        host.call("tools/list")
        assert len(host.notifications) == 1

        host.busy.with_suffix(".tool").write_text("renamed")
        host.install("1.3")
        changed = observed("1.3")
        assert changed["runtime_tools_hash"] != changed["host_tools_hash"]
        host.call("tools/list")
        refreshed = observed("1.3")
        deadline = time.monotonic() + 5
        while (
            refreshed["runtime_tools_hash"] != refreshed["host_tools_hash"]
            and time.monotonic() < deadline
        ):
            time.sleep(0.02)
            refreshed = observed("1.3")
        assert refreshed["runtime_tools_hash"] == refreshed["host_tools_hash"]
        assert (
            host.notifications
            == [{"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}] * 2
        )
    finally:
        host.writer.close()
        host.thread.join(10)
    (ended,) = data.glob("connections/*.json")
    assert json.loads(ended.read_bytes())["host_tools_hash"] == refreshed["host_tools_hash"]
    assert json.loads(ended.read_bytes()).get("dispatched", False) is dispatched


def test_connection_names_the_boss_chats_it_spoke_for(tmp_path: Path) -> None:
    # The tray matches a terminal's CLI to its workspace by these keys (ADR-0103).
    data = tmp_path / "data"
    host = Host(
        tmp_path, env={**os.environ, "AGENTNAVE_HOST": "codex", "AGENTNAVE_DATA_DIR": str(data)}
    )
    try:
        host.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        host.call("tools/list")
        for chat in ("chat-1", "chat-2", "chat-1"):
            host.call("tools/call", {"name": "whoami", "arguments": {"manager_session_id": chat}})
        host.publish_connection()
        (path,) = data.glob("connections/*.json")
        bosses = json.loads(path.read_bytes())["bosses"]
    finally:
        host.writer.close()
        host.thread.join(10)
    assert bosses == [boss_key("codex", "chat-2"), boss_key("codex", "chat-1")]


def test_connection_counts_calls_that_declare_tasks(tmp_path: Path) -> None:
    # Claude decides per request whether to declare MCP Tasks; the receipt shows which it did.
    data = tmp_path / "data"
    host = Host(
        tmp_path, env={**os.environ, "AGENTNAVE_HOST": "claude", "AGENTNAVE_DATA_DIR": str(data)}
    )
    meta = _tasks_meta()
    without = {**meta, "io.modelcontextprotocol/clientCapabilities": {"secret": "private"}}

    def receipt() -> dict[str, Any]:
        host.publish_connection()
        (path,) = data.glob("connections/*.json")
        body = path.read_bytes()
        assert b"private" not in body
        return json.loads(body)

    try:
        host.call("tools/list", {"_meta": meta})
        assert "tasks_declared" not in receipt()
        for declared in (meta, without, without):
            host.call("tools/call", {"name": "whoami", "arguments": {}, "_meta": declared})
        assert receipt()["tasks_declared"] == {"yes": 1, "no": 2}
    finally:
        host.writer.close()
        host.thread.join(10)


def test_connection_boss_falls_back_to_host_env_like_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def call_and_read(sub: str, env: dict[str, str], arguments: dict[str, Any]) -> dict[str, Any]:
        work = tmp_path / sub
        data = work / "data"
        work.mkdir()
        host = Host(work, env={**os.environ, **env, "AGENTNAVE_DATA_DIR": str(data)})
        try:
            host.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
            host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            host.call("tools/list")
            host.call("tools/call", {"name": "whoami", "arguments": arguments})
            host.publish_connection()
            (path,) = data.glob("connections/*.json")
            return json.loads(path.read_bytes())
        finally:
            host.writer.close()
            host.thread.join(10)

    # AGENTNAVE_HOST_SESSION_ID wins over CLAUDE_CODE_SESSION_ID.
    monkeypatch.setenv("AGENTNAVE_HOST_SESSION_ID", "injected-chat")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "claude-native")
    receipt = call_and_read(
        "injected",
        {
            "AGENTNAVE_HOST": "claude",
            "AGENTNAVE_HOST_SESSION_ID": "injected-chat",
            "CLAUDE_CODE_SESSION_ID": "claude-native",
        },
        {},
    )
    expected = host_session_id(HostModel("claude"))
    assert expected == "injected-chat"
    assert receipt["bosses"] == [boss_key("claude", expected)]

    # Without AGENTNAVE_HOST_SESSION_ID, Claude falls back to stripped CLAUDE_CODE_SESSION_ID.
    monkeypatch.delenv("AGENTNAVE_HOST_SESSION_ID")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "  claude-native  ")
    receipt = call_and_read(
        "claude-native",
        {"AGENTNAVE_HOST": "claude", "CLAUDE_CODE_SESSION_ID": "  claude-native  "},
        {},
    )
    expected = host_session_id(HostModel("claude"))
    assert expected == "claude-native"
    assert receipt["bosses"] == [boss_key("claude", expected)]

    # Codex does not use CLAUDE_CODE_SESSION_ID, and explicit blank values do not fall back.
    codex_receipt = call_and_read(
        "codex-none",
        {"AGENTNAVE_HOST": "codex", "CLAUDE_CODE_SESSION_ID": "claude-native"},
        {},
    )
    assert "bosses" not in codex_receipt

    blank_receipt = call_and_read(
        "explicit-blank",
        {"AGENTNAVE_HOST": "claude", "AGENTNAVE_HOST_SESSION_ID": "injected-chat"},
        {"manager_session_id": "   "},
    )
    assert "bosses" not in blank_receipt


def test_empty_data_root_matches_service_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path / "home")
    host = Host(tmp_path, env={**os.environ, "AGENTNAVE_HOST": "codex", "AGENTNAVE_DATA_DIR": ""})
    try:
        assert host.relay.connection_path.parent.parent == tmp_path / "home/.agentnave"
    finally:
        host.writer.close()
        host.thread.join(10)
    assert not (tmp_path / "home").exists()


def test_host_eof_ends_observation_and_prevents_swap_while_child_exits(tmp_path: Path) -> None:
    data = tmp_path / "data"
    gate = tmp_path / "busy.closing"
    host = Host(
        tmp_path,
        env={**os.environ, "AGENTNAVE_HOST": "codex", "AGENTNAVE_DATA_DIR": str(data)},
        script_text=FAKE_SERVER
        + '\nimport time\np = Path(sys.argv[1] + ".closing")\np.touch()\nwhile p.exists():\n    time.sleep(0.01)\n',
    )
    try:
        host.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        host.call("tools/list")
        child = host.relay.child
        host.writer.close()
        deadline = time.monotonic() + 5
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert gate.exists()  # Child deliberately remains alive after stdin EOF.
        # A host that closes within the tray's poll interval still leaves proof that it loaded
        # the tools; marked ended, it no longer counts as a running connection.
        # host_left() closes the child's stdin before writing the ended connection record.
        # Do not open the record file while waiting: on Windows, an open read handle can block
        # os.replace() and cause _write_connection() to skip its single ended_ms write.
        receipt_deadline = time.monotonic() + 5
        while time.monotonic() < receipt_deadline:
            written = host.relay.connection_written
            if written is not None and b"ended_ms" in written:
                break
            time.sleep(0.01)
        (path,) = data.glob("connections/*.json")
        receipt = json.loads(path.read_bytes())
        assert receipt["ended_ms"] >= receipt["started_ms"]
        assert receipt["runtime_tools_hash"] == receipt["host_tools_hash"]
        host.relay._publish_connection()  # pyright: ignore[reportPrivateUsage]
        assert json.loads(path.read_bytes()) == receipt
        host.install("1.1")
        assert host.relay._swap() == "busy"  # pyright: ignore[reportPrivateUsage]
        assert host.relay.child is child
        assert child.process.poll() is None
    finally:
        gate.unlink(missing_ok=True)
        host.thread.join(10)
    assert host.code == [0]
    assert [json.loads(p.read_bytes()) for p in data.glob("connections/*.json")] == [receipt]


def test_host_eof_right_after_tools_list_flush_still_writes_ended_receipt(tmp_path: Path) -> None:
    """Closing stdin after tools/list flushes but before host_tools_hash is stored must not drop
    the ended connection receipt."""
    data = tmp_path / "data"
    host = Host(
        tmp_path,
        env={**os.environ, "AGENTNAVE_HOST": "codex", "AGENTNAVE_DATA_DIR": str(data)},
    )
    flushed = threading.Event()
    release = threading.Event()
    raw_out = host.relay.stdout

    class _PauseAfterToolsFlush:
        def __init__(self) -> None:
            self._hold_next_flush = False

        def write(self, chunk: bytes) -> int:
            if b'"tools"' in chunk:
                self._hold_next_flush = True
            return raw_out.write(chunk)

        def flush(self) -> None:
            raw_out.flush()
            if self._hold_next_flush:
                self._hold_next_flush = False
                flushed.set()
                assert release.wait(5)

    try:
        host.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        host.relay.stdout = _PauseAfterToolsFlush()  # type: ignore[assignment]
        host.call("tools/list")
        assert flushed.wait(5)
        # Host closes immediately after reading the flushed tools/list reply, while _from_child
        # has not yet acquired self.lock to assign host_tools_hash.
        host.writer.close()
        assert host.relay.closing.wait(5)
        time.sleep(0.05)
        release.set()
    finally:
        release.set()
        host.writer.close()
        host.thread.join(10)
    assert host.code == [0]
    (path,) = data.glob("connections/*.json")
    receipt = json.loads(path.read_bytes())
    assert receipt["ended_ms"] >= receipt["started_ms"]
    assert receipt["runtime_tools_hash"] == receipt["host_tools_hash"]


def test_host_eof_with_stalled_stdout_still_writes_ended_receipt(tmp_path: Path) -> None:
    """A stalled stdout write holding out_lock must not block host_left() from writing ended_ms."""
    data = tmp_path / "data"
    host = Host(
        tmp_path,
        env={**os.environ, "AGENTNAVE_HOST": "codex", "AGENTNAVE_DATA_DIR": str(data)},
    )
    try:
        host.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        host.call("tools/list")
        # Simulate a reply write blocked on a host that stopped reading stdout.
        assert host.relay.out_lock.acquire(timeout=5)
        try:
            host.writer.close()
            assert host.relay.left.wait(5)
        finally:
            host.relay.out_lock.release()
    finally:
        host.writer.close()
        host.thread.join(10)
    assert host.code == [0]
    (path,) = data.glob("connections/*.json")
    receipt = json.loads(path.read_bytes())
    assert receipt["ended_ms"] >= receipt["started_ms"]
    assert receipt["runtime_tools_hash"] == receipt["host_tools_hash"]


def test_server_child_starts_without_an_inherited_worker_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Served(Exception):
        pass

    seen: dict[str, str] = {}

    def serve(*_args: object, env: dict[str, str], **_kwargs: object) -> int:
        seen.update(env)
        raise Served

    monkeypatch.setenv("AGENTNAVE_WORKER_AUTH", "sentinel-parent")
    monkeypatch.setenv("AGENTNAVE_HOST", "codex")
    monkeypatch.setattr(launcher, "hold", contextlib.nullcontext)
    monkeypatch.setattr(launcher, "serve", serve)
    with pytest.raises(Served):
        launcher.main()
    assert seen["AGENTNAVE_HOST"] == "codex" and "AGENTNAVE_MANAGER_SESSION" in seen
    assert "AGENTNAVE_WORKER_AUTH" not in seen


@pytest.mark.skipif(os.name == "nt", reason="Windows hosts do not deliver POSIX signals")
@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT], ids=["term", "int"])
def test_termination_signal_closes_the_connection_like_a_host_exit(
    tmp_path: Path, signum: int
) -> None:
    data = tmp_path / "data"
    server = tmp_path / "server.py"
    server.write_text(FAKE_SERVER)
    (tmp_path / "busy.version").write_text("1.0")
    runner = tmp_path / "runner.py"
    runner.write_text(
        "import sys\n"
        "from agentnave import relay\n"
        f"relay.command = lambda module: [sys.executable, {str(server)!r}, {str(tmp_path / 'busy')!r}]\n"
        "relay.main()\n"
    )
    env = {**os.environ, "AGENTNAVE_HOST": "codex", "AGENTNAVE_DATA_DIR": str(data)}
    relay = subprocess.Popen(
        [sys.executable, str(runner)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=env,
    )
    assert relay.stdin is not None and relay.stdout is not None
    try:
        for ident, method in enumerate(["initialize", "tools/list"], 1):
            params: dict[str, Any] = (
                {"protocolVersion": "2025-06-18", "capabilities": {}} if ident == 1 else {}
            )
            request: dict[str, Any] = {
                "jsonrpc": "2.0",
                "id": ident,
                "method": method,
                "params": params,
            }
            relay.stdin.write(json.dumps(request).encode() + b"\n")
            if ident == 1:
                relay.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
            relay.stdin.flush()
            assert json.loads(relay.stdout.readline())["id"] == ident
        deadline = time.monotonic() + 5
        while not list(data.glob("connections/*.json")) and time.monotonic() < deadline:
            time.sleep(0.02)
        relay.send_signal(signum)  # the host quits without closing the pipe first
        assert relay.wait(15) == 0
    finally:
        relay.kill()
        relay.wait()
    (path,) = data.glob("connections/*.json")
    receipt = json.loads(path.read_bytes())
    assert receipt["ended_ms"] >= receipt["started_ms"]
    assert receipt["runtime_tools_hash"] == receipt["host_tools_hash"]
    assert not list(data.glob("connection-faults/*.json"))


def test_host_leaving_during_the_grace_after_the_server_died_finishes_before_exit(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    host = Host(
        tmp_path,
        env={**os.environ, "AGENTNAVE_HOST": "codex", "AGENTNAVE_DATA_DIR": str(data)},
    )
    host.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
    host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    host.call("tools/list")
    host.relay.child.process.kill()
    deadline = time.monotonic() + 5
    while not host.relay.stopped.is_set() and time.monotonic() < deadline:
        time.sleep(0.01)
    host.writer.close()  # the host leaves inside the grace period
    host.thread.join(10)
    assert not host.thread.is_alive()
    assert host.relay.left.is_set()  # nothing was left half done when the entry point exits
    assert host.code != [0]
    assert not list(data.glob("connections/*.json"))
    assert not list(data.glob("connection-faults/*.json"))


def test_zero_tool_relay_never_creates_connection_observations(tmp_path: Path) -> None:
    (tmp_path / "busy.tools").write_text("null")
    data = tmp_path / "data"
    host = Host(
        tmp_path, env={**os.environ, "AGENTNAVE_HOST": "codex", "AGENTNAVE_DATA_DIR": str(data)}
    )
    try:
        host.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert host.call("tools/list") == {"tools": []}
    finally:
        host.writer.close()
        host.thread.join(10)
    assert not data.exists()


@pytest.mark.parametrize("marker", ["", "session"], ids=["boss", "dispatched"])
def test_server_dying_under_an_open_host_leaves_a_fault_record(tmp_path: Path, marker: str) -> None:
    data = tmp_path / "data"
    host = Host(
        tmp_path,
        env={
            **os.environ,
            "AGENTNAVE_HOST": "codex",
            "AGENTNAVE_HOST_APP": "codex@work",
            "AGENTNAVE_DATA_DIR": str(data),
            "AGENTNAVE_DISPATCHED": _marker(marker),
        },
    )
    old = data / "connection-faults" / "old.json"
    old.parent.mkdir(parents=True)
    # Staging files a relay killed mid-write left, under the old and the current names.
    leftovers = [old, old.with_name("tmpk1ll3d"), old.with_name(".tmp-k1ll3d")]
    for path in leftovers:
        path.write_text("{}")
        os.utime(path, (time.time() - 90000, time.time() - 90000))
    try:
        host.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        host.call("tools/list")
        host.relay.child.process.kill()  # the host keeps its end of the pipe open
        host.thread.join(10)
        assert not host.thread.is_alive()
    finally:
        host.writer.close()
    assert host.code != [0]
    assert not list(data.glob("connections/*.json"))
    if marker:
        assert old.exists()  # a dispatched provider's relay records nothing
        return
    assert not any(path.exists() for path in leftovers)  # pruned when the new record is written
    (path,) = data.glob("connection-faults/*.json")
    assert path.name == host.relay.connection_path.name
    record = json.loads(path.read_bytes())
    assert record.pop("fault_ms") >= record["started_ms"]
    if os.name == "nt":
        assert "parent_pid" not in record
    else:
        assert record.pop("parent_pid") == os.getppid()
    assert record == {
        "version": 1,
        "host": "codex",
        "host_app": "codex@work",
        "started_ms": host.relay.started_ms,
        "reason": "service_exited",
    }


@pytest.mark.skipif(os.name == "nt", reason="POSIX parent reparenting check")
@pytest.mark.parametrize("new_ppid", [1, 999_999], ids=["init", "subreaper"])
def test_orphaned_relay_skips_recording_fault_after_parent_exited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, new_ppid: int
) -> None:
    data = tmp_path / "data"
    host = Host(
        tmp_path,
        env={
            **os.environ,
            "AGENTNAVE_HOST": "codex",
            "AGENTNAVE_HOST_APP": "codex",
            "AGENTNAVE_DATA_DIR": str(data),
        },
    )
    try:
        host.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        host.call("tools/list")
        monkeypatch.setattr(os, "getppid", lambda: new_ppid)
        host.relay.child.process.kill()
        host.thread.join(10)
        assert not host.thread.is_alive()
    finally:
        host.writer.close()
    assert not list(data.glob("connection-faults/*.json"))


@pytest.mark.skipif(os.name == "nt", reason="POSIX PID 1 container host check")
def test_container_pid1_host_still_records_fault_when_child_crashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "getppid", lambda: 1)
    data = tmp_path / "data"
    host = Host(
        tmp_path,
        env={
            **os.environ,
            "AGENTNAVE_HOST": "codex",
            "AGENTNAVE_HOST_APP": "codex",
            "AGENTNAVE_DATA_DIR": str(data),
        },
    )
    try:
        host.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        host.call("tools/list")
        host.relay.child.process.kill()
        host.thread.join(10)
        assert not host.thread.is_alive()
    finally:
        host.writer.close()
    files = list(data.glob("connection-faults/*.json"))
    assert len(files) == 1
    assert "parent_pid" not in json.loads(files[0].read_text(encoding="utf-8"))


def _saved(data: Path, conversation_id: object) -> dict[str, Any]:
    database = Database(data)
    try:
        return database.load(str(conversation_id))[0].model_dump(mode="json")
    finally:
        database.close()


def test_real_server_keeps_pending_review_and_unsaved_results_during_upgrade(
    tmp_path: Path,
) -> None:
    # Use the real MCP lifecycle with a fake executable, including a failed terminal save.
    provider = tmp_path / ("claude.py" if os.name == "nt" else "claude")
    provider.write_text(
        "#!/usr/bin/env python3\nimport json,sys\n"
        "sys.stdin.read()\n"
        "print(json.dumps({'type':'result','result':'kept answer',"
        "'session_id':'kept-session','is_error':False}))\n"
    )
    provider.chmod(0o755)
    if os.name == "nt":
        (tmp_path / "claude.cmd").write_text(f'@"{sys.executable}" -X utf8 "%~dp0claude.py" %*\n')
    bootstrap = """
from pathlib import Path
import sys
from agentnave import mcp_server
from agentnave.store import Record
original_save = Record.save
def save(record):
    if Path(sys.argv[1] + '.write_failed').exists() and any(
        task.status != 'running' for task in record.state.tasks
    ):
        raise OSError('injected history write failure')
    original_save(record)
Record.save = save
mcp_server.main()
"""
    data = tmp_path / "data"
    data.mkdir()
    host = Host(
        tmp_path,
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "AGENTNAVE_HOST": "hermes",
            "AGENTNAVE_EXCLUDED_PROVIDERS": "",
            "AGENTNAVE_DATA_DIR": str(data),
        },
        # The real server process does not see the suite's print-only Claude fixture.
        script_text=CLAUDE_OVER_PRINT + bootstrap,
    )

    def call(tool: str, **arguments: Any) -> dict[str, Any]:
        result = host.call("tools/call", {"name": tool, "arguments": arguments})
        assert not result.get("isError"), result
        return result["structuredContent"]

    def changed_pid(old: int) -> int:
        deadline = time.monotonic() + 10
        while host.relay.child.process.pid == old and time.monotonic() < deadline:
            time.sleep(0.05)
        assert host.relay.child.process.pid != old
        return host.relay.child.process.pid

    try:
        host.call(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "relay regression", "version": "1"},
            },
        )
        host.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        first = host.relay.child.process.pid
        group = call(
            "run_round",
            title="Review",
            cwd=str(tmp_path),
            review=True,
            members=[{"id": seat, "provider": "claude"} for seat in ("a", "b")],
        )
        round_ = call(
            "run_round", group_id=group["group_id"], seats=["a"], order="parallel", prompt="answer"
        )["round"]
        assert call("wait", ids=[round_["round_id"]])["rounds"][0]["reason"] == "review_needed"
        listed = call("list_invocations")
        assert all(item["result_read"] for item in listed["invocations"])
        assert listed["restart_safe"] is False
        host.install("1.1")
        time.sleep(0.5)
        assert host.relay.child.process.pid == first
        call("decide_answers", round_id=round_["round_id"], decisions={"a": "publish"})
        # The round's end has not been received yet, so a new server must not take its id away.
        assert call("list_invocations")["restart_safe"] is False
        call("wait", ids=[round_["round_id"]])
        second = changed_pid(first)
        saved = _saved(data, group["group_id"])
        assert saved["rounds"][0]["seats"][0]["review"] == "publish"
        assert saved["rounds"][0]["seats"][0]["output"] == "kept answer"

        failure = tmp_path / "busy.write_failed"
        failure.touch()
        started = call(
            "start_agent",
            tasks=[
                {"role": "check", "provider": "claude", "prompt": "answer", "cwd": str(tmp_path)}
            ],
        )
        assert call("wait", ids=[started["invocation_id"]])["updates"][0]["status"] == "succeeded"
        assert call("list_invocations")["restart_safe"] is False
        host.install("1.2")
        time.sleep(0.5)
        assert host.relay.child.process.pid == second
        failure.unlink()
        # The next write to that conversation saves the held result too.
        again = call(
            "start_agent",
            tasks=[
                {
                    "role": "check",
                    "provider": "claude",
                    "prompt": "again",
                    "cwd": str(tmp_path),
                    "conversation_id": started["conversation_id"],
                }
            ],
        )
        call("wait", ids=[again["invocation_id"]])
        changed_pid(second)
        saved = _saved(data, started["conversation_id"])
        assert saved["tasks"][0]["output"] == "kept answer"
        assert saved["tasks"][0]["session_id"] == "kept-session"
    finally:
        host.writer.close()
        host.thread.join(10)
    assert host.code == [0]


def test_relay_recovers_after_long_capped_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = launcher.Relay(
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        site=tmp_path,
        stdin=io.BytesIO(),
        stdout=io.BytesIO(),
        interval=5.0,
    )
    elapsed = 0.0
    attempts: list[float] = []
    fingerprints = iter([(("old", 1),)])

    def tick(seconds: float) -> bool:
        nonlocal elapsed
        elapsed += seconds
        return relay.stopped.is_set()

    def swap(_target: launcher.Install) -> str:
        attempts.append(elapsed)
        if len(attempts) > 1100:
            relay.stopped.set()
            return "swapped"
        return "failed"

    def installed(_site: Path) -> launcher.Fingerprint:
        return next(fingerprints, (("new", 2),))

    monkeypatch.setattr(launcher, "fingerprint", installed)
    monkeypatch.setattr(launcher.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(relay.stopped, "wait", tick)
    monkeypatch.setattr(relay, "_from_host", lambda: None)
    monkeypatch.setattr(relay, "_swap", swap)
    try:
        assert relay.run() == 0
        assert len(attempts) == 1101
        assert [b - a for a, b in zip(attempts, attempts[1:], strict=False)][:3] == [
            10.0,
            20.0,
            40.0,
        ]
        assert attempts[-1] - attempts[-2] == 300.0
    finally:
        relay.child.close()
        relay.child.process.wait(timeout=5)


def test_relay_tells_hosts_without_handshake_that_the_tools_changed(tmp_path: Path) -> None:
    host = Host(tmp_path)
    meta = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "modern", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }

    def whoami() -> dict[str, Any]:
        return host.call("tools/call", {"name": "whoami", "_meta": meta})["structuredContent"]

    try:
        host.call("server/discover", {"_meta": meta})
        host.call("tools/list", {"_meta": meta})
        first = whoami()
        # The new install publishes the same tools, so the host has nothing to reload.
        host.install("1.1")
        deadline = time.monotonic() + 10
        while (second := whoami())["pid"] == first["pid"] and time.monotonic() < deadline:
            time.sleep(0.1)
        assert second["pid"] != first["pid"]
        assert host.notifications == []
        # A changed interface makes the host's cached tools stale: it must hear about it, even
        # though this protocol version has no initialize handshake to advertise listChanged.
        host.busy.with_suffix(".tools").write_text(
            '{"type":"object","properties":{"new":{"type":"string"}}}'
        )
        host.install("1.2")
        deadline = time.monotonic() + 10
        while (third := whoami())["pid"] == second["pid"] and time.monotonic() < deadline:
            time.sleep(0.1)
        assert third["pid"] != second["pid"]
        assert host.notifications == [
            {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
        ]
    finally:
        host.writer.close()
        host.thread.join(10)
    assert host.code == [0]


def test_timed_out_probe_reply_never_reaches_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(launcher, "_PROBE_SECONDS", 0.01)
    stdout = io.BytesIO()
    relay = launcher.Relay(
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        site=tmp_path,
        stdin=io.BytesIO(),
        stdout=stdout,
        interval=0.05,
        env={**os.environ, "AGENTNAVE_DATA_DIR": str(tmp_path / "data")},
    )
    sent: list[bytes] = []

    def capture(line: bytes) -> None:
        sent.append(line)

    monkeypatch.setattr(relay.child, "send", capture)
    try:
        assert relay._ask(relay.child, "tools/list", {}) is None  # pyright: ignore[reportPrivateUsage]
        probe = json.loads(sent[-1])
        assert probe["id"] not in relay.replies  # The timeout dropped the routing entry.
        late = json.dumps({"jsonrpc": "2.0", "id": probe["id"], "result": {"tools": []}})
        relay._from_child(relay.child, late.encode() + b"\n")  # pyright: ignore[reportPrivateUsage]
        assert stdout.getvalue() == b""
    finally:
        relay.child.close()
        relay.child.process.wait(timeout=5)


def _stubborn_child() -> subprocess.Popen[bytes]:
    """A child that ignores SIGTERM, so only kill() can stop it."""
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN);"
            "print('ready', flush=True); time.sleep(60)",
        ],
        stdout=subprocess.PIPE,
    )
    assert process.stdout is not None
    assert process.stdout.readline() == b"ready\n"
    return process


def _process_state(pid: int) -> str | None:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return None


def _settled_state(pid: int) -> str | None:
    """Wait for /proc to settle: a reaped child disappears, an unreaped one stays "Z"."""
    deadline = time.monotonic() + 2
    state = _process_state(pid)
    while state not in (None, "Z") and time.monotonic() < deadline:
        time.sleep(0.01)
        state = _process_state(pid)
    return state


class _StandIn:
    """A child handle the swap starts and stops without talking to it."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self.retiring = True
        self.gone = False
        self.muted: set[str] = set()
        self.process = process

    def send(self, line: bytes) -> None:
        pass

    def close(self) -> None:
        pass


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="requires Linux /proc")
@pytest.mark.parametrize("branch", ["retired_child", "failed_candidate"])
def test_swap_reaps_the_child_it_kills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, branch: str
) -> None:
    stubborn = _stubborn_child()

    def stand_in(*_args: object, **_kwargs: object) -> _StandIn:
        return _StandIn(stubborn)

    monkeypatch.setattr(launcher, "_Child", stand_in)
    relay = launcher.Relay(
        [],
        site=tmp_path,
        stdin=io.BytesIO(),
        stdout=io.BytesIO(),
        interval=0.05,
        env={**os.environ, "AGENTNAVE_DATA_DIR": str(tmp_path / "data")},
    )
    monkeypatch.setattr(launcher, "_STOP_SECONDS", 0.02)

    def idle_always(_child: object) -> bool:
        return True

    def legacy() -> bool:
        return True

    def answer(*_args: object) -> dict[str, Any] | None:
        return {"result": {}} if branch == "retired_child" else None

    monkeypatch.setattr(relay, "_idle", idle_always)
    monkeypatch.setattr(relay, "_legacy", legacy)
    monkeypatch.setattr(relay, "_ask", answer)
    try:
        assert relay._swap() == ("swapped" if branch == "retired_child" else "failed")  # pyright: ignore[reportPrivateUsage]
        state = _settled_state(stubborn.pid)
        assert state is None, f"pid={stubborn.pid} left as {state} after a {branch} kill"
    finally:
        if stubborn.returncode is None:
            stubborn.kill()
        stubborn.wait()
        assert stubborn.stdout is not None
        stubborn.stdout.close()


def test_relay_passes_wait_tasks_through_and_swaps_only_after_they_end(tmp_path: Path) -> None:
    # The real server on 2026-07-28 with a host that accepts MCP Tasks (ADR-0131).
    flag = tmp_path / "finish"
    provider = tmp_path / ("claude.py" if os.name == "nt" else "claude")
    provider.write_text(
        "#!/usr/bin/env python3\nimport json,os,sys,time\n"
        "sys.stdin.read()\n"
        f"while not os.path.exists({str(flag)!r}):\n    time.sleep(0.05)\n"
        "print(json.dumps({'type':'result','result':'done','session_id':'s','is_error':False}))\n"
    )
    provider.chmod(0o755)
    if os.name == "nt":
        (tmp_path / "claude.cmd").write_text(f'@"{sys.executable}" -X utf8 "%~dp0claude.py" %*\n')
    data = tmp_path / "data"
    data.mkdir()
    host = Host(
        tmp_path,
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "AGENTNAVE_HOST": "hermes",
            "AGENTNAVE_EXCLUDED_PROVIDERS": "",
            "AGENTNAVE_DATA_DIR": str(data),
        },
        script_text=CLAUDE_OVER_PRINT + "from agentnave import mcp_server\nmcp_server.main()\n",
    )
    meta: dict[str, Any] = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "tasks host", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {
            "extensions": {"io.modelcontextprotocol/tasks": {}}
        },
    }

    def reply(method: str, params: dict[str, Any]) -> dict[str, Any]:
        host.sequence += 1
        host.send(
            {
                "jsonrpc": "2.0",
                "id": host.sequence,
                "method": method,
                "params": {**params, "_meta": meta},
            }
        )
        while "id" not in (message := json.loads(host.reader.readline())):
            host.notifications.append(message)
        assert message["id"] == host.sequence
        return message

    def poll(task_id: str) -> dict[str, Any]:
        return reply("tasks/get", {"taskId": task_id})["result"]

    try:
        started = reply(
            "tools/call",
            {
                "name": "start_agent",
                "arguments": {
                    "tasks": [{"role": "check", "provider": "claude", "prompt": "answer"}],
                    "cwd": str(tmp_path),
                },
            },
        )["result"]["structuredContent"]
        task = reply("tools/call", {"name": "wait", "arguments": {}})["result"]
        assert task["resultType"] == "task" and "content" not in task
        assert poll(task["taskId"])["status"] == "working"
        first = host.relay.child.process.pid
        host.install("1.1")
        time.sleep(0.5)
        assert host.relay.child.process.pid == first

        flag.touch()
        deadline = time.monotonic() + 15
        while (polled := poll(task["taskId"]))["status"] == "working":
            assert time.monotonic() < deadline
            time.sleep(0.1)
        update = polled["result"]["structuredContent"]["updates"][0]
        assert update["invocation_id"] == started["invocation_id"]
        assert update["status"] == "succeeded"

        # Delivered and ended, nothing is lost any more: the new install takes over.
        deadline = time.monotonic() + 30
        while host.relay.child.process.pid == first and time.monotonic() < deadline:
            time.sleep(0.05)
        assert host.relay.child.process.pid != first, (
            f"relay did not swap within 30s (update_failed={host.relay.update_failed})"
        )
        unknown = reply("tasks/get", {"taskId": task["taskId"]})
        assert unknown["error"]["code"] == -32602
    finally:
        host.writer.close()
        host.thread.join(10)
    assert host.code == [0]


@pytest.mark.skipif(sys.platform == "win32", reason="The Claude desktop watch is macOS only")
def test_claude_desktop_without_tasks_is_woken_by_a_background_watch(tmp_path: Path) -> None:
    """The real server process and a fake Claude desktop: dispatch, run the watch command the
    receipt gives in the background, and collect once it exits (ADR-0131)."""
    flag = tmp_path / "finish"
    write_fake_cli(
        tmp_path,
        "claude",
        "import json,os,sys,time\n"
        "sys.stdin.read()\n"
        f"while not os.path.exists({str(flag)!r}):\n    time.sleep(0.05)\n"
        "print(json.dumps({'type':'result','result':'done','session_id':'s','is_error':False}))\n",
    )
    data = tmp_path / "data"
    data.mkdir()
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
    host = Host(
        tmp_path,
        env={
            **inherited,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "AGENTNAVE_HOST": "claude",
            "CLAUDE_CODE_ENTRYPOINT": "claude-desktop",
            "AGENTNAVE_DATA_DIR": str(data),
        },
        # No Claude.app runs above the test, and the fake provider is the host's own CLI.
        script_text=CLAUDE_OVER_PRINT
        + "from agentnave import mcp_runtime, mcp_server\n"
        + "mcp_runtime.watch_host_cli_supported = lambda name: name == 'claude'\n"
        + "mcp_runtime.EXCLUDED_PROVIDERS = frozenset()\n"
        + "mcp_server.main()\n",
    )

    def call(name: str, arguments: dict[str, Any], *, tasks: bool = False) -> dict[str, Any]:
        meta = _tasks_meta()
        if not tasks:
            meta["io.modelcontextprotocol/clientCapabilities"] = {}
        return host.call("tools/call", {"name": name, "arguments": arguments, "_meta": meta})

    watcher: subprocess.Popen[str] | None = None
    try:
        started = call(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": "answer"}],
                "cwd": str(tmp_path),
                "wait": True,
            },
        )["structuredContent"]
        assert "wait" not in started  # nothing blocked the chat
        found = re.search(r"blocking wait\): (.+? --gather)\. ", started["next"])
        assert found is not None, started["next"]
        watcher = subprocess.Popen(
            shlex.split(found.group(1)), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        with pytest.raises(subprocess.TimeoutExpired):
            watcher.wait(1)

        # A request that declares tasks on the same connection still gets a wait task.
        task = call("wait", {}, tasks=True)
        assert task["resultType"] == "task"
        host.call("tasks/cancel", {"taskId": task["taskId"], "_meta": _tasks_meta()})

        flag.touch()
        output, errors = watcher.communicate(timeout=15)
        assert (watcher.returncode, output, errors) == (0, "ready\n", "")
        collected = call("wait", {"wait_seconds": 0, "gather": True})["structuredContent"]
        assert collected["all_finished"] is True
        (update,) = collected["updates"]
        assert update["invocation_id"] == started["invocation_id"]
        assert update["status"] == "succeeded" and "done" in json.dumps(update)
        assert host.relay.tasks_declared == {"yes": 1, "no": 2}
    finally:
        if watcher is not None and watcher.poll() is None:
            watcher.kill()
            watcher.wait()
        host.writer.close()
        host.thread.join(10)
    assert host.code == [0]


def _tasks_meta() -> dict[str, Any]:
    return {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "fake desktop", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {
            "extensions": {"io.modelcontextprotocol/tasks": {}}
        },
    }


def _slot(service: Path, version: str, *, broken: bool = False) -> Path:
    """An App-installed version whose own interpreter runs the code under test."""
    root = service / version
    env = root / "tools" / "agentnave"
    venv.create(env, with_pip=False, symlinks=os.name != "nt")
    site = env / "Lib/site-packages" if os.name == "nt" else next(env.glob("lib/*/site-packages"))
    dist = site / f"agentnave-{version}.dist-info"
    dist.mkdir()
    if not broken:
        (dist / "RECORD").touch()
        source = Path(launcher.__file__).parent.parent
        # Not as plain paths: those skip the .pth files inside, which pywin32 needs on Windows.
        nested = [
            f"import site; site.addsitedir({p!r})" for p in sys.path if p.endswith("site-packages")
        ]
        (site / "code.pth").write_text("\n".join([str(source), *nested]))
    (service / ".leases").mkdir(exist_ok=True)
    (service / ".leases" / f"{version}.lock").touch()
    (root / "gc-v1").write_text("1")
    return env


def _activate(service: Path, version: str) -> None:
    staging = service / "active.tmp"
    staging.write_text(json.dumps({"version": version, "bin": "unused"}))
    os.replace(staging, service / "active.json")


def test_a_live_connection_moves_to_the_version_the_app_activates(tmp_path: Path) -> None:
    service, data = tmp_path / "service", tmp_path / "data"
    one = _slot(service, "1.0.0")
    _slot(service, "1.1.0", broken=True)
    _slot(service, "1.2.0")
    _activate(service, "1.0.0")
    python = one / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    relay = subprocess.Popen(
        [
            python,
            "-c",
            "from agentnave import relay; relay.serve.__kwdefaults__['interval'] = 0.1; relay.main()",
        ],
        env={**os.environ, "AGENTNAVE_HOST": "codex", "AGENTNAVE_DATA_DIR": str(data)},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert relay.stdin is not None and relay.stdout is not None
    stdin, stdout = relay.stdin, relay.stdout
    sequence = 0

    def send(message: dict[str, Any]) -> None:
        stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        stdin.flush()

    def call(method: str, params: dict[str, Any]) -> dict[str, Any]:
        nonlocal sequence
        sequence += 1
        send({"id": sequence, "method": method, "params": params})
        while (reply := json.loads(stdout.readline())).get("id") != sequence:
            pass
        return reply["result"]

    def receipt(**wanted: object) -> dict[str, Any]:
        deadline = time.monotonic() + 30
        seen: dict[str, Any] = {}
        while time.monotonic() < deadline:
            for path in data.glob("connections/*.json"):
                with contextlib.suppress(OSError):
                    seen = json.loads(path.read_bytes())
                    if all(seen.get(key) == value for key, value in wanted.items()):
                        return seen
            time.sleep(0.05)
        raise AssertionError(f"no receipt with {wanted}: {seen}")

    def leased(version: str) -> bool:
        """Whether a collector is kept off this version; probed from another process."""
        probe = """
import os, sys
with open(sys.argv[1], "r+b") as lock:
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
"""
        lock = service / ".leases" / f"{version}.lock"
        done = subprocess.run([sys.executable, "-c", probe, lock], check=False, capture_output=True)
        return done.returncode != 0

    def servers() -> set[str]:
        """The versions whose interpreters currently run a server."""
        return {v for v in ("1.0.0", "1.1.0", "1.2.0") if leased(v)}

    try:
        call(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        )
        send({"method": "notifications/initialized"})
        tools = call("tools/list", {})
        assert receipt(follows_active=True).get("update_failed") is None
        assert servers() == {"1.0.0"}

        # A version that cannot start leaves the session on the old one and asks for the user.
        _activate(service, "1.1.0")
        receipt(update_failed=True)
        assert call("tools/list", {}) == tools
        assert servers() == {"1.0.0"}

        # Once a working version is active the same connection moves over.
        _activate(service, "1.2.0")
        deadline = time.monotonic() + 30
        while "1.2.0" not in servers() and time.monotonic() < deadline:
            time.sleep(0.1)
        receipt(update_failed=None, runtime_tools_hash=receipt()["host_tools_hash"])
        assert call("tools/list", {}) == tools
        assert servers() == {"1.0.0", "1.2.0"}  # the relay itself still runs from the first

        # Going back frees the version it leaves.
        _activate(service, "1.0.0")
        deadline = time.monotonic() + 30
        while "1.2.0" in servers() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert call("tools/list", {}) == tools
        assert servers() == {"1.0.0"}
        assert relay.poll() is None
    finally:
        stdin.close()
        relay.wait(30)
        stdout.close()
    assert relay.returncode == 0
    assert servers() == set()
