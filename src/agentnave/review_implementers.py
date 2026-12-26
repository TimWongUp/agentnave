"""Who wrote the change under review, from the caller and this workspace's task records (ADR-0172)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agentnave.conversations_store import task_message_id
from agentnave.review_family import Implementer
from agentnave.task_isolation import sharing_work_tree

if TYPE_CHECKING:
    from agentnave.conversations import Conversations
    from agentnave.store import TaskRecord


def _unique(implementers: Iterable[Implementer]) -> list[Implementer]:
    """One entry per model; what a task records outranks the caller naming the same model."""
    found: dict[str, Implementer] = {}
    for item in implementers:
        if item.model not in found or item.source == "task":
            found[item.model] = item
    return list(found.values())


@dataclass(frozen=True)
class _SavedTask:
    task: TaskRecord
    ids: frozenset[str]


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
        )
        for workspace in sorted(set(workspaces))
        for record in conversations.workspace_records(workspace)
        if record.state.kind == "task"
        for task in record.state.tasks
    ]


def _actual_model(task: TaskRecord) -> str:
    return task.reported_model or task.model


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
            if item.task.access == "write" and item.task.parent_invocation_id in turns
        ]
        found.extend(workers or [task])
    return found


def _named_implementers(names: Sequence[str], saved: Sequence[_SavedTask]) -> list[Implementer]:
    found: list[Implementer] = []
    for name in names:
        key = _handle(name)
        tasks = [item.task for item in saved if key in item.ids]
        if tasks:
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


def _directory(task: TaskRecord) -> Path:
    return Path(task.isolation_path or task.cwd)


async def workspace_implementers(
    conversations: Conversations,
    workspaces: Iterable[str],
    names: Sequence[str],
    *,
    cwd: Path | None = None,
    forwarded: Sequence[str] = (),
) -> list[Implementer]:
    """Who wrote the change under review, from what the caller names and this workspace's records.

    names: model names, or invocation, session or message ids of tasks. Writing tasks whose
    results are forwarded to the reviewer count too, and so does every writing task that ran in
    the reviewer's isolated directory, which holds one change. A shared checkout gathers unrelated
    changes, so its writers count only when nothing else tells.
    """
    saved = _saved_tasks(conversations, workspaces)
    found = _named_implementers(names, saved)
    keys = {_handle(ref) for ref in forwarded}
    related = [item.task for item in saved if item.task.access == "write" and item.ids & keys]
    if cwd is not None:
        writers = [item.task for item in saved if item.task.access == "write"]
        directories = {path for task in writers if (path := _directory(task)).is_dir()}
        here = await asyncio.to_thread(lambda: set(sharing_work_tree(cwd, directories)))
        local = [task for task in writers if _directory(task) in here]
        isolated = [task for task in local if task.isolation_path is not None]
        related += isolated or ([] if found or related else local)
    found += [Implementer(_actual_model(task), "task") for task in _writers(related, saved)]
    return _unique(found)


def group_implementers(
    conversations: Conversations,
    workspace: str | None,
    lead: TaskRecord,
    group: Iterable[str],
    names: Sequence[str],
) -> list[Implementer]:
    """Who wrote a team lead's change: its writing workers, or the lead when it had none and
    nobody was named. group: the invocations of the lead's thread."""
    saved = _saved_tasks(conversations, [workspace] if workspace is not None else [])
    parents = set(group)
    members = [item for item in saved if item.task.parent_invocation_id in parents]
    found = _named_implementers(names, members)
    found += [
        Implementer(_actual_model(item.task), "task")
        for item in members
        if item.task.access == "write"
    ]
    if not found and lead.access == "write":
        found.append(Implementer(_actual_model(lead), "task"))
    return _unique(found)
