//! Tray-only cleanup and renaming in the conversation database (ADR-0012, ADR-0026). Every
//! change happens under the conversation's OS lock, the same one its writing server holds.

mod directories;
mod mail;
mod renamed;
mod request;
pub(crate) use renamed::list as renamed_titles;
pub(crate) use request::request;

use std::fs::{self, File, OpenOptions, TryLockError};
use std::io;
use std::path::Path;
use std::sync::LazyLock;
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use rusqlite::{Connection, OptionalExtension};
use serde_json::{Value, json};

use crate::data::snapshot::Overview;
use crate::preferences::general::text;

mod retention;

pub fn retention_preview(root: &Path, cutoff: i64) -> Result<usize, String> {
    retention::count(root, cutoff)
}

const RETRY: Duration = Duration::from_millis(100);
const ATTEMPTS: usize = 11;

/// What cleanup needs to know about one saved conversation.
struct State {
    title: String,
    kind: String,
    host: Option<String>,
    manager_session: Option<String>,
    view: Option<Value>,
    /// Any round still holds an answer waiting for review (RoundRecord.pending_review()).
    pending: bool,
    /// The status the last saved view showed; "running" left by a crashed writer included.
    status: String,
    /// When that view was written, in milliseconds since the epoch.
    written_ms: Option<i64>,
}

fn read_state(connection: &Connection, id: &str) -> Result<Option<State>, String> {
    let row = connection
        .query_row(
            "SELECT title, kind, host, manager_session, \
             EXISTS (SELECT 1 FROM rounds, json_each(rounds.body, '$.seats') AS seat \
                     WHERE rounds.conversation_id = conversations.id \
                     AND json_extract(seat.value, '$.review') = 'pending'), \
             (SELECT body FROM views WHERE conversation_id = conversations.id), \
             (SELECT written_ms FROM views WHERE conversation_id = conversations.id) \
             FROM conversations WHERE id = ?1",
            [id],
            |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, String>(1)?,
                    row.get::<_, Option<String>>(2)?,
                    row.get::<_, Option<String>>(3)?,
                    row.get::<_, bool>(4)?,
                    row.get::<_, Option<String>>(5)?,
                    row.get::<_, Option<i64>>(6)?,
                ))
            },
        )
        .optional()
        .map_err(|e| e.to_string())?;
    let Some((title, kind, host, manager_session, pending, view_raw, written_ms)) = row else {
        return Ok(None);
    };
    let view = view_raw.and_then(|body| serde_json::from_str::<Value>(&body).ok());
    let status = view
        .as_ref()
        .and_then(|view| view["summary"]["status"].as_str().map(str::to_owned))
        .unwrap_or_else(|| "idle".to_owned());
    Ok(Some(State {
        title,
        kind,
        host,
        manager_session,
        view,
        pending,
        status,
        written_ms,
    }))
}

fn lock_file(root: &Path, id: &str) -> io::Result<File> {
    let path = crate::db::lock_path(root, id);
    match fs::symlink_metadata(&path) {
        Ok(meta) if !meta.is_file() => {
            return Err(io::Error::other(text(
                "锁不是普通文件",
                "The lock is not a regular file",
            )));
        }
        Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(e),
        _ => {}
    }
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(path)
}

fn result(id: &str, status: &str, message: &str) -> Value {
    json!({"id": id, "status": status, "message": message})
}

/// A writing connection and the conversation's lock, with its state read under that lock;
/// or the result to report instead.
fn locked(root: &Path, id: &str) -> Result<(Connection, File, State), Value> {
    let connection = match crate::db::write(root) {
        Ok(Some(connection)) => connection,
        Ok(None) => {
            return Err(result(
                id,
                "missing",
                text("会话已不存在", "The conversation no longer exists"),
            ));
        }
        Err(e) => return Err(result(id, "error", &e)),
    };
    // Unknown ids never create a lock file.
    match read_state(&connection, id) {
        Ok(Some(_)) => {}
        Ok(None) => {
            return Err(result(
                id,
                "missing",
                text("会话已不存在", "The conversation no longer exists"),
            ));
        }
        Err(e) => return Err(result(id, "error", &e)),
    }
    let lock = lock_file(root, id).map_err(|e| result(id, "error", &e.to_string()))?;
    // Probe locks are short-lived. Retry for at most one second before reporting contention.
    for attempt in 0..ATTEMPTS {
        match lock.try_lock() {
            Ok(()) => break,
            Err(TryLockError::WouldBlock) if attempt + 1 < ATTEMPTS => thread::sleep(RETRY),
            Err(TryLockError::WouldBlock) => {
                return Err(result(
                    id,
                    "in_use",
                    text(
                        "正在被某个宿主使用，请空闲后重试",
                        "A host is using this conversation. Try again when it is idle",
                    ),
                ));
            }
            Err(e) => return Err(result(id, "error", &e.to_string())),
        }
    }
    // Re-read only after acquiring the lock. A saved running status now means a crashed writer.
    match read_state(&connection, id) {
        Ok(Some(state)) => Ok((connection, lock, state)),
        Ok(None) => Err(result(
            id,
            "missing",
            text("会话已不存在", "The conversation no longer exists"),
        )),
        Err(e) => Err(result(id, "error", &e)),
    }
}

fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| i64::try_from(d.as_millis()).unwrap_or(i64::MAX))
}

/// The widest title in columns; the server holds a boss's titles to the same width.
pub(crate) const TITLE_WIDTH: usize = 48;
// Unicode 15.0 W/F intervals, shared with the MCP title validator.
static TITLE_WIDE_RANGES: LazyLock<Vec<[u32; 2]>> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../../src/agentnave/title-width.json"))
        .expect("valid bundled title widths")
});

/// Columns a title takes: East Asian wide and fullwidth characters count two, others one.
pub(crate) fn title_width(title: &str) -> usize {
    title
        .chars()
        .map(|c| {
            if TITLE_WIDE_RANGES
                .iter()
                .any(|[low, high]| *low <= c as u32 && c as u32 <= *high)
            {
                2
            } else {
                1
            }
        })
        .sum()
}

/// Rename an idle conversation; servers reload it once its revision changes.
pub fn rename(root: &Path, id: &str, title: &str) -> Value {
    let title = title.trim();
    if title.is_empty() || title_width(title) > TITLE_WIDTH || title.chars().any(char::is_control) {
        return result(
            id,
            "error",
            text(
                "标题不能为空、不含换行，最多 24 个汉字或 48 个英文字符",
                "Enter a nonempty, single-line title of up to 24 Chinese characters or 48 English characters",
            ),
        );
    }
    let (mut connection, _lock, _state) = match locked(root, id) {
        Ok(found) => found,
        Err(report) => return report,
    };
    let renamed = (|| -> rusqlite::Result<()> {
        let transaction = connection.transaction()?;
        transaction.execute(
            "UPDATE conversations SET title = ?1, rev = rev + 1 WHERE id = ?2",
            rusqlite::params![title, id],
        )?;
        // The derived view follows at once so the office shows the new title before any server
        // projects it again; an unreadable view is left for the next server to replace.
        let view: Option<String> = transaction
            .query_row(
                "SELECT body FROM views WHERE conversation_id = ?1",
                [id],
                |row| row.get(0),
            )
            .optional()?;
        if let Some(mut view) = view.and_then(|body| serde_json::from_str::<Value>(&body).ok()) {
            for key in ["summary", "director"] {
                if view[key].is_object() {
                    view[key]["title"] = json!(title);
                }
            }
            transaction.execute(
                "UPDATE views SET body = ?1, rev = rev + 1, written_ms = ?2 \
                 WHERE conversation_id = ?3",
                rusqlite::params![view.to_string(), now_ms(), id],
            )?;
        }
        transaction.commit()
    })();
    match renamed {
        Ok(()) => {
            json!({"id": id, "status": "renamed", "title": title, "message": text("已改名", "Conversation renamed")})
        }
        Err(ref err) => result(
            id,
            "error",
            &db_write_error(err, text("保存标题", "save the title")),
        ),
    }
}

pub fn delete(root: &Path, id: &str) -> Value {
    let (mut connection, _lock, state) = match locked(root, id) {
        Ok(found) => found,
        Err(report) => return report,
    };
    if state.pending {
        return result(
            id,
            "pending_review",
            text(
                "有待审回答，请先由主管处理",
                "An answer is awaiting review by the Supervisor",
            ),
        );
    }
    // One transaction, so the workspace's handoff never outlives its last conversation.
    let deleted = connection
        .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
        .and_then(|transaction| {
            let group = conversation_group(&transaction, id)?;
            transaction.execute("DELETE FROM conversations WHERE id = ?1", [id])?;
            forget_emptied(&transaction, group.as_deref())?;
            let ws_alive = match group.as_deref() {
                Some(ws) => workspace_still_alive(&transaction, ws)?,
                None => true,
            };
            transaction.commit()?;
            Ok((group, ws_alive))
        });
    match deleted {
        Ok((group, ws_alive)) => {
            let mail_res = mail::cleanup_mail_db(root, &[id], group.as_deref(), ws_alive);
            let dir_ok = directories::remove(root, id);
            let timeline_ok = directories::remove_timeline(root, id);
            match (dir_ok && timeline_ok, mail_res) {
                (true, Ok(())) => result(
                    id,
                    "deleted",
                    text("已删除会话记录", "Conversation history deleted"),
                ),
                (false, Ok(())) if !timeline_ok => result(
                    id,
                    "deleted",
                    text(
                        "已删除会话记录，部分执行过程或其他文件未能删除",
                        "Conversation history deleted. Some execution logs or other files could not be removed",
                    ),
                ),
                (false, Ok(())) => result(
                    id,
                    "deleted",
                    text(
                        "已删除会话记录；部分席位文件或附件未能删除",
                        "Conversation history deleted. Some Seat files or attachments could not be removed",
                    ),
                ),
                (true, Err(mail_err)) => result(
                    id,
                    "error",
                    &format!(
                        "{}{mail_err}",
                        text(
                            "已删除会话记录，但协作记录清理失败：",
                            "Conversation history deleted, but collaboration records could not be cleared: "
                        )
                    ),
                ),
                (false, Err(mail_err)) => result(
                    id,
                    "error",
                    &format!(
                        "{}{mail_err}",
                        text(
                            "已删除会话记录，部分席位文件、附件或执行过程未能删除，且协作记录清理失败：",
                            "Conversation history deleted. Some Seat files, attachments or execution logs could not be removed. Failed to clear collaboration records: "
                        )
                    ),
                ),
            }
        }
        Err(ref err) => result(
            id,
            "error",
            &db_write_error(err, text("删除会话", "delete the conversation")),
        ),
    }
}

fn workspace_still_alive(connection: &Connection, workspace_id: &str) -> rusqlite::Result<bool> {
    connection
        .query_row(
            "SELECT 1 FROM workspaces WHERE id = ?1 \
             UNION SELECT 1 FROM conversations WHERE manager_session = ?1 LIMIT 1",
            [workspace_id],
            |_| Ok(true),
        )
        .optional()
        .map(|row| row.is_some())
}

fn conversation_group(connection: &Connection, id: &str) -> rusqlite::Result<Option<String>> {
    connection
        .query_row(
            "SELECT manager_session FROM conversations WHERE id = ?1",
            [id],
            |row| row.get(0),
        )
        .optional()
        .map(Option::flatten)
}

fn prune_workspace_links(connection: &Connection) -> rusqlite::Result<()> {
    connection.execute(
        "DELETE FROM workspace_links WHERE target_workspace IS NOT NULL \
         AND NOT EXISTS (SELECT 1 FROM conversations WHERE manager_session = workspace_links.source_workspace) \
         AND NOT EXISTS (SELECT 1 FROM workspaces WHERE id = workspace_links.source_workspace AND title IS NOT NULL) \
         AND NOT EXISTS (SELECT 1 FROM conversations WHERE manager_session = workspace_links.target_workspace) \
         AND NOT EXISTS (SELECT 1 FROM workspaces WHERE id = workspace_links.target_workspace AND title IS NOT NULL)",
        [],
    )?;
    Ok(())
}

/// Drop the handoff of a workspace whose last conversation is gone, so its bosses are free
/// again (ADR-0033). Other workspaces a boss opened by handing over never had a conversation
/// to lose, so they stay while the App shows them.
fn forget_emptied(connection: &Connection, emptied: Option<&str>) -> rusqlite::Result<()> {
    connection.execute(
        "DELETE FROM workspaces WHERE NOT EXISTS \
         (SELECT 1 FROM conversations WHERE manager_session = workspaces.id) \
         AND (id IS ?1 OR title IS NULL \
         OR NOT (pending = 1 OR owner != coalesce(origin, id) OR previous_host IS NOT NULL \
         OR EXISTS (SELECT 1 FROM workspace_links WHERE source_workspace = workspaces.id)))",
        [emptied],
    )?;
    connection.execute(
        "DELETE FROM former_bosses WHERE workspace NOT IN (SELECT id FROM workspaces)",
        [],
    )?;
    prune_workspace_links(connection)
}

/// Delete a workspace that has no conversation, which only exists as its handoff row.
pub fn forget(root: &Path, group: &str) -> Value {
    let mut connection = match crate::db::write(root) {
        Ok(Some(connection)) => connection,
        Ok(None) => {
            return result(
                group,
                "missing",
                text("工作区已不存在", "The Workspace no longer exists"),
            );
        }
        Err(e) => return result(group, "error", &e),
    };
    let deleted = connection
        .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
        .and_then(|transaction| {
            let rows = transaction.execute(
                "DELETE FROM workspaces WHERE id = ?1 AND NOT EXISTS \
                 (SELECT 1 FROM conversations WHERE manager_session = ?1)",
                [group],
            )?;
            transaction.execute(
                "DELETE FROM former_bosses WHERE workspace NOT IN (SELECT id FROM workspaces)",
                [],
            )?;
            prune_workspace_links(&transaction)?;
            transaction.commit()?;
            Ok(rows)
        });
    match deleted {
        Ok(0) => result(
            group,
            "missing",
            text(
                "工作区有会话或已不存在，刷新后再试",
                "The Workspace contains conversations or no longer exists. Refresh and try again",
            ),
        ),
        Ok(_) => match mail::cleanup_mail_db(root, &[], Some(group), false) {
            Ok(()) => result(group, "deleted", text("已删除工作区", "Workspace deleted")),
            Err(mail_err) => result(
                group,
                "error",
                &format!(
                    "{}{mail_err}",
                    text(
                        "工作区已删除，但协作记录清理失败：",
                        "Workspace deleted, but collaboration records could not be cleared: "
                    )
                ),
            ),
        },
        Err(ref err) => result(
            group,
            "error",
            &db_write_error(err, text("删除工作区", "delete the Workspace")),
        ),
    }
}

/// Age-clean a claimed boss-only workspace only if it is still empty and older than `cutoff`.
pub fn forget_before(root: &Path, group: &str, cutoff: i64) -> Value {
    let mut connection = match crate::db::write(root) {
        Ok(Some(connection)) => connection,
        Ok(None) => {
            return result(
                group,
                "missing",
                text("工作区已不存在", "The Workspace no longer exists"),
            );
        }
        Err(e) => return result(group, "error", &e),
    };
    let outcome = (|| -> Result<&'static str, String> {
        let transaction = connection
            .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
            .map_err(|e| e.to_string())?;
        let exists: bool = transaction
            .query_row(
                "SELECT EXISTS (SELECT 1 FROM workspaces WHERE id = ?1 AND pending = 0 \
                 AND title IS NOT NULL AND NOT EXISTS \
                 (SELECT 1 FROM conversations WHERE manager_session = ?1))",
                [group],
                |row| row.get(0),
            )
            .map_err(|e| e.to_string())?;
        if !exists {
            return Ok("missing");
        }
        if !retention::handoff_before(&transaction, Some(group), cutoff, true)? {
            return Ok("changed");
        }
        transaction
            .execute("DELETE FROM workspaces WHERE id = ?1", [group])
            .map_err(|e| e.to_string())?;
        transaction
            .execute(
                "DELETE FROM former_bosses WHERE workspace NOT IN (SELECT id FROM workspaces)",
                [],
            )
            .map_err(|e| e.to_string())?;
        prune_workspace_links(&transaction).map_err(|e| e.to_string())?;
        transaction.commit().map_err(|e| e.to_string())?;
        Ok("deleted")
    })();
    match outcome {
        Ok("deleted") => match mail::cleanup_mail_db(root, &[], Some(group), false) {
            Ok(()) => result(
                group,
                "deleted",
                text("已清理工作区历史", "Workspace history cleared"),
            ),
            Err(mail_err) => result(
                group,
                "error",
                &format!(
                    "{}{mail_err}",
                    text(
                        "工作区历史已清理，但协作记录清理失败：",
                        "Workspace history cleared, but collaboration records could not be cleared: "
                    )
                ),
            ),
        },
        Ok("changed") => result(
            group,
            "changed",
            text(
                "工作区已有新活动或时间无法确认，已保留",
                "The Workspace was kept because it has new activity or the timestamp could not be verified",
            ),
        ),
        Ok(_) => result(
            group,
            "missing",
            text(
                "工作区有会话或已不存在，刷新后再试",
                "The Workspace contains conversations or no longer exists. Refresh and try again",
            ),
        ),
        Err(ref err) => result(
            group,
            "error",
            &db_text_error(err, text("清理工作区历史", "clear Workspace history")),
        ),
    }
}

/// Mark a workspace as waiting for another boss (ADR-0033). Its boss keeps it until a new chat
/// takes it over, so this needs no conversation lock.
pub fn handoff(root: &Path, group: &str) -> Value {
    let mut connection = match crate::db::write(root) {
        Ok(Some(connection)) => connection,
        Ok(None) => {
            return result(
                group,
                "missing",
                text("工作区已不存在", "The Workspace no longer exists"),
            );
        }
        Err(e) => return result(group, "error", &e),
    };
    let marked = (|| -> rusqlite::Result<bool> {
        let transaction =
            connection.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        let found: bool = transaction.query_row(
            "SELECT EXISTS (SELECT 1 FROM conversations WHERE manager_session = ?1) \
             OR EXISTS (SELECT 1 FROM workspaces WHERE id = ?1 AND title IS NOT NULL)",
            [group],
            |row| row.get(0),
        )?;
        if !found {
            return Ok(false);
        }
        // A note goes stale once a chat claims it, not when the user only marked it taken over.
        transaction.execute(
            "INSERT INTO workspaces (id, owner, owner_host, pending, released) \
             VALUES (?1, ?1, (SELECT host FROM conversations WHERE manager_session = ?1 \
             ORDER BY created DESC, id DESC LIMIT 1), 1, strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')) \
             ON CONFLICT (id) DO UPDATE SET pending = 1, \
             note = CASE WHEN workspaces.pending = 1 OR workspaces.released IS NULL \
             OR EXISTS (SELECT 1 FROM workspace_links \
             WHERE source_workspace = ?1 AND target_boss = ?2) \
             THEN workspaces.note ELSE NULL END, \
             released = excluded.released, \
             owner_host = coalesce(workspaces.owner_host, excluded.owner_host)",
            [group, MARKED_BY_USER],
        )?;
        transaction.execute(
            "DELETE FROM workspace_links WHERE source_workspace = ?1 AND target_boss = ?2",
            [group, MARKED_BY_USER],
        )?;
        transaction.commit()?;
        Ok(true)
    })();
    match marked {
        Ok(true) => result(
            group,
            "waiting",
            text(
                "已标为待接手。可在任意宿主的聊天里请它接手这个工作区",
                "Ready for handoff. Ask any host to take over this Workspace in chat",
            ),
        ),
        Ok(false) => result(
            group,
            "missing",
            text("工作区已不存在", "The Workspace no longer exists"),
        ),
        Err(ref err) => result(
            group,
            "error",
            &db_write_error(err, text("发起交接", "start the handoff")),
        ),
    }
}

/// The claimer of a handoff the user closed by hand: no chat claimed it, so it links nowhere.
pub(crate) const MARKED_BY_USER: &str = "app:user";

/// Close a pending handoff whose work another chat already took on without claiming it. The note
/// stays, and the link keeps a workspace without conversations until its retention ends.
pub fn mark_taken_over(root: &Path, group: &str) -> Value {
    let not_pending = || {
        result(
            group,
            "not_pending",
            text(
                "已被接手或已取消，刷新后再看",
                "The handoff was already accepted or canceled. Refresh the list",
            ),
        )
    };
    let mut connection = match crate::db::write(root) {
        Ok(Some(connection)) => connection,
        Ok(None) => return not_pending(),
        Err(e) => return result(group, "error", &e),
    };
    let marked = connection
        .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
        .and_then(|transaction| {
            let updated = transaction.execute(
                "UPDATE workspaces SET pending = 0 WHERE id = ?1 AND pending = 1",
                [group],
            )?;
            if updated == 1 {
                transaction.execute(
                    "INSERT INTO workspace_links (source_workspace, target_boss, claimed_at) \
                     VALUES (?1, ?2, strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')) \
                     ON CONFLICT (source_workspace, target_boss) \
                     DO UPDATE SET claimed_at = excluded.claimed_at",
                    [group, MARKED_BY_USER],
                )?;
            }
            transaction.commit()?;
            Ok(updated == 1)
        });
    match marked {
        Ok(true) => result(
            group,
            "marked",
            text("已标为已接手", "Marked as taken over"),
        ),
        Ok(false) => not_pending(),
        Err(ref err) => result(
            group,
            "error",
            &db_write_error(err, text("标为已接手", "mark the Workspace as taken over")),
        ),
    }
}

/// Cancel a pending handoff for a workspace with conversations, keeping any handoff notes.
pub fn cancel_handoff(root: &Path, group: &str) -> Value {
    let mut connection = match crate::db::write(root) {
        Ok(Some(connection)) => connection,
        Ok(None) => {
            return result(
                group,
                "not_pending",
                text(
                    "已被接手或已取消，刷新后再看",
                    "The handoff was already accepted or canceled. Refresh the list",
                ),
            );
        }
        Err(e) => return result(group, "error", &e),
    };
    let outcome = connection
        .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
        .and_then(|transaction| {
            let has_conversations: bool = transaction.query_row(
                "SELECT EXISTS (SELECT 1 FROM conversations WHERE manager_session = ?1)",
                [group],
                |row| row.get(0),
            )?;
            if !has_conversations {
                let pending: bool = transaction.query_row(
                    "SELECT EXISTS (SELECT 1 FROM workspaces WHERE id = ?1 AND pending = 1)",
                    [group],
                    |row| row.get(0),
                )?;
                return Ok(if pending {
                    (
                        "only_boss",
                        text(
                            "这个工作区没有会话，取消后会从列表消失；不需要时请删除工作区",
                            "This Workspace has no conversations and will disappear from the list if you cancel. Delete it if you no longer need it",
                        ),
                    )
                } else {
                    ("not_pending", text("已被接手或已取消，刷新后再看", "The handoff was already accepted or canceled. Refresh the list"))
                });
            }
            let updated = transaction.execute(
                "UPDATE workspaces SET pending = 0, released = NULL WHERE id = ?1 AND pending = 1",
                [group],
            )?;
            transaction.commit()?;
            Ok(if updated == 1 {
                ("cancelled", text("已取消交接", "Handoff canceled"))
            } else {
                ("not_pending", text("已被接手或已取消，刷新后再看", "The handoff was already accepted or canceled. Refresh the list"))
            })
        });
    match outcome {
        Ok((status, message)) => result(group, status, message),
        Err(ref err) => result(
            group,
            "error",
            &db_write_error(err, text("取消交接", "cancel the handoff")),
        ),
    }
}

/// Current members of the anchor's workspace.
fn workspace_ids(connection: &Connection, anchor: &str) -> Result<Vec<String>, String> {
    let session: Option<Option<String>> = connection
        .query_row(
            "SELECT manager_session FROM conversations WHERE id = ?1",
            [anchor],
            |row| row.get(0),
        )
        .optional()
        .map_err(|e| e.to_string())?;
    let Some(Some(session)) = session else {
        return Ok(Vec::new());
    };
    connection
        .prepare("SELECT id FROM conversations WHERE manager_session = ?1 ORDER BY id")
        .and_then(|mut query| query.query_map([session], |row| row.get(0))?.collect())
        .map_err(|e| e.to_string())
}

/// Remove one quiet workspace only if the confirmed members and their activity are unchanged.
pub fn cleanup(root: &Path, ids: &[String], cutoff: i64) -> Vec<Value> {
    let report =
        |status: &str, message: &str| ids.iter().map(|id| result(id, status, message)).collect();
    let mut expected = ids.to_vec();
    expected.sort();
    expected.dedup();
    let Some(anchor) = expected.first() else {
        return Vec::new();
    };
    let mut connection = match crate::db::write(root) {
        Ok(Some(connection)) => connection,
        Ok(None) => {
            return report(
                "missing",
                text("会话已不存在", "The conversation no longer exists"),
            );
        }
        Err(e) => return report("error", &e),
    };
    match workspace_ids(&connection, anchor) {
        Ok(current) if current == expected => {}
        Ok(_) => {
            return report(
                "changed",
                text(
                    "工作区的会话已变化，已保留；请刷新后重试",
                    "Conversations in the Workspace changed and were kept. Refresh and try again",
                ),
            );
        }
        Err(e) => return report("error", &e),
    }
    // Acquire OS locks before the DB write transaction so a writer can finish without deadlock.
    let mut locks = Vec::new();
    for id in &expected {
        match locked(root, id) {
            Ok((_, lock, state)) if !state.pending => locks.push(lock),
            Ok(_) => {
                return report(
                    "pending_review",
                    text(
                        "工作区有待审回答，已整组保留",
                        "The entire Workspace was kept because an answer is awaiting review",
                    ),
                );
            }
            Err(error) => {
                return report(
                    error["status"].as_str().unwrap_or("error"),
                    error["message"].as_str().unwrap_or(text(
                        "工作区暂时不能清理",
                        "Cannot clear the Workspace right now",
                    )),
                );
            }
        }
    }
    let removed = (|| -> Result<Option<(Option<String>, bool)>, String> {
        let transaction = connection
            .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
            .map_err(|e| e.to_string())?;
        if workspace_ids(&transaction, anchor)? != expected {
            return Ok(None);
        }
        let group = conversation_group(&transaction, anchor).map_err(|e| e.to_string())?;
        if !retention::handoff_before(&transaction, group.as_deref(), cutoff, false)? {
            return Ok(None);
        }
        for id in &expected {
            let (created, body): (String, Option<String>) = transaction.query_row(
                "SELECT created, views.body FROM conversations LEFT JOIN views ON views.conversation_id = conversations.id WHERE conversations.id = ?1",
                [id], |row| Ok((row.get(0)?, row.get(1)?))
            ).map_err(|e| e.to_string())?;
            let created = crate::time_format::timestamp(&created);
            let updated = body
                .and_then(|body| serde_json::from_str::<Value>(&body).ok())
                .and_then(|view| {
                    view["summary"]["updated"]
                        .as_str()
                        .and_then(crate::time_format::timestamp)
                });
            let Some((created, updated)) = created.zip(updated) else {
                return Ok(None);
            };
            if created.max(updated).div_euclid(1_000) >= cutoff {
                return Ok(None);
            }
        }
        for id in &expected {
            transaction
                .execute("DELETE FROM conversations WHERE id = ?1", [id])
                .map_err(|e| e.to_string())?;
        }
        forget_emptied(&transaction, group.as_deref()).map_err(|e| e.to_string())?;
        let ws_alive = match group.as_deref() {
            Some(ws) => workspace_still_alive(&transaction, ws).map_err(|e| e.to_string())?,
            None => true,
        };
        transaction.commit().map_err(|e| e.to_string())?;
        Ok(Some((group, ws_alive)))
    })();
    match removed {
        Ok(Some((group, ws_alive))) => {
            let refs: Vec<&str> = expected.iter().map(String::as_str).collect();
            let mail_res = mail::cleanup_mail_db(root, &refs, group.as_deref(), ws_alive);
            // Try every conversation directory: one failure must not leave the rest behind.
            let mut files_removed = true;
            for id in &expected {
                files_removed &= directories::remove(root, id);
                files_removed &= directories::remove_timeline(root, id);
            }
            match (files_removed, mail_res) {
                (true, Ok(())) => report(
                    "deleted",
                    text("已清理工作区历史", "Workspace history cleared"),
                ),
                (false, Ok(())) => report(
                    "deleted",
                    text(
                        "已清理工作区历史，部分席位文件、附件或执行过程未能删除",
                        "Workspace history cleared. Some Seat files, attachments or execution logs could not be removed",
                    ),
                ),
                (_, Err(mail_err)) => report(
                    "error",
                    &format!(
                        "{}{mail_err}",
                        text(
                            "工作区历史已清理，但协作记录清理失败：",
                            "Workspace history cleared, but collaboration records could not be cleared: "
                        )
                    ),
                ),
            }
        }
        Ok(None) => report(
            "changed",
            text(
                "工作区已有新活动或时间无法确认，已整组保留",
                "The entire Workspace was kept because it has new activity or the timestamp could not be verified",
            ),
        ),
        Err(ref err) => report(
            "error",
            &db_text_error(err, text("清理工作区", "clear the Workspace")),
        ),
    }
}

fn db_write_error(err: &rusqlite::Error, action: &str) -> String {
    let busy = matches!(
        err,
        rusqlite::Error::SqliteFailure(inner, _)
            if matches!(
                inner.code,
                rusqlite::ErrorCode::DatabaseBusy | rusqlite::ErrorCode::DatabaseLocked
            )
    );
    db_error_message(busy, action)
}

fn db_text_error(err: &str, action: &str) -> String {
    let lower = err.to_ascii_lowercase();
    let busy = lower.contains("database is locked") || lower.contains("database table is locked");
    db_error_message(busy, action)
}

fn db_error_message(busy: bool, action: &str) -> String {
    if busy {
        text(
            &format!("未能{action}，会话数据库正忙，请稍后重试"),
            &format!("Cannot {action} because the conversation database is busy. Try again later"),
        )
        .to_owned()
    } else {
        text(
            &format!("未能{action}（数据库写入失败），请稍后重试"),
            &format!("Cannot {action} because the database write failed. Try again later"),
        )
        .to_owned()
    }
}

pub fn list(root: &Path, overview: Overview) -> Value {
    let connection = match crate::db::read(root) {
        Ok(Some(connection)) => connection,
        Ok(None) => return json!({"items": [], "unavailable": [], "missing": true}),
        Err(e) => return json!({"error": e}),
    };
    let ids: Result<Vec<String>, _> = connection
        .prepare("SELECT id FROM conversations")
        .and_then(|mut statement| statement.query_map([], |row| row.get(0))?.collect());
    let ids = match ids {
        Ok(ids) => ids,
        Err(_) => {
            return json!({"error": text("暂时无法读取会话列表，请稍后重试", "Cannot load conversations right now. Try again later")});
        }
    };
    let mut items = Vec::new();
    let mut unavailable = Vec::new();
    for id in ids {
        if !crate::data_files::valid_id(&id) {
            continue;
        }
        let lock = lock_file(root, &id);
        let probe = lock.as_ref().map(|file| file.try_lock());
        let (held, error) = match probe {
            Ok(Ok(())) => (true, None),
            Ok(Err(TryLockError::WouldBlock)) => (false, None),
            Ok(Err(e)) => (false, Some(e.to_string())),
            Err(e) => (false, Some(e.to_string())),
        };
        let state = match read_state(&connection, &id) {
            Ok(Some(state)) => state,
            Ok(None) => continue, // deleted since the listing
            Err(e) => {
                unavailable.push(json!({"id": id, "reason": e}));
                continue;
            }
        };
        if crate::data::snapshot::is_background_dream_parts(
            &state.kind,
            state.host.as_deref(),
            state.manager_session.as_deref(),
            state.view.as_ref(),
        ) || crate::data::snapshot::is_retired_bot_room_host(state.host.as_deref())
        {
            continue;
        }
        let snapshot = overview.items.iter().find(|item| item.id == id);
        let status = if held && state.status == "running" {
            "interrupted"
        } else if state.pending {
            "review"
        } else {
            &state.status
        };
        let reason = if let Some(error) = error {
            error
        } else if state.pending {
            text(
                "有待审回答，请先由主管处理",
                "An answer is awaiting review by the Supervisor",
            )
            .to_owned()
        } else if !held {
            text(
                "正在被某个宿主使用，请空闲后重试",
                "A host is using this conversation. Try again when it is idle",
            )
            .to_owned()
        } else {
            String::new()
        };
        let updated = snapshot
            .map(|item| item.updated.as_str())
            .unwrap_or_default();
        items.push(json!({
            "id": id, "title": state.title, "mode": state.kind,
            "status": status, "updated": updated, "updated_ms": state.written_ms,
            "deletable": reason.is_empty(), "reason": reason,
            "group": snapshot.and_then(crate::stage::chat_group),
        }));
        // The probe's File drops here, before reading the next conversation.
    }
    let workspaces = retention::workspace_states(&connection);
    json!({"items": items, "workspaces": workspaces, "unavailable": unavailable, "missing": false})
}

#[cfg(test)]
mod tests;
