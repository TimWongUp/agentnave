//! Linked cleanup for independent `mail.db` (ADR-0143).
//!
//! Preview builds (`AGENTNAVE_PREVIEW=1`) never write to `mail.db`.

use crate::preferences::general::text;
use std::path::Path;
use std::time::Duration;

use rusqlite::{Connection, OpenFlags};

pub const MAIL_DB_NAME: &str = "mail.db";
pub const SUPPORTED_MAIL_SCHEMA_VERSION: i64 = 1;

pub fn cleanup_mail_db(
    root: &Path,
    conversation_ids: &[&str],
    workspace_id: Option<&str>,
    workspace_alive: bool,
) -> Result<(), String> {
    cleanup_mail_db_with_preview(
        root,
        conversation_ids,
        workspace_id,
        workspace_alive,
        crate::PREVIEW,
    )
}

pub(crate) fn cleanup_mail_db_with_preview(
    root: &Path,
    conversation_ids: &[&str],
    workspace_id: Option<&str>,
    workspace_alive: bool,
    preview: bool,
) -> Result<(), String> {
    if preview {
        return Ok(());
    }
    let path = root.join(MAIL_DB_NAME);
    if !path.is_file() {
        return Ok(());
    }
    let mut conn =
        Connection::open_with_flags(&path, OpenFlags::SQLITE_OPEN_READ_WRITE).map_err(|e| {
            format!(
                "{}{e}",
                text("打开 mail.db 失败：", "Failed to open mail.db: ")
            )
        })?;
    conn.busy_timeout(Duration::from_millis(1500))
        .map_err(|e| {
            format!(
                "{}{e}",
                text(
                    "设置 mail.db busy_timeout 失败：",
                    "Failed to set busy_timeout for mail.db: "
                )
            )
        })?;
    let version: i64 = conn
        .query_row("PRAGMA user_version", [], |row| row.get(0))
        .map_err(|e| {
            format!(
                "{}{e}",
                text(
                    "读取 mail.db 版本失败：",
                    "Failed to read the mail.db version: "
                )
            )
        })?;
    if version == 0 {
        return Ok(());
    }
    if version > SUPPORTED_MAIL_SCHEMA_VERSION {
        return Err(text(
            &format!(
                "mail.db 版本（v{version}）高于当前托盘支持范围（v{SUPPORTED_MAIL_SCHEMA_VERSION}），已跳过清理"
            ),
            &format!(
                "Cleanup skipped because mail.db v{version} is newer than the supported version (v{SUPPORTED_MAIL_SCHEMA_VERSION})"
            ),
        ).to_owned());
    }
    let tx = conn
        .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
        .map_err(|e| {
            format!(
                "{}{e}",
                text(
                    "启动 mail.db 清理事务失败：",
                    "Failed to start the mail.db cleanup transaction: "
                )
            )
        })?;
    for id in conversation_ids {
        tx.execute("DELETE FROM mail_messages WHERE conversation_id = ?1", [id])
            .map_err(|e| {
                format!(
                    "{}{e}",
                    text(
                        "清理 mail_messages 失败：",
                        "Failed to clear mail_messages: "
                    )
                )
            })?;
    }
    if let Some(ws) = workspace_id
        && !workspace_alive
    {
        tx.execute("DELETE FROM mail_messages WHERE workspace_id = ?1", [ws])
            .map_err(|e| {
                format!(
                    "{}{e}",
                    text(
                        "清理工作区 mail_messages 失败：",
                        "Failed to clear Workspace entries in mail_messages: "
                    )
                )
            })?;
        let has_legacy_facts: bool = tx
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'workspace_facts')",
                [],
                |row| row.get(0),
            )
            .map_err(|e| format!("{}{e}", text("检查 workspace_facts 表失败：", "Failed to check the workspace_facts table: ")))?;
        if has_legacy_facts {
            tx.execute("DELETE FROM workspace_facts WHERE workspace_id = ?1", [ws])
                .map_err(|e| {
                    format!(
                        "{}{e}",
                        text(
                            "清理 workspace_facts 失败：",
                            "Failed to clear workspace_facts: "
                        )
                    )
                })?;
        }
    }
    tx.commit().map_err(|e| {
        format!(
            "{}{e}",
            text(
                "提交 mail.db 清理事务失败：",
                "Failed to commit the mail.db cleanup transaction: "
            )
        )
    })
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

    fn seed_mail_db(root: &Path, version: i64) {
        let conn = Connection::open(root.join(MAIL_DB_NAME)).unwrap();
        conn.execute_batch(&format!(
            "PRAGMA user_version = {version};
            CREATE TABLE mail_messages (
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
            INSERT INTO mail_messages VALUES ('m1','ws1','c1','i1','note','recorded','peer_data','{{}}',NULL,NULL,0,'t','t');
            INSERT INTO mail_messages VALUES ('m2','ws1','c2','i2','note','recorded','peer_data','{{}}',NULL,NULL,0,'t','t');
            INSERT INTO workspace_facts VALUES ('f1','ws1','k1','v1','ref1','confirmed','boss','boss',NULL,'t','t');"
        ))
        .unwrap();
    }

    #[test]
    fn cleanup_removes_conversation_and_dead_workspace_but_skips_preview() {
        let root = temp_root("cleanup");
        seed_mail_db(&root, 1);

        // Preview mode must never mutate mail.db.
        assert!(cleanup_mail_db_with_preview(&root, &["c1"], Some("ws1"), false, true).is_ok());
        let conn = Connection::open(root.join(MAIL_DB_NAME)).unwrap();
        let count: i64 = conn
            .query_row("SELECT COUNT(*) FROM mail_messages", [], |r| r.get(0))
            .unwrap();
        assert_eq!(count, 2);

        // Removing c1 while ws1 is still alive keeps c2 and ws1 facts.
        assert!(cleanup_mail_db_with_preview(&root, &["c1"], Some("ws1"), true, false).is_ok());
        let msg_count: i64 = conn
            .query_row("SELECT COUNT(*) FROM mail_messages", [], |r| r.get(0))
            .unwrap();
        let fact_count: i64 = conn
            .query_row("SELECT COUNT(*) FROM workspace_facts", [], |r| r.get(0))
            .unwrap();
        assert_eq!(msg_count, 1);
        assert_eq!(fact_count, 1);

        // Removing c2 when ws1 is no longer alive removes ws1 facts too.
        assert!(cleanup_mail_db_with_preview(&root, &["c2"], Some("ws1"), false, false).is_ok());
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
    fn cleanup_refuses_newer_schema_version_without_mutating() {
        let root = temp_root("newer-version");
        seed_mail_db(&root, 2);
        let err = cleanup_mail_db_with_preview(&root, &["c1"], Some("ws1"), false, false)
            .expect_err("newer mail.db schema version must be refused");
        assert!(err.contains("v2"));
        let conn = Connection::open(root.join(MAIL_DB_NAME)).unwrap();
        let msg_count: i64 = conn
            .query_row("SELECT COUNT(*) FROM mail_messages", [], |r| r.get(0))
            .unwrap();
        assert_eq!(msg_count, 2);
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn cleanup_succeeds_when_legacy_workspace_facts_table_is_absent() {
        let root = temp_root("no-legacy-facts");
        let conn = Connection::open(root.join(MAIL_DB_NAME)).unwrap();
        conn.execute_batch(
            "PRAGMA user_version = 1;
            CREATE TABLE mail_messages (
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
            INSERT INTO mail_messages VALUES ('m1','ws1','c1','i1','note','recorded','peer_data','{}',NULL,NULL,0,'t','t');",
        )
        .unwrap();

        assert!(cleanup_mail_db_with_preview(&root, &["c1"], Some("ws1"), false, false).is_ok());
        let msg_count: i64 = conn
            .query_row("SELECT COUNT(*) FROM mail_messages", [], |r| r.get(0))
            .unwrap();
        assert_eq!(msg_count, 0);
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn cleanup_skips_silently_when_mail_db_missing() {
        let root = temp_root("missing");
        assert!(cleanup_mail_db_with_preview(&root, &["c1"], Some("ws1"), false, false).is_ok());
        assert!(!root.join(MAIL_DB_NAME).exists());
        let _ = fs::remove_dir_all(&root);
    }
}
