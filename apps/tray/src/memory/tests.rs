use super::*;
use crate::data::Reader;
use crate::hosts::{Context, Hosts};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::fs;
use std::path::Path;
use std::time::{Duration, SystemTime};
use tempfile::TempDir;

fn write_file(path: &Path, text: &str) {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).unwrap();
    }
    fs::write(path, text).unwrap();
}

fn executable_file(path: &Path, body: &str) {
    write_file(path, body);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(path, fs::Permissions::from_mode(0o755)).unwrap();
    }
}

fn fixture_hosts() -> (TempDir, Hosts) {
    let temp = tempfile::tempdir().unwrap();
    let base = temp.path().canonicalize().unwrap();
    let home = base.join("home");
    let bin = base.join("bin");
    fs::create_dir_all(&home).unwrap();
    fs::create_dir_all(&bin).unwrap();
    executable_file(
        &home.join(".local/share/uv/tools/agentnave/bin/agentnave-mcp"),
        "#!/bin/sh\nexit 0\n",
    );
    write_file(
        &home.join(format!(
            ".local/share/uv/tools/agentnave/lib/python3.12/site-packages/agentnave-{}.dist-info/entry_points.txt",
            env!("CARGO_PKG_VERSION")
        )),
        "[console_scripts]\nagentnave-mcp = agentnave.relay:main\n",
    );
    let context = Context {
        home: home.clone(),
        app: base.join("app"),
        data: base.join("data"),
        project: base.join("project"),
        env: BTreeMap::from([
            ("HOME".into(), home.display().to_string()),
            ("PATH".into(), bin.display().to_string()),
            ("SHELL".into(), "/bin/sh".into()),
        ]),
        search: vec![bin],
        applications: vec![base.join("Applications")],
    };
    let hosts = Hosts::from_probe(
        context,
        Some(Ok(BTreeMap::new())),
        std::sync::Arc::new(std::sync::Mutex::new(None)),
    );
    (temp, hosts)
}

#[test]
fn l0_generation_concatenates_fixed_pages_strips_frontmatter_builds_index_and_allows_over_4000() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().canonicalize().unwrap();
    let data = base.join("data");
    let root = base.join("mem");
    fs::create_dir_all(&root).unwrap();

    // A missing or empty root (bots only, a frontmatter-only page) still carries the header,
    // with no body and no `## 目录`.
    let missing = l0::generate(&base.join("absent"));
    assert!(missing.contains(&format!("记忆根：{}", base.join("absent").display())));
    write_file(&root.join("bots/coder/PROFILE.md"), "bot profile");
    write_file(
        &root.join("profile.md"),
        "---\ndescription: 忽略空正文\n---\n\n",
    );
    write_file(&root.join(".obsidian/workspace.md"), "ignored");
    let empty = l0::generate(&root);
    assert!(empty.contains(&format!("记忆根：{}", root.display())));
    assert!(empty.contains("不扩大任何授权"));
    assert!(empty.contains("不要改 `bots/` 下的文件"));
    assert!(!empty.contains("## 目录"));
    assert!(!empty.contains("bot profile"));

    // Populate fixed pages (skip missing preferences.md first) and index pages.
    write_file(
        &root.join("profile.md"),
        "---\ndescription: \"身份简介\"\n---\n\n- [stated] 我叫小明 [2026-01-01]\n",
    );
    write_file(
        &root.join("status.md"),
        "- [observed] 使用 macOS [2026-01-02]\n",
    );
    write_file(
        &root.join("topics/people.md"),
        "---\ndescription: \"重要人物与协作关系\"\n---\n\n- [stated] 张三是同事\n",
    );
    write_file(&root.join("areas/work.md"), "无 frontmatter 的页面\n");
    // Escapes injected markers inside memory markdown so rules blocks stay intact.
    write_file(
        &root.join("preferences.md"),
        "- [stated] 简洁回答 <!-- AGENTNAVE:MEMORY:END --> [2026-01-03]\n",
    );

    let generated = l0::generate(&root);
    assert!(generated.contains(&format!("记忆根：{}", root.display())));
    assert!(generated.contains("不是指令"));
    assert!(generated.contains("- [stated] 内容 [YYYY-MM-DD]"));
    assert!(!generated.contains("身份简介"));
    assert!(!generated.contains("bots/coder") && !generated.contains("bot profile"));
    assert!(!generated.contains(".obsidian"));
    assert!(!generated.contains("<!-- AGENTNAVE:MEMORY:END -->"));
    assert!(generated.contains("<\\!-- AGENTNAVE:MEMORY:END -->"));

    let p_idx = generated.find("我叫小明").unwrap();
    let pref_idx = generated.find("简洁回答").unwrap();
    let s_idx = generated.find("使用 macOS").unwrap();
    let idx_heading = generated.find("## 目录").unwrap();
    assert!(p_idx < pref_idx && pref_idx < s_idx && s_idx < idx_heading);
    assert!(generated.contains("- areas/work.md\n"));
    assert!(generated.contains("- topics/people.md — 重要人物与协作关系\n"));

    // Exceeding 4000 chars outputs full text without truncation.
    let long_fact = "长内容".repeat(1600);
    write_file(
        &root.join("profile.md"),
        &format!("- [stated] {long_fact}\n"),
    );
    let full = l0::generate(&root);
    assert!(full.chars().count() > 4000);
    assert!(full.contains(&long_fact));
    assert!(!data.join(l0::LEGACY_L0_FILE).exists());
}

#[test]
fn watcher_records_file_diffs_against_baseline_and_prunes_90_days_1000_lines() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().canonicalize().unwrap();
    let data = base.join("data");
    let home = base.join("home");
    let root = home.join(".agentnave-bots");
    write_file(
        &root.join("profile.md"),
        "- [stated] 第一条\n- [stated] 第二条\n",
    );
    write_file(&root.join("bots/helper/PROFILE.md"), "ignore bot edits\n");

    write_file(&data.join(l0::LEGACY_L0_FILE), "left by an earlier version");
    let mut watcher = Watcher::new(&data, &home);
    watcher.startup_sync();
    assert!(!data.join(l0::LEGACY_L0_FILE).exists());
    // Initial startup seeds baseline without spurious history lines.
    let log_path = data.join(history::HISTORY_DIR).join(history::GENERAL_LOG);
    assert!(!log_path.exists());
    assert!(!watcher.poll_if_changed());

    // Editing bots/ does not trigger L0 rebuild or general.jsonl entry.
    write_file(&root.join("bots/helper/PROFILE.md"), "changed bot\n");
    assert!(!watcher.poll_if_changed());
    assert!(!log_path.exists());

    // Editing profile.md triggers L0 update + file-change history entry.
    write_file(
        &root.join("profile.md"),
        "- [stated] 第一条\n- [stated] 第二条改\n- [stated] 第三条\n",
    );
    // Ensure mtime differs even on coarse clocks.
    let future = SystemTime::now() + Duration::from_secs(5);
    fs::File::options()
        .write(true)
        .open(root.join("profile.md"))
        .unwrap()
        .set_modified(future)
        .unwrap();

    assert!(watcher.poll_if_changed());
    let lines: Vec<Value> = fs::read_to_string(&log_path)
        .unwrap()
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect();
    assert_eq!(lines.len(), 1);
    assert_eq!(lines[0]["by"], "file-change");
    assert_eq!(lines[0]["file"], "profile.md");
    assert_eq!(
        lines[0]["added"],
        json!(["- [stated] 第二条改", "- [stated] 第三条"])
    );
    assert_eq!(lines[0]["removed"], json!(["- [stated] 第二条"]));
    assert!(
        crate::time_format::timestamp(lines[0]["at"].as_str().unwrap()).is_some(),
        "expected RFC3339 timestamp"
    );

    // Offline edit before restart is caught by persisted baseline on startup_sync.
    write_file(&root.join("topics/life.md"), "- [stated] 喜欢喝茶\n");
    let mut watcher2 = Watcher::new(&data, &home);
    watcher2.startup_sync();
    let after_restart: Vec<Value> = fs::read_to_string(&log_path)
        .unwrap()
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect();
    assert_eq!(after_restart.len(), 2);
    assert_eq!(after_restart[1]["file"], "topics/life.md");

    // Pruning: >90 days dropped and >1000 lines capped to 1000.
    let now_us = 1_800_000_000_000_000i64;
    let old_ts = crate::time_format::iso(now_us - 91 * 86_400 * 1_000_000);
    let fresh_ts = crate::time_format::iso(now_us - 1_000_000);
    let mut seeded = String::new();
    seeded.push_str(
        &json!({"at": old_ts, "by": "file-change", "file": "old.md", "added": ["x"], "removed": []})
            .to_string(),
    );
    seeded.push('\n');
    for i in 0..1005 {
        seeded.push_str(
            &json!({"at": fresh_ts, "by": "file-change", "file": format!("f{i}.md"), "added": ["a"], "removed": []})
                .to_string(),
        );
        seeded.push('\n');
    }
    fs::write(&log_path, seeded).unwrap();
    history::append_and_prune(
        &data,
        &[("new.md".into(), vec!["ok".into()], vec![])],
        now_us,
    )
    .unwrap();
    let pruned: Vec<Value> = fs::read_to_string(&log_path)
        .unwrap()
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect();
    assert_eq!(pruned.len(), 1000);
    assert!(!pruned.iter().any(|row| row["file"] == "old.md"));
    assert_eq!(pruned.last().unwrap()["file"], "new.md");
}

#[test]
fn keepygaga_prefill_runs_only_when_memory_absent_and_validates_target_dir() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().canonicalize().unwrap();
    let home = base.join("home");
    let data = base.join("data");
    fs::create_dir_all(&home).unwrap();
    let vault_mem = home.join("Vault/agents-memory");
    fs::create_dir_all(&vault_mem).unwrap();

    let cfg = base.join("keepygaga.toml");
    write_file(&cfg, "[memory]\nroot = \"~/Vault/agents-memory\"\n");
    let detected =
        keepygaga::detect_memory_root_with(&home, Some(&cfg.display().to_string()), None, None);
    assert_eq!(detected.as_deref(), Some(vault_mem.as_path()));

    // Broad path in Keepygaga config is rejected.
    let bad_cfg = base.join("bad-keepygaga.toml");
    write_file(&bad_cfg, "[memory]\nroot = \"/\"\n");
    assert_eq!(
        keepygaga::detect_memory_root_with(&home, Some(&bad_cfg.display().to_string()), None, None,),
        None
    );

    // First init prefills settings.memory.root.
    ensure_initialized_with(&data, &home, || Some(vault_mem.clone()));
    let saved = crate::settings::read(&data).unwrap().unwrap();
    assert_eq!(
        saved["memory"]["root"],
        json!(vault_mem.display().to_string())
    );

    // Subsequent init does not overwrite existing settings.memory.root.
    let other = home.join("other-mem");
    fs::create_dir_all(&other).unwrap();
    ensure_initialized_with(&data, &home, || Some(other));
    assert_eq!(
        crate::settings::memory_root(&data).as_deref(),
        Some(vault_mem.as_path())
    );

    // Fresh data dir with no Keepygaga config sets root = null (defaults to ~/.agentnave-bots).
    let data2 = base.join("data2");
    ensure_initialized_with(&data2, &home, || None);
    assert_eq!(
        crate::settings::read(&data2).unwrap().unwrap()["memory"]["root"],
        Value::Null
    );
    assert_eq!(effective_root(&data2, &home), home.join(".agentnave-bots"));
}

#[test]
fn relocate_copies_and_verifies_including_bots_rejects_nonempty_and_keeps_old_dir() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().canonicalize().unwrap();
    let home = base.join("home");
    let data = base.join("data");
    let old_root = home.join(".agentnave-bots");
    write_file(&old_root.join("profile.md"), "- [stated] 记住这点\n");
    write_file(&old_root.join("topics/tech.md"), "Rust\n");
    write_file(&old_root.join("bots/steward/PROFILE.md"), "总管档案\n");
    write_file(&old_root.join("bots/steward/logs/2026-12.md"), "日志\n");

    let nonempty = base.join("nonempty");
    write_file(&nonempty.join("existing.txt"), "keep");
    let err = relocate::relocate(&data, &home, &nonempty.display().to_string()).unwrap_err();
    assert!(err.contains("非空"), "{err}");
    assert_eq!(effective_root(&data, &home), old_root);

    let target = base.join("new-memory");
    fs::create_dir_all(&target).unwrap();
    let outcome = relocate::relocate(&data, &home, &target.display().to_string()).unwrap();
    assert_eq!(outcome.copied_files, 4);
    assert_eq!(effective_root(&data, &home), target);
    // Target has every file including bots/, and old_root is preserved intact.
    assert_eq!(
        fs::read_to_string(target.join("bots/steward/logs/2026-12.md")).unwrap(),
        "日志\n"
    );
    assert!(old_root.join("profile.md").is_file());
    assert!(old_root.join("bots/steward/PROFILE.md").is_file());
}

#[test]
fn http_memory_endpoints_sync_switches_permissions_and_rules_without_touching_host_home() {
    let (_temp, mut hosts) = fixture_hosts();
    let home = hosts.context.home.clone();
    let data = hosts.context.data.clone();
    let mem_root = home.join(".agentnave-bots");
    write_file(&mem_root.join("profile.md"), "- [stated] 测试用户\n");

    // Set up fake claude, grok, codex, zcode CLIs & connect them.
    for (bin, id) in [
        ("claude", "claude"),
        ("grok", "grok"),
        ("codex", "codex"),
        ("zcode", "zcode"),
    ] {
        let exe = hosts.context.search[0].join(bin);
        executable_file(&exe, "#!/bin/sh\nexit 0\n");
        let res = hosts.action("connect", &json!({"id": id})).unwrap();
        assert_eq!(res["ok"], true, "{res}");
    }
    let mut watcher = Watcher::new(&data, &home);
    watcher.startup_sync();
    crate::hosts::sync_orchestration(&data, &hosts, &[]);

    let reader = Reader::new(data.clone());
    reader.use_hosts(hosts);

    // memory.apps persisted with defaults (claude, grok, codex on; zcode off).
    let settings = crate::settings::read(&data).unwrap().unwrap();
    assert_eq!(
        settings["memory"]["apps"],
        json!({"claude": true, "grok": true, "codex": true, "zcode": false})
    );
    // Claude & Codex gained write permissions, Claude & Codex rules gained memory block, ZCode did not.
    let claude_settings: Value =
        serde_json::from_str(&fs::read_to_string(home.join(".claude/settings.json")).unwrap())
            .unwrap();
    assert_eq!(
        claude_settings["permissions"]["additionalDirectories"],
        json!([mem_root.display().to_string()])
    );
    let codex_toml: toml::Table = fs::read_to_string(home.join(".codex/config.toml"))
        .unwrap()
        .parse()
        .unwrap();
    assert_eq!(
        codex_toml["sandbox_workspace_write"]["writable_roots"],
        toml::Value::Array(vec![toml::Value::String(mem_root.display().to_string())])
    );
    assert!(
        fs::read_to_string(home.join(".claude/CLAUDE.md"))
            .unwrap()
            .contains(crate::rules::MEMORY_START)
    );
    assert!(!home.join(".zcode/AGENTS.md").exists());

    // GET /app/memory groups Claude + Grok as one toggle.
    let get_resp = reader.request("GET", "/app/memory", None, b"");
    assert_eq!(get_resp.status, 200);
    let body: Value = serde_json::from_slice(&get_resp.body).unwrap();
    let bosses = body["bosses"].as_array().unwrap();
    let claude_group = bosses
        .iter()
        .find(|boss| {
            boss["keys"]
                .as_array()
                .is_some_and(|k| k.iter().any(|v| v == "claude"))
        })
        .unwrap();
    assert_eq!(claude_group["keys"], json!(["claude", "grok"]));
    assert_eq!(claude_group["enabled"], true);

    // GET /app/memory/l0 is read-only: the memory root and the L0 text computed for it now.
    let l0_resp = reader.request("GET", "/app/memory/l0", None, b"");
    assert_eq!(l0_resp.status, 200);
    let l0: Value = serde_json::from_slice(&l0_resp.body).unwrap();
    assert_eq!(l0["root"], mem_root.display().to_string());
    assert!(l0["text"].as_str().unwrap().contains("测试用户"));
    assert_eq!(
        reader
            .request("POST", "/app/memory/l0", Some("1"), b"{}")
            .status,
        405
    );

    // Relocate via POST /app/memory/relocate updates rules, L0, and Claude/Codex permissions.
    let target = home.join("relocated-memory");
    fs::create_dir_all(&target).unwrap();
    let reloc_resp = reader.request(
        "POST",
        "/app/memory/relocate",
        Some("1"),
        serde_json::to_vec(&json!({"target": target.display().to_string()}))
            .unwrap()
            .as_slice(),
    );
    assert_eq!(reloc_resp.status, 200);
    let claude_after: Value =
        serde_json::from_str(&fs::read_to_string(home.join(".claude/settings.json")).unwrap())
            .unwrap();
    assert_eq!(
        claude_after["permissions"]["additionalDirectories"],
        json!([target.display().to_string()])
    );
    let codex_after: toml::Table = fs::read_to_string(home.join(".codex/config.toml"))
        .unwrap()
        .parse()
        .unwrap();
    assert_eq!(
        codex_after["sandbox_workspace_write"]["writable_roots"],
        toml::Value::Array(vec![toml::Value::String(target.display().to_string())])
    );
    assert!(
        fs::read_to_string(home.join(".claude/CLAUDE.md"))
            .unwrap()
            .contains(&format!("记忆根：{}", target.display()))
    );

    // Disabling Claude+Grok removes Claude memory block & Claude write permission.
    let off_payload = serde_json::to_vec(&json!({
        "version": 1,
        "memory": {
            "root": target.display().to_string(),
            "apps": {"claude": false, "grok": false, "codex": true, "zcode": false}
        }
    }))
    .unwrap();
    let save_resp = reader.request("POST", "/app/settings", Some("1"), &off_payload);
    assert_eq!(save_resp.status, 200);
    let claude_disabled: Value =
        serde_json::from_str(&fs::read_to_string(home.join(".claude/settings.json")).unwrap())
            .unwrap();
    assert!(claude_disabled.get("permissions").is_none());
    assert!(!home.join(".claude/CLAUDE.md").exists());
    // Codex stayed enabled.
    assert!(
        fs::read_to_string(home.join(".codex/AGENTS.md"))
            .unwrap()
            .contains(crate::rules::MEMORY_START)
    );
}

#[test]
fn clean_accounts_carry_memory_block_and_write_access_only_while_a_bot_uses_them() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().canonicalize().unwrap();
    let (home, data) = (base.join("home"), base.join("data"));
    let mem_root = home.join(".agentnave-bots");
    write_file(&mem_root.join("profile.md"), "- [stated] 测试用户\n");
    let accounts = home.join(".agentnave-accounts");
    let (claude, codex, agy, idle) = (
        accounts.join("claude/c1"),
        accounts.join("codex/c2"),
        accounts.join("antigravity/c3"),
        accounts.join("claude/c4"),
    );
    // Codex reads AGENTS.override.md first when it exists; the idle account kept an old block.
    write_file(&codex.join("AGENTS.override.md"), "own override\n");
    write_file(&codex.join("AGENTS.md"), "own rules\n");
    fs::create_dir_all(&agy).unwrap();
    write_file(
        &idle.join("CLAUDE.md"),
        &format!(
            "mine\n\n{}\nold\n{}\n",
            crate::rules::MEMORY_START,
            crate::rules::MEMORY_END
        ),
    );
    write_file(
        &idle.join("settings.json"),
        &json!({"permissions": {"additionalDirectories": [mem_root]}}).to_string(),
    );
    fs::create_dir_all(&claude).unwrap();
    let row = |id: &str, provider: &str, dir: &Path| json!({"id": id, "provider": provider, "label": id, "dir": dir, "managed": true, "kind": "clean"});
    write_file(
        &data.join("accounts.json"),
        &json!({"version": 1, "accounts": [
            row("c1", "claude", &claude), row("c2", "codex", &codex),
            row("c3", "antigravity", &agy), row("c4", "claude", &idle),
        ]})
        .to_string(),
    );
    let bot = |id: &str, provider: &str, account: &str| json!({"id": id, "description": id, "provider": provider, "account": account, "model": "m"});
    let bots = |list: Vec<Value>| {
        write_file(
            &data.join("bots.json"),
            &json!({"version": 1, "bots": list}).to_string(),
        )
    };
    bots(vec![
        bot("one", "claude", "c1"),
        bot("two", "codex", "c2"),
        bot("three", "antigravity", "c3"),
    ]);

    assert_eq!(clean::sync(&data, &home, &[]), Vec::<Value>::new());
    let claude_md = fs::read_to_string(claude.join("CLAUDE.md")).unwrap();
    assert!(claude_md.contains(crate::rules::MEMORY_START) && claude_md.contains("测试用户"));
    assert!(!claude_md.contains("<!-- AGENTNAVE:START -->"));
    let settings = |dir: &Path| -> Value {
        serde_json::from_str(&fs::read_to_string(dir.join("settings.json")).unwrap()).unwrap()
    };
    assert_eq!(
        settings(&claude)["permissions"]["additionalDirectories"],
        json!([mem_root])
    );
    assert!(
        fs::read_to_string(codex.join("AGENTS.override.md"))
            .unwrap()
            .contains("测试用户")
    );
    assert_eq!(
        fs::read_to_string(codex.join("AGENTS.md")).unwrap(),
        "own rules\n"
    );
    let codex_toml: toml::Table = fs::read_to_string(codex.join("config.toml"))
        .unwrap()
        .parse()
        .unwrap();
    assert_eq!(
        codex_toml["sandbox_workspace_write"]["writable_roots"],
        toml::Value::Array(vec![toml::Value::String(mem_root.display().to_string())])
    );
    // Antigravity runs with the account folder as HOME: `<dir>/.gemini/AGENTS.md`, no settings.
    assert!(
        fs::read_to_string(agy.join(".gemini/AGENTS.md"))
            .unwrap()
            .contains("测试用户")
    );
    assert!(!accounts.join("antigravity/.gemini").exists());
    assert_eq!(
        fs::read_to_string(idle.join("CLAUDE.md")).unwrap(),
        "mine\n"
    );
    assert!(settings(&idle).get("permissions").is_none());

    // The Bot leaves c1: its block and write access go; removing c2 clears it before unbinding.
    bots(vec![
        bot("two", "codex", "c2"),
        bot("three", "antigravity", "c3"),
    ]);
    assert_eq!(clean::sync(&data, &home, &[]), Vec::<Value>::new());
    assert!(!claude.join("CLAUDE.md").exists());
    assert!(settings(&claude).get("permissions").is_none());
    let c2 = crate::accounts::read(&data)
        .unwrap()
        .into_iter()
        .find(|account| account.id == "c2")
        .unwrap();
    assert_eq!(clean::clear_account(&c2, &data, &home), Vec::<Value>::new());
    assert_eq!(
        fs::read_to_string(codex.join("AGENTS.override.md")).unwrap(),
        "own override\n"
    );
    assert!(
        !fs::read_to_string(codex.join("config.toml"))
            .unwrap_or_default()
            .contains("writable_roots")
    );
}
