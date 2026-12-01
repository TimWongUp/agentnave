//! Linked cleanup for independent `mail.db` (ADR-0143).
//!
//! Preview builds (`AGENTNAVE_PREVIEW=1`) never write to `mail.db`.

use std::path::Path;
use std::time::Duration;

use rusqlite::{Connection, OpenFlags};

pub const MAIL_DB_NAME: &str = "mail.db";

pub fn cleanup_mail_db(
    root: &Path,
    conversation_ids: &[&str],
    workspace_id: Option<&str>,
    workspace_alive: bool,
) {
    cleanup_mail_db_with_preview(
        root,
        conversation_ids,
        workspace_id,
        workspace_alive,
        crate::PREVIEW,
    );
}

pub(crate) fn cleanup_mail_db_with_preview(
    root: &Path,
    conversation_ids: &[&str],
    workspace_id: Option<&str>,
    workspace_alive: bool,
    preview: bool,
) {
    if preview {
        return;
    }
    let path = root.join(MAIL_DB_NAME);
    if !path.is_file() {
        return;
    }
    let Ok(mut conn) = Connection::open_with_flags(&path, OpenFlags::SQLITE_OPEN_READ_WRITE) else {
        return;
    };
    let _ = conn.busy_timeout(Duration::from_secs(5));
    let Ok(tx) = conn.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate) else {
        return;
    };
    for id in conversation_ids {
        let _ = tx.execute("DELETE FROM mail_messages WHERE conversation_id = ?1", [id]);
    }
    if let Some(ws) = workspace_id
        && !workspace_alive
    {
        let _ = tx.execute("DELETE FROM mail_messages WHERE workspace_id = ?1", [ws]);
        let _ = tx.execute("DELETE FROM workspace_facts WHERE workspace_id = ?1", [ws]);
    }
    let _ = tx.commit();
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_root(label: &str) -> std::path::PathBuf {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("agentnave-mail-test-{label}-{stamp}"));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn seed_mail_db(root: &Path) {
        let conn = Connection::open(root.join(MAIL_DB_NAME)).unwrap();
        conn.execute_batch(
            "CREATE TABLE mail_messages (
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
            CREATE TABLE workspace_facts (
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
            INSERT INTO mail_messages VALUES ('m1','ws1','c1','i1','note','recorded','peer_data','{}',NULL,NULL,0,'t','t');
            INSERT INTO mail_messages VALUES ('m2','ws1','c2','i2','note','recorded','peer_data','{}',NULL,NULL,0,'t','t');
            INSERT INTO workspace_facts VALUES ('f1','ws1','k1','v1','ref1','confirmed','boss','boss',NULL,'t','t');",
        )
        .unwrap();
    }

    #[test]
    fn cleanup_removes_conversation_and_dead_workspace_but_skips_preview() {
        let root = temp_root("cleanup");
        seed_mail_db(&root);

        // Preview mode must never mutate mail.db.
        cleanup_mail_db_with_preview(&root, &["c1"], Some("ws1"), false, true);
        let conn = Connection::open(root.join(MAIL_DB_NAME)).unwrap();
        let count: i64 = conn
            .query_row("SELECT COUNT(*) FROM mail_messages", [], |r| r.get(0))
            .unwrap();
        assert_eq!(count, 2);

        // Removing c1 while ws1 is still alive keeps c2 and ws1 facts.
        cleanup_mail_db_with_preview(&root, &["c1"], Some("ws1"), true, false);
        let msg_count: i64 = conn
            .query_row("SELECT COUNT(*) FROM mail_messages", [], |r| r.get(0))
            .unwrap();
        let fact_count: i64 = conn
            .query_row("SELECT COUNT(*) FROM workspace_facts", [], |r| r.get(0))
            .unwrap();
        assert_eq!(msg_count, 1);
        assert_eq!(fact_count, 1);

        // Removing c2 when ws1 is no longer alive removes ws1 facts too.
        cleanup_mail_db_with_preview(&root, &["c2"], Some("ws1"), false, false);
        let msg_count: i64 = conn
            .query_row("SELECT COUNT(*) FROM mail_messages", [], |r| r.get(0))
            .unwrap();
        let fact_count: i64 = conn
            .query_row("SELECT COUNT(*) FROM workspace_facts", [], |r| r.get(0))
            .unwrap();
        assert_eq!(msg_count, 0);
        assert_eq!(fact_count, 0);

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn cleanup_skips_silently_when_mail_db_missing() {
        let root = temp_root("missing");
        cleanup_mail_db_with_preview(&root, &["c1"], Some("ws1"), false, false);
        assert!(!root.join(MAIL_DB_NAME).exists());
        let _ = fs::remove_dir_all(&root);
    }
}
