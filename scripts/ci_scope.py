"""Decide which CI checks a change needs: the one place that maps changed paths to checks.

Changed paths come from git, never from commit titles: a pull request diffs its head against its
merge base, a push diffs `before..head`; a rename counts as deleting the old path and adding the
new one. Everything runs when the diff cannot be worked out, for a release, and for CI itself,
packaging, files both the service and the tray read, Python module deletions and unknown paths.

- Service `.py` (`src/agentnave/`): the whole Python suite on Linux, plus the tests in
  `PLATFORM_CODE` on macOS and Windows when platform-specific code changes.
- A changed `tests/test_*.py` runs only itself (on all three systems when it is a platform
  test); a script in `SCRIPT_TESTS` runs only its tests; other test helpers and scripts run the
  whole suite on Linux.
- Tray UI: the Node UI tests, the tray's Rust checks on macOS and the Python contract tests.
- Other tray files: Rust on macOS and Windows plus the Python contract tests.
- Docs and developer shell scripts: review checks only, which run for every change.
- A push to `main` repeats no tests, which the pull request ran. It keeps the package build and
  install check on all three systems and, for service or tray changes, the Windows installer.

Locally, `uv run python scripts/ci_scope.py --base origin/main` prints the plan for the
committed and uncommitted changes against the merge base.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LINUX, ALL_OS = ["ubuntu-latest"], ["ubuntu-latest", "macos-latest", "windows-latest"]
FULL_PATHS = (
    ".github/",
    "scripts/ci_scope.py",
    "scripts/verify_install.py",
    "tests/test_ci_scope.py",
    "pyproject.toml",
    "uv.lock",
    "src/agentnave/__init__.py",
    "tests/conftest.py",
    "tests/fixtures/",
    "skills/",
)
DOC_FILES = {
    "AGENTS.md",
    "CLAUDE.md",
    "CONTRIBUTING.md",
    "GLOSSARY.md",
    "LICENSE",
    "README.md",
    "README.en.md",
    "REVIEW.md",
    "SECURITY.md",
    "apps/tray/ART-SOURCES.md",
}
# Python tests that read tray files (Rust constants, UI mirrors, art).
CONTRACT_TESTS = ("tests/test_architecture_invariants.py", "tests/test_members.py")
# Process, lock, relay and terminal code that branches per platform, and the tests that cover it
# there. A changed key (a file or a directory prefix) runs its tests on macOS and Windows.
PLATFORM_CODE: dict[str, tuple[str, ...]] = {
    "src/agentnave/supervisor.py": ("tests/test_processes.py", "tests/test_windows_supervisor.py"),
    "src/agentnave/windows_supervisor.py": ("tests/test_windows_supervisor.py",),
    "src/agentnave/processes.py": ("tests/test_processes.py",),
    "src/agentnave/process_info.py": ("tests/test_processes.py",),
    "src/agentnave/locks.py": ("tests/test_locks.py",),
    "src/agentnave/relay.py": ("tests/test_relay.py",),
    "src/agentnave/service_lease.py": ("tests/test_service_lease.py",),
    "src/agentnave/update_guard.py": ("tests/test_update_guard.py",),
    "src/agentnave/temp_dir.py": ("tests/test_temp_dir.py",),
    "src/agentnave/isolated/": ("tests/test_isolated_dirs.py",),
    "src/agentnave/claude_tui/": (
        "tests/test_claude_tui.py",
        "tests/test_windows_claude_terminal.py",
    ),
    "src/agentnave/agy_tui/": ("tests/test_agy_tui.py", "tests/test_windows_agy_terminal.py"),
}
PLATFORM_TESTS = {test for tests in PLATFORM_CODE.values() for test in tests}
# Scripts with their own tests; other scripts run the whole Linux suite.
SCRIPT_TESTS = {
    "scripts/review_checks.py": ("tests/test_review_checks.py",),
    "scripts/local_install.py": ("tests/test_local_install.py",),
    "scripts/local_install_data.py": ("tests/test_local_install.py",),
    "scripts/dispatch_evals.py": ("tests/test_dispatch_evals.py",),
    "scripts/dispatch_fixture.py": ("tests/test_dispatch_evals.py",),
    "scripts/dispatch_live.py": ("tests/test_dispatch_evals.py",),
    "scripts/dispatch_workers.py": ("tests/test_dispatch_evals.py",),
    "scripts/orchestration_metrics.py": ("tests/test_orchestration_metrics.py",),
    "scripts/sync_skills.py": ("tests/test_skill_sync.py",),
    "scripts/real_suite.py": ("tests/test_contracts.py",),
}
TEST_FILE = re.compile(r"tests/test_[a-z0-9_]+\.py")
# Service files the tray's Rust tests load by path.
TRAY_READS = {"src/agentnave/locks.py"}


@dataclass
class Plan:
    full: str = ""  # why everything runs
    linux_all: bool = False  # the whole Python suite on Linux
    linux_tests: set[str] = field(default_factory=set[str])
    platform_tests: set[str] = field(default_factory=set[str])
    lint: bool = False
    package: bool = False  # service code: build and install it on Linux
    tray: str = "none"  # none | macos | all
    installer: bool = False  # main builds the Windows installer, which embeds the service
    node: bool = False


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout


def parse_name_status(output: str) -> list[tuple[str, str]]:
    """(status, path) from `git diff --name-status -z`; a rename is D old plus A new."""
    fields, changes, index = output.split("\0"), list[tuple[str, str]](), 0
    while index < len(fields) and fields[index]:
        status = fields[index][0]
        if status in "RC":
            old, new = fields[index + 1 : index + 3]
            changes += [*([("D", old)] if status == "R" else []), ("A", new)]
            index += 3
        else:
            changes.append((status, fields[index + 1]))
            index += 2
    return changes


def changed_paths(event: str, base: str, head: str | None) -> list[tuple[str, str]] | str:
    """The changes, or why they cannot be trusted."""
    if event not in ("pull_request", "push"):
        return f"event {event!r}"
    if not base.strip("0"):
        return "no base commit"
    tip = head or "HEAD"
    try:
        if event == "pull_request":
            base = git("merge-base", base, tip).strip()
        else:
            git("merge-base", "--is-ancestor", base, tip)
        changes = parse_name_status(
            git("diff", "--name-status", "-z", "-M", base, *([head] if head else []))
        )
    except subprocess.CalledProcessError:
        return f"cannot diff {base[:12]}..{tip[:12]} (missing commit or force push)"
    if head is None:  # local run: untracked files count as added
        untracked = git("ls-files", "--others", "--exclude-standard", "-z").split("\0")
        changes += [("A", path) for path in untracked if path]
    return changes


def classify(status: str, path: str, plan: Plan) -> None:
    plan.lint |= path.endswith(".py")
    plan.installer |= path.startswith(("src/agentnave/", "apps/tray/"))
    if any(path == rule or (rule.endswith("/") and path.startswith(rule)) for rule in FULL_PATHS):
        plan.full = "shared, packaging or CI path"
    elif path.startswith("src/agentnave/"):
        if status not in "AM" or not path.endswith(".py"):
            plan.full = "service package files added, removed or not Python"
        plan.linux_all = plan.package = True
        for key, tests in PLATFORM_CODE.items():
            if path == key or (key.endswith("/") and path.startswith(key)):
                plan.platform_tests.update(tests)
        if path in TRAY_READS:
            plan.tray = "all"
    elif path in SCRIPT_TESTS:
        plan.linux_tests.update(SCRIPT_TESTS[path])
    elif TEST_FILE.fullmatch(path):
        if status != "D":
            plan.linux_tests.add(path)
            if path in PLATFORM_TESTS:
                plan.platform_tests.add(path)
    elif path.startswith(("scripts/", "tests/")) and path.endswith(".py"):
        if status not in "AM":
            plan.full = "test helper or script removed"
        plan.linux_all = True  # helpers and scripts without a mapped test
    elif path in DOC_FILES or path.startswith("docs/") or path.startswith("scripts/"):
        pass  # review checks cover the docs; no CI job runs the shell scripts
    elif path.startswith("apps/tray/ui/tests/"):
        plan.node = True
    elif path.startswith("apps/tray/ui/"):
        plan.node = True
        plan.linux_tests.update(CONTRACT_TESTS)
        plan.tray = "all" if plan.tray == "all" else "macos"
    elif path.startswith("apps/tray/"):
        plan.tray = "all"
        plan.linux_tests.update(CONTRACT_TESTS)
    else:
        plan.full = "unknown path"


def decide(changes: list[tuple[str, str]] | str, event: str, release: bool) -> dict[str, str]:
    plan = Plan(full=changes if isinstance(changes, str) else "")
    if release:
        plan.full = "release"
    if not plan.full:
        for status, path in changes:
            classify(status, path, plan)
    if plan.full:
        return result(ALL_OS, "tests", "tests", True, "all", "all", True, f"full: {plan.full}")
    count = f"{len(changes)} changed paths"
    if event == "push":
        # The pull request ran the tests; main keeps the install checks and the installer build.
        tray = "build" if plan.installer else "none"
        return result(ALL_OS, "", "", False, "all", tray, False, f"main builds: {count}")
    # Changed file names reach the plan only as test paths that match TEST_FILE and exist.
    tests = sorted(plan.linux_tests)
    if plan.linux_all or not all(TEST_FILE.fullmatch(t) and (ROOT / t).is_file() for t in tests):
        tests = ["tests"]
    platforms = " ".join(sorted(plan.platform_tests))
    return result(
        ALL_OS if platforms else LINUX,
        " ".join(tests),
        platforms,
        plan.lint,
        "linux" if plan.package else "none",
        plan.tray,
        plan.node,
        count,
    )


def result(
    python_os: list[str],
    linux_tests: str,
    platform_tests: str,
    lint: bool,
    package: str,
    tray: str,
    node: bool,
    reason: str,
) -> dict[str, str]:
    """Outputs: test arguments per runner (empty skips pytest), whether ruff and pyright run,
    where the package is built and its install checked (none|linux|all), tray Rust checks
    (none|macos|all, or build: only the Windows installer) and the Node UI tests."""
    return {
        "python_os": json.dumps(python_os),
        "linux_tests": linux_tests,
        "platform_tests": platform_tests,
        "lint": str(lint).lower(),
        "package": package,
        "tray": tray,
        "node": str(node).lower(),
        "reason": reason,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--event", default="pull_request", help="pull_request or push")
    parser.add_argument("--base", default="", help="PR base or push before commit")
    parser.add_argument("--head", help="PR head or pushed commit (default: the work tree)")
    parser.add_argument("--release", action="store_true", help="the version changes")
    args = parser.parse_args(argv)
    plan = decide(changed_paths(args.event, args.base, args.head), args.event, args.release)
    if target := os.environ.get("GITHUB_OUTPUT"):
        with open(target, "a", encoding="utf-8") as handle:
            # Values come from constants and checked test paths; the reason stays in the log.
            handle.writelines(f"{k}={v}\n" for k, v in plan.items() if k != "reason")
    json.dump(plan, sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
