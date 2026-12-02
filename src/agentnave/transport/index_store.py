"""Frozen, body-free SQLite indexes for committed messages."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from typing import TYPE_CHECKING

from agentnave.transport.sections import MessageIndex, fingerprint, index_message

if TYPE_CHECKING:
    from agentnave.store import Conversation


def task_id(conversation_id: str, local: str) -> str:
    return f"{conversation_id}:t:{local}"


def entry_id(conversation_id: str, position: int) -> str:
    return f"{conversation_id}:e:{position}"


def public_bodies(state: Conversation) -> Iterator[tuple[str, str, bool]]:
    for task in state.tasks:
        if task.status != "running":
            yield task_id(state.id, task.id), task.output, task.capture_incomplete
    for position, entry in enumerate(state.entries):
        if entry.kind in ("answer", "host", "task", "forward"):
            yield entry_id(state.id, position), entry.text or "", entry.capture_incomplete


def _updates(old: Conversation | None, new: Conversation):
    before = (
        {} if old is None else {key: (body, partial) for key, body, partial in public_bodies(old)}
    )
    for key, body, partial in public_bodies(new):
        if before.pop(key, None) != (body, partial):
            yield key, index_message(body, partial)
    for key in before:
        yield key, None


def prepare_indexes(
    old: Conversation | None, new: Conversation
) -> list[tuple[str, MessageIndex | None]]:
    return list(_updates(old, new))


def save_indexes(
    connection: sqlite3.Connection,
    conversation_id: str,
    updates: list[tuple[str, MessageIndex | None]],
) -> None:
    for key, index in updates:
        if index is None:
            connection.execute(
                "DELETE FROM message_sections WHERE conversation_id = ? AND message_id = ?",
                (conversation_id, key),
            )
            continue
        connection.execute(
            "INSERT INTO message_sections VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (conversation_id, message_id) DO UPDATE SET "
            "content_sha = excluded.content_sha, head_source = excluded.head_source, "
            "card_json = excluded.card_json, sections_json = excluded.sections_json, "
            "total_chars = excluded.total_chars, total_lines = excluded.total_lines, "
            "capture_incomplete = excluded.capture_incomplete",
            (
                conversation_id,
                key,
                index.content_sha,
                index.head_source,
                json.dumps(index.card, ensure_ascii=False),
                json.dumps(index.sections, ensure_ascii=False),
                index.total_chars,
                index.total_lines,
                int(index.capture_incomplete),
            ),
        )


def read_index(
    connection: sqlite3.Connection | None,
    key: str,
    body: str,
    partial: bool = False,
) -> MessageIndex:
    row = (
        None
        if connection is None
        else connection.execute(
            "SELECT content_sha, head_source, card_json, sections_json, total_chars, total_lines, "
            "capture_incomplete FROM message_sections WHERE conversation_id = ? AND message_id = ?",
            (key.split(":", 1)[0], key),
        ).fetchone()
    )
    if row is None or row[0] != fingerprint(body) or bool(row[6]) != partial:
        return index_message(body, partial)
    return MessageIndex(
        row[0], row[1], json.loads(row[2]), json.loads(row[3]), row[4], row[5], partial
    )
