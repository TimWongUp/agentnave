"""Service-managed isolated Git worktrees, leases, release safety, and recovery (ADR-0085)."""

from agentnave.isolated.leases import (
    IsolationLease,
    other_active_leases,
    repo_lock,
)
from agentnave.isolated.manager import (
    ClaimedIsolation,
    CreatedIsolation,
    IsolatedDirs,
    IsolatedListItem,
)
from agentnave.isolated.prompts import (
    ISOLATED_APPLIED,
    IsolationContext,
    isolation_instructions,
)
from agentnave.isolated.release import ReleaseResult
from agentnave.isolated.repo import (
    WORKTREES_DIR_NAME,
    IsolationError,
    shares_cwd_tree,
)
from agentnave.isolated.summary import MAX_SUMMARY_FILES, ChangeSummary

__all__ = [
    "ChangeSummary",
    "ClaimedIsolation",
    "CreatedIsolation",
    "ISOLATED_APPLIED",
    "IsolatedDirs",
    "IsolatedListItem",
    "IsolationContext",
    "IsolationError",
    "IsolationLease",
    "MAX_SUMMARY_FILES",
    "ReleaseResult",
    "WORKTREES_DIR_NAME",
    "isolation_instructions",
    "other_active_leases",
    "repo_lock",
    "shares_cwd_tree",
]
