"""Operation-local private naming contexts; no cache survives a scan, save or live tick.

naming_batch() lets the operations of one dispatch reuse conversations already read, each checked
against its saved revision first, so a save made between them is always seen.
"""

from __future__ import annotations

import logging
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from agentnave.db import Database
from agentnave.member_names import private_key, private_members
from agentnave.naming import MemberName
from agentnave.store import Conversation, Record


def _facts(state: Conversation) -> tuple[tuple[object, ...], ...]:
    return tuple(
        (
            t.id,
            t.time,
            t.provider,
            t.session_id,
            t.model,
            t.reported_model,
            t.role,
            t.account_label or t.account,
        )
        for t in state.tasks
    )


@dataclass
class _WorkspaceNames:
    states: dict[str, Conversation]
    revs: dict[str, int]
    view_revs: dict[str, int | None]  # of the views rows, read with or before the states
    facts: dict[str, tuple[tuple[object, ...], ...]] = field(
        default_factory=lambda: dict[str, tuple[tuple[object, ...], ...]]()
    )
    members: list[MemberName] = field(default_factory=lambda: list[MemberName]())

    def peers(self, state: Conversation) -> list[MemberName]:
        facts = _facts(state)
        if not self.facts or self.facts.get(state.id) != facts:
            # Replace this conversation before deriving keys: a task acquiring its native
            # session must not coexist with its older, session-less database copy.
            self.states[state.id] = state
            self.facts = {id_: _facts(s) for id_, s in self.states.items()}
            self.members = private_members(self.states.values())
        return self.members


_SCOPES: ContextVar[dict[tuple[Database, str | None, str | None], _WorkspaceNames] | None] = (
    ContextVar("private_naming_scopes", default=None)
)


class _Batch:
    def __init__(self) -> None:
        self.open = True
        self.loaded: dict[tuple[Database, str], dict[str, tuple[Conversation, int]]] = {}


_BATCH: ContextVar[_Batch | None] = ContextVar("private_naming_batch", default=None)


@contextmanager
def naming_batch() -> Generator[None]:
    """Reuse unchanged conversations across the naming scopes of one dispatch, awaits included."""
    batch = _Batch()
    token = _BATCH.set(batch)
    try:
        yield
    finally:
        _BATCH.reset(token)
        # The runs started meanwhile copied this context and outlive it.
        batch.open = False
        batch.loaded.clear()


@contextmanager
def naming_scope() -> Generator[None]:
    if _SCOPES.get() is not None:
        yield
        return
    token = _SCOPES.set({})
    try:
        yield
    finally:
        _SCOPES.reset(token)


def private_states(record: Record, state: Conversation | None = None) -> _WorkspaceNames:
    state = record.state if state is None else state
    workspace = state.manager_session
    key = (record.db, workspace, state.id if workspace is None else None)
    scopes = _SCOPES.get()
    if scopes is not None and key in scopes:
        return scopes[key]
    batch = _BATCH.get()
    known = (
        batch.loaded.setdefault((record.db, workspace), {})
        if batch is not None and batch.open and workspace is not None
        else None
    )
    try:
        if known is None:
            found = record.db.private_conversations(workspace)
        else:
            found = record.db.private_conversations(workspace, known)
            known.clear()
            known.update({state.id: (state, rev) for state, rev, _ in found})
    except OSError:
        # Naming is derived; a failed sibling read cannot prevent an authoritative save.
        logging.getLogger(__name__).warning("Could not read workspace member names")
        found = []
    names = _WorkspaceNames(
        {s.id: s for s, _, _ in found},
        {s.id: rev for s, rev, _ in found},
        {s.id: view_rev for s, _, view_rev in found},
    )
    if scopes is not None:
        scopes[key] = names
    return names


def naming_peers(record: Record, state: Conversation | None = None) -> list[MemberName] | None:
    state = record.state if state is None else state
    if state.kind != "task":
        return None
    return private_states(record, state).peers(state)


def renamed(
    states: Iterable[Conversation], before: list[MemberName], after: list[MemberName]
) -> set[str]:
    """Conversations whose shown names may differ between two member lists of one workspace."""
    delta = list(set(before) ^ set(after))
    if not delta:
        return set()
    # A name depends on its own entry and on whether any other member collides with it.
    keys = {member.key for member in delta}
    keys.update(m.key for m in after if m.key not in keys and m.identity(delta) != m.identity([]))
    return {s.id for s in states if any(private_key(s, task) in keys for task in s.tasks)}
