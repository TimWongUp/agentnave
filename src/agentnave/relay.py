"""Thin STDIO relay in front of an MCP server, so hosts pick up an upgraded install by themselves.

Hosts keep one MCP process for as long as they run. The launchers therefore start this relay,
which runs the real server as a child and forwards JSON-RPC lines both ways. When the installed
distribution changes on disk, or the App activates another version (ADR-0164), and the child is
idle, the relay starts a new child, replays the host's initialize handshake to it, and retires the
old one; the host never sees a disconnect.
Hosts on the 2026-07-28 protocol have no handshake: the relay reuses their request envelope and
hands their open subscriptions/listen streams to the new child instead.

Idle means no request is in flight either way, apart from listen streams, and no invocation is
running or holding an unread result. Saved conversations reload after a swap. Only the standard library is used and
everything is imported at start, so the relay keeps working after the install it came from has
been replaced.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import queue
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO, cast
from uuid import uuid4

from agentnave.service_lease import active_env, hold, owned

type Fingerprint = tuple[tuple[str, int], ...]
type Message = dict[str, Any]


@dataclass(frozen=True)
class Install:
    """A server this relay can run; `env` is the version directory to lease while it does."""

    command: tuple[str, ...]
    site: Path
    env: Path | None = None


INTERVAL = 5.0
_RETRY_LIMIT = 300.0
_BUSY_REPORT = 600.0
_PROBE_SECONDS = 15.0
_START_SECONDS = 60.0
_STOP_SECONDS = 15.0
_RELAY_ID = "agentnave-relay"
# Live relays touch their file every few seconds; older ones were left by a relay that died.
_STALE_CONNECTION_SECONDS = 3600.0
# The tray ignores fault records older than this (ADR-0088); relays clear them when they write one.
_FAULT_RETENTION_SECONDS = 86400.0
# A host that closes as the server exits has its EOF handled a moment after the server's.
_HOST_EOF_GRACE_SECONDS = 1.0
# A relay killed between writing and replacing leaves its staging file; pruning finds it by name.
_STAGING_PREFIX = ".tmp-"
_BOSSES_KEPT = 8
# Must stay aligned with host.NATIVE_SESSION_ENV; kept here so the relay imports only stdlib + lease.
_NATIVE_SESSION_ENV = {"claude": "CLAUDE_CODE_SESSION_ID"}
SESSION_ENV = "AGENTNAVE_MANAGER_SESSION"
STARTED_ENV = "AGENTNAVE_MANAGER_STARTED_AT"
# 2026-07-28 and later hosts skip initialize; every request carries this envelope instead.
_PROTOCOL_KEY = "io.modelcontextprotocol/protocolVersion"
_CAPABILITIES_KEY = "io.modelcontextprotocol/clientCapabilities"
_ENVELOPE_KEYS = (
    _PROTOCOL_KEY,
    "io.modelcontextprotocol/clientInfo",
    _CAPABILITIES_KEY,
)
_TASKS_EXTENSION = "io.modelcontextprotocol/tasks"
_SERVER_INFO_KEY = "io.modelcontextprotocol/serverInfo"
_SUBSCRIPTION_KEY = "io.modelcontextprotocol/subscriptionId"


def main() -> None:
    """Entry point of `agentnave-mcp`; one connection identity survives child upgrades."""
    env = {
        # The server never uses a worker channel its host inherited (as worker_env.py does,
        # which this launcher may not import). os.environ has upper-case names on Windows.
        **{k: v for k, v in os.environ.items() if not k.startswith("AGENTNAVE_WORKER_")},
        SESSION_ENV: uuid4().hex,
        STARTED_ENV: datetime.now(UTC).isoformat(),
    }
    own = Path(sys.prefix)
    with hold():
        result = serve(
            command("agentnave.mcp_server"),
            # The same lookup as for the active version, so the two compare equal.
            site=_site_packages(own) if owned(own) else None,
            env=env,
            follow=(lambda: _active_install(own)) if owned(own) else None,
        )
    # After a termination signal the thread reading the host's stdin may still be blocked on it,
    # and finalizing the interpreter around that read aborts the process.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(result)


def command(module: str, python: str = sys.executable) -> list[str]:
    # -P keeps the caller's cwd off sys.path, as the console scripts do.
    return [python, "-P", "-c", f"from {module} import main; main()"]


def _site_packages(env: Path) -> Path:
    if os.name == "nt":
        return env / "Lib" / "site-packages"
    return next(env.glob("lib/python3*/site-packages"), env / "lib")


def _active_install(own: Path) -> Install | None:
    """The version the App now points hosts at; None outside its installs or while unreadable."""
    env = active_env(own)
    if env is None:
        return None
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return Install(tuple(command("agentnave.mcp_server", str(python))), _site_packages(env), env)


def fingerprint(site: Path) -> Fingerprint | None:
    """Name and RECORD time of the installed distribution; None while missing or mid-install."""
    try:
        found = tuple(
            sorted(
                (path.name, (path / "RECORD").stat().st_mtime_ns)
                for path in site.glob("agentnave-*.dist-info")
            )
        )
    except OSError:
        return None
    return found or None


def _dispatched(value: str | None) -> bool:
    """Whether a dispatched provider started this relay, judged when it starts.

    POSIX names the supervisor's session: a daemon the provider spawned leaves that session
    and may later serve a boss, so the inherited value alone does not mark it. Windows keeps
    the plain marker because its Job Object, not a session, bounds the tree.
    """
    if os.name == "nt":
        return value == "1"
    return bool(value) and value.isdigit() and int(value) == os.getsid(0)


def _parent_pid() -> int | None:
    """The direct POSIX host PID that started this relay (ADR-0088).

    Windows console launchers insert a short-lived trampoline exe that exits alongside the relay,
    so recording its PID would misclassify still-open hosts as stopped.
    """
    if os.name == "nt":
        return None
    pid = os.getppid()
    return pid if pid > 1 else None


def _prune_connections(directory: Path, max_age: float = _STALE_CONNECTION_SECONDS) -> None:
    """Remove observations of relays that died without deleting their own file, and staging
    files a relay killed mid-write left behind (older relays named them tmp*)."""
    with contextlib.suppress(OSError):
        for path in directory.iterdir():
            name = path.name
            if not (name.endswith(".json") or name.startswith((_STAGING_PREFIX, "tmp"))):
                continue
            with contextlib.suppress(OSError):
                status = path.lstat()
                if stat.S_ISREG(status.st_mode) and time.time() - status.st_mtime > max_age:
                    path.unlink(missing_ok=True)


def _site() -> Path:
    return Path(__file__).resolve().parent.parent


class _Child:
    def __init__(
        self,
        command: Sequence[str],
        on_line: Callable[[_Child, bytes], None],
        *,
        env: dict[str, str] | None = None,
        retiring: bool = False,
    ) -> None:
        # A child that is not yet serving, or no longer, may exit without ending the relay.
        self.retiring = retiring
        self.gone = False  # its output ended; guarded by the relay's lock
        # Listen streams handed over in a swap whose extra ack the host must not see.
        self.muted: set[str] = set()
        # Its own session: suspending the host stops the host's process group, this relay with
        # it, and work already started must go on; the server ends when its stdin closes.
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=env,
            start_new_session=True,
        )
        self.outbox: queue.Queue[bytes | None] = queue.Queue()
        threading.Thread(target=self._write, daemon=True).start()
        threading.Thread(target=self._read, args=(on_line,), daemon=True).start()

    def send(self, line: bytes) -> None:
        self.outbox.put(line)

    def close(self) -> None:
        self.outbox.put(None)

    def _write(self) -> None:
        stdin = self.process.stdin
        assert stdin is not None
        try:
            while (line := self.outbox.get()) is not None:
                stdin.write(line)
                stdin.flush()
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                stdin.close()

    def _read(self, on_line: Callable[[_Child, bytes], None]) -> None:
        stdout = self.process.stdout
        assert stdout is not None
        for line in stdout:
            on_line(self, line)
        on_line(self, b"")


def _messages(line: bytes) -> list[Message]:
    try:
        data: Any = json.loads(line)
    except ValueError:
        return []
    items = cast(list[Any], data if isinstance(data, list) else [data])
    return [cast(Message, item) for item in items if isinstance(item, dict)]


def _object(value: Any) -> Message | None:
    return cast(Message, value) if isinstance(value, dict) else None


def _key(value: object) -> str:
    return json.dumps(value)


def _host_session_id(host: str | None, env: Mapping[str, str]) -> str | None:
    """Same fallback order as host.host_session_id when a tool call omits manager_session_id."""
    injected = env.get("AGENTNAVE_HOST_SESSION_ID")
    if injected is not None:
        return injected
    name = _NATIVE_SESSION_ENV.get(host or "")
    if name is None:
        return None
    return env.get(name, "").strip() or None


def _boss_key(host: str | None, session_id: object) -> str | None:
    """The key a boss chat's workspace is owned by, as native_sessions.boss_key computes it."""
    if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 200:
        return None
    identity = json.dumps([host, session_id], ensure_ascii=False).encode()
    return "s-" + hashlib.sha256(identity).hexdigest()[:32]


def _version(result: Message | None) -> str | None:
    result = result or {}
    meta = _object(result.get("_meta")) or {}
    info = _object(result.get("serverInfo")) or _object(meta.get(_SERVER_INFO_KEY)) or {}
    return str(info.get("version", "")) or None


def _probe_reply(message: Message) -> bool:
    """A reply to this relay's own probe, which never was a host request."""
    return "method" not in message and str(message.get("id", "")).startswith(f"{_RELAY_ID}-")


def _stop(process: subprocess.Popen[bytes]) -> None:
    """Stop a child and reap it, so no zombie stays behind after the relay swaps."""
    try:
        process.wait(_STOP_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(_STOP_SECONDS)


def _tools_hash(result: Message | None) -> tuple[str, str] | None:
    """Hashes of the tool names and of the full definitions.

    The tray compares names only: a host that keeps the old list still reaches every tool, while
    a tool it has never seen, or that is gone, needs the user (ADR-0022, ADR-0164).
    """
    if not result or result.get("nextCursor"):
        return None  # Partial/paginated lists cannot prove that the full interface was delivered.
    tools = result.get("tools")
    if not isinstance(tools, list) or not tools:
        return None  # Empty lists do not establish a usable runtime interface.
    entries = [_object(t) for t in cast(list[Any], tools)]
    if any(t is None for t in entries):
        return None
    ordered = sorted(cast(list[Message], entries), key=lambda t: str(t.get("name")))
    names, full = (
        hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        for body in ([t.get("name") for t in ordered], ordered)
    )
    return names, full


class Relay:
    def __init__(
        self,
        command: Sequence[str],
        *,
        site: Path,
        stdin: BinaryIO,
        stdout: BinaryIO,
        interval: float,
        env: dict[str, str] | None = None,
        follow: Callable[[], Install | None] | None = None,
    ) -> None:
        self.install = Install(tuple(command), site)
        self.follow = follow
        # Holds the version directory the current child runs from, when it is not the relay's own.
        self.lease = contextlib.ExitStack()
        self.update_failed = False
        self.env = env
        self.stdin = stdin
        self.stdout = stdout
        self.interval = interval
        self.lock = threading.Lock()
        self.out_lock = threading.Lock()
        self.connection_lock = threading.Lock()
        self.closing = threading.Event()
        self.stopped = threading.Event()
        # Set once host_left has finished, so the entry point never exits in the middle of it.
        self.left = threading.Event()
        self.host_pending: set[str] = set()
        self.host_methods: dict[str, str] = {}
        # Tool calls of this connection that did and did not declare MCP Tasks: the host decides per
        # request, and a wait without it blocks the chat (ADR-0131).
        self.tasks_declared = {"yes": 0, "no": 0}
        # Boss chats this connection spoke for, latest last: the tray finds the workspace of a
        # terminal whose CLI runs this relay (ADR-0103).
        self.bosses: list[str] = []
        self.child_pending: set[str] = set()
        self.paused = False
        self.held: list[bytes] = []
        self.initialize: Message | None = None
        self.initialized: bytes | None = None
        self.envelope: Message | None = None
        # Open subscriptions/listen requests; their reply is a stream that lasts the connection.
        self.listens: dict[str, Message] = {}
        self.replies: dict[str, queue.Queue[Message]] = {}
        self.sequence = 0
        self.code = 0
        effective_env = env if env is not None else os.environ
        self.host = effective_env.get("AGENTNAVE_HOST")
        self.host_app = effective_env.get("AGENTNAVE_HOST_APP")
        self.dispatched = _dispatched(effective_env.get("AGENTNAVE_DISPATCHED"))
        self.parent_pid = _parent_pid()
        self.connection_path = (
            Path(effective_env.get("AGENTNAVE_DATA_DIR") or Path.home() / ".agentnave")
            / "connections"
            / f"{os.getpid()}-{uuid4().hex}.json"
        )
        self.fault_path = (
            self.connection_path.parent.parent / "connection-faults" / (self.connection_path.name)
        )
        self.started_ms = time.time_ns() // 1_000_000
        # The connection file's content as last written, guarded by connection_lock.
        self.connection_written: bytes | None = None
        self.runtime_version: str | None = None
        self.runtime_tools_hash: str | None = None
        self.host_tools_hash: str | None = None
        # The full definitions the host was last given; a swap that changes them tells the host.
        self.host_definitions: str | None = None
        self.guard_path = self.connection_path.parent.parent / "update-guard.json"
        self._guard_mtime_ns: int | None = None
        self._traffic_seq = 0
        self.activity: Message | None = None
        self.child = _Child(self.install.command, self._from_child, env=self.env)

    def _guard_stamp(self) -> int | None:
        try:
            st = self.guard_path.lstat()
        except OSError:
            return None
        if not stat.S_ISREG(st.st_mode):
            return None
        return st.st_mtime_ns

    def _probe_activity(self) -> None:
        """Probe the active child's restart_safe and blockers for tray update preflight."""
        if not self.host:
            return
        probe_started_ms = time.time_ns() // 1_000_000
        with self.lock:
            if self.closing.is_set() or self.stopped.is_set():
                return
            handshake_done = self._legacy() or self.envelope is not None
            before_in_flight = len(self.host_pending) + len(self.child_pending)
            before_seq = self._traffic_seq
            child = self.child
        if not handshake_done:
            self.activity = {
                "verified": False,
                "restart_safe": False,
                "in_flight": before_in_flight,
                "blockers": [
                    {
                        "kind": "unverified",
                        "count": 1,
                        "summary": "Host connection has not completed initialization handshake",
                        "action": "Wait briefly or confirm this host has no unfinished tasks, then retry",
                    }
                ],
                "checked_ms": probe_started_ms,
            }
            return
        reply = self._ask(child, "tools/call", {"name": "list_invocations", "arguments": {}})
        result = _object(reply.get("result")) if reply else None
        listed = (
            _object(result.get("structuredContent"))
            if result and not result.get("isError")
            else None
        )
        if listed is not None and "invocations" not in listed:
            listed = _object(listed.get("result"))
        with self.lock:
            after_in_flight = len(self.host_pending) + len(self.child_pending)
            traffic_changed = self._traffic_seq != before_seq
        in_flight = max(before_in_flight, after_in_flight)
        if listed is None or not isinstance(listed.get("restart_safe"), bool):
            self.activity = {
                "verified": False,
                "restart_safe": False,
                "in_flight": in_flight,
                "blockers": [
                    {
                        "kind": "unverified",
                        "count": 1,
                        "summary": "Unable to verify current service process state",
                        "action": "Confirm this host has no unfinished tasks, reconnect or close it, then retry the update",
                    }
                ],
                "checked_ms": probe_started_ms,
            }
            return
        invocations = listed.get("invocations")
        items = (
            [_object(item) for item in cast(list[Any], invocations)]
            if isinstance(invocations, list)
            else []
        )
        unsettled = any(
            item is None or item.get("status") == "running" or not item.get("result_read")
            for item in items
        )
        raw_blockers = listed.get("blockers")
        blockers: list[Message] = (
            [b for b in (_object(x) for x in cast(list[Any], raw_blockers)) if b is not None]
            if isinstance(raw_blockers, list)
            else []
        )
        if in_flight > 0 or traffic_changed:
            blockers.append(
                {
                    "kind": "in_flight_request",
                    "count": max(in_flight, 1),
                    "summary": (
                        f"{in_flight} host request(s) currently in flight"
                        if in_flight > 0
                        else "New host traffic occurred during the probe"
                    ),
                    "action": "Wait for current requests to return, then retry the update",
                }
            )
        safe = (
            bool(listed.get("restart_safe"))
            and not unsettled
            and in_flight == 0
            and not traffic_changed
        )
        activity: Message = {
            "verified": True,
            "restart_safe": safe,
            "in_flight": in_flight,
            "blockers": blockers,
            "checked_ms": probe_started_ms,
        }
        raw_bots_version = listed.get("bots_version")
        if type(raw_bots_version) is int and raw_bots_version >= 1:
            activity["bots_version"] = raw_bots_version
        self.activity = activity

    def run(self) -> int:
        threading.Thread(target=self._from_host, daemon=True).start()
        installed = (self.install.site, fingerprint(self.install.site))
        candidate: tuple[Path, Fingerprint | None] | None = None
        retry_delay = self.interval
        retry_at = 0.0
        since = 0.0
        reported = False
        step = min(self.interval, 0.5)
        next_tick = time.monotonic() + self.interval
        while not self.stopped.wait(step):
            now = time.monotonic()
            guard_stamp = self._guard_stamp()
            guard_changed = guard_stamp is not None and guard_stamp != self._guard_mtime_ns
            if guard_changed:
                self._guard_mtime_ns = guard_stamp
                self._probe_activity()
                self._publish_connection()
            elif guard_stamp is None:
                self._guard_mtime_ns = None
            if now < next_tick:
                continue
            next_tick = now + self.interval
            if not guard_changed:
                self._probe_activity()
                self._publish_connection()
            target = (self.follow() if self.follow else None) or self.install
            stamp = fingerprint(target.site)
            # Mid-install here is worth waiting for; an active version is meant to be complete,
            # so one that is not gets tried, and reported when it cannot start.
            seen = (target.site, stamp) if stamp or target.site != self.install.site else None
            if seen is None or seen == installed:
                candidate, self.update_failed = None, False
                continue
            if seen != candidate:
                # Wait one more interval for the install to settle.
                self.update_failed = False
                candidate, retry_delay, retry_at, since, reported = (
                    seen,
                    self.interval,
                    0.0,
                    time.monotonic(),
                    False,
                )
                continue
            if time.monotonic() < retry_at:
                continue
            outcome = self._swap(target)
            if outcome == "swapped":
                installed = seen
            elif outcome == "failed":
                # A new install may fail to start once (e.g. still being written); back off, retry.
                # From the second failure on the tray asks the user to reconnect (ADR-0164).
                self.update_failed = retry_delay > self.interval
                retry_delay = min(_RETRY_LIMIT, retry_delay * 2)
                retry_at = time.monotonic() + retry_delay
            elif not reported and time.monotonic() - since > _BUSY_REPORT:
                reported = True
                print(f"agentnave relay: update waiting, {self._busy_reason()}", file=sys.stderr)
        if self.stopped.is_set():
            self.closing.wait(_HOST_EOF_GRACE_SECONDS)
        with self.connection_lock:
            left = self.closing.is_set()
            if not left:  # the server quit on its own; a host close ends it
                self._drop_connection()
                self._record_fault()
        if left:
            self.left.wait()  # the host's own close is still writing the receipt and exit code
        self.lease.close()
        return self.code

    def _publish_connection(self) -> None:
        """Best-effort, private observation; never contains prompts, tool bodies or credentials."""
        with self.connection_lock:
            self._write_connection()

    def _end_connection(self) -> None:
        """Keep proof that a host which closed normally loaded the tools; it no longer runs."""
        with self.connection_lock:
            if self.stopped.is_set():  # the server quit first; that is no normal close
                self._drop_connection()
            else:
                self._write_connection(ended_ms=time.time_ns() // 1_000_000)

    def _drop_connection(self) -> None:
        with contextlib.suppress(OSError):
            self.connection_path.unlink(missing_ok=True)

    def _record_fault(self) -> None:
        """Leave a private note that the server died under a host that had not left (ADR-0088)."""
        if not self.host or self.dispatched:
            return
        if self.parent_pid is not None and os.getppid() != self.parent_pid:
            return
        payload: Message = {
            "version": 1,
            "host": self.host,
            "started_ms": self.started_ms,
            "fault_ms": time.time_ns() // 1_000_000,
            "reason": "service_exited",
        }
        if self.host_app:
            payload["host_app"] = self.host_app
        if self.parent_pid is not None:
            payload["parent_pid"] = self.parent_pid
        path = self.fault_path
        try:
            if path.parent.is_symlink() or path.parent.parent.is_symlink():
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            _prune_connections(path.parent, _FAULT_RETENTION_SECONDS)
            with tempfile.NamedTemporaryFile(
                dir=path.parent, prefix=_STAGING_PREFIX, delete=False
            ) as output:
                temporary = Path(output.name)
                try:
                    output.write(json.dumps(payload).encode())
                    output.close()
                    os.replace(temporary, path)
                finally:
                    temporary.unlink(missing_ok=True)
        except OSError:
            pass  # Tray observations must never break the transport.

    def _write_connection(self, *, ended_ms: int | None = None) -> None:
        with self.lock:
            if (
                (ended_ms is None and (self.closing.is_set() or self.stopped.is_set()))
                or not self.host
                or not self.host_tools_hash  # nothing delivered, so nothing to prove
            ):
                return
            payload: Message = {
                "version": 1,
                "host": self.host,
                "started_ms": self.started_ms,
                "runtime_version": self.runtime_version,
                "runtime_tools_hash": self.runtime_tools_hash,
                "host_tools_hash": self.host_tools_hash,
            }
            if self.host_app:
                payload["host_app"] = self.host_app
            if self.follow is not None:
                payload["follows_active"] = True
            if self.update_failed:
                payload["update_failed"] = True
            if ended_ms is not None:
                payload["ended_ms"] = ended_ms
            if self.dispatched:
                payload["dispatched"] = True
            if self.bosses:
                payload["bosses"] = self.bosses
            if any(self.tasks_declared.values()):
                payload["tasks_declared"] = dict(self.tasks_declared)
            if self.activity is not None:
                payload["activity"] = self.activity
        path = self.connection_path
        body = json.dumps(payload).encode()
        try:
            if path.parent.is_symlink() or path.parent.parent.is_symlink():
                return
            if body == self.connection_written:
                # Unchanged: the tray only needs a fresh modification time.
                with contextlib.suppress(FileNotFoundError):
                    os.utime(path)
                    return
            self.connection_written = None
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                _prune_connections(path.parent)  # once, as this relay first publishes
            with tempfile.NamedTemporaryFile(
                dir=path.parent, prefix=_STAGING_PREFIX, delete=False
            ) as output:
                temporary = Path(output.name)
                try:
                    output.write(body)
                    output.close()
                    os.replace(temporary, path)
                    self.connection_written = body
                finally:
                    temporary.unlink(missing_ok=True)
        except OSError:
            pass  # Tray observations must never break the transport.

    def _legacy(self) -> bool:
        return self.initialize is not None and self.initialized is not None

    def _busy_reason(self) -> str:
        with self.lock:
            if not self._legacy() and self.envelope is None:
                return "the host has not finished the MCP handshake"
            if self.host_pending or self.child_pending:
                return (
                    f"{len(self.host_pending)} host and {len(self.child_pending)} server "
                    "requests are unanswered"
                )
        return "an invocation is running or holds an unread result"

    # Host -> child

    def _from_host(self) -> None:
        for line in self.stdin:
            with self.lock:
                if self.paused:
                    self.held.append(line)
                    continue
                self._note_host(line)
                self.child.send(line)
        self.host_left()

    def host_left(self) -> None:
        """The host closed its end, or told the relay to stop (ADR-0097); only the first counts."""
        with self.lock:
            if self.closing.is_set():
                return
            self.closing.set()
            child = self.child
            child.retiring = True  # the host left; the child's exit is expected
            self._release_held()
            child.close()
        # Wait briefly for any in-flight reply flush (held under out_lock) to finish updating
        # host_tools_hash before writing the ended receipt; bound the wait so a stalled host
        # stdout cannot block host_left() from recording ended_ms.
        if self.out_lock.acquire(timeout=1):
            self.out_lock.release()
        self._end_connection()
        self.code = child.process.wait()
        self.stopped.set()
        self.left.set()

    def _release_held(self) -> None:
        """Hand over what the host sent during a swap, in order; the caller holds the lock."""
        held, self.held = self.held, []
        for line in held:
            self._note_host(line)
            self.child.send(line)

    def _note_host(self, line: bytes) -> None:
        for message in _messages(line):
            method = message.get("method")
            if "id" in message and method is not None:
                meta = _object((_object(message.get("params")) or {}).get("_meta")) or {}
                if _PROTOCOL_KEY in meta and method != "initialize":
                    self.envelope = {key: meta[key] for key in _ENVELOPE_KEYS if key in meta}
                if method == "subscriptions/listen":
                    self.listens[_key(message["id"])] = message
                else:
                    self.host_pending.add(_key(message["id"]))
                    self._traffic_seq += 1
                self.host_methods[_key(message["id"])] = str(method)
            elif "id" in message:
                self.child_pending.discard(_key(message["id"]))
            if method == "notifications/cancelled":
                # A cancelled request may never get a reply.
                params = _object(message.get("params")) or {}
                self.host_pending.discard(_key(params.get("requestId")))
                self.host_methods.pop(_key(params.get("requestId")), None)
                self.listens.pop(_key(params.get("requestId")), None)
            elif method == "initialize":
                self.initialize = message
            elif method == "notifications/initialized":
                self.initialized = line
            elif method == "tools/call":
                params = _object(message.get("params")) or {}
                arguments = _object(params.get("arguments")) or {}
                self._note_boss(arguments.get("manager_session_id"))
                capabilities = _object((_object(params.get("_meta")) or {}).get(_CAPABILITIES_KEY))
                extensions = _object((capabilities or {}).get("extensions")) or {}
                self.tasks_declared["yes" if _TASKS_EXTENSION in extensions else "no"] += 1

    def _note_boss(self, session_id: object) -> None:
        if session_id is None:
            env = self.env if self.env is not None else os.environ
            session_id = _host_session_id(self.host, env)
        key = _boss_key(self.host, session_id)
        if key is None or (self.bosses and self.bosses[-1] == key):
            return
        with contextlib.suppress(ValueError):
            self.bosses.remove(key)
        self.bosses = [*self.bosses, key][-_BOSSES_KEPT:]

    # Child -> host

    def _from_child(self, child: _Child, line: bytes) -> None:
        if not line:
            with self.lock:
                child.gone, expected = True, child.retiring
            if not expected:
                self.code = child.process.wait() or 1  # the server quit on its own
                self.stopped.set()
            return
        messages = _messages(line)
        if len(messages) == 1 and "method" not in messages[0]:
            reply = self.replies.get(str(messages[0].get("id")))
            if reply is not None:
                reply.put(messages[0])
                return
            if _probe_reply(messages[0]):
                return  # A probe that timed out: the host never saw the request, nor its reply.
        with self.lock:
            rewritten = False
            delivered = None
            completed: list[str] = []
            if child.muted or child is not self.child:
                kept = [m for m in messages if not self._muted(child, m)]
                if not kept:
                    return
                rewritten, messages = len(kept) < len(messages), kept
            for message in messages:
                if "id" in message and "method" in message:
                    self.child_pending.add(_key(message["id"]))
                    self._traffic_seq += 1
                elif "id" in message:
                    ident = _key(message["id"])
                    completed.append(ident)
                    self.listens.pop(ident, None)
                    method = self.host_methods.pop(ident, None)
                    result = _object(message.get("result"))
                    if method in ("initialize", "server/discover") and result:
                        self.runtime_version = _version(result)
                    elif (
                        method is not None
                        and child is self.child
                        and result
                        and (stamped := _version(result))
                    ):
                        # 2026-07-28 results carry serverInfo too, so hosts that never send
                        # server/discover still show which runtime answered. Only the active
                        # child's answer to a host request counts: a swap candidate's late reply
                        # to a timed-out probe does not.
                        self.runtime_version = stamped
                    if method == "initialize" and result:
                        capabilities = _object(result.get("capabilities")) or {}
                        tools = _object(capabilities.get("tools"))
                        # Only a legacy handshake advertises tool change notifications; hosts on
                        # 2026-07-28 and later are told by the notification a swap writes.
                        if tools is not None and (
                            str(result.get("protocolVersion", "")) < "2026-07-28"
                        ):
                            tools["listChanged"] = True
                            rewritten = True
                    elif method == "tools/list":
                        delivered = _tools_hash(result)
                        self.runtime_tools_hash = delivered[0] if delivered else None
                elif message.get("method") == "notifications/cancelled":
                    params = _object(message.get("params")) or {}
                    self.child_pending.discard(_key(params.get("requestId")))
        with self.out_lock:
            self.stdout.write(
                (json.dumps(messages[0] if len(messages) == 1 else messages).encode() + b"\n")
                if rewritten
                else line
            )
            self.stdout.flush()
            with self.lock:
                self.host_pending.difference_update(completed)
                if delivered:
                    self.host_tools_hash, self.host_definitions = delivered
        self._publish_connection()

    def _muted(self, child: _Child, message: Message) -> bool:
        if "method" not in message:
            # Only the serving child answers the host. A child on its way in or out ends the
            # streams it holds as it closes, while the host's own go on with the other one.
            return child is not self.child
        if message["method"] != "notifications/subscriptions/acknowledged":
            return False
        meta = _object((_object(message.get("params")) or {}).get("_meta")) or {}
        ident = _key(meta.get(_SUBSCRIPTION_KEY))
        if ident not in child.muted:
            return False
        child.muted.discard(ident)  # the host already has this stream's ack
        return True

    def _ask(self, child: _Child, method: str, params: Message) -> Message | None:
        if self.envelope is not None and not self._legacy():
            params = {**params, "_meta": self.envelope}
        self.sequence += 1
        ident = f"{_RELAY_ID}-{self.sequence}"
        reply: queue.Queue[Message] = queue.Queue()
        self.replies[ident] = reply
        line = json.dumps({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
        child.send(line.encode() + b"\n")
        starting = method in ("initialize", "server/discover")
        deadline = time.monotonic() + (_START_SECONDS if starting else _PROBE_SECONDS)
        try:
            while (
                child.process.poll() is None
                and not self.closing.is_set()
                and time.monotonic() < deadline
            ):
                try:
                    return reply.get(timeout=0.2)
                except queue.Empty:
                    continue
            return None
        finally:
            self.replies.pop(ident, None)

    # Swapping

    def _quiet(self) -> bool:
        return not (self.host_pending or self.child_pending)

    def _idle(self, child: _Child) -> bool | None:
        """Whether nothing would be lost; None when the child cannot say."""
        reply = self._ask(child, "tools/call", {"name": "list_invocations", "arguments": {}})
        result = _object(reply.get("result")) if reply else None
        if result is None or result.get("isError"):
            return None
        listed = _object(result.get("structuredContent"))
        if listed is not None and "invocations" not in listed:
            listed = _object(listed.get("result"))
        safe: Any = listed.get("restart_safe") if listed else None
        invocations: Any = listed.get("invocations") if listed else None
        if not isinstance(safe, bool) or not isinstance(invocations, list):
            return None
        if not safe:
            return False
        items = [_object(item) for item in cast(list[Any], invocations)]
        return all(
            item is not None and item.get("status") != "running" and item.get("result_read")
            for item in items
        )

    def _swap(self, target: Install | None = None) -> str:
        """Return "swapped", "busy" (try again later) or "failed" (no swap without the user)."""
        target = target or self.install
        with self.lock:
            if (
                self.closing.is_set()
                or not (self._legacy() or self.envelope is not None)
                or not self._quiet()
            ):
                return "busy"
            self.paused = True
            old = self.child
        new: _Child | None = None
        lease = contextlib.ExitStack()
        try:
            idle = self._idle(old)
            if not idle:
                return "failed" if idle is None else "busy"
            with self.lock:
                if not self._quiet() or self.closing.is_set() or self.stopped.is_set():
                    return "busy"
            try:
                if target.env is not None:
                    lease.enter_context(hold(target.env))
                new = _Child(target.command, self._from_child, env=self.env, retiring=True)
            except OSError:
                return "failed"
            if self.initialize is not None and self.initialized is not None:
                params = _object(self.initialize.get("params")) or {}
                reply = self._ask(new, "initialize", params)
                if reply and "result" in reply:
                    new.send(self.initialized)
            else:
                reply = self._ask(new, "server/discover", {})
            if not reply or "result" not in reply:
                return "failed"
            with self.lock:
                listens = list(self.listens.values())
                new.muted.update(self.listens)
            for message in listens:
                new.send(json.dumps(message).encode() + b"\n")
            tools_reply = self._ask(new, "tools/list", {}) if self.host_tools_hash else None
            current = _tools_hash(_object(tools_reply.get("result")) if tools_reply else None)
            if self.host_tools_hash and current is None:
                return "failed"  # the host could not be told what changed
            if ((self.follow and self.follow()) or target) != target:
                return "busy"  # the App has moved on meanwhile
            # The old child keeps the session until the new one is known to be able to take it.
            with self.lock:
                if self.closing.is_set():
                    return "busy"
                if new.gone:
                    return "failed"
                old.retiring, new.retiring = True, False
                self.child, new = new, None
                self.lease, lease = lease, self.lease
                self.install, self.update_failed = target, False
                self.runtime_version = _version(_object(reply.get("result")))
                self.runtime_tools_hash = current[0] if current else None
                changed = current is not None and current[1] != self.host_definitions
            old.close()
            _stop(old.process)
            self._publish_connection()
            if changed:
                # Hosts cache the tool list across the swap, so every protocol version is told
                # when the new child publishes a different one.
                with self.out_lock:
                    self.stdout.write(
                        b'{"jsonrpc":"2.0","method":"notifications/tools/list_changed"}\n'
                    )
                    self.stdout.flush()
            print("agentnave relay: switched to the updated installation", file=sys.stderr)
            return "swapped"
        finally:
            if new is not None:
                new.close()
                _stop(new.process)
            lease.close()  # the replaced child's version, or the one that did not take over
            with self.lock:
                self._release_held()
                self.paused = False


def serve(
    command: Sequence[str],
    *,
    site: Path | None = None,
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None,
    interval: float = INTERVAL,
    env: dict[str, str] | None = None,
    follow: Callable[[], Install | None] | None = None,
) -> int:
    """Relay one host connection until the host closes it; returns the exit code."""
    relay = Relay(
        command,
        site=site or _site(),
        stdin=stdin or sys.stdin.buffer,
        stdout=stdout or sys.stdout.buffer,
        interval=interval,
        env=env,
        follow=follow,
    )
    with _termination_signals(relay.host_left):
        return relay.run()


@contextlib.contextmanager
def _termination_signals(on_signal: Callable[[], None]) -> Generator[None]:
    """Treat SIGTERM and SIGINT as the host closing the connection (ADR-0097).

    A host that quits may signal its MCP processes instead of closing stdin. The C-level handler
    only writes the signal number to a socket, so nothing in signal context takes a lock or does
    I/O; an ordinary thread reads it and runs the close. Only the main thread can register
    handlers; elsewhere (tests, embedding) nothing is installed.
    """
    names = [name for name in ("SIGTERM", "SIGINT") if hasattr(signal, name)]
    if threading.current_thread() is not threading.main_thread() or not names:
        yield
        return
    reader, writer = socket.socketpair()
    writer.setblocking(False)

    def watch() -> None:
        with reader:
            while reader.recv(16):
                on_signal()

    threading.Thread(target=watch, daemon=True).start()
    previous = {
        name: signal.signal(getattr(signal, name), _ignore) or signal.SIG_DFL for name in names
    }
    wakeup = signal.set_wakeup_fd(writer.fileno(), warn_on_full_buffer=False)
    try:
        yield
    finally:
        signal.set_wakeup_fd(wakeup)
        for name, handler in previous.items():
            signal.signal(getattr(signal, name), handler)
        writer.close()  # ends the watcher's recv


def _ignore(_signum: int, _frame: object) -> None:
    """The Python-level handler does nothing; the wakeup socket carries the signal."""
