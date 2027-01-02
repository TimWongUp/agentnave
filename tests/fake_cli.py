"""Helper to install a Python fake provider CLI that also runs on Windows."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def write_fake_cli(directory: Path, name: str, body: str) -> Path:
    """Write a fake executable `name` whose Python source is body.

    POSIX gets a shebang script; Windows gets name.py plus the name.cmd wrapper it resolves.
    Prompts arrive as UTF-8, which Python would otherwise read in the system code page or locale;
    both launchers therefore turn UTF-8 mode on (a shebang takes a single argument).
    """
    script = directory / (f"{name}.py" if os.name == "nt" else name)
    script.write_text(f"#!{sys.executable} -Xutf8\n{body}", encoding="utf-8")
    script.chmod(0o755)
    if os.name == "nt":
        (directory / f"{name}.cmd").write_text(
            f'@"{sys.executable}" -X utf8 "%~dp0{name}.py" %*\n', encoding="utf-8"
        )
    return script


def fake_cli_launcher(script: Path) -> Path:
    """What to execute for a script `write_fake_cli` returned: the wrapper on Windows."""
    return script.with_suffix(".cmd") if os.name == "nt" else script


# Each new fake process owns a fresh session. print_command passes --resume=ID;
# the single-turn wrapper uses --resume ID.
CLAUDE_SESSION = (
    "import sys, uuid\n"
    "session = next((arg.split('=', 1)[1] for arg in sys.argv if arg.startswith('--resume=')), None)\n"
    "if '--resume' in sys.argv: session = sys.argv[sys.argv.index('--resume') + 1]\n"
    "if session is None: session = uuid.uuid4().hex\n"
)


# Fake Claude CLIs speak `--print` stream-json, which Claude dispatch no longer uses (ADR-0056).
# The suite's autouse fixture switches Claude to it in-process; a child Python process that
# dispatches to a fake Claude runs this first to do the same.
CLAUDE_OVER_PRINT = (
    "from agentnave.adapters.claude import ClaudeAdapter, print_command\n"
    "ClaudeAdapter.prepare = print_command\n"
    "ClaudeAdapter.can_answer_questions = lambda _self, _request: False\n"
    "ClaudeAdapter.supports_steer = lambda _self, _request: False\n"
)
