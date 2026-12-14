use super::*;

#[test]
fn refresh_raises_existing_tool_timeouts_and_keeps_other_configurations() {
    for (id, key, minimum) in [
        ("codex", "tool_timeout_sec", 360),
        ("claude", "timeout", 1_620_000),
        (
            "antigravity",
            "timeoutSeconds",
            if cfg!(windows) { 360 } else { 1620 },
        ),
        ("pi", "timeout", 360),
        ("hermes", "timeout", 360),
        ("deepseek", "toolCallTimeoutMs", 360_000),
        ("zcode", "timeoutMs", 360_000),
    ] {
        let (_temp, mut hosts) = fixture();
        let h = host(&hosts, id);
        executable_file(
            &hosts.context.search[0].join(h.binary),
            "#!/bin/sh\nexit 99\n",
        );
        save(&h.config, &seed(&h));
        let before = h.read().unwrap();
        let mut entry = json!({"command":"agentnave-mcp", "env":{"KEEP":"yes"}, "opaque":true});
        entry[key] = json!(60);
        save(&h.config, &before.render(Some(&entry)).unwrap());
        hosts.refresh();
        let updated = h.read().unwrap();
        let entry = updated.entry.as_ref().unwrap();
        assert_eq!(entry[key], minimum, "{id}: {entry}");
        assert_eq!(entry["env"]["KEEP"], "yes");
        assert_eq!(entry["opaque"], true);
        assert_eq!(updated.rest, before.rest, "{id}");
        let bytes = fs::read(&h.config).unwrap();
        hosts.refresh();
        assert_eq!(fs::read(&h.config).unwrap(), bytes, "{id}");
        // Reconnecting must not shorten a value increased by the user.
        let mut longer = entry.clone();
        longer[key] = json!(minimum * 2);
        save(&h.config, &updated.render(Some(&longer)).unwrap());
        let result = hosts.action("connect", &json!({"id":id})).unwrap();
        assert_eq!(result["ok"], true, "{id}: {result}");
        assert_eq!(h.read().unwrap().entry.unwrap()[key], minimum * 2, "{id}");
    }
}

#[test]
fn native_long_defaults_unlimited_and_grok_tool_overrides_are_preserved() {
    let (_temp, hosts) = fixture();
    for id in ["grok", "codebuddy", "workbuddy"] {
        let mut entry = json!({"command":"agentnave-mcp","env":{"KEEP":"yes"}});
        let before = entry.clone();
        super::super::timeouts::ensure(&mut entry, &host(&hosts, id)).unwrap();
        assert_eq!(entry, before, "{id}");
    }
    let mut unlimited = json!({"timeoutSeconds":-1});
    super::super::timeouts::ensure(&mut unlimited, &host(&hosts, "antigravity")).unwrap();
    assert_eq!(unlimited["timeoutSeconds"], -1);
    let mut claude_unlimited = json!({"timeout":-1});
    super::super::timeouts::ensure(&mut claude_unlimited, &host(&hosts, "claude")).unwrap();
    assert_eq!(claude_unlimited["timeout"], -1);
    let mut claude_new = json!({});
    super::super::timeouts::ensure(&mut claude_new, &host(&hosts, "claude")).unwrap();
    assert_eq!(claude_new["timeout"], 1_620_000);
    let mut grok =
        json!({"tool_timeout_sec":1800,"tool_timeouts":{"wait":60,"start_agent":900,"other":30}});
    super::super::timeouts::ensure(&mut grok, &host(&hosts, "grok")).unwrap();
    assert_eq!(
        grok,
        json!({"tool_timeout_sec":1800,"tool_timeouts":{"wait":360,"start_agent":900,"other":30}})
    );
}

#[test]
fn invalid_timeout_is_reported_without_rewriting_the_file() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "pi");
    executable_file(
        &hosts.context.search[0].join(h.binary),
        "#!/bin/sh\nexit 99\n",
    );
    let text = r#"{"mcpServers":{"agentnave":{"command":"agentnave-mcp","timeout":"custom"}}}"#;
    save(&h.config, text);
    hosts.refresh();
    assert_eq!(fs::read_to_string(&h.config).unwrap(), text);
    let result = hosts.action("connect", &json!({"id":"pi"})).unwrap();
    assert_eq!(result["ok"], false);
    assert!(
        result["message"]
            .as_str()
            .unwrap()
            .contains("timeout 必须为数字")
    );
    assert_eq!(fs::read_to_string(&h.config).unwrap(), text);
}

#[test]
fn antigravity_timeout_upgrades_legacy_default_and_respects_user_choices() {
    let (_temp, hosts) = fixture();
    let agy = host(&hosts, "antigravity");
    let expected_default = if cfg!(windows) { 360 } else { 1620 };

    // Missing and legacy managed default (360) are paired with the long-wait timeout on non-Windows.
    let mut missing = json!({"command": "agentnave-mcp"});
    super::super::timeouts::ensure(&mut missing, &agy).unwrap();
    assert_eq!(missing["timeoutSeconds"], expected_default);

    let mut legacy = json!({"command": "agentnave-mcp", "timeoutSeconds": 360});
    super::super::timeouts::ensure(&mut legacy, &agy).unwrap();
    assert_eq!(legacy["timeoutSeconds"], expected_default);

    // Explicit user short timeout (> 360), longer value, and -1 are preserved.
    let mut user_short = json!({"command": "agentnave-mcp", "timeoutSeconds": 600});
    super::super::timeouts::ensure(&mut user_short, &agy).unwrap();
    assert_eq!(user_short["timeoutSeconds"], 600);

    let mut user_long = json!({"command": "agentnave-mcp", "timeoutSeconds": 3600});
    super::super::timeouts::ensure(&mut user_long, &agy).unwrap();
    assert_eq!(user_long["timeoutSeconds"], 3600);

    let mut unlimited = json!({"command": "agentnave-mcp", "timeoutSeconds": -1});
    super::super::timeouts::ensure(&mut unlimited, &agy).unwrap();
    assert_eq!(unlimited["timeoutSeconds"], -1);

    // Explicit user opt-out of background wait keeps the conservative 360s floor without shortening.
    let mut bg_off_legacy = json!({
        "command": "agentnave-mcp",
        "timeoutSeconds": 360,
        "tools": {"wait": {"background": "off"}}
    });
    super::super::timeouts::ensure(&mut bg_off_legacy, &agy).unwrap();
    assert_eq!(bg_off_legacy["timeoutSeconds"], 360);

    let mut bg_off_missing = json!({
        "command": "agentnave-mcp",
        "tools": {"wait": {"background": "off"}}
    });
    super::super::timeouts::ensure(&mut bg_off_missing, &agy).unwrap();
    assert_eq!(bg_off_missing["timeoutSeconds"], 360);

    let mut bg_off_long = json!({
        "command": "agentnave-mcp",
        "timeoutSeconds": 2000,
        "tools": {"wait": {"background": "off"}}
    });
    super::super::timeouts::ensure(&mut bg_off_long, &agy).unwrap();
    assert_eq!(bg_off_long["timeoutSeconds"], 2000);
}
