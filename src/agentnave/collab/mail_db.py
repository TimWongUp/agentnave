"""Dedicated SQLite store (mail.db) for worker mailbox messages (ADR-0143)."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

from agentnave.native_prompts import mask_secrets

MAIL_DB_NAME = "mail.db"
MAIL_SCHEMA_VERSION = 1

type MailKind = Literal["ask", "milestone", "note"]
type MailStatus = Literal["pending", "replied", "closed", "recorded"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS mail_messages (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    invocation_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    content_source TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    reply_text TEXT,
    replied_by TEXT,
    notified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mail_messages_ws_kind_status
    ON mail_messages (workspace_id, kind, status);
CREATE INDEX IF NOT EXISTS idx_mail_messages_conversation
    ON mail_messages (conversation_id);
CREATE INDEX IF NOT EXISTS idx_mail_messages_invocation
    ON mail_messages (invocation_id, kind);

-- Legacy v1 compatibility placeholder: keep the empty table/indexes so older
-- releases (which skip migration when user_version == 1) can still open,
-- handoff, and clean up a mail.db created by newer versions without error.
CREATE TABLE IF NOT EXISTS workspace_facts (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    fact_key TEXT NOT NULL,
    value TEXT NOT NULL,
    evidence_ref TEXT NOT NULL,
    status TEXT NOT NULL,
    proposed_by TEXT NOT NULL,
    confirmed_by TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_workspace_facts_ws_key_status
    ON workspace_facts (workspace_id, fact_key, status);
CREATE INDEX IF NOT EXISTS idx_workspace_facts_ws_status
    ON workspace_facts (workspace_id, status);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _mask_payload(value: object) -> object:
    if isinstance(value, str):
        return mask_secrets(value)
    if isinstance(value, list):
        return [_mask_payload(item) for item in cast(list[object], value)]
    if isinstance(value, dict):
        return {str(k): _mask_payload(v) for k, v in cast(dict[object, object], value).items()}
    return value


@dataclass(frozen=True, slots=True)
class MailRecord:
    id: str
    workspace_id: str
    conversation_id: str
    invocation_id: str
    kind: MailKind
    status: MailStatus
    content_source: str
    payload: dict[str, object]
    reply_text: str | None
    replied_by: str | None
    notified: bool
    created_at: str
    updated_at: str

    def to_dict(self) -> dict[str, object]:
        data: dict[str, object] = {
            "id": self.id,
            "workspace_id": self.workspace_id,
            "conversation_id": self.conversation_id,
            "invocation_id": self.invocation_id,
            "kind": self.kind,
            "status": self.status,
            "content_source": self.content_source,
            "payload": self.payload,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if self.reply_text is not None:
            data["reply_text"] = self.reply_text
        if self.replied_by is not None:
            data["replied_by"] = self.replied_by
        return data


def _row_to_mail(row: tuple[object, ...]) -> MailRecord:
    return MailRecord(
        id=str(row[0]),
        workspace_id=str(row[1]),
        conversation_id=str(row[2]),
        invocation_id=str(row[3]),
        kind=cast(MailKind, row[4]),
        status=cast(MailStatus, row[5]),
        content_source=str(row[6]),
        payload=cast(dict[str, object], json.loads(str(row[7]))),
        reply_text=str(row[8]) if row[8] is not None else None,
        replied_by=str(row[9]) if row[9] is not None else None,
        notified=bool(row[10]),
        created_at=str(row[11]),
        updated_at=str(row[12]),
    )


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (name,),
        ).fetchone()
        is not None
    )


class MailDB:
    """Short-transaction WAL SQLite store separate from agentnave.db."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = root / MAIL_DB_NAME
        self._initialized = False
        self._write_lock = threading.Lock()

    def exists(self) -> bool:
        return self.path.is_file()

    def _connect(self, *, create: bool) -> sqlite3.Connection | None:
        if not create and not self.path.is_file():
            return None
        if create:
            self.root.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=2.0, isolation_level=None)
        conn.execute("PRAGMA busy_timeout = 1500")
        if create:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            if not self._initialized:
                self._migrate(conn)
                self._initialized = True
        return conn

    def _migrate(self, conn: sqlite3.Connection) -> None:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version == MAIL_SCHEMA_VERSION:
            return
        if version > MAIL_SCHEMA_VERSION:
            raise RuntimeError(
                f"mail.db schema version {version} is newer than supported {MAIL_SCHEMA_VERSION}"
            )
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executescript(_SCHEMA)
            conn.execute(f"PRAGMA user_version = {MAIL_SCHEMA_VERSION}")
            conn.commit()
        finally:
            if conn.in_transaction:
                conn.rollback()

    @contextmanager
    def _write_tx(self) -> Generator[sqlite3.Connection]:
        with self._write_lock:
            conn = self._connect(create=True)
            assert conn is not None
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

    @contextmanager
    def _read_conn(self) -> Generator[sqlite3.Connection | None]:
        conn = self._connect(create=False)
        try:
            yield conn
        finally:
            if conn is not None:
                conn.close()

    def insert_mail(
        self,
        *,
        workspace_id: str,
        conversation_id: str,
        invocation_id: str,
        kind: MailKind,
        payload: dict[str, object],
        status: MailStatus = "recorded",
        content_source: str = "peer_data",
        cancel_check: Callable[[], bool] | None = None,
        record_id: str | None = None,
    ) -> MailRecord:
        record_id = record_id or uuid.uuid4().hex
        now = _now()
        masked = cast(dict[str, object], _mask_payload(payload))
        encoded = json.dumps(masked, ensure_ascii=False, separators=(",", ":"))
        with self._write_tx() as conn:
            if cancel_check is not None and cancel_check():
                raise RuntimeError("mail insert cancelled")
            conn.execute(
                "INSERT INTO mail_messages "
                "(id, workspace_id, conversation_id, invocation_id, kind, status, content_source, "
                "payload_json, reply_text, replied_by, notified, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, 0, ?, ?)",
                (
                    record_id,
                    workspace_id,
                    conversation_id,
                    invocation_id,
                    kind,
                    status,
                    content_source,
                    encoded,
                    now,
                    now,
                ),
            )
        return MailRecord(
            id=record_id,
            workspace_id=workspace_id,
            conversation_id=conversation_id,
            invocation_id=invocation_id,
            kind=kind,
            status=status,
            content_source=content_source,
            payload=masked,
            reply_text=None,
            replied_by=None,
            notified=False,
            created_at=now,
            updated_at=now,
        )

    def get_mail(self, mail_id: str) -> MailRecord | None:
        with self._read_conn() as conn:
            if conn is None:
                return None
            row = conn.execute(
                "SELECT id, workspace_id, conversation_id, invocation_id, kind, status, "
                "content_source, payload_json, reply_text, replied_by, notified, created_at, updated_at "
                "FROM mail_messages WHERE id = ?",
                (mail_id,),
            ).fetchone()
            return _row_to_mail(row) if row is not None else None

    def reply_ask(self, ask_id: str, reply_text: str, replied_by: str) -> MailRecord:
        masked_reply = mask_secrets(reply_text)
        now = _now()
        with self._write_tx() as conn:
            row = conn.execute(
                "SELECT id, workspace_id, conversation_id, invocation_id, kind, status, "
                "content_source, payload_json, reply_text, replied_by, notified, created_at, updated_at "
                "FROM mail_messages WHERE id = ?",
                (ask_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown ask_id {ask_id}")
            record = _row_to_mail(row)
            if record.kind != "ask":
                raise ValueError(f"Message {ask_id} is not a worker ask")
            if record.status != "pending":
                raise ValueError(f"Ask {ask_id} is already {record.status}")
            conn.execute(
                "UPDATE mail_messages SET status = 'replied', reply_text = ?, replied_by = ?, "
                "notified = 1, updated_at = ? WHERE id = ?",
                (masked_reply, replied_by, now, ask_id),
            )
            return MailRecord(
                id=record.id,
                workspace_id=record.workspace_id,
                conversation_id=record.conversation_id,
                invocation_id=record.invocation_id,
                kind=record.kind,
                status="replied",
                content_source=record.content_source,
                payload=record.payload,
                reply_text=masked_reply,
                replied_by=replied_by,
                notified=True,
                created_at=record.created_at,
                updated_at=now,
            )

    def close_ask(self, ask_id: str) -> None:
        if not self.exists():
            return
        now = _now()
        with self._write_tx() as conn:
            conn.execute(
                "UPDATE mail_messages SET status = 'closed', updated_at = ? "
                "WHERE id = ? AND kind = 'ask' AND status = 'pending'",
                (now, ask_id),
            )

    def close_pending_asks(self, invocation_id: str) -> int:
        now = _now()
        with self._write_lock:
            if not self.exists():
                return 0
            conn = self._connect(create=True)
            assert conn is not None
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    "UPDATE mail_messages SET status = 'closed', updated_at = ? "
                    "WHERE invocation_id = ? AND kind = 'ask' AND status = 'pending'",
                    (now, invocation_id),
                )
                conn.commit()
                return cur.rowcount
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

    def pending_asks(self, invocation_id: str) -> list[MailRecord]:
        with self._read_conn() as conn:
            if conn is None:
                return []
            rows = conn.execute(
                "SELECT id, workspace_id, conversation_id, invocation_id, kind, status, "
                "content_source, payload_json, reply_text, replied_by, notified, created_at, updated_at "
                "FROM mail_messages WHERE invocation_id = ? AND kind = 'ask' AND status = 'pending' "
                "ORDER BY created_at ASC",
                (invocation_id,),
            ).fetchall()
            return [_row_to_mail(row) for row in rows]

    def mark_asks_notified(self, ask_ids: Iterable[str]) -> None:
        ids = [item for item in ask_ids if item]
        if not ids or not self.exists():
            return
        placeholders = ",".join("?" for _ in ids)
        with self._write_tx() as conn:
            conn.execute(
                f"UPDATE mail_messages SET notified = 1 WHERE id IN ({placeholders})",
                tuple(ids),
            )

    def latest_milestone(self, invocation_id: str) -> MailRecord | None:
        with self._read_conn() as conn:
            if conn is None:
                return None
            row = conn.execute(
                "SELECT id, workspace_id, conversation_id, invocation_id, kind, status, "
                "content_source, payload_json, reply_text, replied_by, notified, created_at, updated_at "
                "FROM mail_messages WHERE invocation_id = ? AND kind = 'milestone' "
                "ORDER BY created_at DESC LIMIT 1",
                (invocation_id,),
            ).fetchone()
            return _row_to_mail(row) if row is not None else None

    def delete_conversations(self, conversation_ids: Iterable[str]) -> int:
        ids = [item for item in conversation_ids if item]
        if not ids or not self.exists():
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self._write_tx() as conn:
            cur = conn.execute(
                f"DELETE FROM mail_messages WHERE conversation_id IN ({placeholders})",
                tuple(ids),
            )
            return cur.rowcount

    def delete_workspaces(
        self, workspace_ids: Iterable[str], *, older_than: datetime | None = None
    ) -> int:
        ids = [item for item in workspace_ids if item]
        if not ids or not self.exists():
            return 0
        with self._write_tx() as conn:
            # Older mail.db files may still contain the legacy workspace_facts table.
            # Never drop it destructively; clean rows only when the table is present.
            has_legacy_facts = _has_table(conn, "workspace_facts")
            target_ids = ids
            if older_than is not None:
                cutoff_ts = older_than.timestamp()
                placeholders = ",".join("?" for _ in ids)
                if has_legacy_facts:
                    rows = conn.execute(
                        "SELECT workspace_id, updated_at FROM ("
                        f"  SELECT workspace_id, updated_at FROM mail_messages WHERE workspace_id IN ({placeholders}) "
                        "  UNION ALL "
                        f"  SELECT workspace_id, updated_at FROM workspace_facts WHERE workspace_id IN ({placeholders})"
                        ")",
                        tuple(ids) + tuple(ids),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"SELECT workspace_id, updated_at FROM mail_messages WHERE workspace_id IN ({placeholders})",
                        tuple(ids),
                    ).fetchall()
                protected: set[str] = set()
                for ws_id, raw_ts in rows:
                    ws = str(ws_id)
                    if ws in protected:
                        continue
                    try:
                        parsed = datetime.fromisoformat(str(raw_ts))
                        if parsed.tzinfo is None:
                            parsed = parsed.replace(tzinfo=UTC)
                        if parsed.timestamp() >= cutoff_ts:
                            protected.add(ws)
                    except ValueError:
                        protected.add(ws)
                target_ids = [ws for ws in ids if ws not in protected]
                if not target_ids:
                    return 0
            placeholders = ",".join("?" for _ in target_ids)
            cur1 = conn.execute(
                f"DELETE FROM mail_messages WHERE workspace_id IN ({placeholders})",
                tuple(target_ids),
            )
            deleted = cur1.rowcount
            if has_legacy_facts:
                cur2 = conn.execute(
                    f"DELETE FROM workspace_facts WHERE workspace_id IN ({placeholders})",
                    tuple(target_ids),
                )
                deleted += cur2.rowcount
            return deleted
