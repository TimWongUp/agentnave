"""Exercise the release upload guard without touching GitHub."""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("state", ["true", "false", "unavailable"])
def test_only_a_confirmed_draft_allows_replacing_assets(state: str) -> None:
    bash = "bash"
    if sys.platform == "win32":
        # Match Actions' shell: bash. System32/bash.exe launches WSL instead.
        git_exec = subprocess.check_output(["git", "--exec-path"], text=True).strip()
        bash = next(
            str(path)
            for root in Path(git_exec).parents
            if (path := root / "bin/bash.exe").is_file()
        )
    result = subprocess.run(
        [
            bash,
            "-c",
            """
            RELEASE_TAG=v1.2.3
            gh() {
                case "$1 $2" in
                    "release view")
                        [[ "$state" != unavailable ]] || return 1
                        echo "$state" ;;
                    "release upload") printf '%s\\n' "$@" ;;
                    *) return 2 ;;
                esac
            }
            state=$1
            source .github/scripts/upload_draft.sh "installer file" latest.json
            """,
            "test",
            state,
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
    )
    if state == "true":
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "release",
            "upload",
            "v1.2.3",
            "installer file",
            "latest.json",
            "--clobber",
        ]
    else:
        assert result.returncode != 0
        assert not result.stdout
