use super::*;
use crate::preferences::general::with_test_language;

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
fn legacy_language_is_ignored_and_interface_changes_leave_rules_untouched() {
    let (_temp, hosts, data, rules) = connected();
    let settings = data.join("settings.json");
    let mut saved: Value = serde_json::from_slice(&fs::read(&settings).unwrap()).unwrap();
    saved["rules_language"] = json!("zh");
    saved["future"] = json!({"key": 42});
    fs::write(&settings, saved.to_string()).unwrap();
    let before = fs::read_to_string(&rules).unwrap();
    assert!(before.contains(EN) && !before.contains(ZH));
    assert!(before.contains("Memory root: ") && before.contains("- [stated] 用户原话"));
    fs::write(
        &rules,
        before.replace(EN, ZH).replace("Memory root: ", "记忆根："),
    )
    .unwrap();
    for lang in ["zh", "en"] {
        with_test_language(lang, || {
            assert!(crate::memory::enabled(&data));
            assert!(super::super::sync_orchestration(&data, &hosts, &[]).is_empty());
            assert!(hosts.sync_memory_rules().is_empty());
            assert_eq!(fs::read_to_string(&rules).unwrap(), before);
            assert_eq!(fs::read_to_string(&settings).unwrap(), saved.to_string());
        });
    }
    let state = Mutex::new(Some(hosts));
    let preview = crate::memory::request(&data, &state, "GET", "/app/memory/l0", None, b"");
    assert_eq!(preview.status, 200);
    let body: Value = serde_json::from_slice(&preview.body).unwrap();
    assert!(body["text"].as_str().unwrap().starts_with("Memory root: "));
    assert_eq!(fs::read_to_string(&rules).unwrap(), before);
}
