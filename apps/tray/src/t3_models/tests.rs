use super::*;

fn write_json(path: &Path, value: &Value) {
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, value.to_string()).unwrap();
}

#[test]
fn missing_or_empty_home_reports_not_detected_without_panicking() {
    let dir = tempfile::tempdir().unwrap();
    assert_eq!(
        read_from(&dir.path().join("absent")),
        json!({"detected": false, "instances": []})
    );
    assert_eq!(
        read_from(dir.path()),
        json!({"detected": false, "instances": []})
    );
}

#[test]
fn whitelist_strips_private_auth_fields_and_filters_instances_models_and_options() {
    let dir = tempfile::tempdir().unwrap();
    let t3 = dir.path();
    let caches = t3.join("caches");

    // Non-instance file (missing models / instanceId / driver) is skipped.
    write_json(
        &caches.join("acp-auth-deadbeef.json"),
        &json!({"authenticated": true, "binding": "x", "email": "leak-auth@example.com"}),
    );
    // Disabled instance is skipped.
    write_json(
        &caches.join("cursor.json"),
        &json!({
            "instanceId": "cursor",
            "driver": "cursor",
            "displayName": "Cursor",
            "enabled": false,
            "status": "disabled",
            "checkedAt": "2026-11-24T10:00:00Z",
            "models": [{"slug": "m", "name": "M"}]
        }),
    );
    // Broken JSON & oversized file are skipped safely.
    fs::write(caches.join("corrupt.json"), "{broken").unwrap();
    fs::write(
        caches.join("oversized.json"),
        vec![b' '; (MAX_FILE_BYTES + 16) as usize],
    )
    .unwrap();

    // Active Claude instance with private auth fields, reasoning effort, and non-reasoning options.
    write_json(
        &caches.join("claudeAgent.json"),
        &json!({
            "instanceId": "claudeAgent",
            "driver": "claudeAgent",
            "displayName": "Claude Code",
            "enabled": true,
            "installed": true,
            "status": "ready",
            "auth": {
                "status": "authenticated",
                "email": "private-user@example.com",
                "workspaceId": "ws-secret-42",
                "accessToken": "tok-never-leak"
            },
            "checkedAt": "2026-11-24T10:00:00Z",
            "models": [
                {
                    "slug": "claude-opus-4-6",
                    "name": "Claude Opus 4.6",
                    "isDefault": true,
                    "isLegacy": false,
                    "capabilities": {
                        "optionDescriptors": [
                            {
                                "id": "effort",
                                "label": "Reasoning",
                                "type": "select",
                                "options": [
                                    {"id": "low", "label": "Low"},
                                    {"id": "high", "label": "High"}
                                ]
                            },
                            {"id": "fastMode", "label": "Fast Mode", "type": "boolean"},
                            {"id": "thinking", "label": "Thinking", "type": "boolean"},
                            {"id": "mode", "label": "Permission", "type": "select", "role": "reasoning", "options": [{"id": "bypass", "label": "Bypass"}]}
                        ]
                    }
                },
                {
                    "slug": "claude-old",
                    "name": "Claude Old",
                    "isLegacy": true,
                    "capabilities": {
                        "optionDescriptors": [
                            {"id": "thinking", "label": "Thinking", "type": "boolean"}
                        ]
                    }
                }
            ]
        }),
    );

    // Antigravity instance using role == "reasoning" (`thought_level`) + hidden model in settings.
    write_json(
        &caches.join("antigravity.json"),
        &json!({
            "instanceId": "antigravity",
            "driver": "antigravity",
            "displayName": "Antigravity",
            "enabled": true,
            "installed": true,
            "status": "ready",
            "auth": {"status": "authenticated", "email": "agy-secret@example.com"},
            "checkedAt": "2026-11-24T09:30:00Z",
            "models": [
                {
                    "slug": "gemini-4-neon",
                    "name": "Gemini 4 Neon",
                    "isDefault": true,
                    "capabilities": {
                        "optionDescriptors": [
                            {
                                "id": "thought_level",
                                "label": "Thinking Level",
                                "type": "select",
                                "role": "reasoning",
                                "options": [
                                    {"id": "low", "label": "Low"},
                                    {"id": "xhigh", "label": "Extra"}
                                ]
                            }
                        ]
                    }
                },
                {
                    "slug": "gemini-hidden",
                    "name": "Hidden Model"
                }
            ]
        }),
    );

    // Pi instance using select `thinking` without role == "reasoning", plus forbidden `serviceTier`.
    write_json(
        &caches.join("pi.json"),
        &json!({
            "instanceId": "pi",
            "driver": "pi",
            "displayName": "Pi",
            "enabled": true,
            "installed": true,
            "status": "ready",
            "checkedAt": "2026-11-24T09:45:00Z",
            "models": [
                {
                    "slug": "google-ai-ultra/gemini-4-hydrogen",
                    "name": "Gemini 4 Hydrogen",
                    "capabilities": {
                        "optionDescriptors": [
                            {
                                "id": "thinking",
                                "label": "Thinking",
                                "type": "select",
                                "options": [
                                    {"id": "low", "label": "Low"},
                                    {"id": "xhigh", "label": "Extra High"}
                                ]
                            },
                            {
                                "id": "serviceTier",
                                "label": "Speed",
                                "type": "select",
                                "options": [{"id": "fast", "label": "Fast"}]
                            }
                        ]
                    }
                }
            ]
        }),
    );

    // Unauthenticated instance -> available: false.
    write_json(
        &caches.join("grok.json"),
        &json!({
            "instanceId": "grok",
            "driver": "grok",
            "displayName": "Grok",
            "enabled": true,
            "installed": true,
            "status": "ready",
            "auth": {"status": "unauthenticated", "email": "unauth-secret@example.com"},
            "checkedAt": "2026-11-24T09:00:00Z",
            "models": [{"slug": "grok-4", "name": "Grok 4"}]
        }),
    );

    // Stale instance (> 24h older than newest checkedAt).
    write_json(
        &caches.join("codex_old.json"),
        &json!({
            "instanceId": "codex_old",
            "driver": "codex",
            "displayName": "Old Codex",
            "enabled": true,
            "installed": true,
            "status": "ready",
            "auth": {"status": "authenticated"},
            "checkedAt": "2026-11-23T09:59:59Z",
            "models": [{"slug": "gpt-old", "name": "GPT Old"}]
        }),
    );

    // Settings with hiddenModels.
    write_json(
        &t3.join("userdata/settings.json"),
        &json!({
            "providerModelPreferences": {
                "antigravity": {"hiddenModels": ["gemini-hidden"], "modelOrder": ["gemini-4-neon"]}
            },
            "unrelatedSecret": "must-not-appear"
        }),
    );

    let out = read_from(t3);
    let serialized = out.to_string();
    // Privacy invariant: no email, workspaceId, token, or unrelated settings leak into output.
    for secret in [
        "private-user@example.com",
        "agy-secret@example.com",
        "unauth-secret@example.com",
        "leak-auth@example.com",
        "ws-secret-42",
        "tok-never-leak",
        "must-not-appear",
        "workspaceId",
        "email",
    ] {
        assert!(
            !serialized.contains(secret),
            "leaked {secret}: {serialized}"
        );
    }

    assert_eq!(out["detected"], true);
    let list = out["instances"].as_array().unwrap();
    assert_eq!(list.len(), 5);
    let find = |id: &str| list.iter().find(|item| item["instance"] == id).unwrap();

    let claude = find("claudeAgent");
    assert_eq!(claude["available"], true);
    assert_eq!(claude["stale"], false);
    assert_eq!(claude["name"], "Claude Code");
    let opus = &claude["models"][0];
    assert_eq!(opus["slug"], "claude-opus-4-6");
    assert_eq!(opus["default"], true);
    assert_eq!(opus["legacy"], false);
    assert_eq!(opus["hidden"], false);
    assert_eq!(
        opus["reasoning"],
        json!({
            "id": "effort",
            "label": "Reasoning",
            "options": [
                {"value": "low", "label": "Low"},
                {"value": "high", "label": "High"}
            ]
        })
    );
    assert_eq!(claude["models"][1]["legacy"], true);
    assert!(claude["models"][1]["reasoning"].is_null());

    let agy = find("antigravity");
    assert_eq!(agy["available"], true);
    assert_eq!(agy["stale"], false);
    assert_eq!(agy["models"][0]["reasoning"]["id"], "thought_level");
    assert_eq!(agy["models"][1]["hidden"], true);

    let pi = find("pi");
    assert_eq!(pi["available"], true);
    assert_eq!(pi["stale"], false);
    assert_eq!(
        pi["models"][0]["reasoning"],
        json!({
            "id": "thinking",
            "label": "Thinking",
            "options": [
                {"value": "low", "label": "Low"},
                {"value": "xhigh", "label": "Extra High"}
            ]
        })
    );

    assert_eq!(find("grok")["available"], false);
    assert_eq!(find("grok")["stale"], false);

    assert_eq!(find("codex_old")["available"], true);
    assert_eq!(find("codex_old")["stale"], true);
    // Only a Codex instance names the other spelling of a model.
    assert!(claude["models"][0].get("aliases").is_none());
}

#[test]
fn a_codex_instance_names_the_other_spelling_of_each_model() {
    let dir = tempfile::tempdir().unwrap();
    write_json(
        &dir.path().join("caches").join("codex.json"),
        &json!({
            "instanceId": "codex",
            "driver": "codex",
            "models": [
                {"slug": "codex/gpt-6.2-sol"},
                {"slug": "gpt-6.1-terra"},
                {"slug": "trae-cn/deepseek-v4"}
            ]
        }),
    );
    let out = read_from(dir.path());
    let models = &out["instances"][0]["models"];
    assert_eq!(models[0]["aliases"], json!(["gpt-6.2-sol"]));
    assert_eq!(models[1]["aliases"], json!(["codex/gpt-6.1-terra"]));
    assert!(models[2].get("aliases").is_none());
}

#[test]
fn settings_and_runtime_detect_disabled_removed_and_missed_startup_instances() {
    let dir = tempfile::tempdir().unwrap();
    let t3 = dir.path();
    let caches = t3.join("caches");

    // Fresh live ACP Grok present in settings.json.
    write_json(
        &caches.join("acpRegistry_grok.json"),
        &json!({
            "instanceId": "acpRegistry_grok",
            "driver": "acpRegistry",
            "displayName": "Grok",
            "enabled": true,
            "installed": true,
            "status": "ready",
            "checkedAt": "2026-12-05T14:20:00Z",
            "models": [{"slug": "grok-4.7", "name": "Grok 4.7"}]
        }),
    );
    // Removed custom ACP instance with a fresh cache -> immediately stale via providerInstances.
    write_json(
        &caches.join("acpRegistry_removed.json"),
        &json!({
            "instanceId": "acpRegistry_removed",
            "driver": "acpRegistry",
            "displayName": "Removed ACP",
            "enabled": true,
            "installed": true,
            "status": "ready",
            "checkedAt": "2026-12-05T14:19:00Z",
            "models": [{"slug": "m", "name": "M"}]
        }),
    );
    // Built-in singleton absent from settings.json but freshly refreshed -> stays non-stale.
    write_json(
        &caches.join("codex.json"),
        &json!({
            "instanceId": "codex",
            "driver": "codex",
            "displayName": "Codex",
            "enabled": true,
            "installed": true,
            "status": "ready",
            "checkedAt": "2026-12-05T14:18:00Z",
            "models": [{"slug": "gpt-6.2-sol", "name": "GPT 6.2 Sol"}]
        }),
    );
    // Built-in singleton disabled in settings.json while cache still says enabled -> omitted.
    write_json(
        &caches.join("cursor.json"),
        &json!({
            "instanceId": "cursor",
            "driver": "cursor",
            "displayName": "Cursor",
            "enabled": true,
            "installed": true,
            "status": "ready",
            "checkedAt": "2026-12-05T14:18:00Z",
            "models": [{"slug": "c", "name": "C"}]
        }),
    );
    // Retired built-in Grok: < 24h old, but checkedAt precedes server-runtime startedAt -> stale.
    write_json(
        &caches.join("grok.json"),
        &json!({
            "instanceId": "grok",
            "driver": "grok",
            "displayName": "Grok",
            "enabled": true,
            "installed": true,
            "status": "ready",
            "checkedAt": "2026-12-04T14:31:32Z",
            "models": [{"slug": "grok-4.7", "name": "Grok 4.7"}]
        }),
    );
    write_json(
        &t3.join("userdata/settings.json"),
        &json!({
            "providerInstances": {
                "acpRegistry_grok": {
                    "driver": "acpRegistry",
                    "enabled": true,
                    "environment": [{"name": "API_KEY", "value": "secret-env-val"}]
                },
                "cursor": {"driver": "cursor", "enabled": false}
            }
        }),
    );
    write_json(
        &t3.join("userdata/server-runtime.json"),
        &json!({
            "startedAt": "2026-12-04T15:29:21Z",
            "ownerId": "runtime-secret-owner"
        }),
    );

    let out = read_from(t3);
    let serialized = out.to_string();
    assert!(!serialized.contains("secret-env-val"));
    assert!(!serialized.contains("runtime-secret-owner"));

    let list = out["instances"].as_array().unwrap();
    let find = |id: &str| list.iter().find(|item| item["instance"] == id);
    assert!(find("cursor").is_none());
    assert_eq!(find("acpRegistry_grok").unwrap()["stale"], false);
    assert_eq!(find("codex").unwrap()["stale"], false);
    assert_eq!(find("acpRegistry_removed").unwrap()["stale"], true);
    assert_eq!(find("grok").unwrap()["stale"], true);

    // During startup grace (< 5 min after startedAt), missed_startup does not mark grok stale yet.
    write_json(
        &t3.join("userdata/server-runtime.json"),
        &json!({"startedAt": "2026-12-05T14:17:00Z"}),
    );
    let during_grace = read_from(t3);
    let grace_list = during_grace["instances"].as_array().unwrap();
    let grok_grace = grace_list
        .iter()
        .find(|item| item["instance"] == "grok")
        .unwrap();
    assert_eq!(grok_grace["stale"], false);

    // A T3 server running for days checked grok once after it started and stopped polling it:
    // more than 24h behind the newest check, yet still current.
    write_json(
        &t3.join("userdata/server-runtime.json"),
        &json!({"startedAt": "2026-12-03T09:00:00Z"}),
    );
    write_json(
        &caches.join("grok.json"),
        &json!({
            "instanceId": "grok",
            "driver": "grok",
            "displayName": "Grok",
            "enabled": true,
            "installed": true,
            "status": "ready",
            "checkedAt": "2026-12-03T10:00:00Z",
            "models": [{"slug": "grok-4.7", "name": "Grok 4.7"}]
        }),
    );
    let long_running = read_from(t3);
    let grok_long = long_running["instances"]
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["instance"] == "grok")
        .unwrap();
    assert_eq!(grok_long["stale"], false);
}

#[test]
fn resolve_home_prefers_non_empty_env_and_falls_back_to_user_home() {
    let dir = tempfile::tempdir().unwrap();
    let custom = dir.path().join("custom-t3");
    let env = BTreeMap::from([("T3CODE_HOME".into(), custom.display().to_string())]);
    assert_eq!(resolve_home(Some(&env), Some(dir.path())), Some(custom));
    let blank = BTreeMap::from([("T3CODE_HOME".into(), "   ".into())]);
    assert_eq!(
        resolve_home(Some(&blank), Some(dir.path())),
        Some(dir.path().join(".t3"))
    );
}
