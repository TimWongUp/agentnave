"""Read-only diagnostics against real temporary Git checkouts and fake CLI turns."""

import asyncio
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
from fake_cli import write_fake_cli

from agentnave.core import InvocationManager
from agentnave.dirty_check import Changes, Snapshot, snapshot
from agentnave.models import InvocationRequest, InvocationStatus


def dirty_warning(before: Snapshot, after: Snapshot | None, writers: set[Path]) -> str | None:
    changes = Changes()
    if after is not None:
        changes.observe(before, after, writers)
    return changes.warning()


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    (root / ".gitignore").write_text("cache/\n")
    for name in ("edit", "delete", "prior", "staged"):
        (root / name).write_text("base")
    git(root, "add", ".")
    git(root, "commit", "-m", "base")
    return root


def test_clean_ignored_nested_and_preexisting_dirt(repo: Path, tmp_path: Path) -> None:
    assert snapshot(tmp_path) is None
    clean = snapshot(repo)
    assert clean and not clean.entries
    assert dirty_warning(clean, snapshot(repo), set()) is None
    (repo / "prior").write_text("dirty")
    (repo / "untracked").touch()
    before = snapshot(repo)
    assert before
    (repo / "cache").mkdir()
    (repo / "cache" / "test.pyc").touch()
    (repo / "nested").mkdir()
    git(repo / "nested", "init")
    (repo / "nested" / "hidden").touch()
    assert dirty_warning(before, snapshot(repo), set()) is None


def test_paths_status_fingerprints_and_limit(repo: Path) -> None:
    for name in ("prior", "edit", "staged"):
        (repo / name).write_text("dirty")
    (repo / "gone").touch()
    before = snapshot(repo)
    assert before
    (repo / "edit").write_text("changed again")
    (repo / "delete").unlink()
    (repo / "gone").unlink()
    (repo / "new file").touch()
    git(repo, "add", "staged")
    warning = dirty_warning(before, snapshot(repo), set())
    assert warning and "prior" not in warning
    for name in ("edit", "delete", "gone", "new file", "staged"):
        assert repr(name) in warning
    for i in range(12):
        (repo / f"z{i:02}").touch()
    warning = dirty_warning(before, snapshot(repo), set())
    assert warning and "+7 more" in warning and "z04" in warning and "z05" not in warning


def test_commits_and_branch_switch(repo: Path) -> None:
    before = snapshot(repo)
    assert before
    git(repo, "switch", "-c", "side")
    assert "HEAD changed" in (dirty_warning(before, snapshot(repo), set()) or "")
    (repo / "committed").touch()
    git(repo, "add", "committed")
    git(repo, "commit", "-m", "new")
    after = snapshot(repo)
    assert after and not after.entries
    warning = dirty_warning(before, after, set())
    assert warning and "HEAD changed" in warning and "committed" in warning
    assert dirty_warning(before, None, set()) is None


@pytest.mark.parametrize("replacement", ["file", "nested"])
def test_directory_replacement_preserves_tracked_deletion(repo: Path, replacement: str) -> None:
    parent = repo / "dir"
    parent.mkdir()
    tracked = parent / "child"
    tracked.touch()
    git(repo, "add", "dir")
    git(repo, "commit", "-m", "tracked child")
    before = snapshot(repo)
    assert before
    tracked.unlink()
    if replacement == "file":
        parent.rmdir()
        parent.touch()
    else:
        git(parent, "init")
        (parent / "secret").touch()
    warning = dirty_warning(before, snapshot(repo), set())
    assert warning and "'dir/child'" in warning and "secret" not in warning


def test_committed_gitlink_change_lists_only_the_pointer(repo: Path) -> None:
    before = snapshot(repo)
    assert before
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{before.oid},module")
    git(repo, "commit", "-m", "add gitlink")
    warning = dirty_warning(before, snapshot(repo), set())
    assert warning and "'module'" in warning


def test_redirected_worktree_is_skipped(repo: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init")
    (other / "private").touch()
    git(repo, "config", "core.worktree", str(other))
    assert snapshot(repo) is None


def test_unavailable_metadata_does_not_disable_checkout(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import dirty_check

    (repo / "prior").write_text("dirty")
    before = snapshot(repo)
    assert before
    (repo / "new").touch()
    monkeypatch.setattr(dirty_check, "stat_fingerprint", Mock(side_effect=PermissionError))
    warning = dirty_warning(before, snapshot(repo), set())
    assert warning and "'new'" in warning and "prior" not in warning


def test_multiturn_path_limit(repo: Path) -> None:
    changes = Changes()
    before = snapshot(repo)
    assert before
    for turn in range(2):
        for index in range(6):
            (repo / f"change-{turn}-{index}").touch()
        after = snapshot(repo)
        assert after
        changes.observe(before, after, set())
        before = after
    warning = changes.warning()
    assert warning and warning.count("change-") == 10 and "+2 more" in warning


def test_deleted_writer_directory_still_counts(repo: Path) -> None:
    before = snapshot(repo)
    assert before
    writer = repo / "sub"
    writer.mkdir()
    (repo / "edit").unlink()
    writer.rmdir()
    assert dirty_warning(before, snapshot(repo), {writer}) is None


def test_no_index_refresh_or_repository_programs(repo: Path) -> None:
    git(repo, "config", "filter.probe.clean", "touch filter-ran; cat")
    git(repo, "config", "core.fsmonitor", "touch monitor-ran")
    (repo / ".gitattributes").write_text("edit filter=probe\n")
    os.utime(repo / "edit", (1000000000, 1000000000))
    index = repo / ".git" / "index"
    original = index.read_bytes(), index.stat().st_mtime_ns
    assert snapshot(repo)
    assert original == (index.read_bytes(), index.stat().st_mtime_ns)
    assert not (repo / "filter-ran").exists()
    assert not (repo / "monitor-ran").exists()


@pytest.mark.asyncio
async def test_failed_read_keeps_failure_and_warns(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_fake_cli(
        tmp_path,
        "claude",
        "import pathlib, sys\nsys.stdin.buffer.read()\npathlib.Path('oops').touch()\nsys.exit(1)\n",
    )
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    manager = InvocationManager()
    try:
        read = manager.start(InvocationRequest("claude", "inspect", repo, read_only=True))
        result = await manager.wait(read)
        assert result and result.status == InvocationStatus.FAILED
        assert result.error and "'oops'" in str(result.warnings)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("same_checkout", [True, False])
async def test_short_lived_writer_during_read(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, same_checkout: bool
) -> None:
    reader = repo / "reader"
    writer = (repo if same_checkout else tmp_path) / "writer"
    reader.mkdir()
    writer.mkdir()
    write_fake_cli(
        tmp_path,
        "claude",
        """
import json, pathlib, sys, time
sys.stdin.buffer.read()
if pathlib.Path.cwd().name == 'reader':
    pathlib.Path('ready').touch()
    while not pathlib.Path('done').exists():
        time.sleep(.02)
else:
    pathlib.Path('output').touch()
print(json.dumps({'type':'result', 'result':'ok', 'session_id':pathlib.Path.cwd().name, 'is_error':False}))
""",
    )
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    manager = InvocationManager()
    try:
        read = manager.start(InvocationRequest("claude", "inspect", reader, read_only=True))
        async with asyncio.timeout(10):
            while not (reader / "ready").exists():
                await asyncio.sleep(0.02)
            write = manager.start(InvocationRequest("claude", "edit", writer))
            written = await manager.wait(write)
            assert written and written.status == InvocationStatus.SUCCEEDED and not written.warnings
            (reader / "done").touch()
            result = await manager.wait(read)
        assert result and result.status == InvocationStatus.SUCCEEDED
        assert ("access=read" in str(result.warnings)) is not same_checkout
    finally:
        await manager.shutdown()
