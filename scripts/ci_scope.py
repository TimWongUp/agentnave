"""Decide which CI checks a change needs: the one place that maps changed paths to checks.

Changed paths come from git, never from commit titles: a pull request diffs its head against its
merge base, a push diffs `before..head`; a rename counts as deleting the old path and adding the
new one. Everything runs when the diff cannot be worked out, for a release, and for CI itself,
packaging, files both the service and the tray read, Python module deletions and unknown paths.

Pull requests run on Linux only. What they also need on macOS and Windows is listed for a run by
hand (`local_tests` and `local_tray`, see AGENTS.md). When everything runs on Linux, the list still
names only the platform tests of the changed files plus all Rust checks; it names the whole suite
only for `LOCAL_FULL_PATHS`, a release, a removed platform file or test, and a diff that cannot be
worked out (ADR-0156). The rules below name the Linux checks:

- Any `.py`: ruff, and pyright as Linux, Windows and macOS, on Linux.
- Service `.py` (`src/agentnave/`): the whole Python suite on Linux; platform-specific code in
  `PLATFORM_CODE` lists its tests for a local run on macOS and Windows.
- A changed `tests/test_*.py` runs only itself (and is listed for a local run when it branches per
  platform); a script in `SCRIPT_TESTS` runs only its tests; other test helpers and scripts run the
  whole suite on Linux.
- Tray UI: the Node UI tests and the Python contract tests; its Rust checks are listed for macOS.
- Other tray files: the Python contract tests; their Rust checks are listed for macOS and Windows.
- Skills (`skills/`): the skill sync and Python contract tests and the package check on Linux; their
  Rust checks are listed for macOS (removing a skill file runs everything).
- Docs and developer shell scripts: review checks only, which run for every change.
- A push to `main` runs the package build and install check on all three systems and, for service
  or tray changes, builds the Windows installer. It runs no tests, except for a full run (a release,
  CI, packaging or unknown path): that runs the whole suite and the tray's Rust checks on all three
  systems, because the release job waits for them.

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
    "server.json",
    "uv.lock",
    "src/agentnave/__init__.py",
    "tests/conftest.py",
    "tests/fixtures/",
)
# The part of FULL_PATHS that can break any platform branch: packaging, dependencies and the setup
# every test shares. Only these also list the whole suite for a local run on macOS and Windows.
LOCAL_FULL_PATHS = {
    "pyproject.toml",
    "uv.lock",
    "src/agentnave/__init__.py",
    "tests/conftest.py",
}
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
SKILL_TESTS = (*CONTRACT_TESTS, "tests/test_skill_sync.py")
# Code that branches per platform (`sys.platform`, `os.name`, `fcntl`, `msvcrt`, ...) and the
# existing tests that exercise those branches: a changed key (a file or a directory prefix) lists
# its tests for a local run on macOS and Windows (AGENTS.md). An empty tuple has no such test.
# Every Python change is also type-checked as Windows and macOS on Linux.
PLATFORM_CODE: dict[str, tuple[str, ...]] = {
    "src/agentnave/accounts.py": ("tests/test_members.py",),
    "src/agentnave/adapters/antigravity.py": (
        "tests/test_core.py",
        "tests/test_agy_launch_gate.py",
    ),
    "src/agentnave/adapters/claude.py": (
        "tests/test_adapters.py",
        "tests/test_windows_claude_terminal.py",
    ),
    "src/agentnave/adapters/codex.py": ("tests/test_adapters.py", "tests/test_codex_app_server.py"),
    "src/agentnave/adapters/deepseek.py": ("tests/test_adapters.py",),
    "src/agentnave/adapters/zcode_protocol.py": (),
    "src/agentnave/agy_tui/": ("tests/test_agy_tui.py", "tests/test_windows_agy_terminal.py"),
    "src/agentnave/bot_memory.py": ("tests/test_bot_memory.py",),
    "src/agentnave/bot_roots.py": (
        "tests/test_specialist_dream.py",
        "tests/test_specialist_phase4.py",
    ),
    "src/agentnave/bot_seats.py": (
        "tests/test_specialist_phase2.py",
        "tests/test_specialist_phase3.py",
    ),
    "src/agentnave/bots.py": ("tests/test_bots.py",),
    # agy_tui runs on claude_tui's Windows terminal.
    "src/agentnave/claude_tui/": (
        "tests/test_claude_tui.py",
        "tests/test_windows_claude_terminal.py",
        "tests/test_windows_agy_terminal.py",
    ),
    "src/agentnave/collab/": ("tests/test_collab.py", "tests/test_worker_channel_warm.py"),
    "src/agentnave/dream_repo_lessons.py": ("tests/test_dream_repo_lessons.py",),
    "src/agentnave/dream_sources.py": ("tests/test_dream_sources.py",),
    "src/agentnave/host.py": ("tests/test_host.py",),
    "src/agentnave/inbox_snapshot.py": (
        "tests/test_inbox_snapshot.py",
        "tests/test_inbox_watch.py",
    ),
    "src/agentnave/inbox_watch.py": ("tests/test_inbox_watch.py",),
    "src/agentnave/isolated/": ("tests/test_isolated_dirs.py",),
    "src/agentnave/launch_gate.py": ("tests/test_agy_launch_gate.py",),
    "src/agentnave/library.py": ("tests/test_library.py",),
    "src/agentnave/locks.py": ("tests/test_locks.py", "tests/test_retention.py"),
    "src/agentnave/mcp_bridge.py": ("tests/test_mcp_bridge.py",),
    "src/agentnave/mcp_runtime.py": ("tests/test_entrypoints.py",),
    "src/agentnave/native_sessions.py": ("tests/test_host.py",),
    "src/agentnave/process_info.py": (
        "tests/test_host.py",
        "tests/test_inbox_watch.py",
        "tests/test_wait_guidance.py",
    ),
    "src/agentnave/processes.py": ("tests/test_processes.py",),
    "src/agentnave/relay.py": ("tests/test_relay.py",),
    # Removes seat junctions through locks.py; only its Windows test covers them.
    "src/agentnave/retention.py": ("tests/test_retention.py",),
    "src/agentnave/score_paths.py": ("tests/test_score.py",),
    "src/agentnave/score_tasks.py": ("tests/test_score.py",),
    "src/agentnave/service_lease.py": ("tests/test_service_lease.py",),
    "src/agentnave/store.py": ("tests/test_conversations.py",),
    "src/agentnave/supervisor.py": ("tests/test_processes.py", "tests/test_windows_supervisor.py"),
    "src/agentnave/t3.py": ("tests/test_host.py",),
    "src/agentnave/t3_env.py": (),
    "src/agentnave/t3_recommend.py": ("tests/test_t3_recommend.py",),
    "src/agentnave/temp_dir.py": ("tests/test_temp_dir.py",),
    "src/agentnave/update_guard.py": ("tests/test_update_guard.py",),
    "src/agentnave/wait_guidance.py": ("tests/test_wait_guidance.py", "tests/test_wait_tasks.py"),
    "src/agentnave/wait_task_status.py": ("tests/test_wait_tasks.py",),
    "src/agentnave/warm_pool.py": ("tests/test_warm_pool.py",),
    "src/agentnave/windows_supervisor.py": ("tests/test_windows_supervisor.py",),
    "src/agentnave/worker_env.py": ("tests/test_processes.py", "tests/test_mcp_bridge.py"),
    # Names the platform markers without branching on them.
    "scripts/ci_scope.py": (),
    "scripts/dispatch_evals.py": ("tests/test_dispatch_evals.py",),
    # A Windows installer: it refuses to run anywhere else.
    "scripts/install_windows.py": ("tests/test_install_windows.py",),
    # A macOS installer: its tests skip everywhere else.
    "scripts/local_install.py": ("tests/test_local_install.py",),
    "scripts/local_install_data.py": ("tests/test_local_install.py",),
    "scripts/real_suite.py": (),
    # Main runs it on all three systems.
    "scripts/verify_install.py": (),
}
# A changed test file with any of these is also listed for a local run on macOS and Windows.
PLATFORM_MARK = re.compile(r"sys\.platform|os\.name|platform\.system|win32|msvcrt|fcntl")
# Scripts with their own tests; other scripts run the whole Linux suite.
SCRIPT_TESTS = {
    "scripts/review_checks.py": ("tests/test_review_checks.py",),
    "scripts/install_windows.py": ("tests/test_install_windows.py",),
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
# Tray files the Node UI tests read (the content security policy).
NODE_READS = {"apps/tray/src/data.rs"}
# Service files the tray's Rust tests load by path.
TRAY_READS = {"src/agentnave/locks.py"}
# Tests that exercise platform branches; a change to one lists it for a local run on macOS and Windows.
PLATFORM_TESTS = {test for tests in PLATFORM_CODE.values() for test in tests}
# Removing or renaming any of these files must update this script, so it runs everything.
MAPPED = {
    *PLATFORM_CODE,
    *PLATFORM_TESTS,
    *SCRIPT_TESTS,
    *(test for tests in SCRIPT_TESTS.values() for test in tests),
    *SKILL_TESTS,
    *NODE_READS,
    *TRAY_READS,
}
TEST_FILE = re.compile(r"tests/test_[a-z0-9_]+\.py")


@dataclass
class Plan:
    full: str = ""  # why everything runs
    local_full: bool = False  # the whole suite is also listed for a local run
    linux_all: bool = False  # the whole Python suite on Linux
    linux_tests: set[str] = field(default_factory=set[str])
    platform_tests: set[str] = field(default_factory=set[str])  # listed for a local run
    lint: bool = False
    package: bool = False  # service code: build and install it on Linux
    tray_rust: str = "none"  # tray Rust checks listed for a local run: none | macos | all
    installer: bool = False  # main builds the Windows installer, which embeds the service
    node: bool = False


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, check=True, capture_output=True, encoding="utf-8"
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
    plan.installer |= path.startswith(("src/agentnave/", "apps/tray/", "skills/"))
    platform_file = path in PLATFORM_TESTS
    for key, tests in PLATFORM_CODE.items():
        if path == key or (key.endswith("/") and path.startswith(key)):
            plan.platform_tests.update(tests)
            platform_file = True
    plan.local_full |= path in LOCAL_FULL_PATHS or (status == "D" and platform_file)
    if status == "D" and path in MAPPED:
        plan.full = "a file this script maps was removed or renamed"
    elif any(path == rule or (rule.endswith("/") and path.startswith(rule)) for rule in FULL_PATHS):
        plan.full = "shared, packaging or CI path"
    elif path.startswith("src/agentnave/"):
        if status not in "AM" or not path.endswith(".py"):
            plan.full = "service package files added, removed or not Python"
        plan.linux_all = plan.package = True
        if path in TRAY_READS:
            plan.tray_rust = "all"
    elif path in SCRIPT_TESTS:
        # tests/test_ci_scope.py fails when the script gains an unmapped platform branch.
        plan.linux_tests.update([*SCRIPT_TESTS[path], "tests/test_ci_scope.py"])
    elif TEST_FILE.fullmatch(path):
        if status != "D" and not (ROOT / path).is_file():
            plan.linux_all = True  # not in this checkout: run everything rather than guess
        elif status != "D":
            plan.linux_tests.add(path)
            if path in PLATFORM_TESTS or PLATFORM_MARK.search(
                (ROOT / path).read_text(encoding="utf-8")
            ):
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
        plan.tray_rust = "all" if plan.tray_rust == "all" else "macos"
    elif path.startswith("apps/tray/"):
        plan.tray_rust = "all"
        plan.node |= path in NODE_READS
        plan.linux_tests.update(CONTRACT_TESTS)
    elif path.startswith("skills/"):
        if status not in "AM":
            plan.full = "skill file removed"
        plan.package = True
        plan.linux_tests.update(SKILL_TESTS)
        plan.tray_rust = "all" if plan.tray_rust == "all" else "macos"
    else:
        plan.full = "unknown path"


def decide(changes: list[tuple[str, str]] | str, event: str, release: bool) -> dict[str, str]:
    plan = Plan(full=changes if isinstance(changes, str) else "")
    if release:
        plan.full = "release"
    plan.local_full = bool(plan.full)
    if not plan.full:
        for status, path in changes:
            classify(status, path, plan)
        # Removing a mapped file drops its entry here in the same change: the map cannot tell
        # whether this file was in it, so treat it as if it was.
        plan.local_full |= any(path == "scripts/ci_scope.py" for _, path in changes) and any(
            status == "D" and path.endswith(".py") for status, path in changes
        )
    if event == "pull_request":
        return on_pull_request(plan, changes)
    return on_main(plan, changes)


def on_pull_request(plan: Plan, changes: list[tuple[str, str]] | str) -> dict[str, str]:
    """Linux only. The macOS and Windows checks are listed for a run by hand, never run by CI."""
    if not all((ROOT / test).is_file() for test in plan.platform_tests):
        plan.full = plan.full or "missing test"
        plan.local_full = True
    local_tests = "tests" if plan.local_full else " ".join(sorted(plan.platform_tests))
    if plan.full:
        return result(
            LINUX,
            "tests",
            "",
            True,
            "linux",
            "none",
            True,
            f"full: {plan.full}",
            local_tests=local_tests,
            local_tray="all",
        )
    # Changed file names reach the plan only as test paths that match TEST_FILE and exist.
    tests = sorted(plan.linux_tests)
    if plan.linux_all or not all(TEST_FILE.fullmatch(t) and (ROOT / t).is_file() for t in tests):
        tests = ["tests"]
    return result(
        LINUX,
        " ".join(tests),
        "",
        plan.lint,
        "linux" if plan.package else "none",
        "none",
        plan.node,
        f"{len(changes)} changed paths",
        local_tests=local_tests,
        local_tray=plan.tray_rust,
    )


def on_main(plan: Plan, changes: list[tuple[str, str]] | str) -> dict[str, str]:
    """A push to main: the install checks and installer build, or the whole suite for a full run."""
    if plan.full:
        return result(ALL_OS, "tests", "tests", True, "all", "all", True, f"full: {plan.full}")
    # The pull request ran the tests; main keeps the install checks and the installer build.
    tray = "build" if plan.installer else "none"
    return result(
        ALL_OS, "", "", False, "all", tray, False, f"main builds: {len(changes)} changed paths"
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
    local_tests: str = "",
    local_tray: str = "none",
) -> dict[str, str]:
    """Outputs for the workflows. `python_os` is Linux only on a pull request, and `platform_tests`
    (macOS and Windows pytest arguments, empty skips them) is only set on main. `tray` is the
    main-only Windows installer build (build) or Rust checks on macOS and Windows (all). On a pull
    request, `local_tests` and `local_tray` (none|macos|all) are what macOS and the Windows test
    machine run by hand."""
    return {
        "python_os": json.dumps(python_os),
        "linux_tests": linux_tests,
        "platform_tests": platform_tests,
        "lint": str(lint).lower(),
        "package": package,
        "tray": tray,
        "node": str(node).lower(),
        "local_tests": local_tests,
        "local_tray": local_tray,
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
