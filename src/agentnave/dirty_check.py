"""Best-effort, checkout-wide diagnostics for a single read-only provider turn."""

from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from agentnave.isolated.release import STATUS_ARGS, porcelain_v2_paths, stat_fingerprint
from agentnave.isolated.repo import decode_git_path, is_link, run_git, same_dir

_MAX_PATHS = 10


@dataclass(frozen=True)
class Snapshot:
    root: Path
    oid: str
    branch: bytes
    entries: dict[str, tuple[bytes, str | None]]


def _nearest_root(cwd: Path) -> Path | None:
    # Invocation cwds are resolved. A writer may have removed its own subdirectory.
    return next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), None)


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
        root = _nearest_root(cwd)
        if root is None or root.resolve(strict=True) != root:
            return None
        # Never follow core.worktree into a different checkout.
        top = run_git(["rev-parse", "--show-toplevel"], cwd=cwd, timeout=5).line
        if not same_dir(root, Path(decode_git_path(top))):
            return None
        # Suppress index refresh writes. One record per path, including both sides of renames.
        raw = run_git(
            ["--no-optional-locks", *STATUS_ARGS, "--branch", "--no-ahead-behind", "--no-renames"],
            cwd=root,
            timeout=5,
        ).stdout
        entries: dict[str, tuple[bytes, str | None]] = {}
        oid = ""
        branch = b""
        for item in raw.split(b"\0"):
            if item.startswith(b"# branch.oid "):
                oid = item.removeprefix(b"# branch.oid ").decode("ascii")
            elif item.startswith(b"# branch.head "):
                branch = item
            else:
                paths, untracked = porcelain_v2_paths(item)
                for path in paths:
                    if path.endswith("/"):
                        continue
                    # Keep Git's deletion record even when a parent became a link or repo.
                    fingerprint = None
                    with suppress(OSError, ValueError):
                        if _safe_parent(root, path):
                            fingerprint = stat_fingerprint(root / path)
                        elif untracked:
                            # Git may enumerate untracked names under a formerly tracked directory.
                            continue
                    entries[path] = (item, fingerprint)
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
            "diff-tree",
            "-r",
            "--no-ext-diff",
            "--no-textconv",
            "--ignore-submodules=none",
            "--no-renames",
            "--name-only",
            "-z",
            before.oid,
            after.oid,
            "--",
        ]
    raw = run_git(args, cwd=before.root, timeout=5).stdout
    return {decode_git_path(path) for path in raw.split(b"\0") if path}


@dataclass
class Changes:
    """One bounded warning across all turns, including a lead waking after its children."""

    head: bool = False
    paths: set[str] = field(default_factory=set[str])
    omitted: int = 0

    def observe(self, before: Snapshot, after: Snapshot, writers: set[Path]) -> None:
        if before.root != after.root:
            return
        for writer in writers:
            root = _nearest_root(writer)
            if root is not None and same_dir(before.root, root):
                return
        self.head |= (before.oid, before.branch) != (after.oid, after.branch)
        changed = before.entries.keys() ^ after.entries.keys()
        for path in before.entries.keys() & after.entries.keys():
            old_status, old_stat = before.entries[path]
            status, stat = after.entries[path]
            if status != old_status or (
                stat is not None and old_stat is not None and stat != old_stat
            ):
                changed.add(path)
        # A missing old commit must not hide the HEAD change.
        with suppress(OSError, ValueError):
            changed.update(_committed_paths(before, after))
        changed.difference_update(self.paths)
        room = _MAX_PATHS - len(self.paths)
        self.paths.update(sorted(changed)[:room])
        self.omitted += max(0, len(changed) - room)

    def warning(self) -> str | None:
        if not self.head and not self.paths:
            return None
        details = ["HEAD changed"] if self.head else []
        for path in sorted(self.paths):
            name = repr(path)
            details.append(name if len(name) <= 160 else name[:159] + "…")
        if self.omitted:
            details.append(f"+{self.omitted} more")
        return "Git changes detected during read-only task (access=read): " + ", ".join(details)
