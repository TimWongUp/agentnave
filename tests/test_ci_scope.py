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
        # Each expectation is (linux_tests, local_tests, local_tray); the macOS and Windows
        # checks are listed for a run by hand, never run by pull request CI.
        # Docs, renamed or deleted: review checks only.
        ([("D", "docs/a.md"), ("A", "docs/b.md"), ("M", "README.md")], ("", "", "none")),
        # Pure UI: Node, the Python contract tests, and Rust on macOS by hand.
        ([("D", "apps/tray/ui/chat-bot-rooms.js")], (CONTRACT, "", "macos")),
        ([("M", "apps/tray/ui/tests/bots.test.cjs")], ("", "", "none")),
        ([("M", "apps/tray/src/main.rs")], (CONTRACT, "", "all")),
        # Skills: sync and contract tests on Linux, plus Rust on macOS by hand.
        (
            [("M", "skills/agn-manager/SKILL.md")],
            (f"{CONTRACT} tests/test_skill_sync.py", "", "macos"),
        ),
        # Backend: the whole suite on Linux; platform code lists its tests for a local run.
        ([("M", "src/agentnave/members.py")], ("tests", "", "none")),
        # One test file or a mapped script: only its tests.
        (
            [("M", "tests/test_review_checks.py")],
            ("tests/test_review_checks.py", "", "none"),
        ),
        ([("D", "tests/test_gone.py")], ("", "", "none")),
        # A mapped script also runs the guard that every platform branch is mapped.
        (
            [("M", "scripts/review_checks.py")],
            ("tests/test_ci_scope.py tests/test_review_checks.py", "", "none"),
        ),
        # Review findings: macOS-only installer tests, Windows junction removal.
        (
            [("M", "scripts/local_install_data.py")],
            (
                "tests/test_ci_scope.py tests/test_local_install.py",
                "tests/test_local_install.py",
                "none",
            ),
        ),
        (
            [("M", "src/agentnave/retention.py")],
            ("tests", "tests/test_retention.py", "none"),
        ),
        (
            [("M", "tests/test_locks.py")],
            ("tests/test_locks.py", "tests/test_locks.py", "none"),
        ),
        (
            [("M", "src/agentnave/wait_guidance.py")],
            ("tests", "tests/test_wait_guidance.py tests/test_wait_tasks.py", "none"),
        ),
        ([("M", "src/agentnave/t3_env.py")], ("tests", "", "none")),
        # Names that are not plain existing test files never reach the output.
        ([("A", "tests/test_new_file.py")], ("tests", "", "none")),
        ([("A", "tests/test_$(id).py")], ("tests", "", "none")),
        ([("M", "tests/fake_cli.py")], ("tests", "", "none")),
        (
            [("M", "src/agentnave/locks.py")],
            ("tests", "tests/test_locks.py tests/test_retention.py", "all"),
        ),
        (
            [("M", "src/agentnave/claude_tui/terminal.py")],
            (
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
    assert (result["linux_tests"], result["local_tests"], result["local_tray"]) == expected
    assert (result["python_os"], result["platform_tests"], result["tray"]) == (LINUX, "", "none")
    assert result["package"] in ("none", "linux")


@pytest.mark.parametrize(
    ("change", "local_tests"),
    [
        # Packaging, dependencies, shared test setup and removed platform files: the whole suite
        # on macOS and Windows too.
        ("M pyproject.toml", "tests"),
        ("M uv.lock", "tests"),
        ("M src/agentnave/__init__.py", "tests"),
        ("M tests/conftest.py", "tests"),
        ("D src/agentnave/retention.py", "tests"),
        ("D tests/test_locks.py", "tests"),
        ("D tests/test_members.py", "tests"),
        ("D src/agentnave/claude_tui/terminal.py", "tests"),
        # Everything else is covered by Linux: only mapped platform tests, if any, run locally.
        ("D src/agentnave/members.py", ""),
        ("M src/agentnave/schema.sql", ""),
        ("M src/agentnave/orchestration_rules.json", ""),
        ("M .github/workflows/tray.yml", ""),
        ("M server.json", ""),
        ("M scripts/ci_scope.py", ""),
        ("M scripts/verify_install.py", ""),
        ("M tests/fixtures/example.json", ""),
        ("D skills/agn-manager/SKILL.md", ""),
        ("D apps/tray/src/data.rs", ""),
        ("A newfile.txt", ""),
    ],
)
def test_shared_ci_and_unknown_paths_run_everything(change: str, local_tests: str) -> None:
    status, path = change.split(" ", 1)
    result = plan((status, path))
    assert (result["python_os"], result["linux_tests"], result["platform_tests"]) == (
        LINUX,
        "tests",
        "",
    )
    assert (result["local_tests"], result["local_tray"]) == (local_tests, "all")
    assert result["reason"].startswith("full:")
    main = plan((status, path), event="push")
    assert (main["python_os"], main["platform_tests"], main["tray"]) == (ALL, "tests", "all")
    assert main["reason"].startswith("full:")


def test_full_run_lists_every_changed_platform_file_in_any_order() -> None:
    rules, locks = ("M", "src/agentnave/orchestration_rules.json"), ("M", "src/agentnave/locks.py")
    expected = "tests/test_locks.py tests/test_retention.py"
    assert plan(rules, locks)["local_tests"] == plan(locks, rules)["local_tests"] == expected
    lock_file = ("M", "uv.lock")
    assert plan(lock_file, rules)["local_tests"] == plan(rules, lock_file)["local_tests"] == "tests"


@pytest.mark.parametrize("gone", ["src/agentnave/gone.py", "tests/test_gone.py", "scripts/gone.py"])
def test_removing_a_file_along_with_its_map_entry_still_lists_the_whole_suite(gone: str) -> None:
    # test_mapped_files_exist forces both into one change, so the map no longer names the file.
    removed, script = ("D", gone), ("M", "scripts/ci_scope.py")
    renamed = ("A", "src/agentnave/renamed.py")
    assert plan(removed, script)["local_tests"] == "tests"
    assert plan(script, renamed, removed)["local_tests"] == "tests"


def test_a_mapped_test_that_is_missing_lists_the_whole_suite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = "src/agentnave/locks.py"
    monkeypatch.setitem(ci_scope.PLATFORM_CODE, module, ("tests/test_gone.py",))
    assert plan(("M", module))["local_tests"] == "tests"
    assert plan(("M", module), ("M", "uv.toml"))["local_tests"] == "tests"


def test_release_and_undecidable_diffs_run_everything() -> None:
    # A release push keeps the whole suite on every system: the release job waits for it.
    release = ci_scope.decide([("M", "docs/a.md")], "push", release=True)
    assert (release["python_os"], release["platform_tests"], release["tray"]) == (
        ALL,
        "tests",
        "all",
    )
    # A release pull request is Linux only, with the whole suite listed for a local run.
    release_pr = ci_scope.decide([("M", "docs/a.md")], "pull_request", release=True)
    assert (release_pr["python_os"], release_pr["platform_tests"], release_pr["local_tests"]) == (
        LINUX,
        "",
        "tests",
    )
    for base, event in [("0" * 40, "push"), ("f" * 40, "push"), ("HEAD", "workflow_dispatch")]:
        changes = ci_scope.changed_paths(event, base, "HEAD")
        assert isinstance(changes, str)
        assert ci_scope.decide(changes, event, release=False)["platform_tests"] == "tests"
    changes = ci_scope.changed_paths("pull_request", "0" * 40, "HEAD")
    assert isinstance(changes, str)
    undecidable = ci_scope.decide(changes, "pull_request", release=False)
    assert (
        undecidable["python_os"],
        undecidable["platform_tests"],
        undecidable["local_tests"],
    ) == (
        LINUX,
        "",
        "tests",
    )


@pytest.mark.parametrize(
    "changes",
    [
        [("M", "src/agentnave/locks.py")],
        [("M", "src/agentnave/claude_tui/terminal.py")],
        [("M", "pyproject.toml")],
        [("M", "apps/tray/src/main.rs")],
        [("M", "scripts/local_install_data.py")],
        [("M", "docs/a.md")],
    ],
)
def test_pull_request_never_runs_macos_or_windows_in_ci(changes: list[tuple[str, str]]) -> None:
    result = plan(*changes)
    assert result["python_os"] == LINUX
    assert result["platform_tests"] == ""
    assert result["tray"] == "none"
    assert result["package"] in ("none", "linux")


def test_every_platform_branch_not_run_in_full_locally_is_mapped() -> None:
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
        if path not in ci_scope.LOCAL_FULL_PATHS
        and not any(key.endswith("/") and path.startswith(key) for key in ci_scope.PLATFORM_CODE)
        and path not in ci_scope.PLATFORM_CODE
    }
    assert not unmapped


@pytest.mark.parametrize("test", sorted(ci_scope.PLATFORM_TESTS))
def test_changing_a_mapped_platform_test_alone_lists_it_for_a_local_run(test: str) -> None:
    result = plan(("M", test))
    assert (
        result["python_os"],
        result["linux_tests"],
        result["platform_tests"],
        result["local_tests"],
    ) == (
        LINUX,
        test,
        "",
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


def test_pull_request_github_output_is_linux_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # What the workflow reads: the pull request's job matrix and its platform test list.
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    def changed_paths(event: str, base: str, head: str | None) -> list[tuple[str, str]]:
        return [("M", "src/agentnave/accounts.py")]

    monkeypatch.setattr(ci_scope, "changed_paths", changed_paths)
    assert ci_scope.main(["--event", "pull_request", "--base", "a" * 40, "--head", "HEAD"]) == 0
    values = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
    assert values["python_os"] == LINUX
    assert values["platform_tests"] == ""
    assert values["tray"] == "none"
    assert values["local_tests"] == "tests/test_members.py"
    assert "reason" not in values


def test_mapped_files_exist() -> None:
    root = ci_scope.ROOT
    assert set(ci_scope.FULL_PATHS) > ci_scope.LOCAL_FULL_PATHS
    assert all((root / path).is_file() for path in ci_scope.LOCAL_FULL_PATHS)
    assert all((root / key).exists() for key in ci_scope.PLATFORM_CODE)
    assert all((root / t).is_file() for tests in ci_scope.PLATFORM_CODE.values() for t in tests)
    assert all((root / test).is_file() for test in ci_scope.SKILL_TESTS)
    assert all((root / path).is_file() for path in ci_scope.SCRIPT_TESTS)
    assert all((root / t).is_file() for tests in ci_scope.SCRIPT_TESTS.values() for t in tests)
    assert all((root / path).is_file() for path in ci_scope.NODE_READS | ci_scope.TRAY_READS)
