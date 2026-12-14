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
        json!({
            "version": 1,
            "max_running": 2,
            "history_retention_days": null,
            "account_concurrency": {},
            "scorer": {"default_source": null, "allowed_dirs": []},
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
            "future": true,
            "x": 1,
            "history_retention_days": null,
            "account_concurrency": {},
            "scorer": {"default_source": null, "allowed_dirs": []},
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
        save(root.path(), &json!({"version": 1, "future": true})).unwrap();
        let healed = state(root.path());
        assert_eq!(healed["error"], Value::Null, "{bad}");
        assert_eq!(healed["settings"]["account_concurrency"], json!({}));
        assert_eq!(healed["settings"]["max_running"], 3);
        fs::remove_file(root.path().join(FILE)).unwrap();
    }
}

#[test]
fn scorer_validates_source_limit_relative_paths_and_partial_saves() {
    let root = tempfile::tempdir().unwrap();
    assert_eq!(
        defaults()["scorer"],
        json!({"default_source": null, "allowed_dirs": []})
    );

    for source in [
        json!(null),
        json!("gemini"),
        json!("openai"),
        json!("typesafe"),
        json!("openrouter"),
        json!("custom"),
        json!("perplexity"),
    ] {
        save(
            root.path(),
            &json!({"version": 1, "scorer": {"default_source": source, "allowed_dirs": ["/tmp/media-pool"]}}),
        )
        .unwrap();
        assert_eq!(
            state(root.path())["settings"]["scorer"]["default_source"],
            source
        );
    }

    // Limit 20 succeeds; 21 fails.
    let twenty: Vec<String> = (0..MAX_SCORER_ALLOWED_DIRS)
        .map(|i| format!("/tmp/scorer-dir-{i}"))
        .collect();
    save(
        root.path(),
        &json!({"version": 1, "scorer": {"default_source": "openai", "allowed_dirs": twenty}}),
    )
    .unwrap();
    assert_eq!(
        state(root.path())["settings"]["scorer"]["allowed_dirs"]
            .as_array()
            .unwrap()
            .len(),
        MAX_SCORER_ALLOWED_DIRS
    );

    let mut twenty_one = twenty;
    twenty_one.push("/tmp/scorer-dir-20".into());
    for bad in [
        json!(null),
        json!([]),
        json!("openai"),
        json!({"default_source": "ollama"}),
        json!({"default_source": "unknown"}),
        json!({"default_source": ""}),
        json!({"default_source": 123}),
        json!({"default_source": true}),
        json!({"allowed_dirs": null}),
        json!({"allowed_dirs": "/tmp/media-pool"}),
        json!({"allowed_dirs": [123]}),
        json!({"allowed_dirs": [""]}),
        json!({"allowed_dirs": ["   "]}),
        json!({"allowed_dirs": ["relative/dir"]}),
        json!({"allowed_dirs": ["./sub"]}),
        json!({"allowed_dirs": ["C:relative"]}),
        json!({"allowed_dirs": ["\\root-relative"]}),
        json!({"allowed_dirs": ["\\??\\C:\\work"]}),
        json!({"allowed_dirs": twenty_one}),
    ] {
        let doc = json!({"version": 1, "scorer": bad});
        assert!(save(root.path(), &doc).is_err(), "{bad}");
    }

    // Saving another key keeps valid scorer settings, and heals broken scorer on disk.
    save(root.path(), &json!({"version": 1, "max_running": 4})).unwrap();
    assert_eq!(
        state(root.path())["settings"]["scorer"]["default_source"],
        "openai"
    );

    fs::write(
        root.path().join(FILE),
        br#"{"version":1,"max_running":6,"scorer":{"default_source":"ollama"}}"#,
    )
    .unwrap();
    let isolated = state(root.path());
    assert_eq!(isolated["error"], Value::Null);
    assert!(isolated["scorer_error"].is_string());
    assert_eq!(isolated["settings"]["max_running"], 6);
    assert_eq!(
        isolated["settings"]["scorer"],
        json!({"default_source": null, "allowed_dirs": []})
    );
    save(root.path(), &json!({"version": 1, "max_running": 3})).unwrap();
    let healed = state(root.path());
    assert_eq!(healed["error"], Value::Null);
    assert_eq!(healed["scorer_error"], Value::Null);
    assert_eq!(healed["settings"]["max_running"], 3);
    assert_eq!(
        healed["settings"]["scorer"],
        json!({"default_source": null, "allowed_dirs": []})
    );
}

#[test]
fn invalid_scorer_keeps_other_settings_and_storage_retention() {
    let root = tempfile::tempdir().unwrap();
    fs::write(
        root.path().join(FILE),
        br#"{"version":1,"max_running":6,"history_retention_days":30,"account_concurrency":{"claude":2},"scorer":{"default_source":"ollama"}}"#,
    )
    .unwrap();

    let loaded = read(root.path()).unwrap().unwrap();
    assert_eq!(loaded["max_running"], 6);
    assert_eq!(loaded["history_retention_days"], 30);
    assert_eq!(loaded["account_concurrency"], json!({"claude": 2}));
    assert_eq!(
        loaded["scorer"],
        json!({"default_source": null, "allowed_dirs": []})
    );
    assert_eq!(max_running(root.path()), 6);
    assert_eq!(account_concurrency(root.path(), "claude"), Some(2));

    let shown = state(root.path());
    assert_eq!(shown["error"], Value::Null);
    assert!(shown["scorer_error"].is_string());
    assert_eq!(shown["saved"], true);
    assert_eq!(shown["settings"]["max_running"], 6);
    assert_eq!(shown["settings"]["history_retention_days"], 30);
    assert_eq!(
        shown["settings"]["account_concurrency"],
        json!({"claude": 2})
    );
    assert_eq!(
        shown["settings"]["scorer"],
        json!({"default_source": null, "allowed_dirs": []})
    );

    // Saving another setting preserves retention and account_concurrency while removing broken scorer.
    save(root.path(), &json!({"version": 1, "max_running": 5})).unwrap();
    let healed = state(root.path());
    assert_eq!(healed["error"], Value::Null);
    assert_eq!(healed["scorer_error"], Value::Null);
    assert_eq!(healed["settings"]["max_running"], 5);
    assert_eq!(healed["settings"]["history_retention_days"], 30);
    assert_eq!(
        healed["settings"]["account_concurrency"],
        json!({"claude": 2})
    );
    assert_eq!(
        healed["settings"]["scorer"],
        json!({"default_source": null, "allowed_dirs": []})
    );
}

#[test]
fn scorer_rejects_broad_allowed_dirs_on_save_and_request() {
    let root = tempfile::tempdir().unwrap();
    let base = tempfile::tempdir().unwrap();
    let home = base.path().join("Users").join("alice");
    let work = home.join("work");
    fs::create_dir_all(&work).unwrap();

    let extra_broad: Vec<String> = {
        #[cfg(unix)]
        {
            let link = base.path().join("home-alias");
            std::os::unix::fs::symlink(&home, &link).unwrap();
            vec![link.display().to_string()]
        }
        #[cfg(not(unix))]
        {
            Vec::new()
        }
    };

    let broad_cases: Vec<String> = [
        "/".to_string(),
        "/System/Volumes/Data".to_string(),
        home.display().to_string(),
        home.parent().unwrap().display().to_string(),
        "C:\\".to_string(),
        "C:/".to_string(),
        "\\\\server\\share".to_string(),
        "//server/share".to_string(),
        "/\\server\\share".to_string(),
    ]
    .into_iter()
    .chain(extra_broad)
    .collect();

    for broad in &broad_cases {
        let doc = json!({"version": 1, "scorer": {"allowed_dirs": [broad]}});
        let err = save_with_home(root.path(), &doc, Some(&home)).unwrap_err();
        assert!(err.contains("允许目录"), "{broad}: {err}");
    }

    // Valid directory under home succeeds.
    save_with_home(
        root.path(),
        &json!({"version": 1, "scorer": {"allowed_dirs": [work.display().to_string()]}}),
        Some(&home),
    )
    .unwrap();

    // POST /app/settings returns 400 on broad directory (e.g. "/").
    let bad_req =
        serde_json::to_vec(&json!({"version": 1, "scorer": {"allowed_dirs": ["/"]}})).unwrap();
    let resp = request(root.path(), "POST", Some("1"), &bad_req);
    assert_eq!(resp.status, 400);

    // Hand-edited broad dir on disk is still readable by GET without error, and server ignores it.
    fs::write(
        root.path().join(FILE),
        br#"{"version":1,"scorer":{"allowed_dirs":["/"]}}"#,
    )
    .unwrap();
    let get_resp = request(root.path(), "GET", None, b"");
    assert_eq!(get_resp.status, 200);
    let body: Value = serde_json::from_slice(&get_resp.body).unwrap();
    assert_eq!(body["error"], Value::Null);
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
    assert_eq!(isolated["scorer_error"], Value::Null);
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
