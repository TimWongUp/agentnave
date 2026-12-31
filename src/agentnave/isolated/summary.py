"""Change summaries of isolated directories, reported without raising to the caller."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agentnave.isolated.release import STATUS_ARGS, porcelain_v2_paths
from agentnave.isolated.repo import (
    IsolationError,
    control_char_in,
    decode_git_path,
    is_link,
    run_git,
)
from agentnave.isolated.store import IsolatedRecord
from agentnave.isolated.worktree_state import (
    foreign_link_valid,
    nested_repositories,
    worktree_link_valid,
)

MAX_SUMMARY_FILES = 200
_OID_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")

type SummaryStatus = Literal["complete", "no_baseline", "error"]


@dataclass(frozen=True, slots=True)
class ChangeSummary:
    id: str
    path: str
    branch: str
    summary_status: SummaryStatus
    head_oid: str | None = None
    actual_branch: str | None = None
    changed_files_from_base: tuple[str, ...] = ()
    truncated: bool = False
    diff_base_oid: str | None = None
    diff_shortstat: str | None = None
    task_changed_files: tuple[str, ...] = ()
    task_changed_files_truncated: bool = False
    uncommitted: bool | None = None
    nested_repos: tuple[str, ...] = ()
    error: str | None = None
    auto_released: bool = False


def _valid_remote_name(name: str) -> bool:
    return (
        bool(name)
        and name != "."
        and not name.startswith("-")
        and ".." not in name
        and not control_char_in(name)
        and not any(ch.isspace() for ch in name)
    )


def _resolve_commit_oid(wt_path: Path, rev: str) -> str | None:
    if (
        not rev
        or rev.startswith("-")
        or ".." in rev
        or control_char_in(rev)
        or any(ch.isspace() for ch in rev)
    ):
        return None
    res = run_git(
        ["rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}"],
        cwd=wt_path,
        allowed_exit_codes=(0, 1, 128),
    )
    if res.returncode != 0:
        return None
    oid = res.stdout.strip().decode("ascii", errors="replace")
    return oid if _OID_RE.fullmatch(oid) else None


def _resolve_remote_name(wt_path: Path, actual_branch: str | None) -> str:
    if actual_branch and not actual_branch.startswith("-") and not control_char_in(actual_branch):
        res = run_git(
            ["config", "--get", "--", f"branch.{actual_branch}.remote"],
            cwd=wt_path,
            allowed_exit_codes=(0, 1, 128),
        )
        if res.returncode == 0:
            remote = res.stdout.strip().decode("utf-8", errors="replace")
            if _valid_remote_name(remote):
                return remote
    return "origin"


def _default_branch_oids(wt_path: Path, actual_branch: str | None) -> list[str]:
    """Resolve commit OIDs for both the remote default branch and local default branch."""
    oids: list[str] = []
    remote_name = _resolve_remote_name(wt_path, actual_branch)
    remote_short: str | None = None
    if _valid_remote_name(remote_name):
        remote_head = f"refs/remotes/{remote_name}/HEAD"
        sym = run_git(
            ["symbolic-ref", "-q", remote_head],
            cwd=wt_path,
            allowed_exit_codes=(0, 1, 128),
        )
        if sym.returncode == 0 and sym.stdout.strip():
            full = decode_git_path(sym.line)
            prefix = f"refs/remotes/{remote_name}/"
            if (
                not full.startswith("-")
                and ".." not in full
                and not control_char_in(full)
                and not any(ch.isspace() for ch in full)
                and full.startswith(prefix)
            ):
                short = full.removeprefix(prefix)
                if short and not short.startswith("-"):
                    oid = _resolve_commit_oid(wt_path, full)
                    if oid is not None:
                        remote_short = short
                        oids.append(oid)
        if remote_short is None:
            for name in ("main", "master"):
                oid = _resolve_commit_oid(wt_path, f"refs/remotes/{remote_name}/{name}")
                if oid is not None:
                    remote_short = name
                    oids.append(oid)
                    break

    local_candidates = (
        (remote_short, "main", "master") if remote_short is not None else ("main", "master")
    )
    for name in dict.fromkeys(local_candidates):
        oid = _resolve_commit_oid(wt_path, f"refs/heads/{name}")
        if oid is not None:
            if oid not in oids:
                oids.append(oid)
            break
    return oids


def _is_ancestor(wt_path: Path, ancestor: str, descendant: str) -> bool:
    if ancestor == descendant:
        return True
    res = run_git(
        ["merge-base", "--is-ancestor", ancestor, descendant],
        cwd=wt_path,
        allowed_exit_codes=(0, 1, 128),
    )
    return res.returncode == 0


def _rev_count(wt_path: Path, start: str, end: str) -> int | None:
    res = run_git(
        ["rev-list", "--count", f"{start}..{end}"],
        cwd=wt_path,
        allowed_exit_codes=(0, 128),
    )
    if res.returncode != 0:
        return None
    try:
        return int(res.stdout.strip())
    except ValueError:
        return None


def _resolve_diff_base_oid(wt_path: Path, base_oid: str, actual_branch: str | None) -> str:
    """Most advanced merge-base between HEAD and default branch(es) that descends from base_oid."""
    if not _OID_RE.fullmatch(base_oid):
        return base_oid
    try:
        candidates = _default_branch_oids(wt_path, actual_branch)
        if not candidates:
            return base_oid
        best = base_oid
        for cand in candidates:
            res = run_git(
                ["merge-base", "HEAD", cand],
                cwd=wt_path,
                allowed_exit_codes=(0, 1, 128),
            )
            if res.returncode != 0:
                continue
            mb = res.stdout.strip().decode("ascii", errors="replace")
            if not _OID_RE.fullmatch(mb) or mb in (base_oid, best):
                continue
            if not _is_ancestor(wt_path, base_oid, mb):
                continue
            if best == base_oid or _is_ancestor(wt_path, best, mb):
                best = mb
            elif _is_ancestor(wt_path, mb, best):
                continue
            else:
                mb_to_head = _rev_count(wt_path, mb, "HEAD")
                best_to_head = _rev_count(wt_path, best, "HEAD")
                if mb_to_head is not None and best_to_head is not None:
                    if mb_to_head < best_to_head:
                        best = mb
                    elif mb_to_head == best_to_head:
                        mb_from_base = _rev_count(wt_path, base_oid, mb)
                        best_from_base = _rev_count(wt_path, base_oid, best)
                        if (
                            mb_from_base is not None
                            and best_from_base is not None
                            and mb_from_base > best_from_base
                        ):
                            best = mb
        return best
    except IsolationError:
        return base_oid


def _changed_paths(wt_path: Path, base_oid: str, status_raw: bytes) -> list[str]:
    """Files changed from base_oid: committed, staged, working tree, and untracked."""
    paths, _ = porcelain_v2_paths(status_raw)
    found = set(paths)
    diff_head = [
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--ignore-submodules=all",
        "--name-only",
        "-z",
    ]
    for revisions in ([base_oid, "HEAD"], ["--cached", base_oid], [base_oid]):
        raw = run_git([*diff_head, *revisions, "--"], cwd=wt_path).stdout
        found.update(decode_git_path(item) for item in raw.split(b"\x00") if item)
    return sorted(found)


def _untracked_count(status_raw: bytes) -> int:
    """Count untracked file entries from `git status --porcelain=v2 -z` output."""
    if not status_raw:
        return 0
    count = 0
    tokens = status_raw.split(b"\x00")
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if not entry:
            continue
        if entry.startswith(b"? "):
            count += 1
        elif entry.startswith(b"2 "):
            # Rename/copy entries consume a second NUL-terminated original path token.
            i += 1
    return count


def _diff_shortstat(wt_path: Path, base_oid: str, status_raw: bytes) -> str | None:
    """Measured `git diff --shortstat` from base_oid to working tree, never raising."""
    if not _OID_RE.fullmatch(base_oid):
        return None
    stat = ""
    try:
        res = run_git(
            [
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--ignore-submodules=all",
                "--shortstat",
                base_oid,
                "--",
            ],
            cwd=wt_path,
            allowed_exit_codes=(0, 1, 128),
        )
        if res.returncode == 0:
            stat = res.stdout.decode("utf-8", errors="replace").strip()
    except (IsolationError, OSError):
        stat = ""
    untracked = _untracked_count(status_raw)
    if stat and untracked:
        return f"{stat}, {untracked} untracked"
    if stat:
        return stat
    if untracked:
        return f"{untracked} untracked"
    return None


def _read_head_and_branch(wt_path: Path) -> tuple[str, str | None]:
    head_oid = (
        run_git(["rev-parse", "--verify", "HEAD^{commit}"], cwd=wt_path)
        .stdout.strip()
        .decode("ascii", errors="replace")
    )
    sym_res = run_git(["symbolic-ref", "-q", "HEAD"], cwd=wt_path, allowed_exit_codes=(0, 1))
    actual_branch: str | None = None
    if sym_res.returncode == 0 and sym_res.stdout.strip():
        raw_ref = decode_git_path(sym_res.line)
        actual_branch = raw_ref.removeprefix("refs/heads/")
    return head_oid, actual_branch


def summarize_record_changes(record: IsolatedRecord) -> ChangeSummary:
    """Collect cumulative changes from base_oid without raising to the caller."""
    wt_path = Path(record.worktree_path)
    try:
        if is_link(wt_path) or not wt_path.is_dir():
            raise IsolationError(f"Isolated worktree is missing or unsafe: {wt_path}")
        if not worktree_link_valid(wt_path, record.worktree_git_dir, Path(record.repo_common_dir)):
            raise IsolationError("Isolated directory is no longer a valid git worktree")
        head_oid, actual_branch = _read_head_and_branch(wt_path)
        status_raw = run_git(STATUS_ARGS, cwd=wt_path).stdout
        combined = _changed_paths(wt_path, record.base_oid, status_raw)
        diff_base_oid = _resolve_diff_base_oid(wt_path, record.base_oid, actual_branch)
        diff_shortstat = _diff_shortstat(wt_path, diff_base_oid, status_raw)
        task_combined = (
            combined
            if diff_base_oid == record.base_oid
            else _changed_paths(wt_path, diff_base_oid, status_raw)
        )
        nested = tuple(nested_repositories(wt_path, status_raw))
        return ChangeSummary(
            id=record.id,
            path=record.worktree_path,
            branch=record.branch,
            summary_status="complete",
            head_oid=head_oid,
            actual_branch=actual_branch,
            changed_files_from_base=tuple(combined[:MAX_SUMMARY_FILES]),
            truncated=len(combined) > MAX_SUMMARY_FILES,
            diff_base_oid=diff_base_oid,
            diff_shortstat=diff_shortstat,
            task_changed_files=tuple(task_combined[:MAX_SUMMARY_FILES]),
            task_changed_files_truncated=len(task_combined) > MAX_SUMMARY_FILES,
            uncommitted=bool(status_raw),
            nested_repos=nested,
        )
    except (IsolationError, OSError, ValueError) as exc:
        return ChangeSummary(
            id=record.id,
            path=record.worktree_path,
            branch=record.branch,
            summary_status="error",
            error=str(exc),
        )


def summarize_unregistered(isolation_id: str, wt_path: Path, branch: str) -> ChangeSummary:
    """Summary without a start commit, for a directory this data root has no registration of."""
    try:
        if is_link(wt_path) or not wt_path.is_dir():
            raise IsolationError(f"Isolated worktree is missing or unsafe: {wt_path}")
        if not foreign_link_valid(wt_path):
            raise IsolationError("Isolated directory is no longer a valid git worktree")
        head_oid, actual_branch = _read_head_and_branch(wt_path)
        status_raw = run_git(STATUS_ARGS, cwd=wt_path).stdout
        nested = tuple(nested_repositories(wt_path, status_raw))
        return ChangeSummary(
            id=isolation_id,
            path=str(wt_path),
            branch=branch,
            summary_status="no_baseline",
            head_oid=head_oid,
            actual_branch=actual_branch,
            uncommitted=bool(status_raw),
            nested_repos=nested,
        )
    except (IsolationError, OSError, ValueError) as exc:
        return ChangeSummary(
            id=isolation_id,
            path=str(wt_path),
            branch=branch,
            summary_status="error",
            error=str(exc),
        )
