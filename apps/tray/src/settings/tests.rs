use super::*;

#[test]
fn extensions_follow_history_until_saved_and_preserve_future_keys() {
    let tmp = tempfile::tempdir().unwrap();
    let root = tmp.path();
    let scores = root.join("scores");
    fs::create_dir(&scores).unwrap();
    assert_eq!(extensions(root), extensions::normalized(None));
    let id = "score-000000000001";
    let record = json!({"score_id":id,"status":"finished"}).to_string();
    fs::write(scores.join(format!("{id}.checks.json")), &record).unwrap();
    fs::write(
        root.join("decision-keys.json"),
        r#"{"version":1,"keys":{"gemini":"fake"}}"#,
    )
    .unwrap();
    assert_eq!(extensions(root), extensions::normalized(None));
    fs::write(scores.join(format!("{id}.json")), &record).unwrap();
    assert_eq!(
        extensions(root),
        extensions::normalized(Some(&json!({"score": true})))
    );
    assert!(!root.join(FILE).exists());
    let fixtures =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("../../tests/fixtures/app-files/settings");
    fs::copy(
        fixtures.join("valid-extensions-malformed.json"),
        root.join(FILE),
    )
    .unwrap();
    assert_eq!(extensions(root), extensions::normalized(None));
    fs::copy(
        fixtures.join("valid-extensions-isolated.json"),
        root.join(FILE),
    )
    .unwrap();
    assert_eq!(
        extensions(root),
        extensions::normalized(Some(&json!({"future":{"mode":"x"}})))
    );
    let body = br#"{"version":1,"extensions":{"score":true}}"#;
    assert_eq!(request(root, "POST", None, body).status, 403);
    assert_eq!(request(root, "POST", Some("1"), body).status, 200);
    assert_eq!(
        extensions(root),
        extensions::normalized(Some(&json!({"score":true,"future":{"mode":"x"}})))
    );
    assert_eq!(max_running(root), 7);
    assert_eq!(
        fs::read_to_string(scores.join(format!("{id}.json"))).unwrap(),
        record
    );
}

/// `tests/test_extensions.py` reads the same cases.
#[test]
fn extension_cases_match_the_service() {
    let cases: Vec<Value> = serde_json::from_str(include_str!(
        "../../../../tests/fixtures/extensions/cases.json"
    ))
    .unwrap();
    let names =
        |list: &Value| -> Vec<String> { serde_json::from_value(list.clone()).unwrap_or_default() };
    for case in &cases {
        let name = &case["name"];
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        for (file, content) in case["files"].as_object().unwrap() {
            let path = root.join(file);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            let text = content
                .as_str()
                .map_or_else(|| content.to_string(), str::to_owned);
            fs::write(path, text).unwrap();
        }
        if let Some(links) = case.get("links") {
            if cfg!(windows) {
                continue;
            }
            #[cfg(unix)]
            for (link, target) in links.as_object().unwrap() {
                let target = root.join(target.as_str().unwrap());
                std::os::unix::fs::symlink(target, root.join(link)).unwrap();
            }
            assert!(links.is_object());
        }
        let shown = extensions(root);
        let mut on: Vec<&str> = extensions::KEYS
            .into_iter()
            .filter(|key| shown[key] == true)
            .collect();
        on.sort_unstable();
        assert_eq!(on, names(&case["enabled"]), "{name}");
        let mut pending: Vec<&str> = extensions::KEYS
            .into_iter()
            .filter(|key| extension(root, key).is_none())
            .collect();
        pending.sort_unstable();
        assert_eq!(pending, names(&case["pending"]), "{name}");

        // Saving another setting settles every key but the undecided ones, and nothing changes.
        save(root, &json!({"version": 1, "max_running": 3})).unwrap();
        let saved: Value = serde_json::from_slice(&fs::read(root.join(FILE)).unwrap()).unwrap();
        for key in extensions::KEYS {
            let kept = saved["extensions"].get(key);
            assert_eq!(kept.is_none(), pending.contains(&key), "{name}: {key}");
        }
        assert_eq!(extensions(root), shown, "{name}");
    }
}

/// History that cannot be read yet is no reason to save a switch as off.
#[cfg(unix)]
#[test]
fn history_that_cannot_be_read_stays_undecided_until_it_can() {
    use std::os::unix::fs::PermissionsExt;
    for (key, folder, file, text) in [
        ("memory_dream", "memory-history", "general.jsonl", "{}\n"),
        ("memory_dream", "dreams", "general-state.json", "{}"),
        (
            "score",
            "scores",
            "score-000000000001.json",
            r#"{"score_id":"score-000000000001","status":"finished"}"#,
        ),
    ] {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        let dir = root.join(folder);
        fs::create_dir(&dir).unwrap();
        fs::write(dir.join(file), text).unwrap();
        fs::write(
            root.join("decision-keys.json"),
            r#"{"version":1,"keys":{"gemini":"fake"}}"#,
        )
        .unwrap();
        let allow = |mode| fs::set_permissions(&dir, fs::Permissions::from_mode(mode)).unwrap();
        allow(0o000);
        if fs::read_dir(&dir).is_ok() {
            allow(0o700); // root reads everything
            return;
        }
        let locked = extension(root, key);
        let saved = save(root, &json!({"version": 1, "max_running": 3}));
        allow(0o700);
        assert_eq!(locked, None, "{folder}");
        saved.unwrap();
        let file: Value = serde_json::from_slice(&fs::read(root.join(FILE)).unwrap()).unwrap();
        assert!(file["extensions"].get(key).is_none(), "{folder}");
        assert_eq!(extension(root, key), Some(true), "{folder}");
    }
}

/// What a save itself adds to the file is no sign that a feature was in use.
#[test]
fn a_save_is_no_earlier_use() {
    let tmp = tempfile::tempdir().unwrap();
    let memory = json!({"version":1,"memory":{"root":null,"apps":{"claude":true}}});
    save(tmp.path(), &memory).unwrap();
    assert_eq!(extension(tmp.path(), "memory_dream"), Some(false));
}

#[test]
fn uncertain_score_migration_survives_unrelated_saves() {
    let tmp = tempfile::tempdir().unwrap();
    let root = tmp.path();
    fs::create_dir(root.join("scores")).unwrap();
    fs::write(
        root.join("scores/score-000000000001.json"),
        r#"{"score_id":"score-000000000001","status":"finished"}"#,
    )
    .unwrap();
    let keys = root.join("decision-keys.json");
    fs::write(&keys, b"{").unwrap();
    for limit in [2, 3] {
        save(root, &json!({"version":1,"max_running":limit})).unwrap();
        let saved: Value = serde_json::from_slice(&fs::read(root.join(FILE)).unwrap()).unwrap();
        assert_eq!(
            saved["extensions"],
            json!({"specialists":false,"memory_dream":false,"voice":false})
        );
        assert_eq!(score_skill_ready(root), None);
        assert_eq!(extensions(root)["score"], false);
    }
    fs::write(keys, r#"{"version":1,"keys":{"gemini":"fake"}}"#).unwrap();
    assert_eq!(extensions(root)["score"], true);
    save(root, &json!({"version":1,"extensions":{"future":42}})).unwrap();
    assert_eq!(
        extensions(root),
        extensions::normalized(Some(&json!({"score":true,"future":42})))
    );
}

#[test]
fn invalid_extension_patch_is_rejected_before_writing() {
    let tmp = tempfile::tempdir().unwrap();
    let root = tmp.path();
    let file = root.join(FILE);
    fs::write(
        &file,
        br#"{"version":1,"history_retention_days":45,"extensions":{"score":true}}"#,
    )
    .unwrap();
    assert_eq!(extensions(root)["score"], false);
    assert_eq!(score_skill_ready(root), None);
    save(root, &json!({"version":1,"extensions":{"score":true}})).unwrap();
    assert_eq!(extensions(root)["score"], true);
    assert!(state(root)["settings"]["history_retention_days"].is_null());
    let saved = fs::read(&file).unwrap();
    for patch in [
        json!("bad"),
        json!(null),
        json!({"score":1}),
        json!({"score":"true"}),
        json!({"score":null}),
        json!({"specialists":1}),
        json!({"score":true,"memory_dream":"on"}),
        json!({"voice":null}),
    ] {
        let body = json!({"version":1,"extensions":patch}).to_string();
        assert_eq!(
            request(root, "POST", Some("1"), body.as_bytes()).status,
            400
        );
        assert_eq!(fs::read(&file).unwrap(), saved);
    }
}

#[test]
fn preview_rejects_extension_write() {
    let tmp = tempfile::tempdir().unwrap();
    let root = tmp.path();
    for key in extensions::KEYS {
        let body = json!({"version": 1, "extensions": {key: true}}).to_string();
        let response = request(root, "POST", Some("1"), body.as_bytes());
        assert_eq!(response.status, if crate::PREVIEW { 403 } else { 200 });
        assert_eq!(root.join(FILE).exists(), !crate::PREVIEW);
    }
}

#[test]
fn settings_default_validate_and_save_atomically() {
    let root = tempfile::tempdir().unwrap();
    assert_eq!(DEFAULT_MAX_RUNNING, 12);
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
        json!({
            "version": 1,
            "max_running": 2,
            "extensions": extensions::normalized(None),
            "office_desk_limit": 6,
            "history_retention_days": null,
            "account_concurrency": {},
            "memory": {"root": null, "apps": {}}
        })
    );
    save(
        root.path(),
        &json!({"version": 1, "max_running": 5, "x": 1}),
    )
    .unwrap();
    let saved: Value = serde_json::from_slice(&fs::read(root.path().join(FILE)).unwrap()).unwrap();
    assert_eq!(
        saved,
        json!({
            "version": 1,
            "max_running": 5,
            "office_desk_limit": 6,
            "future": true,
            "extensions": extensions::normalized(None),
            "x": 1,
            "history_retention_days": null,
            "account_concurrency": {},
            "memory": {"root": null, "apps": {}}
        })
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
fn desk_limit_is_independent_and_bad_display_settings_do_not_reset_concurrency() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    fs::write(root.join(FILE), br#"{"version":1,"max_running":2}"#).unwrap();
    assert_eq!(office_desk_limit(root), 6);
    assert_eq!(
        state(root)["limits"]["office_desk_limit"],
        json!({"min": 1, "max": 12, "default": 6})
    );
    for n in [1, 12] {
        save(root, &json!({"version":1,"office_desk_limit":n})).unwrap();
        assert_eq!(max_running(root), 2);
        assert_eq!(office_desk_limit(root), n);
    }
    save(root, &json!({"version":1,"max_running":3})).unwrap();
    for bad in [
        json!(0),
        json!(13),
        json!(20),
        json!(21),
        json!(1.5),
        json!(false),
        json!(null),
    ] {
        assert!(save(root, &json!({"version":1,"office_desk_limit":bad})).is_err());
    }
    assert_eq!(office_desk_limit(root), 12);
    // Legacy values 13–20 on disk read cleanly as 12 without error or dropping to default 6.
    for legacy in [13, 20] {
        fs::write(
            root.join(FILE),
            format!(
                r#"{{"version":1,"max_running":4,"history_retention_days":90,"office_desk_limit":{legacy}}}"#
            ),
        )
        .unwrap();
        let shown = state(root);
        assert_eq!(
            shown["error"],
            Value::Null,
            "legacy {legacy} must not error"
        );
        assert_eq!(shown["settings"]["office_desk_limit"], 12);
        assert_eq!(shown["settings"]["max_running"], 4);
        assert_eq!(shown["settings"]["history_retention_days"], 90);
        assert_eq!(office_desk_limit(root), 12);
        // Saving another setting preserves the clamped 12 rather than resetting to default 6.
        save(root, &json!({"version":1,"max_running":5})).unwrap();
        assert_eq!(office_desk_limit(root), 12);
        assert_eq!(max_running(root), 5);
        assert_eq!(state(root)["settings"]["history_retention_days"], 90);
    }
    fs::write(
        root.join(FILE),
        br#"{"version":1,"max_running":3,"office_desk_limit":0}"#,
    )
    .unwrap();
    assert_eq!(max_running(root), 3);
    assert_eq!(office_desk_limit(root), 6);
    save(root, &json!({"version":1,"history_retention_days":30})).unwrap();
    assert_eq!(max_running(root), 3);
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
fn partial_saves_preserve_other_settings_and_retired_switches_are_ignored() {
    let root = tempfile::tempdir().unwrap();
    save(
        root.path(),
        &json!({"version": 1, "max_running": 4, "history_retention_days": 90, "future": "keep"}),
    )
    .unwrap();
    save(root.path(), &json!({"version": 1, "max_running": 6})).unwrap();
    let saved: Value = serde_json::from_slice(&fs::read(root.path().join(FILE)).unwrap()).unwrap();
    assert_eq!(saved["max_running"], 6);
    assert_eq!(saved["history_retention_days"], 90);
    assert_eq!(saved["future"], "keep");
    // agy (ADR-0136) and Claude (ADR-0056) have only their interactive runtime: an older
    // file's switch is ignored, whatever its value.
    for key in ["antigravity_interactive", "claude_interactive"] {
        for legacy in [json!(false), json!("yes")] {
            let document = json!({"version": 1, key: legacy});
            assert!(validate(&document).unwrap().get(key).is_none());
            fs::write(
                root.path().join(FILE),
                serde_json::to_vec(&document).unwrap(),
            )
            .unwrap();
            assert_eq!(state(root.path())["error"], Value::Null);
            assert!(state(root.path())["settings"].get(key).is_none());
            save(root.path(), &document).unwrap();
            assert_eq!(state(root.path())["error"], Value::Null);
        }
    }
}

#[test]
fn account_concurrency_defaults_to_six_for_every_cli_and_null_means_no_limit() {
    let root = tempfile::tempdir().unwrap();
    for provider in ["claude", "codex", "antigravity", "pi", "grok"] {
        assert_eq!(account_concurrency(root.path(), provider), Some(6));
    }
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
    assert_eq!(account_concurrency(root.path(), "antigravity"), Some(6));
    assert_eq!(account_concurrency(root.path(), "grok"), None);
    assert_eq!(account_concurrency(root.path(), "pi"), Some(6));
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
        assert_eq!(account_concurrency(root.path(), "claude"), Some(6));
        save(root.path(), &json!({"version": 1, "future": true})).unwrap();
        let healed = state(root.path());
        assert_eq!(healed["error"], Value::Null, "{bad}");
        assert_eq!(healed["settings"]["account_concurrency"], json!({}));
        assert_eq!(healed["settings"]["max_running"], 3);
        fs::remove_file(root.path().join(FILE)).unwrap();
    }
}

#[test]
fn a_legacy_scorer_section_is_ignored_and_dropped_on_the_next_save() {
    let root = tempfile::tempdir().unwrap();
    assert!(defaults().get("scorer").is_none());
    // An older App's section, valid or not, never invalidates the rest of the file.
    for scorer in [
        r#"{"default_source":"openai","allowed_dirs":["/tmp/media"]}"#,
        r#"{"default_source":"ollama","allowed_dirs":["relative",3]}"#,
        "[]",
    ] {
        fs::write(
            root.path().join(FILE),
            format!(
                r#"{{"version":1,"max_running":6,"history_retention_days":30,"account_concurrency":{{"claude":2}},"scorer":{scorer}}}"#
            ),
        )
        .unwrap();
        let loaded = read(root.path()).unwrap().unwrap();
        assert!(loaded.get("scorer").is_none(), "{scorer}");
        assert_eq!(max_running(root.path()), 6);
        assert_eq!(account_concurrency(root.path(), "claude"), Some(2));
        let shown = state(root.path());
        assert_eq!(shown["error"], Value::Null);
        assert!(shown.get("scorer_error").is_none());
        assert_eq!(shown["settings"]["history_retention_days"], 30);

        // Saving another setting keeps the others and drops the retired section.
        save(root.path(), &json!({"version": 1, "max_running": 5})).unwrap();
        let saved: Value =
            serde_json::from_slice(&fs::read(root.path().join(FILE)).unwrap()).unwrap();
        assert!(saved.get("scorer").is_none(), "{scorer}");
        assert_eq!(saved["max_running"], 5);
        assert_eq!(saved["history_retention_days"], 30);
        assert_eq!(saved["account_concurrency"], json!({"claude": 2}));
    }
    // A page from an older App posting a scorer section saves without it.
    let body =
        serde_json::to_vec(&json!({"version": 1, "scorer": {"allowed_dirs": ["/"]}})).unwrap();
    assert_eq!(request(root.path(), "POST", Some("1"), &body).status, 200);
    let saved: Value = serde_json::from_slice(&fs::read(root.path().join(FILE)).unwrap()).unwrap();
    assert!(saved.get("scorer").is_none());
}

#[test]
fn memory_is_isolated_validated_and_kept_on_partial_saves() {
    let root = tempfile::tempdir().unwrap();
    assert_eq!(memory_root(root.path()), None);
    assert_eq!(defaults()["memory"], json!({"root": null, "apps": {}}));
    let memory = root.path().join("memory");
    save(
        root.path(),
        &json!({"version": 1, "memory": {"root": memory, "apps": {"claude": true, "zcode": false}}}),
    )
    .unwrap();
    assert_eq!(memory_root(root.path()), Some(memory.clone()));
    // Saving another key keeps the memory section.
    save(root.path(), &json!({"version": 1, "max_running": 4})).unwrap();
    let shown = state(root.path());
    assert_eq!(shown["settings"]["memory"]["apps"]["claude"], true);
    assert_eq!(memory_root(root.path()), Some(memory));
    for bad in [
        json!([]),
        json!({"root": "relative"}),
        json!({"root": 1}),
        json!({"apps": {"claude": 1}}),
        json!({"apps": []}),
    ] {
        assert!(
            save(root.path(), &json!({"version": 1, "memory": bad})).is_err(),
            "{bad}"
        );
    }
    let home = root.path().join("home");
    fs::create_dir_all(&home).unwrap();
    let broad = json!({"version": 1, "memory": {"root": home}});
    assert!(validate_for_save_with_home(&broad, Some(&home)).is_err());
    // A broken saved section falls back to defaults, reports why, and keeps the other settings.
    fs::write(
        root.path().join(FILE),
        br#"{"version":1,"max_running":6,"memory":{"root":"relative"}}"#,
    )
    .unwrap();
    let isolated = state(root.path());
    assert!(isolated["memory_error"].is_string());
    assert_eq!(isolated["settings"]["max_running"], 6);
    assert_eq!(
        isolated["settings"]["memory"],
        json!({"root": null, "apps": {}})
    );
    assert_eq!(memory_root(root.path()), None);
    // A root that is absolute only on the other platform, or a whole broken file, means the
    // default too, as on the service side.
    let foreign = if cfg!(windows) {
        "/elsewhere"
    } else {
        "C:\\elsewhere"
    };
    for raw in [
        json!({"version": 1, "memory": {"root": foreign}}).to_string(),
        r#"{"version":1,"memory":null}"#.to_owned(),
        "not json".to_owned(),
    ] {
        fs::write(root.path().join(FILE), &raw).unwrap();
        assert_eq!(memory_root(root.path()), None, "{raw}");
    }
    save(root.path(), &json!({"version": 1, "max_running": 7})).unwrap();
    assert_eq!(state(root.path())["memory_error"], Value::Null);
}
