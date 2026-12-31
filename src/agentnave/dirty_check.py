"""Best-effort, checkout-wide diagnostics for a single read-only provider turn."""

from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from agentnave.isolated.release import STATUS_ARGS, porcelain_v2_paths, stat_fingerprint
from agentnave.isolated.repo import decode_git_path, is_link, run_git
from agentnave.task_isolation import in_same_checkout, work_tree_root

_MAX_PATHS = 10


@dataclass(frozen=True)
class Snapshot:
    root: Path
    oid: str
    branch: bytes
    entries: dict[str, tuple[bytes, bytes]]


def _safe_parent(root: Path, path: str) -> bool:
    # A tracked directory may now be a symlink or an independent checkout.
    parent = root
    for part in Path(path).parts[:-1]:
        parent /= part
        if is_link(parent) or (parent / ".git").exists():
            return False
    return True


def snapshot(cwd: Path) -> Snapshot | None:
    try:
        root = work_tree_root(cwd)
        if root is None:
            return None
        # Suppress index refresh writes. One record per path, including both sides of renames.
        raw = run_git(
            ["--no-optional-locks", *STATUS_ARGS, "--branch", "--no-ahead-behind", "--no-renames"],
            cwd=root,
            timeout=5,
        ).stdout
        entries: dict[str, tuple[bytes, bytes]] = {}
        oid = ""
        branch = b""
        for item in raw.split(b"\0"):
            if item.startswith(b"# branch.oid "):
                oid = item.removeprefix(b"# branch.oid ").decode("ascii")
            elif item.startswith(b"# branch.head "):
                branch = item
            else:
                paths, _ = porcelain_v2_paths(item)
                for path in paths:
                    if not path.endswith("/") and _safe_parent(root, path):
                        entries[path] = (item, stat_fingerprint(root, [path]))
        return Snapshot(root, oid, branch, entries) if oid else None
    except (OSError, ValueError):
        return None


def _committed_paths(before: Snapshot, after: Snapshot) -> set[str]:
    if before.oid == after.oid:
        return set()
    if "(initial)" in (before.oid, after.oid):
        oid = after.oid if before.oid == "(initial)" else before.oid
        args = ["ls-tree", "-r", "--name-only", "-z", oid]
    else:
        args = [
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--ignore-submodules=all",
            "--no-renames",
            "--name-only",
            "-z",
            before.oid,
            after.oid,
            "--",
        ]
    raw = run_git(args, cwd=before.root, timeout=5).stdout
    return {decode_git_path(path) for path in raw.split(b"\0") if path}


def dirty_warning(before: Snapshot, after: Snapshot | None, writers: set[Path]) -> str | None:
    if after is None or before.root != after.root:
        return None
    head = (before.oid, before.branch) != (after.oid, after.branch)
    changed = {
        path
        for path in before.entries.keys() | after.entries.keys()
        if before.entries.get(path) != after.entries.get(path)
    }
    if not head and not changed:
        return None
    try:
        if writers and in_same_checkout(before.root, writers):
            return None
    except (OSError, ValueError):
        return None
    # A missing old commit must not hide the HEAD change.
    with suppress(OSError, ValueError):
        changed.update(_committed_paths(before, after))
    details = ["HEAD changed"] if head else []
    for path in sorted(changed)[:_MAX_PATHS]:
        name = repr(path)
        details.append(name if len(name) <= 160 else name[:159] + "…")
    if len(changed) > _MAX_PATHS:
        details.append(f"+{len(changed) - _MAX_PATHS} more")
    return "Git changes detected during read-only task (access=read): " + ", ".join(details)
