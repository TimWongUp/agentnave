"""The pseudo-terminal Claude Code runs in, and the process groups its tools start."""

from __future__ import annotations

import contextlib
import os
import select
import signal
import subprocess
import sys
import time

from agentnave.claude_tui.screen import Screen

# Imported only by the POSIX run path, so importing pure helpers works on Windows too.
STRIP_ENV = (
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SDK_HAS_HOST_AUTH_REFRESH",
    "CLAUDE_CODE_ACCOUNT_UUID",
    "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_HOST_SESSION_ID",
    "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_CODE_MESSAGING_SOCKET",
    "CLAUDE_CODE_MESSAGING_TOKEN",
    "CLAUDE_CODE_DESKTOP_APP_VERSION",
    "CLAUDE_CODE_EXECPATH",
    "CLAUDE_PID",
    "CLAUDE_EFFORT",
    "CLAUDE_CODE_SSE_PORT",
    "CLAUDE_AGENT_SDK_VERSION",
    "CLAUDE_PROJECT_DIR",
    "AGENTNAVE_CLAUDE_TMP",
    "AGENTNAVE_AGY_TMP",
)


STRIP_ENV_PREFIXES = ("HERDR_", "T3CODE_")


def _stripped_env(name: str) -> bool:
    if name in STRIP_ENV:
        return True
    key = name.upper() if os.name == "nt" else name
    return key.startswith(STRIP_ENV_PREFIXES)


def child_environment(executable: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _stripped_env(k)}
    paths = env.get("PATH", "").split(os.pathsep)
    if paths and paths[0] == os.path.dirname(sys.executable):
        paths.pop(0)
    env["PATH"] = os.pathsep.join([os.path.dirname(executable), *paths])
    env["TERM"] = "xterm-256color"
    if not env.get("AGENTNAVE_DISPATCHED"):
        env["AGENTNAVE_DISPATCHED"] = "1" if os.name == "nt" else str(os.getsid(0))
    return env


class Terminal:
    # Declared here: Windows type checking treats the POSIX-only __init__ as unreachable.
    screen: Screen
    outgoing: bytearray
    _cursor_replies: bytearray
    master: int
    process: subprocess.Popen[bytes]
    groups: set[int]
    groups_at: float

    def __init__(
        self,
        executable: str,
        args: list[str],
        extra_env: dict[str, str] | None = None,
        screen: type[Screen] = Screen,
    ) -> None:
        assert sys.platform != "win32"  # POSIX PTY runtime.
        import fcntl
        import struct
        import termios

        self.screen = screen()
        self.outgoing = bytearray()
        self.master, slave = os.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 200, 0, 0))
            self.process = subprocess.Popen(
                [executable, *args],
                stdin=slave,
                stdout=slave,
                stderr=slave,
                env={**child_environment(executable), **(extra_env or {})},
                close_fds=True,
            )
        except BaseException:
            os.close(self.master)
            raise
        finally:
            os.close(slave)
        os.set_blocking(self.master, False)
        self._cursor_replies = bytearray()
        # Refreshed while running: on cancellation Claude may exit before close() looks.
        self.groups = set()
        self.groups_at = 0.0

    def _drain_pty(self, *, write_outgoing: bool) -> None:
        if self._cursor_replies:
            try:
                count = os.write(self.master, self._cursor_replies[:65536])
                del self._cursor_replies[:count]
            except BlockingIOError:
                return
        if write_outgoing and self.outgoing and not self._cursor_replies:
            try:
                count = os.write(self.master, self.outgoing[:65536])
                del self.outgoing[:count]
            except BlockingIOError:
                pass

    def has_pending_outgoing(self) -> bool:
        return bool(self.outgoing)

    def cancel_pending_enter(self) -> None:
        if bytes(self.outgoing) == b"\r":
            self.outgoing.clear()

    def cancel_unsent_paste(self, expected: bytes) -> bool:
        if expected and bytes(self.outgoing) == expected:
            self.outgoing.clear()
            return True
        return False

    def flush_outgoing(self) -> None:
        """Write pending keystrokes/pastes only after hooks and screen state allow input."""
        if not self.outgoing and not self._cursor_replies:
            return
        _, writable, _ = select.select([], [self.master], [], 0)
        if writable:
            self._drain_pty(write_outgoing=True)

    def poll(self, *, write: bool = True) -> str:
        if time.monotonic() - self.groups_at >= 2:
            self.groups |= spawned_groups(self.process.pid)
            self.groups_at = time.monotonic()
        want_write = (write and bool(self.outgoing)) or bool(self._cursor_replies)
        readable, writable, _ = select.select(
            [self.master],
            [self.master] if want_write else [],
            [],
            0.05,
        )
        if readable:
            try:
                data = os.read(self.master, 65536)
            except OSError:
                data = b""
            self._cursor_replies.extend(b"\x1b[1;1R" * self.screen.feed(data))
        if writable:
            self._drain_pty(write_outgoing=write)
        return self.screen.text()

    def close(self, *, turn_finished: bool = False) -> None:
        """Stop Claude and the commands it started in their own process groups, within the
        supervisor's two-second grace: those groups would outlive the supervisor's cleanup."""
        assert sys.platform != "win32"  # POSIX PTY runtime.
        groups = self.groups.copy()
        master: int | None = self.master
        own_session = os.getsid(0)
        # Only the direct child of our dedicated supervisor owns this entire session.
        if not (
            own_session == os.getppid() == os.getpgrp()
            and os.environ.get("AGENTNAVE_DISPATCHED") == str(own_session)
        ):
            own_session = None
        try:
            groups |= spawned_groups(self.process.pid, session=own_session)
            signal_groups(groups, signal.SIGTERM)
            if turn_finished:
                # A finished transcript can survive a terminal disconnect. Deliver EOF/EIO
                # to the CLI's TTY first, then give its TERM handler a short chance to exit.
                fd, master = master, None
                os.close(fd)
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=0.25 if turn_finished else 1.0)
                except subprocess.TimeoutExpired:
                    if own_session is None:
                        groups |= spawned_groups(self.process.pid)
        finally:
            try:
                try:
                    if self.process.poll() is None:
                        self.process.kill()
                        self.process.wait()
                    if own_session is not None:
                        # Cancellation can reparent tools before the helper sees them.
                        groups |= spawned_groups(self.process.pid, session=own_session)
                finally:
                    signal_groups(groups, signal.SIGKILL)
            finally:
                if master is not None:
                    os.close(master)


def spawned_groups(root: int, *, session: int | None = None) -> set[int]:
    """Groups containing descendants of root, other than this helper's own group."""
    assert sys.platform != "win32"  # POSIX PTY runtime.
    try:
        listing = subprocess.run(
            ["ps", "-A", "-o", "pid=,ppid=,pgid="],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        ).stdout
    except (subprocess.TimeoutExpired, OSError):
        # A wedged ps must not hang cleanup; the tree is best-effort here.
        return set()
    children: dict[int, list[int]] = {}
    groups: dict[int, int] = {}
    for line in listing.splitlines():
        fields = line.split()
        if len(fields) == 3 and all(field.isdigit() for field in fields):
            pid, ppid, pgid = (int(field) for field in fields)
            children.setdefault(ppid, []).append(pid)
            groups[pid] = pgid
    found: set[int] = set()
    stack = [root]
    while stack:
        for child in children.get(stack.pop(), []):
            found.add(child)
            stack.append(child)
    own = os.getpgrp()
    # A group can outlive its leader while another member is still a descendant.
    found_groups = {groups[pid] for pid in found if groups[pid] != own}
    if session is not None:
        for pid, group in groups.items():
            if group != own and group not in found_groups:
                with contextlib.suppress(OSError):
                    if os.getsid(pid) == session:
                        found_groups.add(group)
    return found_groups


def signal_groups(groups: set[int], signum: int) -> None:
    assert sys.platform != "win32"  # POSIX PTY runtime.
    for group in groups:
        with contextlib.suppress(OSError):
            os.killpg(group, signum)
