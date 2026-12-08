"""Dedicated SQLite store (mail.db) for worker mailbox messages and workspace facts (ADR-0143)."""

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
type FactStatus = Literal["proposed", "confirmed", "superseded", "invalidated", "rejected"]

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


@dataclass(frozen=True, slots=True)
class FactRecord:
    id: str
    workspace_id: str
    fact_key: str
    value: str
    evidence_ref: str
    status: FactStatus
    proposed_by: str
    confirmed_by: str | None
    notes: str | None
    created_at: str
    updated_at: str

    def to_dict(self) -> dict[str, object]:
        data: dict[str, object] = {
            "id": self.id,
            "workspace_id": self.workspace_id,
            "fact_key": self.fact_key,
            "value": self.value,
            "evidence_ref": self.evidence_ref,
            "status": self.status,
            "proposed_by": self.proposed_by,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if self.confirmed_by is not None:
            data["confirmed_by"] = self.confirmed_by
        if self.notes is not None:
            data["notes"] = self.notes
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


def _row_to_fact(row: tuple[object, ...]) -> FactRecord:
    return FactRecord(
        id=str(row[0]),
        workspace_id=str(row[1]),
        fact_key=str(row[2]),
        value=str(row[3]),
        evidence_ref=str(row[4]),
        status=cast(FactStatus, row[5]),
        proposed_by=str(row[6]),
        confirmed_by=str(row[7]) if row[7] is not None else None,
        notes=str(row[8]) if row[8] is not None else None,
        created_at=str(row[9]),
        updated_at=str(row[10]),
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

    def list_notes(
        self, *, workspace_id: str, invocation_id: str | None = None
    ) -> list[MailRecord]:
        with self._read_conn() as conn:
            if conn is None:
                return []
            if invocation_id is not None:
                rows = conn.execute(
                    "SELECT id, workspace_id, conversation_id, invocation_id, kind, status, "
                    "content_source, payload_json, reply_text, replied_by, notified, created_at, updated_at "
                    "FROM mail_messages WHERE workspace_id = ? AND invocation_id = ? AND kind = 'note' "
                    "ORDER BY created_at ASC",
                    (workspace_id, invocation_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, workspace_id, conversation_id, invocation_id, kind, status, "
                    "content_source, payload_json, reply_text, replied_by, notified, created_at, updated_at "
                    "FROM mail_messages WHERE workspace_id = ? AND kind = 'note' "
                    "ORDER BY created_at ASC",
                    (workspace_id,),
                ).fetchall()
            return [_row_to_mail(row) for row in rows]

    def insert_fact(
        self,
        *,
        workspace_id: str,
        fact_key: str,
        value: str,
        evidence_ref: str,
        proposed_by: str,
        notes: str | None = None,
    ) -> FactRecord:
        fact_id = uuid.uuid4().hex
        now = _now()
        masked_val = mask_secrets(value)
        masked_notes = mask_secrets(notes) if notes is not None else None
        with self._write_tx() as conn:
            conn.execute(
                "INSERT INTO workspace_facts "
                "(id, workspace_id, fact_key, value, evidence_ref, status, proposed_by, "
                "confirmed_by, notes, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'proposed', ?, NULL, ?, ?, ?)",
                (
                    fact_id,
                    workspace_id,
                    fact_key,
                    masked_val,
                    evidence_ref,
                    proposed_by,
                    masked_notes,
                    now,
                    now,
                ),
            )
        return FactRecord(
            id=fact_id,
            workspace_id=workspace_id,
            fact_key=fact_key,
            value=masked_val,
            evidence_ref=evidence_ref,
            status="proposed",
            proposed_by=proposed_by,
            confirmed_by=None,
            notes=masked_notes,
            created_at=now,
            updated_at=now,
        )

    def get_fact(self, fact_id: str) -> FactRecord | None:
        with self._read_conn() as conn:
            if conn is None:
                return None
            row = conn.execute(
                "SELECT id, workspace_id, fact_key, value, evidence_ref, status, proposed_by, "
                "confirmed_by, notes, created_at, updated_at FROM workspace_facts WHERE id = ?",
                (fact_id,),
            ).fetchone()
            return _row_to_fact(row) if row is not None else None

    def list_facts(
        self,
        workspace_id: str,
        *,
        fact_key: str | None = None,
        status: FactStatus | None = None,
    ) -> list[FactRecord]:
        with self._read_conn() as conn:
            if conn is None:
                return []
            clauses = ["workspace_id = ?"]
            params: list[object] = [workspace_id]
            if fact_key is not None:
                clauses.append("fact_key = ?")
                params.append(fact_key)
            if status is not None:
                clauses.append("status = ?")
                params.append(status)
            sql = (
                "SELECT id, workspace_id, fact_key, value, evidence_ref, status, proposed_by, "
                "confirmed_by, notes, created_at, updated_at FROM workspace_facts WHERE "
                + " AND ".join(clauses)
                + " ORDER BY created_at ASC, id ASC"
            )
            rows = conn.execute(sql, tuple(params)).fetchall()
            return [_row_to_fact(row) for row in rows]

    def update_fact_status(
        self,
        fact_id: str,
        *,
        status: FactStatus,
        confirmed_by: str | None = None,
        supersede_same_key: bool = False,
        notes: str | None = None,
    ) -> FactRecord:
        now = _now()
        masked_notes = mask_secrets(notes) if notes is not None else None
        with self._write_tx() as conn:
            row = conn.execute(
                "SELECT id, workspace_id, fact_key, value, evidence_ref, status, proposed_by, "
                "confirmed_by, notes, created_at, updated_at FROM workspace_facts WHERE id = ?",
                (fact_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown fact_id {fact_id}")
            current = _row_to_fact(row)
            if supersede_same_key:
                conn.execute(
                    "UPDATE workspace_facts SET status = 'superseded', updated_at = ? "
                    "WHERE workspace_id = ? AND fact_key = ? AND status = 'confirmed' AND id != ?",
                    (now, current.workspace_id, current.fact_key, fact_id),
                )
            next_confirmed_by = confirmed_by if confirmed_by is not None else current.confirmed_by
            next_notes = masked_notes if masked_notes is not None else current.notes
            conn.execute(
                "UPDATE workspace_facts SET status = ?, confirmed_by = ?, notes = ?, updated_at = ? "
                "WHERE id = ?",
                (status, next_confirmed_by, next_notes, now, fact_id),
            )
            return FactRecord(
                id=current.id,
                workspace_id=current.workspace_id,
                fact_key=current.fact_key,
                value=current.value,
                evidence_ref=current.evidence_ref,
                status=status,
                proposed_by=current.proposed_by,
                confirmed_by=next_confirmed_by,
                notes=next_notes,
                created_at=current.created_at,
                updated_at=now,
            )

    def delete_fact(self, fact_id: str) -> bool:
        if not self.exists():
            return False
        with self._write_tx() as conn:
            cur = conn.execute("DELETE FROM workspace_facts WHERE id = ?", (fact_id,))
            return cur.rowcount > 0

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
            target_ids = ids
            if older_than is not None:
                cutoff_ts = older_than.timestamp()
                placeholders = ",".join("?" for _ in ids)
                rows = conn.execute(
                    "SELECT workspace_id, updated_at FROM ("
                    f"  SELECT workspace_id, updated_at FROM mail_messages WHERE workspace_id IN ({placeholders}) "
                    "  UNION ALL "
                    f"  SELECT workspace_id, updated_at FROM workspace_facts WHERE workspace_id IN ({placeholders})"
                    ")",
                    tuple(ids) + tuple(ids),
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
            cur2 = conn.execute(
                f"DELETE FROM workspace_facts WHERE workspace_id IN ({placeholders})",
                tuple(target_ids),
            )
            return cur1.rowcount + cur2.rowcount

    def delete_orphan_workspaces(
        self,
        live_workspace_ids: Iterable[str],
        *,
        min_age_seconds: float = 86400.0,
        now_utc: datetime | None = None,
    ) -> int:
        """Remove mail/fact rows only for workspaces absent from live_workspace_ids AND stale."""
        if not self.exists():
            return 0
        live = set(live_workspace_ids)
        cutoff_dt = (now_utc or datetime.now(UTC)).timestamp() - min_age_seconds
        with self._write_tx() as conn:
            rows = conn.execute(
                "SELECT workspace_id, MAX(updated_at) FROM ("
                "  SELECT workspace_id, updated_at FROM mail_messages "
                "  UNION ALL "
                "  SELECT workspace_id, updated_at FROM workspace_facts"
                ") GROUP BY workspace_id"
            ).fetchall()
            orphans: list[str] = []
            for ws_id, latest_raw in rows:
                ws = str(ws_id)
                if ws in live:
                    continue
                if min_age_seconds > 0:
                    try:
                        parsed = datetime.fromisoformat(str(latest_raw))
                        if parsed.tzinfo is None:
                            parsed = parsed.replace(tzinfo=UTC)
                        if parsed.timestamp() > cutoff_dt:
                            continue
                    except ValueError:
                        continue
                orphans.append(ws)
            if not orphans:
                return 0
            placeholders = ",".join("?" for _ in orphans)
            cur1 = conn.execute(
                f"DELETE FROM mail_messages WHERE workspace_id IN ({placeholders})",
                tuple(orphans),
            )
            cur2 = conn.execute(
                f"DELETE FROM workspace_facts WHERE workspace_id IN ({placeholders})",
                tuple(orphans),
            )
            return cur1.rowcount + cur2.rowcount
