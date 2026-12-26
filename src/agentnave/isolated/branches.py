"""Managed branch checks shared by release, recovery and rollback."""

from __future__ import annotations

from pathlib import Path

from agentnave.isolated.repo import IsolationError, ref_exists, run_git
from agentnave.isolated.store import MANAGED_BRANCH_PREFIX, IsolatedRecord


def verify_managed_branch_ref(record: IsolatedRecord) -> None:
    """Refuse a record whose branch is not exactly its own refs/heads/agentnave/<id>."""
    expected = f"{MANAGED_BRANCH_PREFIX}{record.id}"
    if record.branch_ref != expected:
        raise IsolationError(f"Managed branch {record.branch_ref} does not match {expected}")


def has_unique_commits(cwd: Path, oid: str) -> bool:
    """Whether oid holds commits no durable branch reaches.

    `for-each-ref --contains` reports a false match with exit 0 when a promisor object is
    missing; this walk fails instead. Symbolic refs are left out: one pointing at the managed
    branch would vouch for it and dangle once the branch is deleted, and one pointing at another
    branch adds nothing that branch does not already count for.
    """
    managed = MANAGED_BRANCH_PREFIX.removeprefix("refs/heads/")
    heads, remotes = _symbolic_refs(cwd)
    out = run_git(
        [
            "rev-list",
            "--count",
            oid,
            "--not",
            f"--exclude={managed}*",
            *(f"--exclude={name}" for name in heads),
            "--branches",
            *(f"--exclude={name}" for name in remotes),
            "--remotes",
        ],
        cwd=cwd,
    ).stdout
    try:
        return int(out.strip()) > 0
    except ValueError as exc:
        raise IsolationError("Could not tell whether the managed branch is merged") from exc


def _symbolic_refs(cwd: Path) -> tuple[list[str], list[str]]:
    """Symbolic refs under refs/heads/ and refs/remotes/, named as --exclude expects them.

    Ref names cannot hold glob characters, so each name excludes exactly that ref.
    """
    out = run_git(
        ["for-each-ref", "--format=%(symref) %(refname)", "refs/heads/", "refs/remotes/"],
        cwd=cwd,
    ).stdout
    heads: list[str] = []
    remotes: list[str] = []
    # Only "\n" ends a line: ref names may hold U+2028 or U+0085, where splitlines() breaks.
    for line in out.decode("utf-8", errors="surrogateescape").split("\n"):
        target, _, name = line.partition(" ")
        if not target:
            continue
        if name.startswith("refs/heads/"):
            heads.append(name.removeprefix("refs/heads/"))
        elif name.startswith("refs/remotes/"):
            remotes.append(name.removeprefix("refs/remotes/"))
    return heads, remotes


def branch_tip(main_root: Path, branch_ref: str) -> str:
    """The commit the managed branch points at, or "" once it is gone."""
    if not ref_exists(main_root, branch_ref):
        return ""
    return (
        run_git(
            ["rev-parse", "--verify", "--end-of-options", f"{branch_ref}^{{commit}}"],
            cwd=main_root,
        )
        .stdout.strip()
        .decode("ascii", errors="replace")
    )


def _is_pushed_to_remote(cwd: Path, head_oid: str) -> bool:
    """Whether every commit reachable from head_oid is reachable from a non-symbolic remote ref."""
    out = run_git(
        ["for-each-ref", "--format=%(symref) %(refname)", "refs/remotes/"],
        cwd=cwd,
    ).stdout
    symbolic: list[str] = []
    concrete_count = 0
    for line in out.decode("utf-8", errors="surrogateescape").split("\n"):
        if not line:
            continue
        target, _, name = line.partition(" ")
        if target:
            if name.startswith("refs/remotes/"):
                symbolic.append(name.removeprefix("refs/remotes/"))
        elif name.startswith("refs/remotes/"):
            concrete_count += 1
    if concrete_count == 0:
        return False
    count_out = run_git(
        [
            "rev-list",
            "--count",
            head_oid,
            "--not",
            *(f"--exclude={name}" for name in symbolic),
            "--remotes",
        ],
        cwd=cwd,
    ).stdout
    try:
        return int(count_out.strip()) == 0
    except ValueError:
        return False


def _mainline_candidates(main_root: Path, actual_ref: str) -> list[str]:
    """Candidate mainline refs to test merge / squash-merge against, excluding actual_ref."""
    candidates: list[str] = []

    def add(ref: str) -> None:
        if (
            ref
            and ref != actual_ref
            and not ref.startswith(MANAGED_BRANCH_PREFIX)
            and ref not in candidates
            and ref_exists(main_root, ref)
        ):
            candidates.append(ref)

    origin_head = run_git(
        ["symbolic-ref", "-q", "refs/remotes/origin/HEAD"],
        cwd=main_root,
        allowed_exit_codes=(0, 1),
    )
    if origin_head.returncode == 0:
        add(origin_head.line.decode("utf-8", errors="surrogateescape").strip())
    for default_ref in (
        "refs/heads/main",
        "refs/heads/master",
        "refs/remotes/origin/main",
        "refs/remotes/origin/master",
    ):
        add(default_ref)
    main_head = run_git(
        ["symbolic-ref", "-q", "HEAD"],
        cwd=main_root,
        allowed_exit_codes=(0, 1),
    )
    if main_head.returncode == 0:
        head_ref = main_head.line.decode("utf-8", errors="surrogateescape").strip()
        if head_ref.startswith("refs/heads/"):
            add(head_ref)
    return candidates


def _is_squash_merged(main_root: Path, target: str, head_oid: str) -> bool:
    """Strictly check whether head_oid's net diff from merge-base matches a commit on target.

    100% read-only (never creates git objects). Fails closed on any ambiguity or empty diff.
    """
    mb_res = run_git(
        ["merge-base", target, head_oid],
        cwd=main_root,
        allowed_exit_codes=(0, 1),
    )
    if mb_res.returncode != 0:
        return False
    mb = mb_res.line.decode("ascii", errors="replace").strip()
    if not mb:
        return False
    diff_res = run_git(
        [
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--ignore-submodules=none",
            "--submodule=short",
            mb,
            head_oid,
        ],
        cwd=main_root,
    )
    if not diff_res.stdout.strip():
        return False
    branch_pid_out = run_git(
        ["patch-id", "--verbatim"],
        cwd=main_root,
        stdin=diff_res.stdout,
    ).line.decode("ascii", errors="replace")
    branch_parts = branch_pid_out.split()
    if not branch_parts:
        return False
    branch_patch_id = branch_parts[0]
    log_res = run_git(
        [
            "log",
            "--no-merges",
            "--max-count=200",
            "-p",
            "--no-ext-diff",
            "--no-textconv",
            "--ignore-submodules=none",
            "--submodule=short",
            "--format=commit %H",
            f"{mb}..{target}",
        ],
        cwd=main_root,
    )
    if not log_res.stdout.strip():
        return False
    pids_out = run_git(
        ["patch-id", "--verbatim"],
        cwd=main_root,
        stdin=log_res.stdout,
    ).stdout.decode("ascii", errors="replace")
    for line in pids_out.splitlines():
        parts = line.split()
        if parts and parts[0] == branch_patch_id:
            return True
    return False


def switched_branch_is_safe(
    main_root: Path, wt_path: Path, actual_ref: str, head_oid: str
) -> str | None:
    """Return a safety reason if head_oid on actual_ref is pushed or merged into mainline.

    Returns None whenever safety cannot be proven (fail closed).
    """
    if _is_pushed_to_remote(wt_path, head_oid):
        return "pushed to remote"
    for target in _mainline_candidates(main_root, actual_ref):
        anc = run_git(
            ["merge-base", "--is-ancestor", head_oid, target],
            cwd=main_root,
            allowed_exit_codes=(0, 1),
        )
        if anc.returncode == 0:
            return f"merged into {target}"
        if _is_squash_merged(main_root, target, head_oid):
            return f"squash-merged into {target}"
    return None
