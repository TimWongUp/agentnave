"""The commands agn-setup tells a headless bot to run, run as written."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILL = (ROOT / "skills/agn-setup/SKILL.md").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs/linux-headless.md").read_text(encoding="utf-8")


def _block(text: str, marker: str) -> str:
    """The one bash block of `text` that contains `marker`."""
    # Only blocks at the margin: an indented heredoc would not run when copied as it is.
    blocks = re.findall(r"^```bash\n(.*?)^```$", text, re.M | re.S)
    (found,) = [block for block in blocks if marker in block]
    return found


def _check_config(data: Path) -> tuple[int, str]:
    script = _block(SKILL, "read_decision_key").split("<<'PY'\n")[1].split("\nPY\n")[0]
    run = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "AGENTNAVE_DATA_DIR": str(data), "PYTHONUTF8": "1"},
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert not run.stderr, run.stderr
    return run.returncode, run.stdout


def test_config_check_reports_files_list_members_does_not_read(tmp_path: Path) -> None:
    (tmp_path / "members.json").write_text('{"version": 1, "clis": {}, "modes": {}}')
    assert _check_config(tmp_path)[0] == 0

    (tmp_path / "seats.json").write_text('{"version": 1, "picker": "decision", "seats": []}')
    code, output = _check_config(tmp_path)
    assert code == 1 and "no key is configured for gemini" in output
    secret = "never-print-this"
    (tmp_path / "decision-keys.json").write_text(
        json.dumps({"version": 1, "keys": {"gemini": secret}})
    )
    assert _check_config(tmp_path)[0] == 0

    for name in ("decision-model.json", "decision-keys.json", "settings.json"):
        saved = (tmp_path / name).read_text() if (tmp_path / name).exists() else None
        (tmp_path / name).write_text(f'{{"{secret}')
        code, output = _check_config(tmp_path)
        assert code == 1 and name in output
        assert name != "decision-keys.json" or secret not in output
        (tmp_path / name).unlink() if saved is None else (tmp_path / name).write_text(saved)


@pytest.mark.skipif(os.name == "nt", reason="the guide is for Linux shells")
@pytest.mark.parametrize("text", [SKILL, GUIDE], ids=["skill", "guide"])
@pytest.mark.parametrize("ships_setup", [True, False])
def test_skill_install_never_loses_an_installed_skill(
    tmp_path: Path, text: str, ships_setup: bool
) -> None:
    source, home, dest = tmp_path / "src", tmp_path / "home", tmp_path / "home/skills"
    home.mkdir()
    shipped = ["agn-manager", "agn-swarm", "agn-meeting", "agn-review"]
    for name in [*shipped, *(["agn-setup"] if ships_setup else [])]:
        (source / name).mkdir(parents=True)
        (source / name / "SKILL.md").write_text("new")
    body = _block(text, "/agentnave/bin/python\" -c 'import agentnave, pathlib")
    body = body[body.index('mkdir -p "$DEST"') :]

    def install(main: str) -> None:
        script = f'SRC="{source}"; DEST="{dest}"; MAIN={main}; EXTRA=""\n{body}'
        env = {**os.environ, "HOME": str(home)}
        subprocess.run(["bash", "-c", script], env=env, check=False, capture_output=True)

    for name in ("manager", "fleet", "review"):
        (dest / f"agentnave-{name}").mkdir(parents=True)
        (dest / f"agentnave-{name}/SKILL.md").write_text("former")
    install("agn-manager")
    # Former names go to the backup once replaced; review was not chosen, so its copy stays.
    assert [path.name for path in dest.glob("agentnave-*")] == ["agentnave-review"]
    assert len(list(home.glob("agentnave-skill-backup-*/agentnave-*/SKILL.md"))) == 2
    assert (dest / "agn-manager/SKILL.md").read_text() == "new"
    assert (dest / "agn-swarm/SKILL.md").read_text() == "new"
    (dest / "agn-setup").mkdir(exist_ok=True)
    (dest / "agn-setup/SKILL.md").write_text("mine")
    for _ in range(3):  # at once: backups must not share a name
        install("agn-manager")
    assert (dest / "agn-setup/SKILL.md").read_text() == ("new" if ships_setup else "mine")
    assert not list(dest.glob("*/agentnave-*"))
    backups = list(home.glob("agentnave-skill-backup-*/agn-setup/SKILL.md"))
    assert ("mine" in [path.read_text() for path in backups]) == ships_setup

    install("agn-meeting")
    assert not (dest / "agn-swarm").exists()
    assert (dest / "agn-meeting").is_dir() and not (dest / "agn-manager").exists()


@pytest.mark.skipif(os.name == "nt", reason="the guide is for Linux shells")
def test_backup_of_keys_is_private_and_never_reused(tmp_path: Path) -> None:
    data = tmp_path / ".agentnave"
    data.mkdir(mode=0o755)
    (data / "decision-keys.json").write_text("{}")
    script = _block(SKILL, "Backup directory: $B")
    env = {**os.environ, "HOME": str(tmp_path), "AGENTNAVE_DATA_DIR": str(data)}
    for _ in range(2):
        subprocess.run(["bash", "-c", script], env=env, check=True, capture_output=True)
    backups = list(tmp_path.glob("agentnave-backup-*"))
    assert len(backups) == 2
    assert all(path.stat().st_mode & 0o077 == 0 for path in backups)
    assert all((path / ".agentnave/decision-keys.json").is_file() for path in backups)
