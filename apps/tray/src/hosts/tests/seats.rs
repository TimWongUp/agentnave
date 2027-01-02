use super::*;

fn seat() -> Value {
    json!({"id": "s-1a2b3c", "kind": "custom", "role": "写代码", "description": "写代码",
        "provider": "codex", "model": "gpt-6.1-sol", "access": "write", "difficulty": "hard"})
}

fn worker_hard() -> Value {
    json!({"id": "worker-hard", "kind": "worker", "role": "通用执行", "description": "写代码",
        "provider": "claude", "model": "sonnet", "access": "write", "difficulty": "hard"})
}

fn table(picker: &str, seats: Vec<Value>) -> Value {
    json!({"version": 1, "picker": picker, "random_candidates": false,
        "enabled_roles": ["explorer", "worker"], "seats": seats})
}

fn connected_reader() -> (Reader, tempfile::TempDir, PathBuf) {
    connected_reader_at().0
}

fn connected_reader_at() -> ((Reader, tempfile::TempDir, PathBuf), PathBuf) {
    let (_temp, mut hosts) = fixture();
    // The service is not behind, so the rules are written at once.
    let site = hosts
        .context
        .home
        .join(".local/share/uv/tools/agentnave/lib/python3.12/site-packages");
    fs::remove_dir_all(site.join("agentnave-0.22.0.dist-info")).unwrap();
    save(
        &site.join(format!("agentnave-{VERSION}.dist-info/entry_points.txt")),
        "[console_scripts]\nagentnave-mcp = agentnave.relay:main\n",
    );
    for id in ["claude", "grok", "codex"] {
        let h = host(&hosts, id);
        executable_file(
            &hosts.context.search[0].join(h.binary),
            "#!/bin/sh\nexit 99\n",
        );
        assert_eq!(
            hosts.action("connect", &json!({"id": id})).unwrap()["ok"],
            true
        );
    }
    let home = hosts.context.home.clone();
    // The rules read the seats from the hosts' data folder, the reader's root in the App.
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path().to_path_buf();
    hosts.context.data = root.clone();
    let reader = Reader::new(root.clone());
    reader.use_hosts(hosts);
    assert_eq!(
        reader
            .request("POST", "/app/hosts/refresh", Some("1"), b"")
            .status,
        200
    );
    // The fixture's temporary home must outlive the reader.
    std::mem::forget(_temp);
    ((reader, directory, root), home)
}

fn post(reader: &Reader, path: &str, document: &Value) -> u16 {
    let body = serde_json::to_vec(document).unwrap();
    let response = reader.request("POST", path, Some("1"), &body);
    response.status
}

fn file(root: &Path, name: &str) -> Value {
    serde_json::from_slice(&fs::read(root.join(name)).unwrap()).unwrap()
}

#[test]
fn a_body_that_is_not_an_object_of_the_two_files_is_refused() {
    let (reader, _directory, root) = connected_reader();
    for body in [
        json!([]),
        json!([seat()]),
        json!("seats"),
        json!(3),
        json!(true),
        json!(null),
        json!({"seats": table("boss", vec![]), "orchestration": {}}),
        json!({"seats": [seat()]}),
        json!({"model": "gemini"}),
    ] {
        assert_eq!(post(&reader, "/app/seats", &body), 400, "{body}");
    }
    assert!(!root.join("seats.json").exists());
    assert!(!root.join("decision-model.json").exists());
    assert_eq!(
        reader
            .request("POST", "/app/seats", Some("1"), b"not json")
            .status,
        400
    );
    assert_eq!(
        reader.request("POST", "/app/seats", None, b"{}").status,
        403
    );
    // The older route is gone with the older file.
    assert_ne!(
        post(&reader, "/app/decision-seats", &json!({"version": 1})),
        200
    );
    assert!(!root.join("decision-seats.json").exists());
    // An empty object saves nothing and is no error.
    assert_eq!(post(&reader, "/app/seats", &json!({})), 200);
    assert!(!root.join("seats.json").exists());
}

#[test]
fn the_table_and_the_model_save_on_their_own_and_never_touch_the_older_files() {
    let (reader, _directory, root) = connected_reader();
    // The state of a new user, before anything is saved.
    let (status, state) = get(&reader, "/app/seats");
    assert_eq!(status, 200);
    assert_eq!(state["document"], crate::seats::new_user());
    assert_eq!(state["model"], Value::Null);
    // The table alone, trimmed as the service reads it.
    let mut padded = seat();
    padded["role"] = json!("  写代码 ");
    let wanted = table("boss", vec![worker_hard(), padded]);
    assert_eq!(post(&reader, "/app/seats", &json!({"seats": wanted})), 200);
    assert_eq!(
        file(&root, "seats.json"),
        table("boss", vec![worker_hard(), seat()])
    );
    assert!(!root.join("decision-model.json").exists());
    // The model alone, with its source's model named and the default source implicit.
    let model = json!({"version": 1, "decision_provider": "gemini"});
    assert_eq!(post(&reader, "/app/seats", &json!({"model": model})), 200);
    assert_eq!(
        file(&root, "decision-model.json"),
        json!({"version": 1, "decision_model": "gemini-decision-2"})
    );
    let (_, state) = get(&reader, "/app/seats");
    assert_eq!(state["model"]["decision_model"], "gemini-decision-2");
    assert_eq!(state["document"]["seats"][1]["id"], "s-1a2b3c");
    // Neither the older catalog nor the older seat fields of orchestration.json are written.
    let orchestration = json!({"version": 1, "preset": "split",
        "worker": {"hard": {"provider": "codex", "model": "o3"}}});
    fs::write(root.join("orchestration.json"), orchestration.to_string()).unwrap();
    let both = json!({"seats": table("decision", vec![seat()]),
        "model": {"version": 1, "decision_provider": "openai"}});
    assert_eq!(post(&reader, "/app/seats", &both), 200);
    assert!(!root.join("decision-seats.json").exists());
    let kept = file(&root, "orchestration.json");
    assert_eq!(kept["worker"], orchestration["worker"]);
    assert_eq!(file(&root, "seats.json")["picker"], "decision");
    assert_eq!(
        file(&root, "decision-model.json")["decision_model"],
        "gpt-6-luna"
    );
}

#[test]
fn nothing_is_written_when_either_file_would_be_refused() {
    let (reader, _directory, root) = connected_reader();
    let mut reserved = seat();
    reserved["id"] = json!("worker-easy");
    let good_model = json!({"version": 1});
    for body in [
        json!({"seats": table("boss", vec![reserved]), "model": good_model}),
        json!({"seats": table("auto", vec![]), "model": good_model}),
        json!({"seats": table("boss", vec![]), "model": {"version": 1, "seats": []}}),
        json!({"seats": table("boss", vec![]),
            "model": {"version": 1, "decision_provider": "custom", "decision_model": "m"}}),
        json!({"seats": table("boss", vec![]),
            "model": {"version": 1, "decision_provider": "ollama", "decision_model": "m"}}),
    ] {
        assert_eq!(post(&reader, "/app/seats", &body), 400, "{body}");
        assert!(!root.join("seats.json").exists(), "{body}");
        assert!(!root.join("decision-model.json").exists(), "{body}");
    }
}

#[test]
fn the_rules_follow_whoever_picks_the_seats_once_the_table_is_saved() {
    let ((reader, _directory, root), home) = connected_reader_at();
    crate::settings::switch(&root, json!({"specialists": true}));
    let split = json!({"version": 1, "preset": "split"});
    assert_eq!(post(&reader, "/app/orchestration", &split), 200);
    let block = || {
        let text = fs::read_to_string(home.join(".claude/CLAUDE.md")).unwrap();
        let start = text.find("<!-- AGENTNAVE:START -->").unwrap();
        let end = text.find("<!-- AGENTNAVE:END -->").unwrap();
        text[start..end].to_owned()
    };
    let boss_line = crate::rules::tests_support::dispatch_line("dispatch_split_named");
    let decision_line = crate::rules::tests_support::dispatch_line("dispatch_decision_named");
    // A new user: the boss picks, and the default groups are listed.
    let first = block();
    assert!(first.contains(&boss_line), "{first}");
    assert!(!first.contains(&decision_line));
    assert!(!first.contains("worker-frontend"));
    let active = crate::rules::tests_support::dispatch_line("dispatch_split");
    fs::write(
        root.join("bots.json"),
        json!({"version":2, "bots":[{"id":"writer","name":"写作","description":"撰稿"}]})
            .to_string(),
    )
    .unwrap();
    reader.sync_specialist_rules();
    assert!(block().contains(&active));
    assert_eq!(
        post(
            &reader,
            "/app/orchestration",
            &json!({"version":1,"preset":"split","auto_specialists":false})
        ),
        200
    );
    assert!(block().contains(&boss_line));
    assert_eq!(post(&reader, "/app/orchestration", &split), 200);
    assert!(block().contains(&active));
    // With the extension off the rules leave specialists out, roster or not (ADR-0181).
    let extension = |on: bool| json!({"version": 1, "extensions": {"specialists": on}});
    assert_eq!(post(&reader, "/app/settings", &extension(false)), 200);
    let off = block();
    assert!(
        !off.contains("start_bot") && !off.contains("never match"),
        "{off}"
    );
    assert!(root.join("bots.json").is_file());
    assert_eq!(post(&reader, "/app/settings", &extension(true)), 200);
    assert!(block().contains(&active));
    fs::remove_file(root.join("bots.json")).unwrap();
    reader.sync_specialist_rules();
    assert!(block().contains(&boss_line));
    // The decision model picks: its sentence, no group directory, no image line.
    let mut picked = table("decision", vec![worker_hard(), seat()]);
    picked["seats"].as_array_mut().unwrap().push(
        json!({"id": "image-generator", "kind": "image", "role": "生图",
            "description": "生成图片。", "provider": "codex", "model": "o3", "access": "write"}),
    );
    assert_eq!(post(&reader, "/app/seats", &json!({"seats": picked})), 200);
    let decided = block();
    assert!(decided.contains(&decision_line), "{decided}");
    assert!(!decided.contains(&boss_line));
    assert!(!decided.contains("`worker-easy/-hard`"));
    assert!(!decided.contains("Image seats"));
    // Back to the boss: the groups turned on, the image line; a custom card never shows.
    picked["picker"] = json!("boss");
    assert_eq!(post(&reader, "/app/seats", &json!({"seats": picked})), 200);
    let boss = block();
    assert!(boss.contains(&boss_line), "{boss}");
    assert!(boss.contains("`worker-easy/-hard`"));
    assert!(!boss.contains("worker-frontend"));
    assert!(boss.contains("Image seats: name one by its duties in `list_members`"));
    assert!(!boss.contains("s-1a2b3c"));
    // The orchestration page's presets follow the table too.
    let (_, state) = get(&reader, "/app/orchestration");
    assert_eq!(state["roles"].as_array().unwrap().len(), 2);
    let presets = state["seat_presets"].as_array().unwrap();
    assert_eq!(presets.len(), 6);
    assert!(
        presets
            .iter()
            .any(|preset| preset["name_en"] == "Hands-on testing"
                && preset["name_zh"] == "实机测试"
                && preset.get("access").is_none())
    );
    assert_eq!(state["presets"]["picker"], "boss");
    assert!(
        state["presets"]["split"]
            .as_str()
            .unwrap()
            .contains(&boss_line)
    );
    assert!(!root.join("decision-seats.json").exists());
}

#[test]
fn the_key_is_stored_privately_and_never_answered() {
    let (reader, _directory, root) = connected_reader();
    assert_eq!(
        post(
            &reader,
            "/app/decision-key",
            &json!({"key": "  AIza-secret-key  "})
        ),
        200
    );
    let file = fs::read_to_string(root.join("decision-keys.json")).unwrap();
    assert_eq!(
        serde_json::from_str::<Value>(&file).unwrap(),
        json!({"version": 1, "keys": {"gemini": "AIza-secret-key"}})
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = fs::metadata(root.join("decision-keys.json"))
            .unwrap()
            .permissions()
            .mode();
        assert_eq!(mode & 0o777, 0o600);
    }
    let state = reader.request("GET", "/app/seats", None, b"");
    let text = String::from_utf8(state.body).unwrap();
    assert!(!text.contains("AIza"), "{text}");
    let state: Value = serde_json::from_str(&text).unwrap();
    assert_eq!(state["key_set"], true);
    assert_eq!(state["model"], Value::Null);
    assert_eq!(state["document"], crate::seats::new_user());
    // The key is only recognizable: its masked text is answered, never its characters.
    assert_eq!(state["key_previews"], json!({"gemini": "••••-key"}));
    let stored = reader.request(
        "POST",
        "/app/decision-key",
        Some("1"),
        br#"{"provider":"openrouter","key":"sk-or-v1-abcdef0123456789"}"#,
    );
    let stored = String::from_utf8(stored.body).unwrap();
    assert!(!stored.contains("abcdef0123456789"), "{stored}");
    let stored: Value = serde_json::from_str(&stored).unwrap();
    assert_eq!(stored["key_set"], true);
    assert_eq!(
        stored["key_previews"],
        json!({"gemini": "••••-key", "openrouter": "sk-o…6789"})
    );
    assert_eq!(
        post(
            &reader,
            "/app/decision-key",
            &json!({"provider": "openrouter", "key": ""})
        ),
        200
    );
    // Clearing keeps the file readable by the service.
    assert_eq!(post(&reader, "/app/decision-key", &json!({"key": ""})), 200);
    let file: Value =
        serde_json::from_slice(&fs::read(root.join("decision-keys.json")).unwrap()).unwrap();
    assert_eq!(file, json!({"version": 1, "keys": {}}));
    let state = reader.request("GET", "/app/seats", None, b"");
    let state: Value = serde_json::from_slice(&state.body).unwrap();
    assert_eq!(state["key_set"], false);
    assert_eq!(state["key_previews"], json!({}));
    // A key with control characters, or a damaged file, is refused and the file left alone.
    assert_eq!(
        post(&reader, "/app/decision-key", &json!({"key": "a\nb"})),
        400
    );
    // Neither is one the service would refuse: a space inside, or anything but visible ASCII.
    for key in ["a b", "密钥", "a\u{a0}b"] {
        assert_eq!(
            post(&reader, "/app/decision-key", &json!({"key": key})),
            400
        );
    }
    fs::write(root.join("decision-keys.json"), "{broken").unwrap();
    let refused = reader.request("POST", "/app/decision-key", Some("1"), br#"{"key":"x"}"#);
    assert_eq!(refused.status, 400);
    assert!(!String::from_utf8_lossy(&refused.body).contains("broken"));
    assert_eq!(
        fs::read_to_string(root.join("decision-keys.json")).unwrap(),
        "{broken"
    );
    // A damaged file shows no previews, only the error.
    let (_, state) = get(&reader, "/app/seats");
    assert_eq!(state["key_previews"], json!({}));
    assert!(state["key_error"].is_string());
}

fn get(reader: &Reader, path: &str) -> (u16, Value) {
    let response = reader.request("GET", path, None, b"");
    (
        response.status,
        serde_json::from_slice(&response.body).unwrap(),
    )
}

#[test]
fn keys_are_kept_for_each_source_and_the_state_follows_the_source_in_use() {
    let (reader, _directory, root) = connected_reader();
    let (status, state) = get(&reader, "/app/seats");
    assert_eq!(status, 200);
    assert_eq!(
        state["keys"],
        json!({"gemini": false, "openai": false, "typesafe": false,
            "openrouter": false, "perplexity": false, "custom": false})
    );
    let key = |provider: &str, key: &str| {
        let body = serde_json::to_vec(&json!({"provider": provider, "key": key})).unwrap();
        reader.request("POST", "/app/decision-key", Some("1"), &body)
    };
    assert_eq!(key("openrouter", "or-secret-key").status, 200);
    assert_eq!(key("gemini", "g-secret-key").status, 200);
    // key_set is that of the source the saved model names; Gemini while none is saved.
    let (_, state) = get(&reader, "/app/seats");
    assert_eq!(state["key_set"], true);
    let model = json!({"version": 1, "decision_provider": "openrouter"});
    assert_eq!(post(&reader, "/app/seats", &json!({"model": model})), 200);
    assert_eq!(
        file(&root, "decision-model.json")["decision_model"],
        "liquid/d1.3-ultra"
    );
    key("openrouter", "");
    let (_, state) = get(&reader, "/app/seats");
    assert_eq!(state["key_set"], false);
    assert_eq!(state["keys"]["gemini"], true);
    assert!(!serde_json::to_string(&state).unwrap().contains("secret"));
    // A model naming a removed source opens as none chosen; saving that source is refused.
    let old = json!({"version": 1, "decision_provider": "ollama", "decision_model": "m",
        "decision_base_url": "http://127.0.0.1:11434"});
    fs::write(root.join("decision-model.json"), old.to_string()).unwrap();
    let (status, state) = get(&reader, "/app/seats");
    assert_eq!(status, 200);
    assert!(state["model_error"].is_null(), "{state}");
    assert_eq!(
        state["model"],
        json!({"version": 1, "decision_provider": "ollama"})
    );
    assert_eq!(state["key_set"], false);
    let refused = json!({"model": {"version": 1, "decision_provider": "ollama"}});
    assert_eq!(post(&reader, "/app/seats", &refused), 400);
    assert_eq!(file(&root, "decision-model.json"), old);
    // A damaged key file is reported without keys.
    fs::write(root.join("decision-keys.json"), "{broken").unwrap();
    let (_, state) = get(&reader, "/app/seats");
    assert!(state["key_error"].is_string());
    assert_eq!(state["keys"]["gemini"], false);
}

#[test]
fn a_model_catalog_is_a_read_that_takes_its_query_and_writes_nothing() {
    use std::io::{Read, Write};
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap();
    std::thread::spawn(move || {
        for stream in listener.incoming() {
            let Ok(mut stream) = stream else { return };
            let _ = stream.read(&mut [0; 4096]);
            let body = r#"{"data":[{"id":"sys:1b"}]}"#;
            let _ = write!(
                stream,
                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
        }
    });
    let (reader, _directory, root) = connected_reader();
    let before = fs::read_dir(&root).unwrap().count();
    let url = format!("http://{address}");
    let encoded = url.replace(':', "%3A").replace('/', "%2F");
    let (status, answer) = get(
        &reader,
        &format!("/app/decision-models?provider=custom&base_url={encoded}&refresh=1"),
    );
    assert_eq!(status, 200, "{answer}");
    assert_eq!(answer["provider"], "custom");
    assert_eq!(
        answer["models"],
        json!([{"id": "sys:1b", "name": "sys:1b"}])
    );
    assert_eq!(fs::read_dir(&root).unwrap().count(), before);
    // Anything but a GET is refused, and a source with no catalog or a bad address is a 400.
    assert_eq!(
        reader
            .request(
                "POST",
                "/app/decision-models?provider=custom",
                Some("1"),
                b"{}"
            )
            .status,
        405
    );
    for path in [
        "/app/decision-models",
        "/app/decision-models?provider=gemini",
        "/app/decision-models?provider=custom",
        "/app/decision-models?provider=custom&base_url=http%3A%2F%2Fexample.com",
        "/app/decision-models?provider=typesafe",
    ] {
        assert_eq!(get(&reader, path).0, 400, "{path}");
    }
}

#[test]
fn the_preview_shows_the_settings_without_opening_the_key_file() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let saved = json!({"version": 1, "picker": "decision", "seats": [seat()]});
    fs::write(root.join("seats.json"), serde_json::to_vec(&saved).unwrap()).unwrap();
    fs::write(
        root.join("decision-model.json"),
        r#"{"version": 1, "decision_model": "gemini-decision-1"}"#,
    )
    .unwrap();
    let state = |preview: bool| -> Value {
        let response = crate::hosts::decision::state(root, preview);
        assert_eq!(response.status, 200);
        serde_json::from_slice(&response.body).unwrap()
    };
    fs::write(
        root.join("decision-keys.json"),
        r#"{"version": 1, "keys": {"gemini": "AIza-secret-key"}}"#,
    )
    .unwrap();
    assert_eq!(state(false)["key_set"], true);
    let preview = state(true);
    assert_eq!(preview["document"]["seats"][0]["id"], "s-1a2b3c");
    assert_eq!(preview["document"]["picker"], "decision");
    assert_eq!(preview["model"]["decision_model"], "gemini-decision-1");
    assert_eq!(preview["key_set"], false);
    assert_eq!(preview["keys"]["gemini"], false);
    assert_eq!(preview["key_previews"], json!({}));
    assert!(
        preview["providers"]
            .as_array()
            .is_some_and(|all| !all.is_empty())
    );
    // A damaged file the App would report goes unnoticed, because the preview never reads it.
    fs::write(root.join("decision-keys.json"), "{broken").unwrap();
    assert!(state(false)["key_error"].is_string());
    assert_eq!(state(true)["key_error"], Value::Null);
    // A damaged table or model is reported on its own, the other still shown.
    fs::write(root.join("seats.json"), "{broken").unwrap();
    let broken = state(false);
    assert!(broken["error"].is_string());
    assert_eq!(broken["document"], Value::Null);
    assert_eq!(broken["model"]["decision_model"], "gemini-decision-1");
}
