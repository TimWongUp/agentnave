//! The hosts' rules keep their own language, apart from the interface language.
use super::*;
use crate::preferences::general::with_test_language;
use crate::rules::language;

fn post(root: &Path, state: &Mutex<Option<Hosts>>, payload: Value) -> (u16, Value) {
    let response = super::super::request::orchestration_request(
        root,
        state,
        "POST",
        "/app/orchestration/language",
        Some("1"),
        payload.to_string().as_bytes(),
    );
    (
        response.status,
        serde_json::from_slice(&response.body).unwrap(),
    )
}

/// Claude connected, orchestration on, and a memory root with one page of the user's own.
fn connected() -> (TempDir, Hosts, std::path::PathBuf, std::path::PathBuf) {
    let (temp, mut hosts) = fixture();
    let home = hosts.context.home.clone();
    let data = hosts.context.data.clone();
    // Rules are held back while the local service is older than the App.
    let site = home.join(".local/share/uv/tools/agentnave/lib/python3.12/site-packages");
    fs::remove_dir_all(site.join("agentnave-0.22.0.dist-info")).unwrap();
    save(
        &site.join(format!("agentnave-{VERSION}.dist-info/entry_points.txt")),
        "[console_scripts]\nagentnave-mcp = agentnave.relay:main\n",
    );
    crate::settings::switch(&data, json!({"memory_dream": true}));
    crate::members::save_orchestration(&data, &json!({"version": 1, "preset": "split"})).unwrap();
    save(
        &home.join(".agentnave-memory/preferences.md"),
        "- [stated] 用户原话\n",
    );
    executable_file(
        &hosts.context.search[0].join("claude"),
        "#!/bin/sh\nexit 0\n",
    );
    hosts.action("connect", &json!({"id": "claude"})).unwrap();
    let failures = super::super::sync_orchestration(&data, &hosts, &[]);
    assert!(failures.is_empty(), "{failures:?}");
    let rules = home.join(".claude/CLAUDE.md");
    (temp, hosts, data, rules)
}

const ZH: &str = "## AgentNave 编排偏好";
const EN: &str = "## AgentNave orchestration preferences";

#[test]
fn an_earlier_install_stays_chinese_and_a_new_one_follows_the_interface() {
    for (interface, fresh) in [("zh", "zh"), ("en", "en")] {
        with_test_language(interface, || {
            let dir = tempfile::tempdir().unwrap();
            assert_eq!(language::resolve(dir.path()), Ok(fresh));
            language::ensure_saved(dir.path());
            assert_eq!(crate::settings::rules_language(dir.path()), Ok(Some(fresh)));
        });
        for earlier in [
            "settings.json",
            "orchestration.json",
            "seats.json",
            "t3-seats.json",
        ] {
            with_test_language(interface, || {
                let dir = tempfile::tempdir().unwrap();
                fs::write(dir.path().join(earlier), r#"{"version": 1}"#).unwrap();
                assert_eq!(language::resolve(dir.path()), Ok("zh"), "{earlier}");
                language::ensure_saved(dir.path());
                assert_eq!(crate::settings::rules_language(dir.path()), Ok(Some("zh")));
            });
        }
    }
}

#[test]
fn saving_the_language_keeps_other_settings_and_a_damaged_file() {
    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("settings.json");
    fs::write(&file, r#"{"version": 1, "later": {"a": 1}}"#).unwrap();
    crate::settings::save_rules_language(dir.path(), "en").unwrap();
    let saved: Value = serde_json::from_slice(&fs::read(&file).unwrap()).unwrap();
    assert_eq!(
        saved,
        json!({"version": 1, "later": {"a": 1}, "rules_language": "en"})
    );
    // An ordinary settings save keeps the choice.
    crate::settings::switch(dir.path(), json!({"memory_dream": true}));
    assert_eq!(language::resolve(dir.path()), Ok("en"));

    fs::write(&file, "{broken").unwrap();
    language::ensure_saved(dir.path());
    assert!(crate::settings::save_rules_language(dir.path(), "zh").is_err());
    assert_eq!(fs::read_to_string(&file).unwrap(), "{broken");
}

#[test]
fn only_the_explicit_switch_changes_the_language_of_the_hosts_rules() {
    let (_temp, hosts, data, rules) = connected();
    let read = || fs::read_to_string(&rules).unwrap();
    let before = read();
    assert!(
        before.contains(ZH) && before.contains("记忆根："),
        "{before}"
    );

    // The interface in English, then a refresh: not one byte changes.
    with_test_language("en", || {
        assert!(super::super::sync_orchestration(&data, &hosts, &[]).is_empty());
        assert!(hosts.sync_memory_rules().is_empty());
    });
    assert_eq!(read(), before);

    let state = Mutex::new(Some(hosts));
    let (status, reply) = post(&data, &state, json!({"language": "en"}));
    assert_eq!((status, &reply["rules_language"]), (200, &json!("en")));
    assert_eq!(reply["failures"], json!([]));
    let english = read();
    assert!(english.contains(EN) && !english.contains(ZH), "{english}");
    assert!(english.contains("Memory root: ") && !english.contains("记忆根："));
    assert!(english.contains("用户原话"), "memory is not translated");

    // A Chinese interface does not turn them back, and neither does a refresh.
    let guard = state.lock().unwrap();
    let hosts = guard.as_ref().unwrap();
    with_test_language("zh", || {
        assert!(super::super::sync_orchestration(&data, hosts, &[]).is_empty());
        assert!(hosts.sync_memory_rules().is_empty());
    });
    assert_eq!(read(), english);

    // Nor do settings that cannot be read: the files say which language they are in.
    fs::write(data.join("settings.json"), "{broken").unwrap();
    assert_eq!(hosts.rules_document(&json!({}))["rules_language"], "en");
    drop(guard);
    let preview = crate::memory::request(&data, &state, "GET", "/app/memory/l0", None, b"");
    assert_eq!(preview.status, 200);
    let body: Value = serde_json::from_slice(&preview.body).unwrap();
    assert!(body["text"].as_str().unwrap().starts_with("Memory root: "));
    assert_eq!(read(), english);
    let (status, _) = post(&data, &state, json!({"language": "zh"}));
    assert_eq!(status, 409);
    assert_eq!(read(), english);
}

#[test]
fn startup_and_wrong_method_do_not_save_or_claim_to_sync() {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path();
    let state = Mutex::new(None);
    for (lang, message) in [
        ("zh", "此路由只接受 POST"),
        ("en", "This route only accepts POST"),
    ] {
        with_test_language(lang, || {
            let response = super::super::request::orchestration_request(
                data,
                &state,
                "GET",
                "/app/orchestration/language",
                None,
                b"",
            );
            assert_eq!(response.status, 405);
            assert!(String::from_utf8(response.body).unwrap().contains(message));
            assert_eq!(post(data, &state, json!({"language": lang})).0, 503);
            assert!(!data.join("settings.json").exists());
        });
    }
}

#[test]
fn the_switch_refuses_other_languages_and_reports_blocks_left_behind() {
    let (_temp, hosts, data, rules) = connected();
    let before = fs::read_to_string(&rules).unwrap();
    let state = Mutex::new(Some(hosts));
    for payload in [json!({}), json!({"language": "fr"}), json!({"language": 1})] {
        assert_eq!(post(&data, &state, payload).0, 400);
    }
    assert_eq!(fs::read_to_string(&rules).unwrap(), before);

    fs::write(data.join("orchestration.json"), "{broken").unwrap();
    let (status, reply) = post(&data, &state, json!({"language": "en"}));
    assert_eq!(status, 200);
    let failures = reply["failures"].as_array().unwrap();
    assert!(
        failures.iter().any(|failure| failure["path"]
            .as_str()
            .unwrap()
            .ends_with("orchestration.json")),
        "{reply}"
    );
}
