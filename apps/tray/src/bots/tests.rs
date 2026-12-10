use super::client::{BotRuntime, RoomRuntime, apply_round_update};
use super::request::{RequestContext, request_with};
use super::store::{self, IMPORT_EXPORT_PROMPT};
use serde_json::{Value, json};
use std::fs;
use std::path::Path;
#[cfg(unix)]
use std::time::{Duration, Instant};

fn seed_clean_accounts(root: &Path, home: &Path) {
    let claude_dir = home.join(".agentnave-accounts/claude/a1");
    let codex_dir = home.join(".agentnave-accounts/codex/a2");
    let named_dir = home.join(".agentnave-accounts/claude/a3");
    fs::create_dir_all(&claude_dir).unwrap();
    fs::create_dir_all(&codex_dir).unwrap();
    fs::create_dir_all(&named_dir).unwrap();
    let doc = json!({
        "version": 1,
        "accounts": [
            {
                "id": "a1",
                "provider": "claude",
                "label": "Claude 干净",
                "dir": claude_dir,
                "managed": true,
                "kind": "clean"
            },
            {
                "id": "a2",
                "provider": "codex",
                "label": "Codex 干净",
                "dir": codex_dir,
                "managed": true,
                "kind": "clean"
            },
            {
                "id": "a3",
                "provider": "claude",
                "label": "Claude 普通",
                "dir": named_dir,
                "managed": true
            }
        ]
    });
    fs::create_dir_all(root).unwrap();
    fs::write(root.join("accounts.json"), doc.to_string()).unwrap();
}

fn test_ctx<'a>(root: &'a Path, home: &Path, runtime: &'a BotRuntime) -> RequestContext<'a> {
    RequestContext {
        root,
        home: home.to_path_buf(),
        app_data: None,
        tool_dirs: None,
        runtime,
        terminals: None,
        reader: None,
        models_override: Some(json!({
            "claude": [{"id": "sonnet", "label": "Sonnet"}],
            "codex": [{"id": "o3", "label": "o3"}],
            "antigravity": []
        })),
    }
}

fn parse_body(resp: &crate::response::Response) -> Value {
    serde_json::from_slice(&resp.body).unwrap()
}

#[test]
fn bot_crud_validates_clean_accounts_writes_persona_and_safely_deletes_dirs() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);
    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);

    // Reject missing action header on POST.
    let no_header = request_with(&ctx, "POST", "/app/bots/save", None, b"{}");
    assert_eq!(no_header.status, 403);

    // Reject non-clean account.
    let bad_account = json!({
        "id": "writer",
        "description": "写作助手",
        "provider": "claude",
        "account": "a3",
        "model": "sonnet"
    });
    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/save",
        Some("1"),
        bad_account.to_string().as_bytes(),
    );
    assert_eq!(resp.status, 400);

    // Reject mismatched provider clean account.
    let wrong_provider = json!({
        "id": "writer",
        "description": "写作助手",
        "provider": "claude",
        "account": "a2",
        "model": "sonnet"
    });
    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/save",
        Some("1"),
        wrong_provider.to_string().as_bytes(),
    );
    assert_eq!(resp.status, 400);

    // Create default-dir claude bot with persona text.
    let create_writer = json!({
        "id": "writer",
        "name": "Writer",
        "description": "技术写作助手",
        "provider": "claude",
        "account": "a1",
        "model": "sonnet",
        "effort": "high",
        "references": ["docs/style.md"],
        "persona_text": "# 你是 Writer\n保持简洁。\n"
    });
    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/save",
        Some("1"),
        create_writer.to_string().as_bytes(),
    );
    assert_eq!(resp.status, 200, "{}", String::from_utf8_lossy(&resp.body));
    let created = parse_body(&resp);
    assert_eq!(created["ok"], true);
    let default_dir = home.join(".agentnave-bots/bots/writer");
    assert!(default_dir.is_dir());
    assert_eq!(created["bot"]["dir"], default_dir.display().to_string());
    assert_eq!(created["bot"]["persona_filename"], "CLAUDE.md");
    assert_eq!(
        fs::read_to_string(default_dir.join("CLAUDE.md")).unwrap(),
        "# 你是 Writer\n保持简洁。\n"
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = fs::metadata(&default_dir).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o700);
    }

    // Delete `writer` with `remove_dir` omitted -> preserves directory by default.
    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/delete",
        Some("1"),
        json!({ "id": "writer" }).to_string().as_bytes(),
    );
    assert_eq!(resp.status, 200);
    let del_default = parse_body(&resp);
    assert_eq!(del_default["removed_dir"], false);
    assert!(default_dir.is_dir());

    // Re-create `writer` and delete with `remove_dir: true` -> deletes direct subdir.
    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/save",
        Some("1"),
        create_writer.to_string().as_bytes(),
    );
    assert_eq!(resp.status, 200);
    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/delete",
        Some("1"),
        json!({ "id": "writer", "remove_dir": true })
            .to_string()
            .as_bytes(),
    );
    assert_eq!(resp.status, 200);
    assert_eq!(parse_body(&resp)["removed_dir"], true);
    assert!(!default_dir.exists());

    // With a memory root in settings, homes live under it; a payload `dir` is ignored.
    let memory = temp.path().join("memory");
    fs::write(
        root.join("settings.json"),
        json!({"version": 1, "memory": {"root": memory}}).to_string(),
    )
    .unwrap();
    let create_reviewer = json!({
        "id": "reviewer",
        "description": "代码评审",
        "provider": "codex",
        "account": "a2",
        "model": "o3",
        "dir": temp.path().join("custom-reviewer"),
        "memory": false,
        "persona_text": "Review carefully"
    });
    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/save",
        Some("1"),
        create_reviewer.to_string().as_bytes(),
    );
    assert_eq!(resp.status, 200, "{}", String::from_utf8_lossy(&resp.body));
    assert_eq!(parse_body(&resp)["bot"]["memory"], false);
    let reviewer_dir = memory.join("bots/reviewer");
    assert_eq!(
        fs::read_to_string(reviewer_dir.join("AGENTS.md")).unwrap(),
        "Review carefully"
    );
    assert!(!temp.path().join("custom-reviewer").exists());
    let saved: Value = serde_json::from_slice(&fs::read(root.join("bots.json")).unwrap()).unwrap();
    assert!(saved["bots"][0].get("dir").is_none());
    assert_eq!(saved["bots"][0]["memory"], false);

    // Renaming moves the home along with the id and keeps the memory switch.
    let rename = json!({
        "original_id": "reviewer",
        "id": "critic",
        "description": "代码评审",
        "provider": "codex",
        "account": "a2",
        "model": "o3"
    });
    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/save",
        Some("1"),
        rename.to_string().as_bytes(),
    );
    assert_eq!(resp.status, 200, "{}", String::from_utf8_lossy(&resp.body));
    assert_eq!(parse_body(&resp)["bot"]["memory"], false);
    let critic_dir = memory.join("bots/critic");
    assert!(critic_dir.join("AGENTS.md").is_file());
    assert!(!reviewer_dir.exists());
    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/delete",
        Some("1"),
        json!({ "id": "critic", "remove_dir": true })
            .to_string()
            .as_bytes(),
    );
    assert_eq!(parse_body(&resp)["removed_dir"], true);
    assert!(!critic_dir.exists());
}

#[cfg(unix)]
#[test]
fn symlink_bot_dir_is_rejected_and_never_deleted() {
    use std::os::unix::fs::symlink;

    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);
    let target = temp.path().join("real-secret");
    fs::create_dir_all(&target).unwrap();
    fs::write(target.join("keep.txt"), "important").unwrap();

    let bots_root = home.join(".agentnave-bots/bots");
    fs::create_dir_all(&bots_root).unwrap();
    let link_dir = bots_root.join("linked");
    symlink(&target, &link_dir).unwrap();

    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);
    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/save",
        Some("1"),
        json!({
            "id": "linked",
            "description": "symlink check",
            "provider": "claude",
            "account": "a1",
            "model": "sonnet"
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(resp.status, 400);

    // Even if bots.json were hand-edited to list a Bot whose home is a symlink, delete refuses to remove it.
    let bots_json = json!({
        "version": 1,
        "bots": [{
            "id": "linked",
            "description": "hand edited",
            "provider": "claude",
            "account": "a1",
            "model": "sonnet"
        }]
    });
    fs::write(root.join("bots.json"), bots_json.to_string()).unwrap();
    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/delete",
        Some("1"),
        json!({ "id": "linked", "remove_dir": true })
            .to_string()
            .as_bytes(),
    );
    assert_eq!(resp.status, 200);
    assert_eq!(parse_body(&resp)["removed_dir"], false);
    assert!(target.join("keep.txt").is_file());
}

#[test]
fn bot_rooms_crud_cascades_on_bot_delete_and_backfills_conversation_id() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);
    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);

    for (id, provider, account, model) in [
        ("alpha", "claude", "a1", "sonnet"),
        ("beta", "codex", "a2", "o3"),
    ] {
        let resp = request_with(
            &ctx,
            "POST",
            "/app/bots/save",
            Some("1"),
            json!({
                "id": id,
                "description": format!("Bot {id}"),
                "provider": provider,
                "account": account,
                "model": model
            })
            .to_string()
            .as_bytes(),
        );
        assert_eq!(resp.status, 200);
    }

    // Unknown bot in room must be rejected.
    let bad_room = request_with(
        &ctx,
        "POST",
        "/app/bots/rooms/save",
        Some("1"),
        json!({
            "id": "r-bad",
            "kind": "direct",
            "title": "Bad",
            "bots": ["ghost"]
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(bad_room.status, 400);

    // Save direct room and group room.
    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/rooms/save",
        Some("1"),
        json!({
            "id": "dm-alpha",
            "kind": "direct",
            "title": "单聊 Alpha",
            "bots": ["alpha"]
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(resp.status, 200);

    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/rooms/save",
        Some("1"),
        json!({
            "id": "team-room",
            "kind": "group",
            "title": "团队群",
            "bots": ["alpha", "beta"],
            "lead_bot": "alpha",
            "cwd": home,
            "access": "write"
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(resp.status, 200);

    // Seed agentnave.db with bot-room conversations and verify latest matching conversation_id backfill.
    let db = crate::db::create(&root);
    let alpha_dir = home.join(".agentnave-bots/bots").join("alpha");
    let beta_dir = home.join(".agentnave-bots/bots").join("beta");
    let seats_old = json!([
        {
            "id": "alpha",
            "room_id": "team-room",
            "provider": "claude",
            "account": "a1",
            "provider_options": {"model": "sonnet"},
            "cwd": home,
            "access": "write",
            "bot_dir": alpha_dir
        }
    ])
    .to_string();
    let seats_new = json!([
        {
            "id": "alpha",
            "room_id": "team-room",
            "provider": "claude",
            "account": "a1",
            "provider_options": {"model": "sonnet"},
            "cwd": home,
            "access": "write",
            "bot_dir": alpha_dir
        },
        {
            "id": "beta",
            "room_id": "team-room",
            "provider": "codex",
            "account": "a2",
            "provider_options": {"model": "o3"},
            "cwd": home,
            "access": "write",
            "bot_dir": beta_dir
        }
    ])
    .to_string();
    db.execute(
        "INSERT INTO conversations (id, kind, title, created, host, host_source, review, isolated, seats, sessions, rev) \
         VALUES ('conv-old', 'show', '团队群', '2026-12-01T00:00:00Z', 'bot-room', 'unknown', 0, 0, ?1, '{}', 1)",
        [&seats_old],
    )
    .unwrap();
    db.execute(
        "INSERT INTO conversations (id, kind, title, created, host, host_source, review, isolated, seats, sessions, rev) \
         VALUES ('conv-new', 'show', '团队群', '2026-12-02T00:00:00Z', 'bot-room', 'unknown', 0, 0, ?1, '{}', 1)",
        [&seats_new],
    )
    .unwrap();

    let state = parse_body(&request_with(&ctx, "GET", "/app/bots", None, b""));
    assert_eq!(state["rooms"].as_array().unwrap().len(), 2);
    let team = state["rooms"]
        .as_array()
        .unwrap()
        .iter()
        .find(|r| r["id"] == "team-room")
        .unwrap();
    assert_eq!(team["conversation_id"], "conv-new");

    // Switching `team-room` from write -> read invalidates the stale write conversation backfill.
    let switched = request_with(
        &ctx,
        "POST",
        "/app/bots/rooms/save",
        Some("1"),
        json!({
            "original_id": "team-room",
            "id": "team-room",
            "kind": "group",
            "title": "团队群",
            "bots": ["alpha", "beta"],
            "lead_bot": "alpha",
            "cwd": home,
            "access": "read"
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(switched.status, 200);
    assert!(parse_body(&switched)["room"]["conversation_id"].is_null());

    // Restore write so subsequent assertions see the room intact before deletion checks.
    let restored = request_with(
        &ctx,
        "POST",
        "/app/bots/rooms/save",
        Some("1"),
        json!({
            "original_id": "team-room",
            "id": "team-room",
            "kind": "group",
            "title": "团队群",
            "bots": ["alpha", "beta"],
            "lead_bot": "alpha",
            "cwd": home,
            "access": "write"
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(restored.status, 200);
    assert_eq!(parse_body(&restored)["room"]["conversation_id"], "conv-new");
    let dm = state["rooms"]
        .as_array()
        .unwrap()
        .iter()
        .find(|r| r["id"] == "dm-alpha")
        .unwrap();
    assert!(dm["conversation_id"].is_null());

    // Delete `alpha`: `dm-alpha` is removed, `team-room` keeps `beta` and clears `lead_bot`.
    let del = request_with(
        &ctx,
        "POST",
        "/app/bots/delete",
        Some("1"),
        json!({ "id": "alpha" }).to_string().as_bytes(),
    );
    assert_eq!(del.status, 200);
    let state = parse_body(&request_with(&ctx, "GET", "/app/bots", None, b""));
    let rooms = state["rooms"].as_array().unwrap();
    assert_eq!(rooms.len(), 1);
    assert_eq!(rooms[0]["id"], "team-room");
    assert_eq!(rooms[0]["bots"], json!(["beta"]));
    assert!(rooms[0]["lead_bot"].is_null());

    // Delete `beta`: `team-room` becomes empty and is removed.
    let del_beta = request_with(
        &ctx,
        "POST",
        "/app/bots/delete",
        Some("1"),
        json!({ "id": "beta" }).to_string().as_bytes(),
    );
    assert_eq!(del_beta.status, 200);
    let state = parse_body(&request_with(&ctx, "GET", "/app/bots", None, b""));
    assert_eq!(state["rooms"], json!([]));
}

#[test]
fn memory_overview_and_recall_work_across_private_and_shared_layers() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);
    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);

    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/save",
        Some("1"),
        json!({
            "id": "memo",
            "description": "记忆测试",
            "provider": "claude",
            "account": "a1",
            "model": "sonnet",
            "profile_limit_bytes": 2048
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(resp.status, 200);

    // Empty/missing PROFILE.md produces standard empty SHA-256.
    let empty_mem = parse_body(&request_with(
        &ctx,
        "GET",
        "/app/bots/memory?scope=private&bot=memo",
        None,
        b"",
    ));
    assert_eq!(
        empty_mem["profile_sha"],
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    );
    assert_eq!(empty_mem["profile_bytes"], 0);
    assert_eq!(empty_mem["profile_limit_bytes"], 2048);
    assert_eq!(empty_mem["dream_needed"], false);
    assert_eq!(empty_mem["export_prompt"], IMPORT_EXPORT_PROMPT);

    let bot_dir = home.join(".agentnave-bots/bots/memo");
    let shared_dir = home.join(".agentnave-bots/_shared");
    fs::create_dir_all(bot_dir.join("logs")).unwrap();
    fs::create_dir_all(shared_dir.join("logs")).unwrap();
    fs::write(bot_dir.join("PROFILE.md"), "核心档案\n").unwrap();
    fs::write(
        bot_dir.join("pending.json"),
        json!([
            {
                "id": "p-1",
                "source_bot": "memo",
                "scope": "private",
                "tier": "profile",
                "action": "write",
                "text": "待审条目",
                "created_at": "2026-12-01T00:00:00Z",
                "status": "pending"
            },
            {
                "id": "p-2",
                "source_bot": "memo",
                "scope": "private",
                "tier": "profile",
                "action": "write",
                "text": "已审条目",
                "created_at": "2026-12-01T00:00:00Z",
                "status": "approved"
            }
        ])
        .to_string(),
    )
    .unwrap();
    fs::write(
        bot_dir.join("updates.json"),
        json!([{"created_at": "2026-12-02T00:00:00Z", "summary": "首轮整理"}]).to_string(),
    )
    .unwrap();

    // Write 30 log entries -> dream_needed becomes true.
    let mut lines = String::new();
    for i in 0..30 {
        let day = format!("{:02}", (i % 28) + 1);
        let text = if i == 5 {
            "User prefers Rust backend".to_owned()
        } else {
            format!("普通日志条目 {i}")
        };
        lines.push_str(&format!("- [2026-12-{day}] [f-{i:08x}] {text}\n"));
    }
    fs::write(bot_dir.join("logs/2026-12.md"), lines).unwrap();
    fs::write(
        shared_dir.join("logs/2026-12.md"),
        "- [2026-12-29] [f-abcdef01] Shared RUST architecture rule\n",
    )
    .unwrap();

    let mem = parse_body(&request_with(
        &ctx,
        "GET",
        "/app/bots/memory?scope=private&bot=memo",
        None,
        b"",
    ));
    assert_eq!(mem["profile"], "核心档案\n");
    assert_eq!(mem["profile_bytes"], "核心档案\n".len());
    assert_ne!(
        mem["profile_sha"],
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    );
    assert_eq!(mem["facts"].as_array().unwrap().len(), 30);
    assert_eq!(mem["pending"].as_array().unwrap().len(), 1);
    assert_eq!(mem["pending"][0]["id"], "p-1");
    assert_eq!(mem["updates"].as_array().unwrap().len(), 1);
    assert_eq!(mem["dream_needed"], true);

    // Byte threshold also triggers dream_needed even with < 30 entries.
    fs::write(
        shared_dir.join("logs/2026-11.md"),
        format!("- [2026-11-01] [f-11111111] {}\n", "x".repeat(12_288)),
    )
    .unwrap();
    let shared_mem = parse_body(&request_with(
        &ctx,
        "GET",
        "/app/bots/memory?scope=shared",
        None,
        b"",
    ));
    assert_eq!(shared_mem["dream_needed"], true);

    // Recall: case-insensitive multi-word AND matching across private and shared, sorted desc by date.
    let recall = parse_body(&request_with(
        &ctx,
        "GET",
        "/app/bots/memory/recall?bot=memo&query=rust%20architecture&limit=5",
        None,
        b"",
    ));
    let matches = recall["matches"].as_array().unwrap();
    assert_eq!(matches.len(), 1);
    assert_eq!(matches[0]["scope"], "shared");
    assert_eq!(matches[0]["fact_id"], "f-abcdef01");

    let recall_both = store::recall_local(&root, &home, "memo", "RUST", 10).unwrap();
    assert_eq!(recall_both.len(), 2);
    assert_eq!(recall_both[0]["date"], "2026-12-29");
    assert_eq!(recall_both[0]["scope"], "shared");
    assert_eq!(recall_both[1]["scope"], "private");
}

#[test]
fn commitment_lock_never_regresses_working_back_to_reading() {
    let mut room = RoomRuntime::new("team");

    // Step 1: running with no output/progress/prompts -> reading
    apply_round_update(
        &mut room,
        &json!({
            "round_id": "r1",
            "status": "running",
            "seats": [
                { "seat_id": "alpha", "status": "running", "invocation_id": "inv-1" },
                { "seat_id": "beta", "status": "pending" }
            ]
        }),
    );
    assert_eq!(room.seat_stages.get("alpha").unwrap(), "reading");
    assert_eq!(room.seat_stages.get("beta").unwrap(), "reading");
    assert!(room.pending_prompts.is_empty());

    // Step 2: alpha emits pending prompt -> committed to working, pending_prompts captured
    apply_round_update(
        &mut room,
        &json!({
            "round_id": "r1",
            "status": "running",
            "seats": [
                {
                    "seat_id": "alpha",
                    "status": "running",
                    "invocation_id": "inv-1",
                    "prompts": [{
                        "prompt_id": "p1",
                        "kind": "permission",
                        "tool_name": "Bash",
                        "tool_input": "git status",
                        "status": "pending"
                    }]
                },
                { "seat_id": "beta", "status": "running" }
            ]
        }),
    );
    assert_eq!(room.seat_stages.get("alpha").unwrap(), "working");
    assert_eq!(room.seat_stages.get("beta").unwrap(), "reading");
    assert_eq!(room.pending_prompts.len(), 1);
    assert_eq!(room.pending_prompts[0].invocation_id, "inv-1");
    assert_eq!(room.pending_prompts[0].prompt_id, "p1");
    assert_eq!(room.pending_prompts[0].seat_id, "alpha");

    // Step 3: prompt answered, next poll returns running without output or prompts -> alpha MUST stay working!
    apply_round_update(
        &mut room,
        &json!({
            "round_id": "r1",
            "status": "running",
            "seats": [
                { "seat_id": "alpha", "status": "running", "invocation_id": "inv-1" },
                { "seat_id": "beta", "status": "succeeded", "skipped": true }
            ]
        }),
    );
    assert_eq!(room.seat_stages.get("alpha").unwrap(), "working");
    assert_eq!(room.seat_stages.get("beta").unwrap(), "skipped");
    assert!(room.pending_prompts.is_empty());

    // Step 4: round ends
    apply_round_update(
        &mut room,
        &json!({
            "round_id": "r1",
            "status": "finished",
            "seats": [
                { "seat_id": "alpha", "status": "succeeded", "output": "done" },
                { "seat_id": "beta", "status": "succeeded", "skipped": true }
            ]
        }),
    );
    assert_eq!(room.seat_stages.get("alpha").unwrap(), "done");
    assert_eq!(room.seat_stages.get("beta").unwrap(), "skipped");
}

#[cfg(unix)]
#[test]
fn private_stdio_mcp_client_supports_concurrent_calls_queueing_prompts_and_clean_shutdown() {
    use std::os::unix::fs::PermissionsExt;

    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);

    let state_log = temp.path().join("server.log");
    let log_path_json = serde_json::to_string(&state_log.display().to_string()).unwrap();
    let bot_dir_json = serde_json::to_string(
        &home
            .join(".agentnave-bots/bots/alpha")
            .display()
            .to_string(),
    )
    .unwrap();
    let fake_mcp = temp.path().join("fake-agentnave-mcp");
    let script = format!(
        r#"#!/usr/bin/env python3
import json, os, sys, threading, time

LOG = {log_path_json}
lock = threading.Lock()
wait_events = {{}}
answered = set()
round_seq = 0

def log(msg):
    with lock:
        with open(LOG, "a") as f:
            f.write(msg + "\n")

def send(obj):
    with lock:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()

log(f"env:{{os.environ.get('AGENTNAVE_TRAY_PRIVATE_CLIENT')}}:{{os.environ.get('AGENTNAVE_DATA_DIR')}}")

def handle(msg):
    global round_seq
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        send({{"jsonrpc": "2.0", "id": mid, "result": {{"protocolVersion": "2025-03-26", "capabilities": {{}}}}}})
        return
    if method == "notifications/initialized":
        log("initialized")
        return
    if method != "tools/call":
        return
    params = msg.get("params", {{}})
    name = params.get("name")
    args = params.get("arguments", {{}})
    if name == "run_bot_room":
        round_seq += 1
        rid = f"round-{{round_seq}}"
        ev = threading.Event()
        wait_events[rid] = ev
        log(f"run_bot_room:{{rid}}:{{args.get('prompt')}}")
        send({{
            "jsonrpc": "2.0",
            "id": mid,
            "result": {{
                "structuredContent": {{
                    "group_id": args.get("conversation_id") or "conv-1",
                    "round": {{
                        "round_id": rid,
                        "group_id": "conv-1",
                        "status": "running",
                        "seats": [{{"seat_id": "alpha", "status": "running", "invocation_id": "inv-1"}}]
                    }}
                }}
            }}
        }})
        return
    if name == "wait":
        rid = args["ids"][0]
        if rid == "round-1" and "p1" not in answered:
            # First wait returns pending prompt
            time.sleep(0.05)
            send({{
                "jsonrpc": "2.0",
                "id": mid,
                "result": {{
                    "structuredContent": {{
                        "reason": "ready",
                        "pending_ids": [rid],
                        "all_finished": False,
                        "updates": [],
                        "rounds": [{{
                            "round_id": rid,
                            "group_id": "conv-1",
                            "status": "running",
                            "seats": [{{
                                "seat_id": "alpha",
                                "status": "running",
                                "invocation_id": "inv-1",
                                "prompts": [{{
                                    "prompt_id": "p1",
                                    "kind": "permission",
                                    "tool_name": "Bash",
                                    "tool_input": "ls",
                                    "status": "pending"
                                }}]
                            }}]
                        }}]
                    }}
                }}
            }})
            return
        # Block until answer_prompt / cancel triggers event
        wait_events[rid].wait(timeout=5.0)
        send({{
            "jsonrpc": "2.0",
            "id": mid,
            "result": {{
                "structuredContent": {{
                    "reason": "ready",
                    "pending_ids": [],
                    "all_finished": True,
                    "updates": [],
                    "rounds": [{{
                        "round_id": rid,
                        "group_id": "conv-1",
                        "status": "finished",
                        "seats": [{{"seat_id": "alpha", "status": "succeeded", "output": "ok"}}]
                    }}]
                }}
            }}
        }})
        return
    if name == "answer_prompt":
        pid = args["prompt_id"]
        answered.add(pid)
        log(f"answer_prompt:{{pid}}")
        if "round-1" in wait_events:
            wait_events["round-1"].set()
        send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": {{"status": "answered"}}}}}})
        return
    if name == "cancel":
        rid = args["id"]
        log(f"cancel:{{rid}}")
        if rid in wait_events:
            wait_events[rid].set()
        send({{
            "jsonrpc": "2.0",
            "id": mid,
            "result": {{
                "structuredContent": {{
                    "round": {{
                        "round_id": rid,
                        "group_id": "conv-1",
                        "status": "cancelled",
                        "seats": [{{"seat_id": "alpha", "status": "cancelled"}}]
                    }}
                }}
            }}
        }})
        return
    if name == "bot_memory_action":
        if args.get("action") == "fail_test":
            send({{"jsonrpc": "2.0", "id": mid, "result": {{"isError": True, "content": [{{"type": "text", "text": "simulated error"}}]}}}})
            return
        if args.get("action") == "apply_dream":
            prof = args.get("new_profile")
            if prof is not None:
                bdir = os.path.join({bot_dir_json})
                os.makedirs(bdir, exist_ok=True)
                with open(os.path.join(bdir, "PROFILE.md"), "w") as pf:
                    pf.write(prof)
            send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": {{"already_applied": False, "profile_updated": prof is not None, "forgotten": args.get("fact_ids") or [], "backup": "/tmp/backup-1"}}}}}})
            return
        if args.get("action") == "promote_to_shared":
            send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": {{"result": {{"created": args.get("fact_ids") or []}}}}}}}})
            return
        if args.get("action") == "start_import":
            send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": {{"invocation_id": "inv-imp-1"}}}}}})
            return
        if args.get("action") == "start_dream":
            send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": {{"invocation_id": "inv-drm-1", "dream_id": "dream-1", "base_profile_sha": "abc123", "backup": "/tmp/backup-2", "target_dir": {bot_dir_json}}}}}}})
            return
        send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": {{"item": {{"id": args.get("item_id"), "status": "approved"}}}}}}}})

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    threading.Thread(target=handle, args=(msg,), daemon=True).start()
log("eof_clean_exit")
"#
    );
    fs::write(&fake_mcp, script).unwrap();
    fs::set_permissions(&fake_mcp, fs::Permissions::from_mode(0o755)).unwrap();

    let runtime = BotRuntime::with_launcher(fake_mcp);
    let ctx = test_ctx(&root, &home, &runtime);

    // Seed bot & room.
    request_with(
        &ctx,
        "POST",
        "/app/bots/save",
        Some("1"),
        json!({
            "id": "alpha",
            "description": "Alpha",
            "provider": "claude",
            "account": "a1",
            "model": "sonnet"
        })
        .to_string()
        .as_bytes(),
    );
    request_with(
        &ctx,
        "POST",
        "/app/bots/rooms/save",
        Some("1"),
        json!({
            "id": "dm",
            "kind": "direct",
            "title": "DM",
            "bots": ["alpha"]
        })
        .to_string()
        .as_bytes(),
    );

    // 1. Send first message -> starts round-1 immediately.
    let send1 = parse_body(&request_with(
        &ctx,
        "POST",
        "/app/bots/rooms/send",
        Some("1"),
        json!({ "room_id": "dm", "prompt": "hello 1" })
            .to_string()
            .as_bytes(),
    ));
    assert_eq!(send1["ok"], true);
    assert_eq!(send1["queued"], false);
    assert_eq!(send1["round_id"], "round-1");
    assert_eq!(send1["group_id"], "conv-1");
    assert_eq!(send1["runtime"]["seat_stages"]["alpha"], "reading");

    // 2. Send two more messages while round-1 is active -> queued.
    let send2 = parse_body(&request_with(
        &ctx,
        "POST",
        "/app/bots/rooms/send",
        Some("1"),
        json!({ "room_id": "dm", "prompt": "drop me" })
            .to_string()
            .as_bytes(),
    ));
    assert_eq!(send2["queued"], true);
    let q2 = send2["queue_id"].as_str().unwrap().to_owned();

    let send3 = parse_body(&request_with(
        &ctx,
        "POST",
        "/app/bots/rooms/send",
        Some("1"),
        json!({ "room_id": "dm", "prompt": "keep me" })
            .to_string()
            .as_bytes(),
    ));
    assert_eq!(send3["queued"], true);

    // 3. Delete only `q2` from queue.
    let del_q2 = parse_body(&request_with(
        &ctx,
        "POST",
        "/app/bots/rooms/cancel",
        Some("1"),
        json!({ "room_id": "dm", "queue_id": q2 })
            .to_string()
            .as_bytes(),
    ));
    assert_eq!(del_q2["ok"], true);
    assert_eq!(
        del_q2["runtime"]["queued_messages"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(del_q2["runtime"]["queued_messages"][0]["text"], "keep me");
    assert!(del_q2["runtime"]["queued_messages"][0]["id"].is_string());

    // 4. Wait until background wait loop observes pending prompt `p1` and working stage.
    let deadline = Instant::now() + Duration::from_secs(3);
    loop {
        let rt = parse_body(&request_with(
            &ctx,
            "GET",
            "/app/bots/rooms/runtime",
            None,
            b"",
        ));
        let prompts = rt["rooms"]["dm"]["pending_prompts"].as_array().unwrap();
        if !prompts.is_empty() {
            assert_eq!(prompts[0]["prompt_id"], "p1");
            assert_eq!(rt["rooms"]["dm"]["seat_stages"]["alpha"], "working");
            break;
        }
        assert!(
            Instant::now() < deadline,
            "timed out waiting for pending_prompts"
        );
        std::thread::sleep(Duration::from_millis(20));
    }

    // 5. Concurrent `bot_memory_action` works even while background `wait` is blocked!
    let resolve_resp = parse_body(&request_with(
        &ctx,
        "POST",
        "/app/bots/memory/resolve",
        Some("1"),
        json!({
            "scope": "private",
            "bot": "alpha",
            "item_id": "p-item-1",
            "decision": "approve"
        })
        .to_string()
        .as_bytes(),
    ));
    assert_eq!(resolve_resp["ok"], true);
    assert_eq!(resolve_resp["item"]["status"], "approved");

    // 5b. Memory POST endpoints match exact JSON contracts.
    let save_prof = parse_body(&request_with(
        &ctx,
        "POST",
        "/app/bots/memory/save-profile",
        Some("1"),
        json!({ "scope": "private", "bot": "alpha", "profile": "新档案\n" })
            .to_string()
            .as_bytes(),
    ));
    assert_eq!(save_prof["ok"], true);
    assert_eq!(save_prof["backup"], "/tmp/backup-1");
    assert_ne!(
        save_prof["profile_sha"],
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    );

    let promote = parse_body(&request_with(
        &ctx,
        "POST",
        "/app/bots/memory/promote",
        Some("1"),
        json!({ "bot": "alpha", "fact_ids": ["f-00000001"] })
            .to_string()
            .as_bytes(),
    ));
    assert_eq!(
        promote,
        json!({ "ok": true, "result": { "created": ["f-00000001"] } })
    );

    let import = parse_body(&request_with(
        &ctx,
        "POST",
        "/app/bots/memory/import",
        Some("1"),
        json!({ "bot": "alpha", "scope": "private", "raw_text": "- [2026-12-01] likes rust" })
            .to_string()
            .as_bytes(),
    ));
    assert_eq!(import, json!({ "ok": true, "invocation_id": "inv-imp-1" }));

    let dream = parse_body(&request_with(
        &ctx,
        "POST",
        "/app/bots/memory/dream",
        Some("1"),
        json!({ "bot": "alpha", "scope": "private" })
            .to_string()
            .as_bytes(),
    ));
    assert_eq!(
        dream,
        json!({
            "ok": true,
            "invocation_id": "inv-drm-1",
            "dream_id": "dream-1",
            "base_profile_sha": "abc123",
            "backup": "/tmp/backup-2",
            "target_dir": home.join(".agentnave-bots/bots").join("alpha").display().to_string()
        })
    );

    let alpha_dir = home.join(".agentnave-bots/bots").join("alpha");
    // Missing expected_dir / expected_profile_sha or blank new_profile must be rejected.
    let missing_guard = request_with(
        &ctx,
        "POST",
        "/app/bots/memory/apply-dream",
        Some("1"),
        json!({
            "bot": "alpha",
            "scope": "private",
            "fact_ids": ["f-00000002"],
            "dream_id": "dream-1"
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(missing_guard.status, 400);

    let blank_profile = request_with(
        &ctx,
        "POST",
        "/app/bots/memory/apply-dream",
        Some("1"),
        json!({
            "bot": "alpha",
            "scope": "private",
            "new_profile": "   ",
            "fact_ids": ["f-00000002"],
            "expected_dir": alpha_dir,
            "expected_profile_sha": "abc123",
            "dream_id": "dream-1"
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(blank_profile.status, 400);

    // Trailing space in expected_dir must be preserved verbatim (never trimmed to match `alpha`).
    #[cfg(unix)]
    {
        let trailing_space = request_with(
            &ctx,
            "POST",
            "/app/bots/memory/apply-dream",
            Some("1"),
            json!({
                "bot": "alpha",
                "scope": "private",
                "fact_ids": ["f-00000002"],
                "expected_dir": format!("{} ", alpha_dir.display()),
                "expected_profile_sha": "abc123",
                "dream_id": "dream-1"
            })
            .to_string()
            .as_bytes(),
        );
        assert_eq!(trailing_space.status, 409);
    }

    let apply = parse_body(&request_with(
        &ctx,
        "POST",
        "/app/bots/memory/apply-dream",
        Some("1"),
        json!({
            "bot": "alpha",
            "scope": "private",
            "fact_ids": ["f-00000002"],
            "expected_dir": alpha_dir,
            "expected_profile_sha": "abc123",
            "dream_id": "dream-1"
        })
        .to_string()
        .as_bytes(),
    ));
    assert_eq!(
        apply,
        json!({
            "ok": true,
            "already_applied": false,
            "profile_updated": false,
            "forgotten": ["f-00000002"],
            "backup": "/tmp/backup-1"
        })
    );

    // 6. Error propagation test.
    let err = runtime.call_tool(
        &root,
        None,
        None,
        "bot_memory_action",
        json!({ "action": "fail_test" }),
    );
    assert_eq!(err.unwrap_err(), "simulated error");

    // 7. Answer pending prompt -> round-1 finishes -> queued "keep me" auto-starts round-2!
    let ans = parse_body(&request_with(
        &ctx,
        "POST",
        "/app/bots/rooms/answer-prompt",
        Some("1"),
        json!({
            "room_id": "dm",
            "invocation_id": "inv-1",
            "prompt_id": "p1",
            "decision": "allow"
        })
        .to_string()
        .as_bytes(),
    ));
    assert_eq!(ans["ok"], true);
    assert!(
        ans["runtime"]["pending_prompts"]
            .as_array()
            .unwrap()
            .is_empty()
    );

    let deadline = Instant::now() + Duration::from_secs(3);
    loop {
        let rt = parse_body(&request_with(
            &ctx,
            "GET",
            "/app/bots/rooms/runtime",
            None,
            b"",
        ));
        if rt["rooms"]["dm"]["active_round_id"] == "round-2" {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "timed out waiting for round-2 auto-continuation"
        );
        std::thread::sleep(Duration::from_millis(20));
    }

    // 8. Cancel active round-2.
    let cancel = parse_body(&request_with(
        &ctx,
        "POST",
        "/app/bots/rooms/cancel",
        Some("1"),
        json!({ "room_id": "dm" }).to_string().as_bytes(),
    ));
    assert_eq!(cancel["ok"], true);
    assert_eq!(cancel["runtime"]["running"], false);
    assert_eq!(cancel["runtime"]["seat_stages"]["alpha"], "failed");

    // 9. Shutdown closes stdin cleanly and fake server records eof_clean_exit.
    runtime.shutdown_now();
    let deadline = Instant::now() + Duration::from_secs(2);
    loop {
        let log_text = fs::read_to_string(&state_log).unwrap_or_default();
        if log_text.contains("eof_clean_exit") {
            assert!(log_text.contains(&format!("env:1:{}", root.display())));
            assert!(log_text.contains("initialized"));
            assert!(log_text.contains("run_bot_room:round-1:hello 1"));
            assert!(log_text.contains("run_bot_room:round-2:keep me"));
            assert!(log_text.contains("cancel:round-2"));
            break;
        }
        assert!(
            Instant::now() < deadline,
            "fake MCP server did not exit cleanly on stdin EOF"
        );
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[cfg(unix)]
#[test]
fn resolve_launcher_prefers_active_launcher_then_uv_tools() {
    use std::os::unix::fs::PermissionsExt;

    let temp = tempfile::tempdir().unwrap();
    let app_data = temp.path().join("app-data");
    let tools = temp.path().join("uv-tools");
    let home = temp.path().join("home");

    // 1. uv tool launcher works when active_launcher is absent.
    let dist_info = tools.join("agentnave/lib/python3.12/site-packages/agentnave-0.22.0.dist-info");
    let uv_bin = tools.join("agentnave/bin/agentnave-mcp");
    fs::create_dir_all(&dist_info).unwrap();
    fs::create_dir_all(uv_bin.parent().unwrap()).unwrap();
    fs::write(
        dist_info.join("entry_points.txt"),
        "[console_scripts]\nagentnave-mcp = agentnave.relay:main\n",
    )
    .unwrap();
    fs::write(&uv_bin, "#!/bin/sh\nexit 0\n").unwrap();
    fs::set_permissions(&uv_bin, fs::Permissions::from_mode(0o755)).unwrap();

    let tool_dirs = crate::tool_dirs::ToolDirs {
        home,
        tools: tools.clone(),
        bin: temp.path().join("bin"),
        network: Default::default(),
    };
    let found = super::client::resolve_launcher(Some(&app_data), Some(&tool_dirs)).unwrap();
    assert_eq!(found, uv_bin);

    // 2. active_launcher takes precedence over uv tool launcher.
    let v_bin = app_data.join("service/0.23.0/bin/agentnave-mcp");
    let v_dist = app_data.join(
        "service/0.23.0/tools/agentnave/lib/python3.12/site-packages/agentnave-0.23.0.dist-info",
    );
    fs::create_dir_all(v_bin.parent().unwrap()).unwrap();
    fs::create_dir_all(&v_dist).unwrap();
    fs::write(&v_bin, "#!/bin/sh\nexit 0\n").unwrap();
    fs::set_permissions(&v_bin, fs::Permissions::from_mode(0o755)).unwrap();
    fs::write(
        app_data.join("service/active.json"),
        json!({ "version": "0.23.0", "bin": v_bin }).to_string(),
    )
    .unwrap();
    let active = super::client::resolve_launcher(Some(&app_data), Some(&tool_dirs)).unwrap();
    assert_eq!(active, v_bin);
}

#[test]
fn parse_dream_output_requires_structured_json_and_rejects_plain_text() {
    let fenced = super::client::parse_dream_output(
        "整理完成：\n```json\n{\"new_profile\": \"- 精简档案\", \"forget_fact_ids\": [\"f-12345678\"], \"summary_text\": \"合并 3 条日志\"}\n```",
    )
    .unwrap();
    assert_eq!(fenced.new_profile.as_deref(), Some("- 精简档案"));
    assert_eq!(fenced.forget_fact_ids, vec!["f-12345678"]);
    assert_eq!(fenced.summary_text.as_deref(), Some("合并 3 条日志"));

    // Plain markdown or non-structured prose must never be treated as a PROFILE.md overwrite.
    assert!(super::client::parse_dream_output("- 纯文本新档案\n").is_none());
    assert!(super::client::parse_dream_output("{\"summary_text\": \"only summary\"}").is_none());
    assert!(super::client::parse_dream_output("   ").is_none());

    // Blank new_profile alongside forget_fact_ids normalizes to None so PROFILE.md is never wiped.
    let forget_only = super::client::parse_dream_output(
        "{\"new_profile\": \"\", \"forget_fact_ids\": [\"f-12345678\"]}",
    )
    .unwrap();
    assert!(forget_only.new_profile.is_none());
    assert_eq!(forget_only.forget_fact_ids, vec!["f-12345678"]);
}

#[test]
fn store_derives_homes_rejects_corrupt_rooms_on_delete_and_multibyte_log_lines() {
    // 1. Multi-byte UTF-8 across byte offset 10 must never panic `parse_fact_line`.
    assert!(store::parse_fact_line("- [中文日期测试长度超过十字节] [f-12345678] text").is_none());
    assert!(store::parse_fact_line("- [2026-12-01] [f-12345678] 正常记录").is_some());

    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);
    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);

    // 2. A payload `dir` (from older pages) is ignored: every home is `<memory root>/bots/<id>`.
    let parent_dir = home.join(".agentnave-bots/bots/parent");
    let r1 = request_with(
        &ctx,
        "POST",
        "/app/bots/save",
        Some("1"),
        json!({
            "id": "parent",
            "description": "parent",
            "provider": "claude",
            "account": "a1",
            "model": "sonnet",
            "dir": "/",
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(r1.status, 200);
    assert!(parent_dir.is_dir());

    // 4. Corrupt bot-rooms.json blocks delete_bot before mutating bots.json.
    fs::write(root.join("bot-rooms.json"), "{corrupt").unwrap();
    let bad_del = request_with(
        &ctx,
        "POST",
        "/app/bots/delete",
        Some("1"),
        json!({ "id": "parent", "remove_dir": true })
            .to_string()
            .as_bytes(),
    );
    assert_eq!(bad_del.status, 409);
    assert!(store::find_bot(&root, "parent").is_ok());
    assert!(parent_dir.is_dir());

    // 5. Every Bot uses the single canonical `_shared` directory.
    fs::remove_file(root.join("bot-rooms.json")).unwrap();
    let shared_for_none = parse_body(&request_with(
        &ctx,
        "GET",
        "/app/bots/memory?scope=shared",
        None,
        b"",
    ));
    let shared_for_parent = parse_body(&request_with(
        &ctx,
        "GET",
        "/app/bots/memory?scope=shared&bot=parent",
        None,
        b"",
    ));
    assert_eq!(shared_for_none["dir"], shared_for_parent["dir"]);
    assert_eq!(
        shared_for_none["dir"],
        home.join(".agentnave-bots/_shared").display().to_string()
    );

    // 6. A memory root behind a symlinked ancestor is rejected by read_memory_overview & recall_local.
    #[cfg(unix)]
    {
        let outside = temp.path().join("outside-parent");
        fs::create_dir_all(outside.join("bots/parent")).unwrap();
        fs::write(outside.join("bots/parent/PROFILE.md"), "secret").unwrap();
        let linked_root = home.join("linked-anc");
        std::os::unix::fs::symlink(&outside, &linked_root).unwrap();
        fs::write(
            root.join("settings.json"),
            json!({"version": 1, "memory": {"root": linked_root}}).to_string(),
        )
        .unwrap();
        let mem_resp = request_with(
            &ctx,
            "GET",
            "/app/bots/memory?scope=private&bot=parent",
            None,
            b"",
        );
        assert_eq!(mem_resp.status, 400);
        let rec_resp = request_with(
            &ctx,
            "GET",
            "/app/bots/memory/recall?bot=parent&query=secret",
            None,
            b"",
        );
        assert_eq!(rec_resp.status, 400);
        fs::remove_file(root.join("settings.json")).unwrap();
    }

    // 7. Rename that would produce duplicate room members fails BEFORE mutating bots.json.
    fs::write(
        root.join("bots.json"),
        json!({
            "version": 1,
            "bots": [{
                "id": "old-bot",
                "description": "old",
                "provider": "claude",
                "account": "a1",
                "model": "sonnet"
            }]
        })
        .to_string(),
    )
    .unwrap();
    fs::write(
        root.join("bot-rooms.json"),
        json!({
            "version": 1,
            "rooms": [{
                "id": "dup-room",
                "kind": "group",
                "title": "Dup",
                "bots": ["old-bot", "target-bot"],
                "access": "read"
            }]
        })
        .to_string(),
    )
    .unwrap();
    let bad_rename = request_with(
        &ctx,
        "POST",
        "/app/bots/save",
        Some("1"),
        json!({
            "original_id": "old-bot",
            "id": "target-bot",
            "description": "renamed",
            "provider": "claude",
            "account": "a1",
            "model": "sonnet"
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(bad_rename.status, 400);
    assert!(store::find_bot(&root, "old-bot").is_ok());
    assert!(store::find_bot(&root, "target-bot").is_err());
}

#[test]
fn merge_wait_overflow_reassembles_fragmented_prompts_and_live_promotes_stage() {
    let mut first = json!({
        "rounds": [{
            "round_id": "r-1",
            "status": "running",
            "seats": [{
                "seat_id": "alpha",
                "invocation_id": "inv-1",
                "status": "running"
            }]
        }],
        "updates": []
    });
    let full_overflow = json!({
        "round_id": "r-1",
        "seat_id": "alpha",
        "prompts": [{
            "prompt_id": "p-long",
            "kind": "permission",
            "tool_name": "Bash",
            "tool_input": "echo very long command"
        }]
    })
    .to_string();
    let mid = full_overflow.len() / 2;
    super::client::merge_wait_overflow(
        &mut first,
        vec![
            json!({ "item": 1, "part": 2, "json_fragment": &full_overflow[mid..] }),
            json!({ "item": 1, "part": 1, "json_fragment": &full_overflow[..mid] }),
        ],
    );
    let prompts = first["rounds"][0]["seats"][0]["prompts"]
        .as_array()
        .unwrap();
    assert_eq!(prompts.len(), 1);
    assert_eq!(prompts[0]["prompt_id"], "p-long");

    // Live tail promotes running seat stage from reading -> working ONLY when round_id matches.
    let mut room = super::client::RoomRuntime::new("dm");
    room.conversation_id = Some("conv-live".to_owned());
    room.active_round_id = Some("round-2".to_owned());
    room.running = true;
    room.seat_stages
        .insert("alpha".to_owned(), "reading".to_owned());
    let runtime = BotRuntime::default();
    runtime.insert_room_for_test("dm", room);
    let mut live_seats = std::collections::HashMap::new();
    let mut conv_map = std::collections::HashMap::new();
    conv_map.insert(
        "alpha".to_owned(),
        json!({ "output": "上轮残留...", "doing": "message" }),
    );
    live_seats.insert(
        "conv-live".to_owned(),
        (Some("round-1".to_owned()), conv_map.clone()),
    );
    let stale_snap = runtime.snapshot_rooms_with_live(&live_seats);
    assert_eq!(stale_snap["rooms"]["dm"]["seat_stages"]["alpha"], "reading");

    live_seats.insert("conv-live".to_owned(), (None, conv_map.clone()));
    let missing_round_snap = runtime.snapshot_rooms_with_live(&live_seats);
    assert_eq!(
        missing_round_snap["rooms"]["dm"]["seat_stages"]["alpha"],
        "reading"
    );

    live_seats.insert(
        "conv-live".to_owned(),
        (Some("round-2".to_owned()), conv_map),
    );
    let snap = runtime.snapshot_rooms_with_live(&live_seats);
    assert_eq!(snap["rooms"]["dm"]["seat_stages"]["alpha"], "working");
}

fn post(ctx: &RequestContext<'_>, path: &str, body: &Value) -> crate::response::Response {
    request_with(ctx, "POST", path, Some("1"), body.to_string().as_bytes())
}

fn team_bot(id: &str, team: Value) -> Value {
    json!({
        "id": id,
        "description": "团队成员",
        "provider": "claude",
        "account": "a1",
        "model": "sonnet",
        "team": team,
    })
}

#[test]
fn team_lists_only_agentnave_seats_and_follows_renames_and_deletes() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);
    fs::write(
        root.join("decision-seats.json"),
        json!({"version": 1, "seats": [{"id": "s-1a2b3c", "kind": "custom", "role": "写代码",
            "description": "写代码", "provider": "codex", "model": "gpt-6.1-sol",
            "access": "write", "difficulty": "hard"}]})
        .to_string(),
    )
    .unwrap();
    fs::write(
        root.join("review-slots.json"),
        json!({"version": 1, "local": {"review-main": {"provider": "claude", "model": "opus"}}, "t3": {}})
            .to_string(),
    )
    .unwrap();
    fs::write(
        root.join("orchestration.json"),
        json!({"version": 1, "preset": "off", "enabled_roles": ["explorer"],
            "explorer": {"easy": {"provider": "claude", "model": "sonnet"}},
            "worker": {"hard": {"provider": "codex", "model": "gpt-6.1-sol"}},
            "image_generation": {"provider": "codex", "model": "gpt-image"}})
        .to_string(),
    )
    .unwrap();
    // T3 seats are never a bot's to dispatch to, however the file reads.
    fs::write(
        root.join("t3-seats.json"),
        json!({"version": 1, "seats": [{"id": "t3-only"}]}).to_string(),
    )
    .unwrap();
    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);

    let state = parse_body(&request_with(&ctx, "GET", "/app/bots", None, b""));
    let seats: Vec<_> = state["available_seats"]
        .as_array()
        .unwrap()
        .iter()
        .map(|seat| {
            (
                seat["id"].as_str().unwrap(),
                seat["source"].as_str().unwrap(),
            )
        })
        .collect();
    assert_eq!(
        seats,
        [
            ("s-1a2b3c", "decision"),
            ("review-main", "review"),
            ("explorer-easy", "orchestration"),
            ("image-generator", "orchestration"),
        ]
    );
    assert_eq!(state["available_seats"][0]["label"], "写代码 · hard");
    assert_eq!(state["available_seats"][2]["access"], "read");

    for id in ["lead", "helper"] {
        let resp = post(&ctx, "/app/bots/save", &team_bot(id, Value::Null));
        assert_eq!(resp.status, 200, "{}", String::from_utf8_lossy(&resp.body));
    }
    let team = json!([
        {"kind": "bot", "id": "helper", "description": " 找资料 "},
        {"kind": "seat", "id": "review-main", "description": ""},
    ]);
    let mut lead = team_bot("lead", team);
    lead["original_id"] = json!("lead");
    let resp = post(&ctx, "/app/bots/save", &lead);
    assert_eq!(resp.status, 200, "{}", String::from_utf8_lossy(&resp.body));
    assert_eq!(
        parse_body(&resp)["bot"]["team"],
        json!([{"kind": "bot", "id": "helper", "description": "找资料"},
            {"kind": "seat", "id": "review-main"}])
    );

    for bad in [
        json!([{"kind": "bot", "id": "lead"}]),
        json!([{"kind": "bot", "id": "ghost"}]),
        json!([{"kind": "seat", "id": "t3-only"}]),
        json!([{"kind": "seat", "id": "worker-hard"}]),
        json!([{"kind": "seat", "id": "auto"}]),
        json!([{"kind": "robot", "id": "helper"}]),
        json!([{"kind": "bot", "id": "helper"}, {"kind": "bot", "id": "helper"}]),
        json!([{"kind": "bot", "id": "helper", "description": "长".repeat(201)}]),
    ] {
        let mut payload = team_bot("lead", bad.clone());
        payload["original_id"] = json!("lead");
        let resp = post(&ctx, "/app/bots/save", &payload);
        assert_eq!(resp.status, 400, "{bad}");
    }
    // Renaming to a new id still refuses the bot's own old id.
    let mut payload = team_bot("chief", json!([{"kind": "bot", "id": "lead"}]));
    payload["original_id"] = json!("lead");
    assert_eq!(post(&ctx, "/app/bots/save", &payload).status, 400);
    let saved = store::read_bots(&root).unwrap();
    assert_eq!(
        saved.bots[0].team.len(),
        2,
        "a refused save changes nothing"
    );

    let mut rename = team_bot("scout", Value::Null);
    rename["original_id"] = json!("helper");
    assert_eq!(post(&ctx, "/app/bots/save", &rename).status, 200);
    let saved = store::read_bots(&root).unwrap();
    let lead = saved.bots.iter().find(|bot| bot.id == "lead").unwrap();
    assert_eq!(lead.team[0].id, "scout");
    assert_eq!(lead.team[0].description.as_deref(), Some("找资料"));

    let resp = post(&ctx, "/app/bots/delete", &json!({"id": "scout"}));
    assert_eq!(resp.status, 200);
    let saved = store::read_bots(&root).unwrap();
    let ids: Vec<_> = saved.bots[0]
        .team
        .iter()
        .map(|member| member.id.as_str())
        .collect();
    assert_eq!(ids, ["review-main"]);

    // An emptied team is saved as none.
    let mut cleared = team_bot("lead", json!([]));
    cleared["original_id"] = json!("lead");
    assert_eq!(post(&ctx, "/app/bots/save", &cleared).status, 200);
    assert!(store::read_bots(&root).unwrap().bots[0].team.is_empty());
}

#[test]
fn review_seats_come_from_legacy_review_json_without_t3_seats() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    fs::write(
        root.join("review.json"),
        json!({"version": 1, "seats": {"correctness-reviewer-easy": {"provider": "codex", "model": "o3"}}})
            .to_string(),
    )
    .unwrap();
    fs::write(
        root.join("t3-seats.json"),
        json!({"version": 1, "review": {"correctness-reviewer": [{"provider": "codex", "model": "o3"}]}})
            .to_string(),
    )
    .unwrap();
    let ids: Vec<_> = super::team::available_seats(root)
        .into_iter()
        .map(|seat| seat["id"].as_str().unwrap().to_owned())
        .collect();
    assert_eq!(ids, ["review-quick"]);
}

#[test]
fn steward_setup_toggle_rooms_delete_protection_and_offer_once() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);
    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);

    // Ordinary creation cannot reserve id "steward".
    let ordinary_steward = json!({
        "id": "steward",
        "name": "总管",
        "description": "普通新建撞保留字",
        "provider": "claude",
        "account": "a1",
        "model": "sonnet"
    });
    assert_eq!(post(&ctx, "/app/bots/save", &ordinary_steward).status, 400);

    // Steward setup succeeds, creates ~/.agentnave-bots/bots/steward, and rejects manual team.
    let mut setup = ordinary_steward.clone();
    setup["setup_steward"] = json!(true);
    setup["team"] = json!([{"kind": "seat", "id": "research-easy"}]);
    assert_eq!(post(&ctx, "/app/bots/save", &setup).status, 400);

    setup["team"] = json!([]);
    assert_eq!(post(&ctx, "/app/bots/save", &setup).status, 200);
    assert!(home.join(".agentnave-bots/bots/steward").is_dir());

    // No ordinary bot may list the steward in its team; nothing is written for it.
    let mut teamed = ordinary_steward.clone();
    teamed["id"] = json!("teamed");
    teamed["team"] = json!([{"kind": "bot", "id": "steward"}]);
    assert_eq!(post(&ctx, "/app/bots/save", &teamed).status, 400);
    assert!(!home.join(".agentnave-bots/bots/teamed").exists());

    // Steward cannot be deleted.
    assert_eq!(
        post(&ctx, "/app/bots/delete", &json!({"id": "steward"})).status,
        400
    );

    // Direct room for steward is allowed; group room or lead_bot with steward is rejected.
    assert_eq!(
        post(
            &ctx,
            "/app/bots/rooms/save",
            &json!({"id": "dm-steward", "kind": "direct", "title": "总管", "bots": ["steward"]})
        )
        .status,
        200
    );
    assert_eq!(
        post(
            &ctx,
            "/app/bots/rooms/save",
            &json!({"id": "grp-bad", "kind": "group", "title": "群", "bots": ["steward"]})
        )
        .status,
        400
    );
    assert_eq!(
        post(
            &ctx,
            "/app/bots/rooms/save",
            &json!({"id": "dm-lead-bad", "kind": "direct", "title": "总管", "bots": ["steward"], "lead_bot": "steward"})
        )
        .status,
        400
    );

    // Toggle steward off -> reflected in GET /app/bots and blocks sending to dm-steward.
    let toggle_off = post(&ctx, "/app/bots/steward/toggle", &json!({"enabled": false}));
    assert_eq!(toggle_off.status, 200);
    let state = parse_body(&request_with(&ctx, "GET", "/app/bots", None, b""));
    assert_eq!(state["steward_enabled"], false);
    assert_eq!(
        post(
            &ctx,
            "/app/bots/rooms/send",
            &json!({"room_id": "dm-steward", "prompt": "hi"})
        )
        .status,
        403
    );

    // Creating a bot from an offer_id works once and rejects duplicate creation with 409.
    let from_offer = json!({
        "id": "reviewer",
        "name": "评审员",
        "description": "专注代码评审",
        "provider": "claude",
        "account": "a1",
        "model": "sonnet",
        "persona_text": "严格审查边界。",
        "offer_id": "offer-123"
    });
    assert_eq!(post(&ctx, "/app/bots/save", &from_offer).status, 200);
    let state_after = parse_body(&request_with(&ctx, "GET", "/app/bots", None, b""));
    assert_eq!(state_after["created_offers"]["offer-123"], "reviewer");

    let dup_offer = json!({
        "id": "reviewer-2",
        "name": "评审员2",
        "description": "重复使用同一提议",
        "provider": "claude",
        "account": "a1",
        "model": "sonnet",
        "offer_id": "offer-123"
    });
    assert_eq!(post(&ctx, "/app/bots/save", &dup_offer).status, 409);
}

fn legacy_bot(id: &str, dir: &Path) -> Value {
    json!({
        "id": id,
        "description": "迁移前的 Bot",
        "provider": "claude",
        "account": "a1",
        "model": "sonnet",
        "dir": dir,
    })
}

#[test]
fn legacy_bot_dirs_move_into_the_memory_root_once() {
    use super::migrate::{Outcome, legacy_dirs};

    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    fs::create_dir_all(&root).unwrap();
    let moved_old = temp.path().join("old/writer");
    fs::create_dir_all(moved_old.join("logs")).unwrap();
    fs::write(moved_old.join("PROFILE.md"), "档案").unwrap();
    let taken_old = temp.path().join("old/taken");
    fs::create_dir_all(&taken_old).unwrap();
    let taken_new = home.join(".agentnave-bots/bots/taken");
    fs::create_dir_all(&taken_new).unwrap();
    fs::write(taken_new.join("PROFILE.md"), "已在新位置").unwrap();
    let missing_old = temp.path().join("old/missing");
    let shared = home.join(".agentnave-bots/_shared");
    fs::create_dir_all(&shared).unwrap();
    fs::write(shared.join("PROFILE.md"), "共享").unwrap();
    let document = json!({
        "version": 1,
        "bots": [
            legacy_bot("writer", &moved_old),
            legacy_bot("taken", &taken_old),
            legacy_bot("missing", &missing_old),
        ],
    });
    fs::write(root.join("bots.json"), document.to_string()).unwrap();

    let outcomes = legacy_dirs(&root, &home).unwrap();
    assert_eq!(outcomes[0], ("writer".into(), Outcome::Moved));
    assert!(matches!(&outcomes[1], (id, Outcome::Kept(_)) if id == "taken"));
    assert!(matches!(&outcomes[2], (id, Outcome::Kept(_)) if id == "missing"));
    let moved = home.join(".agentnave-bots/bots/writer");
    assert_eq!(
        fs::read_to_string(moved.join("PROFILE.md")).unwrap(),
        "档案"
    );
    assert!(moved.join("logs").is_dir() && !moved_old.exists());
    // The new place already had a home: nothing moves, both folders and the `dir` stay.
    assert!(taken_old.is_dir());
    assert_eq!(
        fs::read_to_string(taken_new.join("PROFILE.md")).unwrap(),
        "已在新位置"
    );
    assert_eq!(
        fs::read_to_string(shared.join("PROFILE.md")).unwrap(),
        "共享"
    );
    let saved: Value = serde_json::from_slice(&fs::read(root.join("bots.json")).unwrap()).unwrap();
    assert!(saved["bots"][0].get("dir").is_none());
    assert_eq!(saved["bots"][1]["dir"], taken_old.display().to_string());
    assert_eq!(saved["bots"][2]["dir"], missing_old.display().to_string());

    // A second start moves nothing new and keeps retrying the rest.
    let again = legacy_dirs(&root, &home).unwrap();
    assert_eq!(again.len(), 2);
}

#[cfg(unix)]
#[test]
fn a_failed_legacy_move_keeps_dir_for_the_next_start() {
    use super::migrate::{Outcome, legacy_dirs};
    use std::os::unix::fs::PermissionsExt;

    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    fs::create_dir_all(&root).unwrap();
    let old = temp.path().join("old/writer");
    fs::create_dir_all(&old).unwrap();
    // The memory root's `bots` folder cannot take new entries, so the rename fails.
    let bots = home.join(".agentnave-bots/bots");
    fs::create_dir_all(&bots).unwrap();
    fs::set_permissions(&bots, fs::Permissions::from_mode(0o500)).unwrap();
    let document = json!({"version": 1, "bots": [legacy_bot("writer", &old)]});
    fs::write(root.join("bots.json"), document.to_string()).unwrap();
    let before = fs::read(root.join("bots.json")).unwrap();

    let outcomes = legacy_dirs(&root, &home).unwrap();
    fs::set_permissions(&bots, fs::Permissions::from_mode(0o700)).unwrap();
    assert!(matches!(&outcomes[0], (id, Outcome::Kept(_)) if id == "writer"));
    assert!(old.is_dir() && !bots.join("writer").exists());
    assert_eq!(fs::read(root.join("bots.json")).unwrap(), before);
}
