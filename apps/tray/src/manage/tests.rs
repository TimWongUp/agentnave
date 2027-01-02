use super::*;
use crate::data::Reader;

#[test]
fn conversation_and_workspace_errors_are_english_in_en_mode() {
    let root = tempfile::tempdir().unwrap();
    crate::preferences::general::with_test_language("en", || {
        let result = rename(root.path(), "named", " ");
        assert_eq!(result["status"], "error");
        let message = result["message"].as_str().unwrap();
        assert!(
            message.contains("single-line title") && message.is_ascii(),
            "{message}"
        );
        let missing = forget(root.path(), "workspace");
        assert_eq!(missing["status"], "missing");
        assert_eq!(missing["message"], "The Workspace no longer exists");
    });
}

#[test]
fn cleanup_rechecks_recent_siblings_before_deleting_old_history() {
    let root = tempfile::tempdir().unwrap();
    for id in ["old", "newly-finished"] {
        fixture(root.path(), id);
        attachment(root.path(), id);
        set(
            root.path(),
            "UPDATE conversations SET created = '2020-01-01T00:00:00Z', manager_session = 's-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' WHERE id = ?1",
            id,
        );
        set(
            root.path(),
            "UPDATE views SET body = json_set(body, '$.summary.updated', '2020-01-01T00:00:00Z') WHERE conversation_id = ?1",
            id,
        );
    }
    let ids = vec!["old".to_owned(), "newly-finished".to_owned()];
    let cutoff = crate::time_format::timestamp("2026-10-01T00:00:00Z").unwrap() / 1_000;
    // A conversation created since the preview preserves the whole workspace.
    assert!(
        cleanup(root.path(), &ids[..1], cutoff)
            .iter()
            .all(|r| r["status"] == "changed")
    );
    set(
        root.path(),
        "UPDATE views SET body = json_set(body, '$.summary.updated', '2026-10-25T00:00:00Z') WHERE conversation_id = ?1",
        "newly-finished",
    );
    assert!(
        cleanup(root.path(), &ids, cutoff)
            .iter()
            .all(|r| r["status"] == "changed")
    );
    assert_eq!(count(root.path(), "conversations", "old"), 1);
    assert_eq!(count(root.path(), "conversations", "newly-finished"), 1);
    set(
        root.path(),
        "DELETE FROM views WHERE conversation_id = ?1",
        "newly-finished",
    );
    assert!(
        cleanup(root.path(), &ids, cutoff)
            .iter()
            .all(|r| r["status"] == "changed")
    );
    set(
        root.path(),
        "UPDATE conversations SET manager_session = NULL WHERE id = ?1",
        "newly-finished",
    );
    let workspace = "s-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    fs::create_dir_all(root.path().join("timelines/old")).unwrap();
    assert_eq!(handoff(root.path(), workspace)["status"], "waiting");
    // A workspace released for another boss keeps its history until someone claims it.
    assert!(
        cleanup(root.path(), &ids[..1], cutoff)
            .iter()
            .all(|r| r["status"] == "changed")
    );
    assert_eq!(count(root.path(), "conversations", "old"), 1);
    set(
        root.path(),
        "UPDATE workspaces SET pending = 0, released = NULL WHERE id = ?1",
        workspace,
    );
    assert!(
        cleanup(root.path(), &ids[..1], cutoff)
            .iter()
            .all(|r| r["status"] == "deleted")
    );
    assert!(!root.path().join("seats/old").exists());
    assert!(root.path().join("seats/newly-finished").is_dir());
    assert!(!root.path().join("attachments/old").exists());
    assert!(!root.path().join("timelines/old").exists());
    assert!(root.path().join("attachments/newly-finished").is_dir());
    assert_eq!(count(root.path(), "message_sections", "old"), 0);
    assert_eq!(count(root.path(), "message_sections", "newly-finished"), 1);
    // The emptied workspace's handoff goes with its last conversation.
    let handoffs: i64 = crate::db::read(root.path())
        .unwrap()
        .unwrap()
        .query_row("SELECT count(*) FROM workspaces", [], |row| row.get(0))
        .unwrap();
    assert_eq!(handoffs, 0);
    assert_eq!(delete(root.path(), "newly-finished")["status"], "deleted");
}

#[test]
fn a_workspace_waiting_for_handoff_is_not_cleaned() {
    let root = tempfile::tempdir().unwrap();
    fixture(root.path(), "held");
    set(
        root.path(),
        "UPDATE conversations SET created = '2020-01-01T00:00:00Z' WHERE id = ?1",
        "held",
    );
    set(
        root.path(),
        "UPDATE views SET body = json_set(body, '$.summary.updated', '2020-01-01T00:00:00Z') WHERE conversation_id = ?1",
        "held",
    );
    let workspace: String = crate::db::read(root.path())
        .unwrap()
        .unwrap()
        .query_row(
            "SELECT manager_session FROM conversations WHERE id = 'held'",
            [],
            |row| row.get(0),
        )
        .unwrap();
    // Released for another boss after the list was loaded, before the cleanup ran.
    set(
        root.path(),
        "INSERT INTO workspaces (id, owner, pending, released) \
         VALUES (?1, ?1, 1, '2020-01-01T00:00:00Z')",
        &workspace,
    );
    let cutoff = crate::time_format::timestamp("2026-10-01T00:00:00Z").unwrap() / 1_000;
    assert_eq!(
        cleanup(root.path(), &["held".to_owned()], cutoff)[0]["status"],
        "changed"
    );
    assert_eq!(count(root.path(), "conversations", "held"), 1);
}

#[test]
fn a_workspace_with_only_a_boss_stays_until_it_is_deleted_itself() {
    let root = tempfile::tempdir().unwrap();
    let only_boss = "s-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    let used = "s-cccccccccccccccccccccccccccccccc";
    fixture(root.path(), "gone");
    set(
        root.path(),
        "UPDATE tasks SET status = 'succeeded' WHERE conversation_id = ?1",
        "gone",
    );
    set(
        root.path(),
        "UPDATE conversations SET manager_session = ?1 WHERE id = 'gone'",
        used,
    );
    for id in [only_boss, used] {
        set(
            root.path(),
            "INSERT INTO workspaces (id, owner, pending, title) VALUES (?1, ?1, 1, '发版')",
            id,
        );
    }
    let rows = || -> Vec<String> {
        crate::db::read(root.path())
            .unwrap()
            .unwrap()
            .prepare("SELECT id FROM workspaces")
            .unwrap()
            .query_map([], |row| row.get(0))
            .unwrap()
            .collect::<rusqlite::Result<_>>()
            .unwrap()
    };

    // Deleting another workspace's last conversation removes that workspace, not this one.
    assert_eq!(delete(root.path(), "gone")["status"], "deleted");
    assert_eq!(rows(), [only_boss]);
    assert_eq!(handoff(root.path(), only_boss)["status"], "waiting");
    assert_eq!(forget(root.path(), only_boss)["status"], "deleted");
    assert!(rows().is_empty());
    assert_eq!(forget(root.path(), only_boss)["status"], "missing");
}

/// A saved conversation with a running task, its view, and an isolated seat's files.
fn fixture(root: &Path, id: &str) {
    crate::db::put(
        root,
        id,
        &json!({"kind": "task", "title": "测试", "tasks": [{"status": "running"}]}),
        &json!({"version": 1, "summary": {"id": id, "title": "测试", "status": "running"},
                "director": {"title": "测试"}}),
    );
    crate::db::write(root).unwrap().unwrap().execute(
        "UPDATE conversations SET manager_session = 's-' || printf('%032x', rowid) WHERE id = ?1", [id]
    ).unwrap();
    let seat = root.join("seats").join(id).join("a");
    fs::create_dir_all(&seat).unwrap();
    fs::write(seat.join("output.txt"), "keep").unwrap();
}

fn set(root: &Path, sql: &str, id: &str) {
    crate::db::write(root)
        .unwrap()
        .unwrap()
        .execute(sql, [id])
        .unwrap();
}

fn attachment(root: &Path, id: &str) -> std::path::PathBuf {
    set(
        root,
        "INSERT INTO message_sections VALUES (?1, ?1 || ':e:0', 'hash', 'derived', '{}', '[]', 3, 1, 0)",
        id,
    );
    let package = root.join("attachments").join(id).join("tag");
    fs::create_dir_all(&package).unwrap();
    fs::write(package.join("INDEX.md"), "summary").unwrap();
    package
}

fn read_only_package(package: &Path) {
    let index = package.join("INDEX.md");
    let mut permissions = fs::metadata(&index).unwrap().permissions();
    permissions.set_readonly(true);
    fs::set_permissions(&index, permissions).unwrap();
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(package, fs::Permissions::from_mode(0o500)).unwrap();
    }
}

#[cfg(unix)]
#[test]
fn cleanup_unlinks_managed_links_and_still_tries_the_other_directory() {
    use std::os::unix::fs::{PermissionsExt, symlink};
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let outside = temp.path().join("outside");
    fs::create_dir(&outside).unwrap();
    let saved = outside.join("keep");
    fs::write(&saved, "external").unwrap();
    fs::set_permissions(&outside, fs::Permissions::from_mode(0o555)).unwrap();
    fixture(&root, "nested");
    let pack = attachment(&root, "nested");
    symlink(&outside, pack.join("link")).unwrap();
    read_only_package(&pack);
    assert_eq!(delete(&root, "nested")["message"], "已删除会话记录");
    assert!(!pack.exists());
    fixture(&root, "unsafe-parent");
    attachment(&root, "unsafe-parent");
    fs::remove_dir_all(root.join("seats")).unwrap();
    symlink(&outside, root.join("seats")).unwrap();
    assert_eq!(
        delete(&root, "unsafe-parent")["message"],
        "已删除会话记录；部分席位文件或附件未能删除"
    );
    assert!(!root.join("attachments/unsafe-parent").exists());
    crate::db::put(&root, "unsafe-target", &json!({}), &json!({}));
    symlink(&outside, root.join("attachments/unsafe-target")).unwrap();
    assert_eq!(delete(&root, "unsafe-target")["status"], "deleted");
    assert!(fs::symlink_metadata(root.join("attachments/unsafe-target")).is_err());
    assert_eq!(fs::read_to_string(&saved).unwrap(), "external");
    assert_eq!(
        fs::metadata(&outside).unwrap().permissions().mode() & 0o777,
        0o555
    );
    fs::set_permissions(&outside, fs::Permissions::from_mode(0o700)).unwrap();
}

fn count(root: &Path, table: &str, id: &str) -> i64 {
    let column = if table == "conversations" {
        "id"
    } else {
        "conversation_id"
    };
    crate::db::read(root)
        .unwrap()
        .unwrap()
        .query_row(
            &format!("SELECT COUNT(*) FROM {table} WHERE {column} = ?1"),
            [id],
            |row| row.get(0),
        )
        .unwrap()
}

/// A process another test spawns may briefly inherit the tray's descriptor until its
/// exec closes it, so allow the same short retry as cleanup itself.
fn take(lock: &File) {
    let mut held = lock.try_lock();
    for _ in 1..ATTEMPTS {
        if !matches!(held, Err(TryLockError::WouldBlock)) {
            break;
        }
        thread::sleep(RETRY);
        held = lock.try_lock();
    }
    held.unwrap();
}

#[test]
fn cleanup_cascades_rows_and_managed_files_and_keeps_lock_inode() {
    let root = tempfile::tempdir().unwrap();
    fixture(root.path(), "idle");
    fs::create_dir_all(root.path().join("timelines/idle")).unwrap();
    let package = attachment(root.path(), "idle");
    read_only_package(&package);
    set(
        root.path(),
        "DELETE FROM tasks WHERE conversation_id = ?1",
        "idle",
    );
    let lock = lock_file(root.path(), "idle").unwrap();
    assert_eq!(delete(root.path(), "idle")["status"], "deleted");
    for table in ["conversations", "tasks", "views", "message_sections"] {
        assert_eq!(count(root.path(), table, "idle"), 0);
    }
    assert!(!root.path().join("seats/idle").exists());
    assert!(!root.path().join("attachments/idle").exists());
    assert!(!root.path().join("timelines/idle").exists());
    // A handle opened before cleanup still excludes a handle opened afterward.
    take(&lock);
    assert!(matches!(
        lock_file(root.path(), "idle").unwrap().try_lock(),
        Err(TryLockError::WouldBlock)
    ));
    drop(lock);
    assert_eq!(delete(root.path(), "idle")["status"], "missing");
    assert_eq!(delete(root.path(), "never")["status"], "missing");
    assert!(!crate::db::lock_path(root.path(), "never").exists());
}

#[test]
fn rename_rewrites_conversation_and_view_under_the_lock() {
    let root = tempfile::tempdir().unwrap();
    fixture(root.path(), "named");
    assert_eq!(
        rename(root.path(), "named", " 新标题 ")["status"],
        "renamed"
    );
    let connection = crate::db::read(root.path()).unwrap().unwrap();
    let (title, rev): (String, i64) = connection
        .query_row(
            "SELECT title, rev FROM conversations WHERE id = 'named'",
            [],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .unwrap();
    assert_eq!((title.as_str(), rev), ("新标题", 2)); // servers reload the new revision
    assert_eq!(count(root.path(), "tasks", "named"), 1); // everything else kept
    let view: String = connection
        .query_row(
            "SELECT body FROM views WHERE conversation_id = 'named'",
            [],
            |row| row.get(0),
        )
        .unwrap();
    let view: Value = serde_json::from_str(&view).unwrap();
    assert_eq!(view["summary"]["title"], "新标题");
    assert_eq!(view["director"]["title"], "新标题");
    assert_eq!(rename(root.path(), "named", "a\nb")["status"], "error");
    assert_eq!(rename(root.path(), "named", " ")["status"], "error");
    assert_eq!(
        rename(root.path(), "named", &"汉".repeat(25))["status"],
        "error"
    );
    assert_eq!(
        rename(root.path(), "named", &"🚀".repeat(25))["status"],
        "error"
    );
    let lock = lock_file(root.path(), "named").unwrap();
    take(&lock);
    assert_eq!(rename(root.path(), "named", "被占用")["status"], "in_use");
    drop(lock);
    assert_eq!(rename(root.path(), "gone", "x")["status"], "missing");
}

#[test]
fn locked_and_pending_records_are_preserved() {
    let root = tempfile::tempdir().unwrap();
    fixture(root.path(), "busy");
    let lock = lock_file(root.path(), "busy").unwrap();
    lock.try_lock().unwrap();
    assert_eq!(delete(root.path(), "busy")["status"], "in_use");
    drop(lock);
    crate::db::put(
        root.path(),
        "busy",
        &json!({"kind": "show", "rounds": [
                {"status": "finished", "seats": [{"review": "pending"}]},
                {"status": "running", "seats": []}]}),
        &json!({"version": 1, "summary": {"id": "busy", "status": "running"}}),
    );
    assert_eq!(delete(root.path(), "busy")["status"], "pending_review");
    assert_eq!(count(root.path(), "conversations", "busy"), 1);
}

#[test]
fn protocol_requires_post_action_and_valid_batch() {
    let root = tempfile::tempdir().unwrap();
    fixture(root.path(), "a1");
    let reader = Reader::new(root.path().to_owned());
    let route = "/app/conversations/delete";
    for method in ["GET", "PUT", "DELETE", "OPTIONS"] {
        assert_eq!(
            reader
                .request(method, route, Some("1"), br#"{"ids":["a1"]}"#)
                .status,
            405
        );
    }
    assert_eq!(
        reader
            .request("POST", route, None, br#"{"ids":["a1"]}"#)
            .status,
        403
    );
    for body in [
        br#"{"ids":["a1","../outside"]}"#.as_slice(),
        b"{}",
        b"invalid",
        br#"{"ids":[]}"#,
        br#"{"ids":["a1"],"updated_before":"yesterday"}"#,
    ] {
        assert_eq!(reader.request("POST", route, Some("1"), body).status, 400);
    }
    assert_eq!(count(root.path(), "conversations", "a1"), 1);
    let response = reader.request("POST", route, Some("1"), br#"{"ids":["a1","gone"]}"#);
    let body: Value = serde_json::from_slice(&response.body).unwrap();
    assert_eq!(body["results"][0]["status"], "deleted");
    assert_eq!(body["results"][1]["status"], "missing");
    assert_eq!(
        reader
            .request("POST", "/manage/state", Some("1"), b"{}")
            .status,
        405
    );
}

#[test]
fn management_lists_conversations_and_probes_locks() {
    let root = tempfile::tempdir().unwrap();
    fixture(root.path(), "stale");
    fixture(root.path(), "busy");
    let lock = lock_file(root.path(), "busy").unwrap();
    lock.try_lock().unwrap();
    let reader = Reader::new(root.path().to_owned());
    let response = reader.respond("/manage/state");
    let payload: Value = serde_json::from_slice(&response.body).unwrap();
    let items = payload["items"].as_array().unwrap();
    let stale = items.iter().find(|v| v["id"] == "stale").unwrap();
    assert_eq!(stale["status"], "interrupted");
    assert_eq!(stale["deletable"], true);
    assert!(stale["updated_ms"].as_i64().is_some());
    let busy = items.iter().find(|v| v["id"] == "busy").unwrap();
    assert_eq!(busy["status"], "running");
    assert_eq!(busy["deletable"], false);
    // A crashed writer's running record is deletable.
    assert_eq!(delete(root.path(), "stale")["status"], "deleted");
    let after = list(root.path(), reader.overview());
    assert_eq!(after["items"].as_array().unwrap().len(), 1);
    let empty = tempfile::tempdir().unwrap();
    assert_eq!(list(empty.path(), Overview::default())["missing"], true);
}

#[test]
fn unreadable_rounds_keep_the_conversation() {
    let root = tempfile::tempdir().unwrap();
    fixture(root.path(), "broken");
    crate::db::write(root.path())
        .unwrap()
        .unwrap()
        .execute(
            "INSERT INTO rounds (id, conversation_id, number, body) \
                 VALUES ('r', 'broken', 1, '{broken')",
            [],
        )
        .unwrap();
    assert_eq!(delete(root.path(), "broken")["status"], "error");
    assert_eq!(count(root.path(), "conversations", "broken"), 1);
}

#[cfg(unix)]
#[test]
fn symlinked_lock_cannot_redirect_cleanup() {
    use std::os::unix::fs::symlink;
    let root = tempfile::tempdir().unwrap();
    fixture(root.path(), "original");
    let target = root.path().join("other.json");
    fs::write(&target, "keep").unwrap();
    let lock = crate::db::lock_path(root.path(), "original");
    fs::create_dir_all(lock.parent().unwrap()).unwrap();
    symlink(&target, &lock).unwrap();
    assert_eq!(delete(root.path(), "original")["status"], "error");
    assert_eq!(count(root.path(), "conversations", "original"), 1);
    assert_eq!(fs::read_to_string(target).unwrap(), "keep");
}

#[cfg(unix)]
#[test]
fn python_flock_excludes_rust_and_cleanup_retries_then_rereads() {
    use std::io::{BufRead, BufReader, Write};
    use std::process::{Command, Stdio};
    let root = tempfile::tempdir().unwrap();
    fixture(root.path(), "python");
    // Any Python 3 works: only the standard library's fcntl and sqlite3 are used, as the
    // servers do.
    let mut child = Command::new("python3")
        .arg("-c")
        .arg(
            r#"
import fcntl, json, pathlib, sqlite3, sys
root = pathlib.Path(sys.argv[1])
with (root / 'locks' / 'python.lock').open('a+b') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    print('locked', flush=True)
    sys.stdin.readline()
    with sqlite3.connect(root / 'agentnave.db') as db:
        db.execute("INSERT INTO rounds (id, conversation_id, number, body) VALUES "
                   "('r', 'python', 1, ?)", (json.dumps({'seats': [{'review': 'pending'}]}),))
"#,
        )
        .arg(root.path())
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    fs::create_dir_all(root.path().join("locks")).unwrap();
    let mut ready = String::new();
    BufReader::new(child.stdout.take().unwrap())
        .read_line(&mut ready)
        .unwrap();
    assert_eq!(ready.trim(), "locked");
    assert_eq!(delete(root.path(), "python")["status"], "in_use");
    assert_eq!(
        cleanup(root.path(), &["python".to_owned()], i64::MAX)[0]["status"],
        "in_use"
    );
    let result = thread::scope(|scope| {
        let deleting = scope.spawn(|| delete(root.path(), "python"));
        thread::sleep(Duration::from_millis(150));
        child.stdin.take().unwrap().write_all(b"release\n").unwrap();
        assert!(child.wait().unwrap().success());
        deleting.join().unwrap()
    });
    assert_eq!(result["status"], "pending_review");
    assert_eq!(count(root.path(), "conversations", "python"), 1);
}

#[test]
fn retention_preview_agrees_with_workspace_cleanup_and_is_read_only() {
    let root = tempfile::tempdir().unwrap();
    let workspace = "s-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    for id in ["old-a", "old-b", "busy", "pending", "recent", "running"] {
        fixture(root.path(), id);
        set(
            root.path(),
            "UPDATE conversations SET created = '2020-01-01T00:00:00Z' WHERE id = ?1",
            id,
        );
        set(
            root.path(),
            "UPDATE views SET body = json_set(body, '$.summary.updated', '2020-01-01T00:00:00Z') WHERE conversation_id = ?1",
            id,
        );
    }
    for id in ["old-a", "old-b"] {
        crate::db::write(root.path())
            .unwrap()
            .unwrap()
            .execute(
                "UPDATE conversations SET manager_session = ?1 WHERE id = ?2",
                [workspace, id],
            )
            .unwrap();
    }
    set(
        root.path(),
        "UPDATE views SET body = json_set(body, '$.summary.updated', '2026-11-03T00:00:00Z') WHERE conversation_id = ?1",
        "recent",
    );
    set(
        root.path(),
        r#"INSERT INTO rounds (id, conversation_id, number, body) VALUES ('r', ?1, 1, '{"status":"finished","seats":[{"review":"pending"}]}')"#,
        "pending",
    );
    let lock = lock_file(root.path(), "busy").unwrap();
    take(&lock);
    let cutoff = crate::time_format::timestamp("2026-10-01T00:00:00Z").unwrap() / 1_000;
    assert_eq!(retention_preview(root.path(), cutoff).unwrap(), 2);
    assert!(!crate::db::lock_path(root.path(), "old-a").exists());
    assert_eq!(count(root.path(), "conversations", "old-a"), 1);
    let ids = vec!["old-a".to_owned(), "old-b".to_owned()];
    assert!(
        cleanup(root.path(), &ids, cutoff)
            .iter()
            .all(|r| r["status"] == "deleted")
    );
    assert_eq!(retention_preview(root.path(), cutoff).unwrap(), 1);
    assert_eq!(
        cleanup(root.path(), &["running".to_owned()], cutoff)[0]["status"],
        "deleted"
    );
    assert_eq!(retention_preview(root.path(), cutoff).unwrap(), 0);
}

#[test]
fn retention_preview_skips_a_corrupt_workspace_and_counts_healthy_ones() {
    for corruption in ["round", "utf8", "deep-json"] {
        let root = tempfile::tempdir().unwrap();
        for id in ["broken-a", "broken-b", "healthy"] {
            fixture(root.path(), id);
            set(
                root.path(),
                "UPDATE conversations SET created = '2020-01-01T00:00:00Z' WHERE id = ?1",
                id,
            );
            set(
                root.path(),
                "UPDATE views SET body = json_set(body, '$.summary.updated', '2020-01-01T00:00:00Z') WHERE conversation_id = ?1",
                id,
            );
        }
        for id in ["broken-a", "broken-b"] {
            set(
                root.path(),
                "UPDATE conversations SET manager_session = 's-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' WHERE id = ?1",
                id,
            );
        }
        match corruption {
            "round" => set(
                root.path(),
                "INSERT INTO rounds (id, conversation_id, number, body) VALUES ('r', ?1, 1, '{broken')",
                "broken-b",
            ),
            "utf8" => set(
                root.path(),
                "UPDATE views SET body = CAST(X'80' AS TEXT) WHERE conversation_id = ?1",
                "broken-b",
            ),
            _ => {
                let body = format!("{}0{}", "[".repeat(10000), "]".repeat(10000));
                crate::db::write(root.path())
                    .unwrap()
                    .unwrap()
                    .execute(
                        "UPDATE views SET body = ?1 WHERE conversation_id = 'broken-b'",
                        [body],
                    )
                    .unwrap();
            }
        }
        let reader = Reader::new(root.path().to_owned());
        let reply = reader.request("GET", "/app/storage/preview?days=30", None, b"");
        assert_eq!(reply.status, 200);
        let payload: Value = serde_json::from_slice(&reply.body).unwrap();
        assert_eq!(payload["workspaces"], 1);
        assert_eq!(count(root.path(), "conversations", "broken-a"), 1);
    }
}

#[cfg(unix)]
#[test]
fn retention_preview_never_opens_a_recent_conversations_lock() {
    use std::os::unix::fs::PermissionsExt;
    let root = tempfile::tempdir().unwrap();
    fixture(root.path(), "recent");
    set(
        root.path(),
        "UPDATE views SET body = json_set(body, '$.summary.updated', '2026-11-03T00:00:00Z') WHERE conversation_id = ?1",
        "recent",
    );
    let path = crate::db::lock_path(root.path(), "recent");
    drop(lock_file(root.path(), "recent").unwrap());
    fs::set_permissions(&path, fs::Permissions::from_mode(0o000)).unwrap();
    let cutoff = crate::time_format::timestamp("2026-10-01T00:00:00Z").unwrap() / 1_000;
    let preview = retention_preview(root.path(), cutoff);
    fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
    assert_eq!(preview.unwrap(), 0);

    // An old conversation whose lock path is a symlink is refused rather than followed.
    fixture(root.path(), "symlinked");
    set(
        root.path(),
        "UPDATE conversations SET created = '2020-01-01T00:00:00Z' WHERE id = ?1",
        "symlinked",
    );
    set(
        root.path(),
        "UPDATE views SET body = json_set(body, '$.summary.updated', '2020-01-01T00:00:00Z') WHERE conversation_id = ?1",
        "symlinked",
    );
    let target = root.path().join("elsewhere");
    fs::write(&target, b"").unwrap();
    let link = crate::db::lock_path(root.path(), "symlinked");
    fs::create_dir_all(link.parent().unwrap()).unwrap();
    std::os::unix::fs::symlink(&target, &link).unwrap();
    assert_eq!(retention_preview(root.path(), cutoff).unwrap(), 0);
}

#[test]
fn retention_preview_preserves_waiting_and_recently_claimed_handoffs() {
    let root = tempfile::tempdir().unwrap();
    fixture(root.path(), "old");
    let workspace = "s-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    set(
        root.path(),
        "UPDATE conversations SET created = '2020-01-01T00:00:00Z', manager_session = 's-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' WHERE id = ?1",
        "old",
    );
    set(
        root.path(),
        "UPDATE views SET body = json_set(body, '$.summary.updated', '2020-01-01T00:00:00Z') WHERE conversation_id = ?1",
        "old",
    );
    let cutoff = crate::time_format::timestamp("2026-10-01T00:00:00Z").unwrap() / 1_000;
    assert_eq!(retention_preview(root.path(), cutoff).unwrap(), 1);
    assert_eq!(handoff(root.path(), workspace)["status"], "waiting");
    set(
        root.path(),
        "UPDATE workspaces SET note = 'new note' WHERE id = ?1",
        workspace,
    );
    assert_eq!(retention_preview(root.path(), cutoff).unwrap(), 0);
    let reader = Reader::new(root.path().to_owned());
    let reply = reader.request("GET", "/app/storage/preview?days=30", None, b"");
    assert_eq!(reply.status, 200);
    let payload: Value = serde_json::from_slice(&reply.body).unwrap();
    assert_eq!(payload["workspaces"], 0);

    // Recent release or recent link claim keeps the source workspace past cutoff (ADR-0099).
    let target = "s-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    let connection = crate::db::write(root.path()).unwrap().unwrap();
    connection
        .execute(
            "UPDATE workspaces SET pending = 0 WHERE id = ?1",
            [workspace],
        )
        .unwrap();
    connection
        .execute(
            "INSERT INTO workspace_links (source_workspace, target_boss, target_workspace, target_host, claimed_at) \
             VALUES (?1, ?2, ?2, 'codex', '2026-10-15T00:00:00Z')",
            [workspace, target],
        )
        .unwrap();
    assert_eq!(retention_preview(root.path(), cutoff).unwrap(), 0);
    connection
        .execute(
            "UPDATE workspaces SET released = '2026-09-01T00:00:00Z' WHERE id = ?1",
            [workspace],
        )
        .unwrap();
    assert_eq!(retention_preview(root.path(), cutoff).unwrap(), 0);
    assert_eq!(
        cleanup(root.path(), &["old".to_owned()], cutoff)[0]["status"],
        "changed"
    );

    // Once released and claimed_at are both older than cutoff, cleanup and preview include it.
    connection
        .execute(
            "UPDATE workspace_links SET claimed_at = '2026-09-15T00:00:00Z' WHERE source_workspace = ?1",
            [workspace],
        )
        .unwrap();
    assert_eq!(retention_preview(root.path(), cutoff).unwrap(), 1);
    drop(connection);
    assert_eq!(
        cleanup(root.path(), &["old".to_owned()], cutoff)[0]["status"],
        "deleted"
    );
}

#[test]
fn claimed_empty_workspaces_expire_by_cutoff_while_pending_ones_stay_until_90d() {
    let root = tempfile::tempdir().unwrap();
    fixture(root.path(), "target-conv");
    let target = "s-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    let empty_claimed = "s-cccccccccccccccccccccccccccccccc";
    let empty_pending = "s-dddddddddddddddddddddddddddddddd";
    let connection = crate::db::write(root.path()).unwrap().unwrap();
    connection
        .execute(
            "UPDATE conversations SET created = '2026-11-01T00:00:00Z', manager_session = ?1 WHERE id = 'target-conv'",
            [target],
        )
        .unwrap();
    connection
        .execute(
            "UPDATE views SET body = json_set(body, '$.summary.updated', '2026-11-01T00:00:00Z') WHERE conversation_id = 'target-conv'",
            [],
        )
        .unwrap();
    connection
        .execute(
            "INSERT INTO workspaces (id, owner, owner_host, pending, note, released, title, cwd) VALUES \
             (?1, ?1, 'claude', 0, 'claimed', '2026-09-01T00:00:00Z', 'Old Claimed', '/tmp'), \
             (?2, ?2, 'claude', 1, 'waiting', '2026-09-01T00:00:00Z', 'Still Pending', '/tmp')",
            [empty_claimed, empty_pending],
        )
        .unwrap();
    connection
        .execute(
            "INSERT INTO workspace_links (source_workspace, target_boss, target_workspace, target_host, claimed_at) \
             VALUES (?1, ?2, ?2, 'codex', '2026-10-15T00:00:00Z')",
            [empty_claimed, target],
        )
        .unwrap();

    let cutoff = crate::time_format::timestamp("2026-10-01T00:00:00Z").unwrap() / 1_000;
    assert_eq!(retention_preview(root.path(), cutoff).unwrap(), 0);
    assert_eq!(
        forget_before(root.path(), empty_claimed, cutoff)["status"],
        "changed"
    );

    connection
        .execute(
            "UPDATE workspace_links SET claimed_at = '2026-09-15T00:00:00Z' WHERE source_workspace = ?1",
            [empty_claimed],
        )
        .unwrap();
    assert_eq!(retention_preview(root.path(), cutoff).unwrap(), 1);
    let overview = Reader::new(root.path().to_owned()).overview();
    let listed = list(root.path(), overview);
    let states = listed["workspaces"].as_array().unwrap();
    let claimed_state = states.iter().find(|w| w["id"] == empty_claimed).unwrap();
    assert_eq!(claimed_state["empty_claimed"], true);
    let pending_state = states.iter().find(|w| w["id"] == empty_pending).unwrap();
    assert_eq!(pending_state["pending"], true);
    assert_eq!(pending_state["empty_claimed"], false);

    assert_eq!(
        forget_before(root.path(), empty_claimed, cutoff)["status"],
        "deleted"
    );
    assert_eq!(
        forget_before(root.path(), empty_pending, cutoff)["status"],
        "missing"
    );
    // Source empty_claimed is gone, target remains, so link survives until target is deleted too.
    assert_eq!(
        connection
            .query_row(
                "SELECT count(*) FROM workspace_links WHERE source_workspace = ?1",
                [empty_claimed],
                |r| r.get::<_, i64>(0),
            )
            .unwrap(),
        1
    );
    drop(connection);
    assert_eq!(delete(root.path(), "target-conv")["status"], "deleted");
    let conn2 = crate::db::read(root.path()).unwrap().unwrap();
    assert_eq!(
        conn2
            .query_row("SELECT count(*) FROM workspace_links", [], |r| r
                .get::<_, i64>(0))
            .unwrap(),
        0
    );
}

#[test]
fn claimed_empty_bot_room_workspace_is_exempt_from_retention_preview() {
    let root = tempfile::tempdir().unwrap();
    fixture(root.path(), "target-conv");
    let target = "s-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    let empty_bot_room = "s-eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee";
    let connection = crate::db::write(root.path()).unwrap().unwrap();
    connection
        .execute(
            "UPDATE conversations SET created = '2026-11-01T00:00:00Z', manager_session = ?1 WHERE id = 'target-conv'",
            [target],
        )
        .unwrap();
    connection
        .execute(
            "UPDATE views SET body = json_set(body, '$.summary.updated', '2026-11-01T00:00:00Z') WHERE conversation_id = 'target-conv'",
            [],
        )
        .unwrap();
    connection
        .execute(
            "INSERT INTO workspaces (id, owner, owner_host, pending, note, released, title, cwd) VALUES \
             (?1, ?1, 'bot-room', 0, 'claimed', '2026-09-01T00:00:00Z', 'Bot Room WS', '/tmp')",
            [empty_bot_room],
        )
        .unwrap();
    connection
        .execute(
            "INSERT INTO workspace_links (source_workspace, target_boss, target_workspace, target_host, claimed_at) \
             VALUES (?1, ?2, ?2, 'codex', '2026-09-15T00:00:00Z')",
            [empty_bot_room, target],
        )
        .unwrap();
    let cutoff = crate::time_format::timestamp("2026-10-01T00:00:00Z").unwrap() / 1_000;
    assert_eq!(retention_preview(root.path(), cutoff).unwrap(), 0);
}

#[test]
fn cancel_handoff_keeps_notes_until_claimed_and_refuses_non_pending_or_boss_only() {
    let root = tempfile::tempdir().unwrap();
    fixture(root.path(), "conv");
    let workspace = "s-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    set(
        root.path(),
        "UPDATE conversations SET manager_session = 's-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' WHERE id = ?1",
        "conv",
    );
    let reader = Reader::new(root.path().to_owned());
    let post = |path: &str, group: &str| -> Value {
        let body = serde_json::to_vec(&json!({"group": group})).unwrap();
        let reply = reader.request("POST", path, Some("1"), &body);
        assert_eq!(reply.status, 200);
        serde_json::from_slice(&reply.body).unwrap()
    };
    let row = |id: &str| -> (i64, Option<String>, Option<String>) {
        crate::db::read(root.path())
            .unwrap()
            .unwrap()
            .query_row(
                "SELECT pending, note, released FROM workspaces WHERE id = ?1",
                [id],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .unwrap()
    };

    assert_eq!(
        post("/app/workspaces/cancel-handoff", workspace)["status"],
        "not_pending"
    );
    assert_eq!(
        post("/app/workspaces/handoff", workspace)["status"],
        "waiting"
    );
    set(
        root.path(),
        "UPDATE workspaces SET note = 'keep me' WHERE id = ?1",
        workspace,
    );
    assert_eq!(
        post("/app/workspaces/handoff", workspace)["status"],
        "waiting"
    );
    assert_eq!(row(workspace).1.as_deref(), Some("keep me"));

    assert_eq!(
        post("/app/workspaces/cancel-handoff", workspace)["status"],
        "cancelled"
    );
    assert_eq!(row(workspace), (0, Some("keep me".to_owned()), None));
    assert_eq!(
        post("/app/workspaces/cancel-handoff", workspace)["status"],
        "not_pending"
    );

    assert_eq!(
        post("/app/workspaces/handoff", workspace)["status"],
        "waiting"
    );
    let (pending, note, released) = row(workspace);
    assert_eq!((pending, note.as_deref()), (1, Some("keep me")));
    assert!(released.is_some());

    set(
        root.path(),
        "UPDATE workspaces SET pending = 0, owner = 's-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb' WHERE id = ?1",
        workspace,
    );
    assert_eq!(
        post("/app/workspaces/cancel-handoff", workspace)["status"],
        "not_pending"
    );
    assert_eq!(
        post("/app/workspaces/handoff", workspace)["status"],
        "waiting"
    );
    assert_eq!(row(workspace).1, None);

    let boss_only = "s-cccccccccccccccccccccccccccccccc";
    crate::db::write(root.path())
        .unwrap()
        .unwrap()
        .execute(
            "INSERT INTO workspaces (id, owner, owner_host, pending, note, released, title, cwd) \
             VALUES (?1, ?1, 'claude', 1, 'solo', '2026-11-14T00:00:00Z', 'Solo', '/tmp')",
            [boss_only],
        )
        .unwrap();
    assert_eq!(
        post("/app/workspaces/cancel-handoff", boss_only)["status"],
        "only_boss"
    );
    assert_eq!(row(boss_only).0, 1);

    // Closing it by hand keeps the row and its note, and handing off again takes the mark back.
    let marks = || -> i64 {
        crate::db::read(root.path())
            .unwrap()
            .unwrap()
            .query_row(
                "SELECT count(*) FROM workspace_links WHERE source_workspace = ?1 \
                 AND target_boss = ?2 AND target_workspace IS NULL",
                [boss_only, MARKED_BY_USER],
                |r| r.get(0),
            )
            .unwrap()
    };
    let mark = || post("/app/workspaces/mark-taken-over", boss_only)["status"].clone();
    assert_eq!(mark(), "marked");
    // The release time stays: without conversations it is what dates the workspace in the list.
    assert_eq!(
        row(boss_only),
        (
            0,
            Some("solo".to_owned()),
            Some("2026-11-14T00:00:00Z".to_owned())
        )
    );
    assert_eq!(marks(), 1);
    assert_eq!(mark(), "not_pending");
    forget_emptied(&crate::db::write(root.path()).unwrap().unwrap(), None).unwrap();
    assert_eq!(row(boss_only).1.as_deref(), Some("solo"));
    assert_eq!(
        post("/app/workspaces/handoff", boss_only)["status"],
        "waiting"
    );
    assert_eq!(row(boss_only).1.as_deref(), Some("solo"));
    assert_eq!(marks(), 0);
}

#[test]
fn retention_preview_skips_unreadable_owners_and_ids_without_losing_healthy_counts() {
    for column in ["manager_session", "id"] {
        let root = tempfile::tempdir().unwrap();
        for id in ["broken", "healthy"] {
            fixture(root.path(), id);
            set(
                root.path(),
                "UPDATE conversations SET created = '2020-01-01T00:00:00Z' WHERE id = ?1",
                id,
            );
            set(
                root.path(),
                "UPDATE views SET body = json_set(body, '$.summary.updated', '2020-01-01T00:00:00Z') WHERE conversation_id = ?1",
                id,
            );
        }
        let connection = crate::db::write(root.path()).unwrap().unwrap();
        // Simulate corrupt stored text, including an ID that normal writers cannot produce.
        connection
            .pragma_update(None, "foreign_keys", false)
            .unwrap();
        connection
            .execute(
                &format!(
                    "UPDATE conversations SET {column} = CAST(X'80' AS TEXT) WHERE id = 'broken'"
                ),
                [],
            )
            .unwrap();
        let reader = Reader::new(root.path().to_owned());
        let reply = reader.request("GET", "/app/storage/preview?days=30", None, b"");
        assert_eq!(reply.status, 200, "{column}");
        let payload: Value = serde_json::from_slice(&reply.body).unwrap();
        assert_eq!(payload["workspaces"], 1, "{column}");
        assert_eq!(count(root.path(), "conversations", "healthy"), 1);
    }
}

/// A rename the App made is remembered in the App's own config, a failed one is not, and nothing
/// of it reaches the service's database beyond the title itself.
#[test]
fn an_app_rename_is_marked_in_the_tray_config_only_when_it_succeeds() {
    let root = tempfile::tempdir().unwrap();
    let config = tempfile::tempdir().unwrap();
    fixture(root.path(), "named");
    let rename_request = |id: &str, title: &str| {
        let body = json!({"id": id, "title": title}).to_string();
        request(
            root.path(),
            config.path(),
            "POST",
            "/app/conversations/rename",
            Some("1"),
            body.as_bytes(),
        )
    };
    assert_eq!(rename_request("gone", "x").status, 200);
    assert!(renamed::list(config.path()).is_empty());
    assert_eq!(rename_request("named", " ").status, 200);
    assert!(renamed::list(config.path()).is_empty());
    assert_eq!(rename_request("named", "新标题").status, 200);
    assert_eq!(
        renamed::list(config.path()).into_iter().collect::<Vec<_>>(),
        ["named"]
    );
    // Marking again keeps one entry.
    renamed::mark(config.path(), "named").unwrap();
    assert_eq!(renamed::list(config.path()).len(), 1);
}

#[test]
fn delete_and_forget_report_error_when_mail_db_schema_is_unsupported() {
    let root = tempfile::tempdir().unwrap();
    fixture(root.path(), "future-del");
    set(
        root.path(),
        "DELETE FROM tasks WHERE conversation_id = ?1",
        "future-del",
    );
    let mail_db = Connection::open(root.path().join("mail.db")).unwrap();
    mail_db.execute_batch("PRAGMA user_version = 2;").unwrap();
    drop(mail_db);

    let del_res = delete(root.path(), "future-del");
    assert_eq!(del_res["status"], "error");
    assert!(
        del_res["message"]
            .as_str()
            .unwrap_or("")
            .contains("协作记录清理失败")
    );

    let ws_id = "s-dddddddddddddddddddddddddddddddd";
    crate::db::write(root.path())
        .unwrap()
        .unwrap()
        .execute(
            "INSERT INTO workspaces (id, owner, owner_host, pending, note, released, title, cwd) \
             VALUES (?1, ?1, 'claude', 0, '', '', 'Future', '/tmp')",
            [ws_id],
        )
        .unwrap();
    let forget_res = forget(root.path(), ws_id);
    assert_eq!(forget_res["status"], "error");
    assert!(
        forget_res["message"]
            .as_str()
            .unwrap_or("")
            .contains("协作记录清理失败")
    );
}
