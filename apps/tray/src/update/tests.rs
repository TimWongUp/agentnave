use super::*;
use std::collections::BTreeMap;

#[cfg(windows)]
mod manifest;

#[test]
fn notes_an_older_service() {
    let tools = tempfile::tempdir().unwrap();
    let site = tools.path().join("agentnave/lib/python3.12/site-packages");
    std::fs::create_dir_all(site.join("agentnave-0.1.0.dist-info")).unwrap();
    std::fs::create_dir_all(site.join("mcp-2.1.1.dist-info")).unwrap();
    let tools = Some(tools.path().to_path_buf());

    let note = service(&tools);
    assert_eq!(note["version"], "0.1.0");
    assert!(
        note["command"]
            .as_str()
            .unwrap()
            .ends_with(&format!("@v{VERSION}\""))
    );

    std::fs::rename(
        site.join("agentnave-0.1.0.dist-info"),
        site.join(format!("agentnave-{VERSION}.dist-info")),
    )
    .unwrap();
    assert!(service(&tools).is_null());
}

#[test]
fn an_automatic_check_is_due_after_its_interval_or_retry_after_no_answer() {
    let now = SystemTime::now();
    let ago = |seconds| Some(now - Duration::from_secs(seconds));
    let day = Duration::from_secs(24 * 60 * 60).as_secs();
    assert!(check_due(None, None, EVERY, now));
    assert!(!check_due(ago(60), ago(60), EVERY, now));
    assert!(check_due(ago(day), ago(day), EVERY, now));
    // The default interval comes due sooner than a daily setting.
    let four = Duration::from_secs(4 * 60 * 60);
    assert!(check_due(
        ago(four.as_secs()),
        ago(four.as_secs()),
        four,
        now
    ));
    assert!(!check_due(
        ago(four.as_secs()),
        ago(four.as_secs()),
        Duration::from_secs(day),
        now
    ));
    // No answer yet: retry after ten minutes rather than wait for the interval.
    assert!(!check_due(ago(9 * 60), None, EVERY, now));
    assert!(check_due(ago(10 * 60), None, EVERY, now));
    // An old answer and a recent failed attempt wait for the same ten minutes.
    assert!(!check_due(ago(9 * 60), ago(day), EVERY, now));
    assert!(check_due(ago(10 * 60), ago(day), EVERY, now));
}

#[test]
fn automatic_checks_run_every_four_hours_unless_the_app_setting_says_otherwise() {
    let interval = |value: Value| automatic_check_interval(value.as_object().unwrap());
    let hours = |hours: u64| Some(Duration::from_secs(hours * 60 * 60));
    assert_eq!(interval(json!({})), hours(4));
    assert_eq!(interval(json!({"updates": {}})), hours(4));
    assert_eq!(interval(json!({"updates": {"auto_check": true}})), hours(4));
    assert_eq!(interval(json!({"updates": {"check_hours": 4}})), hours(4));
    assert_eq!(interval(json!({"updates": {"check_hours": 24}})), hours(24));
    assert_eq!(
        interval(json!({"updates": {"auto_check": true, "check_hours": 12}})),
        hours(12)
    );
    assert_eq!(
        interval(json!({"updates": {"auto_check": false, "check_hours": 4}})),
        None
    );
    // Values this build cannot read must not turn the checks off or change their pace.
    assert_eq!(
        interval(json!({"updates": {"auto_check": "off"}})),
        hours(4)
    );
    assert_eq!(interval(json!({"updates": {"check_hours": 6}})), hours(4));
}

// `sleep` and `sh` come from Git for Windows on a CI runner, not from the OS; a plain Windows
// machine has neither, so the timeout path is covered on POSIX only.
#[cfg(unix)]
#[test]
fn a_command_over_its_limit_is_stopped_and_reported() {
    let mut slow = Command::new("sleep");
    slow.arg("30");
    let started = Instant::now();
    let error = output_within(slow, Duration::from_millis(100)).unwrap_err();
    assert!(error.contains("没有完成"), "{error}");
    assert!(started.elapsed() < Duration::from_secs(10));
    let mut fast = Command::new("sh");
    fast.args(["-c", "echo nope >&2; exit 3"]);
    let output = output_within(fast, Duration::from_secs(10)).unwrap();
    assert_eq!(output.status.code(), Some(3));
    assert_eq!(String::from_utf8_lossy(&output.stderr).trim(), "nope");
}

#[cfg(unix)]
#[test]
fn command_timeout_reaps_descendants_holding_output_pipes() {
    let mut command = Command::new("sh");
    command.args(["-c", "trap '' TERM; sleep 2 & wait"]);
    let started = Instant::now();
    assert!(output_within(command, Duration::from_millis(100)).is_err());
    assert!(started.elapsed() < Duration::from_secs(1));
}

#[test]
fn service_state_follows_the_upgrade() {
    let outdated = json!({"state": "outdated", "version": "0.1.0", "error": null, "command": "uv"});
    assert_eq!(
        service_state(outdated.clone(), Upgrade::Idle, &[]),
        outdated
    );
    assert_eq!(
        service_state(outdated.clone(), Upgrade::Running, &[]),
        json!({"state": "upgrading", "version": "0.1.0", "error": null})
    );
    let failed = service_state(outdated, Upgrade::Failed("uv 返回失败".into()), &[]);
    assert_eq!(
        (failed["state"].as_str(), failed["error"].as_str()),
        (Some("failed"), Some("uv 返回失败"))
    );
    assert_eq!(
        service_state(Value::Null, Upgrade::Done(Instant::now()), &[])["state"],
        "done"
    );
    assert_eq!(
        service_state(Value::Null, Upgrade::Failed("x".into()), &[]),
        json!({"state":"failed", "error":"x"})
    );
    assert_eq!(
        service_state(Value::Null, Upgrade::Installing, &[])["state"],
        "installing"
    );
}

#[test]
fn notes_keep_the_releases_after_this_app_newest_first() {
    let body = json!([
        {"version": "0.46.1", "notes": "a"},
        {"version": "0.48.0", "notes": "c"},
        {"version": "0.47.0", "notes": "b"},
        {"version": "0.49.0", "notes": "d"},
        {"version": "0.47.5"},
    ])
    .to_string();
    let notes = release_notes(Some(&body), "0.46.1", "0.48.0");
    let versions: Vec<_> = notes["items"]
        .as_array()
        .unwrap()
        .iter()
        .map(|item| item["version"].as_str().unwrap())
        .collect();
    assert_eq!(versions, ["0.48.0", "0.47.0"]);
    assert_eq!(notes["link"], Value::Null);
    assert_eq!(
        release_notes(Some(&body), "0.40.0", "0.48.0")["link"],
        RELEASES
    );
    let old = "https://github.com/TimWongUp/agentnave/releases/tag/v0.47.0";
    assert_eq!(
        release_notes(Some(old), "0.46.1", "0.47.0"),
        json!({"items": [], "link": old})
    );
    assert_eq!(
        release_notes(None, "0.46.1", "0.47.0"),
        json!({"items": [], "link": null})
    );
}

#[test]
fn notes_preserve_bilingual_notes_i18n_and_keep_legacy_string_compatibility() {
    let body = json!([
        {
            "version": "1.23.0",
            "notes": "- 中文更新说明",
            "notes_i18n": {"zh": "- 中文更新说明", "en": "- English release notes"}
        },
        {
            "version": "1.22.2",
            "notes": "- 旧版纯中文说明"
        },
        {
            "version": "1.22.3",
            "notes_i18n": {"zh": "- 仅中文双语字段"}
        },
    ])
    .to_string();
    let notes = release_notes(Some(&body), "1.22.1", "1.23.0");
    let items = notes["items"].as_array().unwrap();
    assert_eq!(items.len(), 3);
    assert_eq!(items[0]["version"], "1.23.0");
    assert_eq!(items[0]["notes_i18n"]["en"], "- English release notes");
    assert_eq!(items[0]["notes"], "- 中文更新说明");
    assert_eq!(items[1]["version"], "1.22.3");
    assert_eq!(items[1]["notes_i18n"]["zh"], "- 仅中文双语字段");
    assert_eq!(items[2]["version"], "1.22.2");
    assert_eq!(items[2]["notes"], "- 旧版纯中文说明");
    assert!(items[2]["notes_i18n"].is_null());
}

#[test]
fn the_updated_version_is_read_once() {
    let directory = tempfile::tempdir().unwrap();
    let dir = directory.path().join("app-data");
    assert_eq!(take_updated(&dir), None);
    write_updated(&dir, "0.48.0").unwrap();
    assert_eq!(take_updated(&dir).as_deref(), Some("0.48.0"));
    assert_eq!(take_updated(&dir), None);
}

#[test]
fn last_checked_is_utc_rfc3339() {
    let at = SystemTime::UNIX_EPOCH + Duration::from_secs(1_792_152_000);
    assert_eq!(rfc3339(at), "2026-10-16T12:00:00Z");
    assert_eq!(rfc3339(SystemTime::UNIX_EPOCH), "1970-01-01T00:00:00Z");
    let leap = SystemTime::UNIX_EPOCH + Duration::from_secs(951_782_400);
    assert_eq!(rfc3339(leap), "2000-02-29T00:00:00Z");
}

#[test]
fn extracts_embedded_wheel_from_gzip_archive_and_parses_proxy() {
    use std::io::Write;
    let wheel = extract_wheel(EMBEDDED_WHEEL, INSTALL_VERSION).expect("embedded wheel");
    assert!(wheel.starts_with(b"PK\x03\x04"));
    for entry in [
        format!("agentnave-{INSTALL_VERSION}.dist-info/METADATA"),
        format!("Version: {INSTALL_VERSION}\n"),
        format!("__version__ = \"{INSTALL_VERSION}\""),
    ] {
        assert!(
            wheel
                .windows(entry.len())
                .any(|bytes| bytes == entry.as_bytes()),
            "embedded wheel missing {entry}"
        );
    }
    let skills_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../skills");
    let mut bundled_skills: Vec<String> = std::fs::read_dir(&skills_dir)
        .unwrap()
        .filter_map(|entry| {
            let path = entry.unwrap().path();
            path.join("SKILL.md")
                .is_file()
                .then(|| path.file_name().unwrap().to_string_lossy().into_owned())
        })
        .collect();
    bundled_skills.sort();
    assert!(!bundled_skills.is_empty());
    for skill in bundled_skills {
        let entry = format!("agentnave/skills/{skill}/SKILL.md");
        assert!(
            wheel
                .windows(entry.len())
                .any(|bytes| bytes == entry.as_bytes()),
            "embedded wheel missing {entry}"
        );
    }
    if INSTALL_VERSION != VERSION {
        assert!(extract_wheel(EMBEDDED_WHEEL, VERSION).is_none());
    }
    let mut gz = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
    gz.write_all(b"tar-header-padding").unwrap();
    gz.write_all(EMBEDDED_WHEEL).unwrap();
    let archive = gz.finish().unwrap();
    assert_eq!(
        wheel_from_archive(&archive, INSTALL_VERSION).as_deref(),
        Some(wheel.as_slice())
    );
    assert_eq!(wheel_from_archive(&archive, "99.99.99"), None);

    let env = std::collections::BTreeMap::from([
        ("HTTPS_PROXY".to_owned(), "  ".to_owned()),
        ("all_proxy".to_owned(), "socks5://127.0.0.1:7890".to_owned()),
    ]);
    assert_eq!(
        proxy_url(&env).map(|u| u.to_string()).as_deref(),
        Some("socks5://127.0.0.1:7890")
    );
}

#[test]
fn a_service_at_or_above_this_build_is_left_alone() {
    // The claim is taken after the version check, so the second read decides: a version already
    // installed by another path must not be reinstalled over its running files.
    assert!(!should_install(Some("0.59.1"), "0.59.1"));
    assert!(!should_install(Some("0.60.0"), "0.59.1"));
    assert!(should_install(Some("0.58.0"), "0.59.1"));
    assert!(should_install(None, "0.59.1"));
    assert!(should_install(Some("1.17.4+told.5"), "1.17.5+tnew"));
    assert!(!should_install(Some("1.17.5+told"), "1.17.5+tnew"));
    assert_eq!(parse("1.17.5+t123.9"), vec![1, 17, 5]);
    assert_eq!(outdated_note(format!("{VERSION}+told")), Value::Null);
    assert_eq!(outdated_note("0.0.1+told".into())["version"], "0.0.1+told");
}

#[test]
fn build_status_disables_online_updates_in_dogfood() {
    let available = json!({"update":{"state":"available"}});
    let release = with_build_status(available.clone(), None);
    assert_eq!(release["update"], available["update"]);
    assert_eq!(release["dogfood"], Value::Null);
    let status = with_build_status(available.clone(), Some("fix-foo@1234abc"));
    assert_eq!(status["update"], Value::Null);
    assert_eq!(status["dogfood"], "fix-foo@1234abc");
    assert_eq!(status["version"], VERSION);
    assert_eq!(status["install_version"], INSTALL_VERSION);
    assert_eq!(
        with_build_status(available, crate::DOGFOOD)["dogfood"],
        json!(crate::DOGFOOD)
    );
}

#[test]
fn the_mirror_retry_changes_only_the_index_and_leaves_the_original_alone() {
    let dirs = ToolDirs {
        home: PathBuf::from("/home/u"),
        tools: PathBuf::from("/tools"),
        bin: PathBuf::from("/bin"),
        network: BTreeMap::new(),
    };
    let mirrored = with_mirror(&dirs).unwrap();
    assert_eq!(
        mirrored.network.get("UV_DEFAULT_INDEX").map(String::as_str),
        Some(MIRROR_INDEX)
    );
    assert!(
        dirs.network.is_empty(),
        "the caller's directories stay untouched"
    );
    for key in [
        "UV_DEFAULT_INDEX",
        "UV_INDEX",
        "UV_INDEX_URL",
        "UV_EXTRA_INDEX_URL",
        "PIP_INDEX_URL",
        "PIP_EXTRA_INDEX_URL",
    ] {
        let mut configured = dirs.clone();
        configured
            .network
            .insert(key.into(), "https://packages.example/simple".into());
        assert!(with_mirror(&configured).is_none(), "must preserve {key}");
        assert_eq!(configured.network[key], "https://packages.example/simple");
    }
}

#[test]
fn github_is_tried_before_the_mirrors() {
    if update_override().is_some() {
        // An explicit endpoint takes the first slot by design; this test covers the default order.
        return;
    }
    let endpoints = update_endpoints();
    let urls: Vec<String> = endpoints.iter().map(|(_, url)| url.to_string()).collect();
    assert!(urls.len() >= 3, "{urls:?}");
    // GitHub is the only source we control: a mirror must never be able to hide a release by
    // answering "no update" first.
    assert_eq!(urls[0], MANIFEST, "{urls:?}");
    assert!(
        endpoints.iter().skip(1).all(|(prefix, _)| prefix.is_some()),
        "{urls:?}"
    );
}

#[test]
fn guard_draining_blocks_and_stale_does_not_lock_permanently() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    assert!(guard::read_active(root).is_none());

    let (active, was_upgraded) = guard::enter_preflight(root, "1.20.0", "1.19.0").unwrap();
    assert!(!was_upgraded);
    assert_eq!(active.state, "draining");
    assert!(guard::blocking_message(root).is_some());

    // Stale draining timestamp is ignored so crashes cannot lock permanently.
    assert!(guard::read_active_at(root, active.updated_ms + 130_000).is_none());

    // Dead PID in draining is also ignored.
    let mut dead = active.clone();
    dead.pid = Some(999_999_999);
    fs::write(
        root.join(guard::GUARD_FILENAME),
        serde_json::to_vec(&dead).unwrap(),
    )
    .unwrap();
    assert!(guard::read_active(root).is_none());

    guard::clear(root);
    assert!(guard::read_active(root).is_none());
}

#[test]
fn guard_service_upgraded_persists_across_restart_until_matched_or_reverted() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let upgraded = guard::mark_service_upgraded(root, "1.20.0", "1.19.0").unwrap();
    assert!(upgraded.is_service_upgraded());

    // Restart with old App while service is still ahead: keep protection active.
    let kept = guard::reconcile_on_startup(root, "1.19.0", Some("1.20.0"));
    assert!(kept.as_ref().is_some_and(|g| g.is_service_upgraded()));
    assert!(guard::blocking_message(root).is_some());

    // Retrying preflight while already service_upgraded must not downgrade state to draining.
    let (rechecked, was_upgraded) = guard::enter_preflight(root, "1.20.0", "1.19.0").unwrap();
    assert!(was_upgraded);
    assert!(rechecked.is_service_upgraded());

    // Restart after App catches up: guard clears automatically.
    assert!(guard::reconcile_on_startup(root, "1.20.0", Some("1.20.0")).is_none());
    assert!(guard::read_active(root).is_none());

    // If service was manually rolled back so it is no longer ahead, startup clears guard too.
    guard::mark_service_upgraded(root, "1.20.0", "1.19.0").unwrap();
    assert!(guard::reconcile_on_startup(root, "1.19.0", Some("1.19.0")).is_none());
    assert!(guard::read_active(root).is_none());
}

#[test]
fn preflight_connections_handles_first_install_stale_idle_busy_and_unverified() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let now = guard::now_ms();

    // First install / no connections directory: immediately clean.
    assert!(guard::preflight_connections(root, now, Duration::from_millis(50)).is_empty());

    let conns = root.join("connections");
    fs::create_dir_all(&conns).unwrap();
    let pid = std::process::id();

    // Ended connection and dead-PID stale connection are ignored.
    fs::write(
        conns.join(format!("{pid}-ended.json")),
        json!({"version": 1, "host": "claude", "ended_ms": now}).to_string(),
    )
    .unwrap();
    fs::write(
        conns.join("999999999-dead.json"),
        json!({"version": 1, "host": "codex"}).to_string(),
    )
    .unwrap();
    assert!(guard::preflight_connections(root, now, Duration::from_millis(50)).is_empty());

    // Verified idle connection checked after guard started -> clean.
    fs::write(
        conns.join(format!("{pid}-idle.json")),
        json!({
            "version": 1,
            "host": "codex",
            "activity": {
                "verified": true,
                "restart_safe": true,
                "in_flight": 0,
                "blockers": [],
                "checked_ms": now + 10
            }
        })
        .to_string(),
    )
    .unwrap();
    assert!(guard::preflight_connections(root, now, Duration::from_millis(50)).is_empty());

    // Busy connection with unread results -> returns structured blocker.
    fs::write(
        conns.join(format!("{pid}-busy.json")),
        json!({
            "version": 1,
            "host": "claude",
            "activity": {
                "verified": true,
                "restart_safe": false,
                "in_flight": 0,
                "blockers": [{"kind": "unread_result", "count": 1, "summary": "1 条未收结果", "action": "请先收取结果"}],
                "checked_ms": now + 10
            }
        })
        .to_string(),
    )
    .unwrap();
    let busy = guard::preflight_connections(root, now, Duration::from_millis(50));
    assert_eq!(busy.len(), 1);
    assert_eq!(busy[0].kind, "unread_result");
    assert_eq!(busy[0].source, "claude");

    // Legacy / unupgraded host connection without activity -> unverified_host blocker.
    fs::remove_file(conns.join(format!("{pid}-busy.json"))).unwrap();
    fs::write(
        conns.join(format!("{pid}-legacy.json")),
        json!({"version": 1, "host": "pi"}).to_string(),
    )
    .unwrap();
    let legacy = guard::preflight_connections(root, now, Duration::from_millis(50));
    assert_eq!(legacy.len(), 1);
    assert_eq!(legacy[0].kind, "unverified_host");
    assert_eq!(legacy[0].source, "pi");
}

#[test]
fn service_classification_epoch_advance_and_symlink_preflight() {
    assert_eq!(
        classify_service_state(None, "1.20.0", "1.19.0"),
        Some(ServiceUpgradeOutcome::NotInstalled)
    );
    assert_eq!(
        classify_service_state(Some("1.20.0"), "1.20.0", "1.19.0"),
        Some(ServiceUpgradeOutcome::AlreadyAhead("1.20.0".into()))
    );
    assert_eq!(
        classify_service_state(Some("1.19.0"), "1.19.0", "1.19.0"),
        Some(ServiceUpgradeOutcome::AlreadyMatched)
    );
    assert_eq!(
        classify_service_state(Some("1.19.0"), "1.20.0", "1.19.0"),
        None
    );

    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let (g1, _) = guard::enter_preflight(root, "1.20.0", "1.19.0").unwrap();
    let epoch2 = guard::advance_epoch(root).unwrap();
    assert!(epoch2 > g1.started_ms);
    assert_eq!(
        guard::preflight_error_blocker("boom").kind,
        "preflight_error"
    );

    #[cfg(unix)]
    {
        let real_root = dir.path().join("real");
        let link_root = dir.path().join("link");
        fs::create_dir_all(&real_root).unwrap();
        std::os::unix::fs::symlink(&real_root, &link_root).unwrap();
        let err = guard::enter_preflight(&link_root, "1.20.0", "1.19.0").unwrap_err();
        assert!(err.contains("符号链接"), "{err}");
        let blockers = guard::preflight_connections(&link_root, epoch2, Duration::from_millis(10));
        assert_eq!(blockers.len(), 1);
        assert_eq!(blockers[0].kind, "invalid_data_root");
    }
}

#[test]
fn heartbeat_concurrency_never_reverts_epoch_upgraded_or_clear() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let (g1, _) = guard::enter_preflight(root, "1.20.0", "1.19.0").unwrap();
    let mut hb =
        guard::GuardHeartbeat::start_with_interval(root.to_path_buf(), Duration::from_millis(5));
    thread::sleep(Duration::from_millis(20));

    let epoch2 = guard::advance_epoch(root).unwrap();
    assert!(epoch2 > g1.started_ms);
    thread::sleep(Duration::from_millis(20));
    let after_epoch = guard::read_active(root).unwrap();
    assert!(after_epoch.started_ms >= epoch2);

    guard::mark_service_upgraded(root, "1.20.0", "1.19.0").unwrap();
    thread::sleep(Duration::from_millis(20));
    let after_upgrade = guard::read_active(root).unwrap();
    assert!(after_upgrade.is_service_upgraded());

    hb.stop();
    guard::clear(root);
    thread::sleep(Duration::from_millis(20));
    assert!(guard::read_active(root).is_none());
}

#[test]
fn format_upgrade_and_update_preflight_are_mutually_exclusive_and_lease_scoped() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();

    // 1. Active format upgrade blocks update preflight and cannot be cleared by another lease.
    let fmt_guard = guard::enter_format_upgrade(root, "1.19.1").unwrap();
    assert_eq!(fmt_guard.owner.as_deref(), Some("bots_format_upgrade"));
    let err = guard::enter_preflight(root, "1.20.0", "1.19.1").unwrap_err();
    assert!(err.contains("专业员工配置"));
    assert!(!guard::clear_owned(root, Some("wrong-lease")));
    assert!(guard::advance_epoch_owned(root, Some("wrong-lease")).is_err());
    assert_eq!(
        guard::read_active(root).unwrap().lease_id,
        fmt_guard.lease_id
    );
    assert!(guard::clear_owned(root, fmt_guard.lease_id.as_deref()));
    assert!(guard::read_active(root).is_none());

    // 2. Active update preflight blocks format upgrade and cannot be cleared by another lease.
    let (upd_guard, was_upgraded) = guard::enter_preflight(root, "1.20.0", "1.19.1").unwrap();
    assert!(!was_upgraded);
    assert!(guard::enter_format_upgrade(root, "1.19.1").is_err());
    assert!(!guard::clear_owned(root, Some("other-lease")));
    assert!(guard::read_active(root).is_some());
    assert!(guard::clear_owned(root, upd_guard.lease_id.as_deref()));
    assert!(guard::read_active(root).is_none());

    // 3. `clear_owned` never clears a persisted `service_upgraded` guard even with its own lease.
    let upgraded = guard::mark_service_upgraded(root, "1.20.0", "1.19.1").unwrap();
    assert!(guard::enter_format_upgrade(root, "1.19.1").is_err());
    assert!(!guard::clear_owned(root, upgraded.lease_id.as_deref()));
    assert!(guard::read_active(root).is_some_and(|g| g.is_service_upgraded()));
    guard::clear(root);
}

#[test]
fn update_guard_messages_and_blockers_are_english_without_cjk_in_en_mode() {
    crate::preferences::general::with_test_language("en", || {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();

        let (draining, _) = guard::enter_preflight(root, "1.20.0", "1.19.1").unwrap();
        let draining_msg = draining.blocking_message();
        let draining_status = draining.to_status_value();
        assert_eq!(
            draining_status["message"].as_str(),
            Some(draining_msg.as_str())
        );
        assert!(draining_msg.contains("Preparing to update to v1.20.0"));

        let lease_err = guard::advance_epoch_owned(root, Some("wrong-lease")).unwrap_err();
        guard::clear(root);

        let fmt_guard = guard::enter_format_upgrade(root, "1.19.1").unwrap();
        let fmt_msg = fmt_guard.blocking_message();
        assert!(fmt_msg.contains("Specialist"));
        guard::clear(root);

        let upgraded = guard::mark_service_upgraded(root, "1.20.0", "1.19.1").unwrap();
        let upgraded_msg = upgraded.blocking_message();
        assert!(upgraded_msg.contains("v1.20.0"));
        assert!(upgraded_msg.contains("v1.19.1"));
        guard::clear(root);

        let expired_err = guard::advance_epoch_owned(root, None).unwrap_err();
        let err_blocker = guard::preflight_error_blocker("boom");
        let one_summary = guard::blockers_summary(std::slice::from_ref(&err_blocker));
        let two_summary = guard::blockers_summary(&[err_blocker.clone(), err_blocker.clone()]);

        for msg in [
            draining_msg,
            fmt_msg,
            upgraded_msg,
            lease_err,
            expired_err,
            err_blocker.summary,
            err_blocker.action,
            one_summary,
            two_summary,
        ] {
            assert!(
                !msg.chars().any(|c| ('\u{3400}'..='\u{9fff}').contains(&c)),
                "unexpected CJK in English guard message: {msg}"
            );
            assert!(
                !msg.chars().any(|c| "：（）「」、。！？".contains(c)),
                "unexpected Chinese punctuation in English guard message: {msg}"
            );
        }
    });
}
