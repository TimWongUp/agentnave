use super::*;
use crate::data::Reader;
use rusqlite::Connection;
use std::fs;

mod cleanup;

#[test]
fn isolated_directory_errors_are_english_in_en_mode() {
    let root = tempfile::tempdir().unwrap();
    crate::preferences::general::with_test_language("en", || {
        let error = leases::has_active_leases(root.path(), "bad/id").unwrap_err();
        assert_eq!(error, "Invalid Isolated directory ID: bad/id");
        let result = release::inspect(root.path(), "wt-123456789abc", "workspace");
        assert_eq!(result["status"], "not_found");
        assert_eq!(result["message"], "The Isolated directory no longer exists");
        assert!(result.to_string().is_ascii(), "{result}");
    });
}

fn registry(root: &Path, rows: &[(&str, &str, &str, &str)]) {
    let connection = Connection::open(root.join(store::NAME)).unwrap();
    connection
        .execute_batch(
            "CREATE TABLE isolated_dirs (id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, \
             machine_id TEXT NOT NULL DEFAULT 'local', repo_common_dir TEXT NOT NULL DEFAULT '', \
             repo_identity TEXT NOT NULL DEFAULT '', main_root TEXT NOT NULL DEFAULT '', \
             worktree_path TEXT NOT NULL UNIQUE, worktree_git_dir TEXT, \
             execution_cwd TEXT NOT NULL DEFAULT '', branch_ref TEXT NOT NULL, \
             base_oid TEXT NOT NULL DEFAULT '', state TEXT NOT NULL, phase TEXT NOT NULL DEFAULT '', \
             usage_generation INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT '', \
             updated_at TEXT NOT NULL DEFAULT '', attention TEXT, confirmation_digest TEXT, \
             delete_oid TEXT); PRAGMA user_version = 1;",
        )
        .unwrap();
    for (index, (workspace, path, branch, state)) in rows.iter().enumerate() {
        connection
            .execute(
                "INSERT INTO isolated_dirs (id, workspace_id, worktree_path, branch_ref, state) \
                 VALUES (?1, ?2, ?3, ?4, ?5)",
                rusqlite::params![format!("wt-{index:012x}"), workspace, path, branch, state],
            )
            .unwrap();
    }
}

#[test]
fn reads_registered_directories_and_skips_unfinished_ones() {
    let root = tempfile::tempdir().unwrap();
    assert!(read(root.path()).is_empty());
    registry(
        root.path(),
        &[
            ("w", "/r/a", "refs/heads/agentnave/a", "ready"),
            ("w", "/r/b", "refs/heads/agentnave/b", "creating"),
            ("w", "/r/c", "refs/heads/agentnave/c", "needs_attention"),
        ],
    );
    let dirs = read(root.path());
    assert_eq!(dirs.len(), 2);
    assert_eq!(dirs[0].branch, "agentnave/a");
    assert!(dirs[0].ready && !dirs[1].ready);
    // A registry of another version is not guessed at.
    Connection::open(root.path().join(store::NAME))
        .unwrap()
        .execute_batch("PRAGMA user_version = 2;")
        .unwrap();
    assert!(read(root.path()).is_empty());
    fs::write(root.path().join(store::NAME), b"not a database").unwrap();
    assert!(read(root.path()).is_empty());
}

#[test]
fn a_directory_is_in_use_only_while_a_running_call_works_inside_it() {
    let dir = |path: &str, ready| Dir {
        workspace: "w".into(),
        path: path.into(),
        branch: "agentnave/x".into(),
        ready,
        collapsed: false,
        attention: None,
        id: path.into(),
        created: String::new(),
    };
    let dirs = [
        dir("/r/a", true),
        dir("/r/b", true),
        dir("/r/c", false),
        dir("/r/ab", true),
    ];
    let running = vec!["/r/a/sub".to_owned(), "/r/c".to_owned()];
    let items = classify(&dirs, "w", &running, &[]);
    let status = |path: &str| items.iter().find(|i| i["path"] == path).unwrap()["status"].clone();
    assert_eq!(status("/r/a"), "using");
    assert_eq!(status("/r/b"), "idle");
    assert_eq!(status("/r/c"), "unfinished");
    assert_eq!(status("/r/ab"), "idle");
    assert_eq!(items[3]["status"], "using");
    assert!(classify(&dirs, "other", &running, &[]).is_empty());
}

#[test]
fn the_builder_is_found_by_the_registered_id() {
    let dir = Dir {
        workspace: "w".into(),
        path: "/r/a".into(),
        branch: "agentnave/a".into(),
        ready: true,
        collapsed: false,
        attention: None,
        id: "wt-1".into(),
        created: "2026-11-12T00:00:00+00:00".into(),
    };
    let builder = Builder {
        id: "wt-1".into(),
        path: String::new(),
        desk: "thread:x".into(),
        text: "修登录".into(),
    };
    let items = classify(&[dir], "w", &[], &[builder]);
    assert_eq!(items[0]["task"]["text"], "修登录");
}

/// The resolved path as the service records it: no Windows verbatim prefix, which git rejects.
fn real(path: &Path) -> std::path::PathBuf {
    let path = path.canonicalize().unwrap();
    #[cfg(windows)]
    if let Some(rest) = path.to_str().and_then(|text| text.strip_prefix(r"\\?\")) {
        return std::path::PathBuf::from(rest);
    }
    path
}

fn git_cmd(cwd: &Path, args: &[&str]) -> String {
    git::run_test_git(cwd, args)
}

struct RepoFixture {
    _temp: tempfile::TempDir,
    root: std::path::PathBuf,
    main_root: std::path::PathBuf,
    common_dir: std::path::PathBuf,
    wt_path: std::path::PathBuf,
    id: String,
    branch_ref: String,
    workspace: String,
}

fn setup_worktree_fixture(id: &str) -> RepoFixture {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    fs::create_dir_all(&root).unwrap();
    let repo_dir = temp.path().join("repo");
    fs::create_dir_all(&repo_dir).unwrap();
    git_cmd(&repo_dir, &["init", "-b", "main"]);
    fs::write(repo_dir.join(".gitignore"), "ignored/\n").unwrap();
    fs::write(repo_dir.join("README.md"), "hello\n").unwrap();
    git_cmd(&repo_dir, &["add", ".gitignore", "README.md"]);
    git_cmd(&repo_dir, &["commit", "-m", "initial"]);
    let main_root = real(&repo_dir);
    let common_dir = real(&std::path::PathBuf::from(git_cmd(
        &main_root,
        &["rev-parse", "--path-format=absolute", "--git-common-dir"],
    )));
    let base_oid = git_cmd(&main_root, &["rev-parse", "HEAD"]);
    let branch_name = format!("agentnave/{id}");
    let branch_ref = format!("refs/heads/{branch_name}");
    let wt_path = main_root.join(".agentnave-worktrees").join(id);
    fs::create_dir_all(wt_path.parent().unwrap()).unwrap();
    git_cmd(
        &main_root,
        &[
            "worktree",
            "add",
            "-b",
            &branch_name,
            wt_path.to_str().unwrap(),
            &base_oid,
        ],
    );
    let wt_path = real(&wt_path);
    let wt_git_dir = git_cmd(
        &wt_path,
        &["rev-parse", "--path-format=absolute", "--git-dir"],
    );
    let workspace = "s-0123456789abcdef0123456789abcdef".to_owned();
    let conn = rusqlite::Connection::open(root.join(store::NAME)).unwrap();
    conn.execute_batch(
        "CREATE TABLE IF NOT EXISTS isolated_dirs (
            id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, machine_id TEXT NOT NULL,
            repo_common_dir TEXT NOT NULL, repo_identity TEXT NOT NULL, main_root TEXT NOT NULL,
            worktree_path TEXT NOT NULL UNIQUE, worktree_git_dir TEXT, execution_cwd TEXT NOT NULL,
            branch_ref TEXT NOT NULL, base_oid TEXT NOT NULL, state TEXT NOT NULL,
            phase TEXT NOT NULL, usage_generation INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            attention TEXT, confirmation_digest TEXT, delete_oid TEXT
        ); PRAGMA user_version = 1;",
    )
    .unwrap();
    conn.execute(
        "INSERT INTO isolated_dirs (
            id, workspace_id, machine_id, repo_common_dir, repo_identity, main_root,
            worktree_path, worktree_git_dir, execution_cwd, branch_ref, base_oid,
            state, phase, usage_generation, created_at, updated_at
        ) VALUES (?1, ?2, 'local', ?3, ?3, ?4, ?5, ?6, ?5, ?7, ?8, 'ready', 'ready', 1, '2026-11-16T00:00:00Z', '2026-11-16T00:00:00Z')",
        rusqlite::params![
            id,
            workspace,
            common_dir.to_str().unwrap(),
            main_root.to_str().unwrap(),
            wt_path.to_str().unwrap(),
            wt_git_dir,
            branch_ref,
            base_oid,
        ],
    )
    .unwrap();
    RepoFixture {
        _temp: temp,
        root,
        main_root,
        common_dir,
        wt_path,
        id: id.to_owned(),
        branch_ref,
        workspace,
    }
}

fn post(reader: &Reader, path: &str, body: Value) -> Value {
    let resp = reader.request("POST", path, Some("1"), body.to_string().as_bytes());
    assert_eq!(
        resp.status,
        200,
        "{path}: {}",
        String::from_utf8_lossy(&resp.body)
    );
    serde_json::from_slice(&resp.body).unwrap()
}

#[test]
fn clean_isolated_directory_is_deleted_along_with_branch_ignored_files_and_registry() {
    let fx = setup_worktree_fixture("wt-0123456789ab");
    // Put an ignored file inside the worktree and configure a hook that must never execute.
    fs::create_dir_all(fx.wt_path.join("ignored")).unwrap();
    fs::write(fx.wt_path.join("ignored/cache.bin"), b"cache").unwrap();
    let hooks_dir = fx.main_root.join(".evil-hooks");
    fs::create_dir_all(&hooks_dir).unwrap();
    let marker = fx.main_root.join("hook-ran.txt");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let hook = hooks_dir.join("post-checkout");
        fs::write(&hook, format!("#!/bin/sh\ntouch {}\n", marker.display())).unwrap();
        fs::set_permissions(&hook, fs::Permissions::from_mode(0o755)).unwrap();
    }
    git_cmd(
        &fx.main_root,
        &["config", "core.hooksPath", hooks_dir.to_str().unwrap()],
    );

    let reader = Reader::new(fx.root.clone());
    let inspected = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(inspected["status"], "confirm");
    assert_eq!(inspected["uncommitted"], false);
    assert_eq!(inspected["unique_commits"], false);
    let token = inspected["confirmation"].as_str().unwrap().to_owned();

    let deleted = post(
        &reader,
        "/app/isolated/delete",
        json!({"id": fx.id, "workspace": fx.workspace, "confirmation": token}),
    );
    assert_eq!(deleted["status"], "deleted");
    assert!(!fx.wt_path.exists());
    assert!(!marker.exists(), "repo hooks must never run");
    assert!(read(&fx.root).is_empty());
    let check_ref = git::git_command()
        .arg("-C")
        .arg(&fx.main_root)
        .args(["show-ref", "--verify", "--quiet", &fx.branch_ref])
        .status()
        .unwrap();
    assert!(!check_ref.success(), "managed branch should be deleted");
}

#[test]
fn active_lease_blocks_deletion_and_marks_card_using_while_unfinished_can_retry() {
    let fx = setup_worktree_fixture("wt-abcdef012345");
    let lease_dir = fx.common_dir.join("agentnave/leases").join(&fx.id);
    fs::create_dir_all(&lease_dir).unwrap();
    let lease_path = lease_dir.join("active.lock");
    let lease_file = fs::OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(&lease_path)
        .unwrap();
    lease_file.try_lock().unwrap();

    let dirs = read(&fx.root);
    assert_eq!(dirs.len(), 1);
    let items = classify(
        &dirs,
        &fx.workspace,
        &[fx.wt_path.to_string_lossy().into_owned()],
        &[],
    );
    assert_eq!(items[0]["status"], "using");
    assert_eq!(items[0]["in_use"], true);

    let reader = Reader::new(fx.root.clone());
    let inspected = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(inspected["status"], "in_use");
    let deleted = post(
        &reader,
        "/app/isolated/delete",
        json!({"id": fx.id, "workspace": fx.workspace, "confirmation": "any"}),
    );
    assert_eq!(deleted["status"], "in_use");
    assert!(fx.wt_path.exists());

    // Release lease and simulate a previous interrupted deletion left in needs_attention.
    drop(lease_file);
    fs::remove_file(&lease_path).unwrap();
    let tip = git_cmd(&fx.wt_path, &["rev-parse", "HEAD"]);
    Connection::open(fx.root.join(store::NAME))
        .unwrap()
        .execute(
            "UPDATE isolated_dirs SET state = 'needs_attention', attention = 'prev fail', delete_oid = ?1 WHERE id = ?2",
            rusqlite::params![tip, fx.id],
        )
        .unwrap();
    let inspected = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(inspected["status"], "confirm");
    assert_eq!(inspected["attention"], "prev fail");
    let deleted = post(
        &reader,
        "/app/isolated/delete",
        json!({
            "id": fx.id,
            "workspace": fx.workspace,
            "confirmation": inspected["confirmation"],
        }),
    );
    assert_eq!(deleted["status"], "deleted");
    assert!(!fx.wt_path.exists());
    assert!(read(&fx.root).is_empty());
}

#[test]
fn uncommitted_and_unmerged_changes_require_matching_confirmation_token() {
    let fx = setup_worktree_fixture("wt-112233445566");
    fs::write(fx.wt_path.join("README.md"), "committed change\n").unwrap();
    git_cmd(&fx.wt_path, &["add", "README.md"]);
    git_cmd(&fx.wt_path, &["commit", "-m", "feat: unmerged work"]);
    fs::write(fx.wt_path.join("dirty.txt"), "uncommitted\n").unwrap();

    let reader = Reader::new(fx.root.clone());
    let inspected = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(inspected["status"], "confirm");
    assert_eq!(inspected["uncommitted"], true);
    assert_eq!(inspected["unique_commits"], true);
    assert!(
        inspected["uncommitted_files"]
            .as_array()
            .unwrap()
            .iter()
            .any(|v| v == "dirty.txt")
    );
    assert!(
        inspected["unmerged_commits"]
            .as_array()
            .unwrap()
            .iter()
            .any(|v| v.as_str().unwrap().contains("feat: unmerged work"))
    );

    // Mutate worktree after inspection: old token must be rejected and return fresh confirmation.
    fs::write(fx.wt_path.join("extra.txt"), "changed later\n").unwrap();
    let stale = post(
        &reader,
        "/app/isolated/delete",
        json!({
            "id": fx.id,
            "workspace": fx.workspace,
            "confirmation": inspected["confirmation"],
        }),
    );
    assert_eq!(stale["status"], "confirmation_required");
    assert!(fx.wt_path.exists());

    let deleted = post(
        &reader,
        "/app/isolated/delete",
        json!({
            "id": fx.id,
            "workspace": fx.workspace,
            "confirmation": stale["confirmation"],
        }),
    );
    assert_eq!(deleted["status"], "deleted");
    assert!(!fx.wt_path.exists());
    assert!(read(&fx.root).is_empty());
}

#[test]
fn symref_managed_branch_to_main_keeps_main_and_tampered_branch_ref_is_blocked() {
    let fx = setup_worktree_fixture("wt-778899aabbcc");
    // Turn the managed branch into a symbolic ref pointing to refs/heads/main
    // and break the worktree link so inspect takes the orphan deletion path
    // down to remove_managed_branch (`git update-ref --no-deref -d`).
    git_cmd(
        &fx.main_root,
        &["symbolic-ref", &fx.branch_ref, "refs/heads/main"],
    );
    fs::remove_file(fx.wt_path.join(".git")).unwrap();

    let reader = Reader::new(fx.root.clone());
    let inspected = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(inspected["status"], "confirm");

    let deleted = post(
        &reader,
        "/app/isolated/delete",
        json!({
            "id": fx.id,
            "workspace": fx.workspace,
            "confirmation": inspected["confirmation"],
        }),
    );
    assert_eq!(deleted["status"], "deleted");
    assert!(!fx.wt_path.exists());
    let main_exists = git::git_command()
        .arg("-C")
        .arg(&fx.main_root)
        .args(["show-ref", "--verify", "--quiet", "refs/heads/main"])
        .status()
        .unwrap();
    assert!(main_exists.success(), "refs/heads/main must still exist");
    let managed_exists = git::git_command()
        .arg("-C")
        .arg(&fx.main_root)
        .args(["show-ref", "--verify", "--quiet", &fx.branch_ref])
        .status()
        .unwrap();
    assert!(!managed_exists.success(), "managed symref must be deleted");

    // A tampered branch_ref in worktrees.db must be blocked at inspect time.
    let fx2 = setup_worktree_fixture("wt-ccddee001122");
    Connection::open(fx2.root.join(store::NAME))
        .unwrap()
        .execute(
            "UPDATE isolated_dirs SET branch_ref = 'refs/heads/main' WHERE id = ?1",
            [&fx2.id],
        )
        .unwrap();
    let reader2 = Reader::new(fx2.root.clone());
    let blocked = post(
        &reader2,
        "/app/isolated/inspect",
        json!({"id": fx2.id, "workspace": fx2.workspace}),
    );
    assert_eq!(blocked["status"], "blocked");
}

#[test]
fn rollback_checks_container_prunes_missing_dir_and_blocks_deleting_without_oid() {
    // 1) deleting without delete_oid is blocked (not offered as rollback_only).
    let fx = setup_worktree_fixture("wt-001122334455");
    Connection::open(fx.root.join(store::NAME))
        .unwrap()
        .execute(
            "UPDATE isolated_dirs SET state = 'deleting', delete_oid = NULL WHERE id = ?1",
            [&fx.id],
        )
        .unwrap();
    let reader = Reader::new(fx.root.clone());
    let blocked = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(blocked["status"], "blocked");

    // 2) needs_attention without delete_oid pointing outside .agentnave-worktrees/<id> refuses removal.
    let other_wt = fx.main_root.parent().unwrap().join("other-linked");
    git_cmd(
        &fx.main_root,
        &[
            "worktree",
            "add",
            "-b",
            "other-branch",
            other_wt.to_str().unwrap(),
        ],
    );
    let other_wt_real = real(&other_wt);
    Connection::open(fx.root.join(store::NAME))
        .unwrap()
        .execute(
            "UPDATE isolated_dirs SET state = 'needs_attention', delete_oid = NULL, worktree_path = ?1 WHERE id = ?2",
            rusqlite::params![other_wt_real.to_str().unwrap(), fx.id],
        )
        .unwrap();
    let inspected = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(inspected["status"], "confirm");
    assert_eq!(inspected["rollback_only"], true);
    let refused = post(
        &reader,
        "/app/isolated/delete",
        json!({
            "id": fx.id,
            "workspace": fx.workspace,
            "confirmation": inspected["confirmation"],
        }),
    );
    assert_eq!(refused["status"], "needs_attention");
    assert!(
        other_wt_real.is_dir(),
        "unrelated worktree must not be removed"
    );

    // 3) needs_attention without delete_oid whose dir is missing on disk prunes stale git registration and deletes branch.
    let fx3 = setup_worktree_fixture("wt-556677889900");
    fs::remove_dir_all(&fx3.wt_path).unwrap();
    Connection::open(fx3.root.join(store::NAME))
        .unwrap()
        .execute(
            "UPDATE isolated_dirs SET state = 'needs_attention', delete_oid = NULL WHERE id = ?1",
            [&fx3.id],
        )
        .unwrap();
    let reader3 = Reader::new(fx3.root.clone());
    let inspected3 = post(
        &reader3,
        "/app/isolated/inspect",
        json!({"id": fx3.id, "workspace": fx3.workspace}),
    );
    assert_eq!(inspected3["status"], "confirm");
    assert_eq!(inspected3["rollback_only"], true);
    let deleted3 = post(
        &reader3,
        "/app/isolated/delete",
        json!({
            "id": fx3.id,
            "workspace": fx3.workspace,
            "confirmation": inspected3["confirmation"],
        }),
    );
    assert_eq!(deleted3["status"], "deleted");
    assert!(read(&fx3.root).is_empty());
    let managed_exists = git::git_command()
        .arg("-C")
        .arg(&fx3.main_root)
        .args(["show-ref", "--verify", "--quiet", &fx3.branch_ref])
        .status()
        .unwrap();
    assert!(
        !managed_exists.success(),
        "managed branch should be removed after prune"
    );
}

#[test]
fn uninitialized_gitlink_is_not_a_nested_repository() {
    let fx = setup_worktree_fixture("wt-0a1b2c3d4e5f");
    let head = git_cmd(&fx.wt_path, &["rev-parse", "HEAD"]);
    let cacheinfo = format!("160000,{head},vendor/sub");
    git_cmd(
        &fx.wt_path,
        &["update-index", "--add", "--cacheinfo", &cacheinfo],
    );
    let sub = fx.wt_path.join("vendor/sub");
    fs::create_dir_all(&sub).unwrap();
    let runner = git::GitRunner::new().unwrap();
    let scan = |runner: &git::GitRunner| {
        state::nested_repositories(runner, &fx.wt_path, b"")
            .unwrap()
            .repos
    };
    assert!(scan(&runner).is_empty());
    fs::write(sub.join("notes.txt"), "kept\n").unwrap();
    assert_eq!(scan(&runner), vec!["vendor/sub".to_owned()]);
}

#[test]
fn tracked_subdir_nested_git_and_bare_repo_are_detected_and_scan_limit_warns() {
    let fx = setup_worktree_fixture("wt-1234567890ab");
    let tracked_sub = fx.wt_path.join("packages/sub");
    fs::create_dir_all(&tracked_sub).unwrap();
    fs::write(tracked_sub.join("lib.rs"), "pub fn ok() {}\n").unwrap();
    git_cmd(&fx.wt_path, &["add", "packages/sub/lib.rs"]);
    git_cmd(&fx.wt_path, &["commit", "-m", "add tracked subdir"]);

    // Nested .git inside a tracked subdirectory (even without untracked files) and an untracked bare repo.
    git_cmd(&tracked_sub, &["init"]);
    let bare_dir = fx.wt_path.join("packages/bare.git");
    fs::create_dir_all(bare_dir.join("objects")).unwrap();
    fs::create_dir_all(bare_dir.join("refs")).unwrap();
    fs::write(bare_dir.join("HEAD"), "ref: refs/heads/main\n").unwrap();

    let reader = Reader::new(fx.root.clone());
    let inspected = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(inspected["status"], "confirm");
    assert_eq!(inspected["nested_truncated"], false);
    let nested = inspected["nested_repos"].as_array().unwrap();
    assert!(nested.iter().any(|v| v == "packages/sub"), "{nested:?}");
    assert!(
        nested.iter().any(|v| v == "packages/bare.git"),
        "{nested:?}"
    );

    #[cfg(unix)]
    {
        use std::os::unix::fs::symlink;
        for marker in ["HEAD", "objects", "refs"] {
            let original = bare_dir.join(marker);
            let target = fx.root.join(format!("linked-{marker}"));
            fs::rename(&original, &target).unwrap();
            symlink(&target, &original).unwrap();
            let scan = state::nested_repositories_with_limit(
                &git::GitRunner::new().unwrap(),
                &fx.wt_path,
                b"",
                200_000,
            )
            .unwrap();
            assert!(scan.repos.contains(&"packages/bare.git".to_owned()));
            fs::remove_file(&original).unwrap();
            fs::rename(&target, &original).unwrap();
        }
    }

    // Hitting the entry cap flags the scan as truncated so the confirm dialog warns the user.
    let git = git::GitRunner::new().unwrap();
    let limited = state::nested_repositories_with_limit(&git, &fx.wt_path, b"", 2).unwrap();
    assert!(limited.truncated);
}

#[test]
fn rollback_refuses_hidden_index_flags_and_nested_repos() {
    let fx = setup_worktree_fixture("wt-2345678901bc");
    Connection::open(fx.root.join(store::NAME))
        .unwrap()
        .execute(
            "UPDATE isolated_dirs SET state = 'needs_attention', delete_oid = NULL WHERE id = ?1",
            [&fx.id],
        )
        .unwrap();
    git_cmd(
        &fx.wt_path,
        &["update-index", "--skip-worktree", "README.md"],
    );
    fs::write(fx.wt_path.join("README.md"), "hidden local edit\n").unwrap();

    let reader = Reader::new(fx.root.clone());
    let inspected = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(inspected["status"], "confirm");
    assert_eq!(inspected["rollback_only"], true);
    let refused = post(
        &reader,
        "/app/isolated/delete",
        json!({
            "id": fx.id,
            "workspace": fx.workspace,
            "confirmation": inspected["confirmation"],
        }),
    );
    assert_eq!(refused["status"], "needs_attention");
    assert_eq!(
        fs::read_to_string(fx.wt_path.join("README.md")).unwrap(),
        "hidden local edit\n"
    );

    // Clear hidden flag and instead place a nested repo inside an ignored directory.
    git_cmd(
        &fx.wt_path,
        &["update-index", "--no-skip-worktree", "README.md"],
    );
    git_cmd(&fx.wt_path, &["checkout", "--", "README.md"]);
    let ignored_repo = fx.wt_path.join("ignored/subrepo");
    fs::create_dir_all(&ignored_repo).unwrap();
    git_cmd(&ignored_repo, &["init"]);

    let inspected2 = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    let refused2 = post(
        &reader,
        "/app/isolated/delete",
        json!({
            "id": fx.id,
            "workspace": fx.workspace,
            "confirmation": inspected2["confirmation"],
        }),
    );
    assert_eq!(refused2["status"], "needs_attention");
    assert!(ignored_repo.join(".git").exists());
}

#[test]
fn missing_dir_inspect_reports_unmerged_commits_and_checks_container() {
    let fx = setup_worktree_fixture("wt-3456789012cd");
    fs::write(fx.wt_path.join("README.md"), "unmerged change\n").unwrap();
    git_cmd(&fx.wt_path, &["add", "README.md"]);
    git_cmd(&fx.wt_path, &["commit", "-m", "feat: missing dir commit"]);
    let tip = git_cmd(&fx.wt_path, &["rev-parse", "HEAD"]);
    fs::remove_dir_all(&fx.wt_path).unwrap();

    Connection::open(fx.root.join(store::NAME))
        .unwrap()
        .execute(
            "UPDATE isolated_dirs SET state = 'needs_attention', delete_oid = ?1 WHERE id = ?2",
            rusqlite::params![tip, fx.id],
        )
        .unwrap();

    let reader = Reader::new(fx.root.clone());
    let inspected = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(inspected["status"], "confirm");
    assert_eq!(inspected["missing_dir"], true);
    assert_eq!(inspected["unique_commits"], true);
    assert!(
        inspected["unmerged_commits"]
            .as_array()
            .unwrap()
            .iter()
            .any(|v| v.as_str().unwrap().contains("feat: missing dir commit"))
    );

    // An outside missing path must be blocked by container validation.
    let outside = real(fx.main_root.parent().unwrap()).join("outside-missing-wt");
    Connection::open(fx.root.join(store::NAME))
        .unwrap()
        .execute(
            "UPDATE isolated_dirs SET worktree_path = ?1 WHERE id = ?2",
            rusqlite::params![outside.to_str().unwrap(), fx.id],
        )
        .unwrap();
    let blocked = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(blocked["status"], "blocked");
}

#[test]
fn inspect_ignores_log_signature_and_blocks_non_utf8_filter_keys() {
    let fx = setup_worktree_fixture("wt-4567890123de");
    fs::write(fx.wt_path.join("README.md"), "signed change\n").unwrap();
    git_cmd(&fx.wt_path, &["add", "README.md"]);
    git_cmd(&fx.wt_path, &["commit", "-m", "feat: signed commit"]);

    let raw_commit = git::git_command()
        .arg("-C")
        .arg(&fx.wt_path)
        .args(["cat-file", "commit", "HEAD"])
        .output()
        .unwrap();
    assert!(raw_commit.status.success());
    let text = String::from_utf8(raw_commit.stdout).unwrap();
    let (headers, body) = text.split_once("\n\n").unwrap();
    let signed = format!(
        "{headers}\ngpgsig -----BEGIN PGP SIGNATURE-----\n fake\n -----END PGP SIGNATURE-----\n\n{body}"
    );
    let mut hash_cmd = git::git_command()
        .arg("-C")
        .arg(&fx.wt_path)
        .args(["hash-object", "-t", "commit", "-w", "--stdin"])
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .spawn()
        .unwrap();
    use std::io::Write;
    hash_cmd
        .stdin
        .as_mut()
        .unwrap()
        .write_all(signed.as_bytes())
        .unwrap();
    let out = hash_cmd.wait_with_output().unwrap();
    assert!(out.status.success());
    let signed_oid = String::from_utf8(out.stdout).unwrap().trim().to_owned();
    git_cmd(&fx.wt_path, &["reset", "--hard", &signed_oid]);

    git_cmd(&fx.main_root, &["config", "log.showSignature", "true"]);
    let gpg_marker = fx.main_root.join("gpg-ran.txt");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let script = fx.main_root.join("fake-gpg.sh");
        fs::write(
            &script,
            format!("#!/bin/sh\ntouch {}\n", gpg_marker.display()),
        )
        .unwrap();
        fs::set_permissions(&script, fs::Permissions::from_mode(0o755)).unwrap();
        git_cmd(
            &fx.main_root,
            &["config", "gpg.program", script.to_str().unwrap()],
        );
    }

    let reader = Reader::new(fx.root.clone());
    let inspected = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(inspected["status"], "confirm");
    assert_eq!(inspected["unique_commits"], true);
    assert!(!gpg_marker.exists(), "gpg.program must never execute");

    // Non-UTF-8 filter driver name in git config must fail inspection cleanly.
    let mut cfg = fs::read(fx.common_dir.join("config")).unwrap();
    cfg.extend_from_slice(b"\n[filter \"evil\xff\"]\n\tclean = true\n");
    fs::write(fx.common_dir.join("config"), cfg).unwrap();

    let blocked = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(blocked["status"], "blocked");
}

#[test]
fn confirm_digest_invalidated_when_external_branch_drops_managed_commit() {
    let fx = setup_worktree_fixture("wt-5678901234ef");
    fs::write(fx.wt_path.join("README.md"), "shared work\n").unwrap();
    git_cmd(&fx.wt_path, &["add", "README.md"]);
    git_cmd(&fx.wt_path, &["commit", "-m", "feat: shared commit"]);
    let tip = git_cmd(&fx.wt_path, &["rev-parse", "HEAD"]);
    git_cmd(&fx.main_root, &["branch", "other", &tip]);

    let reader = Reader::new(fx.root.clone());
    let inspected = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(inspected["status"], "confirm");
    assert_eq!(inspected["unique_commits"], false);

    // Deleting the external branch makes the commit unique to the managed branch.
    git_cmd(&fx.main_root, &["branch", "-D", "other"]);
    let stale = post(
        &reader,
        "/app/isolated/delete",
        json!({
            "id": fx.id,
            "workspace": fx.workspace,
            "confirmation": inspected["confirmation"],
        }),
    );
    assert_eq!(stale["status"], "confirmation_required");
    assert_eq!(stale["unique_commits"], true);
    assert!(
        stale["unmerged_commits"]
            .as_array()
            .unwrap()
            .iter()
            .any(|v| v.as_str().unwrap().contains("feat: shared commit"))
    );
    assert!(fx.wt_path.exists());
}

#[test]
fn worktree_redirected_by_core_worktree_is_blocked_and_never_rolled_back() {
    let fx = setup_worktree_fixture("wt-0a1b2c3d4e5f");
    git_cmd(
        &fx.main_root,
        &["config", "extensions.worktreeConfig", "true"],
    );
    git_cmd(
        &fx.wt_path,
        &[
            "config",
            "--worktree",
            "core.worktree",
            fx.main_root.to_str().unwrap(),
        ],
    );
    fs::write(fx.wt_path.join("README.md"), "unsaved\n").unwrap();
    let reader = Reader::new(fx.root.clone());
    let body = json!({"id": fx.id, "workspace": fx.workspace});
    assert_eq!(
        post(&reader, "/app/isolated/inspect", body.clone())["status"],
        "blocked"
    );

    Connection::open(fx.root.join(store::NAME))
        .unwrap()
        .execute(
            "UPDATE isolated_dirs SET state = 'needs_attention' WHERE id = ?1",
            [&fx.id],
        )
        .unwrap();
    let inspected = post(&reader, "/app/isolated/inspect", body);
    assert_eq!(inspected["rollback_only"], true);
    let outcome = post(
        &reader,
        "/app/isolated/delete",
        json!({
            "id": fx.id,
            "workspace": fx.workspace,
            "confirmation": inspected["confirmation"],
        }),
    );
    assert_eq!(outcome["status"], "needs_attention");
    assert_eq!(
        fs::read_to_string(fx.wt_path.join("README.md")).unwrap(),
        "unsaved\n"
    );
}

#[test]
fn symbolic_ref_to_the_managed_branch_does_not_keep_its_commits() {
    let fx = setup_worktree_fixture("wt-6f5e4d3c2b1a");
    git_cmd(&fx.wt_path, &["commit", "--allow-empty", "-m", "work"]);
    git_cmd(
        &fx.main_root,
        &["symbolic-ref", "refs/heads/saved-work", &fx.branch_ref],
    );
    let reader = Reader::new(fx.root.clone());
    let inspected = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(inspected["unique_commits"], true);
}

#[cfg(unix)]
#[test]
fn non_utf8_symbolic_ref_excludes_preserve_raw_bytes() {
    use std::os::unix::ffi::OsStrExt;
    let output = b"refs/heads/agentnave/wt-1 refs/heads/saved-\xff\nrefs/heads/agentnave/wt-1 refs/remotes/origin/saved-\xfe\n";
    let (heads, remotes) = inspect::parse_symbolic_ref_excludes(output).unwrap();
    assert_eq!(heads[0].as_bytes(), b"--exclude=saved-\xff");
    assert_eq!(remotes[0].as_bytes(), b"--exclude=origin/saved-\xfe");
}

#[cfg(unix)]
#[test]
fn working_tree_named_like_the_directory_plus_a_line_end_is_refused() {
    for (id, suffix) in [("wt-1a2b3c4d5e6f", "\n"), ("wt-2a2b3c4d5e6f", "\r")] {
        let fx = setup_worktree_fixture(id);
        git_cmd(
            &fx.main_root,
            &["config", "extensions.worktreeConfig", "true"],
        );
        let mut decoy = fx.wt_path.clone().into_os_string();
        decoy.push(suffix);
        let decoy = std::path::PathBuf::from(decoy);
        fs::create_dir(&decoy).unwrap();
        for name in ["README.md", ".gitignore"] {
            fs::copy(fx.wt_path.join(name), decoy.join(name)).unwrap();
        }
        git_cmd(
            &fx.wt_path,
            &[
                "config",
                "--worktree",
                "core.worktree",
                decoy.to_str().unwrap(),
            ],
        );
        fs::write(fx.wt_path.join("README.md"), "unsaved\n").unwrap();
        let reader = Reader::new(fx.root.clone());
        let inspected = post(
            &reader,
            "/app/isolated/inspect",
            json!({"id": fx.id, "workspace": fx.workspace}),
        );
        assert_eq!(inspected["status"], "blocked");
    }
}

#[test]
fn collapsed_rebuild_rollback_failure_with_new_commits_restores_collapsed_and_keeps_branch() {
    let fx = setup_worktree_fixture("wt-3a4b5c6d7e8f");
    fs::write(fx.wt_path.join("saved.txt"), "new commit work\n").unwrap();
    git_cmd(&fx.wt_path, &["add", "saved.txt"]);
    git_cmd(
        &fx.wt_path,
        &["commit", "-m", "feat: commit before collapse"],
    );
    let tip = git_cmd(&fx.wt_path, &["rev-parse", "HEAD"]);

    // Simulate a failed collapsed rebuild rollback left in needs_attention with delete_oid = NULL.
    Connection::open(fx.root.join(store::NAME))
        .unwrap()
        .execute(
            "UPDATE isolated_dirs SET state = 'needs_attention', phase = 'rebuilding_rollback_failed', \
             delete_oid = NULL, attention = 'stray file blocked rollback' WHERE id = ?1",
            [&fx.id],
        )
        .unwrap();

    // Uncommitted file still blocks rollback and keeps phase = 'rebuilding_rollback_failed'.
    fs::write(fx.wt_path.join("blocker.txt"), "dirty\n").unwrap();
    let reader = Reader::new(fx.root.clone());
    let inspected_dirty = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(inspected_dirty["status"], "confirm");
    assert_eq!(inspected_dirty["rollback_only"], true);
    assert_eq!(inspected_dirty["collapsed_rollback"], true);
    let refused = post(
        &reader,
        "/app/isolated/delete",
        json!({
            "id": fx.id,
            "workspace": fx.workspace,
            "confirmation": inspected_dirty["confirmation"],
        }),
    );
    assert_eq!(refused["status"], "needs_attention");
    assert!(fx.wt_path.exists());
    let after_refused = store::WorktreeStore::new(&fx.root)
        .get(&fx.id)
        .unwrap()
        .unwrap();
    assert_eq!(after_refused.state, "needs_attention");
    assert_eq!(after_refused.phase, "rebuilding_rollback_failed");

    // Once the blocker is cleared, confirming rolls back the worktree to collapsed while
    // preserving the managed branch at tip (even though tip != base_oid).
    fs::remove_file(fx.wt_path.join("blocker.txt")).unwrap();
    let inspected = post(
        &reader,
        "/app/isolated/inspect",
        json!({"id": fx.id, "workspace": fx.workspace}),
    );
    assert_eq!(inspected["status"], "confirm");
    assert_eq!(inspected["collapsed_rollback"], true);
    let rolled_back = post(
        &reader,
        "/app/isolated/delete",
        json!({
            "id": fx.id,
            "workspace": fx.workspace,
            "confirmation": inspected["confirmation"],
        }),
    );
    assert_eq!(rolled_back["status"], "collapsed");
    assert!(!fx.wt_path.exists());
    let after = store::WorktreeStore::new(&fx.root)
        .get(&fx.id)
        .unwrap()
        .unwrap();
    assert_eq!(after.state, "collapsed");
    assert_eq!(after.phase, "collapsed");
    assert_eq!(git_cmd(&fx.main_root, &["rev-parse", &fx.branch_ref]), tip);
}

#[test]
fn git_runner_creates_hooks_dir_in_usable_temp_and_executes_git() {
    let tmp = tempfile::tempdir().unwrap();
    let repo = tmp.path().join("repo");
    fs::create_dir_all(&repo).unwrap();
    git_cmd(&repo, &["init", "-b", "main"]);
    let runner = super::git::GitRunner::new().unwrap();
    let out = runner
        .run(&repo, &["rev-parse", "--is-inside-work-tree"], &[0], &[])
        .unwrap();
    assert_eq!(String::from_utf8_lossy(&out.stdout).trim(), "true");
}
