#[cfg(unix)]
use super::super::session::Session;
use super::*;
#[cfg(unix)]
use serde_json::json;

#[test]
fn cleanup_legacy_artifacts_removes_derived_launches_and_push_without_following_symlinks() {
    let temp = tempfile::tempdir().unwrap();
    let config = temp.path().join("config");
    let root = temp.path().join("data");
    let target = temp.path().join("outside-target");
    fs::create_dir_all(&config).unwrap();
    fs::create_dir_all(root.join("push")).unwrap();
    fs::create_dir_all(&target).unwrap();
    fs::write(config.join("derived-launches.json"), "{}").unwrap();
    fs::write(config.join("keep.json"), "{}").unwrap();
    fs::write(root.join("push").join("123.json"), "{}").unwrap();
    fs::write(target.join("keep.txt"), "safe").unwrap();

    cleanup_legacy_artifacts(&config, &root, true);
    assert!(root.join("push").join("123.json").exists());

    cleanup_legacy_artifacts(&config, &root, false);
    assert!(!config.join("derived-launches.json").exists());
    assert!(config.join("keep.json").exists());
    assert!(!root.join("push").exists());

    #[cfg(unix)]
    {
        std::os::unix::fs::symlink(&target, root.join("push")).unwrap();
        cleanup_legacy_artifacts(&config, &root, false);
        assert!(fs::symlink_metadata(root.join("push")).is_err());
        assert!(target.join("keep.txt").exists());
    }
}

#[cfg(unix)]
#[test]
fn terminal_never_receives_pty_wakeup_writes_and_gets_unread_badge() {
    use std::time::SystemTime;

    let temp = tempfile::tempdir().unwrap();
    fs::create_dir(temp.path().join("connections")).unwrap();
    fs::create_dir(temp.path().join("inbox")).unwrap();

    let mut command = portable_pty::CommandBuilder::new("/bin/sh");
    command.args([
        "-c",
        "stty raw -echo; printf '\\033]7501;state=idle\\007ready'; sleep 30",
    ]);
    command.cwd(temp.path());
    let session = Session::start(command, 80, 24).unwrap();
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline && session.osc_snapshot().1.as_deref() != Some("idle") {
        thread::sleep(Duration::from_millis(20));
    }
    assert_eq!(session.osc_snapshot().1.as_deref(), Some("idle"));

    let pid = session.pid().unwrap();
    let key = "s-22222222222222222222222222222222";
    fs::write(
        temp.path()
            .join("connections")
            .join(format!("{pid}-test.json")),
        json!({"bosses": [key]}).to_string(),
    )
    .unwrap();
    let current = std::process::id();
    fs::write(
        temp.path().join("inbox").join(format!("{current}.json")),
        json!({
            "version": 1,
            "pid": current,
            "bosses": {
                key: {
                    "waiting": false,
                    "event_seq": 1,
                    "delivered_seq": 0,
                    "items": [{"key": "evt-claude", "kind": "task_end"}]
                }
            }
        })
        .to_string(),
    )
    .unwrap();

    let terminals = Terminals::default();
    terminals.lock().open.push(super::super::Running {
        id: 1,
        provider: "claude".into(),
        cwd: temp.path().into(),
        session: session.clone(),
        workspaces: Vec::new(),
        native: None,
        title_located: false,
        title_searched: None,
        started: SystemTime::now(),
        pending: 0,
        account: None,
        bot: None,
    });

    session.record_writes();
    let mut state = WakeupState::default();
    let mut notices = Vec::new();
    let t0 = Instant::now();
    scan_with(&terminals, temp.path(), &mut state, t0, |n| notices.push(n));
    assert_eq!(terminals.lock().open[0].pending, 0);
    assert!(notices.is_empty());

    scan_with(
        &terminals,
        temp.path(),
        &mut state,
        t0 + unread::DWELL,
        |n| notices.push(n),
    );
    assert_eq!(terminals.lock().open[0].pending, 1);
    assert_eq!(notices.len(), 1);
    assert!(
        session.recorded_writes().is_empty(),
        "unread scan must not write PTY keystrokes"
    );

    session.stop();
}
