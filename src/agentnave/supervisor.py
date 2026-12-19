"""Dedicated POSIX process-group leader used by :mod:`agentnave.processes`."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import suppress


def _hold_sigterm(_signum: int, _frame: object) -> None:
    return


def _restore_sigterm() -> None:
    signal.signal(signal.SIGTERM, signal.SIG_DFL)


def _write_status(status_fd: int, payload: dict[str, object]) -> None:
    """Report to the server; a server that is gone (killed) is no reason to stop here, since
    the thread watching it still has to end the process group."""
    data = (json.dumps(payload, ensure_ascii=False) + "\n").encode()
    try:
        os.write(status_fd, data[:16_384])
    except OSError:
        pass
    finally:
        with suppress(OSError):
            os.close(status_fd)


def _end_with_parent(parent: int) -> None:
    """Stop the whole group once the server is gone: nobody remains to collect or cancel it."""
    if os.name == "nt":
        return  # POSIX only; Windows relies on its kill-on-close Job Object.
    while os.getppid() == parent:
        time.sleep(1.0)
    group = os.getpgid(0)
    os.killpg(group, signal.SIGTERM)  # this supervisor holds SIGTERM; the provider does not
    time.sleep(2.0)
    os.killpg(group, signal.SIGKILL)


def main() -> int:
    if len(sys.argv) < 3:
        return 2
    status_fd = int(sys.argv[1])
    provider_argv = sys.argv[2:]
    signal.signal(signal.SIGTERM, _hold_sigterm)
    # The server names itself: it may die before this line, and getppid() then names its adopter.
    parent = int(os.environ.pop("AGENTNAVE_SERVER_PID", os.getppid()))
    if os.getppid() != parent:
        return 0  # nobody remains to collect the provider's work
    # Name this session so a relay that a daemon carried out of it no longer reads as dispatched.
    if os.name != "nt":
        os.environ["AGENTNAVE_DISPATCHED"] = str(os.getsid(0))
    # Started after the fork: preexec_fn is unsafe in a multi-threaded process.
    watcher = threading.Thread(target=_end_with_parent, args=(parent,), daemon=True)
    try:
        provider = subprocess.Popen(provider_argv, preexec_fn=_restore_sigterm)
    except OSError as exc:
        watcher.start()
        _write_status(status_fd, {"kind": "launch_error", "message": str(exc)[:512]})
    else:
        watcher.start()
        _write_status(status_fd, {"kind": "exit", "returncode": provider.wait()})
    while True:
        signal.pause()  # pyright: ignore[reportAttributeAccessIssue,reportUnknownMemberType]


if __name__ == "__main__":
    raise SystemExit(main())
