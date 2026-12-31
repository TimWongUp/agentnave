"""Saved Git facts and verifiable artifact declarations."""

from __future__ import annotations

import re
from collections import defaultdict
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, NotRequired

from typing_extensions import TypedDict

from agentnave.transport.history import Source
from agentnave.transport.sections import MessageIndex

if TYPE_CHECKING:
    from agentnave.conversations import Conversations
    from agentnave.isolated.summary import ChangeSummary
    from agentnave.store import TaskRecord

MAX_WAIT_FILE_CONFLICTS = 5


class IsolationFacts(TypedDict):
    summary_status: str
    changed_files_from_base: list[str]
    task_changed_files: NotRequired[list[str]]
    diff_base_oid: NotRequired[str | None]
    diff_shortstat: NotRequired[str]
    task_changed_files_truncated: NotRequired[bool]
    head_oid: str | None
    branch: str
    uncommitted: bool | None
    truncated: bool


def isolation_facts(summary: ChangeSummary) -> IsolationFacts:
    facts: IsolationFacts = {
        "summary_status": summary.summary_status,
        "changed_files_from_base": list(summary.changed_files_from_base),
        "task_changed_files": list(summary.task_changed_files),
        "head_oid": summary.head_oid,
        "branch": summary.actual_branch or summary.branch,
        "uncommitted": summary.uncommitted,
        "truncated": summary.truncated,
    }
    if summary.diff_base_oid is not None:
        facts["diff_base_oid"] = summary.diff_base_oid
    if summary.diff_shortstat:
        facts["diff_shortstat"] = summary.diff_shortstat
    if summary.task_changed_files_truncated:
        facts["task_changed_files_truncated"] = True
    return facts


@dataclass(frozen=True)
class IsolationObservation:
    invocation_id: str
    workspace: str
    repository: str
    isolation_id: str
    facts: IsolationFacts


class FileConflict(TypedDict):
    path: str
    invocation_ids: list[str]


def _task_paths(facts: IsolationFacts) -> list[str]:
    if "task_changed_files" in facts:
        return facts["task_changed_files"]
    return facts["changed_files_from_base"]


def file_conflicts(observations: list[IsolationObservation]) -> list[FileConflict]:
    paths: dict[tuple[str, str, str], dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for observed in observations:
        for path in _task_paths(observed.facts):
            key = (observed.workspace, observed.repository, path)
            paths[key][observed.isolation_id].add(observed.invocation_id)
    return [
        {"path": path, "invocation_ids": sorted({inv for ids in owners.values() for inv in ids})}
        for (_, _, path), owners in sorted(paths.items())
        if len(owners) > 1
    ]


_MAX_DECLARED_PATHS = 64


def _is_remote_or_device_path(value: str, candidate: Path) -> bool:
    if value.startswith(("\\\\", "//")):
        return True
    drive = candidate.drive
    return drive.startswith(("\\\\", "//"))


def artifact_row(
    source: Source,
    index: MessageIndex,
    cwd: str | None,
    facts: IsolationFacts | None,
    usage: dict[str, int | float] | None = None,
) -> dict[str, object] | None:
    declared = index.card.get("artifacts", "")
    paths = dict.fromkeys(
        match.rstrip(".,;。；")
        for groups in re.findall(r"`([^`\n]+)`|([\w./\\-]+\.[\w-]+)", declared)
        for match in groups
        if match
    )
    if not declared and facts is None and not usage:
        return None
    artifacts: list[dict[str, object]] = []
    for value in list(paths)[:_MAX_DECLARED_PATHS]:
        path = Path(value)
        candidate = path if path.is_absolute() else Path(cwd) / path if cwd else None
        exists = None
        if candidate is not None and not _is_remote_or_device_path(value, candidate):
            with suppress(OSError, ValueError):
                exists = candidate.exists()
        artifacts.append({"path": value, "exists": exists})
    return {
        "message_id": source.message_id,
        "content_sha": index.content_sha,
        **({"declared": declared, "artifacts": artifacts} if declared else {}),
        **({"isolation": facts} if facts is not None else {}),
        **({"usage": usage} if usage else {}),
    }


class FileConflictDedup:
    """Per-(workspace, repository) dedup cache for wait file_conflicts.

    Deliberately outside restart_safe: losing this cache on restart only causes at most one
    duplicate conflict reminder on the next wait, with no data loss or workflow break.
    """

    def __init__(self) -> None:
        self._seen: dict[tuple[str, str], dict[str, frozenset[str]]] = {}
        self._rollbacks: dict[
            int, list[tuple[tuple[str, str], dict[str, frozenset[str]] | None]]
        ] = {}

    def filter_new(
        self,
        scopes: set[tuple[str, str]],
        found: dict[tuple[str, str], list[FileConflict]],
        *,
        receipt_id: int | None = None,
    ) -> list[FileConflict]:
        emitted: list[FileConflict] = []
        rollback: list[tuple[tuple[str, str], dict[str, frozenset[str]] | None]] = []
        for scope in sorted(scopes):
            scope_conflicts = found.get(scope, [])
            prev = self._seen.get(scope)
            if not scope_conflicts:
                if prev is not None:
                    self._seen.pop(scope, None)
                continue
            curr_map = {item["path"]: frozenset(item["invocation_ids"]) for item in scope_conflicts}
            prev_map = prev or {}
            new_items = [
                item
                for item in scope_conflicts
                if item["path"] not in prev_map
                or not (curr_map[item["path"]] <= prev_map[item["path"]])
            ]
            self._seen[scope] = curr_map
            if not new_items:
                continue
            rollback.append((scope, prev))
            if len(scope_conflicts) <= MAX_WAIT_FILE_CONFLICTS:
                emitted.extend(scope_conflicts)
            else:
                new_paths = {item["path"] for item in new_items}
                existing = [item for item in scope_conflicts if item["path"] not in new_paths]
                emitted.extend(new_items)
                emitted.extend(existing)
        if receipt_id is not None and rollback:
            self._rollbacks[receipt_id] = rollback
        return emitted

    def finish_delivery(self, receipt_id: int, *, delivered: bool) -> None:
        rollback = self._rollbacks.pop(receipt_id, None)
        if delivered or not rollback:
            return
        for scope, prev in rollback:
            if prev is None:
                self._seen.pop(scope, None)
            else:
                self._seen[scope] = prev


async def wait_conflicts(
    conversations: Conversations,
    handles: set[str],
    *,
    receipt_id: int | None = None,
    team: FileConflictDedup | None = None,
) -> list[FileConflict]:
    from agentnave.threaded import to_thread_uninterrupted

    dedup = team if team is not None else conversations.file_conflict_dedup
    affected_scopes: set[tuple[str, str]] = set()
    pending: list[tuple[str, str, str, TaskRecord]] = []
    for invocation, (conv, task_id) in list(conversations.task_invocations.items()):
        if team is not None and invocation not in handles:
            continue
        record = conversations.records.get(conv)
        if record is None or record.state.manager_session is None:
            continue
        workspace = record.state.manager_session
        task = next((item for item in record.state.tasks if item.id == task_id), None)
        if task is None or task.isolation_id is None or task.isolation_main_root is None:
            continue
        scope = (workspace, task.isolation_main_root)
        if invocation in handles:
            affected_scopes.add(scope)
        if invocation in handles or task.id in conversations.running_tasks:
            pending.append((invocation, workspace, task.isolation_main_root, task))
    if not affected_scopes:
        return []
    work_by_scope: dict[tuple[str, str], list[tuple[str, str, str, TaskRecord]]] = defaultdict(list)
    for item in pending:
        scope = (item[1], item[2])
        if scope in affected_scopes:
            work_by_scope[scope].append(item)
    active_scopes = {scope for scope, items in work_by_scope.items() if len(items) >= 2}
    if not active_scopes:
        return dedup.filter_new(affected_scopes, {}, receipt_id=receipt_id)

    def observe() -> dict[tuple[str, str], list[FileConflict]]:
        by_scope: dict[tuple[str, str], list[IsolationObservation]] = defaultdict(list)
        for scope in active_scopes:
            for inv, workspace, main_root, task in work_by_scope[scope]:
                if task.isolation_id is None:
                    continue
                summary = conversations.isolation_summaries.get(inv)
                if summary is None:
                    summary = conversations.isolated.summarize_changes(
                        task.isolation_id,
                        fallback_path=task.isolation_path or "",
                        fallback_branch=task.isolation_branch,
                    )
                by_scope[scope].append(
                    IsolationObservation(
                        inv,
                        workspace,
                        main_root,
                        task.isolation_id,
                        isolation_facts(summary),
                    )
                )
        return {scope: file_conflicts(obs) for scope, obs in by_scope.items()}

    found = await to_thread_uninterrupted(observe)
    return dedup.filter_new(affected_scopes, found, receipt_id=receipt_id)
