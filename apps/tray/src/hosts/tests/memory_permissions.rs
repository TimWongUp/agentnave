use super::*;

#[test]
fn claude_and_codex_memory_permissions_add_preserve_other_fields_and_clean_on_disable_or_uninstall()
{
    let (_temp, mut hosts) = fixture();
    crate::settings::switch(&hosts.context.data, json!({"memory_dream": true}));
    let home = hosts.context.home.clone();
    let data = hosts.context.data.clone();
    let mem_root = home.join(".agentnave-memory");
    save(&mem_root.join("profile.md"), "- [stated] test\n");

    for bin in ["claude", "codex"] {
        executable_file(&hosts.context.search[0].join(bin), "#!/bin/sh\nexit 0\n");
    }

    // Seed Claude settings.json with unrelated keys, JSONC comment, and existing additionalDirectories.
    save(
        &home.join(".claude/settings.json"),
        "// user comment\n{\n  \"model\": \"opus\",\n  \"permissions\": {\n    \"defaultMode\": \"plan\",\n    \"additionalDirectories\": [\"/tmp/existing\"]\n  }\n}\n",
    );
    // Seed Codex config.toml with comments and unrelated sandbox_workspace_write setting.
    save(
        &home.join(".codex/config.toml"),
        "# user codex config\nmodel = \"gpt-5\"\n\n[sandbox_workspace_write]\nnetwork_access = true\n",
    );

    hosts.action("connect", &json!({"id": "claude"})).unwrap();
    hosts.action("connect", &json!({"id": "codex"})).unwrap();

    // Sync: adds mem_root to both Claude and Codex while preserving comments & existing fields.
    assert!(sync_orchestration(&data, &hosts, &[]).is_empty());

    let claude_raw = fs::read_to_string(home.join(".claude/settings.json")).unwrap();
    assert!(claude_raw.contains("// user comment"));
    let claude_json: Value = serde_json::from_str(
        &claude_raw
            .lines()
            .filter(|l| !l.trim_start().starts_with("//"))
            .collect::<Vec<_>>()
            .join("\n"),
    )
    .unwrap();
    assert_eq!(claude_json["model"], "opus");
    assert_eq!(claude_json["permissions"]["defaultMode"], "plan");
    assert_eq!(
        claude_json["permissions"]["additionalDirectories"],
        json!(["/tmp/existing", mem_root.display().to_string()])
    );

    let codex_raw = fs::read_to_string(home.join(".codex/config.toml")).unwrap();
    assert!(codex_raw.contains("# user codex config"));
    let codex_toml: toml::Table = codex_raw.parse().unwrap();
    assert_eq!(codex_toml["model"].as_str(), Some("gpt-5"));
    assert_eq!(
        codex_toml["sandbox_workspace_write"]["network_access"].as_bool(),
        Some(true)
    );
    assert_eq!(
        codex_toml["sandbox_workspace_write"]["writable_roots"],
        toml::Value::Array(vec![toml::Value::String(mem_root.display().to_string())])
    );

    // Relocation: removes old_root and adds new_root while preserving /tmp/existing and network_access.
    let new_root = home.join("Vault/memory");
    fs::create_dir_all(&new_root).unwrap();
    crate::memory::relocate::relocate(&data, &home, &new_root.display().to_string()).unwrap();
    let saved_apps = crate::memory::saved_apps(&data);
    assert!(
        hosts
            .sync_memory_permissions(&[], std::slice::from_ref(&mem_root), &saved_apps)
            .is_empty()
    );
    let claude_reloc: Value = serde_json::from_str(
        &fs::read_to_string(home.join(".claude/settings.json"))
            .unwrap()
            .lines()
            .filter(|l| !l.trim_start().starts_with("//"))
            .collect::<Vec<_>>()
            .join("\n"),
    )
    .unwrap();
    assert_eq!(
        claude_reloc["permissions"]["additionalDirectories"],
        json!(["/tmp/existing", new_root.display().to_string()])
    );

    // Uninstall removes memory permissions (keeping /tmp/existing and network_access) and memory rule blocks.
    let mut watcher = crate::memory::Watcher::new(&data, &home);
    watcher.startup_sync();
    assert!(hosts.sync_memory_rules().is_empty());
    assert!(
        fs::read_to_string(home.join(".claude/CLAUDE.md"))
            .unwrap()
            .contains(crate::rules::MEMORY_START)
    );
    assert!(hosts.uninstall().is_empty());
    assert!(!home.join(".claude/CLAUDE.md").exists());
    assert!(!home.join(".codex/AGENTS.md").exists());

    let claude_after: Value = serde_json::from_str(
        &fs::read_to_string(home.join(".claude/settings.json"))
            .unwrap()
            .lines()
            .filter(|l| !l.trim_start().starts_with("//"))
            .collect::<Vec<_>>()
            .join("\n"),
    )
    .unwrap();
    assert_eq!(
        claude_after["permissions"]["additionalDirectories"],
        json!(["/tmp/existing"])
    );
    let codex_after: toml::Table = fs::read_to_string(home.join(".codex/config.toml"))
        .unwrap()
        .parse()
        .unwrap();
    assert_eq!(
        codex_after["sandbox_workspace_write"]["network_access"].as_bool(),
        Some(true)
    );
    assert!(
        codex_after["sandbox_workspace_write"]
            .as_table()
            .unwrap()
            .get("writable_roots")
            .is_none()
    );
}

#[test]
fn codex_full_access_and_parent_coverage_skip_redundant_entries_and_bad_config_reports_error() {
    let (_temp, mut hosts) = fixture();
    crate::settings::switch(&hosts.context.data, json!({"memory_dream": true}));
    let home = hosts.context.home.clone();
    let data = hosts.context.data.clone();
    let parent_dir = home.join("Vault");
    let mem_root = parent_dir.join("agents-memory");
    fs::create_dir_all(&mem_root).unwrap();
    crate::settings::save_with_home(
        &data,
        &json!({"version": 1, "memory": {"root": mem_root.display().to_string(), "apps": {"claude": true, "codex": true}}}),
        Some(&home),
    )
    .unwrap();

    for bin in ["claude", "codex"] {
        executable_file(&hosts.context.search[0].join(bin), "#!/bin/sh\nexit 0\n");
    }
    hosts.action("connect", &json!({"id": "claude"})).unwrap();
    hosts.action("connect", &json!({"id": "codex"})).unwrap();

    // Parent directory already covers mem_root in Claude settings.json -> no duplicate added.
    save(
        &home.join(".claude/settings.json"),
        &json!({"permissions": {"additionalDirectories": [parent_dir.display().to_string()]}})
            .to_string(),
    );
    // Codex has sandbox_mode = "danger-full-access" -> writable_roots skipped.
    save(
        &home.join(".codex/config.toml"),
        "sandbox_mode = \"danger-full-access\"\n\n[mcp_servers.agentnave]\ncommand = \"agentnave-mcp\"\n",
    );
    let saved_apps = crate::memory::saved_apps(&data);
    assert!(
        hosts
            .sync_memory_permissions(&[], &[], &saved_apps)
            .is_empty()
    );
    let claude_json: Value =
        serde_json::from_str(&fs::read_to_string(home.join(".claude/settings.json")).unwrap())
            .unwrap();
    assert_eq!(
        claude_json["permissions"]["additionalDirectories"],
        json!([parent_dir.display().to_string()])
    );
    let codex_raw = fs::read_to_string(home.join(".codex/config.toml")).unwrap();
    assert!(!codex_raw.contains("writable_roots"));

    // Malformed Claude settings.json fails cleanly without clobbering file.
    save(
        &home.join(".claude/settings.json"),
        "{\"permissions\": 123}",
    );
    let failures = hosts.sync_memory_permissions(&[], &[], &saved_apps);
    assert_eq!(failures.len(), 1);
    assert_eq!(
        fs::read_to_string(home.join(".claude/settings.json")).unwrap(),
        "{\"permissions\": 123}"
    );
}

#[test]
fn memory_permissions_only_remove_entries_agentnave_added() {
    let (_temp, mut hosts) = fixture();
    crate::settings::switch(&hosts.context.data, json!({"memory_dream": true}));
    let home = hosts.context.home.clone();
    let data = hosts.context.data.clone();
    let mem_root = home.join(".agentnave-memory");
    fs::create_dir_all(&mem_root).unwrap();
    for bin in ["claude", "codex"] {
        executable_file(&hosts.context.search[0].join(bin), "#!/bin/sh\nexit 0\n");
    }
    let claude_path = home.join(".claude/settings.json");
    let codex_path = home.join(".codex/config.toml");
    // The user's own entry for the same folder, written another way.
    let user_claude =
        json!({"permissions": {"additionalDirectories": ["~/.agentnave-memory/"]}}).to_string();
    save(&claude_path, &user_claude);
    save(&codex_path, "model = \"gpt-5\"\n");
    hosts.action("connect", &json!({"id": "claude"})).unwrap();
    hosts.action("connect", &json!({"id": "codex"})).unwrap();
    let user_claude = fs::read_to_string(&claude_path).unwrap();
    let switch = |claude: bool, codex: bool| {
        crate::settings::save_with_home(
            &data,
            &json!({"version": 1, "memory": {"root": null, "apps": {"claude": claude, "codex": codex}}}),
            Some(&home),
        )
        .unwrap();
        crate::memory::saved_apps(&data)
    };
    let roots = |raw: &str| -> Option<toml::Value> {
        let table: toml::Table = raw.parse().unwrap();
        table
            .get("sandbox_workspace_write")
            .and_then(|t| t.get("writable_roots"))
            .cloned()
    };

    // Switching on adds the root only where it is missing, and records that one entry.
    assert!(
        hosts
            .sync_memory_permissions(&[], &[], &switch(true, true))
            .is_empty()
    );
    assert_eq!(fs::read_to_string(&claude_path).unwrap(), user_claude);
    let codex_on = fs::read_to_string(&codex_path).unwrap();
    assert_eq!(
        roots(&codex_on),
        Some(toml::Value::Array(vec![toml::Value::String(
            mem_root.display().to_string()
        )]))
    );
    let owners: Value =
        serde_json::from_slice(&fs::read(data.join("memory-permissions.json")).unwrap()).unwrap();
    assert_eq!(
        owners["added"],
        json!({codex_path.display().to_string(): [mem_root.display().to_string()]})
    );

    // Switching off removes AgentNave's entry and keeps the user's.
    assert!(
        hosts
            .sync_memory_permissions(&[], &[], &switch(false, false))
            .is_empty()
    );
    assert_eq!(fs::read_to_string(&claude_path).unwrap(), user_claude);
    assert_eq!(roots(&fs::read_to_string(&codex_path).unwrap()), None);
    let owners: Value =
        serde_json::from_slice(&fs::read(data.join("memory-permissions.json")).unwrap()).unwrap();
    assert_eq!(owners["added"], json!({}));

    // A host never switched on keeps an entry the user wrote, and so does a broken record.
    let user_codex = format!(
        "{}\n[sandbox_workspace_write]\nwritable_roots = ['{}']\n",
        fs::read_to_string(&codex_path).unwrap(),
        mem_root.display()
    );
    save(&codex_path, &user_codex);
    assert!(
        hosts
            .sync_memory_permissions(&[], &[], &switch(false, false))
            .is_empty()
    );
    assert_eq!(fs::read_to_string(&codex_path).unwrap(), user_codex);
    fs::write(data.join("memory-permissions.json"), "not json").unwrap();
    assert!(hosts.uninstall().is_empty());
    assert_eq!(
        roots(&fs::read_to_string(&codex_path).unwrap()),
        roots(&user_codex)
    );
    let claude_after: Value =
        serde_json::from_str(&fs::read_to_string(&claude_path).unwrap()).unwrap();
    assert_eq!(
        claude_after["permissions"]["additionalDirectories"],
        json!(["~/.agentnave-memory/"])
    );
}

#[test]
#[cfg(unix)]
fn linked_claude_account_settings_shares_real_file_while_external_symlink_stays_blocked() {
    let (_temp, mut hosts) = fixture();
    crate::settings::switch(&hosts.context.data, json!({"memory_dream": true}));
    let home = hosts.context.home.clone();
    let data = hosts.context.data.clone();
    let mem_root = home.join(".agentnave-memory");
    save(&mem_root.join("profile.md"), "- [stated] test\n");
    executable_file(
        &hosts.context.search[0].join("claude"),
        "#!/bin/sh\nexit 0\n",
    );

    let real_settings = home.join(".claude/settings.json");
    save(&real_settings, r#"{"model":"opus"}"#);
    let account = crate::accounts::create(&data, &home, "个人").unwrap();
    let linked_settings = account.dir.join("settings.json");
    std::os::unix::fs::symlink(&real_settings, &linked_settings).unwrap();
    hosts.refresh();

    // Connect only the linked account so its enabled switch must merge onto ~/.claude/settings.json.
    let personal_id = hosts
        .registry()
        .into_iter()
        .find(|h| h.root.path == account.dir)
        .unwrap()
        .id;
    hosts
        .action("connect", &json!({"id": personal_id}))
        .unwrap();

    let saved_apps = json!({ "claude": false, personal_id: true });
    assert!(
        hosts
            .sync_memory_permissions(&[], &[], &saved_apps)
            .is_empty()
    );
    assert!(linked_settings.is_symlink());
    let updated: Value =
        serde_json::from_str(&fs::read_to_string(&real_settings).unwrap()).unwrap();
    assert_eq!(
        updated["permissions"]["additionalDirectories"],
        json!([mem_root.display().to_string()])
    );

    // A symlink to an external file outside registered accounts is still rejected with symlink_path.
    let external = home.join("external-settings.json");
    save(&external, r#"{"keep":true}"#);
    fs::remove_file(&linked_settings).unwrap();
    std::os::unix::fs::symlink(&external, &linked_settings).unwrap();
    let failures = hosts.sync_memory_permissions(&[], &[], &saved_apps);
    assert_eq!(failures.len(), 1, "{failures:?}");
    assert!(
        failures[0]["error"]
            .as_str()
            .unwrap()
            .starts_with("symlink_path:"),
        "{failures:?}"
    );
    assert_eq!(fs::read_to_string(&external).unwrap(), r#"{"keep":true}"#);
}

#[test]
#[cfg(unix)]
fn linked_cleanup_only_target_never_gains_permissions_and_multihop_dangling_link_merges() {
    let (_temp, mut hosts) = fixture();
    crate::settings::switch(&hosts.context.data, json!({"memory_dream": true}));
    let home = hosts.context.home.clone();
    let data = hosts.context.data.clone();
    let mem_root = home.join(".agentnave-memory");
    save(&mem_root.join("profile.md"), "- [stated] test\n");
    executable_file(
        &hosts.context.search[0].join("claude"),
        "#!/bin/sh\nexit 0\n",
    );

    // 1. Multi-hop dangling symlink before ~/.claude/settings.json exists.
    fs::create_dir_all(home.join(".claude")).unwrap();
    let real_settings = home.join(".claude/settings.json");
    let hop = home.join("hop-settings.json");
    std::os::unix::fs::symlink(&real_settings, &hop).unwrap();
    let account = crate::accounts::create(&data, &home, "个人").unwrap();
    let linked_settings = account.dir.join("settings.json");
    std::os::unix::fs::symlink(&hop, &linked_settings).unwrap();
    hosts.refresh();

    let personal_id = hosts
        .registry()
        .into_iter()
        .find(|h| h.root.path == account.dir)
        .unwrap()
        .id;
    hosts
        .action("connect", &json!({"id": personal_id}))
        .unwrap();

    let saved_apps = json!({ "claude": false, personal_id: true });
    assert!(
        hosts
            .sync_memory_permissions(&[], &[], &saved_apps)
            .is_empty()
    );
    assert!(linked_settings.is_symlink());
    let created: Value =
        serde_json::from_str(&fs::read_to_string(&real_settings).unwrap()).unwrap();
    assert_eq!(
        created["permissions"]["additionalDirectories"],
        json!([mem_root.display().to_string()])
    );
    let through_link: Value =
        serde_json::from_str(&fs::read_to_string(&linked_settings).unwrap()).unwrap();
    assert_eq!(through_link, created);

    // 2. Cleanup-only also_targets must never absorb an active symlink's enabled=true.
    let unbound_dir = home.join(".claude_unbound");
    let unbound_settings = unbound_dir.join("settings.json");
    save(
        &unbound_settings,
        &json!({"permissions": {"additionalDirectories": [mem_root.display().to_string()]}})
            .to_string(),
    );
    crate::data_files::write_atomic(
        &data,
        crate::hosts::permissions::OWNERS_FILE,
        &json!({"version": 1, "added": {unbound_settings.display().to_string(): [mem_root.display().to_string()]}}),
    )
    .unwrap();
    fs::remove_file(&linked_settings).unwrap();
    std::os::unix::fs::symlink(&unbound_settings, &linked_settings).unwrap();

    let also = [(
        crate::hosts::permissions::PermKind::ClaudeSettings,
        unbound_settings.clone(),
        "claude@unbound".to_owned(),
    )];
    let failures = hosts.sync_memory_permissions(&also, &[], &saved_apps);
    assert_eq!(failures.len(), 1, "{failures:?}");
    assert!(
        failures[0]["error"]
            .as_str()
            .unwrap()
            .starts_with("symlink_path:"),
        "{failures:?}"
    );
    let cleaned: Value =
        serde_json::from_str(&fs::read_to_string(&unbound_settings).unwrap()).unwrap();
    assert!(
        cleaned["permissions"].is_null()
            || cleaned["permissions"]["additionalDirectories"].is_null(),
        "cleanup-only target should have its owned entry removed: {cleaned}"
    );
}

#[test]
#[cfg(unix)]
fn unbinding_shared_symlink_target_cleans_owned_permissions_and_keeps_active_accounts() {
    let (_temp, hosts) = fixture();
    crate::settings::switch(&hosts.context.data, json!({"memory_dream": true}));
    let home = hosts.context.home.clone();
    let data = hosts.context.data.clone();
    let mem_root = home.join(".agentnave-memory");
    save(&mem_root.join("profile.md"), "- [stated] test\n");
    executable_file(
        &hosts.context.search[0].join("claude"),
        "#!/bin/sh\nexit 0\n",
    );

    // Default Claude + external named account a1 (with a user-owned dir) + a2 symlinking to a1
    // + a3 symlinking to default Claude.
    let default_settings = home.join(".claude/settings.json");
    save(&default_settings, r#"{"model":"opus"}"#);
    let work_dir = home.join(".claude_work");
    let work_settings = work_dir.join("settings.json");
    save(
        &work_settings,
        r#"{"model":"sonnet","permissions":{"additionalDirectories":["/user/keep-me"]}}"#,
    );
    let host_state = std::sync::Mutex::new(Some(hosts));
    let idle = || Ok(());
    let ctx = crate::accounts::Context {
        root: &data,
        home: home.clone(),
        hosts: &host_state,
        idle: &idle,
    };
    let link_a1 = crate::accounts::request(
        &ctx,
        None,
        "POST",
        "/app/accounts/link",
        Some("1"),
        &serde_json::to_vec(&json!({"label": "工作", "dir": work_dir})).unwrap(),
    );
    assert_eq!(link_a1.status, 200);
    let link_body: Value = serde_json::from_slice(&link_a1.body).unwrap();
    let a1_id = link_body["account"]["id"].as_str().unwrap().to_owned();
    let a2 = crate::accounts::create(&data, &home, "个人").unwrap();
    let a3 = crate::accounts::create(&data, &home, "备用").unwrap();
    let a2_settings = a2.dir.join("settings.json");
    let a3_settings = a3.dir.join("settings.json");
    std::os::unix::fs::symlink(&work_settings, &a2_settings).unwrap();
    std::os::unix::fs::symlink(&default_settings, &a3_settings).unwrap();

    let a1_row = format!("claude@{a1_id}");
    let a2_row = format!("claude@{}", a2.id);
    let a3_row = format!("claude@{}", a3.id);
    {
        let mut guard = host_state.lock().unwrap();
        let hosts = guard.as_mut().unwrap();
        hosts.refresh();
        for id in ["claude", a1_row.as_str(), a2_row.as_str(), a3_row.as_str()] {
            hosts.action("connect", &json!({"id": id})).unwrap();
        }
        crate::settings::save_with_home(
            &data,
            &json!({
                "version": 1,
                "memory": {
                    "root": null,
                    "apps": {
                        "claude": true,
                        &a1_row: true,
                        &a2_row: true,
                        &a3_row: true,
                    }
                }
            }),
            Some(&home),
        )
        .unwrap();
        assert!(sync_orchestration(&data, hosts, &[]).is_empty());
    }

    let work_before: Value =
        serde_json::from_str(&fs::read_to_string(&work_settings).unwrap()).unwrap();
    assert_eq!(
        work_before["permissions"]["additionalDirectories"],
        json!(["/user/keep-me", mem_root.display().to_string()])
    );
    let owners_before: Value = serde_json::from_slice(
        &fs::read(data.join(crate::hosts::permissions::OWNERS_FILE)).unwrap(),
    )
    .unwrap();
    assert_eq!(
        owners_before["added"][work_settings.display().to_string()],
        json!([mem_root.display().to_string()])
    );

    // Unbind a1 via the real HTTP route while a2 still symlinks to a1's settings.json.
    let remove_a1 = crate::accounts::request(
        &ctx,
        None,
        "POST",
        "/app/accounts/remove",
        Some("1"),
        &serde_json::to_vec(&json!({"id": a1_id, "delete_dir": false})).unwrap(),
    );
    assert_eq!(remove_a1.status, 200);

    // a1's settings.json drops only AgentNave's memory root and keeps the user's own directory;
    // memory-permissions.json drops a1's key; a2's symlink is untouched and never writes through.
    let work_after: Value =
        serde_json::from_str(&fs::read_to_string(&work_settings).unwrap()).unwrap();
    assert_eq!(
        work_after["permissions"]["additionalDirectories"],
        json!(["/user/keep-me"])
    );
    let owners_after: Value = serde_json::from_slice(
        &fs::read(data.join(crate::hosts::permissions::OWNERS_FILE)).unwrap(),
    )
    .unwrap();
    assert!(
        owners_after["added"]
            .get(work_settings.display().to_string())
            .is_none(),
        "unbound account owner entry should be cleaned: {owners_after}"
    );
    assert!(a2_settings.is_symlink());

    // Subsequent sync rejects a2's now-external symlink without writing back to a1's settings.json.
    let saved_apps = crate::memory::saved_apps(&data);
    let failures = host_state
        .lock()
        .unwrap()
        .as_ref()
        .unwrap()
        .sync_memory_permissions(&[], &[], &saved_apps);
    assert_eq!(failures.len(), 1, "{failures:?}");
    assert!(
        failures[0]["error"]
            .as_str()
            .unwrap()
            .starts_with("symlink_path:"),
        "{failures:?}"
    );
    let work_after_resync: Value =
        serde_json::from_str(&fs::read_to_string(&work_settings).unwrap()).unwrap();
    assert_eq!(work_after_resync, work_after);

    // Unbinding a3 (which symlinks to the still-active default Claude) preserves default Claude's
    // memory permissions and ownership record.
    let remove_a3 = crate::accounts::request(
        &ctx,
        None,
        "POST",
        "/app/accounts/remove",
        Some("1"),
        &serde_json::to_vec(&json!({"id": a3.id, "delete_dir": false})).unwrap(),
    );
    assert_eq!(remove_a3.status, 200);
    let default_after: Value =
        serde_json::from_str(&fs::read_to_string(&default_settings).unwrap()).unwrap();
    assert_eq!(
        default_after["permissions"]["additionalDirectories"],
        json!([mem_root.display().to_string()])
    );
    let owners_final: Value = serde_json::from_slice(
        &fs::read(data.join(crate::hosts::permissions::OWNERS_FILE)).unwrap(),
    )
    .unwrap();
    assert_eq!(
        owners_final["added"][default_settings.display().to_string()],
        json!([mem_root.display().to_string()])
    );
}

/// Off takes back what the App wrote; while the switch is not known yet everything stays (ADR-0181).
#[test]
fn turning_general_memory_off_removes_only_what_the_app_added() {
    let (_temp, mut hosts) = fixture();
    let home = hosts.context.home.clone();
    let data = hosts.context.data.clone();
    save(
        &home.join(".agentnave-memory/profile.md"),
        "- [stated] test\n",
    );
    executable_file(
        &hosts.context.search[0].join("claude"),
        "#!/bin/sh\nexit 0\n",
    );
    let settings = home.join(".claude/settings.json");
    save(
        &settings,
        r#"{"permissions":{"additionalDirectories":["/tmp/existing"]}}"#,
    );
    hosts.action("connect", &json!({"id": "claude"})).unwrap();
    crate::settings::switch(&data, json!({"memory_dream": true}));
    assert!(sync_orchestration(&data, &hosts, &[]).is_empty());
    let rules = || fs::read_to_string(home.join(".claude/CLAUDE.md")).unwrap_or_default();
    let dirs = || -> usize {
        let doc: Value = serde_json::from_str(&fs::read_to_string(&settings).unwrap()).unwrap();
        doc["permissions"]["additionalDirectories"]
            .as_array()
            .map_or(0, Vec::len)
    };
    assert!(rules().contains(crate::rules::MEMORY_START));
    assert_eq!(dirs(), 2);
    let on = fs::read(data.join("settings.json")).unwrap();

    // Not known: the key is missing and what would tell cannot be read.
    save(&data.join("settings.json"), r#"{"version":1}"#);
    save(&data.join("dream-schedule.json"), "{");
    assert!(sync_orchestration(&data, &hosts, &[]).is_empty());
    assert!(rules().contains(crate::rules::MEMORY_START));
    assert_eq!(dirs(), 2);
    let kept: Value =
        serde_json::from_slice(&fs::read(data.join("settings.json")).unwrap()).unwrap();
    assert!(kept.get("memory").is_none(), "defaults are no earlier use");

    fs::write(data.join("settings.json"), on).unwrap();
    crate::settings::switch(&data, json!({"memory_dream": false}));
    assert!(sync_orchestration(&data, &hosts, &[]).is_empty());
    assert!(!rules().contains(crate::rules::MEMORY_START));
    assert_eq!(dirs(), 1);
    assert!(home.join(".agentnave-memory/profile.md").is_file());
    assert_eq!(crate::memory::saved_apps(&data)["claude"], true);
}
