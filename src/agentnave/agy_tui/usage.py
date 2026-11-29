"""agy's Models & Quota panel, read through its TUI and printed as `agy -p /usage` printed it.

One tab-separated row per limit window: group, window, remaining percent and, when the window
is spent or counting down, its reset instant in RFC 3339 (ADR-0136). Stdlib only.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta

from agentnave.agy_tui import (
    Run,
    Turn,
    close,
    open_terminal,
    private_dir,
    require_version,
    settings,
)
from agentnave.claude_tui.screen import ANSI
from agentnave.claude_tui.terminal import Terminal

# The whole query stays inside the service's own bound for it.
USAGE_TIMEOUT = 40.0
# Typed too fast after the slash, Enter only closes the command menu.
COMMAND_SETTLE = 1.5
PANEL_TIMEOUT = 15.0
SCROLL_SETTLE = 0.5
_MAX_PAGES = 6
_PAGE_DOWN = b"\x1b[6~"

PANEL_TITLE = "Models & Quota"
# The panel names its groups in capitals; the rows keep the names print mode used.
GROUP_NAMES = {
    "GEMINI MODELS": "Gemini Models",
    "CLAUDE AND GPT MODELS": "Claude and GPT models",
}
_GROUP = re.compile(r"[A-Z0-9][A-Z0-9 &/.-]*MODELS")
_WINDOW = re.compile(r".+ Limit Remaining")
_PERCENT = re.compile(r"\[[^\]]*\]\s*(\d+(?:\.\d+)?)%")
_REFRESH = re.compile(r"Refreshes in ((?:\d+[dhms]\s*)+)")
_UNITS = {"d": "days", "h": "hours", "m": "minutes", "s": "seconds"}

type Rows = dict[tuple[str, str], tuple[str, str | None]]


def refresh_at(text: str, now: datetime) -> datetime | None:
    """ "Refreshes in 3d 15h 19m" as an instant from now."""
    match = _REFRESH.search(text)
    if match is None:
        return None
    delta = timedelta(
        **{_UNITS[unit]: int(n) for n, unit in re.findall(r"(\d+)([dhms])", match.group(1))}
    )
    return now + delta


def panel_rows(screen: str, now: datetime) -> Rows:
    """The windows the panel shows on this screen, keyed by group and window."""
    lines = [line.strip() for line in ANSI.sub("", screen).splitlines()]
    try:
        start = next(i for i, line in enumerate(lines) if line.endswith(PANEL_TITLE))
    except StopIteration:
        return {}
    rows: Rows = {}
    group = window = percent = None
    for line in lines[start + 1 :]:
        if _GROUP.fullmatch(line):
            group, window, percent = GROUP_NAMES.get(line, line.title()), None, None
        elif group is not None and _WINDOW.fullmatch(line):
            window, percent = line, None
        elif group is not None and window is not None and (match := _PERCENT.search(line)):
            percent = match.group(1)
            rows[group, window] = (percent, None)
        elif group is not None and window is not None and percent is not None:
            reset = refresh_at(line, now)
            if reset is not None:
                stamp = reset.replace(microsecond=0).isoformat().replace("+00:00", "Z")
                rows[group, window] = (percent, stamp)
            window = percent = None
    return rows


def format_rows(rows: Rows) -> str:
    return "".join(
        "\t".join((group, window, f"{percent}%", *([reset] if reset else []))) + "\n"
        for (group, window), (percent, reset) in rows.items()
    )


def _settled(run: Run, seconds: float) -> str:
    deadline = time.monotonic() + seconds
    screen = run.poll()
    while time.monotonic() < deadline:
        screen = run.poll()
    return screen


def merge_page(rows: Rows, page: Rows) -> None:
    """A window cut at the screen's edge reads without its reset time; keep the whole one."""
    for key, value in page.items():
        if value[1] is not None or key not in rows:
            rows[key] = value


def read_panel(run: Run, deadline: float) -> Rows:
    """Asks for /usage, then pages down until the screen stops moving."""
    run.terminal.outgoing.extend(b"/usage")
    _settled(run, COMMAND_SETTLE)
    run.terminal.outgoing.extend(b"\r")
    panel_deadline = min(deadline, time.monotonic() + PANEL_TIMEOUT)
    rows: Rows = {}
    while time.monotonic() < panel_deadline and not run.exited():
        screen = run.poll()
        if (rows := panel_rows(screen, datetime.now(UTC))) and "esc Close" in screen:
            break
    if not rows:
        return {}
    # A window cut at the bottom of the screen reads again whole on the next page.
    screen = _settled(run, SCROLL_SETTLE)
    merge_page(rows, panel_rows(screen, datetime.now(UTC)))
    for _ in range(_MAX_PAGES):
        if time.monotonic() >= deadline:
            break
        run.terminal.outgoing.extend(_PAGE_DOWN)
        previous, screen = screen, _settled(run, SCROLL_SETTLE)
        if screen == previous:
            break
        merge_page(rows, panel_rows(screen, datetime.now(UTC)))
    run.terminal.outgoing.extend(b"\x1b")
    return rows


def usage_main(executable: str) -> int:
    turn = Turn(None)
    rows: Rows = {}
    deadline = time.monotonic() + USAGE_TIMEOUT
    try:
        require_version(executable)
        # In the service's own scratch directory, removed with it if this run is killed.
        directory = private_dir(os.getcwd())
        terminal: Terminal | None = None
        try:
            args = ["--settings", settings(os.getcwd()), "--log-file", str(directory / "agy.log")]
            terminal = open_terminal(executable, args, {})
            run = Run(terminal, turn, directory / "agy.log")
            if run.await_ready(max(0.0, deadline - time.monotonic())):
                rows = read_panel(run, deadline)
        finally:
            try:
                if terminal is not None:
                    close(terminal)
            finally:
                shutil.rmtree(directory, ignore_errors=True)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        turn.block(str(exc))
    if not rows:
        print(turn.error or "agy showed no Models & Quota panel", file=sys.stderr)
        return 1
    sys.stdout.write(format_rows(rows))
    sys.stdout.flush()
    return 0
