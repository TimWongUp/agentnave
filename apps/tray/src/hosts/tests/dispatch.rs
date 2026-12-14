use super::*;
use crate::response::Response;

fn body(response: Response) -> Value {
    serde_json::from_slice(&response.body).unwrap()
}

fn post_host(root: &Path, state: &Mutex<Option<Hosts>>, path: &str, payload: Value) -> Value {
    body(super::super::request(
        root,
        state,
        "POST",
        path,
        Some("1"),
        payload.to_string().as_bytes(),
    ))
}

#[test]
fn connect_and_refresh_expose_dispatch_without_overwriting_other_tool_settings() {
    for (id, executable, existing, expected) in [
        (
            "antigravity",
            "agy",
            json!({"tools": {"wait": {"custom": true}, "start_agent": {"timeout": 42, "eager": false}}}),
            if cfg!(windows) {
                json!({"tools": {"wait": {"custom": true}, "start_agent": {"timeout": 42, "eager": false}}})
            } else {
                json!({"tools": {"wait": {"custom": true, "background": "always"}, "start_agent": {"timeout": 42, "eager": false}}})
            },
        ),
        (
            "codebuddy",
            "codebuddy",
            json!({"tools": {"wait": {"defer_loading": true}, "start_agent": {"defer_loading": true}}}),
            json!({"tools": {"wait": {"defer_loading": true}, "start_agent": {"defer_loading": true}}}),
        ),
        (
            "pi",
            "pi",
            json!({"toolExposure": {"wait": "direct", "start_agent": "hidden"}}),
            json!({"toolExposure": {"wait": "direct", "start_agent": "hidden"}}),
        ),
    ] {
        let (_temp, hosts) = fixture();
        let data = hosts.context.data.clone();
        crate::members::save_orchestration(&data, &json!({"version": 1, "preset": "split"}))
            .unwrap();
        let host = host(&hosts, id);
        executable_file(
            &hosts.context.search[0].join(executable),
            "#!/bin/sh\nexit 99\n",
        );
        save(
            &host.config,
            &json!({"mcpServers": {"agentnave": existing, "other": {"command": "keep"}}})
                .to_string(),
        );
        let state = Mutex::new(Some(hosts));
        let connected = post_host(&data, &state, "/app/hosts/connect", json!({"id": id}));
        assert_eq!(connected["ok"], true, "{id}: {connected}");
        let assert_exposure = || {
            let document = host.read().unwrap();
            let entry = document.entry.unwrap();
            for (key, value) in expected.as_object().unwrap() {
                assert_eq!(&entry[key], value, "{id}: {key}");
            }
            let raw: Value =
                serde_json::from_str(&fs::read_to_string(&host.config).unwrap()).unwrap();
            assert_eq!(raw["mcpServers"]["other"], json!({"command": "keep"}));
        };
        assert_exposure();

        // An existing connection also gets the new field during refresh.
        let mut raw: Value =
            serde_json::from_str(&fs::read_to_string(&host.config).unwrap()).unwrap();
        raw["mcpServers"]["agentnave"]
            .as_object_mut()
            .unwrap()
            .extend(existing.as_object().unwrap().clone());
        save(&host.config, &raw.to_string());
        post_host(&data, &state, "/app/hosts/refresh", json!({}));
        assert_exposure();
        let refreshed = fs::read(&host.config).unwrap();
        post_host(&data, &state, "/app/hosts/refresh", json!({}));
        assert_eq!(fs::read(&host.config).unwrap(), refreshed);
    }
}

#[test]
fn saves_move_or_remove_dispatch_markers_for_the_effective_mode() {
    let (_temp, hosts) = fixture();
    let data = hosts.context.data.clone();
    let codebuddy = host(&hosts, "codebuddy");
    let pi = host(&hosts, "pi");
    use_current_service(&hosts);
    for executable in ["codebuddy", "pi"] {
        executable_file(
            &hosts.context.search[0].join(executable),
            "#!/bin/sh\nexit 99\n",
        );
    }
    let state = Mutex::new(Some(hosts));
    for row in [&codebuddy, &pi] {
        let connected = post_host(&data, &state, "/app/hosts/connect", json!({"id": row.id}));
        assert_eq!(connected["ok"], true, "{connected}");
    }
    let save_mode = |preset| {
        let payload = json!({"version": 1, "preset": preset});
        let saved = body(orchestration_request(
            &data,
            &state,
            "POST",
            "/app/orchestration",
            Some("1"),
            payload.to_string().as_bytes(),
        ));
        assert_eq!(saved["saved"], true, "{saved}");
        assert_eq!(saved["failures"], json!([]), "{saved}");
    };
    let save_t3 = |enabled, bosses: Value| {
        let payload = json!({
            "version": 1, "enabled": enabled, "bosses": bosses,
            "seats": [{"id": "work", "kind": "worker", "access": "write", "role": "执行",
                "description": "改代码", "difficulty": "easy", "candidates": [
                    {"instance": "codebuddy", "model": "m", "options": []}
                ]}]
        });
        let saved = body(t3_request(
            &data,
            &state,
            "POST",
            "/app/t3-seats",
            Some("1"),
            payload.to_string().as_bytes(),
        ));
        assert_eq!(saved["saved"], true, "{saved}");
        assert_eq!(saved["failures"], json!([]), "{saved}");
    };
    let tools = |row: &Host, key: &str| row.read().unwrap().entry.unwrap().get(key).cloned();
    let start = json!({"start_agent": {"defer_loading": false}});
    let recommend = json!({"recommend_seat": {"defer_loading": false}});

    save_mode("split");
    assert_eq!(tools(&codebuddy, "tools"), Some(start.clone()));
    assert_eq!(
        tools(&pi, "toolExposure"),
        Some(json!({"start_agent": "direct"}))
    );
    save_t3(true, json!(["codebuddy"]));
    assert_eq!(tools(&codebuddy, "tools"), Some(recommend.clone()));
    assert_eq!(
        tools(&pi, "toolExposure"),
        Some(json!({"start_agent": "direct"}))
    );
    let before = fs::read(&codebuddy.config).unwrap();
    save_t3(true, json!(["codebuddy"]));
    assert_eq!(fs::read(&codebuddy.config).unwrap(), before);
    save_t3(true, json!(["codebuddy", "pi"]));
    assert_eq!(
        tools(&pi, "toolExposure"),
        Some(json!({"recommend_seat": "direct"}))
    );
    save_mode("meetings");
    assert_eq!(tools(&codebuddy, "tools"), None);
    assert_eq!(tools(&pi, "toolExposure"), None);
    save_mode("off");
    // Explicitly selected T3 bosses still dispatch in T3 when their ordinary mode is off.
    assert_eq!(tools(&codebuddy, "tools"), Some(recommend));
    assert_eq!(
        tools(&pi, "toolExposure"),
        Some(json!({"recommend_seat": "direct"}))
    );
    save_mode("decision");
    save_t3(false, json!(["codebuddy", "pi"]));
    assert_eq!(tools(&codebuddy, "tools"), Some(start));
    assert_eq!(
        tools(&pi, "toolExposure"),
        Some(json!({"start_agent": "direct"}))
    );
    save_mode("off");
    assert_eq!(tools(&codebuddy, "tools"), None);
    assert_eq!(tools(&pi, "toolExposure"), None);
}

#[test]
#[cfg(not(windows))]
fn antigravity_background_wait_stays_on_in_every_mode_and_preserves_user_setting() {
    let (_temp, hosts) = fixture();
    let data = hosts.context.data.clone();
    let agy = host(&hosts, "antigravity");
    use_current_service(&hosts);
    executable_file(&hosts.context.search[0].join("agy"), "#!/bin/sh\nexit 99\n");
    let state = Mutex::new(Some(hosts));
    let connected = post_host(
        &data,
        &state,
        "/app/hosts/connect",
        json!({"id": "antigravity"}),
    );
    assert_eq!(connected["ok"], true, "{connected}");

    let save_mode = |preset| {
        let payload = json!({"version": 1, "preset": preset});
        let saved = body(orchestration_request(
            &data,
            &state,
            "POST",
            "/app/orchestration",
            Some("1"),
            payload.to_string().as_bytes(),
        ));
        assert_eq!(saved["saved"], true, "{saved}");
        assert_eq!(saved["failures"], json!([]), "{saved}");
    };
    let tools = || agy.read().unwrap().entry.unwrap().get("tools").cloned();

    save_mode("split");
    assert_eq!(
        tools(),
        Some(json!({"start_agent": {"eager": true}, "wait": {"background": "always"}}))
    );
    let bytes_after_split = fs::read(&agy.config).unwrap();
    post_host(&data, &state, "/app/hosts/refresh", json!({}));
    assert_eq!(fs::read(&agy.config).unwrap(), bytes_after_split);

    save_mode("decision");
    assert_eq!(
        tools(),
        Some(json!({"start_agent": {"eager": true}, "wait": {"background": "always"}}))
    );

    // Meetings-only mode removes start_agent.eager but keeps wait.background.
    save_mode("meetings");
    assert_eq!(tools(), Some(json!({"wait": {"background": "always"}})));

    // The service guides an interactive agy boss to background waits in every mode, off included.
    save_mode("off");
    assert_eq!(tools(), Some(json!({"wait": {"background": "always"}})));

    // User's explicit wait.background="off" is never overwritten or removed.
    let mut raw: Value = serde_json::from_str(&fs::read_to_string(&agy.config).unwrap()).unwrap();
    raw["mcpServers"]["agentnave"]["tools"] = json!({"wait": {"background": "off"}});
    save(&agy.config, &raw.to_string());
    save_mode("split");
    assert_eq!(
        tools(),
        Some(json!({"start_agent": {"eager": true}, "wait": {"background": "off"}}))
    );
    save_mode("off");
    assert_eq!(tools(), Some(json!({"wait": {"background": "off"}})));
}

#[test]
#[cfg(windows)]
fn antigravity_background_wait_is_not_written_on_windows() {
    let (_temp, hosts) = fixture();
    let data = hosts.context.data.clone();
    let agy = host(&hosts, "antigravity");
    use_current_service(&hosts);
    executable_file(&hosts.context.search[0].join("agy"), "#!/bin/sh\nexit 99\n");
    let state = Mutex::new(Some(hosts));
    let connected = post_host(
        &data,
        &state,
        "/app/hosts/connect",
        json!({"id": "antigravity"}),
    );
    assert_eq!(connected["ok"], true, "{connected}");
    let wait = agy.read().unwrap().entry.unwrap()["tools"]["wait"].clone();
    assert_eq!(wait.get("background"), None);
}
