use super::*;

#[test]
fn settings_default_validate_and_save_atomically() {
    let root = tempfile::tempdir().unwrap();
    assert_eq!(max_running(root.path()), DEFAULT_MAX_RUNNING);
    assert_eq!(state(root.path())["saved"], false);
    for bad in [
        json!({"version": 1, "max_running": 0}),
        json!({"version": 1, "max_running": 33}),
        json!({"version": 1, "max_running": 2.5}),
        json!({"version": 1, "max_running": true}),
        json!({"version": 2, "max_running": 4}),
        json!({"version": 1.0, "max_running": 4}),
        json!({"version": true, "max_running": 4}),
        json!([]),
    ] {
        assert!(save(root.path(), &bad).is_err(), "{bad}");
    }
    assert!(!root.path().join(FILE).exists());
    save(root.path(), &json!({"version": 1, "max_running": 3})).unwrap();
    assert_eq!(max_running(root.path()), 3);
    assert_eq!(state(root.path())["settings"]["max_running"], 3);
    // Like the service: unknown keys are ignored when read, and saving keeps them.
    fs::write(
        root.path().join(FILE),
        br#"{"version":1,"max_running":2,"future":true}"#,
    )
    .unwrap();
    assert_eq!(max_running(root.path()), 2);
    assert_eq!(
        state(root.path())["settings"],
        json!({"version": 1, "max_running": 2, "history_retention_days": null, "claude_interactive": true, "account_concurrency": {}, "card_avatar": "logo"})
    );
    save(
        root.path(),
        &json!({"version": 1, "max_running": 5, "x": 1}),
    )
    .unwrap();
    let saved: Value = serde_json::from_slice(&fs::read(root.path().join(FILE)).unwrap()).unwrap();
    assert_eq!(
        saved,
        json!({"version": 1, "max_running": 5, "future": true, "x": 1, "history_retention_days": null, "claude_interactive": true, "account_concurrency": {}, "card_avatar": "logo"})
    );
    // Saving one other key keeps the saved limit, and a broken saved limit falls back.
    save(root.path(), &json!({"version": 1, "y": 2})).unwrap();
    assert_eq!(max_running(root.path()), 5);
    fs::write(
        root.path().join(FILE),
        br#"{"version":1,"max_running":99,"z":1}"#,
    )
    .unwrap();
    save(root.path(), &json!({"version": 1, "y": 3})).unwrap();
    assert_eq!(max_running(root.path()), DEFAULT_MAX_RUNNING);
    assert_eq!(state(root.path())["error"], Value::Null);
    fs::write(root.path().join(FILE), br#"{"version":1}"#).unwrap();
    assert_eq!(max_running(root.path()), DEFAULT_MAX_RUNNING);
    assert_eq!(state(root.path())["saved"], true);
    // A broken file keeps the default limit and tells the page why.
    fs::write(root.path().join(FILE), b"{oops").unwrap();
    assert_eq!(max_running(root.path()), DEFAULT_MAX_RUNNING);
    let broken = state(root.path());
    assert!(broken["error"].as_str().unwrap().contains("损坏"));
    assert_eq!(broken["settings"]["max_running"], DEFAULT_MAX_RUNNING);
}

#[test]
fn retention_is_strict_and_partial_saves_keep_it() {
    let root = tempfile::tempdir().unwrap();
    for days in [json!(null), json!(30), json!(90), json!(180)] {
        save(
            root.path(),
            &json!({"version": 1, "history_retention_days": days}),
        )
        .unwrap();
        save(root.path(), &json!({"version": 1, "max_running": 4})).unwrap();
        assert_eq!(
            state(root.path())["settings"]["history_retention_days"],
            days
        );
    }
    for days in [
        json!(0),
        json!(31),
        json!(-30),
        json!(30.0),
        json!(true),
        json!("30"),
    ] {
        assert!(
            save(
                root.path(),
                &json!({"version": 1, "history_retention_days": days})
            )
            .is_err()
        );
    }
}

#[test]
fn claude_interactive_defaults_on_and_partial_saves_preserve_other_settings() {
    let root = tempfile::tempdir().unwrap();
    assert_eq!(state(root.path())["settings"]["claude_interactive"], true);
    assert_eq!(
        validate(&json!({"version": 1})).unwrap()["claude_interactive"],
        true
    );
    save(
        root.path(),
        &json!({"version": 1, "max_running": 4, "history_retention_days": 90, "future": "keep"}),
    )
    .unwrap();
    for enabled in [true, false] {
        save(
            root.path(),
            &json!({"version": 1, "claude_interactive": enabled}),
        )
        .unwrap();
        save(root.path(), &json!({"version": 1, "max_running": 6})).unwrap();
        let saved: Value =
            serde_json::from_slice(&fs::read(root.path().join(FILE)).unwrap()).unwrap();
        assert_eq!(saved["claude_interactive"], enabled);
        assert_eq!(saved["max_running"], 6);
        assert_eq!(saved["history_retention_days"], 90);
        assert_eq!(saved["future"], "keep");
        assert_eq!(
            state(root.path())["settings"]["claude_interactive"],
            enabled
        );
    }
    for bad in [json!("yes"), json!(1), json!(null), json!([]), json!({})] {
        let document = json!({"version": 1, "claude_interactive": bad});
        assert!(save(root.path(), &document).is_err());
        fs::write(
            root.path().join(FILE),
            serde_json::to_vec(&document).unwrap(),
        )
        .unwrap();
        let broken = state(root.path());
        assert!(
            broken["error"]
                .as_str()
                .unwrap()
                .contains("claude_interactive")
        );
        assert_eq!(broken["settings"]["claude_interactive"], true);
    }
    save(root.path(), &defaults()).unwrap();
    assert_eq!(state(root.path())["error"], Value::Null);
    // agy has only its interactive runtime (ADR-0136): an older file's switch is ignored.
    for legacy in [json!(false), json!("yes")] {
        let document = json!({"version": 1, "antigravity_interactive": legacy});
        assert!(
            validate(&document)
                .unwrap()
                .get("antigravity_interactive")
                .is_none()
        );
        save(root.path(), &document).unwrap();
        assert_eq!(state(root.path())["error"], Value::Null);
    }
}

#[test]
fn account_concurrency_defaults_to_five_and_null_means_no_limit() {
    let root = tempfile::tempdir().unwrap();
    assert_eq!(account_concurrency(root.path(), "claude"), Some(5));
    assert_eq!(account_concurrency(root.path(), "codex"), Some(5));
    assert_eq!(account_concurrency(root.path(), "antigravity"), Some(5));
    assert_eq!(account_concurrency(root.path(), "pi"), None);
    assert_eq!(account_concurrency(root.path(), "grok"), None);
    assert_eq!(
        state(root.path())["settings"]["account_concurrency"],
        json!({})
    );
    assert_eq!(
        validate(&json!({"version": 1})).unwrap()["account_concurrency"],
        json!({})
    );
    let limits = json!({"claude": 1, "codex": 10, "grok": null, "future-cli": 3});
    save(
        root.path(),
        &json!({"version": 1, "account_concurrency": limits}),
    )
    .unwrap();
    assert_eq!(account_concurrency(root.path(), "claude"), Some(1));
    assert_eq!(account_concurrency(root.path(), "codex"), Some(10));
    assert_eq!(account_concurrency(root.path(), "antigravity"), Some(5));
    assert_eq!(account_concurrency(root.path(), "grok"), None);
    assert_eq!(account_concurrency(root.path(), "pi"), None);
    assert_eq!(
        state(root.path())["settings"]["account_concurrency"],
        limits
    );
    // Saving another setting keeps every CLI's limit, unknown ones included.
    save(root.path(), &json!({"version": 1, "max_running": 4})).unwrap();
    assert_eq!(
        state(root.path())["settings"]["account_concurrency"],
        limits
    );
    assert_eq!(max_running(root.path()), 4);
}

#[test]
fn account_concurrency_is_strict_and_a_broken_saved_map_does_not_block_saving() {
    let root = tempfile::tempdir().unwrap();
    for bad in [
        json!(null),
        json!(5),
        json!([]),
        json!("5"),
        json!({"claude": 0}),
        json!({"claude": 11}),
        json!({"claude": -1}),
        json!({"claude": 5.0}),
        json!({"claude": true}),
        json!({"claude": "5"}),
        json!({"claude": 5, "future-cli": 0}),
    ] {
        let document = json!({"version": 1, "max_running": 3, "account_concurrency": bad});
        let error = save(root.path(), &document).unwrap_err();
        assert!(error.contains("account_concurrency"), "{bad}: {error}");
        assert!(!root.path().join(FILE).exists(), "{bad}");

        fs::write(
            root.path().join(FILE),
            serde_json::to_vec(&document).unwrap(),
        )
        .unwrap();
        assert!(state(root.path())["error"].is_string(), "{bad}");
        assert_eq!(account_concurrency(root.path(), "claude"), Some(5));
        save(
            root.path(),
            &json!({"version": 1, "claude_interactive": false}),
        )
        .unwrap();
        let healed = state(root.path());
        assert_eq!(healed["error"], Value::Null, "{bad}");
        assert_eq!(healed["settings"]["account_concurrency"], json!({}));
        assert_eq!(healed["settings"]["max_running"], 3);
        fs::remove_file(root.path().join(FILE)).unwrap();
    }
}

#[test]
fn card_avatar_defaults_to_logo_and_a_broken_saved_mode_does_not_block_saving() {
    let root = tempfile::tempdir().unwrap();
    assert_eq!(state(root.path())["settings"]["card_avatar"], "logo");
    for mode in ["character", "logo"] {
        save(root.path(), &json!({"version": 1, "card_avatar": mode})).unwrap();
        assert_eq!(state(root.path())["settings"]["card_avatar"], mode);
    }
    for bad in [json!("photo"), json!(null), json!(1)] {
        let document = json!({"version": 1, "card_avatar": bad});
        let error = save(root.path(), &document).unwrap_err();
        assert!(error.contains("card_avatar"), "{bad}: {error}");
        fs::write(
            root.path().join(FILE),
            serde_json::to_vec(&document).unwrap(),
        )
        .unwrap();
        assert!(state(root.path())["error"].is_string(), "{bad}");
        save(root.path(), &json!({"version": 1, "max_running": 4})).unwrap();
        let healed = state(root.path());
        assert_eq!(healed["error"], Value::Null, "{bad}");
        assert_eq!(healed["settings"]["card_avatar"], "logo");
    }
}
