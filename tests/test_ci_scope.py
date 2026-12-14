from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import ci_scope  # noqa: E402

LINUX = '["ubuntu-latest"]'
ALL = '["ubuntu-latest", "macos-latest", "windows-latest"]'
CONTRACT = " ".join(ci_scope.CONTRACT_TESTS)


def plan(*changes: tuple[str, str], event: str = "pull_request") -> dict[str, str]:
    return ci_scope.decide(list(changes), event, release=False)


def test_rename_is_delete_plus_add_and_copy_adds() -> None:
    raw = "R087\0docs/a.md\0docs/b.md\0C100\0x.py\0y.py\0D\0gone.rs\0M\0kept.js\0"
    assert ci_scope.parse_name_status(raw) == [
        ("D", "docs/a.md"),
        ("A", "docs/b.md"),
        ("A", "y.py"),
        ("D", "gone.rs"),
        ("M", "kept.js"),
    ]


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        # Docs, renamed or deleted: review checks only.
        ([("D", "docs/a.md"), ("A", "docs/b.md"), ("M", "README.md")], (LINUX, "", "", "none")),
        # Pure UI: Node, macOS Rust and the Python contract tests.
        ([("D", "apps/tray/ui/chat-bot-rooms.js")], (LINUX, CONTRACT, "", "macos")),
        ([("M", "apps/tray/ui/tests/bots.test.cjs")], (LINUX, "", "", "none")),
        ([("M", "apps/tray/src/main.rs")], (LINUX, CONTRACT, "", "all")),
        # Skills: sync and contract tests on Linux, plus macOS Rust embedding.
        (
            [("M", "skills/agentnave-manager/SKILL.md")],
            (LINUX, f"{CONTRACT} tests/test_skill_sync.py", "", "macos"),
        ),
        # Backend: the whole suite on Linux; platform code adds its tests elsewhere.
        ([("M", "src/agentnave/members.py")], (LINUX, "tests", "", "none")),
        # One test file or a mapped script: only its tests.
        (
            [("M", "tests/test_review_checks.py")],
            (LINUX, "tests/test_review_checks.py", "", "none"),
        ),
        ([("D", "tests/test_gone.py")], (LINUX, "", "", "none")),
        # A mapped script also runs the guard that every platform branch is mapped.
        (
            [("M", "scripts/review_checks.py")],
            (LINUX, "tests/test_ci_scope.py tests/test_review_checks.py", "", "none"),
        ),
        # Review findings: macOS-only installer tests, Windows junction removal.
        (
            [("M", "scripts/local_install_data.py")],
            (
                ALL,
                "tests/test_ci_scope.py tests/test_local_install.py",
                "tests/test_local_install.py",
                "none",
            ),
        ),
        (
            [("M", "src/agentnave/retention.py")],
            (ALL, "tests", "tests/test_retention.py", "none"),
        ),
        (
            [("M", "tests/test_locks.py")],
            (ALL, "tests/test_locks.py", "tests/test_locks.py", "none"),
        ),
        (
            [("M", "src/agentnave/wait_guidance.py")],
            (ALL, "tests", "tests/test_wait_guidance.py tests/test_wait_tasks.py", "none"),
        ),
        ([("M", "src/agentnave/t3_env.py")], (LINUX, "tests", "", "none")),
        # Names that are not plain existing test files never reach the output.
        ([("A", "tests/test_new_file.py")], (LINUX, "tests", "", "none")),
        ([("A", "tests/test_$(id).py")], (LINUX, "tests", "", "none")),
        ([("M", "tests/fake_cli.py")], (LINUX, "tests", "", "none")),
        (
            [("M", "src/agentnave/locks.py")],
            (ALL, "tests", "tests/test_locks.py tests/test_retention.py", "all"),
        ),
        (
            [("M", "src/agentnave/claude_tui/terminal.py")],
            (
                ALL,
                "tests",
                "tests/test_claude_tui.py tests/test_windows_agy_terminal.py"
                " tests/test_windows_claude_terminal.py",
                "none",
            ),
        ),
    ],
)
def test_pull_request_scope(changes: list[tuple[str, str]], expected: tuple[str, ...]) -> None:
    result = plan(*changes)
    assert (
        result["python_os"],
        result["linux_tests"],
        result["platform_tests"],
        result["tray"],
    ) == expected


@pytest.mark.parametrize(
    "change",
    [
        ("D", "src/agentnave/retention.py"),
        ("M", "src/agentnave/schema.sql"),
        ("M", ".github/workflows/tray.yml"),
        ("D", "skills/agentnave-manager/SKILL.md"),
        ("M", "pyproject.toml"),
        ("A", "newfile.txt"),
    ],
)
def test_shared_ci_and_unknown_paths_run_everything(change: tuple[str, str]) -> None:
    result = plan(change)
    assert (result["python_os"], result["platform_tests"], result["tray"]) == (ALL, "tests", "all")
    assert result["reason"].startswith("full:")


def test_release_and_undecidable_diffs_run_everything() -> None:
    assert ci_scope.decide([("M", "docs/a.md")], "push", release=True)["tray"] == "all"
    for base, event in [("0" * 40, "push"), ("f" * 40, "push"), ("HEAD", "workflow_dispatch")]:
        changes = ci_scope.changed_paths(event, base, "HEAD")
        assert isinstance(changes, str)
        assert ci_scope.decide(changes, event, release=False)["platform_tests"] == "tests"


def test_every_platform_branch_outside_full_paths_is_mapped() -> None:
    root = ci_scope.ROOT
    branching = {
        path.relative_to(root).as_posix()
        for top in ("src/agentnave", "scripts")
        for path in (root / top).rglob("*.py")
        if ci_scope.PLATFORM_MARK.search(path.read_text(encoding="utf-8"))
    }
    unmapped = {
        path
        for path in branching
        if path not in ci_scope.FULL_PATHS
        and not any(key.endswith("/") and path.startswith(key) for key in ci_scope.PLATFORM_CODE)
        and path not in ci_scope.PLATFORM_CODE
    }
    assert not unmapped


@pytest.mark.parametrize("test", sorted(ci_scope.PLATFORM_TESTS))
def test_changing_a_mapped_platform_test_alone_runs_it_on_every_platform(test: str) -> None:
    result = plan(("M", test))
    assert (result["python_os"], result["linux_tests"], result["platform_tests"]) == (
        ALL,
        test,
        test,
    )


@pytest.mark.parametrize(
    "changes",
    [
        [("D", "tests/test_locks.py")],
        [("D", "tests/test_locks.py"), ("A", "tests/test_file_locks.py")],
        [("D", "scripts/dispatch_fixture.py")],
        [("D", "tests/test_members.py")],
        [("D", "apps/tray/src/data.rs"), ("A", "apps/tray/src/csp.rs")],
    ],
)
def test_removing_a_mapped_file_runs_everything(changes: list[tuple[str, str]]) -> None:
    assert plan(*changes)["reason"].startswith("full:")


def test_content_security_policy_change_runs_the_node_tests_that_read_it() -> None:
    assert plan(("M", "apps/tray/src/data.rs"))["node"] == "true"
    assert plan(("M", "apps/tray/src/main.rs"))["node"] == "false"


def test_main_push_keeps_builds_without_tests() -> None:
    result = plan(("M", "src/agentnave/locks.py"), event="push")
    assert (result["python_os"], result["linux_tests"], result["lint"]) == (ALL, "", "false")
    assert (result["package"], result["tray"], result["node"]) == ("all", "build", "false")
    assert plan(("M", "docs/a.md"), event="push")["tray"] == "none"


def test_mapped_files_exist() -> None:
    root = ci_scope.ROOT
    assert all((root / key).exists() for key in ci_scope.PLATFORM_CODE)
    assert all((root / t).is_file() for tests in ci_scope.PLATFORM_CODE.values() for t in tests)
    assert all((root / test).is_file() for test in ci_scope.SKILL_TESTS)
    assert all((root / path).is_file() for path in ci_scope.SCRIPT_TESTS)
    assert all((root / t).is_file() for tests in ci_scope.SCRIPT_TESTS.values() for t in tests)
    assert all((root / path).is_file() for path in ci_scope.NODE_READS | ci_scope.TRAY_READS)
