use super::*;
use crate::bots::{BotConfig, BotsFile};
use std::collections::BTreeSet;
use std::path::PathBuf;

#[test]
fn proposal_and_mcp_errors_are_english_in_en_mode() {
    let root = tempfile::tempdir().unwrap();
    crate::preferences::general::with_test_language("en", || {
        let (status, message) = proposals::reject_proposal(root.path(), &json!({})).unwrap_err();
        assert_eq!(status, 400);
        assert_eq!(message, "A valid proposal ID is required");
        let (status, message) =
            test_mcp::test_stdio_mcp(root.path(), &json!({"id":"unknown"})).unwrap_err();
        assert_eq!(status, 404);
        assert_eq!(message, "MCP server not found");
        assert!(message.is_ascii(), "{message}");
    });
}

fn prop_sha(data: &Path, id: &str) -> String {
    sha256_hex(&fs::read(data.join("library-proposals").join(format!("{id}.json"))).unwrap())
}

fn fixture(name: &str) -> Value {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../tests/fixtures/app-files/library")
        .join(name);
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}

#[test]
fn golden_library_fixtures_match_python_contract() {
    for name in ["valid-library.json", "valid-empty-library.json"] {
        let file: LibraryFile = serde_json::from_value(fixture(name)).unwrap();
        assert!(validate_library(&file).is_ok(), "{name}");
    }
    for name in [
        "invalid-duplicate-skill-path.json",
        "invalid-reserved-mcp.json",
        "invalid-self-mcp.json",
        "invalid-self-mcp-args.json",
        "invalid-secret-overlap.json",
        "invalid-unknown-bot-mcp-map.json",
    ] {
        let file: LibraryFile = serde_json::from_value(fixture(name)).unwrap();
        assert!(validate_library(&file).is_err(), "{name}");
    }
    let keys: LibraryKeysFile = serde_json::from_value(fixture("valid-library-keys.json")).unwrap();
    assert!(validate_keys(&keys).is_ok());

    for (name, valid) in [
        ("valid-proposal.json", true),
        ("valid-new-bot-proposal.json", true),
        ("invalid-empty-proposal.json", false),
        ("invalid-new-bot-id-proposal.json", false),
    ] {
        let proposal: LibraryProposal = serde_json::from_value(fixture(name)).unwrap();
        assert_eq!(validate_proposal(&proposal).is_ok(), valid, "{name}");
    }
}

#[test]
fn valid_text_counts_unicode_characters_not_bytes() {
    // 100 Chinese characters = 300 UTF-8 bytes, must pass the 120-char name limit.
    let chinese_100: String = "测".repeat(100);
    assert!(valid_text(&chinese_100, 120, true));
    let chinese_121: String = "测".repeat(121);
    assert!(!valid_text(&chinese_121, 120, true));
}

#[test]
fn scan_skill_folder_returns_relative_paths_and_frontmatter() {
    let tmp = tempfile::tempdir().unwrap();
    let skills_root = tmp.path().join("skills");
    fs::create_dir_all(skills_root.join("chatcut-edit")).unwrap();
    fs::write(
        skills_root.join("chatcut-edit/SKILL.md"),
        "---\nname: ChatCut 剪辑\ndescription: 自动剪辑视频\n---\n# Body\n",
    )
    .unwrap();
    fs::create_dir_all(skills_root.join("中文技能")).unwrap();
    fs::write(
        skills_root.join("中文技能/SKILL.md"),
        "---\nname: 中文技能\n---\nBody",
    )
    .unwrap();
    fs::create_dir_all(skills_root.join(".hidden")).unwrap();
    fs::write(skills_root.join(".hidden/SKILL.md"), "# ignored").unwrap();

    let empty = LibraryFile {
        version: 1,
        skills: vec![],
        mcps: vec![],
        bot_mcps: BTreeMap::new(),
    };
    let found = scan::scan_skill_folder(&skills_root, &empty);
    assert_eq!(found.len(), 2);

    let chatcut = found
        .iter()
        .find(|item| item["path"] == "chatcut-edit/SKILL.md")
        .expect("chatcut skill");
    assert_eq!(chatcut["suggested_id"], "chatcut-edit");
    assert_eq!(chatcut["name"], "ChatCut 剪辑");
    assert_eq!(chatcut["description"], "自动剪辑视频");
    assert_eq!(chatcut["already_in_library"], false);

    let zh = found
        .iter()
        .find(|item| item["path"] == "中文技能/SKILL.md")
        .expect("zh skill");
    assert!(valid_id(zh["suggested_id"].as_str().unwrap()));
}

fn default_places(home: &Path, data: &Path) -> Vec<inventory::Place> {
    crate::hosts::read_default_host_mcps(home, data)
        .into_iter()
        .map(|found| inventory::Place {
            provider: found.host_id.clone(),
            account: None,
            found,
        })
        .collect()
}

fn named<'a>(items: &'a Value, name: &str) -> &'a Value {
    items
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["name"].as_str().unwrap().eq_ignore_ascii_case(name))
        .unwrap_or_else(|| panic!("{name} not in {items}"))
}

#[test]
fn inventory_lists_mcps_by_name_and_env_keys_only() {
    let tmp = tempfile::tempdir().unwrap();
    let base = fs::canonicalize(tmp.path()).unwrap();
    let home = base.join("home");
    let data = base.join("data");
    fs::create_dir_all(home.join(".claude")).unwrap();
    fs::create_dir_all(home.join(".codex")).unwrap();
    fs::create_dir_all(home.join(".zcode/cli")).unwrap();
    fs::create_dir_all(home.join(".hermes")).unwrap();
    fs::create_dir_all(&data).unwrap();

    fs::write(
        home.join(".claude.json"),
        serde_json::to_string(&json!({
            "mcpServers": {
                "agentnave": { "command": "agentnave-mcp" },
                "self_py": { "command": "python3", "args": ["-m", "agentnave.mcp_server"] },
                "chatcut": {
                    "command": "npx",
                    "args": ["-y", "@chatcut/mcp"],
                    "env": {
                        "CHATCUT_MODE": "local",
                        "CHATCUT_API_KEY": "sk-super-secret-value-9999"
                    }
                },
                "remote_docs": {
                    "type": "sse",
                    "url": "https://example.com/mcp"
                }
            }
        }))
        .unwrap(),
    )
    .unwrap();
    fs::write(
        home.join(".codex/config.toml"),
        "[mcp_servers.sqlite_local]\ncommand = \"uvx\"\nargs = [\"mcp-server-sqlite\"]\n",
    )
    .unwrap();
    fs::write(
        home.join(".zcode/cli/config.json"),
        r#"{"mcp":{"servers":{"z_tool":{"command":"z-mcp","args":["--stdio"]}}}}"#,
    )
    .unwrap();
    fs::write(
        home.join(".hermes/config.yaml"),
        "mcp_servers:\n  hermes_tool:\n    command: \"h-mcp\"\n    args:\n      - \"--run\"\n",
    )
    .unwrap();

    let hosts = crate::hosts::read_default_host_mcps(&home, &data);
    let list = inventory::build(&home, &default_places(&home, &data), &[]);
    let text = list.to_string();
    // Only names: no command, argument, URL or value of any server.
    for hidden in [
        "sk-super-secret-value-9999",
        "\"local\"",
        "npx",
        "@chatcut/mcp",
        "https://example.com/mcp",
        "uvx",
    ] {
        assert!(!text.contains(hidden), "{hidden} in {text}");
    }
    let mcps = &list["mcps"];
    let chatcut = named(mcps, "chatcut");
    assert_eq!(chatcut["versions"][0]["transport"], "stdio");
    assert_eq!(
        chatcut["versions"][0]["env_keys"],
        json!(["CHATCUT_API_KEY", "CHATCUT_MODE"])
    );
    assert_eq!(chatcut["versions"][0]["in"], json!(["claude"]));
    // Each CLI's files are named once, by its label.
    assert_eq!(
        list["places"]["claude"]["mcp_config"],
        home.join(".claude.json").display().to_string()
    );
    assert!(
        !mcps
            .as_array()
            .unwrap()
            .iter()
            .any(|m| m["name"] == "agentnave" || m["name"] == "self_py")
    );
    assert_eq!(
        named(mcps, "remote_docs")["versions"][0]["transport"],
        "sse"
    );
    assert_eq!(
        named(mcps, "hermes_tool")["versions"][0]["in"],
        json!(["hermes"])
    );
    assert_eq!(named(mcps, "z_tool")["versions"][0]["in"], json!(["zcode"]));
    assert_eq!(list["version"], 1);

    let names = scan::native_mcp_names(&hosts);
    assert!(names.contains(&"chatcut".to_owned()));
    assert!(names.contains(&"sqlite_local".to_owned()));
    assert!(names.contains(&"z_tool".to_owned()));
    assert!(names.contains(&"hermes_tool".to_owned()));
    assert!(!names.contains(&"agentnave".to_owned()));
}

#[test]
fn proposal_confirm_upserts_validates_conflict_and_reject_deletes() {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("data");
    let bots_root = tmp.path().join("bots");
    let skills_root = tmp.path().join("skills");
    fs::create_dir_all(&data).unwrap();
    fs::create_dir_all(bots_root.join("video")).unwrap();
    fs::create_dir_all(skills_root.join("cut")).unwrap();
    fs::write(skills_root.join("cut/SKILL.md"), "# cut").unwrap();

    let bots_file = BotsFile {
        version: 3,
        root: Some(bots_root.display().to_string()),
        steward_enabled: false,
        bots: vec![BotConfig {
            id: "video".into(),
            name: Some("视频剪辑师".into()),
            description: "剪辑视频".into(),
            provider: None,
            account: None,
            acp_profile: None,
            model: None,
            effort: None,
            fast: false,
            fallbacks: vec![],
            retired_memory: None,
            legacy_dir: None,
            profile_limit_bytes: None,
            log_window_bytes: None,
            references: vec![],
            skills: vec![],
            team: vec![],
        }],
    };
    crate::bots::store::save_bots_doc(&data, &bots_file).unwrap();

    let proposals_dir = data.join("library-proposals");
    fs::create_dir_all(&proposals_dir).unwrap();

    let prop_path = proposals_dir.join("prop-1.json");
    let proposal = LibraryProposal {
        version: 1,
        id: "prop-1".into(),
        created_at: "2026-12-20T00:00:00Z".into(),
        source_host: "claude".into(),
        summary: "添加 ChatCut 技能与 MCP".into(),
        base_sha256: String::new(),
        skills: vec![LibrarySkill {
            id: "cut".into(),
            name: "剪辑技能".into(),
            description: "用于视频剪辑".into(),
            root: skills_root.display().to_string(),
            path: "cut/SKILL.md".into(),
        }],
        mcps: vec![LibraryMcp {
            id: "chatcut".into(),
            name: "ChatCut".into(),
            description: String::new(),
            command: "npx".into(),
            args: vec!["-y".into(), "@chatcut/mcp".into()],
            env: BTreeMap::new(),
            secret_env_keys: vec!["CHATCUT_API_KEY".into()],
            cwd: None,
            source_host: None,
        }],
        bot_assignments: vec![ProposalBotAssignment {
            bot: "video".into(),
            add_skills: vec!["cut".into()],
            remove_skills: vec![],
            add_mcps: vec!["chatcut".into()],
            remove_mcps: vec![],
        }],
        new_bots: vec![],
    };
    fs::write(&prop_path, serde_json::to_vec(&proposal).unwrap()).unwrap();

    let res = proposals::confirm_proposal(
        &data,
        tmp.path(),
        &json!({
            "id": "prop-1",
            "proposal_sha256": prop_sha(&data, "prop-1"),
            "secret_values": { "chatcut": { "CHATCUT_API_KEY": "sk-confirm-secret" } }
        }),
        None,
    )
    .unwrap();
    assert_eq!(res["ok"], true);
    assert!(!prop_path.exists());

    let lib = read_library(&data).unwrap();
    assert_eq!(lib.skills.len(), 1);
    assert_eq!(lib.mcps.len(), 1);
    assert_eq!(lib.bot_mcps["video"], vec!["chatcut"]);
    let keys = read_keys(&data).unwrap();
    assert_eq!(keys.mcps["chatcut"]["CHATCUT_API_KEY"], "sk-confirm-secret");
    let updated_bots = crate::bots::store::read_bots(&data).unwrap();
    assert_eq!(updated_bots.bots[0].skills.len(), 1);
    assert_eq!(updated_bots.bots[0].skills[0].path, "cut/SKILL.md");

    // Stale base_sha256 must return 409 conflict and leave proposal untouched.
    let stale_path = proposals_dir.join("prop-stale.json");
    let mut stale = proposal.clone();
    stale.id = "prop-stale".into();
    stale.base_sha256 = "0".repeat(64);
    fs::write(&stale_path, serde_json::to_vec(&stale).unwrap()).unwrap();
    let conflict = proposals::confirm_proposal(
        &data,
        tmp.path(),
        &json!({ "id": "prop-stale", "proposal_sha256": prop_sha(&data, "prop-stale") }),
        None,
    )
    .unwrap_err();
    assert_eq!(conflict.0, 409);
    assert!(stale_path.exists());

    // Reject removes the proposal cleanly.
    proposals::reject_proposal(&data, &json!({ "id": "prop-stale" })).unwrap();
    assert!(!stale_path.exists());

    // Confirming an update proposal with remove_skills removes by skill_id -> (root, path).
    let cur_sha = read_library_sha(&data).unwrap();
    let remove_prop = LibraryProposal {
        version: 1,
        id: "prop-rm".into(),
        created_at: "2026-12-20T00:01:00Z".into(),
        source_host: "claude".into(),
        summary: "移除绑定并更新名称".into(),
        base_sha256: cur_sha,
        skills: vec![LibrarySkill {
            id: "cut".into(),
            name: "剪辑技能 v2".into(),
            description: String::new(),
            root: skills_root.display().to_string(),
            path: "cut/SKILL.md".into(),
        }],
        mcps: vec![],
        bot_assignments: vec![ProposalBotAssignment {
            bot: "video".into(),
            add_skills: vec![],
            remove_skills: vec!["cut".into()],
            add_mcps: vec![],
            remove_mcps: vec!["chatcut".into()],
        }],
        new_bots: vec![],
    };
    fs::write(
        proposals_dir.join("prop-rm.json"),
        serde_json::to_vec(&remove_prop).unwrap(),
    )
    .unwrap();
    proposals::confirm_proposal(
        &data,
        tmp.path(),
        &json!({ "id": "prop-rm", "proposal_sha256": prop_sha(&data, "prop-rm") }),
        None,
    )
    .unwrap();
    let after_lib = read_library(&data).unwrap();
    assert_eq!(after_lib.skills.len(), 1);
    assert_eq!(after_lib.skills[0].name, "剪辑技能 v2");
    assert!(!after_lib.bot_mcps.contains_key("video"));
    let after_bots = crate::bots::store::read_bots(&data).unwrap();
    assert!(after_bots.bots[0].skills.is_empty());
}

#[test]
fn test_stdio_mcp_handshakes_and_warns_on_many_tools() {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("data");
    fs::create_dir_all(&data).unwrap();

    let python = if cfg!(windows) { "python" } else { "python3" };
    let script = r#"
import json, os, sys
for line in sys.stdin:
    msg = json.loads(line)
    m = msg.get("method")
    if m == "initialize":
        print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":{"protocolVersion":"2024-11-05","capabilities":{},"serverInfo":{"name":"fake","version":"1"}}}), flush=True)
    elif m == "tools/list":
        assert os.environ.get("TEST_SECRET") == "top-secret-val"
        tools = [{"name": f"t{i}"} for i in range(31)]
        print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":{"tools": tools}}), flush=True)
"#;
    let lib = LibraryFile {
        version: 1,
        skills: vec![],
        mcps: vec![LibraryMcp {
            id: "fake".into(),
            name: "Fake".into(),
            description: String::new(),
            command: python.into(),
            args: vec!["-u".into(), "-c".into(), script.into()],
            env: BTreeMap::new(),
            secret_env_keys: vec!["TEST_SECRET".into()],
            cwd: None,
            source_host: None,
        }],
        bot_mcps: BTreeMap::new(),
    };
    save_library(&data, &lib).unwrap();
    let mut keys = LibraryKeysFile {
        version: 1,
        mcps: BTreeMap::new(),
    };
    keys.mcps
        .entry("fake".into())
        .or_default()
        .insert("TEST_SECRET".into(), "top-secret-val".into());
    save_keys(&data, &keys).unwrap();

    let result = test_mcp::test_stdio_mcp(&data, &json!({ "id": "fake" })).unwrap();
    assert_eq!(result["ok"], true);
    assert_eq!(result["tool_count"], 31);
    assert!(result["warning"].is_string());
    assert!(!result.to_string().contains("top-secret-val"));
}

#[test]
fn test_stdio_mcp_redacts_secret_in_error_and_does_not_hang_on_grandchild() {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("data");
    fs::create_dir_all(&data).unwrap();

    let python = if cfg!(windows) { "python" } else { "python3" };
    let script = r#"
import json, os, subprocess, sys
# Spawn a sleeping grandchild that inherits stdout, then return an error echoing the secret.
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
line = sys.stdin.readline()
msg = json.loads(line)
secret = os.environ.get("TEST_SECRET", "")
print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"error":{"code":-32000,"message":f"bad token {secret}"}}), flush=True)
"#;
    let lib = LibraryFile {
        version: 1,
        skills: vec![],
        mcps: vec![LibraryMcp {
            id: "leaky".into(),
            name: "Leaky".into(),
            description: String::new(),
            command: python.into(),
            args: vec!["-u".into(), "-c".into(), script.into()],
            env: BTreeMap::new(),
            secret_env_keys: vec!["TEST_SECRET".into()],
            cwd: None,
            source_host: None,
        }],
        bot_mcps: BTreeMap::new(),
    };
    save_library(&data, &lib).unwrap();
    let mut keys = LibraryKeysFile {
        version: 1,
        mcps: BTreeMap::new(),
    };
    keys.mcps
        .entry("leaky".into())
        .or_default()
        .insert("TEST_SECRET".into(), "super-secret-leak-123".into());
    save_keys(&data, &keys).unwrap();

    let started = std::time::Instant::now();
    let result = test_mcp::test_stdio_mcp(&data, &json!({ "id": "leaky" })).unwrap();
    assert!(
        started.elapsed() < std::time::Duration::from_secs(5),
        "test_stdio_mcp must not hang waiting on grandchild stdout"
    );
    assert_eq!(result["ok"], false);
    let err = result["error"].as_str().unwrap_or("");
    assert!(
        !err.contains("super-secret-leak-123"),
        "secret leaked: {err}"
    );
    assert!(
        err.contains("[REDACTED]"),
        "expected redaction marker: {err}"
    );
}

#[test]
fn confirming_a_new_specialist_saves_it_whole_or_not_at_all() {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("data");
    let bots_root = tmp.path().join("bots");
    let skills_root = tmp.path().join("skills");
    fs::create_dir_all(data.join("library-proposals")).unwrap();
    fs::create_dir_all(&bots_root).unwrap();
    fs::create_dir_all(skills_root.join("cut")).unwrap();
    fs::write(skills_root.join("cut/SKILL.md"), "# cut").unwrap();
    let bots_doc = json!({
        "version": 3, "root": bots_root.display().to_string(), "steward_enabled": false,
        "bots": [{"id": "coder", "description": "写代码"}]
    });
    fs::write(data.join("bots.json"), bots_doc.to_string()).unwrap();
    let new_bot = |id: &str, account: Option<&str>| {
        json!({"id": id, "name": "视频制作师", "description": "做宣传片", "persona": "先交脚本",
            "provider": "claude", "account": account, "model": "opus", "effort": "high"})
    };
    let propose = |new_bots: Value| {
        let proposal = json!({
            "version": 1, "id": "prop-new", "created_at": "2026-12-25T00:00:00Z",
            "source_host": "claude", "summary": "新建员工",
            "base_sha256": read_library_sha(&data).unwrap(),
            "skills": [{"id": "cut", "name": "剪辑", "root": skills_root.display().to_string(),
                "path": "cut/SKILL.md"}],
            "mcps": [{"id": "chatcut", "name": "ChatCut", "command": "node",
                "secret_env_keys": ["TOKEN"]}],
            "bot_assignments": [
                {"bot": "maker", "add_skills": ["cut"], "add_mcps": ["chatcut"]},
                {"bot": "coder", "add_skills": ["cut"]}
            ],
            "new_bots": new_bots
        });
        fs::write(
            data.join("library-proposals/prop-new.json"),
            proposal.to_string(),
        )
        .unwrap();
        let payload = json!({
            "id": "prop-new",
            "proposal_sha256": prop_sha(&data, "prop-new"),
            "secret_values": {"chatcut": {"TOKEN": "sk"}}
        });
        proposals::confirm_proposal(&data, tmp.path(), &payload, None)
    };
    let before = fs::read(data.join("bots.json")).unwrap();
    let untouched = || {
        assert_eq!(fs::read(data.join("bots.json")).unwrap(), before);
        assert!(!bots_root.join("maker").exists());
        assert!(!data.join("library.json").exists());
        assert!(!data.join("library-keys.json").exists());
        assert!(!data.join("members.json").exists());
        assert!(data.join("library-proposals/prop-new.json").exists());
    };

    // The second one names an account nobody registered: the first one is undone with it.
    let err = propose(json!([
        new_bot("maker", None),
        new_bot("late", Some("gone"))
    ]))
    .unwrap_err();
    assert_eq!(err.0, 400, "{}", err.1);
    untouched();
    assert!(!bots_root.join("late").exists());
    // An ID in use is refused before anything is written.
    let err = propose(json!([new_bot("maker", None), new_bot("coder", None)])).unwrap_err();
    assert_eq!(err.0, 409, "{}", err.1);
    untouched();

    // A folder kept from an earlier specialist survives a failed confirmation with its persona.
    fs::create_dir_all(bots_root.join("maker")).unwrap();
    fs::write(bots_root.join("maker/PERSONA.md"), "旧人设").unwrap();
    propose(json!([
        new_bot("maker", None),
        new_bot("late", Some("gone"))
    ]))
    .unwrap_err();
    assert_eq!(
        fs::read_to_string(bots_root.join("maker/PERSONA.md")).unwrap(),
        "旧人设"
    );

    // A library.json write failure after saving keys, editing coder, and creating maker rolls back all writes.
    let mut lib_fail_bot = new_bot("maker", None);
    lib_fail_bot["fast"] = json!(true);
    let lib_fail_proposal = json!({
        "version": 1, "id": "prop-lib-rollback", "created_at": "2026-12-25T00:00:00Z",
        "source_host": "claude", "summary": "新建员工库写失败回滚",
        "base_sha256": read_library_sha(&data).unwrap(),
        "skills": [{"id": "cut", "name": "剪辑", "root": skills_root.display().to_string(),
            "path": "cut/SKILL.md"}],
        "mcps": [{"id": "chatcut", "name": "ChatCut", "command": "node",
            "secret_env_keys": ["TOKEN"]}],
        "bot_assignments": [
            {"bot": "maker", "add_skills": ["cut"], "add_mcps": ["chatcut"]},
            {"bot": "coder", "add_skills": ["cut"]}
        ],
        "new_bots": [lib_fail_bot]
    });
    fs::write(
        data.join("library-proposals/prop-lib-rollback.json"),
        lib_fail_proposal.to_string(),
    )
    .unwrap();
    let err = proposals::confirm_proposal_with(
        &data,
        tmp.path(),
        &json!({
            "id": "prop-lib-rollback",
            "proposal_sha256": prop_sha(&data, "prop-lib-rollback"),
            "secret_values": {"chatcut": {"TOKEN": "sk"}}
        }),
        None,
        save_keys,
        |_, _| Err("模拟库写入失败".into()),
    )
    .unwrap_err();
    assert_eq!(err.0, 409);
    assert_eq!(fs::read(data.join("bots.json")).unwrap(), before);
    assert_eq!(
        fs::read_to_string(bots_root.join("maker/PERSONA.md")).unwrap(),
        "旧人设"
    );
    assert!(!data.join("library.json").exists());
    assert!(!data.join("library-keys.json").exists());
    assert!(!data.join("members.json").exists());
    assert!(
        data.join("library-proposals/prop-lib-rollback.json")
            .exists()
    );

    let mut fast_maker = new_bot("maker", None);
    fast_maker["fast"] = json!(true);
    let ok_res = propose(json!([fast_maker])).unwrap();
    // R3: absent members.json is initialized with the new specialist's model and returned.
    assert!(ok_res["members_document"]["clis"]["claude"]["models"]["opus"].is_object());
    let created_members: Value =
        serde_json::from_slice(&fs::read(data.join("members.json")).unwrap()).unwrap();
    assert!(created_members["clis"]["claude"]["models"]["opus"].is_object());
    let file = crate::bots::store::read_bots(&data).unwrap();
    let maker = file.bots.iter().find(|b| b.id == "maker").unwrap();
    assert_eq!(maker.name.as_deref(), Some("视频制作师"));
    assert_eq!(maker.model.as_deref(), Some("opus"));
    assert_eq!(maker.effort.as_deref(), Some("high"));
    assert!(maker.fast);
    assert_eq!(maker.skills[0].path, "cut/SKILL.md");
    let coder = file.bots.iter().find(|b| b.id == "coder").unwrap();
    assert_eq!(coder.skills.len(), 1);
    assert_eq!(
        fs::read_to_string(bots_root.join("maker/PERSONA.md")).unwrap(),
        "先交脚本"
    );
    let library = read_library(&data).unwrap();
    assert_eq!(library.bot_mcps["maker"], ["chatcut"]);
    assert_eq!(read_keys(&data).unwrap().mcps["chatcut"]["TOKEN"], "sk");
    assert!(!data.join("library-proposals/prop-new.json").exists());
}

#[test]
fn proposal_validation_and_confirm_protect_symlinks_members_sha_and_remove_failure() {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("data");
    let bots_root = tmp.path().join("bots");
    let skills_root = tmp.path().join("skills");
    fs::create_dir_all(data.join("library-proposals")).unwrap();
    fs::create_dir_all(&bots_root).unwrap();
    fs::create_dir_all(skills_root.join("cut")).unwrap();
    fs::write(skills_root.join("cut/SKILL.md"), "# cut").unwrap();
    let bots_doc = json!({
        "version": 3, "root": bots_root.display().to_string(), "steward_enabled": false,
        "bots": [{"id": "coder", "description": "写代码"}]
    });
    fs::write(data.join("bots.json"), bots_doc.to_string()).unwrap();

    // V-05: invalid seat shapes (null fallback, empty provider/model) fail validate_proposal
    // and are omitted from pending_proposals.
    for bad_bot in [
        json!({"id": "bad-fb", "name": "坏备选", "description": "desc", "provider": "claude", "model": "opus", "fallbacks": [null]}),
        json!({"id": "empty-seat", "name": "空工位", "description": "desc", "provider": "", "model": ""}),
    ] {
        let bad_prop = json!({
            "version": 1, "id": "prop-bad", "created_at": "2026-12-25T00:00:00Z",
            "source_host": "claude", "summary": "非法工位", "base_sha256": "",
            "new_bots": [bad_bot]
        });
        let parsed: LibraryProposal = serde_json::from_value(bad_prop.clone()).unwrap();
        assert!(validate_proposal(&parsed).is_err());
        fs::write(
            data.join("library-proposals/prop-bad.json"),
            bad_prop.to_string(),
        )
        .unwrap();
        assert!(pending_proposals(&data).is_empty());
        let err = proposals::confirm_proposal(
            &data,
            tmp.path(),
            &json!({"id": "prop-bad", "proposal_sha256": prop_sha(&data, "prop-bad")}),
            None,
        )
        .unwrap_err();
        assert_eq!(err.0, 400);
        fs::remove_file(data.join("library-proposals/prop-bad.json")).unwrap();
    }

    // E-01 / R5: filename != proposal.id is hidden from pending_proposals and rejected on confirm;
    // missing/null/mismatched proposal_sha256 is rejected with 400/409.
    let valid_bot = json!({
        "id": "maker", "name": "视频制作师", "description": "做宣传片", "persona": "先交脚本",
        "provider": "claude", "model": "haiku", "effort": "high",
        "fallbacks": [{"provider": "codex", "model": "gpt-6.1-sol", "effort": "medium"}]
    });
    let mismatch_prop = json!({
        "version": 1, "id": "other-id", "created_at": "2026-12-25T00:00:00Z",
        "source_host": "claude", "summary": "ID 不一致", "base_sha256": "",
        "new_bots": [valid_bot]
    });
    fs::write(
        data.join("library-proposals/prop-mismatch.json"),
        mismatch_prop.to_string(),
    )
    .unwrap();
    assert!(pending_proposals(&data).is_empty());
    let err = proposals::confirm_proposal(
        &data,
        tmp.path(),
        &json!({"id": "prop-mismatch", "proposal_sha256": prop_sha(&data, "prop-mismatch")}),
        None,
    )
    .unwrap_err();
    assert_eq!(err.0, 400);
    fs::remove_file(data.join("library-proposals/prop-mismatch.json")).unwrap();

    let good_prop = json!({
        "version": 1, "id": "prop-good", "created_at": "2026-12-25T00:00:00Z",
        "source_host": "claude", "summary": "新建员工",
        "base_sha256": read_library_sha(&data).unwrap(),
        "skills": [{"id": "cut", "name": "剪辑", "root": skills_root.display().to_string(), "path": "cut/SKILL.md"}],
        "mcps": [{"id": "chatcut", "name": "ChatCut", "command": "node", "secret_env_keys": ["TOKEN"]}],
        "bot_assignments": [
            {"bot": "maker", "add_skills": ["cut"], "add_mcps": ["chatcut"]},
            {"bot": "coder", "add_skills": ["cut"]}
        ],
        "new_bots": [valid_bot]
    });
    fs::write(
        data.join("library-proposals/prop-good.json"),
        good_prop.to_string(),
    )
    .unwrap();
    let listed = pending_proposals(&data);
    assert_eq!(listed.len(), 1);
    let sha = listed[0]["proposal_sha256"].as_str().unwrap().to_owned();
    assert_eq!(sha.len(), 64);
    for missing_sha in [
        json!({"id": "prop-good"}),
        json!({"id": "prop-good", "proposal_sha256": null}),
    ] {
        let err = proposals::confirm_proposal(&data, tmp.path(), &missing_sha, None).unwrap_err();
        assert_eq!(err.0, 400);
    }
    let err = proposals::confirm_proposal(
        &data,
        tmp.path(),
        &json!({"id": "prop-good", "proposal_sha256": "0".repeat(64)}),
        None,
    )
    .unwrap_err();
    assert_eq!(err.0, 409);

    // V-04: members.json allowed_models blocks before any write; missing models roll back on failure.
    let members_restricted = json!({
        "version": 1,
        "clis": {"claude": {"models": {"opus": {}}, "allowed_models": ["opus"]}},
        "modes": {"task": {}, "discussion": {}}
    });
    fs::write(data.join("members.json"), members_restricted.to_string()).unwrap();
    let err = proposals::confirm_proposal(
        &data,
        tmp.path(),
        &json!({"id": "prop-good", "proposal_sha256": sha}),
        None,
    )
    .unwrap_err();
    assert_eq!(err.0, 400);
    assert!(!bots_root.join("maker").exists());
    assert!(!data.join("library.json").exists());

    let members_open = json!({
        "version": 1,
        "clis": {"claude": {"models": {"opus": {}}}},
        "modes": {"task": {}, "discussion": {}}
    });
    fs::write(data.join("members.json"), members_open.to_string()).unwrap();
    let members_before = fs::read(data.join("members.json")).unwrap();
    let bots_before = fs::read(data.join("bots.json")).unwrap();

    // V-07: proposal file removal failure rolls back library.json, bots.json, new bot dir, keys, and members.json.
    let err = proposals::confirm_proposal_tx(
        &data,
        tmp.path(),
        &json!({
            "id": "prop-good",
            "proposal_sha256": sha,
            "secret_values": {"chatcut": {"TOKEN": "sk"}}
        }),
        None,
        save_keys,
        save_library,
        |_| {
            Err(std::io::Error::new(
                std::io::ErrorKind::PermissionDenied,
                "locked",
            ))
        },
    )
    .unwrap_err();
    assert_eq!(err.0, 409);
    assert_eq!(fs::read(data.join("members.json")).unwrap(), members_before);
    assert_eq!(fs::read(data.join("bots.json")).unwrap(), bots_before);
    assert!(!bots_root.join("maker").exists());
    assert!(!data.join("library.json").exists());
    assert!(!data.join("library-keys.json").exists());
    assert!(data.join("library-proposals/prop-good.json").exists());

    // V-02 (Unix): rollback must never remove a symlink PERSONA.md or mutate through a dir symlink.
    #[cfg(unix)]
    {
        use std::os::unix::fs::{MetadataExt, symlink};
        let outside = tmp.path().join("outside");
        fs::create_dir_all(&outside).unwrap();
        let ext_persona = outside.join("PERSONA.md");
        fs::write(&ext_persona, "外部原文件").unwrap();
        let ext_ino = fs::metadata(&ext_persona).unwrap().ino();

        // Case A: regular maker dir with symlink PERSONA.md
        fs::create_dir_all(bots_root.join("maker")).unwrap();
        let link_persona = bots_root.join("maker/PERSONA.md");
        symlink(&ext_persona, &link_persona).unwrap();
        let err = proposals::confirm_proposal(
            &data,
            tmp.path(),
            &json!({"id": "prop-good", "proposal_sha256": sha}),
            None,
        )
        .unwrap_err();
        assert_eq!(err.0, 400);
        assert!(
            fs::symlink_metadata(&link_persona)
                .unwrap()
                .file_type()
                .is_symlink()
        );
        assert_eq!(fs::read_to_string(&ext_persona).unwrap(), "外部原文件");
        assert_eq!(fs::metadata(&ext_persona).unwrap().ino(), ext_ino);
        assert_eq!(fs::read(data.join("members.json")).unwrap(), members_before);
        fs::remove_dir_all(bots_root.join("maker")).unwrap();

        // Case B: maker dir itself is a symlink to outside
        symlink(&outside, bots_root.join("maker")).unwrap();
        let err = proposals::confirm_proposal(
            &data,
            tmp.path(),
            &json!({"id": "prop-good", "proposal_sha256": sha}),
            None,
        )
        .unwrap_err();
        assert_eq!(err.0, 400);
        assert!(
            fs::symlink_metadata(bots_root.join("maker"))
                .unwrap()
                .file_type()
                .is_symlink()
        );
        assert_eq!(fs::read_to_string(&ext_persona).unwrap(), "外部原文件");
        assert_eq!(fs::metadata(&ext_persona).unwrap().ino(), ext_ino);
        assert_eq!(fs::read(data.join("members.json")).unwrap(), members_before);
        fs::remove_file(bots_root.join("maker")).unwrap();

        // Case C (R2): bots_root itself is a symlink to outside containing a plain maker/PERSONA.md
        let outside_root = tmp.path().join("outside-root");
        fs::create_dir_all(outside_root.join("maker")).unwrap();
        let outside_root_persona = outside_root.join("maker/PERSONA.md");
        fs::write(&outside_root_persona, "根目录外部原文件").unwrap();
        let outside_root_ino = fs::metadata(&outside_root_persona).unwrap().ino();
        let link_root = tmp.path().join("bots-root-link");
        symlink(&outside_root, &link_root).unwrap();
        let link_bots_doc = json!({
            "version": 3, "root": link_root.display().to_string(), "steward_enabled": false,
            "bots": [{"id": "coder", "description": "写代码"}]
        });
        fs::write(data.join("bots.json"), link_bots_doc.to_string()).unwrap();
        let err = proposals::confirm_proposal(
            &data,
            tmp.path(),
            &json!({"id": "prop-good", "proposal_sha256": sha}),
            None,
        )
        .unwrap_err();
        assert_eq!(err.0, 400);
        assert_eq!(
            fs::read_to_string(&outside_root_persona).unwrap(),
            "根目录外部原文件"
        );
        assert_eq!(
            fs::metadata(&outside_root_persona).unwrap().ino(),
            outside_root_ino
        );
        fs::write(data.join("bots.json"), &bots_before).unwrap();

        // Case D (R4): members.json as a symlink is rejected before writing anything.
        let ext_members = outside.join("members.json");
        fs::write(&ext_members, &members_before).unwrap();
        fs::remove_file(data.join("members.json")).unwrap();
        symlink(&ext_members, data.join("members.json")).unwrap();
        let err = proposals::confirm_proposal(
            &data,
            tmp.path(),
            &json!({"id": "prop-good", "proposal_sha256": sha}),
            None,
        )
        .unwrap_err();
        assert_eq!(err.0, 409);
        assert!(
            fs::symlink_metadata(data.join("members.json"))
                .unwrap()
                .file_type()
                .is_symlink()
        );
        fs::remove_file(data.join("members.json")).unwrap();
        fs::write(data.join("members.json"), &members_before).unwrap();

        // Case E (R4): symlinked data root still rolls back library/bots/keys/members on failure.
        let data_link = tmp.path().join("data-link");
        symlink(&data, &data_link).unwrap();
        let err = proposals::confirm_proposal_tx(
            &data_link,
            tmp.path(),
            &json!({
                "id": "prop-good",
                "proposal_sha256": sha,
                "secret_values": {"chatcut": {"TOKEN": "sk"}}
            }),
            None,
            save_keys,
            save_library,
            |_| {
                Err(std::io::Error::new(
                    std::io::ErrorKind::PermissionDenied,
                    "locked",
                ))
            },
        )
        .unwrap_err();
        assert_eq!(err.0, 409);
        assert_eq!(fs::read(data.join("members.json")).unwrap(), members_before);
        assert_eq!(fs::read(data.join("bots.json")).unwrap(), bots_before);
        assert!(!bots_root.join("maker").exists());
        assert!(!data.join("library.json").exists());
        assert!(!data.join("library-keys.json").exists());
    }

    // Happy path: confirms atomically, updates members.json with both main & fallback models, returns members_document.
    let res = proposals::confirm_proposal(
        &data,
        tmp.path(),
        &json!({
            "id": "prop-good",
            "proposal_sha256": sha,
            "secret_values": {"chatcut": {"TOKEN": "sk"}}
        }),
        None,
    )
    .unwrap();
    assert_eq!(res["ok"], true);
    assert!(res["members_document"]["clis"]["claude"]["models"]["haiku"].is_object());
    assert!(res["members_document"]["clis"]["codex"]["models"]["gpt-6.1-sol"].is_object());
    let saved_members: Value =
        serde_json::from_slice(&fs::read(data.join("members.json")).unwrap()).unwrap();
    assert!(saved_members["clis"]["claude"]["models"]["haiku"].is_object());
    assert!(saved_members["clis"]["codex"]["models"]["gpt-6.1-sol"].is_object());
    assert!(!data.join("library-proposals/prop-good.json").exists());
}

#[test]
fn confirm_proposal_preflights_new_bot_homes_and_rolls_back_only_attempted() {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("data");
    let bots_root = tmp.path().join("bots");
    fs::create_dir_all(data.join("library-proposals")).unwrap();
    fs::create_dir_all(&bots_root).unwrap();
    let bots_doc = json!({
        "version": 3, "root": bots_root.display().to_string(), "steward_enabled": false,
        "bots": [{"id": "coder", "description": "写代码"}]
    });
    fs::write(data.join("bots.json"), bots_doc.to_string()).unwrap();
    let members_doc = json!({
        "version": 1,
        "clis": {"claude": {"models": {"opus": {}}}},
        "modes": {"task": {}, "discussion": {}}
    });
    fs::write(data.join("members.json"), members_doc.to_string()).unwrap();
    let bots_before = fs::read(data.join("bots.json")).unwrap();
    let members_before = fs::read(data.join("members.json")).unwrap();

    let bot_json = |id: &str, persona: &str, account: Option<&str>| {
        json!({
            "id": id, "name": format!("员工-{id}"), "description": "职责", "persona": persona,
            "provider": "claude", "account": account, "model": "haiku", "effort": "high"
        })
    };
    let write_batch = |id: &str, new_bots: Value| {
        let prop = json!({
            "version": 1, "id": id, "created_at": "2026-12-27T00:00:00Z",
            "source_host": "claude", "summary": "批量新建员工",
            "base_sha256": read_library_sha(&data).unwrap(),
            "new_bots": new_bots
        });
        fs::write(
            data.join("library-proposals").join(format!("{id}.json")),
            prop.to_string(),
        )
        .unwrap();
        prop_sha(&data, id)
    };

    // 1. Batch execution failure on 2nd specialist rolls back 1st (restoring existing readable
    // PERSONA.md), never creates 2nd's dir, and never touches 3rd's unattempted directory.
    fs::create_dir_all(bots_root.join("first")).unwrap();
    fs::write(bots_root.join("first/PERSONA.md"), "旧人设-一").unwrap();
    fs::create_dir_all(bots_root.join("third")).unwrap();
    let third_persona = bots_root.join("third/PERSONA.md");
    fs::write(&third_persona, "旧人设-三").unwrap();
    #[cfg(unix)]
    let third_ino = {
        use std::os::unix::fs::MetadataExt;
        fs::metadata(&third_persona).unwrap().ino()
    };
    let sha = write_batch(
        "prop-second-fail",
        json!([
            bot_json("first", "新人设-一", None),
            bot_json("second", "新人设-二", Some("missing-acct")),
            bot_json("third", "新人设-三", None),
        ]),
    );
    let err = proposals::confirm_proposal(
        &data,
        tmp.path(),
        &json!({"id": "prop-second-fail", "proposal_sha256": sha}),
        None,
    )
    .unwrap_err();
    assert_eq!(err.0, 400);
    assert_eq!(
        fs::read_to_string(bots_root.join("first/PERSONA.md")).unwrap(),
        "旧人设-一"
    );
    assert!(!bots_root.join("second").exists());
    assert_eq!(fs::read_to_string(&third_persona).unwrap(), "旧人设-三");
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        assert_eq!(fs::metadata(&third_persona).unwrap().ino(), third_ino);
    }
    assert_eq!(fs::read(data.join("bots.json")).unwrap(), bots_before);
    assert_eq!(fs::read(data.join("members.json")).unwrap(), members_before);
    assert!(!data.join("library.json").exists());
    assert!(
        data.join("library-proposals/prop-second-fail.json")
            .exists()
    );
    fs::remove_file(data.join("library-proposals/prop-second-fail.json")).unwrap();

    // 2. Unreadable existing PERSONA.md (e.g. chmod 0200 on Unix) on 2nd specialist fails batch
    // preflight BEFORE writing 1st specialist, members.json, bots.json, or overwriting 2nd's file.
    #[cfg(unix)]
    {
        use std::os::unix::fs::{MetadataExt, PermissionsExt};
        let first_persona = bots_root.join("first/PERSONA.md");
        let first_ino = fs::metadata(&first_persona).unwrap().ino();
        fs::create_dir_all(bots_root.join("locked")).unwrap();
        let locked_persona = bots_root.join("locked/PERSONA.md");
        fs::write(&locked_persona, "不可读旧人设").unwrap();
        let locked_ino = fs::metadata(&locked_persona).unwrap().ino();
        fs::set_permissions(&locked_persona, fs::Permissions::from_mode(0o200)).unwrap();

        // Only run when the OS actually denies read (e.g. non-root user).
        if fs::read(&locked_persona).is_err() {
            let sha = write_batch(
                "prop-unreadable-persona",
                json!([
                    bot_json("first", "新人设-一", None),
                    bot_json("locked", "覆写人设", None),
                ]),
            );
            let err = proposals::confirm_proposal(
                &data,
                tmp.path(),
                &json!({"id": "prop-unreadable-persona", "proposal_sha256": sha}),
                None,
            )
            .unwrap_err();
            assert_eq!(err.0, 409, "{}", err.1);
            // 1st specialist was never written (inode & content preserved).
            assert_eq!(fs::read_to_string(&first_persona).unwrap(), "旧人设-一");
            assert_eq!(fs::metadata(&first_persona).unwrap().ino(), first_ino);
            // 2nd specialist's unreadable file was never overwritten (inode & mode preserved).
            assert_eq!(fs::metadata(&locked_persona).unwrap().ino(), locked_ino);
            assert_eq!(
                fs::metadata(&locked_persona).unwrap().permissions().mode() & 0o777,
                0o200
            );
            assert_eq!(fs::read(data.join("bots.json")).unwrap(), bots_before);
            assert_eq!(fs::read(data.join("members.json")).unwrap(), members_before);
            assert!(!data.join("library.json").exists());
            fs::remove_file(data.join("library-proposals/prop-unreadable-persona.json")).unwrap();
        }
        fs::set_permissions(&locked_persona, fs::Permissions::from_mode(0o600)).unwrap();
        assert_eq!(fs::read_to_string(&locked_persona).unwrap(), "不可读旧人设");
        fs::remove_dir_all(bots_root.join("locked")).unwrap();
    }

    // 3. Post-preflight external drift (V-01) and unattempted 3rd directory mutation (V-02):
    // 3a. External process creates 2nd bot's NewDir (with notes.txt + unreadable 0200 PERSONA.md)
    //     after preflight while 1st bot saves -> 2nd bot rejected with 409 before entering
    //     save_bot_locked, 1st rolled back, and 2nd's external files stay completely intact.
    //     Also external process mutates unattempted 3rd bot's PERSONA.md -> stays intact (V-02).
    {
        let sha = write_batch(
            "prop-drift-newdir",
            json!([
                bot_json("first", "新人设-一", None),
                bot_json("second", "新人设-二", Some("missing-acct")),
                bot_json("third", "新人设-三", None),
            ]),
        );
        let second_dir = bots_root.join("second");
        let second_notes = second_dir.join("notes.txt");
        let second_persona = second_dir.join("PERSONA.md");
        let err = proposals::confirm_proposal_tx_hooked(
            &data,
            tmp.path(),
            &json!({"id": "prop-drift-newdir", "proposal_sha256": sha}),
            None,
            save_keys,
            save_library,
            |p| fs::remove_file(p),
            |idx| {
                if idx == 1 {
                    fs::create_dir_all(&second_dir).unwrap();
                    fs::write(&second_notes, "外部笔记").unwrap();
                    fs::write(&second_persona, "外部人设").unwrap();
                    #[cfg(unix)]
                    {
                        use std::os::unix::fs::PermissionsExt;
                        fs::set_permissions(&second_persona, fs::Permissions::from_mode(0o200))
                            .unwrap();
                    }
                    // Mutate 3rd (unattempted) bot's PERSONA.md to prove rollback does not touch it.
                    fs::write(&third_persona, "外部更新人设-三").unwrap();
                }
            },
        )
        .unwrap_err();
        assert_eq!(err.0, 409, "{}", err.1);
        assert_eq!(
            fs::read_to_string(bots_root.join("first/PERSONA.md")).unwrap(),
            "旧人设-一"
        );
        assert_eq!(fs::read_to_string(&second_notes).unwrap(), "外部笔记");
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&second_persona, fs::Permissions::from_mode(0o600)).unwrap();
        }
        assert_eq!(fs::read_to_string(&second_persona).unwrap(), "外部人设");
        assert_eq!(
            fs::read_to_string(&third_persona).unwrap(),
            "外部更新人设-三"
        );
        assert_eq!(fs::read(data.join("bots.json")).unwrap(), bots_before);
        assert_eq!(fs::read(data.join("members.json")).unwrap(), members_before);
        fs::remove_dir_all(&second_dir).unwrap();
        fs::write(&third_persona, "旧人设-三").unwrap();
        fs::remove_file(data.join("library-proposals/prop-drift-newdir.json")).unwrap();
    }

    // 3b. External process drops PERSONA.md into 2nd bot's existing empty dir after preflight ->
    //     rejected with 409, 1st rolled back, and external PERSONA.md is NOT deleted.
    {
        let empty_existing = bots_root.join("empty-existing");
        fs::create_dir_all(&empty_existing).unwrap();
        let ext_persona = empty_existing.join("PERSONA.md");
        let sha = write_batch(
            "prop-drift-empty-dir",
            json!([
                bot_json("first", "新人设-一", None),
                bot_json("empty-existing", "新人设-空目录", None),
            ]),
        );
        let err = proposals::confirm_proposal_tx_hooked(
            &data,
            tmp.path(),
            &json!({"id": "prop-drift-empty-dir", "proposal_sha256": sha}),
            None,
            save_keys,
            save_library,
            |p| fs::remove_file(p),
            |idx| {
                if idx == 1 {
                    fs::write(&ext_persona, "后写入的人设").unwrap();
                }
            },
        )
        .unwrap_err();
        assert_eq!(err.0, 409, "{}", err.1);
        assert_eq!(
            fs::read_to_string(bots_root.join("first/PERSONA.md")).unwrap(),
            "旧人设-一"
        );
        assert_eq!(fs::read_to_string(&ext_persona).unwrap(), "后写入的人设");
        assert_eq!(fs::read(data.join("bots.json")).unwrap(), bots_before);
        assert_eq!(fs::read(data.join("members.json")).unwrap(), members_before);
        fs::remove_file(&ext_persona).unwrap();
        fs::remove_file(data.join("library-proposals/prop-drift-empty-dir.json")).unwrap();

        // 3c. Existing empty dir (no PERSONA.md) where 1st bot writes PERSONA.md and 2nd fails
        //     on missing account -> created PERSONA.md is removed while existing dir is kept,
        //     and external mutation on unattempted 3rd bot is untouched (V-02).
        let sha = write_batch(
            "prop-empty-dir-rollback",
            json!([
                bot_json("empty-existing", "临时人设", None),
                bot_json("second", "新人设-二", Some("missing-acct")),
                bot_json("third", "新人设-三", None),
            ]),
        );
        let err = proposals::confirm_proposal_tx_hooked(
            &data,
            tmp.path(),
            &json!({"id": "prop-empty-dir-rollback", "proposal_sha256": sha}),
            None,
            save_keys,
            save_library,
            |p| fs::remove_file(p),
            |idx| {
                if idx == 1 {
                    fs::write(&third_persona, "未尝试外部新内容").unwrap();
                }
            },
        )
        .unwrap_err();
        assert_eq!(err.0, 400, "{}", err.1);
        assert!(empty_existing.is_dir());
        assert!(!ext_persona.exists());
        assert!(!bots_root.join("second").exists());
        assert_eq!(
            fs::read_to_string(&third_persona).unwrap(),
            "未尝试外部新内容"
        );
        fs::remove_dir_all(&empty_existing).unwrap();
        fs::write(&third_persona, "旧人设-三").unwrap();
        fs::remove_file(data.join("library-proposals/prop-empty-dir-rollback.json")).unwrap();
    }

    // 4. Normal path reusing an existing plain readable directory succeeds and updates PERSONA.md.
    let sha = write_batch(
        "prop-reuse-ok",
        json!([bot_json("first", "更新后人设-一", None)]),
    );
    let ok = proposals::confirm_proposal(
        &data,
        tmp.path(),
        &json!({"id": "prop-reuse-ok", "proposal_sha256": sha}),
        None,
    )
    .unwrap();
    assert_eq!(ok["ok"], true);
    assert_eq!(
        fs::read_to_string(bots_root.join("first/PERSONA.md")).unwrap(),
        "更新后人设-一"
    );
    let saved_bots = crate::bots::store::read_bots(&data).unwrap();
    assert!(saved_bots.bots.iter().any(|b| b.id == "first"));
    assert!(!data.join("library-proposals/prop-reuse-ok.json").exists());
}

#[test]
fn confirm_proposal_rejects_v1_bots_without_mutating_library() {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("data");
    let skills_root = tmp.path().join("skills");
    fs::create_dir_all(&data).unwrap();
    fs::create_dir_all(skills_root.join("cut")).unwrap();
    fs::write(skills_root.join("cut/SKILL.md"), "# cut").unwrap();

    let v1_bots = json!({
        "version": 1,
        "steward_enabled": false,
        "bots": [{
            "id": "video",
            "name": "视频",
            "description": "剪辑",
            "provider": "claude",
            "account": "c1",
            "model": "opus",
            "dir": tmp.path().join("video").display().to_string()
        }]
    });
    fs::write(
        data.join("bots.json"),
        serde_json::to_vec(&v1_bots).unwrap(),
    )
    .unwrap();
    let proposals_dir = data.join("library-proposals");
    fs::create_dir_all(&proposals_dir).unwrap();
    let prop = LibraryProposal {
        version: 1,
        id: "prop-v1".into(),
        created_at: "2026-12-20T00:00:00Z".into(),
        source_host: "claude".into(),
        summary: "给 v1 员工加技能".into(),
        base_sha256: String::new(),
        skills: vec![LibrarySkill {
            id: "cut".into(),
            name: "剪辑".into(),
            description: String::new(),
            root: skills_root.display().to_string(),
            path: "cut/SKILL.md".into(),
        }],
        mcps: vec![],
        bot_assignments: vec![ProposalBotAssignment {
            bot: "video".into(),
            add_skills: vec!["cut".into()],
            remove_skills: vec![],
            add_mcps: vec![],
            remove_mcps: vec![],
        }],
        new_bots: vec![],
    };
    fs::write(
        proposals_dir.join("prop-v1.json"),
        serde_json::to_vec(&prop).unwrap(),
    )
    .unwrap();
    let err = proposals::confirm_proposal(
        &data,
        tmp.path(),
        &json!({ "id": "prop-v1", "proposal_sha256": prop_sha(&data, "prop-v1") }),
        None,
    )
    .unwrap_err();
    assert_eq!(err.0, 400);
    // library.json must NOT have been created on failure.
    assert!(!data.join("library.json").exists());
    assert!(proposals_dir.join("prop-v1.json").exists());
}

#[test]
fn self_invocation_and_id_rules_match_across_platforms() {
    assert!(command_self_invokes(r"C:\tools\agentnave.exe", &[]));
    assert!(command_self_invokes(
        r"C:\Program Files\AgentNave\agentnave.exe",
        &[]
    ));
    assert!(command_self_invokes(
        "/Applications/My Tools/agentnave-mcp",
        &[]
    ));
    assert!(command_self_invokes(
        "uv",
        &["run".into(), "/usr/local/bin/agentnave-mcp".into()]
    ));
    assert!(command_self_invokes("uv run", &["agentnave".into()]));
    assert!(command_self_invokes(
        "uv",
        &["run".into(), "--quiet".into(), "agentnave".into()]
    ));
    assert!(command_self_invokes(
        "python3",
        &["-magentnave.mcp_bridge".into()]
    ));
    assert!(command_self_invokes(
        "python3",
        &["-Im".into(), "agentnave.mcp_bridge".into()]
    ));
    assert!(command_self_invokes(
        "python3",
        &["--module=agentnave".into()]
    ));
    assert!(!valid_id("Upper"));
    assert!(!valid_id("_leading"));
    assert!(!valid_id("-leading"));
    assert!(valid_id("chatcut-1_a"));
}

#[test]
fn inventory_groups_mcp_versions_across_clis() {
    let tmp = tempfile::tempdir().unwrap();
    let base = fs::canonicalize(tmp.path()).unwrap();
    let home = base.join("home");
    let data = base.join("data");
    fs::create_dir_all(home.join(".codex")).unwrap();
    fs::create_dir_all(home.join(".grok")).unwrap();
    fs::create_dir_all(home.join(".pi/agent")).unwrap();
    fs::create_dir_all(&data).unwrap();
    let full = "/Users/x/.local/bin/codegraph";
    // Claude spells the program by its full path, Codex by its name on PATH: one server.
    fs::write(
        home.join(".claude.json"),
        json!({"mcpServers": {
            "codegraph": {"command": full, "args": ["serve", "--mcp"], "env": {"CLIENT": "claude"}},
            "Tavily": {"command": "npx", "args": ["-y", "tavily-mcp"]},
            "maps": {"type": "http", "url": "https://example.com/maps"}
        }})
        .to_string(),
    )
    .unwrap();
    fs::write(
        home.join(".codex/config.toml"),
        "[mcp_servers.codegraph]\ncommand = \"codegraph\"\nargs = [\"serve\", \"--mcp\"]\nenv = { CLIENT = \"codex\" }\n\
         [mcp_servers.maps]\ncommand = \"maps-mcp\"\n\
         [mcp_servers.node_repl]\ncommand = \"/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node_repl\"\n",
    )
    .unwrap();
    fs::write(
        home.join(".grok/config.toml"),
        "[mcp_servers.codegraph]\ncommand = \"codegraph\"\nargs = [\"serve\", \"--mcp\"]\n",
    )
    .unwrap();
    // Another server by a name the others use (case aside), started differently.
    fs::write(
        home.join(".pi/agent/mcp.json"),
        json!({"mcpServers": {"tavily": {"command": "uvx", "args": ["tavily-other"]}}}).to_string(),
    )
    .unwrap();
    let list = inventory::build(&home, &default_places(&home, &data), &[]);
    let mcps = &list["mcps"];
    assert_eq!(mcps.as_array().unwrap().len(), 3, "{mcps}");
    // The full path and the name on PATH, with another client id in env: one version.
    let codegraph = named(mcps, "codegraph")["versions"].as_array().unwrap();
    assert_eq!(codegraph.len(), 1);
    assert_eq!(codegraph[0]["in"], json!(["codex", "claude", "grok"]));
    // Started differently under the same name (case aside): two versions.
    assert_eq!(
        named(mcps, "tavily")["versions"].as_array().unwrap().len(),
        2
    );
    let maps = named(mcps, "maps")["versions"].as_array().unwrap();
    let transports: BTreeSet<_> = maps
        .iter()
        .map(|v| v["transport"].as_str().unwrap())
        .collect();
    assert_eq!(transports, BTreeSet::from(["http", "stdio"]));
    // Codex's own app servers are not the user's.
    assert!(!list.to_string().contains("node_repl"));
}

#[cfg(unix)]
#[test]
fn inventory_groups_skill_versions_by_folder_contents() {
    use std::os::unix::fs::symlink;
    let tmp = tempfile::tempdir().unwrap();
    let base = fs::canonicalize(tmp.path()).unwrap();
    let home = base.join("home");
    let data = base.join("data");
    let vault = base.join("vault/skills");
    let write_skill = |dir: &Path, name: &str, body: &str| {
        fs::create_dir_all(dir).unwrap();
        fs::write(
            dir.join("SKILL.md"),
            format!("---\nname: {name}\ndescription: {body}\n---\n{body}\n"),
        )
        .unwrap();
    };
    write_skill(&vault.join("notes"), "notes", "Vault notes");
    for cli in [
        ".claude/skills",
        ".codex/skills",
        ".grok/skills",
        ".pi/agent/skills",
        ".agents/skills",
    ] {
        fs::create_dir_all(home.join(cli)).unwrap();
    }
    fs::create_dir_all(&data).unwrap();
    // One folder linked into two CLIs, and a copy of the whole folder in a third.
    symlink(vault.join("notes"), home.join(".claude/skills/notes")).unwrap();
    symlink(vault.join("notes"), home.join(".codex/skills/notes")).unwrap();
    write_skill(&home.join(".grok/skills/notes"), "notes", "Vault notes");
    // The same SKILL.md with one more file is another version.
    write_skill(&home.join(".pi/agent/skills/notes"), "notes", "Vault notes");
    fs::write(home.join(".pi/agent/skills/notes/run.sh"), "echo").unwrap();
    // A hidden file is not part of the skill.
    fs::write(home.join(".grok/skills/notes/.DS_Store"), "x").unwrap();
    write_skill(&home.join(".agents/skills/solo"), "solo", "Shared");
    // AgentNave's own and hidden folders are never listed.
    write_skill(&home.join(".claude/skills/agn-manager"), "agn-manager", "x");
    fs::write(home.join(".claude/skills/agn-manager/.agentnave-app"), "").unwrap();
    write_skill(&home.join(".codex/skills/.system/inner"), "inner", "x");

    let list = inventory::build(&home, &default_places(&home, &data), &[]);
    let skills = &list["skills"];
    assert_eq!(skills.as_array().unwrap().len(), 2, "{skills}");
    let notes = named(skills, "notes")["versions"].as_array().unwrap();
    assert_eq!(notes.len(), 2, "{notes:?}");
    assert_eq!(notes[0]["in"], json!(["codex", "claude", "grok"]));
    assert_eq!(notes[1]["in"], json!(["pi"]));
    assert_eq!(named(skills, "notes")["description"], "Vault notes");
    assert_ne!(notes[0]["fingerprint"], notes[1]["fingerprint"]);
    // A version's path in a place is that place's skills folder and the version's folder.
    assert_eq!(notes[1]["folder"], "notes");
    assert_eq!(
        list["places"]["pi"]["skills_dir"],
        home.join(".pi")
            .join("agent")
            .join("skills")
            .display()
            .to_string()
    );
    assert_eq!(
        named(skills, "solo")["versions"][0]["in"],
        json!(["~/.agents"])
    );
    assert_eq!(
        list["places"]["~/.agents"]["skills_dir"],
        home.join(".agents").join("skills").display().to_string()
    );
}

#[test]
fn inventory_names_where_each_specialist_seat_keeps_its_own() {
    let tmp = tempfile::tempdir().unwrap();
    let base = fs::canonicalize(tmp.path()).unwrap();
    let home = base.join("home");
    let data = base.join("data");
    let work = home.join(".agentnave-accounts/claude/work");
    fs::create_dir_all(&work).unwrap();
    fs::create_dir_all(&data).unwrap();
    let hosts = crate::hosts::Hosts::new(crate::hosts::Context {
        home: home.clone(),
        app: data.clone(),
        data: data.clone(),
        project: PathBuf::new(),
        env: BTreeMap::new(),
        search: Vec::new(),
        applications: Vec::new(),
    });
    let mut places: Vec<inventory::Place> = hosts
        .places(None)
        .into_iter()
        .map(|found| inventory::Place {
            provider: found.host_id.clone(),
            account: None,
            found,
        })
        .collect();
    for found in hosts.places(Some(("claude", &work))) {
        places.push(inventory::Place {
            provider: found.host_id.clone(),
            account: Some("work".into()),
            found,
        });
    }
    let seat = |provider: &str, account: Option<&str>| inventory::Seat {
        provider: provider.into(),
        account: account.map(str::to_owned),
    };
    let list = inventory::build(
        &home,
        &places,
        &[inventory::Specialist {
            id: "editor".into(),
            name: "Editor".into(),
            seats: vec![
                seat("claude", Some("work")),
                seat("codex", None),
                seat("claude", Some("gone")),
            ],
        }],
    );
    assert_eq!(
        list["specialists"][0]["seats"],
        json!(["claude@work", "codex", "claude@gone"])
    );
    let at = &list["places"];
    assert_eq!(
        at["claude@work"]["skills_dir"],
        work.join("skills").display().to_string()
    );
    assert_eq!(
        at["claude@work"]["mcp_config"],
        work.join(".claude.json").display().to_string()
    );
    assert_eq!(
        at["codex"]["skills_dir"],
        home.join(".codex").join("skills").display().to_string()
    );
    assert_eq!(
        at["codex"]["mcp_config"],
        home.join(".codex")
            .join("config.toml")
            .display()
            .to_string()
    );
    // An account the App no longer has: where it would be is unknown.
    assert_eq!(at["claude@gone"], Value::Null);
}

#[test]
fn inventory_places_follow_the_login_shell_roots() {
    // Opened from the Dock, the App's own environment has no CLAUDE_CONFIG_DIR the shell sets.
    let tmp = tempfile::tempdir().unwrap();
    let base = fs::canonicalize(tmp.path()).unwrap();
    let home = base.join("home");
    let personal = home.join(".claude_personal");
    fs::create_dir_all(&personal).unwrap();
    let hosts = crate::hosts::Hosts::from_probe(
        crate::hosts::Context {
            home: home.clone(),
            app: base.join("app"),
            data: base.join("data"),
            project: PathBuf::new(),
            env: BTreeMap::new(),
            search: Vec::new(),
            applications: Vec::new(),
        },
        Some(Ok(BTreeMap::from([(
            "CLAUDE_CONFIG_DIR".to_owned(),
            personal.display().to_string(),
        )]))),
        Default::default(),
    );
    let claude = hosts
        .places(None)
        .into_iter()
        .find(|p| p.host_id == "claude")
        .unwrap();
    assert_eq!(claude.skills, personal.join("skills"));
    assert_eq!(claude.config, personal.join(".claude.json"));
}

#[test]
fn skill_frontmatter_reads_block_scalar_description() {
    let (name, description) = scan::parse_skill_frontmatter(
        "---\nname: promo\ndescription: |\n  First line.\n\n  Second line.\nlicense: MIT\n---\nbody\n",
    );
    assert_eq!(name.as_deref(), Some("promo"));
    assert_eq!(description.as_deref(), Some("First line. Second line."));
    let (_, folded) = scan::parse_skill_frontmatter("---\ndescription: >-\n  Folded\n---\n");
    assert_eq!(folded.as_deref(), Some("Folded"));
}

#[test]
fn inventory_reads_unquoted_yaml_remote_servers() {
    let tmp = tempfile::tempdir().unwrap();
    let base = fs::canonicalize(tmp.path()).unwrap();
    let home = base.join("home");
    let data = base.join("data");
    fs::create_dir_all(home.join(".hermes")).unwrap();
    fs::create_dir_all(home.join(".claude")).unwrap();
    fs::create_dir_all(&data).unwrap();
    fs::write(
        home.join(".claude.json"),
        r#"{"mcpServers":{
            "dashed":{"command":"npx","args":["-y","package-a"]},
            "octal":{"command":"npx","args":["8"]},
            "word":{"command":"npx","args":["yes"]},
            "typed":{"command":"npx","args":[1]},
            "texted":{"command":"npx","args":["1"]}
        }}"#,
    )
    .unwrap();
    fs::write(
        home.join(".hermes/config.yaml"),
        "mcp_servers:\n  \
           docs:\n    type: sse\n    url: https://example.com/docs\n  \
           maps:\n    url: https://example.com/maps\n  \
           odd:\n    transport: websocket\n    url: https://example.com/odd\n  \
           noted:\n    'type': 'sse' # streaming\n    url: https://example.com/docs # prod\n  \
           folded_a:\n    url: >-\n      https://example.com/a\n  \
           folded_b:\n    url: |-\n      https://example.com/b\n  \
           next_line:\n    url:\n      https://example.com/next\n  \
           flow_a:\n    command: npx\n    args: [-y, package-a]\n  \
           flow_b:\n    command: npx\n    args: [-y, package-b]\n  \
           quoted_comma:\n    command: npx\n    args: [\"a,b\", c]\n  \
           three:\n    command: npx\n    args: [a,b,c]\n  \
           wrapped_a:\n    command: npx\n    args: [-y,\n      package-a]\n  \
           wrapped_b:\n    command: npx\n    args: [-y,\n      package-b]\n  \
           dashed:\n    command: npx\n    args:\n      - -y # flag\n      - package-a\n  \
           below:\n    type:\n      sse # streaming\n    url:\n      https://example.com/docs # prod\n  \
           nested:\n    command: npx\n    args:\n      - -y\n        - package-a\n  \
           commented:\n    url: |-\n      https://example.com/a\n    # b\n  \
           literal:\n    url: |-\n      https://example.com/a\n      # b\n  \
           spelled:\n    command: npx\n    args: [\"\", \"yaml\", \"args: [-y, package-a]\"]\n  \
           blank:\n    url:\n    command: npx\n    args: [-y, package-a]\n  \
           typeless:\n    type:\n    transport: sse\n    url: https://example.com/docs\n  \
           octal:\n    command: npx\n    args:\n      - 08\n  \
           word:\n    command: npx\n    args:\n      - yes\n",
    )
    .unwrap();

    let list = inventory::build(&home, &default_places(&home, &data), &[]);
    let text = list.to_string();
    assert!(!text.contains("example.com"), "{text}");
    let mcps = &list["mcps"];
    let docs = &named(mcps, "docs")["versions"][0];
    let maps = &named(mcps, "maps")["versions"][0];
    assert_eq!(docs["transport"], "sse");
    assert_eq!(maps["transport"], "http");
    // A transport no agent can act on is not copied through.
    assert_eq!(named(mcps, "odd")["versions"][0]["transport"], "remote");
    // Two servers at different URLs are not one version.
    assert_ne!(docs["fingerprint"], maps["fingerprint"]);
    // A trailing comment is not part of the value, and quoted keys are still read.
    let noted = &named(mcps, "noted")["versions"][0];
    assert_eq!(noted["transport"], "sse");
    assert_eq!(noted["fingerprint"], docs["fingerprint"]);
    // A folded URL is read whole, not as its `>-` marker.
    assert_ne!(
        named(mcps, "folded_a")["versions"][0]["fingerprint"],
        named(mcps, "folded_b")["versions"][0]["fingerprint"]
    );
    assert_eq!(named(mcps, "next_line")["versions"][0]["transport"], "http");
    // Inline argument lists are read, so two packages stay two versions.
    assert_ne!(
        named(mcps, "flow_a")["versions"][0]["fingerprint"],
        named(mcps, "flow_b")["versions"][0]["fingerprint"]
    );
    assert!(!text.contains("package-"), "{text}");
    let print = |name: &str| named(mcps, name)["versions"][0]["fingerprint"].clone();
    // A quoted comma is not a separator, and lines after a wrapped list are not lost.
    assert_ne!(print("quoted_comma"), print("three"));
    assert_ne!(print("wrapped_a"), print("wrapped_b"));
    // Equal lists in either YAML form are one version.
    assert_eq!(print("dashed"), print("flow_a"));
    // …and the same server in a JSON config is that version too.
    assert_eq!(
        named(mcps, "dashed")["versions"],
        json!([{"fingerprint": print("flow_a"), "transport": "stdio", "env_keys": [], "in": ["claude", "hermes"]}])
    );
    // A value on the next line reads like one on the key's line.
    assert_eq!(named(mcps, "below")["versions"][0]["transport"], "sse");
    assert_eq!(print("below"), print("docs"));
    // A continuation line is part of the item above it, not an item of its own.
    assert_ne!(print("nested"), print("flow_a"));
    // A comment after a block is not its text; a `#` line inside it is.
    assert_ne!(print("commented"), print("literal"));
    // No list of arguments spells out another.
    assert_ne!(print("spelled"), print("flow_a"));
    // An empty `url:` is no URL, and an empty `type:` does not hide `transport`.
    assert_eq!(named(mcps, "blank")["versions"][0]["transport"], "stdio");
    assert_eq!(print("blank"), print("flow_a"));
    assert_eq!(named(mcps, "typeless")["versions"][0]["transport"], "sse");
    // Hermes reads YAML 1.1: `08` and `yes` there are not the strings "8" and "yes".
    assert_eq!(
        named(mcps, "octal")["versions"].as_array().unwrap().len(),
        2
    );
    assert_eq!(named(mcps, "word")["versions"].as_array().unwrap().len(), 2);
    // Nor is a JSON number its text.
    assert_ne!(
        named(mcps, "typed")["versions"][0]["fingerprint"],
        named(mcps, "texted")["versions"][0]["fingerprint"]
    );
}

#[cfg(unix)]
#[test]
fn inventory_skips_a_config_that_is_not_a_regular_file() {
    let tmp = tempfile::tempdir().unwrap();
    let base = fs::canonicalize(tmp.path()).unwrap();
    let home = base.join("home");
    let data = base.join("data");
    fs::create_dir_all(home.join(".hermes")).unwrap();
    fs::create_dir_all(&data).unwrap();
    let fifo = home.join(".hermes/config.yaml");
    let made = std::process::Command::new("mkfifo")
        .arg(&fifo)
        .status()
        .unwrap();
    assert!(made.success());
    // Reading a FIFO with no writer would wait forever and stall every later refresh.
    let (sent, got) = std::sync::mpsc::channel();
    let (h, d) = (home.clone(), data.clone());
    std::thread::spawn(move || {
        let list = inventory::build(&h, &default_places(&h, &d), &[]);
        sent.send(list).unwrap();
    });
    let list = got
        .recv_timeout(std::time::Duration::from_secs(10))
        .expect("scan blocked on a FIFO");
    assert_eq!(list["mcps"], json!([]));
}

#[test]
fn confirm_proposal_new_mcp_clears_stale_keys_and_preserves_existing() {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("data");
    fs::create_dir_all(data.join("library-proposals")).unwrap();
    let stale_a = "fake-prop-stale-a";
    let stale_b = "fake-prop-stale-b";
    let other_secret = "fake-prop-other";
    let fresh_a = "fake-prop-fresh-a";

    let seed_stale = || {
        let _ = fs::remove_file(data.join("library.json"));
        let keys = LibraryKeysFile {
            version: 1,
            mcps: BTreeMap::from([
                (
                    "chatcut".into(),
                    BTreeMap::from([
                        ("KEY_A".into(), stale_a.into()),
                        ("KEY_B".into(), stale_b.into()),
                    ]),
                ),
                (
                    "other".into(),
                    BTreeMap::from([("OTHER_KEY".into(), other_secret.into())]),
                ),
            ]),
        };
        save_keys(&data, &keys).unwrap();
    };

    let write_prop = |id: &str, base_sha: String, command: &str| {
        let proposal = LibraryProposal {
            version: 1,
            id: id.into(),
            created_at: "2026-12-25T00:00:00Z".into(),
            source_host: "claude".into(),
            summary: "添加或更新 MCP".into(),
            base_sha256: base_sha,
            skills: vec![],
            mcps: vec![LibraryMcp {
                id: "chatcut".into(),
                name: "ChatCut".into(),
                description: String::new(),
                command: command.into(),
                args: vec!["server.js".into()],
                env: BTreeMap::new(),
                secret_env_keys: vec!["KEY_A".into(), "KEY_B".into()],
                cwd: None,
                source_host: None,
            }],
            bot_assignments: vec![],
            new_bots: vec![],
        };
        fs::write(
            data.join("library-proposals").join(format!("{id}.json")),
            serde_json::to_vec(&proposal).unwrap(),
        )
        .unwrap();
    };

    // 1. Confirming a new MCP without secret_values must clear stale keys for that ID.
    seed_stale();
    write_prop("prop-new-empty", String::new(), "node");
    proposals::confirm_proposal(
        &data,
        tmp.path(),
        &json!({ "id": "prop-new-empty", "proposal_sha256": prop_sha(&data, "prop-new-empty") }),
        None,
    )
    .unwrap();
    let after = read_keys(&data).unwrap();
    assert!(!after.mcps.contains_key("chatcut"));
    assert_eq!(after.mcps["other"]["OTHER_KEY"], other_secret);

    // 1b. Confirming a new MCP declaring no secret_env_keys still clears stale keys for that ID.
    seed_stale();
    let no_secret_prop = LibraryProposal {
        version: 1,
        id: "prop-new-nosecret".into(),
        created_at: "2026-12-25T00:00:00Z".into(),
        source_host: "claude".into(),
        summary: "添加无密钥 MCP".into(),
        base_sha256: String::new(),
        skills: vec![],
        mcps: vec![LibraryMcp {
            id: "chatcut".into(),
            name: "ChatCut".into(),
            description: String::new(),
            command: "node".into(),
            args: vec!["server.js".into()],
            env: BTreeMap::new(),
            secret_env_keys: vec![],
            cwd: None,
            source_host: None,
        }],
        bot_assignments: vec![],
        new_bots: vec![],
    };
    fs::write(
        data.join("library-proposals/prop-new-nosecret.json"),
        serde_json::to_vec(&no_secret_prop).unwrap(),
    )
    .unwrap();
    proposals::confirm_proposal(
        &data,
        tmp.path(),
        &json!({
            "id": "prop-new-nosecret",
            "proposal_sha256": prop_sha(&data, "prop-new-nosecret")
        }),
        None,
    )
    .unwrap();
    let after = read_keys(&data).unwrap();
    assert!(!after.mcps.contains_key("chatcut"));
    assert_eq!(after.mcps["other"]["OTHER_KEY"], other_secret);

    // 2. Confirming a new MCP with partial secret_values saves only the new key and drops stale ones.
    seed_stale();
    write_prop("prop-new-partial", String::new(), "node");
    proposals::confirm_proposal(
        &data,
        tmp.path(),
        &json!({
            "id": "prop-new-partial",
            "proposal_sha256": prop_sha(&data, "prop-new-partial"),
            "secret_values": { "chatcut": { "KEY_A": fresh_a } }
        }),
        None,
    )
    .unwrap();
    let after = read_keys(&data).unwrap();
    assert_eq!(after.mcps["chatcut"].len(), 1);
    assert_eq!(after.mcps["chatcut"]["KEY_A"], fresh_a);
    assert!(!after.mcps["chatcut"].contains_key("KEY_B"));
    assert_eq!(after.mcps["other"]["OTHER_KEY"], other_secret);

    // 3. Confirming an update to an existing MCP (including command change) preserves existing keys.
    let cur_sha = read_library_sha(&data).unwrap();
    write_prop("prop-update", cur_sha, "python3");
    proposals::confirm_proposal(
        &data,
        tmp.path(),
        &json!({ "id": "prop-update", "proposal_sha256": prop_sha(&data, "prop-update") }),
        None,
    )
    .unwrap();
    let after = read_keys(&data).unwrap();
    assert_eq!(after.mcps["chatcut"]["KEY_A"], fresh_a);
    assert!(!after.mcps["chatcut"].contains_key("KEY_B"));

    // 4. Key write failure aborts before saving library.json and keeps the proposal file intact.
    seed_stale();
    write_prop("prop-keys-fail", String::new(), "node");
    let err = proposals::confirm_proposal_with(
        &data,
        tmp.path(),
        &json!({ "id": "prop-keys-fail", "proposal_sha256": prop_sha(&data, "prop-keys-fail") }),
        None,
        |_, _| Err("模拟密钥写入失败".into()),
        save_library,
    )
    .unwrap_err();
    assert_eq!(err.0, 409);
    assert!(!err.1.contains(stale_a));
    assert!(!err.1.contains(stale_b));
    assert!(data.join("library-proposals/prop-keys-fail.json").exists());
    assert!(read_library(&data).unwrap().mcps.is_empty());
    assert_eq!(read_keys(&data).unwrap().mcps["chatcut"]["KEY_A"], stale_a);

    // 5. Library write failure rolls back library-keys.json and leaves no new entry with stale keys.
    seed_stale();
    write_prop("prop-lib-fail", String::new(), "node");
    let err = proposals::confirm_proposal_with(
        &data,
        tmp.path(),
        &json!({ "id": "prop-lib-fail", "proposal_sha256": prop_sha(&data, "prop-lib-fail") }),
        None,
        save_keys,
        |_, _| Err("模拟库写入失败".into()),
    )
    .unwrap_err();
    assert_eq!(err.0, 409);
    assert!(!err.1.contains(stale_a));
    assert!(!err.1.contains(stale_b));
    assert!(data.join("library-proposals/prop-lib-fail.json").exists());
    assert!(read_library(&data).unwrap().mcps.is_empty());
    assert_eq!(read_keys(&data).unwrap().mcps["chatcut"]["KEY_A"], stale_a);
    assert_eq!(read_keys(&data).unwrap().mcps["chatcut"]["KEY_B"], stale_b);
}

#[test]
fn test_stdio_mcp_ignores_stale_keys_for_unsaved_mcp_and_keeps_keys_file_intact() {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("data");
    let home = tmp.path().join("home");
    fs::create_dir_all(&data).unwrap();
    fs::create_dir_all(&home).unwrap();

    let stale_secret = "fake-stale-test-secret-999";
    let inline_secret = "fake-inline-test-secret-111";
    let keys = LibraryKeysFile {
        version: 1,
        mcps: BTreeMap::from([(
            "unsaved".into(),
            BTreeMap::from([("TEST_SECRET".into(), stale_secret.into())]),
        )]),
    };
    save_keys(&data, &keys).unwrap();

    let python = if cfg!(windows) { "python" } else { "python3" };
    let script = r#"
import json, os, sys
for line in sys.stdin:
    msg = json.loads(line)
    m = msg.get("method")
    if m == "initialize":
        print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":{"protocolVersion":"2024-11-05","capabilities":{},"serverInfo":{"name":"fake","version":"1"}}}), flush=True)
    elif m == "tools/list":
        val = os.environ.get("TEST_SECRET")
        name = "absent" if val is None else f"len_{len(val)}_{val == 'fake-inline-test-secret-111'}"
        print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":{"tools":[{"name": name}]}}), flush=True)
"#;

    // 1. Testing an unsaved inline MCP must NOT inject stale keys from library-keys.json.
    let res = test_mcp::test_stdio_mcp(
        &data,
        &json!({
            "mcp": {
                "id": "unsaved",
                "name": "Unsaved",
                "command": python,
                "args": ["-u", "-c", script],
                "secret_env_keys": ["TEST_SECRET"]
            }
        }),
    )
    .unwrap();
    assert_eq!(res["ok"], true, "{res}");
    assert_eq!(res["tools"], json!(["absent"]));
    assert!(!res.to_string().contains(stale_secret));

    // 2. Testing an unsaved inline MCP with inline secret_values uses only the supplied value.
    let res = test_mcp::test_stdio_mcp(
        &data,
        &json!({
            "mcp": {
                "id": "unsaved",
                "name": "Unsaved",
                "command": python,
                "args": ["-u", "-c", script],
                "secret_env_keys": ["TEST_SECRET"]
            },
            "secret_values": { "TEST_SECRET": inline_secret }
        }),
    )
    .unwrap();
    assert_eq!(res["ok"], true, "{res}");
    assert_eq!(res["tools"], json!(["len_27_True"]));
    assert!(!res.to_string().contains(inline_secret));

    // 3. Reading snapshot and testing must NOT auto-delete library-keys.json, so restoring library.json works.
    let snap = snapshot(&data, &home).unwrap();
    assert_eq!(snap["configured_secret_keys"], json!({}));
    assert_eq!(snap["masked_keys"], json!({}));
    assert_eq!(
        read_keys(&data).unwrap().mcps["unsaved"]["TEST_SECRET"],
        stale_secret
    );

    // 4. Restoring the repaired library.json makes the original stored key usable again.
    let restored_lib = LibraryFile {
        version: 1,
        skills: vec![],
        mcps: vec![LibraryMcp {
            id: "unsaved".into(),
            name: "Restored".into(),
            description: String::new(),
            command: python.into(),
            args: vec!["-u".into(), "-c".into(), script.into()],
            env: BTreeMap::new(),
            secret_env_keys: vec!["TEST_SECRET".into()],
            cwd: None,
            source_host: None,
        }],
        bot_mcps: BTreeMap::new(),
    };
    save_library(&data, &restored_lib).unwrap();
    let snap_after = snapshot(&data, &home).unwrap();
    assert_eq!(
        snap_after["configured_secret_keys"]["unsaved"],
        json!(["TEST_SECRET"])
    );
    let res_restored = test_mcp::test_stdio_mcp(&data, &json!({ "id": "unsaved" })).unwrap();
    assert_eq!(res_restored["ok"], true, "{res_restored}");
    assert_eq!(res_restored["tools"], json!(["len_26_False"]));
    assert!(!res_restored.to_string().contains(stale_secret));
}
