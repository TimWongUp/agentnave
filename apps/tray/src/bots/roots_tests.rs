//! The specialist root, the guarded move to `bots.json` v3 and its recovery (ADR-0153).

use super::roots::{self, MIGRATION_FILE};
use super::store;
use super::tests::seed_v3;
use serde_json::{Value, json};
use std::fs;
use std::path::Path;

fn read_doc(root: &Path) -> Value {
    serde_json::from_slice(&fs::read(root.join("bots.json")).unwrap()).unwrap()
}

/// A pre-v3 entry with its own `dir`; only the Unix-only move tests (fake service) use it.
#[cfg(unix)]
fn legacy(id: &str, dir: &Path) -> Value {
    json!({"id": id, "description": format!("旧 {id}"), "provider": "claude",
        "account": "a1", "model": "sonnet", "dir": dir})
}

#[cfg(unix)]
struct Service {
    runtime: super::client::BotRuntime,
    mode: std::path::PathBuf,
}

#[cfg(unix)]
impl Service {
    fn new(dir: &Path) -> Self {
        let (launcher, mode) = super::tests::write_fake_v2_mcp(dir, "3");
        Self {
            runtime: super::client::BotRuntime::with_launcher(launcher),
            mode,
        }
    }

    fn quiescence(&self) -> store::UpgradeQuiescence<'_> {
        store::UpgradeQuiescence {
            runtime: &self.runtime,
            app_data: None,
            tool_dirs: None,
            wait_budget: std::time::Duration::from_millis(40),
        }
    }
}

#[cfg(unix)]
impl Drop for Service {
    fn drop(&mut self) {
        self.runtime.shutdown_now();
    }
}

#[cfg(unix)]
#[test]
fn first_save_merges_legacy_homes_into_v3_and_keeps_old_folders_and_bindings() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    fs::create_dir_all(&root).unwrap();
    let default_root = home.join(".agentnave-bots");
    // A Bot in a hand-picked folder, the retired steward's kept assets elsewhere, a Bot already
    // at its fixed place, and an unlisted folder of a removed member.
    let writer_old = temp.path().join("old/writer");
    fs::create_dir_all(writer_old.join("logs")).unwrap();
    fs::write(writer_old.join("PROFILE.md"), "写手档案").unwrap();
    fs::write(writer_old.join("logs/2026-12.md"), "- [2026-12-01] f1 经验").unwrap();
    let steward_old = temp.path().join("old/steward");
    fs::create_dir_all(&steward_old).unwrap();
    fs::write(steward_old.join("PROFILE.md"), "总管资产").unwrap();
    let keeper = default_root.join("keeper");
    fs::create_dir_all(&keeper).unwrap();
    fs::write(keeper.join("PROFILE.md"), "原地").unwrap();
    fs::create_dir_all(default_root.join("retired-member")).unwrap();
    let v2 = json!({"version": 2, "steward_enabled": false, "bots": [
        legacy("writer", &writer_old),
        legacy("steward", &steward_old),
        legacy("keeper", &keeper),
    ]});
    fs::write(root.join("bots.json"), v2.to_string()).unwrap();
    let service = Service::new(temp.path());
    let new_bot = json!({"id": "video", "description": "视频制作", "persona_text": "# 视频\n"});

    // A service that only knows v2 keeps the file, the folders and the guard untouched.
    fs::write(&service.mode, "2").unwrap();
    let err =
        store::save_bot_with(&root, &home, &new_bot, Some(&service.quiescence())).unwrap_err();
    assert_eq!(err.status, 409);
    assert_eq!(read_doc(&root), v2);
    assert!(!default_root.join("writer").exists());
    assert!(!root.join(MIGRATION_FILE).exists());
    assert!(crate::update::guard::read_active(&root).is_none());

    fs::write(&service.mode, "3").unwrap();
    store::save_bot_with(&root, &home, &new_bot, Some(&service.quiescence())).unwrap();
    let doc = read_doc(&root);
    assert_eq!(doc["version"], 3);
    assert_eq!(doc["root"], default_root.display().to_string());
    for bot in doc["bots"].as_array().unwrap() {
        assert!(bot.get("dir").is_none(), "{bot}");
    }
    assert_eq!(doc["bots"][0]["account"], "a1");
    assert_eq!(doc["bots"][0]["model"], "sonnet");
    assert_eq!(doc["steward_enabled"], false);
    assert_eq!(
        fs::read_to_string(default_root.join("writer/logs/2026-12.md")).unwrap(),
        "- [2026-12-01] f1 经验"
    );
    assert_eq!(
        fs::read_to_string(default_root.join("steward/PROFILE.md")).unwrap(),
        "总管资产"
    );
    assert_eq!(
        fs::read_to_string(keeper.join("PROFILE.md")).unwrap(),
        "原地"
    );
    assert!(default_root.join("retired-member").is_dir());
    assert!(default_root.join("video/PERSONA.md").is_file());
    // The old folders stay where they were.
    assert!(writer_old.join("PROFILE.md").is_file() && steward_old.join("PROFILE.md").is_file());
    assert!(!root.join(MIGRATION_FILE).exists());
    assert!(crate::update::guard::read_active(&root).is_none());

    let overview = store::read_memory_overview(&root, &home, "writer").unwrap();
    assert_eq!(
        overview["dir"],
        default_root.join("writer").display().to_string()
    );
    let state = store::list_state_with(&root, &home, json!({}));
    assert_eq!(state["bots_version"], 3);
    assert_eq!(state["bots_migration"], Value::Null);
}

#[cfg(unix)]
#[test]
fn a_missing_or_conflicting_legacy_home_blocks_the_whole_upgrade() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    fs::create_dir_all(&root).unwrap();
    let default_root = home.join(".agentnave-bots");
    let ok_old = temp.path().join("old/ok");
    fs::create_dir_all(&ok_old).unwrap();
    fs::write(ok_old.join("PROFILE.md"), "ok").unwrap();
    let service = Service::new(temp.path());
    let new_bot = json!({"id": "video", "description": "视频制作"});

    // The source is gone.
    let missing = json!({"version": 1, "bots": [
        legacy("ok", &ok_old),
        legacy("gone", &temp.path().join("old/gone")),
    ]});
    fs::write(root.join("bots.json"), missing.to_string()).unwrap();
    let err =
        store::save_bot_with(&root, &home, &new_bot, Some(&service.quiescence())).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("gone"), "{}", err.message);
    assert_eq!(read_doc(&root), missing);
    assert!(!default_root.join("ok").exists());

    // The target already holds another folder with that id.
    let taken_old = temp.path().join("old/taken");
    fs::create_dir_all(&taken_old).unwrap();
    fs::create_dir_all(default_root.join("taken")).unwrap();
    fs::write(default_root.join("taken/PROFILE.md"), "别人").unwrap();
    let conflict =
        json!({"version": 1, "bots": [legacy("ok", &ok_old), legacy("taken", &taken_old)]});
    fs::write(root.join("bots.json"), conflict.to_string()).unwrap();
    let err =
        store::save_bot_with(&root, &home, &new_bot, Some(&service.quiescence())).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("冲突"), "{}", err.message);
    assert_eq!(read_doc(&root), conflict);
    assert!(!default_root.join("ok").exists());
    assert_eq!(
        fs::read_to_string(default_root.join("taken/PROFILE.md")).unwrap(),
        "别人"
    );

    // A copy that cannot be verified (a link inside the source) rolls back what it created.
    std::os::unix::fs::symlink("/etc", taken_old.join("escape")).unwrap();
    fs::remove_dir_all(default_root.join("taken")).unwrap();
    let err =
        store::save_bot_with(&root, &home, &new_bot, Some(&service.quiescence())).unwrap_err();
    assert_eq!(err.status, 409);
    assert_eq!(read_doc(&root), conflict);
    assert!(!default_root.join("ok").exists() && !default_root.join("taken").exists());
    assert!(ok_old.join("PROFILE.md").is_file());
    assert!(!root.join(MIGRATION_FILE).exists());
    assert!(crate::update::guard::read_active(&root).is_none());
}

#[cfg(unix)]
#[test]
fn switching_root_copies_everything_and_never_falls_back_to_a_stale_copy() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    fs::create_dir_all(&home).unwrap();
    let old_root = home.join(".agentnave-bots");
    fs::create_dir_all(old_root.join("alpha/logs")).unwrap();
    fs::write(old_root.join("alpha/logs/a.md"), "旧经验").unwrap();
    fs::create_dir_all(old_root.join("steward")).unwrap();
    fs::write(old_root.join("steward/PROFILE.md"), "总管").unwrap();
    // A v1 file with one legacy home: switching merges it on the way.
    let beta_old = temp.path().join("old/beta");
    fs::create_dir_all(&beta_old).unwrap();
    fs::write(beta_old.join("PROFILE.md"), "beta").unwrap();
    fs::create_dir_all(&root).unwrap();
    fs::write(
        root.join("bots.json"),
        json!({"version": 1, "bots": [
            {"id": "alpha", "description": "a", "provider": "claude", "account": "a1", "model": "m"},
            legacy("beta", &beta_old),
        ]})
        .to_string(),
    )
    .unwrap();
    let service = Service::new(temp.path());
    let q = service.quiescence();
    let target = temp.path().join("disk2/specialists");
    fs::create_dir_all(&target).unwrap();
    let raw = target.display().to_string();

    // Wrong targets are refused before anything pauses.
    let full = temp.path().join("full");
    fs::create_dir_all(&full).unwrap();
    fs::write(full.join("x"), "x").unwrap();
    let linked = temp.path().join("linked");
    std::os::unix::fs::symlink(&target, &linked).unwrap();
    let memory = home.join(".agentnave-memory");
    fs::create_dir_all(memory.join("inner")).unwrap();
    for bad in [
        "relative/dir".to_owned(),
        full.display().to_string(),
        linked.display().to_string(),
        old_root.join("nested").display().to_string(),
        memory.join("inner").display().to_string(),
        root.join("inner").display().to_string(),
        "/".to_owned(),
    ] {
        if bad.starts_with('/') && bad != "/" {
            let _ = fs::create_dir_all(&bad);
        }
        let err = store::switch_root(&root, &home, &bad, Some(&q)).unwrap_err();
        assert_eq!(err.status, 400, "{bad}: {}", err.message);
        assert_eq!(read_doc(&root)["version"], 1);
        assert!(crate::update::guard::read_active(&root).is_none());
    }

    let done = store::switch_root(&root, &home, &raw, Some(&q)).unwrap();
    assert_eq!(done["root"], raw);
    assert_eq!(done["old_root"], old_root.display().to_string());
    let doc = read_doc(&root);
    assert_eq!(
        (doc["version"].clone(), doc["root"].clone()),
        (json!(3), json!(raw))
    );
    assert!(doc["bots"][1].get("dir").is_none());
    assert_eq!(
        fs::read_to_string(target.join("alpha/logs/a.md")).unwrap(),
        "旧经验"
    );
    assert_eq!(
        fs::read_to_string(target.join("steward/PROFILE.md")).unwrap(),
        "总管"
    );
    assert_eq!(
        fs::read_to_string(target.join("beta/PROFILE.md")).unwrap(),
        "beta"
    );
    // Nothing old is removed.
    assert!(old_root.join("alpha/logs/a.md").is_file() && beta_old.is_dir());
    assert!(!root.join(MIGRATION_FILE).exists());

    // New writes land in the new root; the old root (not empty) can never be switched back to,
    // so a stale copy never replaces them.
    store::save_bot_with(
        &root,
        &home,
        &json!({"id": "gamma", "description": "新员工", "persona_text": "# g\n"}),
        Some(&q),
    )
    .unwrap();
    assert!(target.join("gamma/PERSONA.md").is_file() && !old_root.join("gamma").exists());
    let state = store::list_state_with(&root, &home, json!({}));
    assert_eq!(state["bots_root"], raw);
    let back = store::switch_root(&root, &home, &old_root.display().to_string(), Some(&q));
    assert_eq!(back.unwrap_err().status, 400);

    // The general memory root may not move into the specialist root either.
    fs::create_dir_all(target.join("empty")).unwrap();
    let err = crate::memory::relocate::relocate(
        &root,
        &home,
        &target.join("empty").display().to_string(),
    )
    .unwrap_err();
    assert!(err.contains("专业员工"), "{err}");

    // A switch blocked by a busy host keeps everything as it was.
    let next = temp.path().join("disk3");
    fs::create_dir_all(&next).unwrap();
    fs::write(&service.mode, "2").unwrap();
    let before = fs::read(root.join("bots.json")).unwrap();
    let err = store::switch_root(&root, &home, &next.display().to_string(), Some(&q)).unwrap_err();
    assert_eq!(err.status, 409);
    assert_eq!(fs::read(root.join("bots.json")).unwrap(), before);
    assert_eq!(fs::read_dir(&next).unwrap().count(), 0);
}

#[test]
fn an_interrupted_move_is_settled_on_restart_or_kept_when_unverifiable() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    let old_root = home.join(".agentnave-bots");
    fs::create_dir_all(old_root.join("alpha")).unwrap();
    let target = temp.path().join("new-root");
    fs::create_dir_all(target.join("alpha")).unwrap();
    fs::write(target.join("alpha").join("PROFILE.md"), "半截复制").unwrap();
    seed_v3(&root, &home, json!([{"id": "alpha", "description": "a"}]));
    let source = old_root.display().to_string();
    let target_raw = target.display().to_string();
    let created = target.join("alpha").display().to_string();
    // A dead writer (pid 0 never runs) left the marker before committing.
    roots::write_marker_for_test(&root, &source, &target_raw, &[&created], 0);

    // While the marker is there nothing writes Bots and the pages say why.
    let err = store::save_bot_with(&root, &home, &json!({"id": "b", "description": "b"}), None)
        .unwrap_err();
    assert_eq!(err.status, 409);
    assert!(store::delete_bot(&root, &home, "alpha", false).is_err());
    let state = store::list_state_with(&root, &home, json!({}));
    assert!(state["bots_migration"].as_str().is_some());

    // Not committed: only what the move created goes, the old root stays in use.
    let note = roots::recover(&root).unwrap().unwrap();
    assert!(note.contains(&source), "{note}");
    assert!(!target.join("alpha").exists() && target.is_dir());
    assert!(old_root.join("alpha").is_dir());
    assert!(!root.join(MIGRATION_FILE).exists());
    assert_eq!(read_doc(&root)["root"], source);

    // Committed: `bots.json` already names the target, so the copy is kept.
    fs::create_dir_all(target.join("alpha")).unwrap();
    fs::write(target.join("alpha").join("PROFILE.md"), "已切换").unwrap();
    let mut doc = read_doc(&root);
    doc["root"] = json!(target_raw);
    fs::write(root.join("bots.json"), doc.to_string()).unwrap();
    roots::write_marker_for_test(&root, &source, &target_raw, &[&created], 0);
    roots::recover(&root).unwrap().unwrap();
    assert_eq!(
        fs::read_to_string(target.join("alpha").join("PROFILE.md")).unwrap(),
        "已切换"
    );
    assert!(!root.join(MIGRATION_FILE).exists());

    // Unverifiable: an unknown `bots.json` version or another live writer keeps the marker.
    let v9 = json!({"version": 9, "bots": []}).to_string();
    fs::write(root.join("bots.json"), &v9).unwrap();
    roots::write_marker_for_test(&root, &source, &target_raw, &[&created], 0);
    assert!(roots::recover(&root).is_err());
    assert!(root.join(MIGRATION_FILE).is_file() && target.join("alpha").is_dir());
    #[cfg(unix)]
    {
        seed_v3(&root, &home, json!([]));
        roots::write_marker_for_test(
            &root,
            &source,
            &target_raw,
            &[&created],
            std::os::unix::process::parent_id(),
        );
        assert!(roots::recover(&root).is_err());
        assert!(target.join("alpha").is_dir());
    }
    fs::write(root.join(MIGRATION_FILE), "{broken").unwrap();
    assert!(roots::recover(&root).is_err());
    assert!(root.join(MIGRATION_FILE).exists());
}

#[test]
fn general_memory_root_never_overlaps_the_specialist_root_unless_already_chosen() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    let specialists = temp.path().join("specialists");
    fs::create_dir_all(specialists.join("alpha")).unwrap();
    fs::create_dir_all(&root).unwrap();
    fs::write(
        root.join("bots.json"),
        json!({"version": 3, "root": specialists, "bots": []}).to_string(),
    )
    .unwrap();
    let save = |memory_root: Value| {
        crate::settings::save_with_home(
            &root,
            &json!({"version": 1, "memory": {"root": memory_root, "apps": {}}}),
            Some(&home),
        )
    };
    let outer = temp.path().join("outer");
    fs::create_dir_all(&outer).unwrap();
    fs::write(
        root.join("bots.json"),
        json!({"version": 3, "root": outer.join("specialists"), "bots": []}).to_string(),
    )
    .unwrap();
    assert!(save(json!(outer)).unwrap_err().contains("专业员工"));
    fs::write(
        root.join("bots.json"),
        json!({"version": 3, "root": specialists, "bots": []}).to_string(),
    )
    .unwrap();
    for bad in [specialists.clone(), specialists.join("alpha")] {
        let err = save(json!(bad)).unwrap_err();
        assert!(err.contains("专业员工"), "{err}");
    }
    let elsewhere = temp.path().join("memory");
    save(json!(elsewhere)).unwrap();
    // Saving the unchanged root (a host switch, say) never re-checks the user's existing choice.
    fs::write(
        root.join("bots.json"),
        json!({"version": 3, "root": elsewhere.join("bots"), "bots": []}).to_string(),
    )
    .unwrap();
    save(json!(elsewhere)).unwrap();
    // v1/v2 files keep the default specialist root.
    fs::write(
        root.join("bots.json"),
        json!({"version": 1, "bots": []}).to_string(),
    )
    .unwrap();
    assert_eq!(
        roots::current_root(&root, &home),
        home.join(".agentnave-bots")
    );
    let err = save(json!(home.join(".agentnave-bots").join("x"))).unwrap_err();
    assert!(err.contains("专业员工"), "{err}");
}

/// The service's own lock helper (`src/agentnave/locks.py`), loaded by file path.
#[cfg(unix)]
fn service_lock_script(data_root: &Path, body: &str) -> std::process::Command {
    let locks = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../src/agentnave/locks.py");
    let lock = data_root.join("locks/bots/assets.lock");
    let script = format!(
        "import importlib.util, sys, time, pathlib\n\
         spec = importlib.util.spec_from_file_location('svc_locks', {locks:?})\n\
         m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n\
         path = pathlib.Path({lock:?}); path.parent.mkdir(parents=True, exist_ok=True)\n\
         {body}\n",
        locks = locks.display().to_string(),
        lock = lock.display().to_string(),
    );
    let mut command = std::process::Command::new("python3");
    command.arg("-c").arg(script);
    command
}

#[cfg(unix)]
#[test]
fn the_move_shares_the_services_assets_lock_and_never_runs_unconfirmed() {
    use std::io::{BufRead, BufReader, Write};
    use std::process::Stdio;

    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    fs::create_dir_all(&root).unwrap();
    let old = temp.path().join("old/writer");
    fs::create_dir_all(&old).unwrap();
    fs::write(old.join("PROFILE.md"), "w").unwrap();
    let v1 = json!({"version": 1, "bots": [legacy("writer", &old)]});
    fs::write(root.join("bots.json"), v1.to_string()).unwrap();
    let service = Service::new(temp.path());
    let new_bot = json!({"id": "video", "description": "视频制作"});

    // The service is mid-write: it holds assets.lock through its own `lock_file`.
    let mut holder = service_lock_script(
        &root,
        "h = m.lock_file(path, 'busy'); print('held', flush=True); sys.stdin.readline(); h.close()",
    )
    .stdin(Stdio::piped())
    .stdout(Stdio::piped())
    .spawn()
    .unwrap();
    let mut line = String::new();
    BufReader::new(holder.stdout.as_mut().unwrap())
        .read_line(&mut line)
        .unwrap();
    assert_eq!(line.trim(), "held");
    let err =
        store::save_bot_with(&root, &home, &new_bot, Some(&service.quiescence())).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("未能确认静止"), "{}", err.message);
    assert_eq!(read_doc(&root), v1);
    assert!(!root.join(MIGRATION_FILE).exists());
    assert!(!home.join(".agentnave-bots/writer").exists());
    assert!(crate::update::guard::read_active(&root).is_none());
    // A plain tray-side write waits on the same lock too.
    let _ = fs::remove_file(root.join("bots.json"));
    seed_v3(&root, &home, json!([]));
    assert!(store::save_bot_with(&root, &home, &new_bot, None).is_err());
    fs::write(root.join("bots.json"), v1.to_string()).unwrap();
    holder.stdin.as_mut().unwrap().write_all(b"\n").unwrap();
    assert!(holder.wait().unwrap().success());

    // Once the last write is done the move runs; while the tray holds the lock the service's
    // lock attempt is refused as busy.
    store::save_bot_with(&root, &home, &new_bot, Some(&service.quiescence())).unwrap();
    assert_eq!(read_doc(&root)["version"], 3);
    let held = roots::AssetsLock::for_write(&root).unwrap();
    let busy = service_lock_script(
        &root,
        "try:\n    m.lock_file(path, 'busy')\n    print('got')\nexcept ValueError:\n    print('busy')",
    )
    .output()
    .unwrap();
    assert_eq!(String::from_utf8_lossy(&busy.stdout).trim(), "busy");
    drop(held);
    let free = service_lock_script(&root, "m.lock_file(path, 'busy').close(); print('got')")
        .output()
        .unwrap();
    assert_eq!(String::from_utf8_lossy(&free.stdout).trim(), "got");
    // The lock file stays in place for both sides.
    assert!(root.join("locks/bots/assets.lock").is_file());
}

#[cfg(unix)]
#[test]
fn switch_root_blocks_missing_or_symlink_source_and_allows_legacy_only_source() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    fs::create_dir_all(&root).unwrap();
    fs::create_dir_all(&home).unwrap();
    let service = Service::new(temp.path());
    let q = service.quiescence();
    let target = temp.path().join("target");
    fs::create_dir_all(&target).unwrap();
    let target_raw = target.display().to_string();

    // Missing source with a non-legacy bot: must block, never commit an empty v3.
    let unmounted = temp.path().join("unmounted-drive/bots");
    let v3_missing = json!({
        "version": 3,
        "root": unmounted,
        "bots": [{"id": "alpha", "description": "a"}]
    });
    fs::write(root.join("bots.json"), v3_missing.to_string()).unwrap();
    let err = store::switch_root(&root, &home, &target_raw, Some(&q)).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("alpha"), "{}", err.message);
    assert_eq!(read_doc(&root), v3_missing);
    assert_eq!(fs::read_dir(&target).unwrap().count(), 0);

    // Symlink source: must block.
    let real_src = temp.path().join("real-src");
    fs::create_dir_all(real_src.join("alpha")).unwrap();
    let linked_src = temp.path().join("linked-src");
    std::os::unix::fs::symlink(&real_src, &linked_src).unwrap();
    let v3_link = json!({
        "version": 3,
        "root": linked_src,
        "bots": [{"id": "alpha", "description": "a"}]
    });
    fs::write(root.join("bots.json"), v3_link.to_string()).unwrap();
    let err = store::switch_root(&root, &home, &target_raw, Some(&q)).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("符号链接"), "{}", err.message);
    assert_eq!(read_doc(&root), v3_link);
    assert_eq!(fs::read_dir(&target).unwrap().count(), 0);

    // Missing default source when ALL bots live in external legacy_dir: allowed and migrated.
    let legacy_beta = temp.path().join("old/beta");
    fs::create_dir_all(&legacy_beta).unwrap();
    fs::write(legacy_beta.join("PROFILE.md"), "外部老员工").unwrap();
    fs::write(
        root.join("bots.json"),
        json!({"version": 2, "bots": [legacy("beta", &legacy_beta)]}).to_string(),
    )
    .unwrap();
    store::switch_root(&root, &home, &target_raw, Some(&q)).unwrap();
    assert_eq!(read_doc(&root)["version"], 3);
    assert_eq!(read_doc(&root)["root"], target_raw);
    assert_eq!(
        fs::read_to_string(target.join("beta/PROFILE.md")).unwrap(),
        "外部老员工"
    );

    // Missing default source with no bots at all (legitimate fresh setup): allowed.
    let empty_target = temp.path().join("empty-target");
    fs::create_dir_all(&empty_target).unwrap();
    fs::write(
        root.join("bots.json"),
        json!({"version": 2, "bots": []}).to_string(),
    )
    .unwrap();
    store::switch_root(&root, &home, &empty_target.display().to_string(), Some(&q)).unwrap();
    assert_eq!(read_doc(&root)["version"], 3);
    assert_eq!(read_doc(&root)["root"], empty_target.display().to_string());
}

#[cfg(unix)]
#[test]
fn explicit_in_source_legacy_dir_is_validated_on_switch_and_inplace_upgrade() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    fs::create_dir_all(&root).unwrap();
    fs::create_dir_all(&home).unwrap();
    let default_root = home.join(".agentnave-bots");
    let alpha_dir = default_root.join("alpha");
    let service = Service::new(temp.path());
    let q = service.quiescence();
    let target = temp.path().join("target");
    fs::create_dir_all(&target).unwrap();
    let target_raw = target.display().to_string();

    let v2_explicit = json!({"version": 2, "bots": [legacy("alpha", &alpha_dir)]});
    fs::write(root.join("bots.json"), v2_explicit.to_string()).unwrap();

    // 1. Source missing + explicit dir == <source>/<id>: both switch and in-place upgrade block
    //    and neither creates a stray default root.
    let err = store::switch_root(&root, &home, &target_raw, Some(&q)).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("alpha"), "{}", err.message);
    assert_eq!(read_doc(&root), v2_explicit);
    assert_eq!(fs::read_dir(&target).unwrap().count(), 0);

    let new_bot = json!({"id": "video", "description": "视频"});
    let err = store::save_bot_with(&root, &home, &new_bot, Some(&q)).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("alpha"), "{}", err.message);
    assert!(!default_root.exists());
    assert_eq!(read_doc(&root), v2_explicit);

    // 2. Source exists, but <source>/<id> is missing or a regular file: both branches still block.
    fs::create_dir_all(&default_root).unwrap();
    let err = store::switch_root(&root, &home, &target_raw, Some(&q)).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("alpha"), "{}", err.message);
    let err = store::save_bot_with(&root, &home, &new_bot, Some(&q)).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("alpha"), "{}", err.message);

    fs::write(&alpha_dir, "not-a-dir").unwrap();
    let err = store::switch_root(&root, &home, &target_raw, Some(&q)).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("alpha"), "{}", err.message);
    let err = store::save_bot_with(&root, &home, &new_bot, Some(&q)).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("alpha"), "{}", err.message);

    // 3. Once <source>/<id> is a real plain directory, switch succeeds and copies its assets.
    fs::remove_file(&alpha_dir).unwrap();
    fs::create_dir_all(&alpha_dir).unwrap();
    fs::write(alpha_dir.join("PROFILE.md"), "真实档案").unwrap();
    store::switch_root(&root, &home, &target_raw, Some(&q)).unwrap();
    assert_eq!(read_doc(&root)["version"], 3);
    assert_eq!(
        fs::read_to_string(target.join("alpha/PROFILE.md")).unwrap(),
        "真实档案"
    );
}

#[cfg(unix)]
#[test]
fn inplace_upgrade_and_v3_save_reject_overlapping_roots() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    fs::create_dir_all(&root).unwrap();
    fs::create_dir_all(&home).unwrap();
    let default_bots = home.join(".agentnave-bots");
    // General memory root overlaps the default specialist root.
    fs::write(
        root.join("settings.json"),
        json!({"version": 1, "memory": {"root": default_bots, "apps": {}}}).to_string(),
    )
    .unwrap();
    let v2 = json!({"version": 2, "bots": []});
    fs::write(root.join("bots.json"), v2.to_string()).unwrap();
    let service = Service::new(temp.path());
    let new_bot = json!({"id": "video", "description": "视频"});

    // In-place v2 -> v3 upgrade blocks before creating ~/.agentnave-bots.
    let err =
        store::save_bot_with(&root, &home, &new_bot, Some(&service.quiescence())).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("通用记忆根"), "{}", err.message);
    assert!(!default_bots.exists());
    assert_eq!(read_doc(&root), v2);

    // Existing v3 save also blocks when root overlaps memory.root or data_root.
    fs::create_dir_all(&default_bots).unwrap();
    seed_v3(&root, &home, json!([]));
    let err = store::save_bot_with(&root, &home, &new_bot, None).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("通用记忆根"), "{}", err.message);
    assert!(!default_bots.join("video").exists());

    fs::remove_file(root.join("settings.json")).unwrap();
    fs::write(
        root.join("bots.json"),
        json!({"version": 3, "root": root.join("nested"), "bots": []}).to_string(),
    )
    .unwrap();
    let err = store::save_bot_with(&root, &home, &new_bot, None).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("数据目录"), "{}", err.message);
}

#[test]
fn memory_root_change_fails_closed_and_recovery_never_deletes_outside_target() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    fs::create_dir_all(&root).unwrap();
    fs::create_dir_all(&home).unwrap();
    let next_mem = temp.path().join("new-memory");

    // B3: corrupt bots.json blocks general memory root change.
    fs::write(root.join("bots.json"), "{broken").unwrap();
    let err = crate::settings::save_with_home(
        &root,
        &json!({"version": 1, "memory": {"root": next_mem, "apps": {}}}),
        Some(&home),
    )
    .unwrap_err();
    assert!(err.contains("专业员工根目录"), "{err}");

    // B3: active bots-migration.json blocks general memory root change.
    seed_v3(&root, &home, json!([]));
    let target = temp.path().join("target");
    fs::create_dir_all(target.join("alpha")).unwrap();
    let innocent = temp.path().join("innocent-sibling");
    fs::create_dir_all(&innocent).unwrap();
    fs::write(innocent.join("keep.txt"), "precious").unwrap();
    roots::write_marker_for_test(
        &root,
        &home.join(".agentnave-bots").display().to_string(),
        &target.display().to_string(),
        &[
            &target.join("alpha").display().to_string(),
            &innocent.display().to_string(),
        ],
        0,
    );
    let err = crate::settings::save_with_home(
        &root,
        &json!({"version": 1, "memory": {"root": next_mem, "apps": {}}}),
        Some(&home),
    )
    .unwrap_err();
    assert!(err.contains("迁移"), "{err}");

    // Recovery deletes only direct children of target_root, never an outside path in the marker.
    roots::recover(&root).unwrap().unwrap();
    assert!(!target.join("alpha").exists());
    assert_eq!(
        fs::read_to_string(innocent.join("keep.txt")).unwrap(),
        "precious"
    );
}
