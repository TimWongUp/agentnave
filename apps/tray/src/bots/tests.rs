use super::client::BotRuntime;
use super::request::{RequestContext, request_with};
use super::store::{self, IMPORT_EXPORT_PROMPT};
use super::validate;
use serde_json::{Value, json};
use std::fs;
use std::path::{Path, PathBuf};
#[cfg(unix)]
use std::time::{Duration, Instant};

#[test]
fn specialist_errors_are_english_in_en_mode() {
    let root = tempfile::tempdir().unwrap();
    fs::write(root.path().join("bots.json"), "{").unwrap();
    crate::preferences::general::with_test_language("en", || {
        let error = store::read_bots(root.path()).unwrap_err();
        assert_eq!(error.status, 409);
        assert!(
            error.message.starts_with("Invalid format in bots.json: "),
            "{}",
            error.message
        );
        assert!(error.message.is_ascii(), "{}", error.message);
        let path_error = store::resolve_within_dir(root.path(), &["/outside"]).unwrap_err();
        assert_eq!(path_error, "The memory path must be relative");
    });
}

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
    seed_v3(root, home, json!([]));
}

/// A `bots.json` already on v3 at the default specialist root, so a save needs no format move.
pub(super) fn seed_v3(root: &Path, home: &Path, bots: Value) {
    fs::create_dir_all(root).unwrap();
    let doc = json!({"version": 3, "root": home.join(".agentnave-bots"), "bots": bots});
    fs::write(root.join("bots.json"), doc.to_string()).unwrap();
}

fn test_ctx<'a>(root: &'a Path, home: &Path, runtime: &'a BotRuntime) -> RequestContext<'a> {
    RequestContext {
        root,
        home: home.to_path_buf(),
        app_data: None,
        tool_dirs: None,
        runtime,
        models_override: Some(json!({
            "claude": [{"id": "sonnet", "label": "Sonnet"}],
            "codex": [{"id": "o3", "label": "o3"}],
            "antigravity": []
        })),
        picker: None,
        sync_rules: &|| Vec::new(),
    }
}

fn parse_body(resp: &crate::response::Response) -> Value {
    serde_json::from_slice(&resp.body).unwrap()
}

#[test]
fn only_first_and_last_specialists_change_host_rules() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_v3(&root, &home, json!([]));
    let runtime = BotRuntime::default();
    let mut ctx = test_ctx(&root, &home, &runtime);
    let states = std::cell::RefCell::new(Vec::new());
    let sync = || {
        states.borrow_mut().push(store::has_specialists(&root));
        Vec::new()
    };
    ctx.sync_rules = &sync;
    for id in ["one", "two"] {
        let saved = post(
            &ctx,
            "/app/bots/save",
            &json!({"id":id,"name":id,"description":"写作"}),
        );
        assert_eq!(saved.status, 200, "{:?}", parse_body(&saved));
    }
    for id in ["one", "two"] {
        assert_eq!(
            post(&ctx, "/app/bots/delete", &json!({"id":id})).status,
            200
        );
    }
    if crate::PREVIEW {
        assert!(states.borrow().is_empty());
    } else {
        assert_eq!(*states.borrow(), [true, false]);
    }

    // Rule-sync failures on first-specialist save are surfaced in the JSON response.
    let fail_sync = || vec![json!({"path": "CLAUDE.md", "error": "read-only"})];
    ctx.sync_rules = &fail_sync;
    let saved_fail = post(
        &ctx,
        "/app/bots/save",
        &json!({"id":"three","name":"three","description":"写作"}),
    );
    assert_eq!(saved_fail.status, 200);
    if !crate::PREVIEW {
        assert_eq!(
            parse_body(&saved_fail)["failures"][0]["error"],
            json!("read-only")
        );
    }
}

#[test]
fn a_specialist_keeps_its_own_seat_on_any_cli_and_account() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);
    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);
    let save = |body: Value| post(&ctx, "/app/bots/save", &body);
    let saved = || -> Value {
        let raw = fs::read(root.join("bots.json")).unwrap();
        serde_json::from_slice::<Value>(&raw).unwrap()["bots"][0].clone()
    };

    // A default account, a named one and a CLI without accounts, in order.
    let fallbacks = json!([
        {"provider": "claude", "account": "a3", "model": "opus"},
        {"provider": "pi", "model": "m"}
    ]);
    let created = save(json!({
        "id": "video", "description": "剪辑", "provider": "zcode", "model": "glm", "fallbacks": fallbacks
    }));
    assert_eq!(
        created.status,
        200,
        "{}",
        String::from_utf8_lossy(&created.body)
    );
    assert_eq!(saved()["provider"], "zcode");
    assert!(saved().get("account").is_none());
    assert_eq!(saved()["fallbacks"], fallbacks);

    // Untouched, the seat stays; cleared, the specialist stays without one.
    let edit = |extra: Value| {
        let mut body = json!({"original_id": "video", "id": "video", "description": "剪辑"});
        body.as_object_mut()
            .unwrap()
            .extend(extra.as_object().unwrap().clone());
        body
    };
    assert_eq!(save(edit(json!({}))).status, 200);
    assert_eq!(saved()["fallbacks"], fallbacks);
    // Half a seat, and a repeated choice, are refused.
    assert_eq!(save(edit(json!({"model": null}))).status, 400);
    let twice = json!({"fallbacks": [{"provider": "zcode", "model": "glm"}]});
    assert_eq!(save(edit(twice)).status, 400);
    // Fast mode is saved only while it is on, for the seat and its fallbacks (ADR-0171).
    assert_eq!(save(edit(json!({"fast": "on"}))).status, 400);
    let fast = json!({"provider": "claude", "model": "claude-opus-5-5", "fast": true,
        "fallbacks": [{"provider": "codex", "model": "m", "fast": true}]});
    let kept = save(edit(fast));
    assert_eq!(kept.status, 200, "{}", String::from_utf8_lossy(&kept.body));
    assert_eq!(parse_body(&kept)["bot"]["fast"], true);
    assert!(saved()["fast"] == true && saved()["fallbacks"][0]["fast"] == true);
    let moved = json!({"model": "sonnet", "fast": null, "fallbacks": fallbacks});
    assert_eq!(save(edit(moved)).status, 200);
    assert!(saved().get("fast").is_none());
    let cleared = json!({"provider": null, "model": null, "fallbacks": []});
    assert_eq!(save(edit(cleared)).status, 200);
    assert!(saved().get("provider").is_none() && saved().get("fallbacks").is_none());

    // Without a seat before, any lone part of one is refused and nothing is written.
    let before = fs::read(root.join("bots.json")).unwrap();
    for part in [
        json!({"provider": "claude"}),
        json!({"model": "sonnet"}),
        json!({"account": "a3"}),
        json!({"effort": "high"}),
        json!({"fallbacks": fallbacks}),
    ] {
        assert_eq!(save(edit(part.clone())).status, 400, "{part}");
        let mut new = part;
        new["id"] = json!("half");
        new["description"] = json!("半截");
        assert_eq!(save(new.clone()).status, 400, "{new}");
    }
    assert_eq!(fs::read(root.join("bots.json")).unwrap(), before);
    assert!(!home.join(".agentnave-bots/half").exists());
}

#[test]
fn automatic_specialist_id_skips_retained_homes_and_registered_ids() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_v3(
        &root,
        &home,
        json!([{"id":"specialist-2","description":"other"}]),
    );
    let old = home.join(".agentnave-bots/specialist");
    fs::create_dir_all(&old).unwrap();
    fs::write(old.join("PERSONA.md"), "old").unwrap();
    fs::write(old.join("PROFILE.md"), "private").unwrap();
    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);
    let body =
        json!({"id":"specialist", "auto_id":true, "description":"新员工", "persona_text":"new"});
    let response = parse_body(&post(&ctx, "/app/bots/save", &body));
    assert_eq!(response["bot"]["id"], "specialist-3", "{response}");
    assert_eq!(fs::read_to_string(old.join("PERSONA.md")).unwrap(), "old");
    let new = home.join(".agentnave-bots/specialist-3");
    assert_eq!(fs::read_to_string(new.join("PERSONA.md")).unwrap(), "new");
    assert!(!new.join("PROFILE.md").exists());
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

    // Reject an unregistered account, also in a fallback.
    let bad_account = json!({
        "id": "writer",
        "description": "写作助手",
        "provider": "claude",
        "model": "sonnet",
        "fallbacks": [{"provider": "claude", "account": "a9", "model": "sonnet"}]
    });
    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/save",
        Some("1"),
        bad_account.to_string().as_bytes(),
    );
    assert_eq!(resp.status, 400);

    // Reject an account of another CLI.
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
    let default_dir = home.join(".agentnave-bots").join("writer");
    assert!(default_dir.is_dir());
    assert_eq!(created["bot"]["dir"], default_dir.display().to_string());
    assert_eq!(created["bot"]["persona_filename"], "PERSONA.md");
    assert_eq!(
        fs::read_to_string(default_dir.join("PERSONA.md")).unwrap(),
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

    // A memory root in settings never moves Bot homes; a payload `dir` is ignored.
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
    // ADR-0152 dropped the per-Bot memory switch: a `memory` field is ignored and never saved.
    assert!(parse_body(&resp)["bot"].get("memory").is_none());
    let reviewer_dir = home.join(".agentnave-bots").join("reviewer");
    assert!(!memory.join("bots").exists());
    assert_eq!(
        fs::read_to_string(reviewer_dir.join("PERSONA.md")).unwrap(),
        "Review carefully"
    );
    assert!(!temp.path().join("custom-reviewer").exists());
    let saved: Value = serde_json::from_slice(&fs::read(root.join("bots.json")).unwrap()).unwrap();
    assert!(saved["bots"][0].get("dir").is_none());
    assert!(saved["bots"][0].get("memory").is_none());

    // Identity ID is immutable (ADR-0153 Phase 2); only display name changes.
    let change_id = json!({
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
        change_id.to_string().as_bytes(),
    );
    assert_eq!(resp.status, 400);
    assert!(reviewer_dir.join("PERSONA.md").is_file());

    let rename_display = json!({
        "original_id": "reviewer",
        "id": "reviewer",
        "name": "首席评审官",
        "description": "代码评审"
    });
    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/save",
        Some("1"),
        rename_display.to_string().as_bytes(),
    );
    assert_eq!(resp.status, 200, "{}", String::from_utf8_lossy(&resp.body));
    let renamed = parse_body(&resp);
    assert_eq!(renamed["bot"]["id"], "reviewer");
    assert_eq!(renamed["bot"]["name"], "首席评审官");
    assert_eq!(renamed["bot"]["provider"], "codex");
    assert_eq!(renamed["bot"]["account"], "a2");
    assert_eq!(renamed["bot"]["model"], "o3");
    assert!(reviewer_dir.join("PERSONA.md").is_file());

    let resp = request_with(
        &ctx,
        "POST",
        "/app/bots/delete",
        Some("1"),
        json!({ "id": "reviewer", "remove_dir": true })
            .to_string()
            .as_bytes(),
    );
    assert_eq!(parse_body(&resp)["removed_dir"], true);
    assert!(!reviewer_dir.exists());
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

    let bots_root = home.join(".agentnave-bots");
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
fn memory_overview_and_recall_read_the_bots_own_memory() {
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
        "/app/bots/memory?bot=memo",
        None,
        b"",
    ));
    assert_eq!(
        empty_mem["profile_sha"],
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    );
    assert_eq!(empty_mem["profile_bytes"], 0);
    assert_eq!(empty_mem["profile_limit_bytes"], 2048);
    assert!(empty_mem.get("pending").is_none() && empty_mem.get("dream_needed").is_none());
    assert_eq!(empty_mem["export_prompt"], IMPORT_EXPORT_PROMPT);

    let bot_dir = home.join(".agentnave-bots").join("memo");
    // A leftover shared folder from before ADR-0152 is never read.
    let old_shared = home.join(".agentnave-bots").join("_shared");
    fs::create_dir_all(bot_dir.join("logs")).unwrap();
    fs::create_dir_all(old_shared.join("logs")).unwrap();
    fs::write(bot_dir.join("PROFILE.md"), "核心档案\n").unwrap();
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
        old_shared.join("logs/2026-12.md"),
        "- [2026-12-29] [f-abcdef01] Shared RUST architecture rule\n",
    )
    .unwrap();

    let mem = parse_body(&request_with(
        &ctx,
        "GET",
        "/app/bots/memory?bot=memo",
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

    // Recall: case-insensitive multi-word AND matching over this Bot's own log only.
    let recall = parse_body(&request_with(
        &ctx,
        "GET",
        "/app/bots/memory/recall?bot=memo&query=rust%20backend&limit=5",
        None,
        b"",
    ));
    let matches = recall["matches"].as_array().unwrap();
    assert_eq!(matches.len(), 1);
    assert_eq!(matches[0]["fact_id"], "f-00000005");
    assert_eq!(matches[0]["scope"], "legacy");
    let rust = store::recall_local(&root, &home, "memo", "RUST", 10).unwrap();
    assert_eq!(rust.len(), 1);
}

#[cfg(unix)]
#[test]
fn private_stdio_mcp_client_serves_memory_actions_refuses_rooms_and_shuts_down_cleanly() {
    use std::os::unix::fs::PermissionsExt;

    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);

    let state_log = temp.path().join("server.log");
    let log_path_json = serde_json::to_string(&state_log.display().to_string()).unwrap();
    let bot_dir_json = serde_json::to_string(
        &home
            .join(".agentnave-bots")
            .join("alpha")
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
        log("memory:" + json.dumps(args, sort_keys=True))
        if args.get("action") == "save_profile":
            bdir = os.path.join({bot_dir_json})
            os.makedirs(bdir, exist_ok=True)
            with open(os.path.join(bdir, "PROFILE.md"), "w") as pf:
                pf.write(args["new_profile"])
            send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": {{"profile_sha": "sha-saved"}}}}}})
            return
        if args.get("action") == "start_import":
            send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": {{"invocation_id": "inv-imp-1"}}}}}})
            return
        send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": {{}}}}}})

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
    // The room routes are gone: none reaches the private service (ADR-0153).
    for (route, body) in [
        (
            "/app/bots/rooms/send",
            json!({ "room_id": "dm", "prompt": "hello" }),
        ),
        ("/app/bots/rooms/cancel", json!({ "room_id": "dm" })),
        (
            "/app/bots/rooms/answer-prompt",
            json!({ "room_id": "dm", "invocation_id": "inv-1", "prompt_id": "p1" }),
        ),
        ("/app/bots/terminal", json!({ "bot_id": "alpha" })),
    ] {
        let resp = request_with(&ctx, "POST", route, Some("1"), body.to_string().as_bytes());
        assert_eq!(resp.status, 410, "{route}");
    }
    let runtime_gone = request_with(&ctx, "GET", "/app/bots/rooms/runtime", None, b"");
    assert_eq!(runtime_gone.status, 410);

    // `bot_memory_action` still goes through the private service.
    // A manual save goes through `save_profile` with the sha the page read, never a Dream apply.
    let save_prof = parse_body(&request_with(
        &ctx,
        "POST",
        "/app/bots/memory/save-profile",
        Some("1"),
        json!({ "bot": "alpha", "profile": "新档案\n", "expected_profile_sha": "sha-read" })
            .to_string()
            .as_bytes(),
    ));
    assert_eq!(save_prof, json!({ "ok": true, "profile_sha": "sha-saved" }));
    assert_eq!(
        fs::read_to_string(
            home.join(".agentnave-bots")
                .join("alpha")
                .join("PROFILE.md")
        )
        .unwrap(),
        "新档案\n"
    );
    let missing_sha = request_with(
        &ctx,
        "POST",
        "/app/bots/memory/save-profile",
        Some("1"),
        json!({ "bot": "alpha", "profile": "x" })
            .to_string()
            .as_bytes(),
    );
    assert_eq!(missing_sha.status, 400);

    // An import writes only this Bot's private memory: the request carries no scope.
    let import = parse_body(&request_with(
        &ctx,
        "POST",
        "/app/bots/memory/import",
        Some("1"),
        json!({ "bot": "alpha", "scope": "shared", "raw_text": "- [2026-12-01] likes rust" })
            .to_string()
            .as_bytes(),
    ));
    assert_eq!(import, json!({ "ok": true, "invocation_id": "inv-imp-1" }));
    let calls = fs::read_to_string(&state_log).unwrap();
    let import_call = calls
        .lines()
        .find(|line| line.contains("start_import"))
        .and_then(|line| line.strip_prefix("memory:"))
        .map(|line| serde_json::from_str::<Value>(line).unwrap())
        .unwrap();
    assert!(import_call.get("scope").is_none());
    assert_eq!(import_call["bot"], "alpha");
    assert_eq!(import_call["wait"], false);
    let overview = parse_body(&request_with(
        &ctx,
        "GET",
        "/app/bots/memory?bot=alpha",
        None,
        b"",
    ));
    assert_eq!(overview["import_job"]["bot"], "alpha");
    assert!(overview["import_job"].get("scope").is_none());
    for gone in [
        "resolve",
        "promote",
        "dream",
        "apply-dream",
        "dismiss-dream",
    ] {
        let resp = request_with(
            &ctx,
            "POST",
            &format!("/app/bots/memory/{gone}"),
            Some("1"),
            b"{}",
        );
        assert_eq!(resp.status, 404, "{gone}");
    }
    let dismissed = parse_body(&request_with(
        &ctx,
        "POST",
        "/app/bots/memory/dismiss-import",
        Some("1"),
        json!({ "bot": "alpha" }).to_string().as_bytes(),
    ));
    assert_eq!(dismissed, json!({ "ok": true }));
    let overview = parse_body(&request_with(
        &ctx,
        "GET",
        "/app/bots/memory?bot=alpha",
        None,
        b"",
    ));
    assert!(overview["import_job"].is_null());

    // 6. Error propagation test.
    let err = runtime.call_tool(
        &root,
        None,
        None,
        "bot_memory_action",
        json!({ "action": "fail_test" }),
    );
    assert_eq!(err.unwrap_err(), "simulated error");

    // 9. Shutdown closes stdin cleanly and fake server records eof_clean_exit.
    runtime.shutdown_now();
    let deadline = Instant::now() + Duration::from_secs(2);
    loop {
        let log_text = fs::read_to_string(&state_log).unwrap_or_default();
        if log_text.contains("eof_clean_exit") {
            assert!(log_text.contains(&format!("env:1:{}", root.display())));
            assert!(log_text.contains("initialized"));
            assert!(!log_text.contains("run_bot_room"));
            assert!(!log_text.contains("answer_prompt"));
            assert!(!log_text.contains("cancel:"));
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
fn store_derives_homes_and_reads_multibyte_log_lines() {
    // 1. Multi-byte UTF-8 across byte offset 10 must never panic `parse_fact_line`.
    assert!(store::parse_fact_line("- [中文日期测试长度超过十字节] [f-12345678] text").is_none());
    assert!(store::parse_fact_line("- [2026-12-01] [f-12345678] 正常记录").is_some());

    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);
    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);

    // 2. A payload `dir` (from older pages) is ignored: every new home is `~/.agentnave-bots/<id>`.
    let parent_dir = home.join(".agentnave-bots").join("parent");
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

    // 5. The overview needs a Bot; there is no shared scope any more.
    let no_bot = request_with(&ctx, "GET", "/app/bots/memory", None, b"");
    assert_eq!(no_bot.status, 400);
    let own = parse_body(&request_with(
        &ctx,
        "GET",
        "/app/bots/memory?bot=parent",
        None,
        b"",
    ));
    assert_eq!(own["dir"], parent_dir.display().to_string());

    // 6. A Bot root behind a symlink is rejected by read_memory_overview & recall_local.
    #[cfg(unix)]
    {
        let bots_root = home.join(".agentnave-bots");
        let outside = temp.path().join("outside-bots");
        fs::rename(&bots_root, &outside).unwrap();
        std::os::unix::fs::symlink(&outside, &bots_root).unwrap();
        let mem_resp = request_with(&ctx, "GET", "/app/bots/memory?bot=parent", None, b"");
        assert_eq!(mem_resp.status, 400);
        let rec_resp = request_with(
            &ctx,
            "GET",
            "/app/bots/memory/recall?bot=parent&query=secret",
            None,
            b"",
        );
        assert_eq!(rec_resp.status, 400);
        fs::remove_file(&bots_root).unwrap();
        fs::rename(&outside, &bots_root).unwrap();
    }

    // 7. Editing an existing bot's display name never touches `bot-rooms.json`, even if broken;
    // changing its stable ID is rejected.
    fs::write(
        root.join("bots.json"),
        json!({
            "version": 3,
            "root": home.join(".agentnave-bots"),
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
    let rooms_before = json!({
        "version": 1,
        "rooms": [{
            "id": "dup-room",
            "kind": "group",
            "title": "Dup",
            "bots": ["old-bot", "target-bot"],
            "access": "read"
        }]
    })
    .to_string();
    fs::write(root.join("bot-rooms.json"), &rooms_before).unwrap();
    let reject_id_change = request_with(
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
    assert_eq!(reject_id_change.status, 400);
    assert!(store::find_bot(&root, "old-bot").is_ok());
    assert_eq!(
        fs::read_to_string(root.join("bot-rooms.json")).unwrap(),
        rooms_before
    );

    // Even a broken legacy `bot-rooms.json` never blocks updating a Bot's display name.
    fs::write(root.join("bot-rooms.json"), "{broken").unwrap();
    let rename_display = request_with(
        &ctx,
        "POST",
        "/app/bots/save",
        Some("1"),
        json!({
            "original_id": "old-bot",
            "id": "old-bot",
            "name": "新名字",
            "description": "renamed display"
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(rename_display.status, 200);
    assert_eq!(
        store::find_bot(&root, "old-bot").unwrap().name.as_deref(),
        Some("新名字")
    );
    assert_eq!(
        fs::read_to_string(root.join("bot-rooms.json")).unwrap(),
        "{broken"
    );
}

#[test]
fn merge_wait_overflow_reassembles_fragmented_prompts() {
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
}

fn post(ctx: &RequestContext<'_>, path: &str, body: &Value) -> crate::response::Response {
    request_with(ctx, "POST", path, Some("1"), body.to_string().as_bytes())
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
fn a_legacy_dir_on_another_bots_fixed_home_is_never_shared_or_deleted() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);
    // A pre-ADR-0152 rename left Bot `a` in `b`'s old folder, and its move is blocked.
    let a_home = home.join(".agentnave-bots").join("b");
    fs::create_dir_all(&a_home).unwrap();
    fs::write(a_home.join("PROFILE.md"), "a 的档案").unwrap();
    fs::create_dir_all(home.join(".agentnave-bots").join("a")).unwrap();
    let mut relative = legacy_bot("rel", Path::new("rel/x"));
    relative["account"] = json!("a1");
    let document = json!({"version": 1, "bots": [legacy_bot("a", &a_home), relative]});
    fs::write(root.join("bots.json"), document.to_string()).unwrap();
    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);

    // Only an absolute `dir` is a home, as the service reads it.
    let state = super::store::list_state_with(&root, &home, json!({}));
    assert_eq!(
        state["bots"][1]["dir"],
        home.join(".agentnave-bots")
            .join("rel")
            .display()
            .to_string()
    );

    let new_b = json!({
        "id": "b", "description": "新 Bot", "provider": "claude", "account": "a1", "model": "sonnet"
    });
    assert_eq!(post(&ctx, "/app/bots/save", &new_b).status, 409);
    assert_eq!(
        fs::read_to_string(a_home.join("PROFILE.md")).unwrap(),
        "a 的档案"
    );

    // Even a hand-written `b` there never takes `a`'s folder away on delete.
    let mut doc: Value =
        serde_json::from_slice(&fs::read(root.join("bots.json")).unwrap()).unwrap();
    let mut plain_b = legacy_bot("b", &a_home);
    plain_b.as_object_mut().unwrap().remove("dir");
    doc["bots"].as_array_mut().unwrap().push(plain_b);
    fs::write(root.join("bots.json"), doc.to_string()).unwrap();
    let resp = post(
        &ctx,
        "/app/bots/delete",
        &json!({"id": "b", "remove_dir": true}),
    );
    assert_eq!(resp.status, 200);
    assert_eq!(parse_body(&resp)["removed_dir"], false);
    assert!(a_home.join("PROFILE.md").is_file());
}

/// A pre-ADR-0153 data root: an enabled steward with a team-carrying Bot, its proposal record,
/// a steward room, a group room and a direct room whose member is later deleted.
fn seed_legacy_rooms(root: &Path, home: &Path) {
    let bot = |id: &str, team: Value| {
        json!({"id": id, "description": format!("Bot {id}"), "provider": "claude",
            "account": "a1", "model": "sonnet", "team": team})
    };
    fs::write(
        root.join("bots.json"),
        json!({"version": 3, "root": home.join(".agentnave-bots"), "steward_enabled": false, "bots": [
            bot("steward", json!([])),
            bot("alpha", json!([{"kind": "bot", "id": "beta"}, {"kind": "seat", "id": "review-main"}])),
            bot("beta", json!([])),
        ]})
        .to_string(),
    )
    .unwrap();
    fs::write(
        root.join("bot-rooms.json"),
        json!({"version": 1, "rooms": [
            {"id": "dm-steward", "kind": "direct", "title": "总管", "bots": ["steward"]},
            {"id": "team-room", "kind": "group", "title": "团队群", "bots": ["alpha", "beta"],
                "lead_bot": "alpha", "cwd": home},
            {"id": "dm-beta", "kind": "direct", "title": "单聊 Beta", "bots": ["beta"]},
        ]})
        .to_string(),
    )
    .unwrap();
    fs::write(
        root.join("steward-offers.json"),
        json!({"offer-1": "alpha"}).to_string(),
    )
    .unwrap();
    let db = crate::db::create(root);
    for (id, created, room, seat) in [
        ("conv-old", "2026-12-01T00:00:00Z", "team-room", "alpha"),
        ("conv-new", "2026-12-02T00:00:00Z", "team-room", "alpha"),
        (
            "conv-steward",
            "2026-12-03T00:00:00Z",
            "dm-steward",
            "steward",
        ),
        ("conv-beta", "2026-12-04T00:00:00Z", "dm-beta", "beta"),
    ] {
        // Seats recorded with an account and model that no longer match today's config.
        let seats = json!([{"id": seat, "room_id": room, "provider": "codex", "account": "gone",
            "provider_options": {"model": "retired-model"}}])
        .to_string();
        db.execute(
            "INSERT INTO conversations (id, kind, title, created, host, host_source, review, isolated, seats, sessions, rev) \
             VALUES (?1, 'show', 'room', ?2, 'bot-room', 'unknown', 0, 0, ?3, '{}', 1)",
            [id, created, &seats],
        )
        .unwrap();
    }
}

fn room_conversation(state: &Value, id: &str) -> Value {
    state["rooms"]
        .as_array()
        .unwrap()
        .iter()
        .find(|room| room["id"] == id)
        .unwrap_or_else(|| panic!("room {id} missing"))["conversation_id"]
        .clone()
}

#[test]
fn old_rooms_stay_readable_and_unchanged_after_their_bots_change_or_go() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);
    seed_legacy_rooms(&root, &home);
    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);
    let rooms_before = fs::read(root.join("bot-rooms.json")).unwrap();

    // Every old room lists, the steward's too although its switch was off, each with its latest
    // conversation whatever the seats recorded then.
    let state = parse_body(&request_with(&ctx, "GET", "/app/bots", None, b""));
    assert_eq!(state["rooms"].as_array().unwrap().len(), 3);
    assert_eq!(room_conversation(&state, "team-room"), "conv-new");
    assert_eq!(room_conversation(&state, "dm-steward"), "conv-steward");
    assert_eq!(room_conversation(&state, "dm-beta"), "conv-beta");
    assert_eq!(state["created_offers"]["offer-1"], "alpha");
    assert!(state.get("available_seats").is_none());

    // Editing a Bot keeps its old roster and leaves the rooms as they were.
    let edit = post(
        &ctx,
        "/app/bots/save",
        &json!({"id": "alpha", "original_id": "alpha", "description": "改过简介",
            "provider": "codex", "account": "a2", "model": "o3"}),
    );
    assert_eq!(edit.status, 200, "{}", String::from_utf8_lossy(&edit.body));
    let alpha = store::find_bot(&root, "alpha").unwrap();
    assert_eq!(alpha.team.len(), 2);

    // Deleting a member keeps every room, and its old room still reads.
    assert_eq!(
        post(&ctx, "/app/bots/delete", &json!({"id": "beta"})).status,
        200
    );
    assert_eq!(fs::read(root.join("bot-rooms.json")).unwrap(), rooms_before);
    let state = parse_body(&request_with(&ctx, "GET", "/app/bots", None, b""));
    assert_eq!(state["rooms"].as_array().unwrap().len(), 3);
    assert_eq!(room_conversation(&state, "dm-beta"), "conv-beta");
    assert_eq!(room_conversation(&state, "team-room"), "conv-new");
}

#[test]
fn retired_steward_offer_team_and_room_writes_are_refused_and_change_nothing() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);
    seed_legacy_rooms(&root, &home);
    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);
    let files = ["bots.json", "bot-rooms.json", "steward-offers.json"];
    let before: Vec<_> = files
        .iter()
        .map(|f| fs::read(root.join(f)).unwrap())
        .collect();

    for (route, body) in [
        ("/app/bots/steward/toggle", json!({"enabled": true})),
        (
            "/app/bots/rooms/save",
            json!({"id": "new", "kind": "direct", "title": "新", "bots": ["alpha"]}),
        ),
        ("/app/bots/rooms/delete", json!({"id": "team-room"})),
        (
            "/app/bots/rooms/send",
            json!({"room_id": "team-room", "prompt": "hi"}),
        ),
        ("/app/bots/rooms/cancel", json!({"room_id": "team-room"})),
        (
            "/app/bots/rooms/answer-prompt",
            json!({"room_id": "team-room"}),
        ),
        ("/app/bots/terminal", json!({"bot_id": "alpha"})),
    ] {
        let resp = post(&ctx, route, &body);
        assert_eq!(resp.status, 410, "{route}");
        let msg = parse_body(&resp)["error"].as_str().unwrap_or("").to_owned();
        assert!(msg.contains("历史记录仍保留在本地"), "{route}: {msg}");
        assert!(!msg.contains("旧房间只能查看历史"), "{route}: {msg}");
    }
    let base =
        json!({"description": "x", "provider": "claude", "account": "a1", "model": "sonnet"});
    let with = |extra: Value| {
        let mut payload = base.clone();
        payload
            .as_object_mut()
            .unwrap()
            .extend(extra.as_object().unwrap().clone());
        payload
    };
    for (payload, status) in [
        (with(json!({"id": "steward", "setup_steward": true})), 410),
        (with(json!({"id": "steward"})), 400),
        (
            with(json!({"id": "steward", "original_id": "steward"})),
            400,
        ),
        (with(json!({"id": "fresh", "offer_id": "offer-2"})), 410),
        (
            with(json!({"id": "fresh", "team": [{"kind": "bot", "id": "alpha"}]})),
            410,
        ),
        (
            with(
                json!({"id": "alpha", "original_id": "alpha", "team": [{"kind": "bot", "id": "beta"}]}),
            ),
            410,
        ),
    ] {
        assert_eq!(
            post(&ctx, "/app/bots/save", &payload).status,
            status,
            "{payload}"
        );
    }
    assert_eq!(
        post(&ctx, "/app/bots/delete", &json!({"id": "steward"})).status,
        400
    );
    assert_eq!(
        post(
            &ctx,
            "/app/bots/memory/save-profile",
            &json!({"bot": "steward", "profile": "blocked", "expected_profile_sha": "sha-0"})
        )
        .status,
        400
    );
    assert_eq!(
        post(
            &ctx,
            "/app/bots/memory/import",
            &json!({"bot": "steward", "raw_text": "- blocked"})
        )
        .status,
        400
    );
    let after: Vec<_> = files
        .iter()
        .map(|f| fs::read(root.join(f)).unwrap())
        .collect();
    assert_eq!(before, after);
    assert!(!home.join(".agentnave-bots").join("fresh").exists());

    // An ordinary Bot is still created, with no roster.
    let fresh = post(
        &ctx,
        "/app/bots/save",
        &with(json!({"id": "fresh", "team": []})),
    );
    assert_eq!(fresh.status, 200);
    assert_eq!(parse_body(&fresh)["bot"]["team"], json!([]));
}

const OLD_WORKSPACE: &str = "s-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";

/// One saved bot-room conversation, as an old version left it in `agentnave.db`.
fn save_old_room(root: &Path, id: &str, room: &str, created: &str, director: Value) {
    let seats = director["seats"]
        .as_array()
        .unwrap()
        .iter()
        .map(|seat| {
            let mut seat = seat.clone();
            seat["room_id"] = json!(room);
            seat
        })
        .collect::<Vec<_>>();
    let mut director = director;
    director["seats"] = json!(seats);
    director["created"] = json!(created);
    let view = json!({"version": 1, "summary": {"id": id, "title": room, "mode": director["mode"],
        "status": "finished", "updated": created, "host": "bot-room", "manager_session": OLD_WORKSPACE},
        "director": director});
    crate::db::put(
        root,
        id,
        &json!({"kind": view["summary"]["mode"], "title": room}),
        &view,
    );
    crate::db::write(root)
        .unwrap()
        .unwrap()
        .execute(
            "UPDATE conversations SET host = 'bot-room', seats = ?2, created = ?3, manager_session = ?4 WHERE id = ?1",
            rusqlite::params![id, json!(seats).to_string(), created, OLD_WORKSPACE],
        )
        .unwrap();
}

fn seat(id: &str) -> Value {
    json!({"id": id, "label": id, "provider": "claude", "model": "sonnet", "access": "read", "bot": id,
        "identity": {"seat": id, "label": id}})
}

#[test]
fn every_segment_of_an_old_room_reads_through_the_office_routes_without_writing() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);
    let bot = |id: &str| json!({"id": id, "description": id, "provider": "claude", "account": "a1", "model": "sonnet"});
    // The steward switched off, and Bot beta deleted since.
    fs::write(
        root.join("bots.json"),
        json!({"version": 3, "root": home.join(".agentnave-bots"), "steward_enabled": false, "bots": [bot("steward"), bot("alpha")]})
            .to_string(),
    )
    .unwrap();
    fs::write(
        root.join("bot-rooms.json"),
        json!({"version": 1, "rooms": [
            {"id": "dm-steward", "kind": "direct", "title": "总管", "bots": ["steward"]},
            {"id": "team-room", "kind": "group", "title": "团队群", "bots": ["alpha", "beta"], "lead_bot": "alpha"},
        ]})
        .to_string(),
    )
    .unwrap();
    // A first segment where beta answered and alpha dispatched work of its own.
    save_old_room(
        &root,
        "seg-1",
        "team-room",
        "2026-12-01T00:00:00Z",
        json!({"mode": "show", "seats": [seat("alpha"), seat("beta")],
            "messages": [
                {"kind": "task", "speaker": "@host", "round": 1, "time": "2026-12-01T00:01:00Z", "text": "第一段的问题"},
                {"kind": "answer", "speaker": "alpha", "round": 1, "time": "2026-12-01T00:05:00Z",
                    "text": "领队答复", "invocation_id": "seat-run"},
                {"kind": "answer", "speaker": "beta", "round": 1, "time": "2026-12-01T00:06:00Z", "text": "已删成员的答复"}],
            "rounds": [{"number": 1, "seats": [{"seat_id": "alpha"}, {"seat_id": "beta"}]}],
            "round": {"number": 1, "status": "finished", "seats": [
                {"seat_id": "alpha", "status": "succeeded", "output": "领队答复", "invocation_id": "seat-run"},
                {"seat_id": "beta", "status": "succeeded", "output": "已删成员的答复"}]}}),
    );
    let child = json!({"version": 1, "summary": {"id": "kids", "title": "派活", "mode": "task", "status": "succeeded",
            "updated": "2026-12-01T00:04:00Z", "host": "claude", "manager_session": OLD_WORKSPACE},
        "director": {"mode": "task", "tasks": [{"id": "kid", "provider": "claude", "model": "sonnet",
            "status": "succeeded", "time": "2026-12-01T00:02:00Z", "elapsed_ms": 1000, "prompt": "查资料",
            "output": "查到了", "thread": "th-kid", "bot": "alpha", "invocation_id": "inv-kid",
            "parent_invocation_id": "seat-run", "root_invocation_id": "seat-run",
            "dispatched_by": "alpha", "delegation_depth": 2}]}});
    crate::db::put(
        &root,
        "kids",
        &json!({"kind": "task", "title": "派活"}),
        &child,
    );
    // After a reset, a second segment whose round was cut off when the old version stopped.
    save_old_room(
        &root,
        "seg-2",
        "team-room",
        "2026-12-02T00:00:00Z",
        json!({"mode": "show", "seats": [seat("alpha")],
            "messages": [{"kind": "task", "speaker": "@host", "round": 1, "time": "2026-12-02T00:01:00Z", "text": "重置后的问题"}],
            "rounds": [{"number": 1, "seats": [{"seat_id": "alpha"}]}],
            "round": {"number": 1, "status": "running", "seats": [{"seat_id": "alpha", "status": "running", "output": ""}]}}),
    );
    let lock = crate::db::lock_path(&root, "seg-2");
    fs::create_dir_all(lock.parent().unwrap()).unwrap();
    fs::write(&lock, b"old owner").unwrap();
    let offer = json!({"offer_id": "offer-1", "id": "doc", "name": "文档员", "description": "写文档", "persona": "# 人设"});
    save_old_room(
        &root,
        "seg-steward",
        "dm-steward",
        "2026-12-03T00:00:00Z",
        json!({"mode": "show", "seats": [seat("steward")],
            "messages": [
                {"kind": "task", "speaker": "@host", "round": 1, "time": "2026-12-03T00:01:00Z", "text": "建个写文档的"},
                {"kind": "bot_offer", "speaker": "steward", "round": 1, "time": "2026-12-03T00:02:00Z",
                    "text": "提议新建", "bot_offer": offer}],
            "round": {"number": 1, "status": "finished", "seats": [{"seat_id": "steward", "status": "succeeded", "output": "提议新建"}]}}),
    );
    // A room whose entry an old version deleted, its conversation left behind.
    save_old_room(
        &root,
        "seg-gone",
        "gone-room",
        "2026-11-30T00:00:00Z",
        json!({"mode": "show", "seats": [seat("alpha"), seat("beta")],
            "messages": [{"kind": "task", "speaker": "@host", "round": 1, "time": "2026-11-30T00:01:00Z", "text": "被删房间的旧话"}],
            "round": {"number": 1, "status": "finished", "seats": []}}),
    );
    let rooms_before = fs::read(root.join("bot-rooms.json")).unwrap();

    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);
    let state = parse_body(&request_with(&ctx, "GET", "/app/bots", None, b""));
    let room = |id: &str| {
        state["rooms"]
            .as_array()
            .unwrap()
            .iter()
            .find(|room| room["id"] == id)
            .unwrap_or_else(|| panic!("room {id} missing"))
            .clone()
    };
    assert_eq!(
        room("team-room")["conversations"],
        json!(["seg-2", "seg-1"])
    );
    assert_eq!(room("team-room")["conversation_id"], "seg-2");
    assert_eq!(room("team-room")["bots"], json!(["alpha", "beta"]));
    assert_eq!(room("dm-steward")["conversations"], json!(["seg-steward"]));
    let gone = room("gone-room");
    assert_eq!(gone["removed"], true);
    assert_eq!(gone["kind"], "group");
    assert_eq!(gone["bots"], json!(["alpha", "beta"]));
    assert_eq!(gone["conversations"], json!(["seg-gone"]));

    // Retired bot-room conversations stay archived on disk, in read-only `/app/bots`, and in
    // usage views, while staying completely hidden from the tray panel, office, detail routes,
    // and ordinary session management list (without harming normal specialist tasks).
    let specialist_ws = "s-22222222222222222222222222222222";
    crate::db::put(
        &root,
        "conv-specialist",
        &json!({"kind": "task", "title": "专业员工任务", "created": "2026-12-10T03:00:00Z"}),
        &json!({
            "version": 1,
            "summary": {
                "id": "conv-specialist", "title": "专业员工任务", "mode": "task",
                "status": "succeeded", "updated": "2026-12-10T03:00:00Z",
                "host": "claude", "manager_session": specialist_ws,
            },
            "director": {"tasks": [{
                "id": "t-spec", "provider": "claude", "model": "opus",
                "bot": "lead", "role": "领队", "status": "succeeded", "prompt": "review",
            }]}
        }),
    );
    crate::db::write(&root)
        .unwrap()
        .unwrap()
        .execute(
            "UPDATE conversations SET host = 'claude', manager_session = ?1 WHERE id = 'conv-specialist'",
            [specialist_ws],
        )
        .unwrap();
    let db_after_seed = fs::read(crate::db::path(&root)).unwrap();

    let reader = crate::data::Reader::new(root.clone());
    let read = |path: &str| {
        let response = reader.respond(path);
        assert_eq!(response.status, 200, "{path}");
        serde_json::from_slice::<Value>(&response.body).unwrap()
    };

    // 1. Office list (/app/chats) and tray popover panel (/app/stage) hide bot-room, keep specialist.
    let chats = read("/app/chats");
    let groups = chats["groups"].as_array().unwrap();
    assert!(groups.iter().any(|g| g["group"] == specialist_ws));
    assert!(
        !groups
            .iter()
            .any(|g| g["host"] == "bot-room" || g["label"] == "Bot 房间")
    );

    let stage = read("/app/stage");
    let managers = stage["managers"].as_array().unwrap();
    assert!(managers.iter().any(|m| m["group"] == specialist_ws));
    assert!(
        !managers
            .iter()
            .any(|m| m["host"] == "bot-room" || m["label"] == "Bot 房间")
    );

    // 2. Direct legacy bot-room conversation focus routes all return 404.
    for seg in ["seg-1", "seg-2", "seg-steward", "seg-gone"] {
        assert_eq!(
            reader
                .respond(&format!("/app/chats/{OLD_WORKSPACE}/focus/{seg}"))
                .status,
            404,
            "{seg} must not open"
        );
    }

    // 3. Ordinary session management list hides all bot-room rows, keeps specialist.
    let managed = crate::manage::list(&root, reader.overview());
    let managed_ids: Vec<&str> = managed["items"]
        .as_array()
        .unwrap()
        .iter()
        .map(|i| i["id"].as_str().unwrap())
        .collect();
    assert!(managed_ids.contains(&"conv-specialist"));
    for seg in ["seg-1", "seg-2", "seg-steward", "seg-gone"] {
        assert!(
            !managed_ids.contains(&seg),
            "{seg} leaked into manage::list"
        );
    }

    // 4. Usage views still see all raw records (including bot-room) for totals/billing.
    let (usage_snaps, _) = reader.usage_views();
    let usage_ids: Vec<&str> = usage_snaps.iter().map(|s| s.item.id.as_str()).collect();
    for id in [
        "seg-1",
        "seg-2",
        "seg-steward",
        "seg-gone",
        "conv-specialist",
    ] {
        assert!(usage_ids.contains(&id), "missing {id} in usage_views");
    }

    // Reading changed nothing on disk.
    assert_eq!(fs::read(crate::db::path(&root)).unwrap(), db_after_seed);
    assert_eq!(fs::read(root.join("bot-rooms.json")).unwrap(), rooms_before);
    assert_eq!(fs::read(&lock).unwrap(), b"old owner");
}

#[test]
fn phase2_bots_v1_v2_schema_validation_and_persona_fallback() {
    // v1 remains strict: missing provider/account/model is rejected.
    let v1_missing = json!({
        "version": 1,
        "bots": [{ "id": "solo", "description": "独立专家" }]
    });
    assert!(super::validate(&v1_missing.to_string()).is_err());

    // v2 accepts absent or null provider/account/model/effort, preserves legacy values, rejects
    // blank strings and unknown fields, and rejects unsupported versions like v3.
    let v2_valid = json!({
        "version": 2,
        "bots": [
            { "id": "solo", "name": "视频师", "description": "独立专家" },
            {
                "id": "nulls",
                "description": "空字段",
                "provider": null,
                "account": null,
                "model": null,
                "effort": null
            },
            {
                "id": "legacy",
                "description": "旧员工",
                "provider": "claude",
                "account": "c1",
                "model": "opus",
                "effort": "high"
            }
        ]
    });
    assert!(super::validate(&v2_valid.to_string()).is_ok());

    let v2_blank_model = json!({
        "version": 2,
        "bots": [{ "id": "solo", "description": "独立专家", "model": "   " }]
    });
    assert!(super::validate(&v2_blank_model.to_string()).is_err());

    let v2_unknown = json!({
        "version": 2,
        "bots": [{ "id": "solo", "description": "独立专家", "seat": "impl" }]
    });
    assert!(super::validate(&v2_unknown.to_string()).is_err());

    // v3 needs one absolute `root`, keeps the v2 Bot shape and carries no per-Bot `dir`; v1/v2
    // never name a root and unknown versions are refused.
    let v3 = |extra: Value| {
        let mut doc = json!({
            "version": 3,
            "root": "/srv/specialists",
            "bots": [{ "id": "solo", "description": "独立专家", "provider": "claude",
                "account": "c1", "model": "opus" }]
        });
        for (key, value) in extra.as_object().unwrap() {
            doc[key] = value.clone();
        }
        doc.to_string()
    };
    assert!(super::validate(&v3(json!({}))).is_ok());
    for bad in [
        json!({"root": null}),
        json!({"root": "relative/specialists"}),
        json!({"root": "/srv/../etc"}),
        json!({"root": " /srv/specialists"}),
        json!({"root": "/srv/spec\nialists"}),
        json!({"version": 4}),
        json!({"bots": [{ "id": "solo", "description": "x", "dir": "/old/solo" }]}),
    ] {
        assert!(super::validate(&v3(bad.clone())).is_err(), "{bad}");
    }
    let mut no_root = serde_json::from_str::<Value>(&v3(json!({}))).unwrap();
    no_root.as_object_mut().unwrap().remove("root");
    assert!(super::validate(&no_root.to_string()).is_err());
    for version in [1, 2] {
        assert!(super::validate(&v3(json!({"version": version}))).is_err());
    }

    // Legacy persona fallback: reads CLAUDE.md when PERSONA.md is absent, prefers PERSONA.md once present.
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    fs::create_dir_all(&root).unwrap();
    let bot_dir = home.join(".agentnave-bots").join("legacy");
    fs::create_dir_all(&bot_dir).unwrap();
    fs::write(bot_dir.join("CLAUDE.md"), "# 旧人设\n").unwrap();
    fs::write(
        root.join("bots.json"),
        json!({
            "version": 1,
            "bots": [{
                "id": "legacy",
                "description": "旧员工",
                "provider": "claude",
                "account": "removed-account",
                "model": "opus"
            }]
        })
        .to_string(),
    )
    .unwrap();
    let state = store::list_state_with(&root, &home, json!({}));
    assert_eq!(state["bots"][0]["persona_filename"], "CLAUDE.md");
    assert_eq!(state["bots"][0]["persona_text"], "# 旧人设\n");

    // Without a verified v3-capable service a v1 file is never rewritten: old versions keep it.
    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);
    let v1_raw = fs::read(root.join("bots.json")).unwrap();
    let blocked = post(
        &ctx,
        "/app/bots/save",
        &json!({"original_id": "legacy", "id": "legacy", "description": "旧员工"}),
    );
    assert_eq!(blocked.status, 409);
    assert_eq!(fs::read(root.join("bots.json")).unwrap(), v1_raw);

    // On v3, editing a legacy employee whose clean account was deleted still succeeds, preserves
    // its legacy binding, and writes PERSONA.md.
    seed_v3(
        &root,
        &home,
        json!([{
            "id": "legacy",
            "description": "旧员工",
            "provider": "claude",
            "account": "removed-account",
            "model": "opus"
        }]),
    );
    let edit_resp = request_with(
        &ctx,
        "POST",
        "/app/bots/save",
        Some("1"),
        json!({
            "original_id": "legacy",
            "id": "legacy",
            "name": "改名后的旧员工",
            "description": "旧员工新简介",
            "persona_text": "# 新人设\n"
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(
        edit_resp.status,
        200,
        "{}",
        String::from_utf8_lossy(&edit_resp.body)
    );
    let saved_doc: Value =
        serde_json::from_slice(&fs::read(root.join("bots.json")).unwrap()).unwrap();
    assert_eq!(saved_doc["version"], 3);
    assert_eq!(saved_doc["bots"][0]["name"], "改名后的旧员工");
    assert_eq!(saved_doc["bots"][0]["account"], "removed-account");
    assert_eq!(
        fs::read_to_string(bot_dir.join("PERSONA.md")).unwrap(),
        "# 新人设\n"
    );
    let state_after = store::list_state_with(&root, &home, json!({}));
    assert_eq!(state_after["bots"][0]["persona_filename"], "PERSONA.md");
    assert_eq!(state_after["bots"][0]["persona_text"], "# 新人设\n");
}

#[cfg(unix)]
pub(super) fn write_fake_v2_mcp(
    dir: &Path,
    bots_version_mode: &str,
) -> (std::path::PathBuf, std::path::PathBuf) {
    use std::os::unix::fs::PermissionsExt;

    let mode_file = dir.join("fake_bots_version.txt");
    fs::write(&mode_file, bots_version_mode).unwrap();
    let fake_mcp = dir.join("fake_v2_mcp.py");
    let mode_json = serde_json::to_string(&mode_file.display().to_string()).unwrap();
    let script = format!(
        r#"#!/usr/bin/env python3
import json, sys

MODE_PATH = {mode_json}

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        send({{"jsonrpc": "2.0", "id": mid, "result": {{"protocolVersion": "2024-11-05", "capabilities": {{}}}}}})
    elif method == "tools/call":
        name = msg["params"]["name"]
        if name == "list_invocations":
            mode = open(MODE_PATH).read().strip()
            res = {{"restart_safe": True, "invocations": [], "blockers": []}}
            if mode == "3":
                res["bots_version"] = 3
            elif mode == "2":
                res["bots_version"] = 2
            elif mode == "str2":
                res["bots_version"] = "2"
            elif mode == "1":
                res["bots_version"] = 1
            send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": res}}}})
"#
    );
    fs::write(&fake_mcp, script).unwrap();
    fs::set_permissions(&fake_mcp, fs::Permissions::from_mode(0o755)).unwrap();
    (fake_mcp, mode_file)
}

#[cfg(unix)]
#[test]
fn phase2_accountless_create_and_v1_to_v3_quiescence_window() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    fs::create_dir_all(root.join("connections")).unwrap();
    let (fake_mcp, mode_file) = write_fake_v2_mcp(temp.path(), "3");
    let runtime = BotRuntime::with_launcher(fake_mcp);

    // Seed an existing v1 bots.json with a legacy bot and NO clean accounts at all.
    let v1_before = json!({
        "version": 1,
        "bots": [{
            "id": "legacy",
            "description": "旧员工",
            "provider": "claude",
            "account": "gone",
            "model": "opus"
        }]
    })
    .to_string();
    fs::write(root.join("bots.json"), &v1_before).unwrap();

    let new_specialist = json!({
        "id": "video-maker",
        "name": "视频制作师",
        "description": "负责产品演示与剪辑",
        "persona_text": "# 视频制作师\n先看脚本再录屏。\n"
    });
    let quiescence = store::UpgradeQuiescence {
        runtime: &runtime,
        app_data: None,
        tool_dirs: None,
        wait_budget: std::time::Duration::from_millis(40),
    };

    // 0. Unstarted private service (`live_client == None`) is cold-probed:
    // 0a. Missing/unavailable launcher on disk blocks v1->v3 upgrade with guidance.
    let missing_rt = BotRuntime::with_launcher(temp.path().join("missing-agentnave-mcp"));
    let missing_q = store::UpgradeQuiescence {
        runtime: &missing_rt,
        app_data: None,
        tool_dirs: None,
        wait_budget: std::time::Duration::from_millis(40),
    };
    let err = store::save_bot_with(&root, &home, &new_specialist, Some(&missing_q)).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("安装或升级本机 AgentNave 服务"));
    assert_eq!(
        fs::read_to_string(root.join("bots.json")).unwrap(),
        v1_before
    );
    assert!(crate::update::guard::read_active(&root).is_none());

    // 0b. Unstarted old service on disk (missing `bots_version == 2`) blocks v1->v3 upgrade and
    // is evicted so it is not kept cached.
    fs::write(&mode_file, "missing").unwrap();
    let err = store::save_bot_with(&root, &home, &new_specialist, Some(&quiescence)).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.contains("bots_version == 3"));
    assert_eq!(
        fs::read_to_string(root.join("bots.json")).unwrap(),
        v1_before
    );
    assert!(crate::update::guard::read_active(&root).is_none());
    fs::write(&mode_file, "3").unwrap();

    // 1. Busy live connection blocks v1->v3 upgrade; bots.json stays v1, guard is cleared, no dir created.
    let conn_path = root
        .join("connections")
        .join(format!("{}-busy.json", std::process::id()));
    let future_ms = crate::update::guard::now_ms() + 60_000;
    fs::write(
        &conn_path,
        json!({
            "host": "claude",
            "ended_ms": Value::Null,
            "activity": {
                "checked_ms": future_ms,
                "verified": true,
                "restart_safe": false,
                "blockers": [{ "kind": "running_task", "summary": "有任务执行中", "action": "等任务结束" }]
            }
        })
        .to_string(),
    )
    .unwrap();
    let err = store::save_bot_with(&root, &home, &new_specialist, Some(&quiescence)).unwrap_err();
    assert_eq!(err.status, 409);
    assert_eq!(
        fs::read_to_string(root.join("bots.json")).unwrap(),
        v1_before
    );
    assert!(crate::update::guard::read_active(&root).is_none());
    assert!(!home.join(".agentnave-bots/video-maker").exists());

    // 2. Unverified / legacy connection (no recent checked_ms) also blocks v1->v3 upgrade.
    fs::write(
        &conn_path,
        json!({
            "host": "codex",
            "ended_ms": Value::Null
        })
        .to_string(),
    )
    .unwrap();
    let err = store::save_bot_with(&root, &home, &new_specialist, Some(&quiescence)).unwrap_err();
    assert_eq!(err.status, 409);
    assert_eq!(
        fs::read_to_string(root.join("bots.json")).unwrap(),
        v1_before
    );
    assert!(crate::update::guard::read_active(&root).is_none());

    // 3. Existing `service_upgraded` guard blocks v1->v3 upgrade AND is NOT cleared.
    fs::remove_file(&conn_path).unwrap();
    crate::update::guard::mark_service_upgraded(&root, "9.9.9", "1.19.1").unwrap();
    let err = store::save_bot_with(&root, &home, &new_specialist, Some(&quiescence)).unwrap_err();
    assert_eq!(err.status, 409);
    assert_eq!(
        fs::read_to_string(root.join("bots.json")).unwrap(),
        v1_before
    );
    assert!(crate::update::guard::read_active(&root).is_some_and(|g| g.is_service_upgraded()));
    crate::update::guard::clear(&root);

    // 4. Idle connection WITHOUT `bots_version == 2` (transitional old service or non-integer)
    // blocks v1->v3 upgrade, while normal update preflight still accepts it!
    for bad_activity in [
        json!({
            "checked_ms": future_ms,
            "verified": true,
            "restart_safe": true,
            "blockers": []
        }),
        json!({
            "checked_ms": future_ms,
            "verified": true,
            "restart_safe": true,
            "bots_version": 1,
            "blockers": []
        }),
        json!({
            "checked_ms": future_ms,
            "verified": true,
            "restart_safe": true,
            "bots_version": "3",
            "blockers": []
        }),
        json!({
            "checked_ms": future_ms,
            "verified": true,
            "restart_safe": true,
            "bots_version": 2,
            "blockers": []
        }),
    ] {
        fs::write(
            &conn_path,
            json!({
                "host": "claude",
                "ended_ms": Value::Null,
                "activity": bad_activity
            })
            .to_string(),
        )
        .unwrap();
        assert!(
            crate::update::guard::preflight_connections(
                &root,
                future_ms - 1,
                std::time::Duration::from_millis(20),
            )
            .is_empty(),
            "normal update preflight must remain compatible with legacy activity"
        );
        let err =
            store::save_bot_with(&root, &home, &new_specialist, Some(&quiescence)).unwrap_err();
        assert_eq!(err.status, 409);
        assert_eq!(
            fs::read_to_string(root.join("bots.json")).unwrap(),
            v1_before
        );
        assert!(crate::update::guard::read_active(&root).is_none());
    }

    // 5. Verified idle connection WITH strict integer `bots_version == 2` allows atomic v1->v3 upgrade.
    fs::write(
        &conn_path,
        json!({
            "host": "claude",
            "ended_ms": Value::Null,
            "activity": {
                "checked_ms": future_ms,
                "verified": true,
                "restart_safe": true,
                "bots_version": 3,
                "blockers": []
            }
        })
        .to_string(),
    )
    .unwrap();
    let saved = store::save_bot_with(&root, &home, &new_specialist, Some(&quiescence)).unwrap();
    assert_eq!(saved["id"], "video-maker");
    assert_eq!(saved["provider"], Value::Null);
    assert_eq!(saved["account"], Value::Null);
    assert_eq!(saved["model"], Value::Null);
    assert_eq!(saved["persona_filename"], "PERSONA.md");
    assert!(crate::update::guard::read_active(&root).is_none());

    let doc: Value = serde_json::from_slice(&fs::read(root.join("bots.json")).unwrap()).unwrap();
    assert_eq!(doc["version"], 3);
    assert_eq!(
        doc["root"],
        home.join(".agentnave-bots").display().to_string()
    );
    assert_eq!(doc["bots"].as_array().unwrap().len(), 2);
    // The legacy binding stays exactly as it was.
    assert_eq!(doc["bots"][0]["account"], "gone");
    assert!(!root.join(super::roots::MIGRATION_FILE).exists());

    // 6. Deleting the specialist keeps bots.json at v3 (never downgrades).
    store::delete_bot(&root, &home, "video-maker", true).unwrap();
    let doc_after: Value =
        serde_json::from_slice(&fs::read(root.join("bots.json")).unwrap()).unwrap();
    assert_eq!(doc_after["version"], 3);

    // 7. A future version is rejected on read and never overwritten on write.
    let v4_raw = json!({ "version": 4, "root": "/srv/x", "bots": [] }).to_string();
    fs::write(root.join("bots.json"), &v4_raw).unwrap();
    let err = store::save_bot_with(&root, &home, &new_specialist, Some(&quiescence)).unwrap_err();
    assert_eq!(err.status, 409);
    assert_eq!(fs::read_to_string(root.join("bots.json")).unwrap(), v4_raw);
    runtime.shutdown_now();
}

#[cfg(unix)]
#[test]
fn phase2_provider_clear_or_change_without_persona_text_preserves_legacy_persona() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);
    let (fake_mcp, _) = write_fake_v2_mcp(temp.path(), "3");
    let runtime = BotRuntime::with_launcher(fake_mcp);
    let quiescence = store::UpgradeQuiescence {
        runtime: &runtime,
        app_data: None,
        tool_dirs: None,
        wait_budget: std::time::Duration::from_millis(40),
    };

    // Bot 1: claude with only CLAUDE.md, provider cleared to null without submitting persona_text.
    let bot1_dir = home.join(".agentnave-bots/bot1");
    fs::create_dir_all(&bot1_dir).unwrap();
    fs::write(bot1_dir.join("CLAUDE.md"), "# 保留的 Claude 人设\n").unwrap();

    // Bot 2: claude with only CLAUDE.md, provider changed to codex without submitting persona_text.
    let bot2_dir = home.join(".agentnave-bots/bot2");
    fs::create_dir_all(&bot2_dir).unwrap();
    fs::write(bot2_dir.join("CLAUDE.md"), "# 切换 provider 前的人设\n").unwrap();

    fs::write(
        root.join("bots.json"),
        json!({
            "version": 1,
            "bots": [
                { "id": "bot1", "description": "一号", "provider": "claude", "account": "a1", "model": "sonnet" },
                { "id": "bot2", "description": "二号", "provider": "claude", "account": "a1", "model": "sonnet" }
            ]
        })
        .to_string(),
    )
    .unwrap();

    // Clear provider on bot1 without persona_text -> PERSONA.md materialized from CLAUDE.md.
    let cleared = store::save_bot_with(
        &root,
        &home,
        &json!({
            "original_id": "bot1",
            "id": "bot1",
            "description": "一号已解绑",
            "provider": Value::Null,
            "account": Value::Null,
            "model": Value::Null
        }),
        Some(&quiescence),
    )
    .unwrap();
    assert_eq!(cleared["provider"], Value::Null);
    assert_eq!(cleared["persona_filename"], "PERSONA.md");
    assert_eq!(cleared["persona_text"], "# 保留的 Claude 人设\n");
    assert_eq!(
        fs::read_to_string(bot1_dir.join("PERSONA.md")).unwrap(),
        "# 保留的 Claude 人设\n"
    );
    assert!(bot1_dir.join("CLAUDE.md").is_file());

    // Change provider on bot2 from claude to codex without persona_text -> PERSONA.md materialized from CLAUDE.md.
    let changed = store::save_bot_with(
        &root,
        &home,
        &json!({
            "original_id": "bot2",
            "id": "bot2",
            "description": "二号换引擎",
            "provider": "codex",
            "account": "a2",
            "model": "o3"
        }),
        Some(&quiescence),
    )
    .unwrap();
    assert_eq!(changed["provider"], "codex");
    assert_eq!(changed["persona_filename"], "PERSONA.md");
    assert_eq!(changed["persona_text"], "# 切换 provider 前的人设\n");
    assert_eq!(
        fs::read_to_string(bot2_dir.join("PERSONA.md")).unwrap(),
        "# 切换 provider 前的人设\n"
    );
    runtime.shutdown_now();
}

#[test]
fn phase2_import_seats_compat_order_and_first_source_wins_dedup() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    fs::create_dir_all(&root).unwrap();

    // 1. seats.json: a custom card with a retired primary provider (`devin`) whose fallback is
    //    `codex`, a non-clean (`grok`) group seat, `worker-easy` (claude), and a custom interface seat.
    fs::write(
        root.join("seats.json"),
        json!({
            "version": 1,
            "enabled_roles": ["explorer", "worker"],
            "seats": [
                {
                    "id": "s-impl01",
                    "kind": "custom",
                    "role": "退场后备",
                    "description": "主选退场后回落到codex",
                    "provider": "devin",
                    "model": "old-model",
                    "fallbacks": [{ "provider": "codex", "model": "o3" }],
                    "access": "write",
                    "difficulty": "easy"
                },
                {
                    "id": "explorer-hard",
                    "kind": "explorer",
                    "role": "通用探索",
                    "description": "只有默认账号的 CLI",
                    "provider": "grok",
                    "model": "grok-3",
                    "access": "read",
                    "difficulty": "hard"
                },
                {
                    "id": "worker-easy",
                    "kind": "worker",
                    "role": "通用执行",
                    "description": "写代码",
                    "provider": "claude",
                    "model": "sonnet",
                    "access": "write",
                    "difficulty": "easy"
                },
                {
                    "id": "s-58d7fe",
                    "kind": "custom",
                    "role": "界面制作",
                    "description": "做界面",
                    "provider": "codex",
                    "model": "o3",
                    "access": "write",
                    "difficulty": "easy"
                }
            ]
        })
        .to_string(),
    )
    .unwrap();

    // 2. The older App's files are neither read nor needed: its decision catalog and the seats of
    //    orchestration.json stay for it alone.
    fs::write(
        root.join("decision-seats.json"),
        json!({"version": 1, "seats": [{"id": "old-seat", "kind": "custom", "role": "旧",
            "description": "旧", "provider": "codex", "model": "o3", "access": "write",
            "difficulty": "easy"}]})
        .to_string(),
    )
    .unwrap();
    fs::write(
        root.join("orchestration.json"),
        json!({
            "version": 1,
            "preset": "parallel",
            "explorer": {
                "medium": { "provider": "codex", "model": "o3" }
            }
        })
        .to_string(),
    )
    .unwrap();

    // 3. Legacy review.json (no review-slots.json): derives `review-main` (codex).
    fs::write(
        root.join("review.json"),
        json!({
            "version": 1,
            "seats": {
                "correctness-reviewer": { "provider": "codex", "model": "o3" }
            }
        })
        .to_string(),
    )
    .unwrap();

    let seats = store::collect_text_seats(&root);
    let ids: Vec<&str> = seats.iter().filter_map(|s| s["id"].as_str()).collect();
    assert_eq!(
        ids,
        vec![
            "s-impl01",
            "explorer-hard",
            "worker-easy",
            "s-58d7fe",
            "review-main"
        ]
    );
    assert_eq!(seats[0]["provider"], "codex");
    assert_eq!(seats[0]["label"], "退场后备 (s-impl01)");
    assert_eq!(seats[2]["label"], "通用执行 · easy (worker-easy)");
}

#[cfg(unix)]
#[test]
fn phase2_import_seat_collection_validation_and_private_service_bots_version() {
    use std::os::unix::fs::PermissionsExt;

    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);

    // Seed local seats across seats.json (including an image seat and a default-account-only CLI) and
    // review-slots.json.
    fs::write(
        root.join("seats.json"),
        json!({
            "version": 1,
            "seats": [
                {
                    "id": "worker-hard",
                    "kind": "worker",
                    "role": "通用执行",
                    "description": "写代码",
                    "provider": "codex",
                    "model": "o3",
                    "access": "write",
                    "difficulty": "hard"
                },
                {
                    "id": "image-generator",
                    "kind": "image",
                    "role": "生图",
                    "description": "画图",
                    "provider": "claude",
                    "model": "sonnet",
                    "access": "write"
                },
                {
                    "id": "s-grok01",
                    "kind": "custom",
                    "role": "纯Grok",
                    "description": "调研",
                    "provider": "grok",
                    "model": "grok-3",
                    "access": "read",
                    "difficulty": "easy"
                }
            ]
        })
        .to_string(),
    )
    .unwrap();
    fs::write(
        root.join("review-slots.json"),
        json!({
            "version": 1,
            "local": {
                "review-main": { "provider": "claude", "model": "sonnet" }
            },
            "t3": {}
        })
        .to_string(),
    )
    .unwrap();

    let seats = store::collect_text_seats(&root);
    let seat_ids: Vec<&str> = seats.iter().filter_map(|s| s["id"].as_str()).collect();
    assert_eq!(seat_ids, vec!["worker-hard", "s-grok01", "review-main"]);

    // Seed bots.json v2 with one unbound specialist and one legacy-bound specialist.
    fs::write(
        root.join("bots.json"),
        json!({
            "version": 2,
            "bots": [
                { "id": "solo", "description": "独立员工" },
                { "id": "bound", "description": "旧绑定员工", "provider": "claude", "account": "a1", "model": "sonnet" },
                {
                    "id": "bound-with-skills",
                    "description": "旧绑定加技能员工",
                    "provider": "claude",
                    "account": "a1",
                    "model": "sonnet",
                    "skills": [{ "root": "/Users/tim/skills", "path": "video/SKILL.md" }]
                }
            ]
        })
        .to_string(),
    )
    .unwrap();

    // Fake STDIO MCP launcher that logs bot_memory_action args and returns configurable bots_version.
    let log_file = temp.path().join("mcp.log");
    let mode_file = temp.path().join("bots_version.txt");
    fs::write(&mode_file, "missing").unwrap();
    let fake_mcp = temp.path().join("fake_mcp.py");
    let log_json = serde_json::to_string(&log_file.display().to_string()).unwrap();
    let mode_json = serde_json::to_string(&mode_file.display().to_string()).unwrap();
    let script = format!(
        r#"#!/usr/bin/env python3
import json, sys

LOG_PATH = {log_json}
MODE_PATH = {mode_json}

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        send({{"jsonrpc": "2.0", "id": mid, "result": {{"protocolVersion": "2024-11-05", "capabilities": {{}}}}}})
    elif method == "tools/call":
        name = msg["params"]["name"]
        args = msg["params"].get("arguments") or {{}}
        if name == "list_invocations":
            mode = open(MODE_PATH).read().strip()
            res = {{"restart_safe": True, "invocations": [], "blockers": []}}
            if mode == "3":
                res["bots_version"] = 3
            elif mode == "2":
                res["bots_version"] = 2
            elif mode == "str2":
                res["bots_version"] = "2"
            elif mode == "1":
                res["bots_version"] = 1
            send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": res}}}})
        elif name == "bot_memory_action":
            with open(LOG_PATH, "a") as f:
                f.write(json.dumps(args, sort_keys=True) + "\n")
            send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": {{"invocation_id": "inv-seat-1"}}}}}})
        elif name == "wait":
            send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": {{"all_finished": True, "updates": [{{"invocation_id": "inv-seat-1", "status": "succeeded", "output": "ok"}}]}}}}}})
"#
    );
    fs::write(&fake_mcp, script).unwrap();
    fs::set_permissions(&fake_mcp, fs::Permissions::from_mode(0o755)).unwrap();

    let runtime = BotRuntime::with_launcher(fake_mcp);
    let ctx = test_ctx(&root, &home, &runtime);

    // 1. A specialist without a seat of its own -> 400, also when the call names an ordinary one.
    for body in [
        json!({ "bot": "solo", "raw_text": "- [2026-12-01] fact" }),
        json!({ "bot": "solo", "raw_text": "- [2026-12-01] fact", "seat": "worker-hard" }),
    ] {
        let refused = post(&ctx, "/app/bots/memory/import", &body);
        assert_eq!(refused.status, 400);
    }

    // 2. A specialist with a seat -> 200, and no seat is named for the service.
    let bound_default = request_with(
        &ctx,
        "POST",
        "/app/bots/memory/import",
        Some("1"),
        json!({ "bot": "bound", "raw_text": "- [2026-12-01] fact" })
            .to_string()
            .as_bytes(),
    );
    assert_eq!(
        bound_default.status,
        200,
        "{}",
        String::from_utf8_lossy(&bound_default.body)
    );

    let bound_skills_import = request_with(
        &ctx,
        "POST",
        "/app/bots/memory/import",
        Some("1"),
        json!({ "bot": "bound-with-skills", "raw_text": "- [2026-12-01] skill fact" })
            .to_string()
            .as_bytes(),
    );
    assert_eq!(
        bound_skills_import.status,
        200,
        "{}",
        String::from_utf8_lossy(&bound_skills_import.body)
    );

    let logged: Vec<Value> = fs::read_to_string(&log_file)
        .unwrap()
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect();
    assert_eq!(logged.len(), 2);
    assert_eq!(logged[0]["bot"], "bound");
    assert!(logged[0].get("seat").is_none());
    assert_eq!(logged[1]["bot"], "bound-with-skills");
    assert!(logged[1].get("seat").is_none());

    // Wait briefly for background import wait jobs to settle before checking preflight blockers.
    let deadline = Instant::now() + Duration::from_secs(3);
    while Instant::now() < deadline {
        if runtime.update_preflight_blockers().is_empty() {
            break;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    assert!(runtime.update_preflight_blockers().is_empty());

    // 3. Private service capability check for bots.json v2:
    // missing / "2" / 1 / 2 block `bots_format_preflight_blockers` while normal `update_preflight_blockers` passes.
    for mode in ["missing", "str2", "1", "2"] {
        fs::write(&mode_file, mode).unwrap();
        assert!(runtime.update_preflight_blockers().is_empty());
        let blockers = runtime.bots_format_preflight_blockers(&root, None, None);
        assert_eq!(blockers.len(), 1, "mode={mode}");
        assert_eq!(blockers[0].kind, "tray_service_unsupported_bots_format");
    }

    // Strict integer `bots_version: 3` passes!
    fs::write(&mode_file, "3").unwrap();
    assert!(
        runtime
            .bots_format_preflight_blockers(&root, None, None)
            .is_empty()
    );

    runtime.shutdown_now();
}

#[cfg(unix)]
#[test]
fn phase2_ephemeral_probe_isolates_cache_and_shared_client_survives_probe_timeout_and_errors() {
    use std::os::unix::fs::PermissionsExt;

    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    seed_clean_accounts(&root, &home);
    fs::write(
        root.join("bots.json"),
        json!({
            "version": 1,
            "bots": [{
                "id": "bound",
                "description": "旧绑定员工",
                "provider": "claude",
                "account": "a1",
                "model": "sonnet"
            }]
        })
        .to_string(),
    )
    .unwrap();

    let mode_file = temp.path().join("probe_mode.txt");
    let log_file = temp.path().join("probe_events.log");
    let release_wait_file = temp.path().join("release_wait.txt");
    fs::write(&mode_file, "3").unwrap();
    let fake_mcp = temp.path().join("fake_lifecycle_mcp.py");
    let mode_json = serde_json::to_string(&mode_file.display().to_string()).unwrap();
    let log_json = serde_json::to_string(&log_file.display().to_string()).unwrap();
    let release_json = serde_json::to_string(&release_wait_file.display().to_string()).unwrap();
    let script = format!(
        r#"#!/usr/bin/env python3
import json, os, sys, threading, time

MODE_PATH = {mode_json}
LOG_PATH = {log_json}
RELEASE_PATH = {release_json}
LOCK = threading.Lock()

def log(entry):
    with LOCK:
        with open(LOG_PATH, "a") as f:
            f.write(entry + "\n")

def send(obj):
    with LOCK:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()

def handle(msg):
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        mode = open(MODE_PATH).read().strip()
        if mode == "hang_init":
            time.sleep(5.0)
            return
        log(f"init:{{os.getpid()}}")
        send({{"jsonrpc": "2.0", "id": mid, "result": {{"protocolVersion": "2024-11-05", "capabilities": {{}}}}}})
        return
    if method != "tools/call":
        return
    name = msg["params"]["name"]
    args = msg["params"].get("arguments") or {{}}
    if name == "list_invocations":
        mode = open(MODE_PATH).read().strip()
        if mode == "hang":
            time.sleep(5.0)
            return
        if mode == "error":
            send({{"jsonrpc": "2.0", "id": mid, "result": {{"isError": True, "content": [{{"type": "text", "text": "probe failed"}}]}}}})
            return
        res = {{"restart_safe": True, "invocations": [], "blockers": []}}
        if mode == "3":
            res["bots_version"] = 3
        elif mode == "1":
            res["bots_version"] = 1
        send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": res}}}})
        return
    if name == "bot_memory_action":
        action = args.get("action")
        log(f"call:{{os.getpid()}}:{{action}}")
        if action == "start_import":
            send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": {{"invocation_id": "inv-keep-1"}}}}}})
        else:
            send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": {{"profile_sha": "sha-same-pid"}}}}}})
        return
    if name == "wait":
        deadline = time.time() + 5.0
        while not os.path.exists(RELEASE_PATH) and time.time() < deadline:
            time.sleep(0.02)
        log(f"wait_done:{{os.getpid()}}")
        send({{"jsonrpc": "2.0", "id": mid, "result": {{"structuredContent": {{"all_finished": True, "updates": [{{"invocation_id": "inv-keep-1", "status": "succeeded", "output": "collected"}}]}}}}}})

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    threading.Thread(target=handle, args=(msg,), daemon=True).start()
log(f"eof_clean_exit:{{os.getpid()}}")
"#
    );
    fs::write(&fake_mcp, script).unwrap();
    fs::set_permissions(&fake_mcp, fs::Permissions::from_mode(0o755)).unwrap();

    let runtime = BotRuntime::with_launcher(fake_mcp);

    // Part A: Cold probe (live_client == None) runs in an ephemeral isolated process, NEVER
    // enters the shared cache, and shuts down cleanly on success, unsupported version, and timeout.
    // Normal flows keep the full default 5s probe budget so process startup under load never flakes.
    assert!(!runtime.has_live_shared_client());
    assert!(
        runtime
            .bots_format_preflight_blockers(&root, None, None)
            .is_empty()
    );
    assert!(!runtime.has_live_shared_client());
    assert_eq!(runtime.active_probe_count(), 0);

    fs::write(&mode_file, "1").unwrap();
    let old_blockers = runtime.bots_format_preflight_blockers(&root, None, None);
    assert_eq!(old_blockers.len(), 1);
    assert_eq!(old_blockers[0].kind, "tray_service_unsupported_bots_format");
    assert!(!runtime.has_live_shared_client());
    assert_eq!(runtime.active_probe_count(), 0);

    // Only dedicated timeout checks use a short budget (against a 5s reliable hang in fake_mcp).
    runtime.set_probe_timeout(Duration::from_millis(250));
    fs::write(&mode_file, "hang").unwrap();
    let timeout_blockers = runtime.bots_format_preflight_blockers(&root, None, None);
    assert_eq!(timeout_blockers.len(), 1);
    assert_eq!(timeout_blockers[0].kind, "tray_service_unverified");
    assert!(!runtime.has_live_shared_client());
    assert_eq!(runtime.active_probe_count(), 0);

    // F3/D3: Hung `initialize` handshake is bounded by `probe_timeout` (not 30s) and reaps child.
    fs::write(&mode_file, "hang_init").unwrap();
    let init_started = Instant::now();
    let init_timeout_blockers = runtime.bots_format_preflight_blockers(&root, None, None);
    assert_eq!(init_timeout_blockers.len(), 1);
    assert_eq!(init_timeout_blockers[0].kind, "tray_service_unverified");
    assert!(
        init_started.elapsed() < Duration::from_secs(5),
        "cold probe initialize must respect probe_timeout, not 30s"
    );
    assert!(!runtime.has_live_shared_client());
    assert_eq!(runtime.active_probe_count(), 0);
    runtime.set_probe_timeout(Duration::from_secs(5));

    // C1: During an active `draining` guard, new profile saves and memory imports are blocked (409)
    // and never cold-spawn a shared client.
    fs::write(&mode_file, "3").unwrap();
    let ctx = test_ctx(&root, &home, &runtime);
    let drain_guard = crate::update::guard::enter_format_upgrade(&root, "1.19.1").unwrap();
    let blocked_profile = request_with(
        &ctx,
        "POST",
        "/app/bots/memory/save-profile",
        Some("1"),
        json!({ "bot": "bound", "profile": "blocked", "expected_profile_sha": "sha-0" })
            .to_string()
            .as_bytes(),
    );
    assert_eq!(blocked_profile.status, 409);
    let blocked_import = request_with(
        &ctx,
        "POST",
        "/app/bots/memory/import",
        Some("1"),
        json!({ "bot": "bound", "raw_text": "- blocked" })
            .to_string()
            .as_bytes(),
    );
    assert_eq!(blocked_import.status, 409);
    assert!(!runtime.has_live_shared_client());
    assert!(crate::update::guard::clear_owned(
        &root,
        drain_guard.lease_id.as_deref()
    ));

    let cold_log = fs::read_to_string(&log_file).unwrap();
    assert!(
        cold_log
            .lines()
            .filter(|l| l.starts_with("eof_clean_exit:"))
            .count()
            >= 2,
        "ephemeral probe processes must shut down cleanly: {cold_log}"
    );

    // Part B: Start a real shared channel with an in-flight import job.
    let imp = request_with(
        &ctx,
        "POST",
        "/app/bots/memory/import",
        Some("1"),
        json!({ "bot": "bound", "raw_text": "- [2026-12-01] in-flight" })
            .to_string()
            .as_bytes(),
    );
    assert_eq!(imp.status, 200);
    assert!(runtime.has_live_shared_client());
    let shared_pid = fs::read_to_string(&log_file)
        .unwrap()
        .lines()
        .find_map(|l| {
            l.strip_prefix("call:")
                .and_then(|rest| rest.strip_suffix(":start_import"))
                .map(str::to_owned)
        })
        .expect("shared channel pid");

    // D1/D2: While an import/RPC is in-flight, preflight detects it (`bot_import` / `tray_service_busy`)
    // AND `recycle_idle_client()` refuses to kill the active shared client.
    assert!(!runtime.update_preflight_blockers().is_empty());
    assert!(!runtime.recycle_idle_client());
    assert!(runtime.has_live_shared_client());

    // Release the in-flight wait and confirm the original shared channel finishes collecting the
    // import result on the exact same PID.
    fs::write(&release_wait_file, "go").unwrap();
    let deadline = Instant::now() + Duration::from_secs(3);
    while Instant::now() < deadline {
        if runtime
            .import_job("bound")
            .is_some_and(|j| j.status == "done")
        {
            break;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    assert_eq!(runtime.import_job("bound").unwrap().status, "done");

    // Now that the shared channel is idle, probe timeout, probe error, and unsupported bots_version
    // MUST NOT evict or kill the shared client!
    for (mode, expected_kind) in [
        ("hang", "tray_service_unverified"),
        ("error", "tray_service_unverified"),
        ("1", "tray_service_unsupported_bots_format"),
    ] {
        runtime.set_probe_timeout(if mode == "hang" {
            Duration::from_millis(250)
        } else {
            Duration::from_secs(5)
        });
        fs::write(&mode_file, mode).unwrap();
        let blockers = runtime.bots_format_preflight_blockers(&root, None, None);
        assert!(
            blockers.iter().any(|b| b.kind == expected_kind),
            "mode={mode}, blockers={blockers:?}"
        );
        assert!(
            runtime.has_live_shared_client(),
            "shared client must stay alive after mode={mode}"
        );
    }
    runtime.set_probe_timeout(Duration::from_secs(5));

    // Subsequent RPC still reuses the exact same shared PID (never restarted by failed probes).
    let save_prof = request_with(
        &ctx,
        "POST",
        "/app/bots/memory/save-profile",
        Some("1"),
        json!({
            "bot": "bound",
            "profile": "kept",
            "expected_profile_sha": "sha-0"
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(save_prof.status, 200);
    let final_log = fs::read_to_string(&log_file).unwrap();
    assert!(
        final_log.contains(&format!("wait_done:{shared_pid}")),
        "in-flight import must complete on original shared pid {shared_pid}: {final_log}"
    );
    assert!(
        final_log.contains(&format!("call:{shared_pid}:save_profile")),
        "subsequent RPC must reuse original shared pid {shared_pid}: {final_log}"
    );

    // D1: After an in-place service upgrade finishes while idle, `recycle_idle_client()` cleanly
    // reclaims the old shared client WITHOUT setting `stopping`, so switching to v2 recovers!
    assert!(runtime.recycle_idle_client());
    assert!(!runtime.has_live_shared_client());
    fs::write(&mode_file, "3").unwrap();
    assert!(
        runtime
            .bots_format_preflight_blockers(&root, None, None)
            .is_empty()
    );
    let save_after_recycle = request_with(
        &ctx,
        "POST",
        "/app/bots/memory/save-profile",
        Some("1"),
        json!({
            "bot": "bound",
            "profile": "after-upgrade",
            "expected_profile_sha": "sha-same-pid"
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(save_after_recycle.status, 200);
    assert!(runtime.has_live_shared_client());

    // D1(2): Even without calling `recycle_idle_client()`, when the active launcher path switches
    // externally while the shared client is idle, the next RPC transparently reconnects to the
    // new launcher (different PID).
    let fake_mcp_v2 = temp.path().join("fake_lifecycle_mcp_v2.py");
    fs::copy(temp.path().join("fake_lifecycle_mcp.py"), &fake_mcp_v2).unwrap();
    fs::set_permissions(&fake_mcp_v2, fs::Permissions::from_mode(0o755)).unwrap();
    let inits_before = fs::read_to_string(&log_file)
        .unwrap()
        .lines()
        .filter(|l| l.starts_with("init:"))
        .count();
    runtime.set_launcher(fake_mcp_v2);
    let save_after_switch = request_with(
        &ctx,
        "POST",
        "/app/bots/memory/save-profile",
        Some("1"),
        json!({
            "bot": "bound",
            "profile": "after-external-switch",
            "expected_profile_sha": "sha-same-pid"
        })
        .to_string()
        .as_bytes(),
    );
    assert_eq!(save_after_switch.status, 200);
    let inits_after = fs::read_to_string(&log_file)
        .unwrap()
        .lines()
        .filter(|l| l.starts_with("init:"))
        .count();
    assert!(
        inits_after > inits_before,
        "idle shared client must switch to the new active launcher path"
    );

    runtime.shutdown_now();
}

struct FakeSkillPicker {
    root_result: Result<Option<PathBuf>, String>,
    files_result: Result<Vec<PathBuf>, String>,
}

impl super::request::SkillPicker for FakeSkillPicker {
    fn pick_root(&self) -> Result<Option<PathBuf>, String> {
        self.root_result.clone()
    }

    fn pick_files(
        &self,
        _initial_dir: Option<&Path>,
        _multiple: bool,
    ) -> Result<Vec<PathBuf>, String> {
        self.files_result.clone()
    }
}

#[test]
fn phase3_skills_schema_validation_v1_rejection_and_structural_rules() {
    // v1 must reject skills (both non-empty and empty).
    let v1_nonempty = json!({
        "version": 1,
        "bots": [{
            "id": "editor",
            "description": "剪辑",
            "provider": "claude",
            "account": "c1",
            "model": "sonnet",
            "skills": [{ "root": "/lib/a", "path": "video/edit/SKILL.md" }]
        }]
    });
    assert!(validate(&v1_nonempty.to_string()).is_err());

    let v1_empty = json!({
        "version": 1,
        "bots": [{
            "id": "editor",
            "description": "剪辑",
            "provider": "claude",
            "account": "c1",
            "model": "sonnet",
            "skills": []
        }]
    });
    assert!(validate(&v1_empty.to_string()).is_err());

    // v2 accepts skills from multiple libraries, including cross-OS / nonexistent roots.
    let v2_ok = json!({
        "version": 2,
        "bots": [{
            "id": "editor",
            "description": "剪辑",
            "skills": [
                { "root": "/Users/tim/lib-a", "path": "video/edit/SKILL.md" },
                { "root": "C:\\Users\\tim\\lib-b", "path": "SKILL.md" }
            ]
        }]
    });
    assert!(validate(&v2_ok.to_string()).is_ok());

    // Reject directory traversal, absolute/relative confusion, backslashes, non-SKILL.md, unknown fields, duplicates.
    let bad_cases = [
        json!([{ "root": "relative/lib", "path": "video/SKILL.md" }]),
        json!([{ "root": "/lib/../escape", "path": "video/SKILL.md" }]),
        json!([{ "root": "/lib/a", "path": "/abs/SKILL.md" }]),
        json!([{ "root": "/lib/a", "path": "C:/win/SKILL.md" }]),
        json!([{ "root": "/lib/a", "path": "C:drive/SKILL.md" }]),
        json!([{ "root": "/lib/a", "path": "video\\edit\\SKILL.md" }]),
        json!([{ "root": "/lib/a", "path": "../escape/SKILL.md" }]),
        json!([{ "root": "/lib/a", "path": "video/../edit/SKILL.md" }]),
        json!([{ "root": "/lib/a", "path": "./SKILL.md" }]),
        json!([{ "root": "/lib/a", "path": "video//SKILL.md" }]),
        json!([{ "root": "/lib/a", "path": "video/edit/README.md" }]),
        json!([{ "root": "/lib/a", "path": "video/edit/skill.md" }]),
        json!([{ "root": "/lib/a", "path": "video/edit/SKILL.md", "extra": true }]),
        json!([
            { "root": "/lib/a", "path": "video/SKILL.md" },
            { "root": "/lib/a/", "path": "video/SKILL.md" }
        ]),
    ];
    for skills in bad_cases {
        let doc = json!({
            "version": 2,
            "bots": [{ "id": "editor", "description": "剪辑", "skills": skills }]
        });
        assert!(
            validate(&doc.to_string()).is_err(),
            "expected invalid skills to be rejected: {skills}"
        );
    }
}

#[test]
fn phase3_skills_runtime_inspection_symlinks_and_cross_device_preservation() {
    let temp = tempfile::tempdir().unwrap();
    let lib_a = temp.path().join("lib-a");
    let lib_b = temp.path().join("lib-b");
    let outside = temp.path().join("outside");
    fs::create_dir_all(lib_a.join("video/edit")).unwrap();
    fs::create_dir_all(&lib_b).unwrap();
    fs::create_dir_all(&outside).unwrap();

    let valid_skill = lib_a.join("video/edit/SKILL.md");
    fs::write(&valid_skill, "# Edit skill\n").unwrap();
    let dir_named_skill = lib_a.join("dir-skill/SKILL.md");
    fs::create_dir_all(&dir_named_skill).unwrap();
    let outside_skill = outside.join("SKILL.md");
    fs::write(&outside_skill, "# Outside secret\n").unwrap();

    // Valid regular readable file (resolved_path strips Windows verbatim `\\?\` prefix).
    let ok = super::skills::inspect_skill(&super::BotSkillRef {
        root: lib_a.display().to_string(),
        path: "video/edit/SKILL.md".into(),
    });
    assert!(ok.ok);
    assert_eq!(ok.status, "ok");
    let expected_resolved = super::picker::strip_verbatim_prefix(
        &fs::canonicalize(&valid_skill)
            .unwrap()
            .display()
            .to_string(),
    );
    assert!(!expected_resolved.starts_with(r"\\?\"));
    assert_eq!(ok.resolved_path, Some(expected_resolved));

    // Missing file inside existing root.
    let missing_file = super::skills::inspect_skill(&super::BotSkillRef {
        root: lib_a.display().to_string(),
        path: "missing/SKILL.md".into(),
    });
    assert!(!missing_file.ok);
    assert_eq!(missing_file.status, "missing_file");

    // Missing root (including cross-OS Windows path on Unix).
    let missing_root = super::skills::inspect_skill(&super::BotSkillRef {
        root: temp.path().join("no-such-lib").display().to_string(),
        path: "video/SKILL.md".into(),
    });
    assert!(!missing_root.ok);
    assert_eq!(missing_root.status, "missing_root");

    #[cfg(unix)]
    {
        let foreign = super::skills::inspect_skill(&super::BotSkillRef {
            root: "C:\\Users\\tim\\skills".into(),
            path: "video/SKILL.md".into(),
        });
        assert!(!foreign.ok);
        assert_eq!(foreign.status, "missing_root");

        // Escaping symlink (file and directory) must be rejected.
        let escape_dir = lib_a.join("escape-dir");
        std::os::unix::fs::symlink(&outside, &escape_dir).unwrap();
        let escaped_dir = super::skills::inspect_skill(&super::BotSkillRef {
            root: lib_a.display().to_string(),
            path: "escape-dir/SKILL.md".into(),
        });
        assert!(!escaped_dir.ok);
        assert_eq!(escaped_dir.status, "escaped");

        let escape_file_dir = lib_a.join("escape-file");
        fs::create_dir_all(&escape_file_dir).unwrap();
        std::os::unix::fs::symlink(&outside_skill, escape_file_dir.join("SKILL.md")).unwrap();
        let escaped_file = super::skills::inspect_skill(&super::BotSkillRef {
            root: lib_a.display().to_string(),
            path: "escape-file/SKILL.md".into(),
        });
        assert!(!escaped_file.ok);
        assert_eq!(escaped_file.status, "escaped");
    }

    // Directory named SKILL.md is not a regular file.
    let not_file = super::skills::inspect_skill(&super::BotSkillRef {
        root: lib_a.display().to_string(),
        path: "dir-skill/SKILL.md".into(),
    });
    assert!(!not_file.ok);
    assert_eq!(not_file.status, "invalid");
}

#[test]
fn phase3_save_skills_omit_preserves_empty_clears_and_v1_upgrade_uses_quiescence() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    let lib_a = temp.path().join("skills-a");
    let lib_b = temp.path().join("skills-b");
    fs::create_dir_all(&root).unwrap();
    fs::create_dir_all(&home).unwrap();
    fs::create_dir_all(lib_a.join("video")).unwrap();
    fs::create_dir_all(lib_b.join("audio")).unwrap();
    fs::write(lib_a.join("video/SKILL.md"), "# Video\n").unwrap();
    fs::write(lib_b.join("audio/SKILL.md"), "# Audio\n").unwrap();
    seed_clean_accounts(&root, &home);

    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);

    // Create a bound bot without skills on v3: `skills` is omitted on disk.
    let created = post(
        &ctx,
        "/app/bots/save",
        &json!({
            "id": "editor",
            "name": "剪辑师",
            "description": "负责视频剪辑",
            "provider": "claude",
            "account": "a1",
            "model": "sonnet",
            "references": ["/notes/guide.md"]
        }),
    );
    assert_eq!(created.status, 200);
    let raw_v3: Value =
        serde_json::from_str(&fs::read_to_string(root.join("bots.json")).unwrap()).unwrap();
    assert_eq!(raw_v3["version"], 3);
    assert!(raw_v3["bots"][0].get("skills").is_none());

    // On a v1 file any save needs the quiescence window first: without a capable check it blocks
    // and leaves the file as it was.
    let mut v1 = raw_v3.clone();
    v1["version"] = json!(1);
    v1.as_object_mut().unwrap().remove("root");
    fs::write(root.join("bots.json"), v1.to_string()).unwrap();
    let blocked = super::store::save_bot_with(
        &root,
        &home,
        &json!({
            "original_id": "editor",
            "id": "editor",
            "name": "剪辑师",
            "description": "负责视频剪辑",
            "skills": [{ "root": lib_a.display().to_string(), "path": "video/SKILL.md" }]
        }),
        None,
    );
    assert!(blocked.is_err());
    assert_eq!(blocked.unwrap_err().status, 409);
    assert_eq!(
        fs::read_to_string(root.join("bots.json")).unwrap(),
        v1.to_string()
    );
    fs::write(root.join("bots.json"), raw_v3.to_string()).unwrap();

    let with_skills = post(
        &ctx,
        "/app/bots/save",
        &json!({
            "original_id": "editor",
            "id": "editor",
            "name": "剪辑师",
            "description": "负责视频剪辑",
            "references": ["/notes/guide.md"],
            "skills": [
                { "root": lib_a.display().to_string(), "path": "video/SKILL.md" },
                { "root": lib_b.display().to_string(), "path": "audio/SKILL.md" },
                { "root": temp.path().join("missing-lib").display().to_string(), "path": "gone/SKILL.md" }
            ]
        }),
    );
    assert_eq!(with_skills.status, 200);
    let saved_bot = &parse_body(&with_skills)["bot"];
    assert_eq!(saved_bot["skills"].as_array().unwrap().len(), 3);
    assert_eq!(saved_bot["skill_statuses"][0]["ok"], true);
    assert_eq!(saved_bot["skill_statuses"][1]["ok"], true);
    assert_eq!(saved_bot["skill_statuses"][2]["ok"], false);
    assert_eq!(saved_bot["skill_statuses"][2]["status"], "missing_root");
    assert_eq!(saved_bot["references"], json!(["/notes/guide.md"]));

    // Omitting `skills` on edit preserves all 3 skills (including the missing one) and existing binding.
    let omitted = post(
        &ctx,
        "/app/bots/save",
        &json!({
            "original_id": "editor",
            "id": "editor",
            "name": "资深剪辑师",
            "description": "负责视频剪辑与节奏",
            "references": ["/notes/guide.md"]
        }),
    );
    assert_eq!(omitted.status, 200);
    let omitted_bot = &parse_body(&omitted)["bot"];
    assert_eq!(omitted_bot["skills"].as_array().unwrap().len(), 3);
    assert_eq!(omitted_bot["provider"], "claude");
    assert_eq!(omitted_bot["account"], "a1");
    assert_eq!(omitted_bot["model"], "sonnet");

    // Passing `skills: []` explicitly clears skills and omits `"skills"` when written to disk.
    let cleared = post(
        &ctx,
        "/app/bots/save",
        &json!({
            "original_id": "editor",
            "id": "editor",
            "name": "资深剪辑师",
            "description": "负责视频剪辑与节奏",
            "references": ["/notes/guide.md"],
            "skills": []
        }),
    );
    assert_eq!(cleared.status, 200);
    assert_eq!(parse_body(&cleared)["bot"]["skills"], json!([]));
    let raw_after: Value =
        serde_json::from_str(&fs::read_to_string(root.join("bots.json")).unwrap()).unwrap();
    assert!(raw_after["bots"][0].get("skills").is_none());
    assert_eq!(
        raw_after["bots"][0]["references"],
        json!(["/notes/guide.md"])
    );
}

#[test]
fn phase3_skill_picker_and_relink_routes_validate_roots_files_and_escapes() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    let lib = temp.path().join("my-skills");
    let outside = temp.path().join("outside");
    fs::create_dir_all(&root).unwrap();
    fs::create_dir_all(&home).unwrap();
    fs::create_dir_all(lib.join("video/edit")).unwrap();
    fs::create_dir_all(&outside).unwrap();
    let edit_skill = lib.join("video/edit/SKILL.md");
    let readme = lib.join("video/edit/README.md");
    let outside_skill = outside.join("SKILL.md");
    fs::write(&edit_skill, "# Edit\n").unwrap();
    fs::write(&readme, "# Readme\n").unwrap();
    fs::write(&outside_skill, "# Outside\n").unwrap();

    let runtime = BotRuntime::default();

    // 1. pick-root returns cleaned directory path, or null on cancel.
    let root_picker = FakeSkillPicker {
        root_result: Ok(Some(lib.clone())),
        files_result: Ok(vec![]),
    };
    let mut ctx = test_ctx(&root, &home, &runtime);
    ctx.picker = Some(&root_picker);
    let picked_root = post(&ctx, "/app/bots/skills/pick-root", &json!({}));
    assert_eq!(picked_root.status, 200);
    assert_eq!(parse_body(&picked_root)["root"], lib.display().to_string());

    let cancel_picker = FakeSkillPicker {
        root_result: Ok(None),
        files_result: Ok(vec![]),
    };
    ctx.picker = Some(&cancel_picker);
    let cancelled = post(&ctx, "/app/bots/skills/pick-root", &json!({}));
    assert_eq!(cancelled.status, 200);
    assert!(parse_body(&cancelled)["root"].is_null());

    // 2. pick-file accepts valid SKILL.md inside root and reports rejected non-SKILL.md / outside files.
    let mixed_picker = FakeSkillPicker {
        root_result: Ok(None),
        files_result: Ok(vec![
            edit_skill.clone(),
            readme.clone(),
            outside_skill.clone(),
        ]),
    };
    ctx.picker = Some(&mixed_picker);
    let picked = post(
        &ctx,
        "/app/bots/skills/pick-file",
        &json!({ "root": lib.display().to_string(), "multiple": true }),
    );
    assert_eq!(picked.status, 200);
    let picked_body = parse_body(&picked);
    assert_eq!(picked_body["skills"].as_array().unwrap().len(), 1);
    assert_eq!(picked_body["skills"][0]["root"], lib.display().to_string());
    assert_eq!(picked_body["skills"][0]["path"], "video/edit/SKILL.md");
    assert_eq!(picked_body["skills"][0]["ok"], true);
    assert_eq!(picked_body["rejected"].as_array().unwrap().len(), 2);

    // Picking only invalid files returns 400.
    let bad_picker = FakeSkillPicker {
        root_result: Ok(None),
        files_result: Ok(vec![outside_skill.clone()]),
    };
    ctx.picker = Some(&bad_picker);
    let rejected_all = post(
        &ctx,
        "/app/bots/skills/pick-file",
        &json!({ "root": lib.display().to_string() }),
    );
    assert_eq!(rejected_all.status, 400);

    // 3. relink mode=root verifies existing relative path under newly picked root.
    ctx.picker = Some(&root_picker);
    let relink_ok = post(
        &ctx,
        "/app/bots/skills/relink",
        &json!({ "mode": "root", "path": "video/edit/SKILL.md" }),
    );
    assert_eq!(relink_ok.status, 200);
    assert_eq!(parse_body(&relink_ok)["skill"]["ok"], true);
    assert_eq!(
        parse_body(&relink_ok)["skill"]["root"],
        lib.display().to_string()
    );

    let relink_missing = post(
        &ctx,
        "/app/bots/skills/relink",
        &json!({ "mode": "root", "path": "nonexistent/SKILL.md" }),
    );
    assert_eq!(relink_missing.status, 200);
    assert_eq!(parse_body(&relink_missing)["skill"]["ok"], false);
    assert_eq!(
        parse_body(&relink_missing)["skill"]["status"],
        "missing_file"
    );

    // 4. relink mode=file picks a replacement SKILL.md inside the existing root.
    let file_picker = FakeSkillPicker {
        root_result: Ok(None),
        files_result: Ok(vec![edit_skill]),
    };
    ctx.picker = Some(&file_picker);
    let relink_file = post(
        &ctx,
        "/app/bots/skills/relink",
        &json!({ "mode": "file", "root": lib.display().to_string() }),
    );
    assert_eq!(relink_file.status, 200);
    assert_eq!(parse_body(&relink_file)["skill"]["ok"], true);
    assert_eq!(
        parse_body(&relink_file)["skill"]["path"],
        "video/edit/SKILL.md"
    );

    // 5. Cancelling pick-root / pick-file / relink never writes bots.json.
    ctx.picker = Some(&cancel_picker);
    assert_eq!(
        post(
            &ctx,
            "/app/bots/skills/pick-file",
            &json!({ "root": lib.display().to_string() })
        )
        .status,
        200
    );
    let relink_cancel = post(
        &ctx,
        "/app/bots/skills/relink",
        &json!({ "mode": "root", "path": "video/edit/SKILL.md" }),
    );
    assert_eq!(relink_cancel.status, 200);
    assert_eq!(parse_body(&relink_cancel)["cancelled"], true);
    assert!(!root.join("bots.json").exists());

    // 6. Windows verbatim prefix stripping & root normalization preserve clean paths.
    assert_eq!(
        super::picker::strip_verbatim_prefix(r"\\?\C:\Users\tim\skills"),
        r"C:\Users\tim\skills"
    );
    assert_eq!(
        super::picker::strip_verbatim_prefix(r"\\?\UNC\nas\share\skills"),
        r"\\nas\share\skills"
    );
    assert_eq!(
        super::picker::strip_verbatim_prefix("/Users/tim/skills"),
        "/Users/tim/skills"
    );
    assert_eq!(super::skills::clean_root_string(r"C:\"), r"C:\");
    assert_eq!(
        super::skills::clean_root_string(r"C:\Users\tim\skills\"),
        r"C:\Users\tim\skills"
    );
}

#[test]
fn phase4_v3_validation_and_scoped_memory_overview_and_recall() {
    use sha2::{Digest, Sha256};

    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    let bots_root = home.join(".agentnave-bots");

    // C2: v3 rejects `"dir": null` just like the Python service.
    let v3_null_dir = json!({
        "version": 3,
        "root": bots_root,
        "bots": [{
            "id": "alpha",
            "description": "a",
            "dir": null
        }]
    })
    .to_string();
    let err = super::validate(&v3_null_dir).unwrap_err();
    assert!(err.contains("dir is not allowed in bots.json v3"), "{err}");

    // C1: v3 overview returns bots_version/methods_sha/methods/projects (no project observations),
    // and recall returns method + legacy only, never project logs.
    seed_v3(&root, &home, json!([{"id": "alpha", "description": "a"}]));
    let bot_dir = bots_root.join("alpha");
    fs::create_dir_all(bot_dir.join("logs")).unwrap();
    let methods_body =
        "- [2026-12-20] [m-1234abcd] [from:p-a/f-1] [evidence:pr-9] Use rust fmt before push\n";
    fs::write(bot_dir.join("methods.md"), methods_body).unwrap();
    fs::write(
        bot_dir.join("logs/2026-12.md"),
        "- [2026-12-10] [f-00000001] Legacy rust note\n",
    )
    .unwrap();
    let identity = "/repo/.git";
    let key = format!(
        "p-{}",
        &format!("{:x}", Sha256::digest(identity.as_bytes()))[..24]
    );
    fs::create_dir_all(bot_dir.join("projects").join(&key).join("logs")).unwrap();
    fs::write(
        bot_dir.join("projects").join(&key).join("PROJECT.json"),
        json!({"identity": identity, "root": "/repo"}).to_string(),
    )
    .unwrap();
    fs::write(
        bot_dir.join("projects").join(&key).join("logs/2026-12.md"),
        "- [2026-12-25] [f-99999999] [src:task] Secret project rust observation\n",
    )
    .unwrap();
    // Mismatched project key is ignored.
    let bogus_key = "p-000000000000000000000000";
    fs::create_dir_all(bot_dir.join("projects").join(bogus_key)).unwrap();
    fs::write(
        bot_dir
            .join("projects")
            .join(bogus_key)
            .join("PROJECT.json"),
        json!({"identity": "/other/.git", "root": "/other"}).to_string(),
    )
    .unwrap();

    let overview = store::read_memory_overview(&root, &home, "alpha").unwrap();
    assert_eq!(overview["bots_version"], 3);
    assert_eq!(
        overview["methods_sha"],
        format!("{:x}", Sha256::digest(methods_body.as_bytes()))
    );
    let methods = overview["methods"].as_array().unwrap();
    assert_eq!(methods.len(), 1);
    assert_eq!(methods[0]["method_id"], "m-1234abcd");
    assert_eq!(methods[0]["sources"], json!(["p-a/f-1"]));
    assert_eq!(methods[0]["evidence"], "pr-9");
    let projects = overview["projects"].as_array().unwrap();
    assert_eq!(projects.len(), 1);
    assert_eq!(
        projects[0],
        json!({"key": key, "identity": identity, "root": "/repo"})
    );
    assert!(
        !overview
            .to_string()
            .contains("Secret project rust observation")
    );

    let hits = store::recall_local(&root, &home, "alpha", "rust", 10).unwrap();
    assert_eq!(hits.len(), 2);
    assert_eq!(hits[0]["scope"], "method");
    assert_eq!(hits[0]["date"], "2026-12-20");
    assert!(hits[0].get("fact_id").is_none());
    assert_eq!(hits[1]["scope"], "legacy");
    assert_eq!(hits[1]["date"], "2026-12-10");
    assert_eq!(hits[1]["fact_id"], "f-00000001");

    // v3 read paths refuse when the specialist root overlaps the general memory root.
    fs::write(
        root.join("settings.json"),
        json!({"version": 1, "memory": {"root": bots_root, "apps": {}}}).to_string(),
    )
    .unwrap();
    assert_eq!(
        store::read_memory_overview(&root, &home, "alpha")
            .unwrap_err()
            .status,
        409
    );
    assert_eq!(
        store::recall_local(&root, &home, "alpha", "rust", 10)
            .unwrap_err()
            .status,
        409
    );

    // v2 recall uses `"private"` scope and overview omits v3-only fields.
    fs::remove_file(root.join("settings.json")).unwrap();
    fs::write(
        root.join("bots.json"),
        json!({
            "version": 2,
            "bots": [{"id": "alpha", "description": "a", "dir": bot_dir}]
        })
        .to_string(),
    )
    .unwrap();
    let v2_overview = store::read_memory_overview(&root, &home, "alpha").unwrap();
    assert_eq!(v2_overview["bots_version"], 2);
    assert!(v2_overview.get("methods").is_none() && v2_overview.get("projects").is_none());
    let v2_hits = store::recall_local(&root, &home, "alpha", "rust", 10).unwrap();
    assert_eq!(v2_hits.len(), 1);
    assert_eq!(v2_hits[0]["scope"], "private");
    assert_eq!(v2_hits[0]["fact_id"], "f-00000001");
}

#[test]
fn delete_bot_keeps_bots_and_library_consistent_on_save_or_read_failure() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    let bot_dir = home.join(".agentnave-bots/writer");
    fs::create_dir_all(&bot_dir).unwrap();
    fs::write(bot_dir.join("PERSONA.md"), "persona").unwrap();
    seed_v3(
        &root,
        &home,
        json!([{"id": "writer", "description": "写作"}]),
    );

    let seed_library = || {
        let lib = crate::library::LibraryFile {
            version: 1,
            skills: vec![],
            mcps: vec![crate::library::LibraryMcp {
                id: "chatcut".into(),
                name: "ChatCut".into(),
                description: String::new(),
                command: "npx".into(),
                args: vec!["-y".into(), "@chatcut/mcp".into()],
                env: Default::default(),
                secret_env_keys: vec!["CHATCUT_API_KEY".into()],
                cwd: None,
                source_host: None,
            }],
            bot_mcps: std::collections::BTreeMap::from([("writer".into(), vec!["chatcut".into()])]),
        };
        crate::library::save_library(&root, &lib).unwrap();
    };
    seed_library();

    // 1. Failing to save library.json must abort before deleting the bot or its directory.
    let err = store::delete_bot_with(
        &root,
        &home,
        "writer",
        true,
        |_, _| Err("模拟 library.json 写入失败".into()),
        store::save_bots_doc,
    )
    .unwrap_err();
    assert_eq!(err.status, 409);
    assert!(store::find_bot(&root, "writer").is_ok());
    assert!(bot_dir.is_dir());
    assert_eq!(
        crate::library::read_library(&root).unwrap().bot_mcps["writer"],
        vec!["chatcut"]
    );

    // 2. Failing to save bots.json after library.json succeeded must roll back library.json.
    let err = store::delete_bot_with(
        &root,
        &home,
        "writer",
        true,
        crate::library::save_library,
        |_, _| Err(store::StoreError::internal("模拟 bots.json 写入失败")),
    )
    .unwrap_err();
    assert_eq!(err.status, 500);
    assert!(store::find_bot(&root, "writer").is_ok());
    assert!(bot_dir.is_dir());
    assert_eq!(
        crate::library::read_library(&root).unwrap().bot_mcps["writer"],
        vec!["chatcut"]
    );

    // 3. Corrupted library.json must fail rather than silently leaving a dangling binding.
    fs::write(root.join("library.json"), b"{corrupt").unwrap();
    let err = store::delete_bot(&root, &home, "writer", true).unwrap_err();
    assert_eq!(err.status, 409);
    assert!(err.message.starts_with("未删除员工"), "{}", err.message);
    assert!(store::find_bot(&root, "writer").is_ok());
    assert!(bot_dir.is_dir());

    // 4. When both files are healthy, deletion cleans bot_mcps, bots.json, and the folder.
    seed_library();
    let removed_dir = store::delete_bot(&root, &home, "writer", true).unwrap();
    assert!(removed_dir);
    assert!(store::find_bot(&root, "writer").is_err());
    assert!(!bot_dir.exists());
    assert!(
        !crate::library::read_library(&root)
            .unwrap()
            .bot_mcps
            .contains_key("writer")
    );
}

#[test]
fn delete_library_mcp_reports_key_errors_rolls_back_and_never_leaks_secrets() {
    if crate::PREVIEW {
        return;
    }
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    fs::create_dir_all(&root).unwrap();
    fs::create_dir_all(&home).unwrap();
    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);
    let secret = "sk-secret-do-not-leak-9999";

    let seed = || {
        let lib = crate::library::LibraryFile {
            version: 1,
            skills: vec![],
            mcps: vec![
                crate::library::LibraryMcp {
                    id: "chatcut".into(),
                    name: "ChatCut".into(),
                    description: String::new(),
                    command: "npx".into(),
                    args: vec!["-y".into(), "@chatcut/mcp".into()],
                    env: Default::default(),
                    secret_env_keys: vec!["CHATCUT_API_KEY".into()],
                    cwd: None,
                    source_host: None,
                },
                crate::library::LibraryMcp {
                    id: "other".into(),
                    name: "Other".into(),
                    description: String::new(),
                    command: "npx".into(),
                    args: vec![],
                    env: Default::default(),
                    secret_env_keys: vec!["OTHER_KEY".into()],
                    cwd: None,
                    source_host: None,
                },
            ],
            bot_mcps: std::collections::BTreeMap::from([("writer".into(), vec!["chatcut".into()])]),
        };
        crate::library::save_library(&root, &lib).unwrap();
        let keys = crate::library::LibraryKeysFile {
            version: 1,
            mcps: std::collections::BTreeMap::from([
                (
                    "chatcut".into(),
                    std::collections::BTreeMap::from([("CHATCUT_API_KEY".into(), secret.into())]),
                ),
                (
                    "other".into(),
                    std::collections::BTreeMap::from([(
                        "OTHER_KEY".into(),
                        "other-secret-value".into(),
                    )]),
                ),
            ]),
        };
        crate::library::save_keys(&root, &keys).unwrap();
    };
    seed();

    // 1. Unreadable/corrupted library-keys.json must fail without deleting MCP or leaking secrets.
    fs::write(
        root.join("library-keys.json"),
        format!("{{\"version\":1,\"mcps\":{{\"chatcut\":{{\"CHATCUT_API_KEY\":\"{secret}\""),
    )
    .unwrap();
    let corrupt_resp = post(
        &ctx,
        "/app/bots/library/mcps/delete",
        &json!({ "id": "chatcut" }),
    );
    assert_eq!(corrupt_resp.status, 409);
    let corrupt_text = String::from_utf8_lossy(&corrupt_resp.body);
    assert!(corrupt_text.contains("密钥"), "{corrupt_text}");
    assert!(!corrupt_text.contains(secret), "{corrupt_text}");
    assert!(
        crate::library::read_library(&root)
            .unwrap()
            .mcps
            .iter()
            .any(|m| m.id == "chatcut")
    );

    // 2. Failing to write library-keys.json must fail without deleting MCP or leaking secrets.
    seed();
    let save_keys_fail = super::request::delete_library_mcp_with(
        &root,
        "chatcut",
        |_, _| Err("无法保存 library-keys.json".into()),
        crate::library::save_library,
    );
    assert_eq!(save_keys_fail.status, 409);
    let fail_text = String::from_utf8_lossy(&save_keys_fail.body);
    assert!(fail_text.contains("密钥"), "{fail_text}");
    assert!(!fail_text.contains(secret), "{fail_text}");
    assert!(
        crate::library::read_library(&root)
            .unwrap()
            .mcps
            .iter()
            .any(|m| m.id == "chatcut")
    );
    assert_eq!(
        crate::library::read_keys(&root).unwrap().mcps["chatcut"]["CHATCUT_API_KEY"],
        secret
    );

    // 3. Failing to write library.json after clearing keys must roll back library-keys.json.
    seed();
    let save_lib_fail = super::request::delete_library_mcp_with(
        &root,
        "chatcut",
        crate::library::save_keys,
        |_, _| Err("模拟 library.json 写入失败".into()),
    );
    assert_eq!(save_lib_fail.status, 409);
    let lib_fail_text = String::from_utf8_lossy(&save_lib_fail.body);
    assert!(!lib_fail_text.contains(secret), "{lib_fail_text}");
    assert_eq!(
        crate::library::read_keys(&root).unwrap().mcps["chatcut"]["CHATCUT_API_KEY"],
        secret
    );
    assert!(
        crate::library::read_library(&root)
            .unwrap()
            .mcps
            .iter()
            .any(|m| m.id == "chatcut")
    );

    // 4. Healthy deletion removes the MCP, its bot bindings, and only its saved keys.
    seed();
    let ok_resp = post(
        &ctx,
        "/app/bots/library/mcps/delete",
        &json!({ "id": "chatcut" }),
    );
    assert_eq!(ok_resp.status, 200);
    let after_lib = crate::library::read_library(&root).unwrap();
    assert!(!after_lib.mcps.iter().any(|m| m.id == "chatcut"));
    assert!(after_lib.bot_mcps["writer"].is_empty());
    let after_keys = crate::library::read_keys(&root).unwrap();
    assert!(!after_keys.mcps.contains_key("chatcut"));
    assert_eq!(after_keys.mcps["other"]["OTHER_KEY"], "other-secret-value");
}

#[test]
fn scan_library_skill_folder_surfaces_picker_errors_and_keeps_cancel_quiet() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    let lib = temp.path().join("skills-lib");
    fs::create_dir_all(&root).unwrap();
    fs::create_dir_all(&home).unwrap();
    fs::create_dir_all(lib.join("demo")).unwrap();
    fs::write(lib.join("demo/SKILL.md"), "---\nname: Demo\n---\nBody\n").unwrap();

    let runtime = BotRuntime::default();
    let mut ctx = test_ctx(&root, &home, &runtime);

    // 1. Missing picker is a 500 error, not a user cancel.
    let no_picker = post(&ctx, "/app/bots/library/skills/scan-folder", &json!({}));
    assert_eq!(no_picker.status, 500);
    assert!(
        parse_body(&no_picker)["error"]
            .as_str()
            .unwrap()
            .contains("文件夹选择器")
    );

    // 2. Picker error must return 500 with the underlying reason.
    let err_picker = FakeSkillPicker {
        root_result: Err("打开文件夹选择器失败：COM 异常".into()),
        files_result: Ok(vec![]),
    };
    ctx.picker = Some(&err_picker);
    let failed = post(&ctx, "/app/bots/library/skills/scan-folder", &json!({}));
    assert_eq!(failed.status, 500);
    assert_eq!(
        parse_body(&failed)["error"],
        "打开文件夹选择器失败：COM 异常"
    );

    // 3. User cancel remains quiet 200 with cancelled: true.
    let cancel_picker = FakeSkillPicker {
        root_result: Ok(None),
        files_result: Ok(vec![]),
    };
    ctx.picker = Some(&cancel_picker);
    let cancelled = post(&ctx, "/app/bots/library/skills/scan-folder", &json!({}));
    assert_eq!(cancelled.status, 200);
    assert_eq!(
        parse_body(&cancelled),
        json!({"cancelled": true, "skills": []})
    );

    // 4. Picked folder scans normally.
    let ok_picker = FakeSkillPicker {
        root_result: Ok(Some(lib)),
        files_result: Ok(vec![]),
    };
    ctx.picker = Some(&ok_picker);
    let scanned = post(&ctx, "/app/bots/library/skills/scan-folder", &json!({}));
    assert_eq!(scanned.status, 200);
    let body = parse_body(&scanned);
    assert_eq!(body["cancelled"], false);
    assert_eq!(body["skills"].as_array().unwrap().len(), 1);
}

#[test]
fn save_new_mcp_clears_stale_keys_and_preserves_existing_mcp_keys() {
    if crate::PREVIEW {
        return;
    }
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    let home = temp.path().join("home");
    fs::create_dir_all(&root).unwrap();
    fs::create_dir_all(&home).unwrap();
    let runtime = BotRuntime::default();
    let ctx = test_ctx(&root, &home, &runtime);
    let stale_a = "fake-stale-secret-aaa";
    let stale_b = "fake-stale-secret-bbb";
    let other_secret = "fake-other-secret-ccc";
    let fresh_a = "fake-fresh-secret-ddd";

    let seed_stale_keys = || {
        let _ = fs::remove_file(root.join("library.json"));
        let keys = crate::library::LibraryKeysFile {
            version: 1,
            mcps: std::collections::BTreeMap::from([
                (
                    "chatcut".into(),
                    std::collections::BTreeMap::from([
                        ("KEY_A".into(), stale_a.into()),
                        ("KEY_B".into(), stale_b.into()),
                    ]),
                ),
                (
                    "other".into(),
                    std::collections::BTreeMap::from([("OTHER_KEY".into(), other_secret.into())]),
                ),
            ]),
        };
        crate::library::save_keys(&root, &keys).unwrap();
    };

    // 1. Adding a new MCP whose ID has stale keys must start from empty secrets and clear stale keys.
    seed_stale_keys();
    let resp = post(
        &ctx,
        "/app/bots/library/mcps/save",
        &json!({
            "mcp": {
                "id": "chatcut",
                "name": "New ChatCut",
                "command": "node",
                "args": ["new-server.js"],
                "secret_env_keys": ["KEY_A", "KEY_B"]
            },
            "secret_values": {}
        }),
    );
    assert_eq!(resp.status, 200);
    let body = parse_body(&resp);
    assert_eq!(body["masked_secrets"], json!({}));
    let after = crate::library::read_keys(&root).unwrap();
    assert!(!after.mcps.contains_key("chatcut"));
    assert_eq!(after.mcps["other"]["OTHER_KEY"], other_secret);

    // 2. Adding a new MCP with partial new secrets saves only the supplied keys and drops stale ones.
    seed_stale_keys();
    let resp = post(
        &ctx,
        "/app/bots/library/mcps/save",
        &json!({
            "mcp": {
                "id": "chatcut",
                "name": "New ChatCut",
                "command": "node",
                "args": ["new-server.js"],
                "secret_env_keys": ["KEY_A", "KEY_B"]
            },
            "secret_values": { "KEY_A": fresh_a }
        }),
    );
    assert_eq!(resp.status, 200);
    let after = crate::library::read_keys(&root).unwrap();
    assert_eq!(after.mcps["chatcut"].len(), 1);
    assert_eq!(after.mcps["chatcut"]["KEY_A"], fresh_a);
    assert!(!after.mcps["chatcut"].contains_key("KEY_B"));
    assert_eq!(after.mcps["other"]["OTHER_KEY"], other_secret);

    // 3. Updating an existing MCP (including changing its command) keeps its existing keys.
    let resp = post(
        &ctx,
        "/app/bots/library/mcps/save",
        &json!({
            "mcp": {
                "id": "chatcut",
                "name": "Updated ChatCut",
                "command": "python3",
                "args": ["updated-server.py"],
                "secret_env_keys": ["KEY_A", "KEY_B"]
            },
            "secret_values": {}
        }),
    );
    assert_eq!(resp.status, 200);
    let after = crate::library::read_keys(&root).unwrap();
    assert_eq!(after.mcps["chatcut"]["KEY_A"], fresh_a);
    assert!(!after.mcps["chatcut"].contains_key("KEY_B"));

    // 4. Failing to write library-keys.json aborts before saving library.json (no new MCP with stale keys).
    seed_stale_keys();
    let payload = json!({
        "mcp": {
            "id": "chatcut",
            "name": "New ChatCut",
            "command": "node",
            "args": ["new-server.js"],
            "secret_env_keys": ["KEY_A", "KEY_B"]
        },
        "secret_values": {}
    });
    let keys_fail = super::request::save_library_mcp_with(
        &root,
        &payload,
        |_, _| Err("模拟写入密钥失败".into()),
        crate::library::save_library,
    );
    assert_eq!(keys_fail.status, 409);
    let keys_fail_text = String::from_utf8_lossy(&keys_fail.body);
    assert!(!keys_fail_text.contains(stale_a));
    assert!(!keys_fail_text.contains(stale_b));
    assert!(
        !crate::library::read_library(&root)
            .unwrap()
            .mcps
            .iter()
            .any(|m| m.id == "chatcut")
    );
    assert_eq!(
        crate::library::read_keys(&root).unwrap().mcps["chatcut"]["KEY_A"],
        stale_a
    );

    // 5. Failing to write library.json rolls back library-keys.json to its previous contents.
    seed_stale_keys();
    let lib_fail = super::request::save_library_mcp_with(
        &root,
        &payload,
        crate::library::save_keys,
        |_, _| Err("模拟写入库文件失败".into()),
    );
    assert_eq!(lib_fail.status, 409);
    let lib_fail_text = String::from_utf8_lossy(&lib_fail.body);
    assert!(!lib_fail_text.contains(stale_a));
    assert!(!lib_fail_text.contains(stale_b));
    assert!(
        !crate::library::read_library(&root)
            .unwrap()
            .mcps
            .iter()
            .any(|m| m.id == "chatcut")
    );
    assert_eq!(
        crate::library::read_keys(&root).unwrap().mcps["chatcut"]["KEY_A"],
        stale_a
    );
    assert_eq!(
        crate::library::read_keys(&root).unwrap().mcps["chatcut"]["KEY_B"],
        stale_b
    );
}

#[test]
fn writes_wait_for_the_specialists_extension() {
    let temp = tempfile::tempdir().unwrap();
    let refusal = |method| super::request::extension_refusal(temp.path(), method);
    assert_eq!(refusal("POST").unwrap().status, 409);
    assert!(refusal("GET").is_none());
    crate::settings::switch(temp.path(), serde_json::json!({"specialists": true}));
    assert!(refusal("POST").is_none());
}
