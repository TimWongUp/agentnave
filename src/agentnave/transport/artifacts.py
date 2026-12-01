"""Saved Git facts and verifiable artifact declarations."""

from __future__ import annotations

import re
from collections import defaultdict
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from typing_extensions import TypedDict

from agentnave.transport.history import Source
from agentnave.transport.sections import MessageIndex

if TYPE_CHECKING:
    from agentnave.conversations import Conversations
    from agentnave.isolated.summary import ChangeSummary
    from agentnave.store import TaskRecord


class IsolationFacts(TypedDict):
    summary_status: str
    changed_files_from_base: list[str]
    head_oid: str | None
    branch: str
    uncommitted: bool | None
    truncated: bool


def isolation_facts(summary: ChangeSummary) -> IsolationFacts:
    return {
        "summary_status": summary.summary_status,
        "changed_files_from_base": list(summary.changed_files_from_base),
        "head_oid": summary.head_oid,
        "branch": summary.actual_branch or summary.branch,
        "uncommitted": summary.uncommitted,
        "truncated": summary.truncated,
    }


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


def file_conflicts(observations: list[IsolationObservation]) -> list[FileConflict]:
    paths: dict[tuple[str, str, str], dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for observed in observations:
        for path in observed.facts["changed_files_from_base"]:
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
) -> dict[str, object] | None:
    declared = index.card.get("artifacts", "")
    paths = dict.fromkeys(
        match.rstrip(".,;。；")
        for groups in re.findall(r"`([^`\n]+)`|([\w./\\-]+\.[\w-]+)", declared)
        for match in groups
        if match
    )
    if not declared and facts is None:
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
    }


async def wait_conflicts(
    conversations: Conversations,
    handles: set[str],
) -> list[FileConflict]:
    from agentnave.threaded import to_thread_uninterrupted

    affected: set[str] = set()
    pending: list[tuple[str, str, TaskRecord]] = []
    for invocation, (conv, task_id) in list(conversations.task_invocations.items()):
        record = conversations.records.get(conv)
        if record is None or record.state.manager_session is None:
            continue
        workspace = record.state.manager_session
        task = next((item for item in record.state.tasks if item.id == task_id), None)
        if task is None or task.isolation_id is None:
            continue
        if invocation in handles:
            affected.add(workspace)
        if invocation in handles or task.id in conversations.running_tasks:
            pending.append((invocation, workspace, task))
    if not affected:
        return []
    work = [(inv, ws, task) for inv, ws, task in pending if ws in affected]
    if len(work) < 2:
        return []

    def observe() -> list[FileConflict]:
        observations: list[IsolationObservation] = []
        for inv, workspace, task in work:
            if task.isolation_id is None or task.isolation_main_root is None:
                continue
            summary = conversations.isolation_summaries.get(inv)
            if summary is None:
                summary = conversations.isolated.summarize_changes(
                    task.isolation_id,
                    fallback_path=task.isolation_path or "",
                    fallback_branch=task.isolation_branch,
                )
            observations.append(
                IsolationObservation(
                    inv,
                    workspace,
                    task.isolation_main_root,
                    task.isolation_id,
                    isolation_facts(summary),
                )
            )
        return file_conflicts(observations)

    return await to_thread_uninterrupted(observe)
