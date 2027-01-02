import importlib
import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_meeting_skill_matches_the_manager_parts_it_shares() -> None:
    # agn-meeting is built from agn-manager; editing one without the other drifts.
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "sync_skills.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_a_lost_shared_marker_fails_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    spec = importlib.util.spec_from_file_location(
        "sync_skills", ROOT / "scripts" / "sync_skills.py"
    )
    assert spec and spec.loader
    sync = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sync)
    target = tmp_path / "agn-meeting"
    shutil.copytree(sync.TARGET, target)
    skill = target / "SKILL.md"
    text = skill.read_text(encoding="utf-8")
    skill.write_text(text.replace("<!-- shared:closing -->\n", "", 1), encoding="utf-8")
    monkeypatch.setattr(sync, "TARGET", target)
    with pytest.raises(SystemExit, match="closing"):
        sync.built()


def test_all_builtin_skill_frontmatters_are_valid_single_line_yaml() -> None:
    """Every built-in Skill frontmatter must parse cleanly as YAML and keep description single-line unquoted."""
    skill_files = sorted((ROOT / "skills").glob("agn-*/SKILL.md"))
    assert len(skill_files) == 8

    yaml_mod = None
    if importlib.util.find_spec("yaml") is not None:
        yaml_mod = importlib.import_module("yaml")

    for path in skill_files:
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        assert lines and lines[0] == "---", f"{path}: missing opening ---"
        end = lines.index("---", 1)
        fm_lines = lines[1:end]
        fm_text = "\n".join(fm_lines)

        entries: dict[str, str] = {}
        for line in fm_lines:
            assert re.match(r"^[a-z0-9-]+:\s+\S", line), (
                f"{path}: invalid single-line YAML mapping entry {line!r}"
            )
            key, value = line.split(":", 1)
            entries[key] = value.strip()

        assert entries.get("name") == path.parent.name, f"{path}: name mismatch"
        desc = entries.get("description", "")
        assert desc, f"{path}: empty description"
        assert "\n" not in desc, f"{path}: multiline description"
        assert desc[0] not in {'"', "'"} and desc[-1] not in {'"', "'"}, (
            f"{path}: description must be unquoted for apps/tray/src/hosts/skill.rs"
        )
        assert ": " not in desc and not desc.endswith(":"), (
            f"{path}: unquoted YAML scalar description contains ': ' or trailing ':'"
        )
        assert " #" not in desc, f"{path}: unquoted YAML scalar description contains ' #'"
        assert desc[0] not in "-?[]{},>|*&!%@`#", (
            f"{path}: unquoted YAML scalar description starts with indicator {desc[0]!r}"
        )

        if yaml_mod is not None:
            raw_parsed: object = yaml_mod.safe_load(fm_text)
            assert isinstance(raw_parsed, dict), (
                f"{path}: YAML frontmatter did not parse to mapping"
            )
            parsed = cast(dict[str, object], raw_parsed)
            assert parsed.get("name") == path.parent.name
            assert parsed.get("description") == desc
