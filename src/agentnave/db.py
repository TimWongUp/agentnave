"""The conversation database (ADR-0026): one SQLite file, written in small transactions.

Writers hold the conversation's OS lock (store.Record); this module only maps a Conversation
to rows and back. sqlite3 errors surface as OSError, like the file writes they replaced.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Generator, Iterable, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Literal, NamedTuple

from pydantic import TypeAdapter, ValidationError
from pydantic_core import to_json

from agentnave.locks import locked_conversations, remove_seats
from agentnave.store import (
    Conversation,
    EntryRecord,
    InterruptedTask,
    RoundRecord,
    TaskRecord,
    interrupted_reason,
    now,
)
from agentnave.transport.artifacts import IsolationFacts
from agentnave.transport.history import Source, public_sources
from agentnave.transport.index_store import prepare_indexes, read_index, save_indexes
from agentnave.transport.round_bodies import published_positions, restore_round_bodies, stored_round
from agentnave.transport.sections import MessageIndex

SCHEMA_VERSION = 6
# Where the migrations before the owner_account column end; the last step adds it.
_V4 = 4
NAME = "agentnave.db"
# Stay well below SQLite's variable limit (999 on older builds) for IN (...) clauses.
_SQL_CHUNK = 500

type ClaimStatus = Literal["claimed", "withdrawn", "yours"]

# Shared with the tray app's tests, which build the same database.
_SCHEMA = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
_LINKS_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS workspace_links ("
    "source_workspace TEXT NOT NULL, "
    "target_boss TEXT NOT NULL, "
    "target_workspace TEXT, "
    "target_host TEXT, "
    "claimed_at TEXT NOT NULL, "
    "PRIMARY KEY (source_workspace, target_boss))",
    "CREATE INDEX IF NOT EXISTS workspace_links_target_boss ON workspace_links (target_boss)",
    "CREATE INDEX IF NOT EXISTS workspace_links_target_workspace ON workspace_links (target_workspace)",
)

_HEADER = (
    "kind",
    "title",
    "created",
    "host",
    "host_source",
    "manager_session",
    "cwd",
    "review",
    "isolated",
    "seats",
    "sessions",
)


def _header(state: Conversation) -> tuple[object, ...]:
    return (
        state.kind,
        state.title,
        state.created,
        state.host,
        state.host_source,
        state.manager_session,
        state.cwd,
        int(state.review),
        int(state.isolated),
        json.dumps([seat.model_dump() for seat in state.seats], ensure_ascii=False),
        json.dumps(
            {key: value.model_dump() for key, value in state.sessions.items()},
            ensure_ascii=False,
        ),
    )


def _same_header(old: Conversation, new: Conversation) -> bool:
    return old.model_dump(exclude={"entries", "rounds", "tasks"}) == new.model_dump(
        exclude={"entries", "rounds", "tasks"}
    )


class Database:
    """One connection per server process; the file is created by the first write."""

    def __init__(self, root: Path) -> None:
        self.path = root / NAME
        self._connection: sqlite3.Connection | None = None

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def _connect(self, *, create: bool) -> sqlite3.Connection | None:
        if self._connection is not None:
            return self._connection
        if not create and not self.path.is_file():
            return None
        try:
            self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            connection = sqlite3.connect(self.path, isolation_level=None, timeout=5)
            try:
                self.path.chmod(0o600)
                connection.execute("PRAGMA journal_mode = WAL")
                connection.execute("PRAGMA journal_size_limit = 8388608")
                connection.execute("PRAGMA synchronous = FULL")
                connection.execute("PRAGMA foreign_keys = ON")
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    connection.execute("BEGIN IMMEDIATE")
                    try:
                        # Another server may have created it while this one waited.
                        if connection.execute("PRAGMA user_version").fetchone()[0] == 0:
                            for statement in _SCHEMA.split(";"):
                                if statement.strip():
                                    connection.execute(statement)
                            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                    except BaseException:
                        connection.rollback()
                        raise
                    connection.execute("COMMIT")
                    version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version == 1:
                    _migrate_v1(connection, self.path.parent)
                    version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version == 2:
                    _migrate_v2(connection)
                    version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version == 3:
                    _migrate_v3(connection)
                    version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version == _V4:
                    _migrate_v4(connection)
                    version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version == 5:
                    _migrate_v5(connection)
                    version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version != SCHEMA_VERSION:
                    raise sqlite3.DatabaseError(
                        f"{self.path} has schema version {version}; this AgentNave reads "
                        f"version {SCHEMA_VERSION}"
                    )
            except BaseException:
                connection.close()
                raise
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        self._connection = connection
        return connection

    @contextmanager
    def _write(self) -> Generator[sqlite3.Connection]:
        connection = self._connect(create=True)
        assert connection is not None
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                connection.rollback()
                raise
            connection.execute("COMMIT")
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc

    def _read(self) -> sqlite3.Connection | None:
        return self._connect(create=False)

    # Reads

    def revisions(self) -> dict[str, int]:
        """Every saved conversation id with its revision."""
        connection = self._read()
        if connection is None:
            return {}
        try:
            return dict(connection.execute("SELECT id, rev FROM conversations").fetchall())
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc

    def revision(self, conversation_id: str) -> int | None:
        connection = self._read()
        if connection is None:
            return None
        try:
            row = connection.execute(
                "SELECT rev FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        return None if row is None else int(row[0])

    def conversation_workspace(self, conversation_id: str) -> tuple[bool, str | None]:
        """Return (exists, manager_session) for one conversation id."""
        connection = self._read()
        if connection is None:
            return False, None
        try:
            row = connection.execute(
                "SELECT manager_session FROM conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        if row is None:
            return False, None
        return True, None if row[0] is None else str(row[0])

    def conversations_in_workspaces(self, workspaces: Iterable[str]) -> list[str]:
        """Ids of conversations owned by any of `workspaces`, sorted by id."""
        connection = self._read()
        if connection is None:
            return []
        unique = list(dict.fromkeys(workspaces))
        if not unique:
            return []
        found: list[str] = []
        try:
            for start in range(0, len(unique), _SQL_CHUNK):
                chunk = unique[start : start + _SQL_CHUNK]
                marks = ",".join("?" * len(chunk))
                found.extend(
                    str(row[0])
                    for row in connection.execute(
                        f"SELECT id FROM conversations WHERE manager_session IN ({marks})",
                        chunk,
                    )
                )
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        found.sort()
        return found

    def session_conversations(self, session_id: str) -> set[str]:
        """Ids of every conversation whose saved text may record this native session.

        Tasks match exactly through tasks_session, across every provider; meeting sessions and
        round seats match as substrings of their JSON, in every escaping the writers use, so
        the result is a superset the caller filters against the loaded state.
        """
        connection = self._read()
        if connection is None or not session_id:
            return set()
        needles = sorted(
            {
                session_id,
                json.dumps(session_id)[1:-1],
                json.dumps(session_id, ensure_ascii=False)[1:-1],
                to_json(session_id).decode()[1:-1],
            }
        )
        matches = " OR ".join(["instr({0}, ?) > 0"] * len(needles))
        try:
            found = {
                str(row[0])
                for row in connection.execute(
                    # Loose index scan: one tasks_session seek per saved provider.
                    "WITH RECURSIVE p(provider) AS (SELECT MIN(provider) FROM tasks UNION ALL "
                    "SELECT (SELECT MIN(provider) FROM tasks WHERE provider > p.provider) "
                    "FROM p WHERE p.provider IS NOT NULL) SELECT DISTINCT conversation_id "
                    "FROM tasks WHERE provider IN (SELECT provider FROM p) AND session_id = ?",
                    (session_id,),
                )
            }
            found.update(
                str(row[0])
                for row in connection.execute(
                    "SELECT id FROM conversations WHERE kind = 'show' AND ("
                    + matches.format("sessions")
                    + ")",
                    needles,
                )
            )
            found.update(
                str(row[0])
                for row in connection.execute(
                    "SELECT DISTINCT conversation_id FROM rounds WHERE " + matches.format("body"),
                    needles,
                )
            )
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        return found

    def round_conversation(self, round_id: str) -> str | None:
        """The conversation holding a saved round."""
        connection = self._read()
        if connection is None:
            return None
        try:
            row = connection.execute(
                "SELECT conversation_id FROM rounds WHERE id = ?", (round_id,)
            ).fetchone()
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        return None if row is None else str(row[0])

    def running_task_conversations(self) -> list[str]:
        """Ids of conversations that still have at least one task row in 'running' status."""
        connection = self._read()
        if connection is None:
            return []
        try:
            rows = connection.execute(
                "SELECT DISTINCT conversation_id FROM tasks WHERE status = 'running' "
                "ORDER BY conversation_id"
            ).fetchall()
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        return [str(row[0]) for row in rows]

    def workspace_conversations(self, workspace: str) -> list[str]:
        """Ids of a workspace's conversations, oldest first."""
        connection = self._read()
        if connection is None:
            return []
        try:
            rows = connection.execute(
                "SELECT id FROM conversations WHERE manager_session = ? ORDER BY created, id",
                (workspace,),
            ).fetchall()
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        return [str(row[0]) for row in rows]

    def first_title(self, workspace: str) -> str | None:
        """The title of a workspace's earliest conversation."""
        connection = self._read()
        if connection is None:
            return None
        try:
            row = connection.execute(
                "SELECT title FROM conversations WHERE manager_session = ? "
                "ORDER BY created, id LIMIT 1",
                (workspace,),
            ).fetchone()
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        return None if row is None else str(row[0])

    def summaries(self, workspace: str | None = None) -> list[ConversationMeta]:
        """List metadata of every conversation, or one workspace's, without loading bodies
        into models. A row whose saved JSON does not parse comes back with valid=False."""
        connection = self._read()
        if connection is None:
            return []
        where, join, params = "", "", ()
        if workspace is not None:
            where = " WHERE c.manager_session = ?"
            join = " JOIN conversations c ON c.id = b.conversation_id"
            params = (workspace,)
        try:
            connection.execute("BEGIN")
            try:
                headers = connection.execute(
                    "SELECT c.id, c.kind, c.title, c.created, c.host, c.manager_session, "
                    "json_valid(c.seats) AND json_valid(c.sessions) FROM conversations c" + where,
                    params,
                ).fetchall()
                entries = connection.execute(
                    "SELECT b.conversation_id, json_valid(b.body), CASE WHEN json_valid(b.body) "
                    "THEN json_extract(b.body, '$.time') END FROM entries b" + join + where,
                    params,
                ).fetchall()
                tasks = connection.execute(
                    "SELECT b.conversation_id, json_valid(b.body), CASE WHEN json_valid(b.body) "
                    "THEN json_extract(b.body, '$.time') END, CASE WHEN json_valid(b.body) "
                    "THEN json_extract(b.body, '$.elapsed_ms') END, b.position, b.status, "
                    "b.session_id, CASE WHEN b.status = 'cancelled' AND json_valid(b.body) "
                    f"THEN {_INTERRUPTION} END FROM tasks b" + join + where,
                    params,
                ).fetchall()
                broken_rounds = connection.execute(
                    "SELECT DISTINCT b.conversation_id FROM rounds b"
                    + join
                    + (where + " AND" if where else " WHERE")
                    + " NOT json_valid(b.body)",
                    params,
                ).fetchall()
            finally:
                connection.execute("COMMIT")
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        broken = {str(row[0]) for row in broken_rounds}
        entry_times: dict[str, list[str]] = {}
        for conversation_id, valid, time_ in entries:
            if not valid or not isinstance(time_, str):
                broken.add(conversation_id)
            else:
                entry_times.setdefault(conversation_id, []).append(time_)
        task_spans: dict[str, list[tuple[str, int]]] = {}
        latest: dict[str, tuple[int, InterruptedTask | None]] = {}
        for conversation_id, valid, time_, elapsed, position, status, session_id, cut in tasks:
            if conversation_id not in latest or position > latest[conversation_id][0]:
                latest[conversation_id] = position, _interrupted(status, session_id, cut)
            duration = _elapsed_ms(elapsed)
            if not valid or not isinstance(time_, str) or duration is None:
                broken.add(conversation_id)
            else:
                task_spans.setdefault(conversation_id, []).append((time_, duration))
        return [
            ConversationMeta(
                id=str(id_),
                kind=kind,
                title=str(title),
                created=str(created),
                host=host,
                manager_session=manager_session,
                entry_times=entry_times.get(id_, []),
                task_spans=task_spans.get(id_, []),
                valid=bool(valid) and id_ not in broken,
                interrupted=latest[id_][1] if id_ in latest else None,
            )
            for id_, kind, title, created, host, manager_session, valid in headers
        ]

    def interrupted_isolations(self, isolation_ids: Iterable[str]) -> dict[str, InterruptedTask]:
        """Of these isolated directories, those whose latest task, whatever conversation it
        belongs to, was cut short by its host closing."""
        wanted = set(isolation_ids)
        connection = self._read() if wanted else None
        if connection is None:
            return {}
        cut_short: dict[str, InterruptedTask] = {}
        latest: dict[str, tuple[str, int, str]] = {}
        try:
            for id_, status, session_id, cut, workspace in connection.execute(
                "SELECT b.id, b.status, b.session_id, CASE WHEN json_valid(b.body) "
                f"THEN {_INTERRUPTION} END, c.manager_session FROM tasks b "
                "JOIN conversations c ON c.id = b.conversation_id WHERE b.status = 'cancelled'"
            ):
                item = _interrupted(status, session_id, cut)
                if item is not None and item.isolation_id in wanted:
                    cut_short[id_] = item._replace(workspace=workspace)
            if not cut_short:
                return {}
            for id_, position, used in connection.execute(
                "SELECT id, position, CASE WHEN json_valid(body) "
                "THEN json_extract(body, '$.isolation_id', '$.time') END FROM tasks"
            ):
                isolation_id, time_ = json.loads(used) if used is not None else (None, None)
                if not isinstance(isolation_id, str) or not isinstance(time_, str):
                    continue
                if (order := (time_, position, id_)) > latest.get(isolation_id, ("", -1, "")):
                    latest[isolation_id] = order
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        return {
            isolation_id: cut_short[id_]
            for isolation_id, (_, _, id_) in latest.items()
            if id_ in cut_short
        }

    def public_sources(self, conversation: str, message_id: str | None = None) -> Generator[Source]:
        try:
            if (connection := self._read()) is not None:
                yield from public_sources(connection, conversation, message_id)
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc

    def artifact_context(
        self, conversation: str, message_id: str
    ) -> tuple[str | None, IsolationFacts | None, dict[str, int | float] | None]:
        try:
            connection = self._read()
            if connection is None:
                return None, None, None
            if ":t:" in message_id:
                row = connection.execute(
                    "SELECT json_extract(body, '$.cwd'), json_extract(body, '$.isolation_facts'), "
                    "json_extract(body, '$.usage') "
                    "FROM tasks WHERE conversation_id = ? AND id = ?",
                    (conversation, message_id.split(":", 2)[2]),
                ).fetchone()
            else:
                row = connection.execute(
                    "SELECT cwd, NULL, NULL FROM conversations WHERE id = ?", (conversation,)
                ).fetchone()
            return (
                (
                    row[0],
                    json.loads(row[1]) if row[1] else None,
                    json.loads(row[2]) if row[2] else None,
                )
                if row
                else (None, None, None)
            )
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc

    def forward_head(self, conversation: str, message_id: str) -> tuple[str, dict[str, str]] | None:
        """Projected delivery head for a known public forward candidate, with v5 fallback."""
        try:
            connection = self._read()
            if connection is None:
                return None
            kind, local = message_id.split(":", 2)[1:]
            if kind == "t":
                allowed = connection.execute(
                    "SELECT status = 'succeeded' FROM tasks WHERE conversation_id = ? AND id = ?",
                    (conversation, local),
                ).fetchone()
                if not allowed or not allowed[0]:
                    return None
            row = connection.execute(
                "SELECT content_sha, card_json FROM message_sections WHERE conversation_id = ? AND message_id = ?",
                (conversation, message_id),
            ).fetchone()
            if row is not None:
                return row[0], json.loads(row[1])
            if source := next(self.public_sources(conversation, message_id), None):
                index = self.message_index(*source[:3])
                return index.content_sha, index.card
            return None
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc

    def message_index(self, key: str, body: str, partial: bool = False) -> MessageIndex:
        try:
            return read_index(self._read(), key, body, partial)
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc

    def load(self, conversation_id: str) -> tuple[Conversation, int]:
        """The conversation and its revision; FileNotFoundError once it was deleted."""
        connection = self._read()
        if connection is None:
            raise FileNotFoundError(conversation_id)
        try:
            # One read transaction, so the rows belong to one revision.
            connection.execute("BEGIN")
            try:
                row = connection.execute(
                    f"SELECT {', '.join(_HEADER)}, rev FROM conversations WHERE id = ?",
                    (conversation_id,),
                ).fetchone()
                if row is None:
                    raise FileNotFoundError(conversation_id)
                entries = connection.execute(
                    "SELECT body FROM entries WHERE conversation_id = ? ORDER BY position",
                    (conversation_id,),
                ).fetchall()
                rounds = connection.execute(
                    "SELECT body FROM rounds WHERE conversation_id = ? ORDER BY number",
                    (conversation_id,),
                ).fetchall()
                tasks = connection.execute(
                    "SELECT body FROM tasks WHERE conversation_id = ? ORDER BY position",
                    (conversation_id,),
                ).fetchall()
            finally:
                connection.execute("COMMIT")
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        header = dict(zip(_HEADER, row[:-1], strict=True))
        state = Conversation.model_validate(
            {
                **header,
                "id": conversation_id,
                "review": bool(header["review"]),
                "isolated": bool(header["isolated"]),
                "seats": json.loads(str(header["seats"])),
                "sessions": json.loads(str(header["sessions"])),
                "entries": [json.loads(body) for (body,) in entries],
                "rounds": [json.loads(body) for (body,) in rounds],
                "tasks": [json.loads(body) for (body,) in tasks],
            }
        )
        restore_round_bodies(state)
        return state, int(row[-1])

    def private_conversations(
        self, workspace: str | None, known: dict[str, tuple[Conversation, int]] | None = None
    ) -> list[tuple[Conversation, int, int | None]]:
        """Saved private naming scope, derived from existing task facts: each conversation, its
        revision, and the revision its view had no later than these facts were read.

        A conversation in known whose revision still stands is returned as given, not read again.
        """
        if workspace is None:
            return []  # Unknown bosses do not share a workspace.
        connection = self._read()
        if connection is None:
            return []
        try:
            rows = connection.execute(
                "SELECT c.id, c.rev, v.rev FROM conversations c "
                "LEFT JOIN views v ON v.conversation_id = c.id "
                "WHERE c.kind = 'task' AND c.manager_session IS ?",
                (workspace,),
            ).fetchall()
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        states: list[tuple[Conversation, int, int | None]] = []
        for id_, rev, view_rev in rows:
            held = known.get(id_) if known is not None else None
            if held is not None and held[1] == rev:
                states.append((*held, view_rev))
                continue
            with suppress(OSError, ValueError):
                states.append((*self.load(id_), view_rev))
        return states

    # Workspaces (ADR-0033)

    def resolve(self, boss: str) -> tuple[str, Workspace | None]:
        """The workspace this boss writes now, and the row it was handed away in, if so."""
        connection = self._read()
        if connection is None:
            return boss, None
        try:
            return _resolve(connection, boss)
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc

    def workspace(self, workspace_id: str) -> Workspace | None:
        connection = self._read()
        if connection is None:
            return None
        try:
            return _workspace(connection, "id", workspace_id)
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc

    def waiting(self) -> list[Workspace]:
        """Workspaces marked for handoff, oldest release first."""
        connection = self._read()
        if connection is None:
            return []
        try:
            rows = connection.execute(
                f"SELECT {', '.join(Workspace._fields)} FROM workspaces WHERE pending = 1 "
                "ORDER BY released, id"
            ).fetchall()
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        return [_row(row) for row in rows]

    def register(
        self,
        workspace_id: str,
        boss: str,
        host: str | None,
        file: str | None,
        account: str | None = None,
    ) -> None:
        """Record the boss that created a conversation, its transcript once it is known, and the
        named account it runs as (None: the default account)."""
        with self._write() as connection:
            connection.execute(
                "INSERT INTO workspaces (id, owner, origin, owner_host, owner_file, owner_account) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET owner_host = excluded.owner_host, "
                "owner_file = coalesce(excluded.owner_file, owner_file), "
                "owner_account = excluded.owner_account "
                "WHERE owner = excluded.owner AND (owner_host IS NOT excluded.owner_host OR "
                "coalesce(excluded.owner_file, owner_file) IS NOT owner_file OR "
                "owner_account IS NOT excluded.owner_account)",
                (workspace_id, boss, boss, host, file, account),
            )

    def release(
        self,
        workspace_id: str,
        boss: str,
        host: str | None,
        file: str | None,
        note: str | None,
        released: str,
        title: str | None = None,
        cwd: str | None = None,
        account: str | None = None,
    ) -> None:
        """Mark the boss's own workspace as waiting for another boss."""
        with self._write() as connection:
            cursor = connection.execute(
                "INSERT INTO workspaces (id, owner, origin, owner_host, owner_file, pending, note, "
                "released, title, cwd, owner_account) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET "
                "pending = 1, note = excluded.note, released = excluded.released, "
                "owner_host = excluded.owner_host, owner_account = excluded.owner_account, "
                "owner_file = coalesce(excluded.owner_file, owner_file), "
                "title = coalesce(excluded.title, title), cwd = coalesce(excluded.cwd, cwd) "
                "WHERE owner = excluded.owner",
                (workspace_id, boss, boss, host, file, note, released, title, cwd, account),
            )
            if cursor.rowcount != 1:
                raise ValueError("this workspace was just taken over by another supervisor")
            after = _workspace(connection, "id", workspace_id)
            if after is not None and after.title:
                _bind_target_workspace(connection, boss, workspace_id, host)

    def claim(
        self,
        workspace_id: str,
        boss: str,
        host: str | None,
        file: str | None,
        account: str | None = None,
    ) -> tuple[Workspace, Workspace, ClaimStatus]:
        """Link a waiting workspace (or withdraw one's own); the row before, after, and status."""
        with self._write() as connection:
            before = _workspace(connection, "id", workspace_id)
            if before is None:
                raise ValueError(f"workspace {workspace_id} is not waiting for a new supervisor")
            if before.owner == boss:
                if not before.pending and not _handed_over(before):
                    raise ValueError(
                        f"workspace {workspace_id} is not waiting for a new supervisor"
                    )
                # Only a withdrawal clears the note: asking again keeps what a legacy boss took over.
                connection.execute(
                    "UPDATE workspaces SET note = CASE pending WHEN 1 THEN NULL ELSE note END, "
                    "released = CASE pending WHEN 1 THEN NULL ELSE released END, pending = 0, "
                    "owner_host = ?, owner_file = coalesce(?, owner_file), owner_account = ? "
                    "WHERE id = ?",
                    (host, file, account, workspace_id),
                )
                status: ClaimStatus = "withdrawn" if before.pending else "yours"
            else:
                target_ws = _existing_target_workspace(connection, boss)
                if before.pending:
                    connection.execute(
                        "UPDATE workspaces SET pending = 0 WHERE id = ?",
                        (workspace_id,),
                    )
                    connection.execute(
                        "INSERT INTO workspace_links (source_workspace, target_boss, "
                        "target_workspace, target_host, claimed_at) VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT (source_workspace, target_boss) DO UPDATE SET "
                        "target_workspace = coalesce(excluded.target_workspace, "
                        "workspace_links.target_workspace), "
                        "target_host = coalesce(excluded.target_host, workspace_links.target_host), "
                        "claimed_at = excluded.claimed_at",
                        (workspace_id, boss, target_ws, host, now()),
                    )
                else:
                    existing = connection.execute(
                        "SELECT 1 FROM workspace_links "
                        "WHERE source_workspace = ? AND target_boss = ?",
                        (workspace_id, boss),
                    ).fetchone()
                    if existing is None:
                        raise ValueError(
                            f"workspace {workspace_id} is not waiting for a new supervisor"
                        )
                    connection.execute(
                        "UPDATE workspace_links SET "
                        "target_workspace = coalesce(?, target_workspace), "
                        "target_host = coalesce(?, target_host) "
                        "WHERE source_workspace = ? AND target_boss = ?",
                        (target_ws, host, workspace_id, boss),
                    )
                status = "claimed"
            after = _workspace(connection, "id", workspace_id)
            assert after is not None
            return before, after, status

    def linked_sources(self, workspace_id: str, boss: str | None = None) -> set[str]:
        """Direct source workspaces claimed by this workspace or boss chat (ADR-0099)."""
        connection = self._read()
        if connection is None:
            return set()
        try:
            if boss is None:
                owner = connection.execute(
                    "SELECT owner FROM workspaces WHERE id = ?", (workspace_id,)
                ).fetchone()
                boss = str(owner[0]) if owner is not None else workspace_id
            rows = connection.execute(
                "SELECT source_workspace FROM workspace_links "
                "WHERE target_workspace = ? OR target_boss = ?",
                (workspace_id, boss),
            ).fetchall()
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        return {str(source) for (source,) in rows}

    def claims_from(self, workspace_id: str) -> list[WorkspaceLink]:
        """Links claiming workspace_id as their source, in stored order."""
        connection = self._read()
        if connection is None:
            return []
        try:
            rows = connection.execute(
                f"SELECT {', '.join(WorkspaceLink._fields)} FROM workspace_links "
                "WHERE source_workspace = ?",
                (workspace_id,),
            ).fetchall()
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc
        return [WorkspaceLink(*row) for row in rows]  # pyright: ignore[reportArgumentType]

    # Writes

    def save(self, old: Conversation | None, new: Conversation, view: bytes | None) -> int:
        """Write what changed since old (None: a new conversation); return the new revision."""
        indexes = prepare_indexes(old, new)
        with self._write() as connection:
            if old is None:
                connection.execute(
                    f"INSERT INTO conversations (id, {', '.join(_HEADER)}, rev) "
                    f"VALUES (?, {', '.join('?' * len(_HEADER))}, 1)",
                    (new.id, *_header(new)),
                )
                if new.manager_session is not None:
                    owner = connection.execute(
                        "SELECT owner FROM workspaces WHERE id = ?", (new.manager_session,)
                    ).fetchone()
                    boss = str(owner[0]) if owner is not None else new.manager_session
                    _bind_target_workspace(connection, boss, new.manager_session, new.host)
            else:
                if not _same_header(old, new):
                    connection.execute(
                        f"UPDATE conversations SET {', '.join(f'{c} = ?' for c in _HEADER)} "
                        "WHERE id = ?",
                        (*_header(new), new.id),
                    )
                connection.execute("UPDATE conversations SET rev = rev + 1 WHERE id = ?", (new.id,))
            row = connection.execute(
                "SELECT rev FROM conversations WHERE id = ?", (new.id,)
            ).fetchone()
            if row is None:
                raise FileNotFoundError(new.id)  # deleted while held: never rebuilt
            _save_entries(connection, new.id, old.entries if old else [], new.entries)
            _save_rounds(connection, new.id, old.rounds if old else [], new.rounds, new.entries)
            _save_tasks(connection, new.id, old.tasks if old else [], new.tasks)
            save_indexes(connection, new.id, indexes)
            if view is not None:
                _save_view(connection, new.id, view)
            return int(row[0])

    def save_view(self, conversation_id: str, view: bytes) -> None:
        """Replace the derived view when it differs; the conversation must still exist."""
        with self._write() as connection:
            _save_view(connection, conversation_id, view)

    def save_views(self, views: Sequence[tuple[str, int, int | None, bytes]]) -> set[str]:
        """Replace several views in one transaction: (conversation, its revision, the revision of
        the view being replaced, new view). Returns the conversations still at both revisions; one
        saved, deleted or given another view meanwhile keeps what it has."""
        current: set[str] = set()
        with self._write() as connection:
            for conversation_id, rev, view_rev, view in views:
                row = connection.execute(
                    "SELECT c.rev, v.rev FROM conversations c "
                    "LEFT JOIN views v ON v.conversation_id = c.id WHERE c.id = ?",
                    (conversation_id,),
                ).fetchone()
                if row == (rev, view_rev):
                    _save_view(connection, conversation_id, view)
                    current.add(conversation_id)
        return current


class Workspace(NamedTuple):
    """One workspaces row: who writes the workspace now, and the handoff around it."""

    id: str
    owner: str
    owner_host: str | None
    owner_file: str | None
    pending: bool
    note: str | None
    released: str | None
    previous_host: str | None
    previous_file: str | None
    title: str | None
    cwd: str | None
    origin: str | None
    # The named account the owner boss runs as; None is the default account (ADR-0108).
    owner_account: str | None


class ConversationMeta(NamedTuple):
    """What list shows of a conversation, read without loading it (Database.summaries)."""

    id: str
    kind: Literal["show", "task"]
    title: str
    created: str
    host: str | None
    manager_session: str | None
    entry_times: list[str]
    task_spans: list[tuple[str, int]]  # (start time, elapsed ms) per task
    valid: bool
    # Set when its latest task was cut short by its host closing.
    interrupted: InterruptedTask | None = None


class WorkspaceLink(NamedTuple):
    """One handoff link from a source workspace to a claiming boss chat (ADR-0099)."""

    source_workspace: str
    target_boss: str
    target_workspace: str | None
    target_host: str | None
    claimed_at: str


def remove_conversations(connection: sqlite3.Connection, ids: list[str]) -> None:
    """Delete rows and their cascades under the caller's transaction and OS locks."""
    connection.executemany("DELETE FROM conversations WHERE id = ?", [(id_,) for id_ in ids])


def prune_workspace_links(connection: sqlite3.Connection) -> None:
    """Drop handoff links only once both workspaces are completely gone."""
    connection.execute(
        "DELETE FROM workspace_links WHERE target_workspace IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM conversations WHERE manager_session = workspace_links.source_workspace) "
        "AND NOT EXISTS (SELECT 1 FROM workspaces WHERE id = workspace_links.source_workspace AND title IS NOT NULL) "
        "AND NOT EXISTS (SELECT 1 FROM conversations WHERE manager_session = workspace_links.target_workspace) "
        "AND NOT EXISTS (SELECT 1 FROM workspaces WHERE id = workspace_links.target_workspace AND title IS NOT NULL)"
    )


def _legacy_ids(connection: sqlite3.Connection) -> list[str]:
    return [
        row[0]
        for row in connection.execute(
            "SELECT id FROM conversations WHERE manager_session IS NULL "
            "OR substr(manager_session, 1, 2) != 's-' ORDER BY id"
        )
    ]


def _migrate_v1(connection: sqlite3.Connection, root: Path) -> None:
    """Upgrade atomically after locking old conversations; busy history stays v1."""
    ids = _legacy_ids(connection)
    try:
        with locked_conversations(root, ids):
            connection.execute("BEGIN IMMEDIATE")
            try:
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version >= _V4:
                    return  # Another new server finished while this one acquired the locks.
                if version != 1 or _legacy_ids(connection) != ids:
                    raise OSError("History changed during migration; reconnect the host to retry")
                for statement in _SCHEMA.split(";"):
                    if statement.strip():
                        connection.execute(statement)
                columns = {row[1] for row in connection.execute("PRAGMA table_info(workspaces)")}
                for column in ("title", "cwd", "origin"):
                    if column not in columns:
                        connection.execute(f"ALTER TABLE workspaces ADD COLUMN {column} TEXT")
                remove_conversations(connection, ids)
                connection.execute(f"PRAGMA user_version = {_V4}")
                connection.commit()
                remove_seats(root, ids)
            finally:
                if connection.in_transaction:
                    connection.rollback()
    except ValueError as exc:
        raise OSError(
            "History migration is blocked by an in-use or unsafe old conversation; "
            "disconnect old hosts and reconnect to retry"
        ) from exc


def _migrate_v2(connection: sqlite3.Connection) -> None:
    """Add workspace origin and handoff links, advancing the version in one transaction."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version == 2:
            connection.execute("ALTER TABLE workspaces ADD COLUMN origin TEXT")
            for statement in _LINKS_SCHEMA:
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {_V4}")
        connection.commit()
    finally:
        if connection.in_transaction:
            connection.rollback()


def _migrate_v3(connection: sqlite3.Connection) -> None:
    """Add workspace_links and advance the version in one transaction."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version == 3:
            for statement in _LINKS_SCHEMA:
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {_V4}")
        connection.commit()
    finally:
        if connection.in_transaction:
            connection.rollback()


def _migrate_v4(connection: sqlite3.Connection) -> None:
    """Add the workspace's owner account (ADR-0108) and advance the version in one transaction."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version == _V4:
            # A database made by the v1 step already has it from the current schema.
            columns = {row[1] for row in connection.execute("PRAGMA table_info(workspaces)")}
            if "owner_account" not in columns:
                connection.execute("ALTER TABLE workspaces ADD COLUMN owner_account TEXT")
            connection.execute("PRAGMA user_version = 5")
        connection.commit()
    finally:
        if connection.in_transaction:
            connection.rollback()


def _migrate_v5(connection: sqlite3.Connection) -> None:
    """Create the derived index without touching historical bodies."""
    statement = next(
        sql
        for sql in _SCHEMA.split(";")
        if sql.lstrip().startswith("CREATE TABLE IF NOT EXISTS message_sections ")
    )
    connection.execute("BEGIN IMMEDIATE")
    try:
        if connection.execute("PRAGMA user_version").fetchone()[0] == 5:
            connection.execute(statement)
            connection.execute("PRAGMA user_version = 6")
        connection.commit()
    finally:
        if connection.in_transaction:
            connection.rollback()


def _existing_target_workspace(connection: sqlite3.Connection, boss: str) -> str | None:
    current, away = _resolve(connection, boss)
    if away is not None:
        return None
    own = _workspace(connection, "id", current)
    has_conv = (
        connection.execute(
            "SELECT 1 FROM conversations WHERE manager_session = ? LIMIT 1", (current,)
        ).fetchone()
        is not None
    )
    return current if has_conv or (own is not None and bool(own.title)) else None


def _bind_target_workspace(
    connection: sqlite3.Connection, boss: str, workspace_id: str, host: str | None
) -> None:
    connection.execute(
        "UPDATE workspace_links SET target_workspace = ?, "
        "target_host = coalesce(?, target_host) "
        "WHERE target_boss = ? AND target_workspace IS NULL",
        (workspace_id, host, boss),
    )


def _row(row: tuple[object, ...]) -> Workspace:
    item = Workspace(*row)  # pyright: ignore[reportArgumentType]
    return item._replace(pending=bool(item.pending))


def _workspace(connection: sqlite3.Connection, column: str, value: str) -> Workspace | None:
    row = connection.execute(
        f"SELECT {', '.join(Workspace._fields)} FROM workspaces WHERE {column} = ?", (value,)
    ).fetchone()
    return None if row is None else _row(row)


def _handed_over(row: Workspace) -> bool:
    """Whether the App shows this workspace's handoff: the same rule as the tray's."""
    origin = row.origin if row.origin is not None else row.id
    return bool(row.pending) or row.owner != origin or row.previous_host is not None


def _resolve(connection: sqlite3.Connection, boss: str) -> tuple[str, Workspace | None]:
    owned = _workspace(connection, "owner", boss)
    if owned is not None:
        return owned.id, None
    former = connection.execute(
        "SELECT workspace FROM former_bosses WHERE boss = ?", (boss,)
    ).fetchone()
    if former is not None and (passed := _workspace(connection, "id", former[0])) is not None:
        return boss, passed
    own = _workspace(connection, "id", boss)
    return boss, own  # own is set only when this boss's workspace went to another boss


def _save_entries(
    connection: sqlite3.Connection,
    conversation_id: str,
    old: list[EntryRecord],
    new: list[EntryRecord],
) -> None:
    start = len(old)
    if new[:start] != old:
        # Entries only grow; anything else is rewritten whole rather than trusted.
        connection.execute("DELETE FROM entries WHERE conversation_id = ?", (conversation_id,))
        start = 0
    connection.executemany(
        "INSERT INTO entries (conversation_id, position, body) VALUES (?, ?, ?)",
        [
            (conversation_id, position, entry.model_dump_json())
            for position, entry in enumerate(new[start:], start)
        ],
    )


def _save_rounds(
    connection: sqlite3.Connection,
    conversation_id: str,
    old: list[RoundRecord],
    new: list[RoundRecord],
    entries: list[EntryRecord],
) -> None:
    published = published_positions(entries)
    before = {round_.id: round_ for round_ in old}
    for round_ in new:
        if before.get(round_.id) != round_:
            connection.execute(
                "INSERT INTO rounds (id, conversation_id, number, body) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET body = excluded.body",
                (round_.id, conversation_id, round_.number, stored_round(round_, published)),
            )
    gone = set(before) - {round_.id for round_ in new}
    connection.executemany("DELETE FROM rounds WHERE id = ?", [(item,) for item in gone])


# A cancelled task's error and isolated directory, as one JSON array.
_INTERRUPTION = (
    "json_extract(b.body, '$.error', '$.isolation_id', '$.isolation_path', '$.isolation_branch')"
)


def _interrupted(status: str, session_id: str | None, cut: str | None) -> InterruptedTask | None:
    if cut is None:
        return None
    error, isolation_id, path, branch = json.loads(cut)
    if not isinstance(error, str) or interrupted_reason(status, error) is None:
        return None
    # Saved text of any shape: a damaged field gives no clue rather than failing the list.
    clues = [item if isinstance(item, str) else None for item in (isolation_id, path, branch)]
    return InterruptedTask(session_id, *clues)


_INT_ADAPTER = TypeAdapter(int)


def _elapsed_ms(value: object) -> int | None:
    if value is None:
        return 0
    try:
        return _INT_ADAPTER.validate_python(value)
    except ValidationError:
        return None


def _save_tasks(
    connection: sqlite3.Connection,
    conversation_id: str,
    old: list[TaskRecord],
    new: list[TaskRecord],
) -> None:
    before = {task.id: task for task in old}
    for position, task in enumerate(new):
        if before.get(task.id) != task:
            connection.execute(
                "INSERT INTO tasks (id, conversation_id, position, provider, session_id, "
                "status, body) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
                "session_id = excluded.session_id, status = excluded.status, "
                "body = excluded.body",
                (
                    task.id,
                    conversation_id,
                    position,
                    task.provider,
                    task.session_id,
                    task.status,
                    task.model_dump_json(),
                ),
            )
    gone = set(before) - {task.id for task in new}
    connection.executemany("DELETE FROM tasks WHERE id = ?", [(item,) for item in gone])


def _save_view(connection: sqlite3.Connection, conversation_id: str, view: bytes) -> None:
    body = view.decode()
    written = time.time_ns() // 1_000_000
    connection.execute(
        "INSERT INTO views (conversation_id, rev, written_ms, body) VALUES (?, 1, ?, ?) "
        "ON CONFLICT (conversation_id) DO UPDATE SET rev = rev + 1, "
        "written_ms = excluded.written_ms, body = excluded.body WHERE body != excluded.body",
        (conversation_id, written, body),
    )
