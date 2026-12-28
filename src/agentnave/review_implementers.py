"""Who wrote the change under review, from the caller and this workspace's task records (ADR-0172)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agentnave.conversations_store import task_message_id
from agentnave.isolated.repo import isolated_worktree_root
from agentnave.review_family import Implementer
from agentnave.review_slots import is_review_slot
from agentnave.task_isolation import in_same_checkout
from agentnave.task_start import resolve_requested_seat

if TYPE_CHECKING:
    from agentnave.conversations import Conversations
    from agentnave.store import TaskRecord


def _unique(implementers: Iterable[Implementer]) -> list[Implementer]:
    """One entry per model, with the source that tells most."""
    rank = {"caller": 0, "latest_task": 1, "task": 2}
    found: dict[str, Implementer] = {}
    for item in implementers:
        if item.model not in found or rank[item.source] > rank[found[item.model].source]:
            found[item.model] = item
    return list(found.values())


@dataclass(frozen=True)
class _SavedTask:
    task: TaskRecord
    ids: frozenset[str]
    workspace: str


def _saved_tasks(conversations: Conversations, workspaces: Iterable[str]) -> list[_SavedTask]:
    handles: dict[tuple[str, str], set[str]] = {}
    for invocation_id, location in conversations.task_invocations.items():
        handles.setdefault(location, set()).add(invocation_id)
    return [
        _SavedTask(
            task,
            frozenset(
                filter(
                    None,
                    (
                        task_message_id(record.state.id, task.id),
                        task.invocation_id,
                        task.session_id,
                        *handles.get((record.state.id, task.id), ()),
                    ),
                )
            ),
            workspace,
        )
        for workspace in sorted(set(workspaces))
        for record in conversations.workspace_records(workspace)
        if record.state.kind == "task"
        for task in record.state.tasks
    ]


def _actual_model(task: TaskRecord) -> str:
    return task.reported_model or task.model


def _wrote(task: TaskRecord) -> bool:
    """Whether the task may have changed files. Without a declared access it ran unrestricted,
    unless its seat only reviews; a failure counts unless its CLI certainly never ran."""
    if task.never_started or task.error == "start_failed" or task.access == "read":
        return False
    seat, _ = resolve_requested_seat(task.seat, task.role)
    return task.access == "write" or not is_review_slot(seat)


def _writers(tasks: Iterable[TaskRecord], saved: Sequence[_SavedTask]) -> list[TaskRecord]:
    """The tasks that did the writing: a team lead stands for its writing workers, if it had any."""
    found: list[TaskRecord] = []
    for task in tasks:
        turns = (
            {
                item.task.invocation_id
                for item in saved
                if item.task is task
                or (task.session_id is not None and item.task.session_id == task.session_id)
            }
            - {None}
            if task.swarm_role == "sub_boss"
            else set[str | None]()
        )
        workers = [
            item.task
            for item in saved
            if _wrote(item.task) and item.task.parent_invocation_id in turns
        ]
        found.extend(workers or [task])
    return found


def _named_implementers(names: Sequence[str], saved: Sequence[_SavedTask]) -> list[Implementer]:
    found: list[Implementer] = []
    for name in names:
        key = _handle(name)
        tasks = [item.task for item in saved if key in item.ids]
        if tasks:
            tasks = [
                task for task in tasks if not task.never_started and task.error != "start_failed"
            ]
            if not tasks:
                raise ValueError(f"implementer {name!r} is a task that never started")
            found.extend(
                Implementer(_actual_model(task), "task") for task in _writers(tasks, saved)
            )
        elif _looks_like_handle(key):
            raise ValueError(
                f"implementer {name!r} is not a task of this workspace; pass its model name"
            )
        else:
            found.append(Implementer(name, "caller"))
    return found


def _handle(name: str) -> str:
    """The id alone: a message reference may carry a section or version."""
    return name.partition("#")[0].partition("@")[0]


def _looks_like_handle(name: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-f]{8}-?([0-9a-f]{4}-?){3}[0-9a-f]{12}(:t:.*)?", name))


def _latest_change(tasks: Sequence[_SavedTask], saved: Sequence[_SavedTask]) -> list[TaskRecord]:
    """The newest writing task; for a team's worker its lead, which stands for all of them."""
    if not tasks:
        return []
    latest = max(tasks, key=lambda item: item.task.time).task
    if latest.parent_invocation_id is not None:
        for item in saved:
            if (
                item.task.swarm_role == "sub_boss"
                and item.task.invocation_id == latest.parent_invocation_id
            ):
                return [item.task]
    return [latest]


def _directory(task: TaskRecord) -> Path:
    return Path(task.isolation_path or task.cwd)


async def workspace_implementers(
    conversations: Conversations,
    workspaces: Iterable[str],
    names: Sequence[str],
    *,
    own: str | None = None,
    cwd: Path | None = None,
    forwarded: Sequence[str] = (),
) -> list[Implementer]:
    """Who wrote the change under review, from what the caller names and this workspace's records.

    names: model names, or invocation, session or message ids of tasks. Writing tasks whose
    results are forwarded to the reviewer count too. In an isolated directory, which holds one
    change, every task that wrote there counts. A shared checkout gathers unrelated changes: named
    or forwarded tasks settle whose change it is, and otherwise only the newest task that wrote
    there for this boss's own workspace counts, beside any model names given.
    """
    saved = _saved_tasks(conversations, workspaces)
    found = _named_implementers(names, saved)
    keys = {_handle(ref) for ref in forwarded}
    wrote = [item for item in saved if _wrote(item.task)]
    related = [item.task for item in wrote if item.ids & keys]
    settled = bool(related) or any(item.source == "task" for item in found)
    latest: list[TaskRecord] = []
    if cwd is not None:
        isolated = await asyncio.to_thread(isolated_worktree_root, cwd) is not None
        if isolated or not settled:
            directories = {path for item in wrote if (path := _directory(item.task)).is_dir()}
            here = await asyncio.to_thread(in_same_checkout, cwd, directories)
            local = [item for item in wrote if _directory(item.task) in here]
            if isolated:
                related += [item.task for item in local]
            else:
                latest = _latest_change([item for item in local if item.workspace == own], saved)
    found += [Implementer(_actual_model(task), "task") for task in _writers(related, saved)]
    found += [Implementer(_actual_model(task), "latest_task") for task in _writers(latest, saved)]
    return _unique(found)


def group_implementers(
    conversations: Conversations,
    workspace: str | None,
    lead: TaskRecord,
    group: Iterable[str],
    names: Sequence[str],
) -> list[Implementer]:
    """Who wrote a team lead's change: its writing workers, or the lead when no task of the
    group is known to have written; model names given only add to them.
    group: the invocations of the lead's thread."""
    saved = _saved_tasks(conversations, [workspace] if workspace is not None else [])
    parents = set(group)
    members = [item for item in saved if item.task.parent_invocation_id in parents]
    found = _named_implementers(names, members)
    found += [
        Implementer(_actual_model(item.task), "task") for item in members if _wrote(item.task)
    ]
    if all(item.source == "caller" for item in found) and _wrote(lead):
        found.append(Implementer(_actual_model(lead), "task"))
    return _unique(found)
