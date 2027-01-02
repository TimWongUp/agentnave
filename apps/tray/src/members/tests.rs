use super::*;
use crate::data::Reader;

#[test]
fn migration_freezes_open_scenes_and_keeps_defaults_and_explicit_selections() {
    let dir = tempfile::tempdir().unwrap();
    let mut original = document();
    original["modes"].as_object_mut().unwrap().remove("task");
    original["defaults"] = json!({"task": {"codex": "gpt-6.1-sol"}});
    save(dir.path(), &original).unwrap();
    let detected = json!({"claude": {"installed": true}, "codex": {"installed": false}});
    migrate(dir.path(), &detected, false).unwrap();
    let migrated = read(dir.path()).unwrap().unwrap();
    assert_eq!(migrated["clis"], original["clis"]);
    assert_eq!(
        migrated["modes"]["discussion"],
        original["modes"]["discussion"]
    );
    assert_eq!(
        migrated["modes"]["task"],
        json!({
            "claude": {"models": [], "overrides": {}},
            "codex": {"models": [], "overrides": {}, "default": "gpt-6.1-sol"}
        })
    );
    assert!(migrated.get("defaults").is_none());
    // A later installation must not expand the frozen list on the next App start.
    let bytes = fs::read(dir.path().join(FILE)).unwrap();
    migrate(dir.path(), &json!({"grok": {"installed": true}}), true).unwrap();
    assert_eq!(fs::read(dir.path().join(FILE)).unwrap(), bytes);
}

#[test]
fn migration_creates_installed_cli_lists_for_an_existing_boss() {
    let dir = tempfile::tempdir().unwrap();
    migrate(dir.path(), &json!({"codex": {"installed": true}}), true).unwrap();
    let migrated = read(dir.path()).unwrap().unwrap();
    assert_eq!(migrated["clis"], json!({}));
    for mode in MODES {
        assert_eq!(
            migrated["modes"][mode],
            json!({"codex": {"models": [], "overrides": {}}})
        );
    }
}

#[test]
fn a_boss_that_still_needs_repair_counts_as_used_before() {
    let dir = tempfile::tempdir().unwrap();
    let hosts = |status: &str, entry: bool| json!({"hosts": [{"id": "codex", "status": status, "layers": [{"has_entry": entry}]}]});
    assert!(used_before(dir.path(), &hosts("connected", true)));
    assert!(used_before(dir.path(), &hosts("needs_attention", true)));
    // A broken config of a boss never connected is no sign of earlier use.
    assert!(!used_before(dir.path(), &hosts("needs_attention", false)));
    assert!(!used_before(dir.path(), &hosts("available", false)));
    assert!(!used_before(dir.path(), &Value::Null));
}

#[test]
fn migration_leaves_a_fresh_install_without_a_file() {
    let dir = tempfile::tempdir().unwrap();
    migrate(dir.path(), &json!({"codex": {"installed": true}}), false).unwrap();
    assert!(!dir.path().join(FILE).exists());
}

#[test]
fn connecting_a_boss_keeps_existing_settings_and_confirms_only_missing_entries() {
    let dir = tempfile::tempdir().unwrap();
    let original = document();
    save(dir.path(), &original).unwrap();
    confirm_host(dir.path(), "codex@work", false).unwrap();
    let confirmed = read(dir.path()).unwrap().unwrap();
    assert_eq!(confirmed["clis"], original["clis"]);
    assert_eq!(confirmed["modes"]["task"], original["modes"]["task"]);
    assert_eq!(
        confirmed["modes"]["discussion"]["codex"],
        json!({"models": [], "overrides": {}})
    );
}

#[test]
fn connecting_a_boss_creates_its_cli_only_and_maps_host_rows() {
    for (id, provider) in [("claude-desktop", "claude"), ("workbuddy", "codebuddy")] {
        let dir = tempfile::tempdir().unwrap();
        confirm_host(dir.path(), id, false).unwrap();
        let confirmed = read(dir.path()).unwrap().unwrap();
        assert_eq!(confirmed["clis"], json!({}));
        for mode in MODES {
            assert_eq!(
                confirmed["modes"][mode],
                json!({provider: {"models": [], "overrides": {}}})
            );
        }
        let bytes = fs::read(dir.path().join(FILE)).unwrap();
        confirm_host(dir.path(), "hermes", false).unwrap();
        assert_eq!(fs::read(dir.path().join(FILE)).unwrap(), bytes);
    }
    // A first boss that is no employee still writes empty lists, so a later start-up does not
    // migrate every installed CLI in.
    let dir = tempfile::tempdir().unwrap();
    confirm_host(dir.path(), "hermes", false).unwrap();
    let confirmed = read(dir.path()).unwrap().unwrap();
    assert_eq!(confirmed["modes"], json!({"task": {}, "discussion": {}}));
}

fn document() -> Value {
    json!({
        "version": 1,
        "clis": {"codex": {"models": {
            "gpt-6.1-sol": {
                "efforts": ["medium", "high", "xhigh"],
                "effort": "high",
                "options": {"timeout": 60, "budget": 2.5},
                "notes": "多文件实现"
            },
            "gpt-6-luna": {}
        }}},
        "modes": {
            "task": {"codex": {
                "models": ["gpt-6.1-sol"],
                "default": "gpt-6.1-sol",
                "overrides": {"gpt-6.1-sol": {"effort": "medium"}}
            }},
            "discussion": {}
        }
    })
}

#[test]
fn disabling_the_last_clis_preserves_each_scene_until_reenabled() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let mut original = document();
    original["modes"]["discussion"] = json!({
        "codex": {"models": ["gpt-6-luna"], "default": "gpt-6-luna",
                  "overrides": {"gpt-6-luna": {"notes": "讨论"}}},
        "claude": {"models": []}
    });
    save(root, &original).unwrap();
    let mut disabled = original.clone();
    disabled["modes"] = json!({"task": {}, "discussion": {}});
    save(root, &disabled).unwrap();
    assert_eq!(read(root).unwrap().unwrap(), disabled);
    let expected = json!({
        "codex": {"task": original["modes"]["task"]["codex"],
                  "discussion": original["modes"]["discussion"]["codex"]},
        "claude": {"discussion": {"models": []}}
    });
    let file = root.join(DISABLED_FILE);
    assert_eq!(
        serde_json::from_slice::<Value>(&fs::read(&file).unwrap()).unwrap(),
        json!({"version": 1, "providers": expected})
    );
    assert_eq!(state(root, false)["disabled_members"], expected);
    disabled["modes"]["task"] = original["modes"]["task"].clone();
    save(root, &disabled).unwrap();
    assert_eq!(
        json!(read_disabled(root)),
        json!({"claude": expected["claude"]})
    );
    confirm_host(root, "claude-desktop", false).unwrap();
    let restored = read(root).unwrap().unwrap();
    assert_eq!(restored["modes"]["task"], original["modes"]["task"]);
    assert_eq!(
        restored["modes"]["discussion"],
        json!({"claude": {"models": []}})
    );
    assert_eq!(restored["clis"], original["clis"]);
    assert!(!file.exists());
}

#[test]
fn reconnect_restores_only_saved_scenes_and_repairs_removed_model_references() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let mut original = document();
    original["clis"]["codex"]["allowed_models"] = json!(null);
    original["clis"]["codex"]["models"]["extra"] = json!({});
    original["modes"]["task"]["codex"] = json!({
        "models": ["gpt-6-luna"], "default": "gpt-6.1-sol",
        "overrides": {"extra": {"effort": "high"}}
    });
    save(root, &original).unwrap();
    let mut disabled = original.clone();
    disabled["modes"]["task"] = json!({});
    save(root, &disabled).unwrap();
    assert_eq!(
        read_disabled(root)["codex"],
        json!({"task": original["modes"]["task"]["codex"]})
    );
    disabled["clis"] = json!({});
    save(root, &disabled).unwrap();
    confirm_host(root, "codex@work", false).unwrap();
    let restored = read(root).unwrap().unwrap();
    assert_eq!(
        restored["clis"]["codex"]["models"],
        json!({"gpt-6-luna": {}, "gpt-6.1-sol": {}, "extra": {}})
    );
    original["modes"]["task"]["codex"]["models"] = json!(["gpt-6-luna", "gpt-6.1-sol"]);
    assert_eq!(restored["modes"], original["modes"]);
    assert!(!root.join(DISABLED_FILE).exists());
}

#[test]
fn legacy_disabled_clis_have_no_inferred_scenes_until_connected() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let mut legacy = document();
    legacy["modes"]["task"] = json!({});
    save(root, &legacy).unwrap();
    assert_eq!(read(root).unwrap().unwrap(), legacy);
    assert_eq!(state(root, false)["disabled_members"], json!({}));
    assert!(!root.join(DISABLED_FILE).exists());
    confirm_host(root, "codex", false).unwrap();
    let connected = read(root).unwrap().unwrap();
    for mode in MODES {
        assert_eq!(
            connected["modes"][mode]["codex"],
            json!({"models": [], "overrides": {}})
        );
    }
}

#[test]
fn invalid_disabled_settings_never_block_members_and_retired_clis_are_ignored() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    save(root, &document()).unwrap();
    let file = root.join(DISABLED_FILE);
    for broken in [
        "{",
        r#"{"version":1,"providers":{"claude":{}}}"#,
        r#"{"version":1,"providers":{"claude":{"task":{"models":[42]}}}}"#,
    ] {
        fs::write(&file, broken).unwrap();
        assert_eq!(read(root).unwrap().unwrap(), document());
        let result = state(root, false);
        assert_eq!(result["document"], document());
        assert!(result["error"].is_null());
        assert_eq!(result["disabled_members"], json!({}));
    }
    let scenes = json!({"task": {"models": []}});
    fs::write(
        &file,
        json!({"version": 1, "providers": {"devin": {}, "claude": scenes}}).to_string(),
    )
    .unwrap();
    assert_eq!(json!(read_disabled(root)), json!({"claude": scenes}));
}

#[test]
fn save_writes_stash_before_members_and_prunes_reenabled_last() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let mut original = document();
    original["modes"]["discussion"] = json!({"claude": {"models": []}});
    save(root, &original).unwrap();

    // Disable claude first so it sits in the stash.
    let mut claude_off = original.clone();
    claude_off["modes"]["discussion"] = json!({});
    save(root, &claude_off).unwrap();
    assert!(read_disabled(root).contains_key("claude"));

    // Now simultaneously disable codex and re-enable claude, recording exact write sequence.
    let mut swapped = claude_off.clone();
    swapped["modes"]["task"] = json!({});
    swapped["modes"]["discussion"] = json!({"claude": {"models": []}});
    let events = std::cell::RefCell::new(Vec::<String>::new());
    save_with(
        root,
        &swapped,
        |r, doc| {
            events.borrow_mut().push("members".into());
            write_atomic(r, FILE, doc)
        },
        |r, providers| {
            let mut keys: Vec<String> = providers.keys().cloned().collect();
            keys.sort();
            events
                .borrow_mut()
                .push(format!("disabled:{}", keys.join(",")));
            save_disabled(r, providers)
        },
    )
    .unwrap();
    assert_eq!(
        events.into_inner(),
        vec!["disabled:claude,codex", "members", "disabled:codex"]
    );
    assert_eq!(read(root).unwrap().unwrap(), swapped);
    assert_eq!(
        read_disabled(root)["codex"],
        json!({"task": original["modes"]["task"]["codex"]})
    );
    assert!(!read_disabled(root).contains_key("claude"));
}

#[test]
fn save_failure_paths_never_lose_settings_or_desync_ui() {
    // 1. Phase 1 stash write fails -> save returns Err and members.json stays untouched.
    let dir1 = tempfile::tempdir().unwrap();
    let root1 = dir1.path();
    let original = document();
    save(root1, &original).unwrap();
    let mut disabled = original.clone();
    disabled["modes"]["task"] = json!({});
    let err = save_with(
        root1,
        &disabled,
        |r, doc| write_atomic(r, FILE, doc),
        |_, _| Err("disk full".into()),
    )
    .unwrap_err();
    assert!(err.contains("disk full"));
    assert_eq!(read(root1).unwrap().unwrap(), original);
    assert!(!root1.join(DISABLED_FILE).exists());

    // 2. Phase 2 members.json write fails -> save returns Err, original members.json stays
    // intact, and Phase 1 stash is rolled back cleanly.
    let dir2 = tempfile::tempdir().unwrap();
    let root2 = dir2.path();
    save(root2, &original).unwrap();
    let err = save_with(
        root2,
        &disabled,
        |_, _| Err("members write failed".into()),
        save_disabled,
    )
    .unwrap_err();
    assert!(err.contains("members write failed"));
    assert_eq!(read(root2).unwrap().unwrap(), original);
    assert!(!root2.join(DISABLED_FILE).exists());

    // 3. Phase 3 prune fails after members.json committed -> save returns Ok (UI matches disk),
    // state() hides the stale entry for the enabled provider, and the next save cleans it up.
    let dir3 = tempfile::tempdir().unwrap();
    let root3 = dir3.path();
    save(root3, &original).unwrap();
    save(root3, &disabled).unwrap();
    assert!(read_disabled(root3).contains_key("codex"));
    save_with(
        root3,
        &original,
        |r, doc| write_atomic(r, FILE, doc),
        |_, _| Err("prune failed".into()),
    )
    .unwrap();
    assert_eq!(read(root3).unwrap().unwrap(), original);
    assert_eq!(state(root3, false)["disabled_members"], json!({}));
    save(root3, &original).unwrap();
    assert!(!root3.join(DISABLED_FILE).exists());
}

#[test]
fn corrupt_disabled_stash_is_preserved_and_backed_up_before_overwriting() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let original = document();
    save(root, &original).unwrap();

    let stash = root.join(DISABLED_FILE);
    let broken_bytes = b"{\"version\": 1, \"providers\": BROKEN";
    fs::write(&stash, broken_bytes).unwrap();

    // Saving without disabling any provider must NOT overwrite the corrupt stash.
    let mut edited = original.clone();
    edited["clis"]["codex"]["models"]["gpt-6.1-sol"]["notes"] = json!("修改说明");
    save(root, &edited).unwrap();
    assert_eq!(fs::read(&stash).unwrap(), broken_bytes);
    assert!(!root.join("members-disabled.corrupt.json").exists());

    // Disabling a provider backs up the corrupt file first, then writes a valid new stash.
    let mut disabled = edited.clone();
    disabled["modes"]["task"] = json!({});
    save(root, &disabled).unwrap();
    assert_eq!(
        fs::read(root.join("members-disabled.corrupt.json")).unwrap(),
        broken_bytes
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = fs::metadata(root.join("members-disabled.corrupt.json"))
            .unwrap()
            .permissions()
            .mode()
            & 0o777;
        assert_eq!(
            mode, 0o600,
            "corrupt stash backup must use private 0o600 permissions"
        );
    }
    assert_eq!(
        read_disabled(root)["codex"],
        json!({"task": edited["modes"]["task"]["codex"]})
    );

    // A second corruption uses a non-clobbering numbered backup filename.
    let broken_bytes_2 = b"{still broken}";
    fs::write(&stash, broken_bytes_2).unwrap();
    save(root, &edited).unwrap();
    save(root, &disabled).unwrap();
    assert_eq!(
        fs::read(root.join("members-disabled.corrupt.json")).unwrap(),
        broken_bytes
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = fs::metadata(root.join("members-disabled.corrupt.json"))
            .unwrap()
            .permissions()
            .mode()
            & 0o777;
        assert_eq!(
            mode, 0o600,
            "corrupt stash backup must use private 0o600 permissions"
        );
    }
    assert_eq!(
        fs::read(root.join("members-disabled.corrupt.1.json")).unwrap(),
        broken_bytes_2
    );
}

#[test]
fn review_4_save_and_confirm_host_serialize_on_controlled_interleaving() {
    use std::sync::mpsc;
    use std::thread;
    use std::time::Duration;

    let dir = tempfile::tempdir().unwrap();
    let root = dir.path().to_path_buf();
    let original = document();
    save(&root, &original).unwrap();

    let mut disable_codex = original.clone();
    disable_codex["modes"]["task"] = json!({});

    let (tx_entered, rx_entered) = mpsc::channel();
    let (tx_proceed, rx_proceed) = mpsc::channel();
    let (tx_b_started, rx_b_started) = mpsc::channel();
    let (tx_b_done, rx_b_done) = mpsc::channel();

    let root_a = root.clone();
    let handle_a = thread::spawn(move || {
        save_with(
            &root_a,
            &disable_codex,
            |r, doc| {
                tx_entered.send(()).unwrap();
                let _ = rx_proceed.recv_timeout(Duration::from_secs(2));
                write_atomic(r, FILE, doc)
            },
            save_disabled,
        )
        .unwrap();
    });

    rx_entered.recv_timeout(Duration::from_secs(2)).unwrap();

    let root_b = root.clone();
    let handle_b = thread::spawn(move || {
        tx_b_started.send(()).unwrap();
        confirm_host(&root_b, "claude", false).unwrap();
        tx_b_done.send(()).unwrap();
    });

    rx_b_started.recv_timeout(Duration::from_secs(2)).unwrap();
    // Wait briefly: on unlocked code Thread B races ahead and finishes here; on locked code it
    // stays blocked on MEMBERS_LOCK until Thread A commits and releases the lock.
    let _ = rx_b_done.recv_timeout(Duration::from_millis(80));
    tx_proceed.send(()).unwrap();

    handle_a.join().unwrap();
    handle_b.join().unwrap();

    let after = read(&root).unwrap().unwrap();
    assert!(
        after["modes"]["task"].get("claude").is_some(),
        "newly connected claude must not be lost by interleaved save"
    );
    assert!(
        after["modes"]["task"].get("codex").is_none(),
        "disabled codex must stay disabled"
    );
    assert_eq!(
        read_disabled(&root).get("codex"),
        Some(&json!({"task": original["modes"]["task"]["codex"]})),
        "codex disabled stash must remain intact"
    );
}

#[test]
fn review_5_read_errors_on_members_or_disabled_refuse_writes_without_data_loss() {
    // 5a. Corrupt members.json must make save() fail instead of silently overwriting without stashing.
    let dir1 = tempfile::tempdir().unwrap();
    let root1 = dir1.path();
    fs::write(root1.join(FILE), b"{corrupt").unwrap();
    let mut disabled = document();
    disabled["modes"]["task"] = json!({});
    assert!(
        save(root1, &disabled).is_err(),
        "save() must refuse when existing members.json cannot be read/parsed"
    );
    assert_eq!(fs::read(root1.join(FILE)).unwrap(), b"{corrupt");

    // 5b. IoError reading members-disabled.json (simulated cross-platform by a directory at that
    // path) must fail both save() and confirm_host() without mutating members.json.
    let dir2 = tempfile::tempdir().unwrap();
    let root2 = dir2.path();
    let original = document();
    save(root2, &original).unwrap();
    fs::create_dir(root2.join(DISABLED_FILE)).unwrap();

    // confirm_host on an unconfirmed provider must fail instead of enabling with empty scenes.
    assert!(
        confirm_host(root2, "claude", false).is_err(),
        "confirm_host must fail on members-disabled.json IoError"
    );
    assert_eq!(read(root2).unwrap().unwrap(), original);

    // save() when only editing (no newly disabled provider) must also fail rather than ignoring IoError.
    let mut edited = original.clone();
    edited["clis"]["codex"]["models"]["gpt-6.1-sol"]["notes"] = json!("new note");
    assert!(
        save(root2, &edited).is_err(),
        "save() must fail on members-disabled.json IoError even when no provider is newly disabled"
    );
    assert_eq!(read(root2).unwrap().unwrap(), original);
}

#[test]
fn toggle_provider_route_stashes_and_restores_exact_scenes_and_validates_payload() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path().to_path_buf();
    let reader = Reader::new(root.clone());

    // Discussion-only codex with custom default & override.
    let mut initial = document();
    initial["modes"]["discussion"] = json!({
        "codex": {
            "models": ["gpt-6-luna"],
            "default": "gpt-6-luna",
            "overrides": {"gpt-6-luna": {"notes": "只开会"}}
        }
    });
    initial["modes"]["task"] = json!({});
    save(&root, &initial).unwrap();

    // Method, action header, and payload validation.
    assert_eq!(
        reader
            .request("GET", "/app/members/toggle", Some("1"), b"{}")
            .status,
        405
    );
    assert_eq!(
        reader
            .request(
                "POST",
                "/app/members/toggle",
                None,
                br#"{"provider":"codex","enabled":false}"#,
            )
            .status,
        403
    );
    assert_eq!(
        reader
            .request(
                "POST",
                "/app/members/toggle",
                Some("1"),
                br#"{"provider":"unknown","enabled":false}"#,
            )
            .status,
        400
    );

    // Toggle OFF via HTTP route -> stashes discussion-only config & returns updated doc + disabled_members.
    let off = reader.request(
        "POST",
        "/app/members/toggle",
        Some("1"),
        br#"{"provider":"codex","enabled":false}"#,
    );
    assert_eq!(off.status, 200);
    let off_json: Value = serde_json::from_slice(&off.body).unwrap();
    assert_eq!(
        off_json["document"]["modes"],
        json!({"task": {}, "discussion": {}})
    );
    assert_eq!(
        off_json["disabled_members"]["codex"]["discussion"]["default"],
        "gpt-6-luna"
    );

    // Toggle ON via HTTP route -> restores ONLY discussion (task stays empty) and clears stash.
    let on = reader.request(
        "POST",
        "/app/members/toggle",
        Some("1"),
        br#"{"provider":"codex","enabled":true}"#,
    );
    assert_eq!(on.status, 200);
    let on_json: Value = serde_json::from_slice(&on.body).unwrap();
    assert!(on_json["document"]["modes"]["task"].get("codex").is_none());
    assert_eq!(
        on_json["document"]["modes"]["discussion"]["codex"],
        initial["modes"]["discussion"]["codex"]
    );
    assert_eq!(on_json["disabled_members"], json!({}));
    assert!(!root.join(DISABLED_FILE).exists());
}

#[test]
fn codex_source_accepts_only_known_installations() {
    for source in ["desktop", "standalone"] {
        let mut doc = document();
        doc["clis"]["codex"]["executable_source"] = json!(source);
        assert!(validate(&doc).is_ok());
    }
    for source in [json!("auto"), json!("unknown"), json!(null), json!(1)] {
        let mut doc = document();
        doc["clis"]["codex"]["executable_source"] = source;
        assert!(validate(&doc).is_err());
    }
    let mut doc = document();
    doc["clis"]["claude"] = json!({"models": {}, "executable_source": "desktop"});
    assert!(validate(&doc).is_err());
}

#[test]
fn accepts_the_contract_example_and_rejects_structural_or_reference_errors() {
    validate(&document()).unwrap();
    validate(&empty()).unwrap();
    let mut deepseek = document();
    deepseek["clis"]["deepseek"] = json!({"models": {"deepseek-flash": {"effort": "max"}}});
    deepseek["modes"]["task"]["deepseek"] = json!({"models": ["deepseek-flash"]});
    validate(&deepseek).unwrap();
    // Review seats live in review.json and may name models no longer configured.
    let mut members_with_review = document();
    members_with_review["review"] = json!({});
    assert!(validate(&members_with_review).is_err());
    let mut review = json!({"version": 1, "seats": {
        "correctness-reviewer": {"provider": "deepseek", "model": "gone", "effort": "max"},
        "security-reviewer": {"provider": "codex", "model": "gpt-6.1-sol"}
    }});
    validate_review(&review).unwrap();
    for seat in [
        json!({"other-reviewer": {"provider": "codex", "model": "m"}}),
        json!({"security-reviewer": {"provider": "other", "model": "m"}}),
        json!({"security-reviewer": {"provider": "codex"}}),
        json!({"security-reviewer": {"provider": "codex", "model": " "}}),
        json!({"security-reviewer": {"provider": "codex", "model": "m", "effort": 1}}),
        json!({"security-reviewer": {"provider": "codex", "model": "m", "extra": 1}}),
    ] {
        review["seats"] = seat.clone();
        assert!(validate_review(&review).is_err(), "{seat}");
    }
    for key in ["version", "clis", "modes"] {
        let mut missing = empty();
        missing.as_object_mut().unwrap().remove(key);
        assert!(validate(&missing).is_err(), "{key}");
    }
    for pointer in ["/clis/codex", "/modes/task/codex"] {
        let mut missing = document();
        let entry = missing.pointer_mut(pointer).unwrap();
        entry.as_object_mut().unwrap().remove("models");
        assert!(validate(&missing).is_err(), "{pointer}");
    }
    let cases: Vec<(&str, Value)> = vec![
        ("/extra", json!(true)),
        ("/version", json!(2)),
        ("/clis/other", json!({"models": {}})),
        ("/clis/codex/extra", json!({})),
        ("/clis/codex/models/gpt-6-luna/unknown", json!(1)),
        (
            "/clis/codex/models/gpt-6-luna/options",
            json!({"model": "x"}),
        ),
        ("/clis/codex/models/gpt-6-luna/options", json!({"x": []})),
        ("/clis/codex/models/gpt-6.1-sol/effort", json!("low")),
        ("/clis/codex/models/gpt-6.1-sol/efforts", json!(["high", 1])),
        ("/modes/review", json!({})),
        ("/modes/discussion/grok", json!({"models": ["grok-4.7"]})),
        (
            "/modes/task/codex/models",
            json!(["gpt-6.1-sol", "missing"]),
        ),
        ("/modes/task/codex/default", json!("gpt-6-luna")),
        (
            "/modes/task/codex/overrides",
            json!({"gpt-6.1-sol": {"effort": "low"}}),
        ),
        ("/modes/task/codex/overrides", json!({"missing": {}})),
        ("/clis/codex/models/ ", json!({})),
        ("/modes/task/codex/extra", json!(1)),
    ];
    for (pointer, value) in cases {
        let mut bad = document();
        let (parent, key) = pointer.rsplit_once('/').unwrap();
        bad.pointer_mut(parent).unwrap()[key] = value;
        assert!(validate(&bad).is_err(), "{pointer}");
    }
    // An override may replace the allowed efforts so its default fits again.
    let mut widened = document();
    widened["modes"]["task"]["codex"]["overrides"]["gpt-6.1-sol"] =
        json!({"efforts": ["low"], "effort": "low"});
    validate(&widened).unwrap();
    // An override only needs a configured model, as on the server; duplicates are tolerated.
    let mut lenient = document();
    lenient["modes"]["task"]["codex"]["overrides"]["gpt-6-luna"] = json!({"effort": ""});
    lenient["modes"]["task"]["codex"]["models"] = json!(["gpt-6.1-sol", "gpt-6.1-sol"]);
    validate(&lenient).unwrap();
    // With no listed models, the default only has to be configured.
    let mut open = document();
    open["modes"]["task"]["codex"] = json!({"models": [], "default": "gpt-6-luna"});
    validate(&open).unwrap();
    // A CLI enabled with any model needs no shared model configuration.
    open["modes"]["discussion"]["grok"] = json!({"models": []});
    validate(&open).unwrap();
    // An unrestricted mode keeps its default models under `defaults`.
    let mut kept = document();
    kept["modes"].as_object_mut().unwrap().remove("discussion");
    kept["defaults"] = json!({"discussion": {"codex": "gpt-6-luna"}});
    validate(&kept).unwrap();
    for (mode, model) in [("discussion", "missing"), ("task", "gpt-6-luna")] {
        let mut bad = kept.clone();
        bad["defaults"] = json!({mode: {"codex": model}});
        assert!(validate(&bad).is_err(), "{mode}");
    }
}

#[test]
fn a_cli_pool_is_checked_and_replaces_the_scene_list_for_defaults() {
    let mut pooled = document();
    pooled["clis"]["codex"]["allowed_models"] = json!(["gpt-6.1-sol"]);
    validate(&pooled).unwrap();
    pooled["clis"]["codex"]["allowed_models"] = Value::Null;
    validate(&pooled).unwrap();
    for pool in [
        json!([]),
        json!("gpt-6.1-sol"),
        json!([1]),
        json!(["missing"]),
        json!(["gpt-6.1-sol", "gpt-6.1-sol"]),
    ] {
        pooled["clis"]["codex"]["allowed_models"] = pool.clone();
        assert!(validate(&pooled).is_err(), "{pool}");
    }
    // A default outside the pool or an older scene list stays readable for the App to report.
    pooled["clis"]["codex"]["allowed_models"] = json!(["gpt-6.1-sol"]);
    pooled["modes"]["task"]["codex"]["default"] = json!("gpt-6-luna");
    validate(&pooled).unwrap();
}

#[test]
fn saves_atomically_through_the_post_route_only() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path().join("data");
    let reader = Reader::new(root.clone());
    let wrap = |base: &Value, doc: &Value| {
        serde_json::to_vec(&json!({"base": base, "document": doc})).unwrap()
    };
    let body = wrap(&empty(), &document());
    assert_eq!(
        reader
            .request("GET", "/app/members", Some("1"), &body)
            .status,
        405
    );
    assert_eq!(
        reader.request("POST", "/app/members", None, &body).status,
        403
    );
    assert_eq!(
        reader
            .request("POST", "/app/members", Some("1"), b"{")
            .status,
        400
    );
    // Legacy unwrapped document without base is rejected with 400.
    assert_eq!(
        reader
            .request(
                "POST",
                "/app/members",
                Some("1"),
                &serde_json::to_vec(&document()).unwrap(),
            )
            .status,
        400
    );
    let mut bad = document();
    bad["modes"]["task"]["codex"]["default"] = json!("missing");
    let response = reader.request("POST", "/app/members", Some("1"), &wrap(&empty(), &bad));
    assert_eq!(response.status, 400);
    assert!(!root.exists());
    assert_eq!(
        reader
            .request("POST", "/app/members", Some("1"), &body)
            .status,
        200
    );
    assert_eq!(read(&root).unwrap(), Some(document()));
    assert_eq!(fs::read_dir(&root).unwrap().count(), 1);
    // Rename cannot replace a directory; the old destination and no temporary file remain.
    fs::remove_file(root.join(FILE)).unwrap();
    fs::create_dir(root.join(FILE)).unwrap();
    assert!(save(&root, &document()).is_err());
    assert!(root.join(FILE).is_dir());
    assert_eq!(fs::read_dir(&root).unwrap().count(), 1);
}

#[test]
fn three_way_merge_table_covers_concurrent_changes_open_scenes_and_conflicts() {
    let base_doc = || {
        json!({
            "version": 1,
            "clis": {
                "codex": {"models": {"gpt-6.1-sol": {"effort": "high"}, "gpt-6-luna": {}}},
                "claude": {"models": {"sonnet": {}, "opus": {}}}
            },
            "modes": {
                "task": {
                    "codex": {"models": [], "default": "gpt-6.1-sol", "overrides": {}},
                    "claude": {"models": [], "default": "sonnet", "overrides": {}}
                },
                "discussion": {
                    "codex": {"models": [], "default": "gpt-6.1-sol", "overrides": {}},
                    "claude": {"models": [], "default": "sonnet", "overrides": {}}
                }
            }
        })
    };

    struct Case {
        name: &'static str,
        setup_disk: fn(&Path, &Value),
        edit_doc: fn(&Value) -> Value,
        expect_ok: bool,
        assert_result: fn(&Path, &Value, &[String]),
    }

    let cases: &[Case] = &[
        Case {
            name: "other added pi + I edited codex -> keeps pi and applies codex edit",
            setup_disk: |root, base| {
                save(root, base).unwrap();
                confirm_host(root, "pi", false).unwrap();
            },
            edit_doc: |base| {
                let mut d = base.clone();
                d["modes"]["task"]["codex"]["default"] = json!("gpt-6-luna");
                d
            },
            expect_ok: true,
            assert_result: |root, merged, dropped| {
                assert!(merged["modes"]["task"].get("pi").is_some());
                assert!(merged["modes"]["discussion"].get("pi").is_some());
                assert_eq!(merged["modes"]["task"]["codex"]["default"], "gpt-6-luna");
                assert_eq!(read(root).unwrap().unwrap(), *merged);
                assert!(dropped.is_empty());
            },
        },
        Case {
            name: "other disabled claude + I edited codex -> claude stays disabled & stashed, codex updated",
            setup_disk: |root, base| {
                save(root, base).unwrap();
                toggle_provider(root, "claude", false).unwrap();
            },
            edit_doc: |base| {
                let mut d = base.clone();
                d["modes"]["task"]["codex"]["default"] = json!("gpt-6-luna");
                d
            },
            expect_ok: true,
            assert_result: |root, merged, dropped| {
                assert!(merged["modes"]["task"].get("claude").is_none());
                assert!(merged["modes"]["discussion"].get("claude").is_none());
                assert_eq!(merged["modes"]["task"]["codex"]["default"], "gpt-6-luna");
                assert_eq!(read_disabled(root)["claude"]["task"]["default"], "sonnet");
                assert!(dropped.is_empty());
            },
        },
        Case {
            name: "other disabled claude + I edited claude & codex -> claude stays disabled & stashed, codex saves, claude reported dropped",
            setup_disk: |root, base| {
                save(root, base).unwrap();
                toggle_provider(root, "claude", false).unwrap();
            },
            edit_doc: |base| {
                let mut d = base.clone();
                d["modes"]["task"]["claude"]["default"] = json!("opus");
                d["modes"]["task"]["codex"]["default"] = json!("gpt-6-luna");
                d
            },
            expect_ok: true,
            assert_result: |root, merged, dropped| {
                assert!(merged["modes"]["task"].get("claude").is_none());
                assert!(merged["modes"]["discussion"].get("claude").is_none());
                assert_eq!(merged["modes"]["task"]["codex"]["default"], "gpt-6-luna");
                assert_eq!(dropped, &["claude"]);
                assert_eq!(read_disabled(root)["claude"]["task"]["default"], "sonnet");
            },
        },
        Case {
            name: "other disabled only claude task scene + I edited claude task & codex -> claude task stays closed, discussion kept, codex saves",
            setup_disk: |root, base| {
                let mut disk = base.clone();
                disk["modes"]["task"]
                    .as_object_mut()
                    .unwrap()
                    .remove("claude");
                save(root, &disk).unwrap();
            },
            edit_doc: |base| {
                let mut d = base.clone();
                d["modes"]["task"]["claude"]["default"] = json!("opus");
                d["modes"]["task"]["codex"]["default"] = json!("gpt-6-luna");
                d
            },
            expect_ok: true,
            assert_result: |_root, merged, dropped| {
                assert!(merged["modes"]["task"].get("claude").is_none());
                assert_eq!(merged["modes"]["discussion"]["claude"]["default"], "sonnet");
                assert_eq!(merged["modes"]["task"]["codex"]["default"], "gpt-6-luna");
                assert_eq!(dropped, &["claude"]);
            },
        },
        Case {
            name: "user explicitly enables a scene absent from base -> writes normally with no dropped providers",
            setup_disk: |root, base| {
                save(root, base).unwrap();
            },
            edit_doc: |base| {
                let mut d = base.clone();
                d["clis"]["pi"] = json!({"models": {"pi-1": {}}});
                d["modes"]["task"]["pi"] =
                    json!({"models": [], "default": "pi-1", "overrides": {}});
                d
            },
            expect_ok: true,
            assert_result: |_root, merged, dropped| {
                assert_eq!(merged["modes"]["task"]["pi"]["default"], "pi-1");
                assert!(dropped.is_empty());
            },
        },
        Case {
            name: "other restored pi from stash + I edited nothing -> keeps restored pi",
            setup_disk: |root, base| {
                let mut with_pi = base.clone();
                with_pi["clis"]["pi"] = json!({"models": {"pi-1": {}}});
                with_pi["modes"]["discussion"]["pi"] =
                    json!({"models": [], "default": "pi-1", "overrides": {}});
                save(root, &with_pi).unwrap();
                toggle_provider(root, "pi", false).unwrap();
                toggle_provider(root, "pi", true).unwrap();
            },
            edit_doc: |base| base.clone(),
            expect_ok: true,
            assert_result: |_root, merged, dropped| {
                assert!(merged["modes"]["task"].get("pi").is_none());
                assert_eq!(merged["modes"]["discussion"]["pi"]["default"], "pi-1");
                assert!(dropped.is_empty());
            },
        },
        Case {
            name: "both edited codex task default -> user edit wins while preserving other model entry added on disk",
            setup_disk: |root, base| {
                let mut disk = base.clone();
                disk["clis"]["codex"]["models"]["gpt-7-extra"] = json!({});
                disk["modes"]["task"]["codex"]["default"] = json!("gpt-7-extra");
                save(root, &disk).unwrap();
            },
            edit_doc: |base| {
                let mut d = base.clone();
                d["modes"]["task"]["codex"]["default"] = json!("gpt-6-luna");
                d
            },
            expect_ok: true,
            assert_result: |_root, merged, dropped| {
                assert_eq!(merged["modes"]["task"]["codex"]["default"], "gpt-6-luna");
                assert!(
                    merged["clis"]["codex"]["models"]
                        .get("gpt-7-extra")
                        .is_some()
                );
                assert!(dropped.is_empty());
            },
        },
        Case {
            name: "merged validation fails (I removed model that disk default now references) -> refuses & leaves disk intact",
            setup_disk: |root, base| {
                let mut disk = base.clone();
                disk["modes"]["discussion"]["codex"]["default"] = json!("gpt-6-luna");
                save(root, &disk).unwrap();
            },
            edit_doc: |base| {
                let mut d = base.clone();
                d["clis"]["codex"]["models"]
                    .as_object_mut()
                    .unwrap()
                    .remove("gpt-6-luna");
                d
            },
            expect_ok: false,
            assert_result: |root, _, _| {
                let disk = read(root).unwrap().unwrap();
                assert!(disk["clis"]["codex"]["models"].get("gpt-6-luna").is_some());
                assert_eq!(
                    disk["modes"]["discussion"]["codex"]["default"],
                    "gpt-6-luna"
                );
            },
        },
    ];

    for case in cases {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        let base = base_doc();
        (case.setup_disk)(root, &base);
        let edited = (case.edit_doc)(&base);
        let result = save_merged_with_disabled(root, &base, &edited);
        assert_eq!(
            result.is_ok(),
            case.expect_ok,
            "case `{}` got {result:?}",
            case.name
        );
        let (merged, dropped) = match result {
            Ok(saved) => (saved.document, saved.dropped_providers),
            Err(_) => (Value::Null, Vec::new()),
        };
        (case.assert_result)(root, &merged, &dropped);
    }

    // Open-scene base: missing `discussion` in base is NOT treated as user removing disk's `pi`,
    // and open-scene disk (missing `discussion` on disk) is NOT treated as closed elsewhere.
    let dir_open = tempfile::tempdir().unwrap();
    let root_open = dir_open.path();
    let mut open_base = base_doc();
    open_base["modes"]
        .as_object_mut()
        .unwrap()
        .remove("discussion");
    let mut disk_migrated = base_doc();
    disk_migrated["modes"]["discussion"]["pi"] = json!({"models": [], "overrides": {}});
    save(root_open, &disk_migrated).unwrap();
    let mut edited_from_open = base_doc();
    edited_from_open["modes"]["task"]["codex"]["default"] = json!("gpt-6-luna");
    let saved_open = save_merged_with_disabled(root_open, &open_base, &edited_from_open).unwrap();
    assert!(
        saved_open.document["modes"]["discussion"]
            .get("pi")
            .is_some(),
        "open-scene base must preserve disk's pi in discussion"
    );
    assert_eq!(
        saved_open.document["modes"]["task"]["codex"]["default"],
        "gpt-6-luna"
    );
    assert!(saved_open.dropped_providers.is_empty());

    let dir_open_disk = tempfile::tempdir().unwrap();
    save(dir_open_disk.path(), &open_base).unwrap();
    let mut edited_open_disk = base_doc();
    edited_open_disk["modes"]["discussion"]["codex"]["default"] = json!("gpt-6-luna");
    let saved_open_disk =
        save_merged_with_disabled(dir_open_disk.path(), &open_base, &edited_open_disk).unwrap();
    assert_eq!(
        saved_open_disk.document["modes"]["discussion"]["codex"]["default"],
        "gpt-6-luna"
    );
    assert!(saved_open_disk.dropped_providers.is_empty());

    // Corrupt members.json & unreadable members-disabled.json still refuse writes cleanly.
    let dir_bad = tempfile::tempdir().unwrap();
    fs::write(dir_bad.path().join(FILE), b"{bad").unwrap();
    assert!(save_merged_with_disabled(dir_bad.path(), &base_doc(), &base_doc()).is_err());
    assert_eq!(fs::read(dir_bad.path().join(FILE)).unwrap(), b"{bad");

    let dir_io = tempfile::tempdir().unwrap();
    save(dir_io.path(), &base_doc()).unwrap();
    fs::create_dir(dir_io.path().join(DISABLED_FILE)).unwrap();
    assert!(save_merged_with_disabled(dir_io.path(), &base_doc(), &base_doc()).is_err());
    assert_eq!(read(dir_io.path()).unwrap().unwrap(), base_doc());
}

#[test]
fn r4_2_closed_elsewhere_keeps_closed_and_returns_dropped_providers_and_status_codes() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path().to_path_buf();
    let reader = Reader::new(root.clone());
    let base = json!({
        "version": 1,
        "clis": {
            "codex": {"models": {"gpt-6": {}, "gpt-7": {}}},
            "claude": {"models": {"sonnet": {}, "opus": {}}}
        },
        "modes": {
            "task": {
                "codex": {"models": [], "default": "gpt-6", "overrides": {}},
                "claude": {"models": [], "default": "sonnet", "overrides": {}}
            },
            "discussion": {
                "codex": {"models": [], "default": "gpt-6", "overrides": {}},
                "claude": {"models": [], "default": "sonnet", "overrides": {}}
            }
        }
    });
    save(&root, &base).unwrap();

    // Case A: Only claude's `task` scene was closed on disk; user edits claude `task` + codex `task`.
    // -> claude `task` stays closed, claude `discussion` stays open, codex `task` saves, dropped_providers = ["claude"], status = 200.
    let mut disk_single_scene = base.clone();
    disk_single_scene["modes"]["task"]
        .as_object_mut()
        .unwrap()
        .remove("claude");
    save(&root, &disk_single_scene).unwrap();
    let mut edited = base.clone();
    edited["modes"]["task"]["claude"]["default"] = json!("opus");
    edited["modes"]["task"]["codex"]["default"] = json!("gpt-7");
    let body = serde_json::to_vec(&json!({"base": base, "document": edited})).unwrap();
    let resp = reader.request("POST", "/app/members", Some("1"), &body);
    assert_eq!(
        resp.status,
        200,
        "single-scene closed elsewhere must not 409: {}",
        String::from_utf8_lossy(&resp.body)
    );
    let payload: Value = serde_json::from_slice(&resp.body).unwrap();
    assert!(payload["document"]["modes"]["task"].get("claude").is_none());
    assert_eq!(
        payload["document"]["modes"]["discussion"]["claude"]["default"],
        "sonnet"
    );
    assert_eq!(
        payload["document"]["modes"]["task"]["codex"]["default"],
        "gpt-7"
    );
    assert_eq!(payload["dropped_providers"], json!(["claude"]));

    // Case B: Whole claude closed on disk; user edits claude & codex -> claude stays closed, codex saves, dropped = ["claude"].
    save(&root, &base).unwrap();
    toggle_provider(&root, "claude", false).unwrap();
    let resp2 = reader.request("POST", "/app/members", Some("1"), &body);
    assert_eq!(resp2.status, 200);
    let p2: Value = serde_json::from_slice(&resp2.body).unwrap();
    assert!(p2["document"]["modes"]["task"].get("claude").is_none());
    assert!(
        p2["document"]["modes"]["discussion"]
            .get("claude")
            .is_none()
    );
    assert_eq!(p2["document"]["modes"]["task"]["codex"]["default"], "gpt-7");
    assert_eq!(p2["dropped_providers"], json!(["claude"]));

    // Case C: User explicitly re-enables a scene that was NOT in base -> writes normally with dropped_providers = [].
    let mut base_off = base.clone();
    base_off["modes"]["task"]
        .as_object_mut()
        .unwrap()
        .remove("claude");
    base_off["modes"]["discussion"]
        .as_object_mut()
        .unwrap()
        .remove("claude");
    let mut doc_reenable = base_off.clone();
    doc_reenable["modes"]["task"]["claude"] =
        json!({"models": [], "default": "opus", "overrides": {}});
    let body_reenable =
        serde_json::to_vec(&json!({"base": base_off, "document": doc_reenable})).unwrap();
    let resp3 = reader.request("POST", "/app/members", Some("1"), &body_reenable);
    assert_eq!(resp3.status, 200);
    let p3: Value = serde_json::from_slice(&resp3.body).unwrap();
    assert_eq!(p3["document"]["modes"]["task"]["claude"]["default"], "opus");
    assert_eq!(p3["dropped_providers"], json!([]));

    // Case D: Validation failure after merge returns 400 (not 409) and leaves disk untouched.
    save(&root, &base).unwrap();
    let mut disk_ref = base.clone();
    disk_ref["modes"]["discussion"]["codex"]["default"] = json!("gpt-7");
    save(&root, &disk_ref).unwrap();
    let mut doc_remove_model = base.clone();
    doc_remove_model["clis"]["codex"]["models"]
        .as_object_mut()
        .unwrap()
        .remove("gpt-7");
    let body_val =
        serde_json::to_vec(&json!({"base": base, "document": doc_remove_model})).unwrap();
    let resp4 = reader.request("POST", "/app/members", Some("1"), &body_val);
    assert_eq!(
        resp4.status, 400,
        "merged validation failure must return 400"
    );

    // Case E: Disk read error returns 500 (not 409) and leaves disk untouched.
    let dir_io2 = tempfile::tempdir().unwrap();
    let root_io2 = dir_io2.path().to_path_buf();
    fs::write(root_io2.join(FILE), b"{bad").unwrap();
    let reader_io2 = Reader::new(root_io2.clone());
    let body_ok = serde_json::to_vec(&json!({"base": base, "document": base})).unwrap();
    let resp5 = reader_io2.request("POST", "/app/members", Some("1"), &body_ok);
    assert_eq!(resp5.status, 500, "disk read/write failure must return 500");
}

#[test]
fn review_seats_save_to_their_own_file() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path().join("data");
    let reader = Reader::new(root.clone());
    assert_eq!(read_review(&root).unwrap()["seats"], json!({}));
    let seats = json!({"version": 1, "seats": {
        "correctness-reviewer": {"provider": "codex", "model": "gpt-6.1-sol"}
    }});
    let post = |body: &Value| {
        reader
            .request(
                "POST",
                "/app/review",
                Some("1"),
                &serde_json::to_vec(body).unwrap(),
            )
            .status
    };
    assert_eq!(post(&json!({"version": 1, "seats": {"x": {}}})), 400);
    assert_eq!(post(&seats), 200);
    assert_eq!(read_review(&root).unwrap(), seats);
    assert!(!root.join(FILE).exists());
    fs::write(root.join(REVIEW_FILE), b"{").unwrap();
    assert!(read_review(&root).is_err());
}

#[test]
fn seat_fallbacks_round_trip_and_are_checked_like_the_service_does() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let pick = |provider: &str, model: &str| json!({"provider": provider, "model": model});
    let mut main = pick("codex", "gpt-6.1-sol");
    main["fallbacks"] = json!([
        {"provider": "codex", "model": "gpt-6.1-mini", "effort": "low"},
        pick("grok", "gpt-6.1-sol")
    ]);
    let review = json!({"version": 1, "seats": {"correctness-reviewer": main}});
    save_review(root, &review).unwrap();
    assert_eq!(read_review(root).unwrap(), review);
    let mut orchestration = json!({"version": 1, "preset": "split", "image_generation": main});
    orchestration["explorer"] = json!({"easy": main, "hard": pick("codex", "m")});
    save_orchestration(root, &orchestration).unwrap();
    assert_eq!(read_orchestration(root).unwrap(), orchestration);
    // An empty list is no fallback; a seat without the field keeps its old shape.
    let mut empty = pick("codex", "m");
    empty["fallbacks"] = json!([]);
    assert!(
        validate_review(&json!({"version": 1, "seats": {"correctness-reviewer": empty}})).is_ok()
    );

    let seat_with = |fallbacks: Value| {
        let mut seat = pick("codex", "gpt-6.1-sol");
        seat["fallbacks"] = fallbacks;
        json!({"version": 1, "seats": {"correctness-reviewer": seat}})
    };
    let many: Vec<Value> = (0..4).map(|i| pick("codex", &format!("m{i}"))).collect();
    assert!(validate_review(&seat_with(json!(many[..3]))).is_ok());
    for bad in [
        json!(many),
        // The same CLI and model as the seat, or as an earlier fallback; effort does not count.
        json!([{"provider": "codex", "model": "gpt-6.1-sol", "effort": "low"}]),
        json!([pick("codex", "a"), pick("codex", " a ")]),
        json!([pick("nowhere", "a")]),
        json!([pick("codex", "")]),
        json!([{"provider": "codex", "model": "a", "fallbacks": []}]),
        json!({"provider": "codex", "model": "a"}),
    ] {
        assert!(validate_review(&seat_with(bad.clone())).is_err(), "{bad}");
    }
}

#[test]
fn permission_tiers_save_to_their_own_file() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path().join("data");
    let reader = Reader::new(root.clone());
    assert_eq!(read_permissions(&root).unwrap(), None);
    let post = |body: &Value| {
        reader
            .request(
                "POST",
                "/app/permissions",
                Some("1"),
                &serde_json::to_vec(body).unwrap(),
            )
            .status
    };
    for clis in [
        json!({"pi": "auto"}),
        json!({"other": "auto"}),
        json!({"codex": "yolo"}),
        json!({"codex": "native"}),
        json!({"codex": true}),
    ] {
        assert_eq!(post(&json!({"version": 1, "clis": clis})), 400);
    }
    let tiers = json!({"version": 1, "clis": {"codex": "auto", "claude": "full"}});
    assert_eq!(post(&tiers), 200);
    assert_eq!(read_permissions(&root).unwrap(), Some(tiers));
    assert!(!root.join(FILE).exists());
    fs::write(root.join(PERMISSIONS_FILE), b"{").unwrap();
    assert!(read_permissions(&root).is_err());
}

#[test]
fn broken_file_is_reported_and_left_untouched() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    fs::write(root.join(FILE), b"{").unwrap();
    let (document, error) = document_state(root);
    assert_eq!(document, empty());
    assert!(error.as_str().unwrap().contains("损坏"));
    assert_eq!(fs::read(root.join(FILE)).unwrap(), b"{");
}

#[test]
fn a_missing_document_stays_missing_and_confirms_no_cli() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let (document, error) = document_state(root);
    assert_eq!(document["modes"], json!({"task": {}, "discussion": {}}));
    assert_eq!(error, Value::Null);
    assert!(!root.join(FILE).exists());
    let keys = permission_keys();
    assert_eq!(
        keys["codex"],
        json!([
            "approve_for_me",
            "dangerously_bypass_approvals_and_sandbox",
            "sandbox"
        ])
    );
    assert_eq!(keys["pi"], json!([]));
}

/// The samples the server checks too (tests/test_members.py): what the App saves, the server
/// reads, and a file the App refuses the server refuses as well.
#[test]
fn orchestration_role_switches_keep_every_group_and_refuse_bad_lists() {
    let seat = json!({"provider": "codex", "model": "m"});
    let mut document = json!({"version": 1, "preset": "split", "enabled_roles": []});
    for group in crate::orchestration_roles::groups() {
        document[group] = json!({"easy": seat, "hard": seat});
    }
    assert_eq!(validate_orchestration(&document), Ok(()));

    let enabled = crate::orchestration_roles::enabled_groups;
    let legacy = ["explorer", "worker"];
    assert_eq!(enabled(&json!({})).unwrap(), legacy);
    assert_eq!(enabled(&json!({"enabled_roles": null})).unwrap(), legacy);
    assert!(enabled(&document).unwrap().is_empty());
    assert_eq!(
        enabled(&json!({"enabled_roles": ["worker", "explorer"]})).unwrap(),
        ["explorer", "worker"]
    );

    for bad in [
        json!("explorer"),
        json!(["unknown"]),
        json!(["image_generation"]),
        json!(["worker", "worker"]),
        json!([1]),
    ] {
        document["enabled_roles"] = bad;
        assert!(validate_orchestration(&document).is_err());
    }
    document["enabled_roles"] = json!(null);
    document["worker_documents"] = json!({"medium": seat});
    assert_eq!(validate_orchestration(&document), Ok(()));
    document["worker_documents"] = json!({"extreme": seat});
    assert!(validate_orchestration(&document).is_err());
}

#[test]
fn a_saved_decision_mode_reads_as_split_work_and_its_switches_are_dropped() {
    let with = |options: Value| json!({"version": 1, "preset": "split", "split_options": options});
    assert!(validate_orchestration(&with(json!({}))).is_ok());
    assert!(
        validate_orchestration(&with(json!({"parallel_writes": true, "meetings": false}))).is_ok()
    );
    for bad in [
        json!({"parallel_writes": "yes"}),
        json!({"lead_only": true}),
        json!([true]),
    ] {
        assert!(validate_orchestration(&with(bad.clone())).is_err(), "{bad}");
    }
    // The two "who does it" switches are booleans, and opposite: at most one is on.
    let top = |fields: Value| {
        let mut document = json!({"version": 1, "preset": "split"});
        document
            .as_object_mut()
            .unwrap()
            .extend(fields.as_object().unwrap().clone());
        validate_orchestration(&document)
    };
    assert!(top(json!({"boss_core": true, "lead_only": false})).is_ok());
    assert!(top(json!({"boss_core": "yes"})).is_err());
    assert!(top(json!({"boss_core": true, "lead_only": true})).is_err());
    // The decision model is no mode any more: this version never saves it...
    for document in [
        json!({"version": 1, "preset": "decision"}),
        json!({"version": 1, "preset": "off", "apps": {"codex": "decision"}}),
        json!({"version": 1, "preset": "split", "decision_options": {}}),
    ] {
        assert!(validate_orchestration(&document).is_err(), "{document}");
    }
    // ...and reads what an older App saved as split work, keeping the split switches.
    let mut old = json!({"version": 1, "preset": "decision", "split_options": {"meetings": true},
        "decision_options": {"parallel_writes": true},
        "apps": {"codex": "decision", "claude": "meetings"},
        "effective_apps": {"codex": "decision", "claude": "meetings"}});
    normalize_orchestration(&mut old).unwrap();
    assert_eq!(
        old,
        json!({"version": 1, "preset": "split", "split_options": {"meetings": true},
            "apps": {"codex": "split", "claude": "meetings"},
            "effective_apps": {"codex": "split", "claude": "meetings"}})
    );
    assert!(validate_orchestration(&old).is_ok());
    assert!(validate_orchestration(&json!({"version": 1, "preset": "parallel"})).is_err());
    assert!(
        validate_orchestration(
            &json!({"version": 1, "preset": "split", "parallel_options": {"meetings": false}})
        )
        .is_err()
    );
}

#[test]
fn meeting_seats_validate_fallbacks_and_reject_duplicates() {
    let valid = json!({
        "version": 1,
        "preset": "meetings",
        "meeting": {
            "count": 3,
            "seats": [
                {
                    "provider": "claude",
                    "account": "a1",
                    "fallbacks": [
                        {"provider": "codex"},
                        {"provider": "claude"},
                        {"provider": "grok"}
                    ]
                },
                null,
                {"provider": "claude", "account": "a1", "pinned": {"model": "opus"},
                    "fallbacks": [{"provider": "claude", "account": "a1"},
                        {"provider": "claude", "account": "a1", "pinned": {"model": "sonnet"}}]}
            ]
        }
    });
    assert_eq!(validate_orchestration(&valid), Ok(()));

    for bad_seat in [
        json!({"provider": "codex", "fallbacks": "no"}),
        json!({"provider": "codex", "fallbacks": [
            {"provider": "claude"},
            {"provider": "grok"},
            {"provider": "pi"},
            {"provider": "zcode"}
        ]}),
        json!({"provider": "codex", "fallbacks": [{"provider": "codex"}]}),
        json!({"provider": "claude", "account": "a1", "fallbacks": [{"provider": "claude", "account": "a1"}]}),
        json!({"provider": "codex", "fallbacks": [{"provider": "claude"}, {"provider": "claude"}]}),
        json!({"provider": "codex", "fallbacks": [{"provider": "claude", "model": "opus"}]}),
        json!({"provider": "codex", "pinned": {"model": "gpt-6"}, "fallbacks": [{"provider": "codex", "pinned": {"model": "gpt-6"}}]}),
        json!({"provider": "codex", "pinned": {"effort": "high"}}),
        json!({"provider": "codex", "fallbacks": [{"provider": "grok", "account": "a1"}]}),
    ] {
        let doc = json!({"version": 1, "preset": "meetings", "meeting": {"count": 2, "seats": [bad_seat]}});
        assert!(validate_orchestration(&doc).is_err(), "{bad_seat}");
    }
}

#[test]
fn legacy_parallel_preset_migrates_in_memory_and_round_trips_on_save() {
    let root = tempfile::tempdir().unwrap();
    let file = root.path().join(ORCHESTRATION_FILE);

    // 1. Only parallel: parallel_writes on, meetings defaults to true.
    let raw_only = json!({"version": 1, "preset": "parallel",
        "effective_apps": {"claude": "parallel", "codex": "off"}});
    let raw_bytes = serde_json::to_vec(&raw_only).unwrap();
    fs::write(&file, &raw_bytes).unwrap();
    let migrated = read_orchestration(root.path()).unwrap();
    assert_eq!(
        migrated,
        json!({"version": 1, "preset": "split",
            "effective_apps": {"claude": "split", "codex": "off"},
            "split_options": {"parallel_writes": true, "meetings": true}})
    );
    // Reading never rewrites the file on disk.
    assert_eq!(fs::read(&file).unwrap(), raw_bytes);

    // Only parallel with meetings explicitly false: false is omitted.
    let raw_quiet = json!({"version": 1, "preset": "off", "apps": {"codex": "parallel"},
        "parallel_options": {"meetings": false}});
    fs::write(&file, serde_json::to_vec(&raw_quiet).unwrap()).unwrap();
    assert_eq!(
        read_orchestration(root.path()).unwrap(),
        json!({"version": 1, "preset": "off", "apps": {"codex": "split"},
            "split_options": {"parallel_writes": true}})
    );

    // 2. Both split and parallel: parallel_writes off; meetings only on when both were on.
    let raw_both_off = json!({"version": 1, "preset": "split", "apps": {"codex": "parallel"}});
    fs::write(&file, serde_json::to_vec(&raw_both_off).unwrap()).unwrap();
    assert_eq!(
        read_orchestration(root.path()).unwrap(),
        json!({"version": 1, "preset": "split", "apps": {"codex": "split"}})
    );

    let raw_both_on = json!({"version": 1, "preset": "split", "apps": {"codex": "parallel"},
        "split_options": {"meetings": true}});
    fs::write(&file, serde_json::to_vec(&raw_both_on).unwrap()).unwrap();
    assert_eq!(
        read_orchestration(root.path()).unwrap(),
        json!({"version": 1, "preset": "split", "apps": {"codex": "split"},
            "split_options": {"meetings": true}})
    );

    let raw_both_mixed = json!({"version": 1, "preset": "split", "apps": {"codex": "parallel"},
        "split_options": {"meetings": true}, "parallel_options": {"meetings": false}});
    fs::write(&file, serde_json::to_vec(&raw_both_mixed).unwrap()).unwrap();
    assert_eq!(
        read_orchestration(root.path()).unwrap(),
        json!({"version": 1, "preset": "split", "apps": {"codex": "split"}})
    );

    // 3. No parallel in preset/apps (effective_apps only): split_options untouched, stale parallel_options dropped.
    let raw_stale = json!({"version": 1, "preset": "split",
        "effective_apps": {"codex": "parallel"},
        "split_options": {"meetings": false}, "parallel_options": {"meetings": false}});
    fs::write(&file, serde_json::to_vec(&raw_stale).unwrap()).unwrap();
    assert_eq!(
        read_orchestration(root.path()).unwrap(),
        json!({"version": 1, "preset": "split",
            "effective_apps": {"codex": "split"},
            "split_options": {"meetings": false}})
    );

    // Bad parallel_options is still rejected.
    let raw_bad =
        json!({"version": 1, "preset": "parallel", "parallel_options": {"meetings": "no"}});
    fs::write(&file, serde_json::to_vec(&raw_bad).unwrap()).unwrap();
    assert!(read_orchestration(root.path()).is_err());

    // POST /app/orchestration with legacy parallel is normalized, saved in new form, and round-trips.
    let reader = Reader::new(root.path().to_path_buf());
    let response = reader.request(
        "POST",
        "/app/orchestration",
        Some("1"),
        &serde_json::to_vec(&raw_quiet).unwrap(),
    );
    assert_eq!(response.status, 200);
    let on_disk: Value = serde_json::from_slice(&fs::read(&file).unwrap()).unwrap();
    assert_eq!(on_disk["preset"], "off");
    assert_eq!(on_disk["apps"]["codex"], "split");
    assert_eq!(on_disk["split_options"], json!({"parallel_writes": true}));
    assert!(on_disk.get("parallel_options").is_none());
    assert_eq!(read_orchestration(root.path()).unwrap(), on_disk);
}

#[test]
fn host_cli_choices_round_trip_and_refuse_unknown_values() {
    let root = tempfile::tempdir().unwrap();
    let document =
        json!({"version": 1, "preset": "split", "host_cli": {"codex": "launch", "grok": "skip"}});
    save_orchestration(root.path(), &document).unwrap();
    assert_eq!(read_orchestration(root.path()).unwrap(), document);
    // Without the key the file keeps its old shape.
    let plain = json!({"version": 1, "preset": "split"});
    save_orchestration(root.path(), &plain).unwrap();
    assert!(
        read_orchestration(root.path())
            .unwrap()
            .get("host_cli")
            .is_none()
    );
    for bad in [
        json!({"codex": "other"}),
        json!({"codex": true}),
        json!(["skip"]),
    ] {
        let document = json!({"version": 1, "preset": "split", "host_cli": bad});
        assert!(validate_orchestration(&document).is_err(), "{document}");
    }
}

#[test]
fn a_pinned_meeting_is_kept_where_older_services_ignore_it() {
    let root = tempfile::tempdir().unwrap();
    let seats = |seat: Value| json!({"version": 1, "preset": "split", "meeting": {"count": 2, "seats": [seat]}});
    let on_disk = || -> Value {
        serde_json::from_slice(&fs::read(root.path().join(ORCHESTRATION_FILE)).unwrap()).unwrap()
    };
    let pinned = json!({"provider": "codex", "pinned": {"model": "gpt-6"}});
    for seat in [
        pinned.clone(),
        json!({"provider": "claude", "fallbacks": [pinned]}),
    ] {
        let document = seats(seat);
        save_orchestration(root.path(), &document).unwrap();
        assert_eq!(on_disk()["meeting_pinned"], document["meeting"]);
        assert!(on_disk().get("meeting").is_none());
        assert_eq!(read_orchestration(root.path()).unwrap(), document);
    }
    let follows = seats(json!({"provider": "codex"}));
    save_orchestration(root.path(), &follows).unwrap();
    assert_eq!(on_disk(), follows);
}

#[test]
fn app_file_samples_agree_with_the_server() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../tests/fixtures/app-files");
    let mut checked = 0;
    for kind in fs::read_dir(&root).unwrap() {
        let kind = kind.unwrap().path();
        let name = kind.file_name().unwrap().to_string_lossy().into_owned();
        let check: fn(&Value) -> Result<(), String> = match name.as_str() {
            "bots" => |document| crate::bots::validate(&document.to_string()),
            "bot-rooms" => |document| crate::bots::validate_rooms(&document.to_string()),
            "members" => validate,
            "review" => validate_review,
            "review-settings" => crate::review_settings::validate,
            "review-slots" => crate::review_slots::validate,
            "orchestration" => |document| {
                let mut document = document.clone();
                move_key(&mut document, PINNED_MEETING, "meeting");
                normalize_orchestration(&mut document)?;
                validate_orchestration(&document)
            },
            "permissions" => validate_permissions,
            "seats" => crate::seats::validate,
            "decision-model" => crate::decision_model::validate,
            // An older App's file: this one only copies its decision model once (ADR-0155).
            "decision-seats" => continue,
            "library" => |document| {
                if document.get("base_sha256").is_some() {
                    let proposal: crate::library::LibraryProposal =
                        serde_json::from_value(document.clone())
                            .map_err(|error| error.to_string())?;
                    crate::library::validate_proposal(&proposal)
                } else if document
                    .get("mcps")
                    .and_then(Value::as_object)
                    .is_some_and(|mcps| mcps.values().all(Value::is_object))
                {
                    let keys: crate::library::LibraryKeysFile =
                        serde_json::from_value(document.clone())
                            .map_err(|error| error.to_string())?;
                    crate::library::validate_keys(&keys)
                } else {
                    let file: crate::library::LibraryFile =
                        serde_json::from_value(document.clone())
                            .map_err(|error| error.to_string())?;
                    crate::library::validate_library(&file)
                }
            },
            "t3-seats" => crate::t3_seats::validate,
            "settings" => |document| crate::settings::validate(document).map(drop),
            "accounts" => crate::accounts::validate,
            "timeline" => |document| {
                let rows = document.as_array().ok_or("expected JSONL records")?;
                if rows.is_empty() {
                    return Err("empty task timeline".into());
                }
                for (index, row) in rows.iter().enumerate() {
                    let bytes = serde_json::to_vec(row).unwrap();
                    let e = crate::stage::timeline::event(&bytes, "c123", "t456")
                        .ok_or("invalid timeline event")?;
                    if e != *row || e["seq"] != index + 1 {
                        return Err("unexpected timeline fields or sequence".into());
                    }
                }
                Ok(())
            },
            other => panic!("no check for {other} samples"),
        };
        for sample in fs::read_dir(&kind).unwrap() {
            let sample = sample.unwrap().path();
            let stem = sample.file_stem().unwrap().to_string_lossy().into_owned();
            let document: Value = if name == "timeline" {
                Value::Array(
                    fs::read_to_string(&sample)
                        .unwrap()
                        .lines()
                        .map(|line| serde_json::from_str(line).unwrap())
                        .collect(),
                )
            } else {
                serde_json::from_slice(&fs::read(&sample).unwrap()).unwrap()
            };
            let result = check(&document);
            assert_eq!(
                result.is_ok(),
                stem.starts_with("valid-"),
                "{name}/{stem}: {result:?}"
            );
            if name == "settings" {
                let isolated = crate::settings::validate_isolated(&document);
                if stem.starts_with("invalid-memory-") {
                    let (_, errors) = isolated.unwrap_or_else(|error| {
                        panic!("{name}/{stem} core settings should still be valid: {error}")
                    });
                    assert!(
                        errors.memory.is_some(),
                        "{name}/{stem} should report a memory error"
                    );
                } else if stem.starts_with("valid-") {
                    let (_, errors) = isolated.unwrap();
                    assert!(errors.memory.is_none(), "{name}/{stem}: {errors:?}");
                } else {
                    assert!(
                        isolated.is_err(),
                        "{name}/{stem} should still fail core validation"
                    );
                }
            }
            checked += 1;
        }
    }
    assert!(checked > 0);
}

#[test]
fn members_validation_errors_are_english_without_cjk_in_en_mode() {
    crate::preferences::general::with_test_language("en", || {
        let errors = [
            validate(&json!({"version": 2, "clis": {}, "modes": {}})).unwrap_err(),
            validate(&json!({"version": 1, "clis": {}, "modes": {"bad": {}}})).unwrap_err(),
            validate_orchestration(&json!({"version": 1, "preset": "invalid"})).unwrap_err(),
            validate_permissions(&json!({"version": 1, "clis": {"pi": "full"}})).unwrap_err(),
        ];
        for err in errors {
            assert!(
                !err.chars().any(|c| ('\u{3400}'..='\u{9fff}').contains(&c)),
                "unexpected CJK in English error: {err}"
            );
            assert!(
                !err.chars().any(|c| "：（）「」、。！？".contains(c)),
                "unexpected Chinese punctuation in English error: {err}"
            );
        }
    });
}
