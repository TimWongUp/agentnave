use super::*;

#[test]
fn reads_the_version_from_each_clis_own_format() {
    assert_eq!(
        version_of("codex-cli 0.161.0\n").as_deref(),
        Some("0.161.0")
    );
    assert_eq!(
        version_of("2.1.308 (Claude Code)").as_deref(),
        Some("2.1.308")
    );
    assert_eq!(
        version_of("grok 1.0.46 (2765805b9442)").as_deref(),
        Some("1.0.46")
    );
    assert_eq!(version_of("v1.4.7").as_deref(), Some("1.4.7"));
    assert_eq!(version_of("usage: tool [options]"), None);
    assert_eq!(
        version_of("\nmytool 3.2.0\nNode v22.14.0").as_deref(),
        Some("3.2.0")
    );
}

fn ids(models: &[Value]) -> Vec<&str> {
    models.iter().map(|m| m["id"].as_str().unwrap()).collect()
}

#[test]
fn codex_cache_lists_visible_models_by_priority_with_their_efforts() {
    let cache = json!({"models": [
        {"slug": "gpt-6-luna", "display_name": "GPT-6-Luna", "visibility": "list", "priority": 4,
         "default_reasoning_level": "medium", "service_tiers": [{"id": "priority", "name": "Fast"}],
         "supported_reasoning_levels": [{"effort": "medium"}, {"effort": "max"}]},
        {"slug": "hidden", "visibility": "hide", "priority": 1,
         "supported_reasoning_levels": [{"effort": "secret"}]},
        {"id": "legacy", "priority": 2, "service_tiers": [{"id": "ultrafast"}],
         "supported_reasoning_levels": ["low", "ultra"]},
        {"slug": "gpt-6.1-sol", "display_name": "GPT-6.1-Sol", "visibility": "list", "priority": 1}
    ]});
    let (models, efforts) = parse_codex_cache(&cache.to_string()).unwrap();
    assert_eq!(ids(&models), ["gpt-6.1-sol", "legacy", "gpt-6-luna"]);
    let mut sol = model("gpt-6.1-sol", "GPT-6.1-Sol", false);
    sol["aliases"] = json!(["codex/gpt-6.1-sol"]);
    assert_eq!(models[0], sol);
    assert_eq!(models[1]["efforts"], json!(["low", "ultra"]));
    assert_eq!(models[2]["efforts"], json!(["medium", "max"]));
    assert_eq!(models[2]["effort"], "medium");
    assert!(models[2]["fast"] == true && models[1]["fast"].is_null());
    assert_eq!(efforts, ["low", "medium", "max", "ultra"]);
    assert!(parse_codex_cache("{").is_err());
    assert!(parse_codex_cache("{}").is_err());
}

#[test]
fn codex_reads_the_catalog_its_config_names_before_its_own_cache() {
    let home = tempfile::tempdir().unwrap();
    std::fs::write(
        home.path().join("config.toml"),
        "model = \"codex/gpt-6.1-terra\"\nmodel_catalog_json = \"magpie-desktop-models.json\"\n",
    )
    .unwrap();
    // A gateway rewrites its catalog as providers come and go; Codex's cache lags behind it.
    std::fs::write(
        home.path().join("magpie-desktop-models.json"),
        json!({"models": [
            {"slug": "gpt-6.1-terra", "visibility": "list", "priority": 3},
            {"slug": "deepseek/deepseek-flash", "visibility": "list", "priority": 9}
        ]})
        .to_string(),
    )
    .unwrap();
    std::fs::write(
        home.path().join("models_cache.json"),
        json!({"models": [
            {"slug": "opencode-go/glm-5.3-flash", "visibility": "list", "priority": 1}
        ]})
        .to_string(),
    )
    .unwrap();
    let (models, _) = codex_models_in(home.path()).unwrap();
    assert_eq!(ids(&models), ["gpt-6.1-terra", "deepseek/deepseek-flash"]);
    // The other name of one Codex model rides along; another route has none.
    assert_eq!(models[0]["aliases"], json!(["codex/gpt-6.1-terra"]));
    assert!(models[1].get("aliases").is_none());

    // Without a named catalog, or when the named file is gone, the cache answers.
    std::fs::write(
        home.path().join("config.toml"),
        "model = \"gpt-6.1-terra\"\n",
    )
    .unwrap();
    let (models, _) = codex_models_in(home.path()).unwrap();
    assert_eq!(ids(&models), ["opencode-go/glm-5.3-flash"]);
    std::fs::write(
        home.path().join("config.toml"),
        "model_catalog_json = \"gone.json\"\n",
    )
    .unwrap();
    let (models, _) = codex_models_in(home.path()).unwrap();
    assert_eq!(ids(&models), ["opencode-go/glm-5.3-flash"]);
}

#[test]
fn each_model_runs_at_the_clis_setting_where_offered_else_its_own_level() {
    let levels = ["low".to_owned(), "high".to_owned()];
    let mut models = vec![
        json!({"id": "a", "efforts": ["low", "medium"], "effort": "low"}),
        json!({"id": "b", "effort": "high"}),
        json!({"id": "c", "efforts": ["max"], "effort": "high"}),
    ];
    model_efforts("codex", &mut models, &levels, |_| Some("medium".to_owned()));
    assert_eq!(models[0]["effort"], "medium");
    assert_eq!(models[1]["effort"], "high");
    assert!(models[2].get("effort").is_none());
    let mut pi = vec![
        json!({"id": "p/m", "efforts": ["off", "medium", "high"]}),
        json!({"id": "p/x", "efforts": ["off", "low", "high"]}),
        json!({"id": "p/y", "efforts": ["off", "low"]}),
    ];
    model_efforts("pi", &mut pi, &[], |id| {
        (id != "p/m").then(|| "medium".to_owned())
    });
    assert_eq!(pi[0]["effort"], "medium");
    assert_eq!(pi[1]["effort"], "high");
    assert_eq!(pi[2]["effort"], "low");
}

#[test]
fn dsh_dump_names_the_composed_default_model() {
    let dump = "# == base\n- id: agent-default-model\n  config:\n    provider: deepseek-official\n\
            \x20   model: deepseek-flash\n# == user\n- id: agent-default-model\n  config:\n\
            \x20   provider: gateway\n    model: 'gw/v4''s'\n- id: jobs\n  config:\n    model: other\n";
    assert_eq!(dsh_default(dump, "model").as_deref(), Some("gw/v4's"));
    assert_eq!(dsh_default(dump, "reasoningEffort"), None);
    assert_eq!(dsh_default("- id: jobs\n", "model"), None);
    assert_eq!(
        dsh_default(
            "- id: agent-default-model\n  config:\n    model: !!js String('deepseek-flash')\n",
            "model"
        ),
        None
    );
    assert_eq!(dsh_scalar("*default-model"), None);
    assert_eq!(
        dsh_scalar("'!!js literal'").as_deref(),
        Some("!!js literal")
    );
    let providers = "- id: llm-pi-ai\n  config:\n    providers:\n      gw:\n        models:\n\
            \x20         - id: opencode-go/v4.1\n            reasoningEfforts:\n\
            \x20             low: low\n              max: max\n            input:\n\
            \x20             - text\n\
            \x20         - id: \"codex/sol\"\n      gw2:\n        models:\n\
            \x20         - id: codex/sol\n          - id: opencode-go/v4.1\n            reasoningEfforts:\n\
            \x20             high: high\n          - id: grok/4\n    other:\n\
            \x20         - id: skipped\n- id: jobs\n";
    let declared = dsh_provider_models(providers);
    let ids: Vec<&str> = declared.iter().map(|(id, _)| id.as_str()).collect();
    assert_eq!(ids, ["opencode-go/v4.1", "codex/sol", "grok/4"]);
    assert_eq!(declared[0].1, ["low", "max"]);
    assert!(declared[1].1.is_empty());
}

#[test]
fn command_listings_are_parsed_from_their_fixed_formats() {
    let grok = "You are logged in with grok.com.\n\nDefault model: grok-4.7\n\n\
            Available models:\n  * grok-4.7 (default)\n  - grok-4.7-build-fast\n  - grok-4.6\n\nTip\n";
    let models = grok_models(grok);
    assert_eq!(
        ids(&models),
        ["grok-4.7", "grok-4.7-build-fast", "grok-4.6"]
    );
    assert_eq!(models[0]["default"], true);
    assert_eq!(models[1]["default"], false);

    let agy = "Fetching available models...\ngemini-3.8-flash-high\tGemini 3.8 Flash (High)\n\
            claude-opus-4-6-thinking\tClaude Opus 4.6 (Thinking)\n";
    let models = agy_models(agy);
    assert_eq!(
        ids(&models),
        ["gemini-3.8-flash-high", "claude-opus-4-6-thinking"]
    );
    assert_eq!(models[0]["label"], "Gemini 3.8 Flash (High)");

    let pi = "provider     model                 context  max-out  thinking  images\n\
            gateway       codex/gpt-5.6-luna    272K     128K     yes       yes\n\
            opencode-go  glm-5.3               1M       131.1K   yes       no\n";
    assert_eq!(
        ids(&pi_models(pi)),
        ["gateway/codex/gpt-5.6-luna", "opencode-go/glm-5.3"]
    );
    assert!(pi_models("No models available\n").is_empty());

    let codebuddy = "  --model <model>   Model for the current session. Please provide the \
            model ID. Currently supported: (hy4-preview, glm-5.3, kimi-k2.7)\n  --effort <level>\n";
    assert_eq!(
        ids(&codebuddy_models(codebuddy)),
        ["hy4-preview", "glm-5.3", "kimi-k2.7"]
    );
    assert!(codebuddy_models("Usage: codebuddy").is_empty());
    let wrapped = "  --model <model>   Please provide the model ID. Currently\n      \
            supported: (hy4-preview,\n      glm-5.3)\n";
    assert_eq!(ids(&codebuddy_models(wrapped)), ["hy4-preview", "glm-5.3"]);

    // The CLI's own default: what its settings name (by id or label), else what its listing
    // marks; never a guess from the list.
    let listed =
        |ids: &[&str]| -> Vec<Value> { ids.iter().map(|id| model(id, id, false)).collect() };
    let codex = listed(&["opencode-go/glm-5.3-flash", "gpt-6.1-sol", "gpt-6-luna"]);
    assert_eq!(native_model(&codex, None), None);
    assert_eq!(
        native_model(&codex, Some("gpt-6-luna")).as_deref(),
        Some("gpt-6-luna")
    );
    // A gateway namespaces the id it writes into the CLI's config; its catalog lists the bare id.
    assert_eq!(
        native_model(&codex, Some("codex/gpt-6.1-sol")).as_deref(),
        Some("gpt-6.1-sol")
    );
    assert_eq!(native_model(&listed(&CLAUDE_ALIASES), None), None);
    // A setting names the picker's entry, never a second spelling beside it.
    let mut claude = listed(&["opus", "claude-fable-5-1[1m]"]);
    claude[0]["resolved"] = json!("claude-opus-5-5");
    assert_eq!(
        native_model(&claude, Some("claude-opus-5-5")).as_deref(),
        Some("opus")
    );
    assert_eq!(
        native_model(&claude, Some("claude-fable-5-1")).as_deref(),
        Some("claude-fable-5-1[1m]")
    );
    let both = listed(&["sonnet", "sonnet[1m]"]);
    assert_eq!(
        native_model(&both, Some("sonnet[1m]")).as_deref(),
        Some("sonnet[1m]")
    );
    assert_eq!(
        native_model(&grok_models(grok), None).as_deref(),
        Some("grok-4.7")
    );
    assert_eq!(
        native_model(&codebuddy_models(codebuddy), None).as_deref(),
        Some("hy4-preview")
    );
    let cache = json!({"models": {"grok-4.7": {"info": {"reasoning_efforts": [
            {"value": "xhigh", "default": false}, {"value": "high", "default": true}]}}}});
    assert_eq!(
        grok_default_effort(&cache, "grok-4.7").as_deref(),
        Some("high")
    );
    assert_eq!(grok_default_effort(&cache, "grok-4.6"), None);
    assert_eq!(grok_efforts(&cache, "grok-4.7").unwrap(), ["xhigh", "high"]);
    assert_eq!(grok_efforts(&cache, "grok-4.6"), None);

    // Claude's own picker and Pi's levels, as the CLIs answer over stdin.
    let initialize = json!({"type": "control_response", "response": {"response": {"models": [
            {"value": "default", "displayName": "Default", "supportedEffortLevels": ["low"]},
            {"value": "opus", "resolvedModel": "claude-opus-5-5", "displayName": "Opus 5.5",
             "supportedEffortLevels": ["low", "max"], "supportsFastMode": true},
            {"value": "claude-haiku-4-5", "displayName": "Haiku 4.5"}]}}});
    let picker = claude_picker(&initialize);
    assert_eq!(ids(&picker), ["opus", "claude-haiku-4-5"]);
    assert_eq!(picker[0]["efforts"], json!(["low", "max"]));
    assert_eq!(picker[1]["efforts"], json!([]));
    assert_eq!(picker[0]["resolved"], "claude-opus-5-5");
    assert!(picker[1]["resolved"].is_null());
    assert!(picker[0]["fast"] == true && picker[1]["fast"].is_null());
    assert_eq!(
        claude_name("claude-haiku-4-5-20251001").as_deref(),
        Some("claude-haiku-4-5")
    );
    assert_eq!(
        claude_name("anthropic/claude-opus-4.6").as_deref(),
        Some("claude-opus-4-6")
    );
    assert_eq!(claude_name("opus"), None);
    assert_eq!(
        claude_name("claude-opus-5-5[1m]").as_deref(),
        Some("claude-opus-5-5")
    );
    assert!(!claude_reads_top("opus"));
    assert!(claude_reads_top("claude-opus-5") && claude_reads_top("glm-5.3"));
    assert!(!claude_reads_top("claude-opus-5-5") && !claude_reads_top("claude-sonnet-6"));
    assert_eq!(pi_levels(&json!({"reasoning": false})), ["off"]);
    assert_eq!(
        pi_levels(&json!({"reasoning": true})),
        ["off", "minimal", "low", "medium", "high"]
    );
    assert_eq!(
        pi_levels(&json!({"reasoning": true, "thinkingLevelMap":
                {"off": null, "minimal": null, "medium": null, "max": "max"}})),
        ["low", "high", "max"]
    );
    let agy = agy_models(agy);
    assert_eq!(native_model(&agy, None), None);
    let label = agy[1]["label"].as_str().unwrap();
    assert_eq!(
        native_model(&agy, Some(label)),
        agy[1]["id"].as_str().map(str::to_owned)
    );
    assert_eq!(
        native_model(&[], Some("unlisted")).as_deref(),
        Some("unlisted")
    );
}

#[test]
fn test_builds_neither_probe_this_machine_nor_publish_its_defaults() {
    let file = crate::data_files::data_root().join(NATIVE_FILE);
    let written = || std::fs::metadata(&file).and_then(|m| m.modified()).ok();
    let before = written();
    let all = detected(true, || None);
    for provider in PROVIDERS {
        assert_eq!(all[provider]["installed"], false, "{provider}");
    }
    assert_eq!(written(), before);
}

#[test]
fn published_defaults_keep_a_failed_probe_and_drop_what_is_gone() {
    let previous = json!({"version": 1, "clis": {
            "grok": {"model": "grok-4.6", "effort": "high"},
            "pi": {"model": "old/pi", "effort": null}}});
    let all = json!({
            "codex": {"installed": true, "error": null,
                      "native": {"model": "gpt-6.1-sol", "effort": "medium"},
                      "models": [{"id": "gpt-6.1-sol", "effort": "medium"}, {"id": "gpt-x"}]},
            "claude": {"installed": true, "error": null, "native": {"model": null, "effort": null},
                       "models": [{"id": "opus", "label": "Opus 5.6"}, {"id": "fable", "fast": true}]},
            "codebuddy": {"installed": true, "error": null, "native": {"model": null, "effort": null},
                          "models": [{"id": "glm-5.3", "effort": "high"}]},
            "grok": {"installed": true, "error": "超时", "native": {"model": null, "effort": null}},
            "pi": {"installed": false, "error": null, "native": {"model": null, "effort": null}}});
    assert_eq!(
        native_document(&all, &previous),
        json!({"version": 1, "clis": {
                "codex": {"model": "gpt-6.1-sol", "effort": "medium",
                          "efforts": {"gpt-6.1-sol": "medium"},
                          "models": [{"id": "gpt-6.1-sol", "label": null}, {"id": "gpt-x", "label": null}]},
                "claude": {"model": null, "effort": null, "efforts": {}, "fast": ["fable"],
                           "models": [{"id": "opus", "label": "Opus 5.6"}, {"id": "fable", "label": null}]},
                "codebuddy": {"model": null, "effort": null, "efforts": {"glm-5.3": "high"},
                              "models": [{"id": "glm-5.3", "label": null}]},
                "grok": {"model": "grok-4.6", "effort": "high"}}})
    );
    let root = tempfile::tempdir().unwrap();
    publish_native(root.path(), &all);
    let written = std::fs::read_to_string(root.path().join(NATIVE_FILE)).unwrap();
    let modified = std::fs::metadata(root.path().join(NATIVE_FILE))
        .unwrap()
        .modified()
        .unwrap();
    publish_native(root.path(), &all);
    assert_eq!(
        std::fs::read_to_string(root.path().join(NATIVE_FILE)).unwrap(),
        written
    );
    assert_eq!(
        std::fs::metadata(root.path().join(NATIVE_FILE))
            .unwrap()
            .modified()
            .unwrap(),
        modified
    );
    publish_native(&root.path().join("missing"), &all);
    assert!(!root.path().join("missing").exists());
}

#[cfg(unix)]
#[test]
fn listing_commands_get_empty_stdin_a_completed_path_and_a_failure_reason() {
    use std::os::unix::fs::PermissionsExt;
    let directory = tempfile::tempdir().unwrap();
    let script = directory.path().join("cli");
    std::fs::write(
        &script,
        "#!/bin/sh\nif [ \"$1\" = fail ]; then echo boom >&2; exit 3; fi\n\
             read line || echo empty-stdin\necho \"$PATH\"\n",
    )
    .unwrap();
    std::fs::set_permissions(&script, std::fs::Permissions::from_mode(0o755)).unwrap();
    let out = run(&script, &[]).unwrap();
    let mut lines = out.lines();
    assert_eq!(lines.next(), Some("empty-stdin"));
    // The CLI's own directory, then the inherited PATH ahead of the common directories.
    let path: Vec<String> = lines
        .next()
        .unwrap()
        .split(':')
        .map(str::to_owned)
        .collect();
    assert_eq!(path[0], directory.path().display().to_string());
    let inherited = std::env::var("PATH").unwrap_or_default();
    if let Some(first) = inherited
        .split(':')
        .find(|dir| *dir != path[0] && !dir.is_empty())
    {
        assert_eq!(path[1], first);
    }
    assert_eq!(run(&script, &["fail"]).unwrap_err(), "boom");

    // A failed DeepSeek dump still offers the catalog, but never invents a native
    // default or overwrites the last successfully detected model's settings.
    let dsh = directory.path().join("dsh");
    std::fs::write(&dsh, "#!/bin/sh\necho unavailable >&2\nexit 3\n").unwrap();
    std::fs::set_permissions(&dsh, std::fs::Permissions::from_mode(0o755)).unwrap();
    let failed = probe_path("deepseek", &dsh);
    assert_eq!(failed["error"], "unavailable");
    assert!(failed["native"]["model"].is_null());
    assert_eq!(ids(failed["models"].as_array().unwrap()), DEEPSEEK_CATALOG);
    let previous = json!({"clis": {"deepseek": {"model": "gateway/pro"}}});
    let all = json!({"deepseek": failed});
    assert_eq!(
        native_document(&all, &previous)["clis"]["deepseek"]["model"],
        "gateway/pro"
    );

    std::fs::write(&dsh, "#!/bin/sh\necho '# no default model'\n").unwrap();
    let unknown = probe_path("deepseek", &dsh);
    assert!(unknown["error"].is_null());
    assert!(unknown["native"]["model"].is_null());

    // A grandchild keeping the pipe open after the CLI exited is stopped with its group.
    let lingering = directory.path().join("lingering");
    let pid_file = directory.path().join("grandchild.pid");
    let natural_exit = directory.path().join("natural.exit");
    std::fs::write(
        &lingering,
        "#!/bin/sh\necho listed\n(sleep 60; : > \"$2\") &\necho $! > \"$1\"\n",
    )
    .unwrap();
    std::fs::set_permissions(&lingering, std::fs::Permissions::from_mode(0o755)).unwrap();
    assert_eq!(
        run(
            &lingering,
            &[pid_file.to_str().unwrap(), natural_exit.to_str().unwrap()],
        )
        .unwrap(),
        "listed\n"
    );
    let grandchild: libc::pid_t = std::fs::read_to_string(&pid_file)
        .unwrap()
        .trim()
        .parse()
        .unwrap();
    struct KillGuard(Option<libc::pid_t>);
    impl Drop for KillGuard {
        fn drop(&mut self) {
            if let Some(pid) = self.0 {
                unsafe {
                    libc::kill(pid, libc::SIGKILL);
                }
            }
        }
    }
    let mut guard = KillGuard(Some(grandchild));
    // Allow PID 1 a brief moment to reap the already-killed orphan after `kill_group`.
    let mut gone = false;
    for _ in 0..80 {
        if unsafe { libc::kill(grandchild, 0) } != 0
            && std::io::Error::last_os_error().raw_os_error() == Some(libc::ESRCH)
        {
            gone = true;
            guard.0 = None;
            break;
        }
        std::thread::sleep(Duration::from_millis(25));
    }
    assert!(gone, "grandchild pid {grandchild} survived kill_group");
    assert!(
        !natural_exit.exists(),
        "grandchild exited naturally instead of being killed by kill_group"
    );

    // Pi naming no models is a failed probe, not an empty catalog: an empty list would leave the
    // settings page showing the last models it saw and report nothing.
    let pi = directory.path().join("pi");
    let cases = [
        "#!/bin/sh\nif [ \"$1\" = --list-models ]; then echo 'No models available'; exit 0; fi\nexit 1\n",
        "#!/bin/sh\nread line\necho '{\"id\":\"agentnave-models\",\"data\":{\"models\":[]}}'\n",
    ];
    for case in cases {
        std::fs::write(&pi, case).unwrap();
        std::fs::set_permissions(&pi, std::fs::Permissions::from_mode(0o755)).unwrap();
        let failed = probe_path("pi", &pi);
        assert_eq!(failed["installed"], true);
        assert_eq!(failed["models"], json!([]));
        assert!(
            failed["error"]
                .as_str()
                .unwrap_or_default()
                .contains("Pi 没有列出可用模型"),
            "{}",
            failed["error"]
        );
    }
}

#[test]
fn a_probe_reason_keeps_plain_text_but_never_a_credential() {
    use super::probe::redact_reason_with;
    for plain in [
        "boom",
        "CLI unavailable at /opt/homebrew/bin/pi",
        "Missing credential, please run login",
        "No API key configured",
    ] {
        assert_eq!(redact_reason_with(plain, Vec::<(&str, &str)>::new()), plain);
    }
    assert_eq!(
        redact_reason_with(
            "upstream rejected secret-value-1234",
            [("CUSTOM_API_KEY", "secret-value-1234")],
        ),
        "upstream rejected [REDACTED]"
    );
    for line in [
        "Authorization: Bearer abc123",
        "api_key=0123456789abcdef",
        "\"apiKey\": \"0123456789abcdef\"",
        "https://user:pass@host.invalid/x",
        "failed for sk-abcdefghijkl",
    ] {
        assert_eq!(
            redact_reason_with(line, Vec::<(&str, &str)>::new()),
            "[REDACTED]",
            "{line}"
        );
    }
}

#[cfg(windows)]
#[test]
fn the_uninstall_entry_locates_the_desktop_app() {
    // Not every machine has it installed; when it is, the registry must know where.
    let Some(dir) = install_dir("DeepSeek Harness") else {
        return;
    };
    assert!(dir.is_dir(), "{}", dir.display());
    assert!(
        dir.join("DeepSeek Harness.exe").is_file(),
        "{}",
        dir.display()
    );
}

#[cfg(windows)]
#[test]
fn the_bundled_cli_is_found_through_that_directory() {
    if install_dir("DeepSeek Harness").is_none() {
        return;
    }
    let path = desktop_binary("dsh").expect("bundled dsh");
    assert!(path.is_file(), "{}", path.display());
    assert!(path.to_string_lossy().ends_with("dsh.cmd"));
}

#[cfg(windows)]
#[test]
fn the_codex_desktop_apps_cli_is_found() {
    // Skip when the desktop app is not installed; when it is, both its stable plugin copy and its
    // content-hashed copies must resolve to a real file.
    let Some(path) = codex_bundled() else {
        return;
    };
    assert!(path.is_file(), "{}", path.display());
    assert!(path.to_string_lossy().ends_with("codex.exe"));
}

#[test]
fn uninstall_entries_name_paths_through_quotes_and_icon_indexes() {
    use super::locate::registry_path;
    assert_eq!(
        registry_path(r#""C:\Program Files\WorkBuddy\WorkBuddy.exe",0"#),
        PathBuf::from(r"C:\Program Files\WorkBuddy\WorkBuddy.exe")
    );
    assert_eq!(
        registry_path(r"C:\Apps\Dsh\dsh.exe,1"),
        PathBuf::from(r"C:\Apps\Dsh\dsh.exe")
    );
    assert_eq!(
        registry_path(r#" "C:\A, B\x.exe" "#),
        PathBuf::from(r"C:\A, B\x.exe")
    );
}

#[test]
fn login_shells_hand_arguments_to_exec_their_own_way() {
    assert_eq!(
        login_exec(Path::new("/opt/homebrew/bin/fish")),
        Some("exec $argv")
    );
    assert_eq!(login_exec(Path::new("/bin/zsh")), Some(r#"exec "$0" "$@""#));
    assert_eq!(login_exec(Path::new("/usr/bin/nu")), None);
}

#[test]
fn probe_command_uses_existing_temp_dir() {
    let cmd = super::probe::command(Path::new("/bin/echo"), &["ok"]);
    let cwd = cmd
        .get_current_dir()
        .expect("probe command sets current_dir");
    assert!(cwd.is_dir(), "probe cwd must exist: {}", cwd.display());
}

#[test]
fn codebuddy_probe_isolates_auth_env_and_seeds_only_model_cache() {
    use base64::Engine;
    use flate2::Compression;
    use flate2::write::GzEncoder;

    let fake_real_home = tempfile::tempdir().unwrap();
    std::fs::create_dir_all(fake_real_home.path().join(".volta")).unwrap();
    std::fs::create_dir_all(fake_real_home.path().join(".asdf")).unwrap();
    std::fs::create_dir_all(fake_real_home.path().join(".config/mise")).unwrap();
    std::fs::write(
        fake_real_home.path().join(".tool-versions"),
        "nodejs 22.14.0\n",
    )
    .unwrap();

    let src = tempfile::tempdir().unwrap();
    let src_storage = src.path().join("local_storage");
    let src_auth = src.path().join("auth");
    let src_logs = src.path().join("logs");
    std::fs::create_dir_all(&src_storage).unwrap();
    std::fs::create_dir_all(&src_auth).unwrap();
    std::fs::create_dir_all(&src_logs).unwrap();

    // Real CodeBuddy `local_storage/*.info` format: JSON string of base64(gzip(json)).
    let info_payload = json!({
        "productName": "CodeBuddy",
        "authentication": {"attributes": {"tokenHeader": "Authorization", "tokenType": "Bearer"}},
        "models": [
            {"id": "hy4std", "reasoning": {"supportedEfforts": ["low", "high"]}},
            {"id": "custom-local:qwen", "apiKey": "sk-info-secret", "headers": {"X-Api-Key": "sk-hdr-secret"}}
        ]
    });
    let mut enc = GzEncoder::new(Vec::new(), Compression::default());
    enc.write_all(&serde_json::to_vec(&info_payload).unwrap())
        .unwrap();
    let encoded_info = base64::engine::general_purpose::STANDARD.encode(enc.finish().unwrap());
    std::fs::write(
        src_storage.join("product.info"),
        serde_json::to_string(&encoded_info).unwrap(),
    )
    .unwrap();
    std::fs::write(src_storage.join("unparseable.info"), "\"not-gzip\"").unwrap();
    let mut non_product_enc = GzEncoder::new(Vec::new(), Compression::default());
    non_product_enc
        .write_all(br#"{"sessionToken":"never-copy"}"#)
        .unwrap();
    let non_product_b64 =
        base64::engine::general_purpose::STANDARD.encode(non_product_enc.finish().unwrap());
    std::fs::write(
        src_storage.join("non_product.info"),
        serde_json::to_string(&non_product_b64).unwrap(),
    )
    .unwrap();
    std::fs::write(src_storage.join("ignored.txt"), "skip").unwrap();
    let real_models = src.path().join("models-target.json");
    std::fs::write(
        &real_models,
        r#"{"models":[{"id":"custom-local:qwen","apiKey":"sk-plain-secret","apiKeys":["sk-arr-1"],"headers":{"x-api-key":"sk-hdr-2"},"auth":{"token":"tok-secret"}}]}"#,
    )
    .unwrap();
    #[cfg(unix)]
    std::os::unix::fs::symlink(&real_models, src.path().join("models.json")).unwrap();
    #[cfg(not(unix))]
    std::fs::copy(&real_models, src.path().join("models.json")).unwrap();

    std::fs::write(src_auth.join("workbuddy-desktop.info"), "secret").unwrap();
    std::fs::write(
        src.path().join("settings.json"),
        r#"{"model":"glm-5.4","env":{"CODEBUDDY_INTERNET_ENVIRONMENT":"internal","CODEBUDDY_API_KEY":"sk-never-copy"}}"#,
    )
    .unwrap();
    std::fs::write(src.path().join(".mcp.json"), "{}").unwrap();
    std::fs::write(src_logs.join("old.log"), "log").unwrap();

    let isolated = tempfile::tempdir().unwrap();
    let cmd = super::probe::codebuddy_command_with_home(
        Path::new("/bin/echo"),
        &["--help"],
        isolated.path(),
        Some(src.path()),
        Some(fake_real_home.path()),
    );

    let envs: BTreeMap<String, Option<PathBuf>> = cmd
        .get_envs()
        .map(|(k, v)| (k.to_string_lossy().into_owned(), v.map(PathBuf::from)))
        .collect();
    assert_eq!(envs.get("HOME"), Some(&Some(isolated.path().to_path_buf())));
    assert_eq!(
        envs.get("USERPROFILE"),
        Some(&Some(isolated.path().to_path_buf()))
    );
    if std::env::var_os("VOLTA_HOME").is_none_or(|v| v.is_empty()) {
        assert_eq!(
            envs.get("VOLTA_HOME"),
            Some(&Some(fake_real_home.path().join(".volta")))
        );
    }
    if std::env::var_os("ASDF_DATA_DIR").is_none_or(|v| v.is_empty()) {
        assert_eq!(
            envs.get("ASDF_DATA_DIR"),
            Some(&Some(fake_real_home.path().join(".asdf")))
        );
    }
    assert_eq!(
        std::fs::read_to_string(isolated.path().join(".tool-versions")).unwrap(),
        "nodejs 22.14.0\n"
    );
    if std::env::var_os("MISE_CONFIG_DIR").is_none_or(|v| v.is_empty())
        && std::env::var_os("XDG_CONFIG_HOME").is_none_or(|v| v.is_empty())
    {
        assert_eq!(
            envs.get("MISE_CONFIG_DIR"),
            Some(&Some(fake_real_home.path().join(".config/mise")))
        );
    }
    if std::env::var_os("CODEBUDDY_INTERNET_ENVIRONMENT").is_none_or(|v| v.is_empty()) {
        assert_eq!(
            envs.get("CODEBUDDY_INTERNET_ENVIRONMENT"),
            Some(&Some(PathBuf::from("internal")))
        );
    }
    for key in [
        "XDG_DATA_HOME",
        "XDG_CONFIG_HOME",
        "APPDATA",
        "LOCALAPPDATA",
        "CODEBUDDY_CONFIG_DIR",
    ] {
        let value = envs
            .get(key)
            .and_then(|v| v.as_ref())
            .unwrap_or_else(|| panic!("missing isolated env {key}"));
        assert!(
            value.starts_with(isolated.path()),
            "{key} must stay inside isolated dir: {}",
            value.display()
        );
    }
    for removed in [
        "HOMEDRIVE",
        "HOMEPATH",
        "CODEBUDDY_DATA_ROOT",
        "CODEBUDDY_AUTH_FILE_PATH",
        "CODEBUDDY_AUTH_TOKEN",
        "CODEBUDDY_API_KEY",
        "CODEBUDDY_AUTH_SNAPSHOT_PATH",
        "CODEBUDDY_AUTH_SESSION_FILE_DESCRIPTOR",
        "CODEBUDDY_API_KEY_FILE_DESCRIPTOR",
        "CODEBUDDY_AUTH_TOKEN_FILE_DESCRIPTOR",
    ] {
        assert_eq!(envs.get(removed), Some(&None), "{removed} must be removed");
    }

    let dst_cfg = isolated.path().join(".codebuddy");
    let copied_info_encoded: String = serde_json::from_str(
        &std::fs::read_to_string(dst_cfg.join("local_storage/product.info")).unwrap(),
    )
    .unwrap();
    let copied_info = codebuddy_product_config(&copied_info_encoded).unwrap();
    assert_eq!(
        copied_info["authentication"]["attributes"]["tokenHeader"],
        "Authorization"
    );
    assert_eq!(
        copied_info["authentication"]["attributes"]["tokenType"],
        "Bearer"
    );
    let copied_info_text = copied_info.to_string();
    assert!(copied_info_text.contains("custom-local:qwen"));
    assert!(
        !copied_info_text.contains("sk-info-secret") && !copied_info_text.contains("sk-hdr-secret"),
        "local_storage .info leaked secrets: {copied_info_text}"
    );
    assert!(!dst_cfg.join("local_storage/unparseable.info").exists());
    assert!(!dst_cfg.join("local_storage/non_product.info").exists());
    let copied_models = std::fs::read_to_string(dst_cfg.join("models.json")).unwrap();
    assert!(copied_models.contains("custom-local:qwen"));
    assert!(
        !copied_models.contains("sk-plain-secret")
            && !copied_models.contains("sk-arr-1")
            && !copied_models.contains("sk-hdr-2")
            && !copied_models.contains("tok-secret"),
        "models.json copy leaked secrets: {copied_models}"
    );
    assert!(!dst_cfg.join("local_storage/ignored.txt").exists());
    assert!(!dst_cfg.join("auth").exists());
    assert!(!dst_cfg.join("settings.json").exists());
    assert!(!dst_cfg.join(".mcp.json").exists());
    assert!(!dst_cfg.join("logs").exists());

    // `--version` does not seed model cache files at all.
    let version_iso = tempfile::tempdir().unwrap();
    let _ = super::probe::codebuddy_command_with_home(
        Path::new("/bin/echo"),
        &["--version"],
        version_iso.path(),
        None,
        Some(fake_real_home.path()),
    );
    assert!(
        std::fs::read_dir(version_iso.path().join(".codebuddy"))
            .unwrap()
            .next()
            .is_none()
    );
}

#[cfg(unix)]
#[test]
fn codebuddy_probe_and_version_read_never_expose_real_home_to_child() {
    use std::os::unix::fs::PermissionsExt;
    let dir = tempfile::tempdir().unwrap();
    let script = dir.path().join("codebuddy");
    let record = dir.path().join("seen.txt");
    std::fs::write(
        &script,
        format!(
            "#!/bin/sh\n\
             printf '%s|%s|%s\\n' \"$1\" \"$HOME\" \"$CODEBUDDY_CONFIG_DIR\" >> '{}'\n\
             if [ \"$1\" = --version ]; then echo '2.192.0'; exit 0; fi\n\
             echo '  --model <model>   Currently supported: (hy4std, glm-5.4)'\n",
            record.display()
        ),
    )
    .unwrap();
    std::fs::set_permissions(&script, std::fs::Permissions::from_mode(0o755)).unwrap();

    let probed = probe_path("codebuddy", &script);
    assert_eq!(probed["installed"], true);
    assert_eq!(
        ids(probed["models"].as_array().unwrap()),
        ["hy4std", "glm-5.4"]
    );
    assert_eq!(
        super::update::read_version_for("codebuddy", &script).as_deref(),
        Some("2.192.0")
    );

    let real_home = dirs::home_dir().map(|p| p.display().to_string());
    let real_cfg = codebuddy_dir().map(|p| p.display().to_string());
    let seen = std::fs::read_to_string(&record).unwrap();
    let rows: Vec<Vec<&str>> = seen.lines().map(|l| l.split('|').collect()).collect();
    assert_eq!(rows.len(), 2, "expected both --help and --version: {seen}");
    for row in rows {
        let (arg, seen_home, seen_cfg) = (row[0], row[1], row[2]);
        assert!(
            !seen_home.is_empty() && Some(seen_home) != real_home.as_deref(),
            "{arg} leaked real HOME: {seen_home}"
        );
        assert!(
            !seen_cfg.is_empty() && Some(seen_cfg) != real_cfg.as_deref(),
            "{arg} leaked real CODEBUDDY_CONFIG_DIR: {seen_cfg}"
        );
        assert!(
            Path::new(seen_cfg).starts_with(seen_home),
            "{arg} config dir {seen_cfg} not inside isolated home {seen_home}"
        );
        assert!(
            !Path::new(seen_home).exists(),
            "{arg} isolated tempdir was not cleaned up: {seen_home}"
        );
    }
}

#[cfg(unix)]
#[test]
fn codebuddy_probe_preserves_asdf_and_mise_config_for_shim() {
    use std::os::unix::fs::PermissionsExt;

    let fake_home = tempfile::tempdir().unwrap();
    std::fs::create_dir_all(fake_home.path().join(".asdf")).unwrap();
    std::fs::create_dir_all(fake_home.path().join(".config/mise")).unwrap();
    std::fs::write(fake_home.path().join(".tool-versions"), "nodejs 22.14.0\n").unwrap();

    let shim_dir = tempfile::tempdir().unwrap();
    let shim = shim_dir.path().join("codebuddy");
    std::fs::write(
        &shim,
        "#!/bin/sh\n\
         grep -q 'nodejs 22.14.0' \"$HOME/.tool-versions\" || exit 2\n\
         [ -n \"$MISE_CONFIG_DIR\" ] && [ -d \"$MISE_CONFIG_DIR\" ] || exit 3\n\
         echo '2.192.0'\n",
    )
    .unwrap();
    std::fs::set_permissions(&shim, std::fs::Permissions::from_mode(0o755)).unwrap();

    let isolated = tempfile::tempdir().unwrap();
    let mut cmd = super::probe::codebuddy_command_with_home(
        &shim,
        &["--version"],
        isolated.path(),
        None,
        Some(fake_home.path()),
    );
    if std::env::var_os("MISE_CONFIG_DIR").is_some()
        || std::env::var_os("XDG_CONFIG_HOME").is_some()
    {
        cmd.env("MISE_CONFIG_DIR", fake_home.path().join(".config/mise"));
    }
    let out = cmd.output().unwrap();
    assert!(
        out.status.success(),
        "shim failed: status={:?} stderr={}",
        out.status,
        String::from_utf8_lossy(&out.stderr)
    );
    assert_eq!(String::from_utf8_lossy(&out.stdout).trim(), "2.192.0");
}
