"""Fake CLIs must read prompts as UTF-8 whatever the system code page is."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from fake_cli import fake_cli_launcher, write_fake_cli


def test_a_fake_cli_reads_utf8_under_another_system_encoding(tmp_path: Path) -> None:
    script = write_fake_cli(
        tmp_path, "echo-cli", "import sys\nfor line in sys.stdin: print(ascii(line.strip()))\n"
    )
    # What GitHub's Windows has: no UTF-8 mode. POSIX needs a locale that is not UTF-8 as well.
    env = {**os.environ, "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0", "LC_ALL": "C"}
    env.pop("PYTHONIOENCODING", None)
    prompt = "任务 · 附注"
    done = subprocess.run(
        [str(fake_cli_launcher(script))],
        input=f"{prompt}\n".encode(),
        capture_output=True,
        env=env,
        timeout=30,
        check=True,
    )
    assert done.stdout.decode().strip() == ascii(prompt)


def test_windows_wrappers_run_python_in_utf8_mode() -> None:
    """Only GitHub's Windows run, after the merge, shows a wrapper that forgets this."""
    wrapper = re.compile(r'@"\{sys\.executable\}"(?! -X utf8 )')
    offenders = [
        f"{path.name}:{number}"
        for path in sorted(Path(__file__).parent.rglob("*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if wrapper.search(line)
    ]
    assert not offenders, f"Use write_fake_cli, or pass -X utf8 to Python: {offenders}"
