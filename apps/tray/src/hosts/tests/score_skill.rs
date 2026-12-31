use super::*;

fn score_state(hosts: &Hosts, path: &Path) -> Value {
    skill::state(path, &hosts.context.home, skill::SCORE.1)["state"].clone()
}

fn write_data(hosts: &Hosts, name: &str, document: &Value) {
    save(&hosts.context.data.join(name), &document.to_string());
}

#[test]
fn extension_post_syncs_rules_and_owned_skill() {
    let (_temp, mut hosts) = fixture();
    use_current_service(&hosts);
    let h = host(&hosts, "codex");
    let skill = h.optional("agn-score").unwrap();
    let rules = h.root.path.join("AGENTS.md");
    executable_file(
        &hosts.context.search[0].join("codex"),
        "#!/bin/sh\nexit 99\n",
    );
    write_data(
        &hosts,
        "decision-keys.json",
        &json!({"version":1,"keys":{"gemini":"fake"}}),
    );
    write_data(
        &hosts,
        "orchestration.json",
        &json!({"version":1,"preset":"split"}),
    );
    hosts.action("connect", &json!({"id":"codex"})).unwrap();
    assert!(!skill.exists());
    let reader = crate::data::Reader::new(hosts.context.data.clone());
    reader.use_hosts(hosts);
    for enabled in [true, false, true] {
        let body = json!({"version":1,"extensions":{"score":enabled}}).to_string();
        let saved = reader.request("POST", "/app/settings", Some("1"), body.as_bytes());
        assert_eq!(saved.status, 200);
        assert_eq!(skill.join("SKILL.md").exists(), enabled);
        assert_eq!(
            fs::read_to_string(&rules).unwrap().contains("agn-score"),
            enabled
        );
    }
    save(&skill.join("SKILL.md"), "mine");
    let saved = reader.request(
        "POST",
        "/app/settings",
        Some("1"),
        br#"{"version":1,"extensions":{"score":false}}"#,
    );
    assert_eq!(saved.status, 200);
    assert_eq!(fs::read_to_string(skill.join("SKILL.md")).unwrap(), "mine");
}

#[test]
fn score_skill_follows_whether_the_decision_model_is_ready() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "pi");
    write_data(
        &hosts,
        "settings.json",
        &json!({"version":1,"extensions":{"score":true}}),
    );
    let score = h.optional("agn-score").unwrap();
    executable_file(&hosts.context.search[0].join("pi"), "#!/bin/sh\nexit 99\n");
    // No decision-model.json means Gemini, which has no key yet: nothing to install.
    hosts.action("connect", &json!({"id":"pi"})).unwrap();
    assert_eq!(score_state(&hosts, &score), "missing");

    // Saving the key through the settings route installs it on the connected host at once.
    let state = Mutex::new(Some(hosts));
    let post_key = |key: &str| {
        let body = serde_json::to_vec(&json!({"provider": "gemini", "key": key})).unwrap();
        let root = state.lock().unwrap().as_ref().unwrap().context.data.clone();
        crate::hosts::decision_request(&root, &state, "POST", "/app/decision-key", Some("1"), &body)
    };
    assert_eq!(post_key("g-key").status, 200);
    let hosts = state.lock().unwrap().take().unwrap();
    assert_eq!(score_state(&hosts, &score), "app");

    for (enabled, expected) in [(false, "missing"), (true, "app")] {
        crate::settings::save(
            &hosts.context.data,
            &json!({"version":1,"extensions":{"score":enabled}}),
        )
        .unwrap();
        assert!(hosts.sync_score_skills().is_empty());
        assert_eq!(score_state(&hosts, &score), expected);
    }

    let settings = hosts.context.data.join("settings.json");
    let saved_settings = fs::read(&settings).unwrap();
    fs::write(&settings, b"{").unwrap();
    assert!(hosts.sync_score_skills().is_empty());
    assert_eq!(score_state(&hosts, &score), "app");
    fs::write(&settings, saved_settings).unwrap();

    // A broken key file decides nothing: the copy stays, and none is installed on a guess.
    let keys = hosts.context.data.join("decision-keys.json");
    let saved_keys = fs::read(&keys).unwrap();
    fs::write(&keys, b"{").unwrap();
    hosts.ensure_skill(&h, true).unwrap();
    assert_eq!(score_state(&hosts, &score), "app");
    skill::remove(
        &score,
        &hosts.context.app,
        "pi",
        &hosts.context.home,
        skill::SCORE.1,
    )
    .unwrap();
    assert!(hosts.sync_score_skills().is_empty());
    assert_eq!(score_state(&hosts, &score), "missing");
    fs::write(&keys, saved_keys).unwrap();
    hosts.ensure_skill(&h, true).unwrap();
    assert_eq!(score_state(&hosts, &score), "app");

    // A removed source, or a source whose key is gone, takes the App's copy away.
    write_data(
        &hosts,
        "decision-model.json",
        &json!({"version": 1, "decision_provider": "ollama"}),
    );
    assert!(hosts.sync_score_skills().is_empty());
    assert_eq!(score_state(&hosts, &score), "missing");
    write_data(
        &hosts,
        "decision-model.json",
        &json!({"version": 1, "decision_provider": "openai", "decision_model": "gpt-6-luna"}),
    );
    hosts.ensure_skill(&h, true).unwrap();
    assert_eq!(score_state(&hosts, &score), "missing");
    // A custom endpoint needs no key, only its address and model.
    write_data(
        &hosts,
        "decision-model.json",
        &json!({"version": 1, "decision_provider": "custom",
        "decision_model": "m", "decision_base_url": "https://a.example/v1"}),
    );
    hosts.ensure_skill(&h, true).unwrap();
    assert_eq!(score_state(&hosts, &score), "app");

    // A copy the user wrote stays when the model becomes ready, stops being ready, or disconnects.
    write_data(
        &hosts,
        "decision-model.json",
        &json!({"version": 1, "decision_provider": "openai", "decision_model": "gpt-6-luna"}),
    );
    hosts.ensure_skill(&h, true).unwrap();
    save(&score.join("SKILL.md"), "---\nname: agn-score\n---\nmine\n");
    hosts.ensure_skill(&h, true).unwrap();
    assert_eq!(score_state(&hosts, &score), "external");
    // Becoming ready does not overwrite or back up the user's own copy.
    fs::remove_file(hosts.context.data.join("decision-model.json")).unwrap();
    assert!(hosts.sync_score_skills().is_empty());
    assert_eq!(score_state(&hosts, &score), "external");
    assert_eq!(
        fs::read_to_string(score.join("SKILL.md")).unwrap(),
        "---\nname: agn-score\n---\nmine\n"
    );
    // Disconnecting also keeps the user's own agn-score copy in place.
    let mut hosts = hosts;
    hosts.action("remove", &json!({"id":"pi"})).unwrap();
    assert_eq!(
        fs::read_to_string(score.join("SKILL.md")).unwrap(),
        "---\nname: agn-score\n---\nmine\n"
    );

    // Reconnecting with no user copy installs the App copy and disconnecting removes it.
    fs::remove_dir_all(&score).unwrap();
    hosts.action("connect", &json!({"id":"pi"})).unwrap();
    assert_eq!(score_state(&hosts, &score), "app");
    hosts.action("remove", &json!({"id":"pi"})).unwrap();
    assert!(!score.exists());
}

#[test]
fn default_off_clears_both_app_names_and_keeps_custom_former_score() {
    let (_temp, hosts) = fixture();
    let h = host(&hosts, "pi");
    let former = h.optional("agentnave-score").unwrap();
    let current = h.optional("agn-score").unwrap();
    for path in [&former, &current] {
        skill::install(
            path,
            &hosts.context.app,
            "pi",
            &hosts.context.home,
            skill::SCORE.1,
        )
        .unwrap();
    }
    save(&hosts.context.data.join("decision-keys.json"), "{");
    hosts.ensure_skill(&h, true).unwrap();
    assert!(!former.exists() && !current.exists());
    save(&former.join("SKILL.md"), "mine");
    hosts.ensure_skill(&h, true).unwrap();
    assert_eq!(fs::read_to_string(former.join("SKILL.md")).unwrap(), "mine");
}

#[test]
fn another_build_of_the_same_version_is_updated_and_its_former_name_cleared() {
    let (_temp, hosts) = fixture();
    let h = host(&hosts, "pi");
    write_data(
        &hosts,
        "settings.json",
        &json!({"version":1,"extensions":{"score":true}}),
    );
    let (former, score) = (
        h.optional("agentnave-score").unwrap(),
        h.optional("agn-score").unwrap(),
    );
    let (app, home) = (&hosts.context.app, &hosts.context.home);
    // Installs of merged commits keep the version, so an earlier one left other contents under it.
    let earlier: skill::Files = &[("SKILL.md", b"earlier build")];
    let keys = |text: &str| save(&hosts.context.data.join("decision-keys.json"), text);
    keys(r#"{"version":1,"keys":{"gemini":"g"}}"#);
    for path in [&former, &score] {
        skill::install(path, app, "pi", home, earlier).unwrap();
    }
    hosts.ensure_skill(&h, true).unwrap();
    assert_eq!(score_state(&hosts, &score), "app");
    assert!(!former.exists());
    assert!(!hosts.ensure_skill(&h, true).unwrap());

    // Once the decision model is not ready, such a copy goes away like any other of the App's.
    skill::remove(&score, app, "pi", home, skill::SCORE.1).unwrap();
    skill::install(&score, app, "pi", home, earlier).unwrap();
    keys(r#"{"version":1,"keys":{}}"#);
    hosts.ensure_skill(&h, true).unwrap();
    assert!(!score.exists());

    // One the user edited stays either way, its manifest still in place.
    skill::install(&score, app, "pi", home, earlier).unwrap();
    save(&score.join("SKILL.md"), "mine");
    for document in [
        r#"{"version":1,"keys":{}}"#,
        r#"{"version":1,"keys":{"gemini":"g"}}"#,
    ] {
        keys(document);
        assert!(!hosts.ensure_skill(&h, true).unwrap());
        assert_eq!(
            fs::read_to_string(score.join("SKILL.md")).unwrap(),
            "mine",
            "{document}"
        );
    }
}

#[test]
fn readiness_reads_the_model_and_its_key() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let ready = || crate::decision_model::ready(root);
    assert_eq!(ready(), Some(false));
    save(
        &root.join("decision-keys.json"),
        r#"{"version":1,"keys":{"gemini":"  "}}"#,
    );
    assert_eq!(ready(), Some(false));
    save(
        &root.join("decision-keys.json"),
        r#"{"version":1,"keys":{"gemini":"g"}}"#,
    );
    assert_eq!(ready(), Some(true));
    save(
        &root.join("decision-model.json"),
        r#"{"version":1,"decision_provider":"typesafe"}"#,
    );
    assert_eq!(ready(), Some(false));
    save(&root.join("decision-model.json"), "not json");
    assert_eq!(ready(), None);
    save(&root.join("decision-model.json"), r#"{"version":1}"#);
    save(
        &root.join("decision-keys.json"),
        r#"{"version":2,"keys":{}}"#,
    );
    assert_eq!(ready(), None);
    // Custom or retired source also returns None if decision-keys.json is broken.
    save(
        &root.join("decision-model.json"),
        r#"{"version":1,"decision_provider":"ollama"}"#,
    );
    assert_eq!(ready(), None);
    save(
        &root.join("decision-model.json"),
        r#"{"version":1,"decision_provider":"custom","decision_model":"m","decision_base_url":"https://a.example/v1"}"#,
    );
    assert_eq!(ready(), None);
    fs::remove_file(root.join("decision-keys.json")).unwrap();
    assert_eq!(ready(), Some(true));
    #[cfg(unix)]
    {
        // A dangling symlink on decision-keys.json or decision-model.json returns None, not Some(false).
        std::os::unix::fs::symlink(
            root.join("missing-target.json"),
            root.join("decision-keys.json"),
        )
        .unwrap();
        assert_eq!(ready(), None);
        fs::remove_file(root.join("decision-keys.json")).unwrap();
        fs::remove_file(root.join("decision-model.json")).unwrap();
        std::os::unix::fs::symlink(
            root.join("missing-model.json"),
            root.join("decision-model.json"),
        )
        .unwrap();
        assert_eq!(ready(), None);
    }
}
