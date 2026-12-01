"""Read only public authority rows, without descending into round bodies."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import NamedTuple

from agentnave.transport.index_store import entry_id, task_id


class Source(NamedTuple):
    message_id: str
    text: str
    capture_incomplete: bool
    kind: str
    status: str
    round: int | None


def public_sources(
    connection: sqlite3.Connection,
    conversation: str,
    message_id: str | None = None,
) -> Iterator[Source]:
    """Every query is scoped by conversation before any body is returned."""
    local = message_id.split(":", 2)[-1] if message_id else None
    if message_id is None or ":t:" in message_id:
        yield from _task_sources(connection, conversation, local)
    if (message_id is None or ":e:" in message_id) and (
        local is None or (local.isascii() and local.isdigit() and len(local) < 19)
    ):
        yield from _entry_sources(connection, conversation, int(local) if local else None)


def _task_sources(
    connection: sqlite3.Connection, conversation: str, local: str | None
) -> Iterator[Source]:
    sql = (
        "SELECT id, json_extract(body, '$.output'), json_extract(body, '$.capture_incomplete'), "
        "status FROM tasks WHERE conversation_id = ? AND status != 'running'"
    )
    args = (conversation,)
    if local is not None:
        sql += " AND id = ?"
        args += (local,)
    for id_, body, partial, status in connection.execute(sql + " ORDER BY position", args):
        yield Source(task_id(conversation, id_), body or "", bool(partial), "task", status, None)


def _entry_sources(
    connection: sqlite3.Connection, conversation: str, position: int | None
) -> Iterator[Source]:
    sql = (
        "SELECT position, json_extract(body, '$.text'), json_extract(body, '$.capture_incomplete'), "
        "json_extract(body, '$.kind'), json_extract(body, '$.round') FROM entries "
        "WHERE conversation_id = ? AND json_extract(body, '$.kind') IN ('answer', 'host', 'task', 'forward')"
    )
    args: tuple[str | int, ...] = (conversation,)
    if position is not None:
        sql += " AND position = ?"
        args += (position,)
    for pos, body, partial, kind, number in connection.execute(sql + " ORDER BY position", args):
        yield Source(
            entry_id(conversation, pos), body or "", bool(partial), kind, "committed", number
        )
