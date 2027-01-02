use super::*;

mod long_bodies;
mod orphaned;
mod prompts;
mod swarm;

fn snapshot(id: &str, status: &str) -> Value {
    json!({
        "version": 1,
        "summary": {"id": id, "title": format!("T {id}"), "mode": "show", "status": status, "updated": "2026-10-15T00:00:00+00:00"},
        "director": {"view": "director", "mode": "show", "status": status, "round": {"seats": [{"seat_id": "a", "status": if status == "review" { "succeeded" } else { status }, "review": if status == "review" { "pending" } else { "none" }}]}, "messages": [{"text": "hi"}]},
    })
}

fn write(path: &Path, value: &Value) {
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, value.to_string()).unwrap();
}

/// Save a conversation's view in the database, as a server does with every save.
fn save_view(root: &Path, id: &str, view: &Value) {
    let state = json!({"kind": view["summary"]["mode"], "title": view["summary"]["title"]});
    crate::db::put(root, id, &state, view);
}

fn state(reader: &Reader, path: &str) -> Value {
    let response = reader.respond(path);
    assert_eq!(response.status, 200, "{path}");
    serde_json::from_slice(&response.body).unwrap()
}

#[test]
fn every_local_file_the_settings_and_scoring_pages_load_is_served() {
    let dir = tempfile::tempdir().unwrap();
    let reader = Reader::new(dir.path().to_path_buf());
    for (page, html) in [
        ("settings", include_str!("../../ui/settings.html")),
        ("score", include_str!("../../ui/score.html")),
    ] {
        let mut checked = 0;
        for attr in ["src=\"./", "href=\"./"] {
            for (at, _) in html.match_indices(attr) {
                let rest = &html[at + attr.len()..];
                let name = &rest[..rest.find('"').unwrap()];
                let path = format!("/{page}/{name}");
                assert_eq!(reader.respond(&path).status, 200, "{path}");
                checked += 1;
            }
        }
        assert!(checked > 0, "{page}");
    }
}

#[test]
fn routes_serve_views_and_reject_everything_else() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    save_view(root, "a1", &snapshot("a1", "review"));
    let mut task = snapshot("t1", "succeeded");
    task["director"]["mode"] = json!("task");
    save_view(root, "t1", &task);
    let reader = Reader::new(root.to_path_buf());

    assert_eq!(reader.respond("/").body, reader.respond("/chat/").body);
    assert_eq!(reader.respond("/panel/").status, 200);
    for (path, mime) in [
        ("/avatars.js", "text/javascript; charset=utf-8"),
        ("/avatar-claude.svg", "image/svg+xml"),
    ] {
        let response = reader.respond(path);
        assert_eq!(response.status, 200, "{path}");
        assert_eq!(response.content_type, mime, "{path}");
        assert!(!response.body.is_empty(), "{path}");
    }
    for path in [
        "/manage/manage.css",
        "/manage/theme.css",
        "/score/",
        "/score/score.js",
        "/score/score-logic.js",
        "/score/score-chart.js",
        "/score/score.css",
        "/score/seat-picks.js",
        "/score/seat-picks-logic.js",
        "/score/seat-picks.css",
        "/settings/",
        "/settings/settings.js",
        "/settings/settings-frame.js",
        "/settings/seat-rows.js",
        "/settings/autosave.js",
        "/settings/meeting-seats.js",
        "/settings/advanced.js",
        "/settings/review-switches.js",
        "/settings/seats.js",
        "/settings/t3-seats-image.js",
        "/settings/t3-seats.js",
        "/settings/voice-settings.js",
        "/settings/about-settings.js",
        "/settings/settings.css",
        "/settings/bots-library.js",
        "/settings/bots-settings.js",
        "/settings/bots-settings.css",
        "/chat/",
        "/chat/missing-group",
        "/chat/chat.js",
        "/chat/message-body.js",
        "/chat/office-settings.js",
        "/chat/chat-topics.js",
        "/chat/chat-swarm.js",
        "/chat/chat-linear.js",
        "/chat/office-gears.js",
        "/chat/office-look.js",
        "/chat/office-look.css",
        "/chat/chat-groups.js",
        "/chat/chat-sidebar.js",
        "/chat/actions.js",
        "/chat/chat.css",
        "/chat/onboarding-steps.js",
        "/chat/onboarding.js",
        "/chat/onboarding.css",
        "/chat/provider-health.js",
        "/panel/provider-health.js",
        "/settings/provider-health.js",
        "/chat/common.js",
        "/chat/appearance.js",
        "/panel/common.js",
        "/panel/appearance.js",
        "/panel/quota-format.js",
        "/panel/panel-quota.js",
        "/panel/panel-model.js",
        "/panel/panel.js",
        "/panel/panel.css",
    ] {
        let response = reader.respond(path);
        assert_eq!(response.status, 200, "{path}");
        let body = String::from_utf8_lossy(&response.body);
        for reference in ["mock.js", "AgentNaveMock", "isMock"] {
            assert!(!body.contains(reference), "{path} references {reference}");
        }
    }
    assert_eq!(
        reader.respond("/chat/").body,
        reader.respond("/chat/missing-group").body
    );
    assert_eq!(reader.respond("/chat/chat-bot-rooms.js").status, 404);
    assert_eq!(
        reader.respond("/panel/common.js").body,
        reader.respond("/chat/common.js").body
    );
    for path in [
        "/state",
        "/manage/",
        "/chat/mock.js",
        "/panel/mock.js",
        "/preview.html",
        "/chat/preview.js",
        "/c/a1/",
        "/p/a1/state",
        "/p/a1/transcript.jsonl",
        "/p/t1/state",
        "/c/t1/transcript.jsonl",
        "/transcript.jsonl",
        "/c/../state",
        "/c/a1",
        "/c/zz/state",
        "/x/a1/state",
        "/panel/state",
        "/panel/voice-menu.js",
        "/manage/unknown",
        "/manage/manage.js",
        "/chat/not-a-file.js",
        "/chat/group/extra",
    ] {
        assert_eq!(reader.respond(path).status, 404, "{path}");
    }
}

const MANAGER: &str = "s-0123456789abcdef0123456789abcdef";

#[test]
fn chats_do_not_wait_for_host_refresh() {
    let dir = tempfile::tempdir().unwrap();
    save(
        dir.path(),
        &task_snapshot("a1", "succeeded", "2026-10-15T00:00:00Z"),
    );
    let connection = crate::db::write(dir.path()).unwrap().unwrap();
    connection
        .execute(
            "INSERT INTO workspaces (id, owner, owner_host, title) VALUES (?1, ?1, 'claude', 'test')",
            [MANAGER],
        )
        .unwrap();
    drop(connection);
    let reader = Arc::new(Reader::new(dir.path().to_path_buf()));
    let home = dir.path().canonicalize().unwrap();
    let custom = home.join("custom-codex");
    let context = crate::hosts::Context {
        home: home.clone(),
        app: home.join("app"),
        data: home.join("app"),
        project: home.clone(),
        env: std::collections::BTreeMap::from([(
            "CODEX_HOME".into(),
            custom.display().to_string(),
        )]),
        search: Vec::new(),
        applications: Vec::new(),
    };
    reader.configure_hosts(context, Ok(std::collections::BTreeMap::new()));
    assert!(reader.boss_homes().codex.contains(&custom));
    let guard = reader.hosts.lock().unwrap();
    let (send, receive) = std::sync::mpsc::channel();
    let worker = Arc::clone(&reader);
    let thread = std::thread::spawn(move || {
        let response = worker.request("GET", "/app/chats", None, b"");
        send.send(response).unwrap();
    });
    let result = receive.recv_timeout(Duration::from_secs(3));
    drop(guard);
    thread.join().unwrap();
    let response = result.unwrap();
    assert_eq!(response.status, 200);
    let body: Value = serde_json::from_slice(&response.body).unwrap();
    assert!(!body["groups"].as_array().unwrap().is_empty());

    let moved = home.join("moved-codex");
    let body = json!({"id": "codex", "path": moved});
    let response = reader.request(
        "POST",
        "/app/hosts/root",
        Some("1"),
        body.to_string().as_bytes(),
    );
    assert_eq!(
        response.status,
        200,
        "{}",
        String::from_utf8_lossy(&response.body)
    );
    assert!(reader.boss_homes().codex.contains(&moved));
}

fn task_snapshot(id: &str, status: &str, updated: &str) -> Value {
    json!({"version": 1, "summary": {"id": id, "title": format!("任务 {id}"),
            "mode": "task", "status": status, "updated": updated, "host": "claude", "manager_session": MANAGER},
            "director": {"mode": "task", "tasks": [{"id": format!("t-{id}"), "provider": "codex", "model": "m",
                "time": updated, "status": status, "prompt": "请检查", "output": "# 结果\n\n**最后一行**", "elapsed_ms": 0}]}})
}

fn save(root: &Path, value: &Value) {
    save_view(root, value["summary"]["id"].as_str().unwrap(), value);
}

#[test]
fn codex_bosses_are_named_by_the_app_their_rollout_names() {
    let dir = tempfile::tempdir().unwrap();
    let bosses = [
        ("s-dddddddddddddddddddddddddddddddd", "Codex Desktop"),
        ("s-eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee", "codex-tui"),
        ("s-ffffffffffffffffffffffffffffffff", "codex_vscode"),
    ];
    for (workspace, _) in bosses {
        let mut item = task_snapshot(&workspace[2..10], "succeeded", "2026-10-15T00:00:00Z");
        item["summary"]["manager_session"] = json!(workspace);
        item["summary"]["host"] = json!("codex");
        save(dir.path(), &item);
    }
    let connection = crate::db::write(dir.path()).unwrap().unwrap();
    for (workspace, originator) in bosses {
        let file = dir.path().join(format!("{originator}.jsonl"));
        fs::write(
            &file,
            format!("{{\"payload\":{{\"originator\":\"{originator}\"}}}}\n"),
        )
        .unwrap();
        connection
            .execute(
                "INSERT INTO workspaces (id, owner, owner_host, owner_file) \
                     VALUES (?1, ?1, 'codex', ?2)",
                rusqlite::params![workspace, file.to_str().unwrap()],
            )
            .unwrap();
    }
    let reader = Reader::new(dir.path().to_path_buf());
    let shown = |id: &str| {
        let chat = state(&reader, &format!("/app/chats/{id}"));
        (chat["app"].clone(), chat["label"].clone())
    };
    assert_eq!(
        shown("s-dddddddddddddddddddddddddddddddd"),
        (json!("codex-desktop"), json!("Codex 桌面"))
    );
    assert_eq!(
        shown("s-eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"),
        (Value::Null, json!("Codex CLI"))
    );
    assert_eq!(
        shown("s-ffffffffffffffffffffffffffffffff"),
        (Value::Null, json!("Codex"))
    );
}

#[test]
fn chats_separate_host_sessions() {
    let dir = tempfile::tempdir().unwrap();
    for (id, session) in [
        ("a", MANAGER),
        ("b", MANAGER),
        ("c", "s-ffffffffffffffffffffffffffffffff"),
    ] {
        let mut item = task_snapshot(id, "succeeded", "2026-10-15T00:00:00Z");
        item["summary"]["manager_session"] = json!(session);
        save(dir.path(), &item);
    }
    // Claude Desktop's Code tab runs Claude Code too; its transcripts say which app started them.
    let connection = crate::db::write(dir.path()).unwrap().unwrap();
    for (workspace, entrypoint) in [
        (MANAGER, "cli"),
        ("s-ffffffffffffffffffffffffffffffff", "claude-desktop"),
    ] {
        let file = dir.path().join(format!("{entrypoint}.jsonl"));
        fs::write(
            &file,
            format!("{{\"type\":\"user\",\"entrypoint\":\"{entrypoint}\"}}\n"),
        )
        .unwrap();
        connection
            .execute(
                "INSERT INTO workspaces (id, owner, owner_host, owner_file) \
                     VALUES (?1, ?1, 'claude', ?2)",
                rusqlite::params![workspace, file.to_str().unwrap()],
            )
            .unwrap();
    }
    let reader = Reader::new(dir.path().to_path_buf());
    let groups = state(&reader, "/app/chats");
    assert_eq!(groups["groups"].as_array().unwrap().len(), 2);
    let shown = |id: &str| {
        let chat = state(&reader, &format!("/app/chats/{id}"));
        (
            chat["host"].clone(),
            chat["app"].clone(),
            chat["label"].clone(),
        )
    };
    assert_eq!(
        shown("s-ffffffffffffffffffffffffffffffff"),
        (
            json!("claude"),
            json!("claude-desktop"),
            json!("Claude 桌面")
        )
    );
    assert_eq!(
        shown(MANAGER),
        (json!("claude"), Value::Null, json!("Claude Code"))
    );
    // The same chat resumed in the CLI appends to its transcript; the latest entrypoint wins.
    let mut resumed = fs::OpenOptions::new()
        .append(true)
        .open(dir.path().join("claude-desktop.jsonl"))
        .unwrap();
    std::io::Write::write_all(&mut resumed, b"{\"entrypoint\":\"cli\"}\n").unwrap();
    assert_eq!(
        shown("s-ffffffffffffffffffffffffffffffff"),
        (json!("claude"), Value::Null, json!("Claude Code"))
    );
    assert_eq!(
        state(&reader, &format!("/app/chats/{MANAGER}"))["conversations"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
}

#[test]
fn chats_aggregate_sessions_merge_latest_members_and_reflect_saved_changes() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    // The earliest conversation names the chat unless it kept the default task title.
    let mut first = task_snapshot("z", "succeeded", "2026-10-15T02:00:01.000001Z");
    first["summary"]["title"] = json!("codex 任务");
    first["director"]["tasks"][0]["cwd"] = json!("/work/first-project");
    save(root, &first);
    // A different offset still denotes a newer activity than z, even within the same millisecond.
    let mut newer = task_snapshot("b", "blocked", "2026-10-15T10:00:01.000002+08:00");
    newer["director"]["tasks"][0]["cwd"] = json!("/work/newer-project");
    save(root, &newer);
    let mut unknown = task_snapshot("unknown", "succeeded", "2026-10-15T00:00:00Z");
    unknown["summary"]["manager_session"] = json!("s-eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee");
    unknown["summary"]["host"] = Value::Null;
    unknown["director"]["tasks"][0]["model"] = Value::Null;
    unknown["director"]["tasks"][0]["time"] = json!("2026-10-14T23:59:59.750123Z");
    unknown["director"]["tasks"][0]["elapsed_ms"] = json!(1500);
    save(root, &unknown);
    let reader = Reader::new(root.to_path_buf());
    let groups = state(&reader, "/app/chats");
    assert_eq!(groups["groups"].as_array().unwrap().len(), 2);
    assert_eq!(groups["groups"][0]["group"], MANAGER);
    assert_eq!(groups["groups"][0]["conversations"], 2);
    assert_eq!(groups["groups"][0]["title"], "任务 b");
    assert_eq!(groups["groups"][0]["title_id"], "b");
    // The project stays where the workspace began, not where its latest call worked.
    assert_eq!(groups["groups"][0]["project"], "first-project");
    // No record says which app this boss runs in, so neither name is claimed.
    assert_eq!(groups["groups"][0]["label"], "Claude");
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    assert_eq!(chat["members"].as_array().unwrap().len(), 1);
    assert_eq!(chat["members"][0]["conversation"], "b");
    assert_eq!(chat["members"][0]["status"], "blocked");
    assert_eq!(chat["conversations"][0]["id"], "z");
    let unknown = state(&reader, "/app/chats/s-eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee");
    assert_eq!(unknown["host"], Value::Null);
    assert_eq!(unknown["label"], "未知主管");
    assert_eq!(unknown["members"][0]["key"], "codex/");
    // A view the service has not rebuilt stays unnamed; the App makes up no name for it.
    assert_eq!(unknown["desks"][0]["identity"], Value::Null);
    assert_eq!(unknown["project"], Value::Null);
    assert_eq!(unknown["members"][0]["line"], "结果");
    assert_eq!(
        unknown["messages"][1]["time"],
        "2026-10-15T00:00:01.250123Z"
    );
    assert!(unknown["color"].as_u64().unwrap() < 8);
    // The project arrives from a background thread, so it may differ between two reads.
    let settled = |mut chat: Value| {
        for key in ["project_key", "project_label", "project_path"] {
            chat.as_object_mut().unwrap().remove(key);
        }
        chat
    };
    assert_eq!(
        settled(state(&reader, &format!("/app/chats/{MANAGER}"))),
        settled(chat)
    );
    assert_eq!(
        state(&reader, "/app/chats/s-eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee")["color"],
        unknown["color"]
    );
    let mut changed = newer;
    changed["director"]["tasks"][0]["error"] = json!("**需要授权**");
    save(root, &changed);
    assert_eq!(
        state(&reader, &format!("/app/chats/{MANAGER}"))["members"][0]["line"],
        "受阻：需要授权"
    );
    changed["director"]["tasks"][0]["status"] = json!("cancelled");
    changed["director"]["tasks"][0]["error"] = json!("cancelled: invocation was cancelled");
    save(root, &changed);
    assert_eq!(
        state(&reader, &format!("/app/chats/{MANAGER}"))["members"][0]["line"],
        "已取消"
    );
}

#[test]
fn chat_live_overrides_disk_and_typing_is_unique_and_stable() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    save(
        root,
        &task_snapshot("a", "succeeded", "2026-10-15T01:00:00Z"),
    );
    let mut a = task_snapshot("a", "running", "2026-10-15T02:00:00Z");
    a["director"]["tasks"][0]["output"] = json!("one\ntwo\nthree\nfour\n**five**\n");
    let b = task_snapshot("b", "running", "2026-10-15T01:30:00Z");
    // A newer finished call of the same member must not hide another active call's typing.
    save(
        root,
        &task_snapshot("c", "succeeded", "2026-10-15T03:00:00Z"),
    );
    save(root, &a);
    save(root, &b);
    let live = root.join("live/1-fresh.json");
    write(
        &live,
        &json!({"version": 2, "conversations": {"a": {"tasks": {"t-a": {"output": a["director"]["tasks"][0]["output"]}}}, "b": {"tasks": {"t-b": {"output": ""}}}}}),
    );
    let reader = Reader::new(root.to_path_buf());
    let path = format!("/app/chats/{MANAGER}");
    let chat = state(&reader, &path);
    assert_eq!(chat["live"], true);
    assert_eq!(chat["status"], "running");
    assert_eq!(chat["conversations"].as_array().unwrap().len(), 3);
    assert_eq!(chat["members"][0]["conversation"], "a");
    let messages = chat["messages"].as_array().unwrap();
    // Each running thread keeps its own bubble, keyed by desk and conversation.
    let typing_a = |messages: &[Value]| {
        messages
            .iter()
            .find(|m| m["id"] == "typing:task:a:t-a:a:")
            .cloned()
            .unwrap()
    };
    assert_eq!(messages.iter().filter(|m| m["kind"] == "typing").count(), 2);
    assert!(messages.iter().any(|m| m["id"] == "typing:task:b:t-b:b:"));
    assert_eq!(typing_a(messages)["text"], "two\nthree\nfour\n**five**");
    a["director"]["tasks"][0]["output"] = json!("new tail");
    write(
        &live,
        &json!({"version": 2, "conversations": {"a": {"tasks": {"t-a": {"output": a["director"]["tasks"][0]["output"]}}}, "b": {"tasks": {"t-b": {"output": ""}}}}}),
    );
    let next = state(&reader, &path);
    assert_eq!(
        typing_a(next["messages"].as_array().unwrap())["text"],
        "new tail"
    );
    fs::File::options()
        .write(true)
        .open(&live)
        .unwrap()
        .set_modified(SystemTime::now() - LIVE_FRESH - Duration::from_secs(1))
        .unwrap();
    let stale = state(&reader, &path);
    assert_eq!(stale["live"], false);
    // Expired tails stop overriding the saved running call's output.
    assert_eq!(
        typing_a(stale["messages"].as_array().unwrap())["text"],
        "two\nthree\nfour\n**five**"
    );
}

#[test]
fn tail_live_files_lay_over_saved_running_work_only() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    save(root, &task_snapshot("a", "running", "2026-10-15T02:00:00Z"));
    save(
        root,
        &task_snapshot("c", "succeeded", "2026-10-15T03:00:00Z"),
    );
    let old_live = root.join("live/old.json");
    write(
        &old_live,
        &json!({"version": 1, "conversations": {
            "a": task_snapshot("a", "failed", "2099-01-01T00:00:00Z")
        }}),
    );
    let without_old = Reader::new(root.to_path_buf());
    assert_eq!(
        without_old
            .overview()
            .items
            .iter()
            .find(|item| item.id == "a")
            .unwrap()
            .status,
        "running"
    );
    assert!(
        !state(&without_old, &format!("/app/chats/{MANAGER}"))["live"]
            .as_bool()
            .unwrap()
    );
    fs::remove_file(old_live).unwrap();
    write(
        &root.join("live/1-tails.json"),
        &json!({"version": 2, "conversations": {
                "a": {"tasks": {"t-a": {"output": "streamed tail", "reported_model": null,
                    "doing": "tool:Read", "doing_since": "2026-10-15T02:00:30+00:00", "output_at": "2026-10-15T02:01:00+00:00",
                    "tools": ["Grep", "Read"]}}, "seats": {}},
                "c": {"tasks": {"t-c": {"output": "late tail", "reported_model": null}}, "seats": {}},
                // Tails without saved views beneath them show nothing.
                "gone": {"tasks": {"t-gone": {"output": "x", "reported_model": null}}, "seats": {}}}}),
    );
    let reader = Reader::new(root.to_path_buf());
    let overview = reader.overview();
    assert_eq!((overview.items.len(), overview.count("running")), (2, 1));
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    assert_eq!(chat["live"], true);
    let messages = chat["messages"].as_array().unwrap();
    let typing: Vec<_> = messages.iter().filter(|m| m["kind"] == "typing").collect();
    assert_eq!(typing.len(), 1);
    assert_eq!(typing[0]["text"], "streamed tail");
    assert_eq!(typing[0]["doing_since"], "2026-10-15T02:00:30+00:00");
    assert_eq!(typing[0]["tools"], json!(["Grep", "Read"]));
    assert_eq!(
        (&typing[0]["doing"], &typing[0]["output_at"]),
        (&json!("tool:Read"), &json!("2026-10-15T02:01:00+00:00"))
    );
    // A finished task keeps its saved answer.
    assert!(!messages.iter().any(|m| m["text"] == "late tail"));
    // A heartbeat that only refreshes the mtime keeps the parsed payload.
    let path = root.join("live/1-tails.json");
    let parsed = |reader: &Reader| reader.live_files.lock().unwrap()[&path].clone();
    let before = parsed(&reader);
    fs::File::options()
        .write(true)
        .open(&path)
        .unwrap()
        .set_modified(SystemTime::now() + Duration::from_secs(1))
        .unwrap();
    reader.overview();
    let after = parsed(&reader);
    assert_ne!(after.0, before.0);
    assert!(Arc::ptr_eq(
        after.3.as_ref().unwrap(),
        before.3.as_ref().unwrap()
    ));
    // A clock that jumped backward must not leave a crashed server's live file fresh forever.
    fs::File::options()
        .write(true)
        .open(&path)
        .unwrap()
        .set_modified(SystemTime::now() + Duration::from_secs(60))
        .unwrap();
    assert!(
        !state(&reader, &format!("/app/chats/{MANAGER}"))["live"]
            .as_bool()
            .unwrap()
    );
}

#[test]
fn show_chats_project_prompts_answers_review_absence_and_typing() {
    let dir = tempfile::tempdir().unwrap();
    let mut show = snapshot("show", "running");
    show["summary"]["updated"] = json!("2026-10-15T00:00:03Z");
    show["summary"]["manager_session"] = json!(MANAGER);
    show["summary"]["host"] = json!("codex");
    show["director"] = json!({"mode": "show", "seats": [
            {"id": "a", "label": "甲", "provider": "claude", "model": "m"},
            {"id": "b", "label": "乙", "provider": "codex", "model": "m"},
            {"id": "c", "label": "丙", "provider": "grok", "model": "m"},
            {"id": "d", "label": "丁", "provider": "claude", "model": "m"}],
            "messages": [
                {"kind": "task", "speaker": "@host", "manager_model": "requested", "manager_reported_model": "gpt-6", "round": 1, "text": "题目", "time": "2026-10-15T00:00:00Z", "recipients": [
                    {"seat": "a", "provider": "claude", "model": "m"},
                    {"seat": "d", "provider": "claude", "model": "m"}]},
                {"kind": "answer", "speaker": "a", "round": 1, "text": "# 已提交", "time": "2026-10-15T00:00:01Z"},
                {"kind": "answer", "speaker": "d", "round": 1, "text": "丁的回答", "time": "2026-10-15T00:00:01Z"},
                {"kind": "absent", "speaker": "b", "round": 1, "text": "（本轮未作答：受阻）", "time": "2026-10-15T00:00:02Z"},
                {"kind": "host", "speaker": "@host", "round": 1, "text": "继续", "time": "2026-10-15T00:00:03Z"}],
            "rounds": [{"number": 1, "seats": [{"seat_id": "a", "status": "succeeded"}, {"seat_id": "d", "status": "succeeded"}]}],
            "round": {"number": 2, "seats": [
                {"seat_id": "a", "status": "succeeded", "review": "pending", "output": "待审核私密回答"},
                {"seat_id": "b", "status": "running", "output": "**正在写**", "doing": "thinking", "output_at": "2026-10-15T00:00:02Z"},
                {"seat_id": "c", "status": "not_started"}]}});
    save(dir.path(), &show);
    let reader = Reader::new(dir.path().to_path_buf());
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    let messages = chat["messages"].as_array().unwrap();
    assert_eq!(messages.iter().filter(|m| m["kind"] == "prompt").count(), 2);
    let prompts: Vec<_> = messages.iter().filter(|m| m["kind"] == "prompt").collect();
    assert_eq!(prompts[0]["speaker"]["model"], "gpt-6");
    assert_eq!(prompts[0]["speaker"]["model_source"], "native");
    assert_eq!(prompts[0]["speaker"]["provider"], "codex");
    assert_eq!(prompts[0]["speaker"]["label"], "Codex");
    // Two of four seats were called, so the round names them rather than @all.
    let called: Vec<_> = prompts[0]["to"]
        .as_array()
        .unwrap()
        .iter()
        .map(|t| &t["key"])
        .collect();
    let recipients: Vec<_> = prompts[0]["recipients"]
        .as_array()
        .unwrap()
        .iter()
        .map(|r| &r["key"])
        .collect();
    assert_eq!(called, recipients);
    assert_eq!(called.len(), 2);
    assert_eq!(prompts[1]["to"], json!([{"key": "@all", "handle": "@all"}]));
    assert_eq!(prompts[0]["recipients"][0]["seat"], "a");
    assert_ne!(
        prompts[0]["recipients"][0]["focus"],
        prompts[0]["recipients"][1]["focus"]
    );
    for (body, index) in [("# 已提交", 0), ("丁的回答", 1)] {
        assert_eq!(
            messages.iter().find(|m| m["text"] == body).unwrap()["focus"],
            prompts[0]["recipients"][index]["focus"]
        );
    }
    assert_eq!(prompts[1]["speaker"]["model"], "");
    assert!(
        messages
            .iter()
            .any(|m| m["kind"] == "reply" && m["text"] == "# 已提交")
    );
    assert!(
        messages
            .iter()
            .any(|m| m["kind"] == "notice" && m["status"] == "blocked")
    );
    assert!(
        messages
            .iter()
            .any(|m| m["kind"] == "reply" && m["text"] == "待审核私密回答")
    );
    assert!(messages.iter().any(|m| m["text"] == "待审核私密回答"));
    let review_notice = messages
        .iter()
        .find(|m| m["text"] == "待审核私密回答")
        .unwrap();
    assert_eq!(review_notice["status"], "review");
    assert_eq!(review_notice["focus"], prompts[0]["recipients"][0]["focus"]);
    assert_eq!(messages.last().unwrap()["focus"], "seat:show:b");
    assert_eq!(messages.last().unwrap()["kind"], "typing");
    assert_eq!(
        (
            &messages.last().unwrap()["doing"],
            &messages.last().unwrap()["output_at"]
        ),
        (&json!("thinking"), &json!("2026-10-15T00:00:02Z"))
    );
    let members = chat["members"].as_array().unwrap();
    assert_eq!(
        members.iter().find(|m| m["key"] == "claude/m").unwrap()["line"],
        "待审核：请在主管对话中决定"
    );
    assert_eq!(
        members.iter().find(|m| m["key"] == "codex/m").unwrap()["line"],
        "正在写"
    );
    assert_eq!(
        members.iter().find(|m| m["key"] == "grok/m").unwrap()["status"],
        "pending"
    );
}

#[test]
fn show_chats_keep_private_history_after_new_rounds() {
    let dir = tempfile::tempdir().unwrap();
    let mut show = snapshot("private-show", "finished");
    show["summary"]["manager_session"] = json!(MANAGER);
    show["director"] = json!({"mode": "show", "seats": [
            {"id": "a", "provider": "claude", "model": "m"}],
            "messages": [],
            "private_messages": [
                {"round": 1, "seat_id": "a", "reported_model": "m-old", "text": "旧轮私信", "time": "2026-10-15T00:00:00Z"},
                {"round": 2, "seat_id": "a", "reported_model": "m-native", "text": "本轮私信", "time": "2026-10-15T00:00:01Z"}],
            "round": {"number": 2, "seats": [
                {"seat_id": "a", "status": "succeeded", "reported_model": "m-native", "review": "private", "output": "本轮私信"}]}});
    save(dir.path(), &show);
    let reader = Reader::new(dir.path().to_path_buf());
    let path = format!("/app/chats/{MANAGER}");
    let first = state(&reader, &path);
    let messages = first["messages"].as_array().unwrap();
    assert_eq!(messages.len(), 2);
    assert!(
        messages
            .iter()
            .all(|m| m["private"] == true && m["kind"] == "reply")
    );
    assert_eq!(messages[0]["text"], "旧轮私信");
    assert_eq!(messages[1]["text"], "本轮私信");
    assert_eq!(messages[0]["speaker"]["model"], "m-old");
    assert_eq!(messages[1]["speaker"]["model"], "m-native");
    assert_eq!(messages[1]["focus"], "seat:private-show:a");
    show["director"]["round"] = json!({"number": 3, "seats": []});
    save(dir.path(), &show);
    assert_eq!(state(&reader, &path)["messages"], first["messages"]);
}

/// A workspace row with a title and no conversation, as a boss that never dispatched leaves it.
fn only_boss_row(root: &Path) {
    crate::db::put(root, "other", &json!({}), &json!({}));
    let connection = crate::db::write(root).unwrap().unwrap();
    connection.execute("DELETE FROM conversations", []).unwrap();
    connection
        .execute(
            "INSERT INTO workspaces (id, owner, owner_host, pending, note, released, title, cwd) \
             VALUES (?1, ?1, 'codex', 1, '下一步', '2026-01-02T00:00:00Z', '发版', '/work/agentnave')",
            [MANAGER],
        )
        .unwrap();
}

#[test]
fn workspace_with_only_a_boss_shows_its_title_and_handoff_note() {
    let dir = tempfile::tempdir().unwrap();
    only_boss_row(dir.path());
    let reader = Reader::new(dir.path().to_path_buf());

    let list = state(&reader, "/app/chats");
    let group = &list["groups"][0];
    assert_eq!(group["group"], MANAGER);
    assert_eq!(group["title"], "发版");
    assert_eq!(group["project"], "agentnave");
    assert_eq!(group["handoff"], "pending");
    assert_eq!(group["conversations"], 0);

    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    let message = chat["messages"].as_array().unwrap().last().unwrap();
    assert_eq!(message["kind"], "handoff");
    assert_eq!(message["detail"], "下一步");

    let stage = state(&reader, "/app/stage");
    assert_eq!(stage["managers"][0]["group"], MANAGER);
}

#[test]
fn workspace_handoff_is_read_into_chat_and_refreshes_without_new_tasks() {
    let dir = tempfile::tempdir().unwrap();
    save(
        dir.path(),
        &task_snapshot("handoff-task", "succeeded", "2026-01-01T00:00:00Z"),
    );
    let connection = crate::db::write(dir.path()).unwrap().unwrap();
    connection.execute(
            "INSERT INTO workspaces (id, owner, owner_host, pending, note, released) VALUES (?1, ?1, 'claude', 1, ?2, '2026-01-02T00:00:00Z')",
            rusqlite::params![MANAGER, "<script>untrusted</script>\n下一步"],
        ).unwrap();
    let reader = Reader::new(dir.path().to_path_buf());
    let path = format!("/app/chats/{MANAGER}");
    let waiting_list = state(&reader, "/app/chats");
    assert!(
        waiting_list["groups"][0]["preview"]
            .as_str()
            .unwrap()
            .contains("等待接手")
    );
    let waiting = state(&reader, &path);
    let message = waiting["messages"].as_array().unwrap().last().unwrap();
    assert_eq!(message["kind"], "handoff");
    assert_eq!(message["text"], "Claude 交出工作区，等待接手");
    assert_eq!(message["detail"], "<script>untrusted</script>\n下一步");
    assert_eq!(message["time"], "2026-01-02T00:00:00Z");
    connection.execute(
            "UPDATE workspaces SET owner = 'new-boss', previous_host = owner_host, owner_host = 'codex', pending = 0 WHERE id = ?1",
            [MANAGER],
        ).unwrap();
    let claimed_list = state(&reader, "/app/chats");
    assert!(
        claimed_list["groups"][0]["preview"]
            .as_str()
            .unwrap()
            .contains("Codex 已接手")
    );
    let claimed = state(&reader, &path);
    assert!(
        claimed["threads"]
            .as_array()
            .unwrap()
            .iter()
            .all(|t| t["kind"].is_string())
    );
    assert_eq!(waiting["took_over"], Value::Null);
    assert_eq!(claimed["took_over"], "Codex 接手了 Claude");
    assert_eq!(claimed["previous_host"], "claude");
    assert_eq!(claimed["previous_label"], "Claude");
    let message = claimed["messages"].as_array().unwrap().last().unwrap();
    assert_eq!(message["text"], "Claude 交出工作区，Codex 已接手");
    assert_eq!(claimed["omitted"], 0);
    connection
        .execute(
            "UPDATE workspaces SET owner = id, previous_host = NULL, pending = 0 WHERE id = ?1",
            [MANAGER],
        )
        .unwrap();
    assert!(
        state(&reader, &path)["messages"]
            .as_array()
            .unwrap()
            .iter()
            .all(|m| m["kind"] != "handoff")
    );
    connection
        .execute(
            "UPDATE workspaces SET owner = 'creator', origin = 'creator' WHERE id = ?1",
            [MANAGER],
        )
        .unwrap();
    assert!(
        state(&reader, &path)["messages"]
            .as_array()
            .unwrap()
            .iter()
            .all(|m| m["kind"] != "handoff")
    );
}

#[test]
fn handoff_links_show_claimed_then_bidirectional_links_then_cleaned() {
    let dir = tempfile::tempdir().unwrap();
    let target = "s-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    let mut source_snap = task_snapshot("src-task", "succeeded", "2026-01-01T00:00:00Z");
    source_snap["summary"]["title"] = json!("来源任务");
    save(dir.path(), &source_snap);
    let connection = crate::db::write(dir.path()).unwrap().unwrap();
    connection
        .execute(
            "UPDATE conversations SET manager_session = ?1 WHERE id = 'src-task'",
            [MANAGER],
        )
        .unwrap();
    connection
        .execute(
            "INSERT INTO workspaces (id, owner, origin, owner_host, pending, note, released) \
             VALUES (?1, ?1, ?1, 'claude', 0, 'handoff details', '2026-01-02T00:00:00Z')",
            [MANAGER],
        )
        .unwrap();
    connection
        .execute(
            "INSERT INTO workspace_links (source_workspace, target_boss, target_workspace, target_host, claimed_at) \
             VALUES (?1, ?2, NULL, 'codex', '2026-01-02T01:00:00Z')",
            [MANAGER, target],
        )
        .unwrap();
    let reader = Reader::new(dir.path().to_path_buf());

    // Before target dispatches: no placeholder workspace exists; source shows plain claimed status.
    let list_before = state(&reader, "/app/chats");
    assert_eq!(list_before["groups"].as_array().unwrap().len(), 1);
    let source_claimed = state(&reader, &format!("/app/chats/{MANAGER}"));
    assert_eq!(source_claimed["handoff"], Value::Null);
    assert_eq!(source_claimed["took_over"], Value::Null);
    assert_eq!(
        source_claimed["handoff_to"],
        json!([{"status": "claimed", "host": "codex", "label": "Codex", "claimed_at": "2026-01-02T01:00:00Z"}])
    );
    let last_msg = source_claimed["messages"]
        .as_array()
        .unwrap()
        .last()
        .unwrap();
    assert_eq!(last_msg["kind"], "handoff");
    assert_eq!(last_msg["text"], "Claude 交出工作区，已由 Codex 接手");
    assert_eq!(last_msg["detail"], "handoff details");
    assert!(
        source_claimed["boss_messages"]
            .as_array()
            .unwrap()
            .iter()
            .all(|m| m["kind"] != "handoff")
    );

    // Once target dispatches, both offices carry mutual links.
    let mut target_snap = task_snapshot("dst-task", "succeeded", "2026-01-03T00:00:00Z");
    target_snap["summary"]["manager_session"] = json!(target);
    target_snap["summary"]["host"] = json!("codex");
    target_snap["summary"]["title"] = json!("接手继续");
    save(dir.path(), &target_snap);
    connection
        .execute(
            "UPDATE conversations SET manager_session = ?1 WHERE id = 'dst-task'",
            [target],
        )
        .unwrap();
    connection
        .execute(
            "UPDATE workspace_links SET target_workspace = ?1 WHERE source_workspace = ?2 AND target_boss = ?1",
            [target, MANAGER],
        )
        .unwrap();
    let source_linked = state(&reader, &format!("/app/chats/{MANAGER}"));
    assert_eq!(
        source_linked["handoff_to"],
        json!([{"status": "linked", "group": target, "host": "codex", "label": "Codex", "title": "接手继续", "claimed_at": "2026-01-02T01:00:00Z"}])
    );
    let target_linked = state(&reader, &format!("/app/chats/{target}"));
    assert_eq!(target_linked["handoff"], Value::Null);
    assert_eq!(
        target_linked["handoff_from"],
        json!([{"status": "linked", "group": MANAGER, "host": "claude", "label": "Claude", "title": "来源任务", "claimed_at": "2026-01-02T01:00:00Z"}])
    );

    // Deleting source leaves target showing cleaned.
    drop(connection);
    assert_eq!(
        crate::manage::delete(dir.path(), "src-task")["status"],
        "deleted"
    );
    let target_cleaned = state(&reader, &format!("/app/chats/{target}"));
    assert_eq!(
        target_cleaned["handoff_from"],
        json!([{"status": "cleaned", "claimed_at": "2026-01-02T01:00:00Z"}])
    );
}

#[test]
fn a_handoff_closed_by_hand_names_no_claimer_and_keeps_its_note() {
    let dir = tempfile::tempdir().unwrap();
    only_boss_row(dir.path());
    let marked = crate::manage::mark_taken_over(dir.path(), MANAGER);
    assert_eq!(marked["status"], "marked");
    let reader = Reader::new(dir.path().to_path_buf());
    let list = state(&reader, "/app/chats");
    assert_eq!(list["groups"][0]["handoff"], Value::Null);
    assert_eq!(list["groups"][0]["updated"], "2026-01-02T00:00:00Z");
    let office = state(&reader, &format!("/app/chats/{MANAGER}"));
    assert_eq!(office["handoff_to"][0]["status"], "marked");
    let card = office["messages"].as_array().unwrap().last().unwrap();
    assert_eq!(card["text"], "Codex 交出工作区，已标为已接手");
    assert_eq!(card["detail"], "下一步");
}

#[test]
fn repeated_handoffs_emit_separate_cards_with_unique_ids_latest_note_and_matching_host_names() {
    let dir = tempfile::tempdir().unwrap();
    let first_target = "s-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    let second_target = "s-cccccccccccccccccccccccccccccccc";
    let mut source_snap = task_snapshot("src-task", "succeeded", "2026-01-01T00:00:00Z");
    source_snap["summary"]["title"] = json!("多次交接");
    save(dir.path(), &source_snap);
    let connection = crate::db::write(dir.path()).unwrap().unwrap();
    connection
        .execute(
            "UPDATE conversations SET manager_session = ?1 WHERE id = 'src-task'",
            [MANAGER],
        )
        .unwrap();
    connection
        .execute(
            "INSERT INTO workspaces (id, owner, origin, owner_host, pending, note, released) \
             VALUES (?1, ?1, ?1, 'claude', 1, 'second note', '2026-01-03T00:00:00Z')",
            [MANAGER],
        )
        .unwrap();
    connection
        .execute(
            "INSERT INTO workspace_links (source_workspace, target_boss, target_workspace, target_host, claimed_at) \
             VALUES (?1, ?2, NULL, 'codex', '2026-01-02T01:00:00Z')",
            [MANAGER, first_target],
        )
        .unwrap();
    let reader = Reader::new(dir.path().to_path_buf());

    // Claimed once earlier and handed over again: two separate cards, latest note only on waiting card.
    let while_waiting = state(&reader, &format!("/app/chats/{MANAGER}"));
    assert_eq!(while_waiting["label"], "Claude");
    let cards: Vec<_> = while_waiting["messages"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|m| m["kind"] == "handoff")
        .collect();
    assert_eq!(cards.len(), 2);
    assert_eq!(
        cards[0]["id"],
        format!("{MANAGER}:handoff:claim:{first_target}")
    );
    assert_eq!(cards[0]["time"], "2026-01-02T01:00:00Z");
    assert_eq!(cards[0]["text"], "Claude 交出工作区，已由 Codex 接手");
    assert_eq!(cards[0]["detail"], Value::Null);
    assert_eq!(cards[1]["id"], format!("{MANAGER}:handoff:pending"));
    assert_eq!(cards[1]["time"], "2026-01-03T00:00:00Z");
    assert_eq!(cards[1]["text"], "Claude 交出工作区，等待接手");
    assert_eq!(cards[1]["detail"], "second note");

    // Claimed a second time by a claude boss: pending card clears, both claim cards remain with stable IDs.
    connection
        .execute(
            "UPDATE workspaces SET pending = 0, released = '2026-01-03T00:00:00Z' WHERE id = ?1",
            [MANAGER],
        )
        .unwrap();
    connection
        .execute(
            "INSERT INTO workspace_links (source_workspace, target_boss, target_workspace, target_host, claimed_at) \
             VALUES (?1, ?2, NULL, 'claude', '2026-01-04T00:00:00Z')",
            [MANAGER, second_target],
        )
        .unwrap();
    let after_second = state(&reader, &format!("/app/chats/{MANAGER}"));
    assert_eq!(after_second["handoff_to"][1]["label"], "Claude");
    let cards: Vec<_> = after_second["messages"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|m| m["kind"] == "handoff")
        .collect();
    assert_eq!(cards.len(), 2);
    assert_eq!(
        cards[0]["id"],
        format!("{MANAGER}:handoff:claim:{first_target}")
    );
    assert_eq!(cards[0]["detail"], Value::Null);
    assert_eq!(
        cards[1]["id"],
        format!("{MANAGER}:handoff:claim:{second_target}")
    );
    assert_eq!(cards[1]["time"], "2026-01-04T00:00:00Z");
    assert_eq!(cards[1]["text"], "Claude 交出工作区，已由 Claude 接手");
    assert_eq!(cards[1]["detail"], "second note");

    // Source transcript resolving to Claude Desktop updates office header, mutual link, and handoff cards together.
    let desktop_file = dir.path().join("claude-desktop.jsonl");
    fs::write(
        &desktop_file,
        "{\"type\":\"user\",\"entrypoint\":\"claude-desktop\"}\n",
    )
    .unwrap();
    connection
        .execute(
            "UPDATE workspaces SET owner_file = ?1 WHERE id = ?2",
            [desktop_file.to_str().unwrap(), MANAGER],
        )
        .unwrap();
    let mut target_snap = task_snapshot("dst-two", "succeeded", "2026-01-05T00:00:00Z");
    target_snap["summary"]["manager_session"] = json!(second_target);
    target_snap["summary"]["host"] = json!("claude");
    save(dir.path(), &target_snap);
    connection
        .execute(
            "UPDATE conversations SET manager_session = ?1 WHERE id = 'dst-two'",
            [second_target],
        )
        .unwrap();
    connection
        .execute(
            "UPDATE workspace_links SET target_workspace = ?1 WHERE source_workspace = ?2 AND target_boss = ?1",
            [second_target, MANAGER],
        )
        .unwrap();
    let source_desktop = state(&reader, &format!("/app/chats/{MANAGER}"));
    let target_office = state(&reader, &format!("/app/chats/{second_target}"));
    assert_eq!(source_desktop["label"], "Claude 桌面");
    assert_eq!(target_office["label"], "Claude");
    assert_eq!(target_office["handoff_from"][0]["label"], "Claude 桌面");
    assert_eq!(target_office["handoff_from"][0]["app"], "claude-desktop");
    let desktop_cards: Vec<_> = source_desktop["messages"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|m| m["kind"] == "handoff")
        .collect();
    assert_eq!(
        desktop_cards[0]["text"],
        "Claude 桌面 交出工作区，已由 Codex 接手"
    );
    assert_eq!(
        desktop_cards[1]["text"],
        "Claude 桌面 交出工作区，已由 Claude 接手"
    );
}

#[test]
fn boss_identity_survives_the_chat_message_window_without_retaining_prompt_bodies() {
    let dir = tempfile::tempdir().unwrap();
    let mut old = task_snapshot("old-boss", "succeeded", "2026-01-01T00:00:00Z");
    old["director"]["tasks"][0]["manager_reported_model"] = json!("claude-opus-5-5");
    save(dir.path(), &old);
    let mut newer = task_snapshot("new-boss", "succeeded", "2026-01-03T01:00:00Z");
    newer["summary"]["host"] = json!("codex");
    let template = newer["director"]["tasks"][0].clone();
    newer["director"]["tasks"] = json!(
        (0..155)
            .map(|i| {
                let mut task = template.clone();
                task["id"] = json!(format!("t-{i}"));
                task["time"] = json!(format!("2026-01-03T00:{:02}:{:02}Z", i / 60, i % 60));
                task["manager_host"] = json!("codex");
                task["manager_reported_model"] = if i == 0 {
                    json!("gpt-6.1-sol")
                } else {
                    Value::Null
                };
                task
            })
            .collect::<Vec<_>>()
    );
    save(dir.path(), &newer);
    let connection = crate::db::write(dir.path()).unwrap().unwrap();
    connection.execute(
        "INSERT INTO workspaces (id, owner, owner_host, previous_host, released) VALUES (?1, 'next-boss', 'codex', 'claude', '2026-01-02T00:00:00Z')",
        [MANAGER],
    ).unwrap();
    let reader = Reader::new(dir.path().to_path_buf());
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    assert_eq!(chat["messages"].as_array().unwrap().len(), 300);
    assert!(
        chat["messages"]
            .as_array()
            .unwrap()
            .iter()
            .all(|m| m["speaker"]["provider"] != "claude" && m["kind"] != "handoff")
    );
    let identities = chat["boss_messages"].as_array().unwrap();
    assert_eq!(identities.len(), 3);
    assert!(identities.iter().all(|m| m.get("text").is_none()));
    assert_eq!(identities[0]["speaker"]["model"], "claude-opus-5-5");
    assert_eq!(identities[1]["kind"], "handoff");
    assert_eq!(identities[2]["speaker"]["model"], "gpt-6.1-sol");
}

#[test]
fn stage_and_chats_sort_filter_and_enforce_limits() {
    let dir = tempfile::tempdir().unwrap();
    for i in 0..205 {
        let mut value = task_snapshot(
            &format!("c{i:03}"),
            "succeeded",
            &format!("2099-01-01T00:{:02}:{:02}Z", i / 60, i % 60),
        );
        value["summary"]["manager_session"] = json!(format!("s-{i:032x}"));
        save(dir.path(), &value);
    }
    // Active groups remain first even when old; the latest others fill the stage up to five.
    let running = task_snapshot("running", "running", "2020-01-01T00:00:00Z");
    save(dir.path(), &running);
    let mut review = task_snapshot("review", "review", "2020-01-02T00:00:00Z");
    review["summary"]["manager_session"] = json!("s-dddddddddddddddddddddddddddddddd");
    save(dir.path(), &review);
    let mut old = task_snapshot("old", "succeeded", "2000-01-01T00:00:00Z");
    old["summary"]["manager_session"] = json!("s-cccccccccccccccccccccccccccccccc");
    save(dir.path(), &old);
    let reader = Reader::new(dir.path().to_path_buf());
    let stage = state(&reader, "/app/stage");
    let managers = stage["managers"].as_array().unwrap();
    assert_eq!(managers.len(), 5);
    assert_eq!(managers[0]["group"], "s-dddddddddddddddddddddddddddddddd");
    assert_eq!(managers[1]["group"], MANAGER);
    assert_eq!(managers[2]["group"], format!("s-{:032x}", 204));
    // Someone whose result waits for review has finished; only the other one is at work.
    assert_eq!(stage["at_work"], 1);
    assert_eq!(reader.overview().at_work, 1);
    assert_eq!(reader.overview().count("review"), 1);
    let groups = state(&reader, "/app/chats");
    assert_eq!(groups["groups"].as_array().unwrap().len(), 200);
    assert_eq!(
        groups["groups"][0]["group"],
        "s-dddddddddddddddddddddddddddddddd"
    );
    // Remove recent groups: the old idle group still shows, so the stage is never empty.
    let connection = crate::db::write(dir.path()).unwrap().unwrap();
    for i in 0..205 {
        connection
            .execute(
                "DELETE FROM conversations WHERE id = ?1",
                [format!("c{i:03}")],
            )
            .unwrap();
    }
    assert_eq!(
        state(&reader, "/app/stage")["managers"]
            .as_array()
            .unwrap()
            .len(),
        3
    );
    assert_eq!(
        state(&reader, "/app/chats")["groups"]
            .as_array()
            .unwrap()
            .len(),
        3
    );

    old["summary"]["manager_session"] = json!(MANAGER);
    old["summary"]["archived"] = json!(true);
    save(dir.path(), &old);
    let mut many = task_snapshot("many", "running", "2099-01-01T00:00:00Z");
    many["director"]["tasks"] = json!((0..160).map(|i| json!({"id": i.to_string(), "provider": "pi", "model": "m",
            "status": if i == 159 { "running" } else { "succeeded" }, "time": format!("2099-01-01T00:{:02}:{:02}Z", i / 60, i % 60),
            "prompt": "go", "output": "done"})).collect::<Vec<_>>());
    save(dir.path(), &many);
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    let messages = chat["messages"].as_array().unwrap();
    assert_eq!(messages.len(), 300);
    assert_eq!(messages.last().unwrap()["kind"], "typing");
    assert!(!messages.iter().any(|m| m["id"] == "many:task:0:prompt"));
    assert_eq!(messages.iter().filter(|m| m["kind"] == "typing").count(), 2);
    let members = chat["members"].as_array().unwrap();
    assert_eq!(members[0]["key"], "pi/m");
    assert_eq!(members[1]["key"], "codex/m");

    // A management deep link must still expose an older conversation in the same group.
    let focused = state(&reader, &format!("/app/chats/{MANAGER}/focus/old"));
    let focused_messages = focused["messages"].as_array().unwrap();
    assert!(focused_messages.iter().any(|m| m["conversation"] == "old"));
    assert!(focused_messages.len() > 300);
    assert_eq!(
        reader
            .respond(&format!("/app/chats/{MANAGER}/focus/missing"))
            .status,
        404
    );
    assert_eq!(
        state(&reader, &format!("/app/chats/{MANAGER}"))["messages"],
        chat["messages"]
    );
}

#[test]
fn failed_task_keeps_native_output_beside_the_failure_notice() {
    let dir = tempfile::tempdir().unwrap();
    let mut task = task_snapshot("failed", "blocked", "2026-10-15T01:00:00Z");
    task["director"]["tasks"][0]["output"] = json!("已完成的部分结果");
    task["director"]["tasks"][0]["error"] = json!("permission_denied");
    task["director"]["tasks"][0]["manager_model"] = json!("gemini-3.5-pro");
    task["director"]["tasks"][0]["manager_host"] = json!("gemini");
    save(dir.path(), &task);
    let reader = Reader::new(dir.path().to_path_buf());
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    let messages = chat["messages"].as_array().unwrap();
    assert!(
        messages
            .iter()
            .any(|m| m["kind"] == "reply" && m["text"] == "已完成的部分结果")
    );
    assert_eq!(
        messages.iter().find(|m| m["kind"] == "prompt").unwrap()["speaker"]["model"],
        "gemini-3.5-pro"
    );
    let speaker = &messages.iter().find(|m| m["kind"] == "prompt").unwrap()["speaker"];
    assert_eq!(speaker["provider"], "gemini");
    assert_eq!(speaker["label"], "Gemini CLI");
    assert!(messages.iter().any(|m| m["kind"] == "notice"
        && m["status"] == "blocked"
        && m["detail"] == "permission_denied"));
}

#[test]
fn chat_routes_reject_writes_and_unknown_groups_without_creating_data() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path().join("missing");
    let reader = Reader::new(root.clone());
    assert_eq!(state(&reader, "/app/stage")["managers"], json!([]));
    assert_eq!(state(&reader, "/app/stage")["empty"], "no_data");
    assert_eq!(state(&reader, "/app/chats")["groups"], json!([]));
    for path in ["/app/stage", "/app/chats", "/app/chats/c-missing"] {
        for method in ["POST", "PUT", "DELETE", "HEAD"] {
            assert_eq!(reader.request(method, path, Some("1"), b"{}").status, 405);
        }
    }
    for path in [
        "/app/chats/c-missing",
        "/app/chats/../x",
        "/app/chats/",
        "/app/chats/a/b",
    ] {
        assert_eq!(reader.request("GET", path, None, b"").status, 404, "{path}");
    }
    // Settings: GET only reads; a save needs POST, the action header and a valid document.
    let settings = reader.request("GET", "/app/settings", None, b"");
    assert_eq!(settings.status, 200);
    let good = br#"{"version": 1, "max_running": 4}"#;
    assert_eq!(
        reader.request("POST", "/app/settings", None, good).status,
        403
    );
    assert_eq!(
        reader
            .request("PUT", "/app/settings", Some("1"), good)
            .status,
        405
    );
    let bad = br#"{"version": 1, "max_running": 99}"#;
    assert_eq!(
        reader
            .request("POST", "/app/settings", Some("1"), bad)
            .status,
        400
    );
    assert!(!root.exists());
    fs::create_dir(&root).unwrap();
    assert_eq!(state(&reader, "/app/stage")["empty"], "quiet");
}

fn finished_show(id: &str) -> Value {
    let mut show = snapshot(id, "finished");
    show["summary"]["manager_session"] = json!(MANAGER);
    show["summary"]["updated"] = json!("2099-01-01T12:00:00Z");
    show["director"] = json!({"mode": "show", "seats": [
            {"id": "a", "provider": "codex", "model": "m", "label": "甲"},
            {"id": "z", "provider": "codex", "model": "m", "label": "乙"}],
            "messages": [
                {"kind": "answer", "speaker": "z", "round": 1, "text": "较早回答", "time": "2099-01-01T10:00:00Z"},
                {"kind": "answer", "speaker": "a", "round": 1, "text": "最近回答", "time": "2099-01-01T11:00:00Z"},
                {"kind": "host", "speaker": "@host", "round": 1, "text": "主持人后来发言", "time": "2099-01-01T12:00:00Z"}],
            "round": {"number": 1, "status": "finished", "seats": [
                {"seat_id": "a", "status": "succeeded", "output": "最近回答"},
                {"seat_id": "z", "status": "succeeded", "output": "较早回答"}]}});
    show
}

#[test]
fn regression_member_activity_uses_seat_time_across_seats_and_conversations() {
    let dir = tempfile::tempdir().unwrap();
    let mut show = finished_show("show");
    save(dir.path(), &show);
    let reader = Reader::new(dir.path().to_path_buf());
    let path = format!("/app/chats/{MANAGER}");
    let chat = state(&reader, &path);
    assert_eq!(chat["members"][0]["line"], "最近回答");
    assert_eq!(chat["members"][0]["updated"], "2099-01-01T11:00:00Z");
    show["director"]["messages"][0]["kind"] = json!("absent");
    show["director"]["messages"][0]["text"] = json!("（本轮未作答：受阻）");
    show["director"]["round"]["seats"][1]["status"] = json!("blocked");
    save(dir.path(), &show);
    save(
        dir.path(),
        &task_snapshot("task", "succeeded", "2099-01-01T11:30:00Z"),
    );
    assert_eq!(state(&reader, &path)["members"][0]["conversation"], "task");
    show["summary"]["updated"] = json!("2099-01-01T13:00:00Z");
    show["director"]["messages"].as_array_mut().unwrap().push(json!({"kind": "host", "speaker": "@host", "text": "再说一句", "time": "2099-01-01T13:00:00Z"}));
    save(dir.path(), &show);
    assert_eq!(state(&reader, &path)["members"][0]["conversation"], "task");
    // A live running seat has current activity even when its conversation's last entry is old.
    save(
        dir.path(),
        &task_snapshot("task", "succeeded", "2000-01-01T00:30:00Z"),
    );
    show["summary"]["updated"] = json!("2000-01-01T00:00:00Z");
    show["summary"]["status"] = json!("running");
    show["director"]["messages"] = json!([
        {"kind": "host", "speaker": "@host", "round": 1, "text": "旧消息", "time": "2000-01-01T00:00:00Z"}
    ]);
    show["director"]["round"]["number"] = json!(2);
    show["director"]["round"]["seats"][0]["status"] = json!("running");
    save(dir.path(), &show);
    let live = dir.path().join("live/1-now.json");
    write(
        &live,
        &json!({"version": 2, "conversations": {"show": {"seats": {}}}}),
    );
    let live_secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs();
    fs::File::options()
        .write(true)
        .open(&live)
        .unwrap()
        .set_modified(UNIX_EPOCH + Duration::from_secs(live_secs))
        .unwrap();
    let chat = state(&reader, &path);
    assert_eq!(chat["members"][0]["conversation"], "show");
    let typing = chat["messages"].as_array().unwrap().last().unwrap();
    assert_eq!(typing["kind"], "typing");
    assert_eq!(
        typing["time"],
        crate::time_format::iso((live_secs as i64) * 1_000_000)
    );
}

#[test]
fn regression_finished_show_status_includes_failed_seats_but_not_cancelled() {
    let dir = tempfile::tempdir().unwrap();
    let mut show = finished_show("show");
    let reader = Reader::new(dir.path().to_path_buf());
    for (status, expected) in [
        ("failed", "failed"),
        ("blocked", "failed"),
        ("interrupted", "failed"),
        ("cancelled", "idle"),
    ] {
        show["director"]["round"]["seats"][0]["status"] = json!(status);
        save(dir.path(), &show);
        assert_eq!(
            state(&reader, &format!("/app/chats/{MANAGER}"))["status"],
            expected,
            "{status}"
        );
        assert_eq!(
            state(&reader, "/app/chats")["groups"][0]["status"],
            expected,
            "{status}"
        );
        assert_eq!(
            state(&reader, "/app/stage")["managers"][0]["status"],
            expected,
            "{status}"
        );
    }
    let mut task = task_snapshot("task", "cancelled", "2099-01-01T12:00:01Z");
    save(dir.path(), &task);
    assert_eq!(state(&reader, "/app/chats")["groups"][0]["status"], "idle");
    task["director"]["tasks"][0]["status"] = json!("review");
    save(dir.path(), &task);
    assert_eq!(
        state(&reader, "/app/chats")["groups"][0]["status"],
        "review"
    );
    show["director"]["round"]["seats"][0]["status"] = json!("running");
    save(dir.path(), &show);
    assert_eq!(
        state(&reader, "/app/chats")["groups"][0]["status"],
        "running"
    );
}

#[test]
fn regression_markdown_summary_preserves_paths_flags_and_literal_characters() {
    let dir = tempfile::tempdir().unwrap();
    let reader = Reader::new(dir.path().to_path_buf());
    let mut task = task_snapshot("task", "succeeded", "2099-01-01T00:00:00Z");
    task["director"]["tasks"][0]["output"] = json!(
        "# > - **结果** __OK__ **`a_b.rs **raw**`** --my_flag foo*bar ~tmp [arg] *literal* **未闭合"
    );
    save(dir.path(), &task);
    assert_eq!(
        state(&reader, &format!("/app/chats/{MANAGER}"))["members"][0]["line"],
        "结果 OK a_b.rs **raw** --my_flag foo*bar ~tmp [arg] *literal* **未闭合"
    );
    let literal = "--dry_run ~/a_b [x](y) a*b _x_ ~x~ name__part__x";
    task["director"]["tasks"][0]["output"] = json!(literal);
    save(dir.path(), &task);
    assert_eq!(
        state(&reader, &format!("/app/chats/{MANAGER}"))["members"][0]["line"],
        literal
    );
}

#[test]
fn regression_missing_or_invalid_times_fall_back_without_reordering_messages() {
    let dir = tempfile::tempdir().unwrap();
    let mut show = finished_show("show");
    for (index, entry) in show["director"]["messages"]
        .as_array_mut()
        .unwrap()
        .iter_mut()
        .enumerate()
    {
        entry["time"] =
            [Value::Null, json!("invalid"), json!("2099-01-01T12:00:00Z")][index].clone();
    }
    save(dir.path(), &show);
    let mut task = task_snapshot("task", "succeeded", "2099-01-01T12:00:00Z");
    task["director"]["tasks"][0]["time"] = Value::Null;
    let mut second = task["director"]["tasks"][0].clone();
    second["id"] = json!("second");
    second["time"] = json!("2099/01/01T12:00:00Z");
    task["director"]["tasks"]
        .as_array_mut()
        .unwrap()
        .push(second);
    save(dir.path(), &task);
    let reader = Reader::new(dir.path().to_path_buf());
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    let messages = chat["messages"].as_array().unwrap();
    assert!(messages.iter().all(|m| m["time"] == "2099-01-01T12:00:00Z"));
    assert_eq!(
        messages
            .iter()
            .map(|m| m["id"].as_str().unwrap())
            .collect::<Vec<_>>(),
        vec![
            "show:round:1:z:result",
            "show:round:1:a:result",
            "show:entry:2",
            "task:task:t-task:prompt",
            "task:task:t-task:result",
            "task:task:second:prompt",
            "task:task:second:result"
        ]
    );
}

#[test]
fn revision_one_counts_members_and_assigns_consistent_collision_free_colors() {
    let dir = tempfile::tempdir().unwrap();
    let mut work = task_snapshot("work", "running", "2099-01-01T00:00:00Z");
    work["summary"]["manager_session"] = json!(format!("s-{:032x}", 0));
    let mut pi = work["director"]["tasks"][0].clone();
    pi["id"] = json!("pi");
    pi["provider"] = json!("pi");
    let mut review = pi.clone();
    review["id"] = json!("review");
    review["provider"] = json!("claude");
    review["status"] = json!("review");
    work["director"]["tasks"]
        .as_array_mut()
        .unwrap()
        .extend([pi, review]);
    save(dir.path(), &work);
    let mut duplicate = task_snapshot("duplicate", "running", "2098-01-01T00:00:00Z");
    duplicate["summary"]["manager_session"] = work["summary"]["manager_session"].clone();
    save(dir.path(), &duplicate);
    // The IDs ending 0 and 8 collide in FNV-1a modulo 8.
    let mut other = task_snapshot("other", "succeeded", "2099-01-01T00:00:01Z");
    other["summary"]["manager_session"] = json!(format!("s-{:032x}", 8));
    save(dir.path(), &other);
    let reader = Reader::new(dir.path().to_path_buf());
    let stage = state(&reader, "/app/stage");
    assert_eq!(stage["at_work"], 3);
    assert_eq!(reader.overview().count("review"), 1);
    assert_eq!(stage["empty"], Value::Null);
    let managers = stage["managers"].as_array().unwrap();
    assert_eq!(managers.len(), 2);
    assert_ne!(managers[0]["color"], managers[1]["color"]);
    let groups = state(&reader, "/app/chats");
    for manager in managers {
        let id = manager["group"].as_str().unwrap();
        assert_eq!(
            groups["groups"]
                .as_array()
                .unwrap()
                .iter()
                .find(|g| g["group"] == id)
                .unwrap()["color"],
            manager["color"]
        );
        assert_eq!(
            state(&reader, &format!("/app/chats/{id}"))["color"],
            manager["color"]
        );
    }
    // Every office at work is listed and counted, however many; the latest others follow them.
    for i in 1..=7 {
        let mut extra = task_snapshot(&format!("extra{i}"), "running", "2099-01-01T00:00:02Z");
        extra["summary"]["manager_session"] = json!(format!("s-{:032x}", i));
        save(dir.path(), &extra);
    }
    let stage = state(&reader, "/app/stage");
    let managers = stage["managers"].as_array().unwrap();
    assert_eq!(managers.len(), 9);
    assert!(managers[..8].iter().all(|m| m["status"] == "running"));
    assert_eq!(managers[8]["group"], format!("s-{:032x}", 8));
    assert_eq!(stage["at_work"], 10);
    assert_eq!(reader.overview().at_work, 10);
    // The first five never share a colour; a panel of more offices than colours still answers.
    let colors: std::collections::HashSet<_> = managers[..5]
        .iter()
        .map(|m| m["color"].as_u64().unwrap())
        .collect();
    assert_eq!(colors.len(), 5);
}

#[test]
fn the_panel_lists_the_latest_two_offices_beside_any_number_at_work() {
    let dir = tempfile::tempdir().unwrap();
    for i in 0..12 {
        let status = if i < 6 { "running" } else { "succeeded" };
        let mut task = task_snapshot(
            &format!("c{i}"),
            status,
            &format!("2099-01-01T00:00:{i:02}Z"),
        );
        task["summary"]["manager_session"] = json!(format!("s-{i:032x}"));
        save(dir.path(), &task);
    }
    let reader = Reader::new(dir.path().to_path_buf());
    let stage = state(&reader, "/app/stage");
    let groups: Vec<_> = stage["managers"]
        .as_array()
        .unwrap()
        .iter()
        .map(|m| m["group"].as_str().unwrap().to_owned())
        .collect();
    let expected: Vec<_> = [5, 4, 3, 2, 1, 0, 11, 10]
        .iter()
        .map(|i| format!("s-{i:032x}"))
        .collect();
    assert_eq!(groups, expected);
}

#[test]
fn the_icon_and_the_panel_count_the_same_people() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    // Everyone at a meeting that is on, though only one of the two is still answering.
    save(
        root,
        &office_show("on", "2099-01-01T00:00:00Z", "2099-01-01T00:00:00Z"),
    );
    // Nobody at one that is over.
    let mut over = office_show("over", "2099-01-01T00:00:00Z", "2099-01-01T00:00:00Z");
    over["summary"]["status"] = json!("finished");
    over["director"]["round"]["seats"][0]["status"] = json!("succeeded");
    save(root, &over);
    // Someone waiting for an answer is at work like anyone else.
    let mut asking = task_snapshot("asking", "running", "2099-01-01T00:00:00Z");
    asking["director"]["tasks"][0]["prompts"] = json!([{"prompt_id": "q", "status": "pending"}]);
    save(root, &asking);
    // A task without an office has no place in the panel, so the icon leaves it out as well.
    let mut loose = task_snapshot("loose", "running", "2099-01-01T00:00:00Z");
    loose["summary"]["manager_session"] = Value::Null;
    save(root, &loose);
    let reader = Reader::new(root.to_path_buf());
    let overview = reader.overview();
    assert_eq!(overview.at_work, 3);
    assert_eq!(state(&reader, "/app/stage")["at_work"], 3);
    // Staying awake and updates still go by the calls that run, wherever they are.
    assert_eq!(overview.count("running"), 3);
}

#[test]
fn a_panel_desk_says_what_its_latest_task_is_and_how_it_ended() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let mut first = task_snapshot("first", "succeeded", "2099-01-01T00:00:00Z");
    first["summary"]["title"] = json!("修登录超时");
    first["director"]["tasks"][0]["thread"] = json!("native");
    save(root, &first);
    let desk = |reader: &Reader| state(reader, "/app/stage")["managers"][0]["desks"][0].clone();
    let reader = Reader::new(root.to_path_buf());
    assert_eq!(
        desk(&reader)["task"],
        json!({"title": "修登录超时", "result": "succeeded"})
    );
    // The same person's next task replaces it, and has no result while it goes on.
    let mut next = task_snapshot("next", "running", "2099-01-01T01:00:00Z");
    next["summary"]["title"] = json!(format!(" {} ", "长".repeat(90)));
    next["director"]["tasks"][0]["thread"] = json!("native");
    save(root, &next);
    let working = desk(&reader);
    assert_eq!(
        working["task"],
        json!({"title": format!("{}…", "长".repeat(80)), "result": null})
    );
    assert_eq!(working["last_prompted"], "2099-01-01T01:00:00.000000Z");
    // A cancelled task is told apart from a finished one, and an untitled one goes by its prompt.
    let mut last = task_snapshot("last", "cancelled", "2099-01-01T02:00:00Z");
    last["summary"]["title"] = json!("");
    last["director"]["tasks"][0]["thread"] = json!("native");
    last["director"]["tasks"][0]["prompt"] = json!("补上回归测试\n再跑一遍");
    save(root, &last);
    next["director"]["tasks"][0]["status"] = json!("succeeded");
    next["summary"]["status"] = json!("succeeded");
    save(root, &next);
    assert_eq!(
        desk(&reader)["task"],
        json!({"title": "补上回归测试", "result": "cancelled"})
    );
    // The office's own payload does not carry it.
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    assert!(chat["desks"][0].get("task").is_none());
}

#[test]
fn revision_one_old_failure_clears_after_a_newer_terminal_member() {
    let dir = tempfile::tempdir().unwrap();
    let reader = Reader::new(dir.path().to_path_buf());
    let failed = task_snapshot("failed", "failed", "2099-01-01T00:00:00Z");
    save(dir.path(), &failed);
    let mut latest = task_snapshot("latest", "succeeded", "2099-01-01T00:00:01Z");
    latest["director"]["tasks"][0]["provider"] = json!("pi");
    save(dir.path(), &latest);
    assert_eq!(state(&reader, "/app/chats")["groups"][0]["status"], "idle");
    assert_eq!(
        state(&reader, "/app/stage")["managers"][0]["status"],
        "idle"
    );
    latest["summary"]["status"] = json!("blocked");
    latest["director"]["tasks"][0]["status"] = json!("blocked");
    latest["director"]["tasks"][0]["error"] = json!("needs permission");
    save(dir.path(), &latest);
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    assert_eq!(chat["status"], "failed");
    let notice = chat["messages"].as_array().unwrap().last().unwrap();
    assert_eq!(notice["text"], "受阻");
    assert_eq!(notice["detail"], "needs permission");
    assert_eq!(notice["speaker"]["provider"], "pi");
    latest["summary"]["status"] = json!("cancelled");
    latest["director"]["tasks"][0]["status"] = json!("cancelled");
    save(dir.path(), &latest);
    assert_eq!(state(&reader, "/app/chats")["groups"][0]["status"], "idle");
}

fn office_show(id: &str, updated: &str, created: &str) -> Value {
    json!({
            "version": 1,
            "summary": {"id": id, "title": format!("房间 {id}"), "mode": "show", "status": "running",
                "updated": updated, "host": "claude", "manager_session": MANAGER},
            "director": {"mode": "show", "created": created, "seats": [
                {"id": "a", "provider": "claude", "model": "m", "role": "reviewer"},
                {"id": "b", "provider": "codex", "model": "m", "role": Value::Null}],
            "messages": [
                {"kind": "task", "speaker": "@host", "round": 1, "text": "task", "time": created,
                    "recipients": [{"seat": "a", "provider": "claude", "model": "m"}]},
                {"kind": "answer", "speaker": "a", "round": 1, "text": "answer", "time": updated}],
            "round": {"number": 1, "seats": [{"seat_id": "a", "status": "running"}]}}})
}

#[test]
fn a_private_answer_counts_until_the_next_round() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let mut show = office_show("show", "2026-10-15T03:00:00Z", "2026-10-15T00:00:00Z");
    show["summary"]["status"] = json!("finished");
    show["director"]["messages"] = json!([
            {"kind": "task", "speaker": "@host", "round": 1, "text": "一", "time": "2026-10-15T01:00:00Z",
                "recipients": [{"seat": "a", "provider": "claude", "model": "m"}]},
            {"kind": "task", "speaker": "@host", "round": 2, "text": "二", "time": "2026-10-15T02:00:00Z",
                "recipients": [{"seat": "b", "provider": "codex", "model": "m"}]}]);
    show["director"]["private_messages"] = json!([
            {"round": 1, "seat_id": "a", "text": "不公开", "time": "2026-10-15T01:00:00Z"}]);
    show["director"]["round"] = json!({"number": 2, "seats": [
            {"seat_id": "b", "status": "succeeded", "output": "好"}]});
    save(root, &show);
    let reader = Reader::new(root.to_path_buf());
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    let desks = chat["desks"].as_array().unwrap();
    let desk = desks.iter().find(|d| d["key"] == "seat:show:a").unwrap();
    // Only round 1's start is recorded, but the answer was done by the time round 2 began.
    assert_eq!(desk["last_active"], "2026-10-15T02:00:00.000000Z");
}

#[test]
fn desks_stay_persistent_ordered_and_split_by_identity() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let mut reviewer = task_snapshot("r1", "succeeded", "2026-10-15T01:00:00Z");
    reviewer["director"]["tasks"][0]["role"] = json!("reviewer");
    reviewer["director"]["tasks"][0]["thread"] = json!("native-1");
    reviewer["director"]["tasks"][0]["access"] = json!("read");
    save(root, &reviewer);
    let mut author = task_snapshot("a1", "running", "2026-10-15T02:00:00Z");
    author["director"]["tasks"][0]["role"] = json!("author");
    save(root, &author);
    let mut other_model = task_snapshot("r2", "succeeded", "2026-10-15T03:00:00Z");
    other_model["director"]["tasks"][0]["role"] = json!("reviewer");
    other_model["director"]["tasks"][0]["model"] = json!("m2");
    other_model["director"]["tasks"][0]["thread"] = json!("native-2");
    save(root, &other_model);
    let mut newer = task_snapshot("r3", "succeeded", "2026-10-15T04:00:00Z");
    newer["director"]["tasks"][0]["role"] = json!("reviewer");
    newer["director"]["tasks"][0]["thread"] = json!("native-1");
    newer["director"]["tasks"][0]["access"] = json!("write"); // the latest declaration shows
    save(root, &newer);
    let mut claude = task_snapshot("c1", "succeeded", "2026-10-15T05:00:00Z");
    claude["director"]["tasks"][0]["provider"] = json!("claude");
    save(root, &claude);
    // Another session with the same model, CLI and role is another desk.
    let mut twin = task_snapshot("r4", "succeeded", "2026-10-15T06:00:00Z");
    twin["director"]["tasks"][0]["role"] = json!("reviewer");
    twin["director"]["tasks"][0]["thread"] = json!("native-3");
    save(root, &twin);
    // Resuming a thread under a new role relabels its desk.
    let mut relabel = task_snapshot("r5", "succeeded", "2026-10-15T07:00:00Z");
    relabel["director"]["tasks"][0]["role"] = json!("reviewer-b");
    relabel["director"]["tasks"][0]["model"] = json!("m2");
    relabel["director"]["tasks"][0]["thread"] = json!("native-2");
    save(root, &relabel);
    let reader = Reader::new(root.to_path_buf());
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    let desks = chat["desks"].as_array().unwrap();
    assert_eq!(desks.len(), 5);
    let keys: Vec<_> = desks
        .iter()
        .map(|desk| desk["key"].as_str().unwrap().to_owned())
        .collect();
    assert_eq!(
        keys,
        vec![
            "thread:native-3",
            "task:c1:t-c1",
            "thread:native-2",
            "task:a1:t-a1",
            "thread:native-1"
        ]
    );
    // Newest first; the checks below go from the oldest.
    let desks: Vec<_> = desks.iter().rev().collect();
    assert_eq!(desks[0]["kind"], "task");
    assert_eq!(desks[0]["role"], "reviewer");
    assert_eq!(desks[2]["role"], "reviewer-b");
    assert_eq!(desks[2]["private"]["tasks"], 2);
    assert_eq!(desks[0]["access"], "write");
    assert_eq!(desks[1]["access"], Value::Null);
    assert_eq!(desks[0]["model"], "m");
    assert_eq!(desks[0]["first_seen"], "2026-10-15T01:00:00.000000Z");
    assert_eq!(desks[0]["last_active"], "2026-10-15T04:00:00.000000Z");
    // The same native session stays one desk across its calls.
    assert_eq!(desks[0]["private"]["tasks"], 2);
    assert_eq!(desks[0]["private"]["running"], 0);
    assert_eq!(desks[0]["status"], "idle");
    assert_eq!(desks[1]["status"], "running");
    assert_eq!(desks[1]["private"]["running"], 1); // no session yet: its own desk
    // A thread desk names the task keys its calls had before the session was known.
    assert_eq!(desks[0]["aliases"], json!(["task:r1:t-r1", "task:r3:t-r3"]));
    assert_eq!(desks[1]["aliases"], json!([]));
    // Dispatched without a role: its title says what it is for.
    assert_eq!(desks[3]["role"], "任务 c1");
}

/// Rust passes identities through, so a test only needs what tells them apart.
fn named(key: &str, handle: &str) -> Value {
    json!({"key": key, "handle": handle})
}

#[test]
fn a_private_desk_goes_by_its_latest_call_while_each_message_keeps_its_own_name() {
    let dir = tempfile::tempdir().unwrap();
    for (id, hour, handle) in [
        ("a", "01", "@old·Codex·one #2"),
        ("b", "02", "@new·Codex·two #2"),
    ] {
        let mut task = task_snapshot(id, "succeeded", &format!("2099-01-01T{hour}:00:00Z"));
        task["director"]["tasks"][0]["thread"] = json!("same");
        task["director"]["tasks"][0]["identity"] = named("thread:same", handle);
        save(dir.path(), &task);
    }
    let reader = Reader::new(dir.path().to_path_buf());
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    assert_eq!(chat["desks"][0]["identity"]["handle"], "@new·Codex·two #2");
    let messages = chat["messages"].as_array().unwrap();
    let first = |kind: &str| messages.iter().find(|m| m["kind"] == kind).unwrap();
    assert_eq!(first("reply")["speaker"]["handle"], "@old·Codex·one #2");
    assert_eq!(
        first("reply")["speaker"]["identity"]["handle"],
        "@old·Codex·one #2"
    );
    assert_eq!(first("prompt")["to"][0]["handle"], "@old·Codex·one #2");
    assert_eq!(
        first("prompt")["recipients"][0]["identity"]["handle"],
        "@old·Codex·one #2"
    );
}

#[test]
fn every_call_names_the_account_it_ran_on_as_that_account_is_called_now() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let calls = [
        (
            "a",
            "claude",
            json!({"account": "a4", "account_label": "旧名 · 干净"}),
        ),
        (
            "b",
            "claude",
            json!({"account": null, "account_label": null}),
        ),
        (
            "c",
            "claude",
            json!({"account": "gone", "account_label": "Hotmail"}),
        ),
        ("d", "claude", json!({"account": "lost"})),
        ("e", "pi", json!({"account": null, "account_label": null})),
        ("f", "claude", json!({})), // saved before tasks kept their account
    ];
    for (id, provider, account) in &calls {
        let mut task = task_snapshot(id, "succeeded", "2099-01-01T01:00:00Z");
        let saved = task["director"]["tasks"][0].as_object_mut().unwrap();
        saved.insert("provider".into(), json!(provider));
        saved.extend(account.as_object().unwrap().clone());
        save(root, &task);
    }
    let registered = |label: &str, defaults: Value| {
        let mut file = json!({"version": 1, "accounts": [
            {"id": "work", "provider": "claude", "label": "工作", "dir": "/tmp/work", "managed": true},
            {"id": "a4", "provider": "claude", "label": label, "dir": "/tmp/a4", "managed": true, "kind": "clean", "shares": "work"},
        ]});
        if defaults.is_object() {
            file["default_labels"] = defaults;
        }
        crate::accounts::validate(&file).unwrap();
        write(&root.join("accounts.json"), &file);
    };
    let reader = Reader::new(root.to_path_buf());
    let named = || {
        let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
        calls
            .iter()
            .map(|(id, ..)| {
                let said = |kind: &str| {
                    let messages = chat["messages"].as_array().unwrap();
                    let mut found = messages.iter().filter(|m| m["conversation"] == *id);
                    found.find(|m| m["kind"] == kind).unwrap().clone()
                };
                let account = said("reply")["speaker"]["account"].clone();
                // The bubble, the addressee, and the desk on the floor all say the same.
                assert_eq!(said("prompt")["to"][0]["account"], account);
                assert_eq!(said("prompt")["recipients"][0]["account"], account);
                let desks = chat["desks"].as_array().unwrap();
                let desk = desks
                    .iter()
                    .find(|d| d["key"] == format!("task:{id}:t-{id}"));
                assert_eq!(desk.unwrap()["account"], account);
                account
            })
            .collect::<Vec<_>>()
    };
    // With one account there is nothing to tell apart; what was saved still names its own.
    assert_eq!(
        named(),
        [
            json!({"name": "旧名 · 干净"}),
            Value::Null,
            json!({"name": "Hotmail"}),
            json!({"name": "lost"}),
            Value::Null,
            Value::Null
        ]
    );
    registered("Gmail", Value::Null);
    let names = crate::accounts::Names::read(root);
    assert_eq!(
        names.of("codex", &json!("a4"), &json!("旧账号")),
        json!({"name": "旧账号"})
    );
    assert_eq!(
        names.of("codex", &json!("gone"), &json!(" ")),
        json!({"name": "gone"})
    );
    assert_eq!(names.of("codex", &json!(""), &Value::Null), Value::Null);
    let several = named();
    assert_eq!(several[0], json!({"name": "Gmail", "clean": true}));
    assert_eq!(several[1], json!({"name": null, "default": true}));
    assert_eq!(several[2], json!({"name": "Hotmail"}));
    assert_eq!(several[4..], [Value::Null, Value::Null]);
    // Renamed in the settings: the next poll says so, though no task has changed.
    registered("Gmail 2", json!({"claude": "个人"}));
    let renamed = named();
    assert_eq!(renamed[0], json!({"name": "Gmail 2", "clean": true}));
    assert_eq!(renamed[1], json!({"name": "个人", "default": true}));
    registered("Gmail 2", json!({"claude": " 个人 "}));
    assert_eq!(named()[1], renamed[1]);
}

#[test]
fn a_seat_shows_its_current_name_and_each_entry_the_name_it_recorded() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let mut show = office_show("show", "2099-01-01T00:00:00Z", "2099-01-01T00:00:00Z");
    show["director"]["seats"][0]["identity"] = named("seat:show:a", "@now #1");
    show["director"]["messages"][0]["recipients"][0]["identity"] =
        named("seat:show:a", "@asked #1");
    show["director"]["messages"][1]["identity"] = named("seat:show:a", "@then #1");
    show["director"]["messages"].as_array_mut().unwrap().push(
        json!({"kind": "answer", "speaker": "a", "round": 1, "text": "unsigned",
            "time": "2099-01-01T00:00:01Z"}),
    );
    show["director"]["private_messages"] = json!([{"seat_id": "a", "round": 1, "text": "aside",
        "time": "2099-01-01T00:00:02Z", "identity": named("seat:show:a", "@aside #1")}]);
    show["director"]["instructions"] = json!([{"seat_id": "a", "round": 1,
        "text": "historical brief", "time": "2099-01-01T00:00:00Z",
        "identity": named("seat:show:a", "@brief #1")}]);
    show["director"]["round"]["seats"] = json!([{
        "seat_id": "a", "status": "running", "identity": named("seat:show:a", "@pending #1")
    }]);
    show["director"]["rounds"] = json!([show["director"]["round"].clone()]);
    save(root, &show);
    // A running seat's tail may rename it before anything is saved.
    write(
        &root.join("live/1-tails.json"),
        &json!({"version": 2, "conversations": {"show": {"tasks": {}, "seats": {"a": {
            "output": "streamed", "reported_model": "native",
            "identity": named("seat:show:a", "@live #1")}}}}}),
    );
    let reader = Reader::new(root.to_path_buf());
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    let desk = chat["desks"]
        .as_array()
        .unwrap()
        .iter()
        .find(|d| d["key"] == "seat:show:a")
        .unwrap();
    assert_eq!(desk["identity"]["handle"], "@live #1");
    assert_eq!(
        chat["rooms"][0]["seats"][0]["identity"]["handle"],
        "@live #1"
    );
    let said = |body: &str| {
        chat["messages"]
            .as_array()
            .unwrap()
            .iter()
            .find(|m| m["text"] == body)
            .unwrap()["speaker"]
            .clone()
    };
    let prompt = chat["messages"]
        .as_array()
        .unwrap()
        .iter()
        .find(|m| m["kind"] == "prompt")
        .unwrap();
    assert_eq!(prompt["recipients"][0]["identity"]["handle"], "@asked #1");
    assert_eq!(said("answer")["identity"]["handle"], "@then #1");
    assert_eq!(said("aside")["identity"]["handle"], "@aside #1");
    assert_eq!(said("streamed")["identity"]["handle"], "@live #1");
    assert_eq!(prompt["to"][0]["identity"]["handle"], "@live #1");
    let brief = chat["messages"]
        .as_array()
        .unwrap()
        .iter()
        .find(|m| m["text"] == "historical brief")
        .unwrap();
    assert_eq!(brief["to"][0]["identity"]["handle"], "@brief #1");
    // History never borrows the seat's current name.
    assert_eq!(said("unsigned")["identity"], Value::Null);
}

#[test]
fn desks_report_meeting_and_rooms_in_creation_order() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let older = office_show("older", "2026-10-15T09:00:00Z", "2026-10-15T00:00:00Z");
    save(root, &older);
    let mut newer = office_show("newer", "2026-10-15T10:00:00Z", "2026-10-15T01:00:00Z");
    newer["summary"]["status"] = json!("review");
    newer["director"]["round"]["seats"][0]["review"] = json!("pending");
    newer["director"]["round"]["seats"][0]["status"] = json!("succeeded");
    save(root, &newer);
    let reader = Reader::new(root.to_path_buf());
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    let rooms = chat["rooms"].as_array().unwrap();
    assert_eq!(rooms.len(), 2);
    assert_eq!(rooms[0]["id"], "older");
    assert_eq!(rooms[0]["title"], "房间 older");
    assert_eq!(rooms[0]["status"], "running");
    assert_eq!(rooms[0]["pending_review"], 0);
    assert_eq!(rooms[0]["board"], 2);
    assert_eq!(
        rooms[0]["seats"],
        json!([
            {"seat": "a", "desk": "seat:older:a", "identity": Value::Null},
            {"seat": "b", "desk": "seat:older:b", "identity": Value::Null}
        ])
    );
    assert_eq!(rooms[1]["id"], "newer");
    assert_eq!(rooms[1]["status"], "review");
    assert_eq!(rooms[1]["pending_review"], 1);
    let desks = chat["desks"].as_array().unwrap();
    let reviewer = desks
        .iter()
        .find(|desk| desk["key"] == "seat:newer:a")
        .unwrap();
    assert_eq!(reviewer["kind"], "seat");
    assert_eq!(reviewer["room"], "newer");
    assert_eq!(
        reviewer["meeting"],
        json!({"room": "newer", "seat": "a", "status": "review"})
    );
    let pending = desks
        .iter()
        .find(|desk| desk["key"] == "seat:newer:b")
        .unwrap();
    assert_eq!(pending["status"], "pending");
    assert_eq!(
        pending["meeting"],
        json!({"room": Value::Null, "seat": Value::Null, "status": Value::Null})
    );
}

#[test]
fn messages_carry_message_id_visibility_thread_desk_and_forward() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let mut task = task_snapshot("task", "succeeded", "2026-10-15T00:00:00Z");
    task["director"]["tasks"][0]["role"] = json!("reviewer");
    task["director"]["tasks"][0]["thread"] = json!("native-1");
    task["director"]["tasks"][0]["message_id"] = json!("task:t:t-task");
    task["director"]["tasks"][0]["forward"] = json!(["show:e:0", "gone:t:x"]);
    save(root, &task);
    let mut show = office_show("show", "2026-10-15T02:00:00Z", "2026-10-15T00:00:00Z");
    show["summary"]["status"] = json!("finished");
    show["director"]["messages"] = json!([
            {"kind": "task", "speaker": "@host", "round": 1, "text": "题目", "time": "2026-10-15T01:00:00Z",
                "recipients": [{"seat": "a", "provider": "claude", "model": "m"}], "message_id": "show:e:0"},
            {"kind": "forward", "speaker": "@forward", "round": 1, "text": "转发内容", "time": "2026-10-15T01:01:00Z",
                "message_id": "show:e:1", "manager_host": "codex", "forward_id": "task:t:t-task", "forward_source": "房间 · 工位 · 时间"},
            {"kind": "absent", "speaker": "b", "round": 1, "text": "（本轮未作答：失败）", "time": "2026-10-15T01:02:00Z",
                "message_id": "show:e:2"}]);
    show["director"]["private_messages"] = json!([
        {"round": 1, "seat_id": "a", "text": "丢弃回答", "time": "2026-10-15T01:03:00Z"}
    ]);
    show["director"]["round"] = json!({"number": 1, "seats": [
            {"seat_id": "a", "status": "running", "output": "正在写"}]});
    save(root, &show);
    let reader = Reader::new(root.to_path_buf());
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    let messages = chat["messages"].as_array().unwrap();
    let by_id = |id: &str| messages.iter().find(|m| m["id"] == id).unwrap();
    let prompt = by_id("task:task:t-task:prompt");
    assert_eq!(prompt["visibility"], "private");
    assert_eq!(prompt["message_id"], "task:t:t-task");
    assert_eq!(
        prompt["thread"],
        json!({"kind": "desk", "key": "thread:native-1"})
    );
    assert_eq!(prompt["desk"], "thread:native-1");
    assert_eq!(prompt["forward"], Value::Null);
    // A private task's forwards keep their order; a quoted message in view names its speaker.
    assert_eq!(
        prompt["forwards"],
        json!([
            {"message_id": "show:e:0", "source": "@boss · 2026-10-15T01:00:00Z"},
            {"message_id": "gone:t:x", "source": ""}
        ])
    );
    assert!(by_id("show:entry:0").get("forwards").is_none());
    let entry = by_id("show:entry:0");
    assert_eq!(entry["visibility"], "public");
    assert_eq!(entry["message_id"], "show:e:0");
    assert_eq!(entry["thread"], json!({"kind": "room", "id": "show"}));
    assert_eq!(entry["desk"], "seat:show:a");
    let forward = by_id("show:entry:1");
    assert_eq!(forward["kind"], "forward");
    assert_eq!(forward["visibility"], "public");
    assert_eq!(forward["message_id"], "show:e:1");
    assert_eq!(forward["desk"], Value::Null);
    assert_eq!(
        forward["forward"],
        json!({"message_id": "task:t:t-task", "source": "房间 · 工位 · 时间"})
    );
    assert_eq!(forward["speaker"]["label"], "主管转发");
    let absent = by_id("show:entry:2");
    assert_eq!(absent["visibility"], "public");
    assert_eq!(absent["message_id"], "show:e:2");
    assert_eq!(absent["desk"], "seat:show:b");
    let private = by_id("show:round:1:a:private");
    assert_eq!(private["visibility"], "private");
    assert_eq!(private["kept_private"], true);
    assert_eq!(private["message_id"], Value::Null);
    let typing = messages.iter().find(|m| m["kind"] == "typing").unwrap();
    assert_eq!(typing["desk"], "seat:show:a");
    assert_eq!(typing["thread"], json!({"kind": "room", "id": "show"}));
    assert_eq!(typing["message_id"], Value::Null);
}

#[test]
fn old_snapshots_still_project_desks_rooms_and_messages() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    save(
        root,
        &task_snapshot("old", "succeeded", "2026-10-15T00:00:00Z"),
    );
    let mut show = snapshot("old-show", "finished");
    show["summary"]["manager_session"] = json!(MANAGER);
    show["summary"]["updated"] = json!("2026-10-15T01:00:00Z");
    show["director"] = json!({"mode": "show",
            "seats": [{"id": "a", "provider": "claude", "model": "m"}],
            "messages": [{"kind": "strange", "speaker": "a", "round": 1, "text": "未知种类",
                "time": "2026-10-15T01:00:00Z"}],
            "round": {"number": 1, "seats": []}});
    save(root, &show);
    let reader = Reader::new(root.to_path_buf());
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    let desks = chat["desks"].as_array().unwrap();
    assert!(desks.iter().any(|desk| desk["key"] == "task:old:t-old"));
    assert!(
        desks
            .iter()
            .any(|desk| desk["key"] == "seat:old-show:a" && desk["role"].is_null())
    );
    let rooms = chat["rooms"].as_array().unwrap();
    assert_eq!(rooms.len(), 1);
    assert_eq!(rooms[0]["id"], "old-show");
    let unknown = chat["messages"]
        .as_array()
        .unwrap()
        .iter()
        .find(|m| m["text"] == "未知种类")
        .unwrap();
    assert_eq!(unknown["message_id"], Value::Null);
    assert_eq!(unknown["thread"], json!({"kind": "room", "id": "old-show"}));
    assert_eq!(unknown["visibility"], "public");
    assert_eq!(unknown["desk"], "seat:old-show:a");
    let prompt = chat["messages"]
        .as_array()
        .unwrap()
        .iter()
        .find(|m| m["kind"] == "prompt")
        .unwrap();
    assert_eq!(prompt["message_id"], Value::Null);
    assert_eq!(
        prompt["thread"],
        json!({"kind": "desk", "key": "task:old:t-old"})
    );
}
#[test]
fn office_resources_are_embedded_cached_and_reject_traversal() {
    let dir = tempfile::tempdir().unwrap();
    let reader = Reader::new(dir.path().to_path_buf());
    assert_eq!(reader.request("GET", "/art/../x", None, &[]).status, 404);
    assert_eq!(reader.respond("/art/missing.webp").status, 404);
    for name in crate::settings::extensions::KEYS {
        let path = format!("extensions/{name}.webp");
        let comic = reader.respond(&format!("/art/{path}"));
        assert_eq!(comic.status, 200, "{name}");
        assert_eq!(comic.content_type, "image/webp");
        let source = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("ui/art")
            .join(path);
        assert_eq!(comic.body, fs::read(source).unwrap());
    }
    if let Some((name, bytes)) = ART.first() {
        let response = reader.request("GET", &format!("/art/{name}"), None, &[]);
        assert_eq!(response.status, 200);
        assert_eq!(&response.body, bytes);
        assert_eq!(response.cache_control, "public, max-age=31536000");
        assert!(response.content_type.starts_with("image/"));
    }
    let script = reader.respond("/chat/common.js");
    let script = String::from_utf8(script.body).unwrap();
    assert!(script.contains(&format!(
        "const AGENTNAVE_ART_VERSION = \"{}-{}\";",
        env!("CARGO_PKG_VERSION"),
        env!("AGENTNAVE_ART_REVISION")
    )));
    assert!(script.contains("/art/${path}?v=${encodeURIComponent(artVersion)}"));
    let manifest = reader.respond("/art/parts.json");
    assert_eq!(manifest.status, 200);
    assert_eq!(manifest.content_type, "application/json");
}

#[test]
fn desk_effort_follows_latest_call_without_rewriting_message_efforts() {
    let dir = tempfile::tempdir().unwrap();
    let reader = Reader::new(dir.path().to_path_buf());
    for (id, hour, effort) in [
        ("a", "01", Some("high")),
        ("b", "02", Some("low")),
        ("c", "03", None),
    ] {
        let mut task = task_snapshot(id, "succeeded", &format!("2099-01-01T{hour}:00:00Z"));
        task["director"]["tasks"][0]["thread"] = json!("same-thread");
        task["director"]["tasks"][0]["effort"] = json!(effort);
        if id == "b" {
            task["director"]["tasks"][0]["fast"] = json!(true);
        }
        save(dir.path(), &task);
        let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
        assert_eq!(chat["desks"].as_array().unwrap().len(), 1);
        assert_eq!(chat["desks"][0]["model"], "m");
        assert_eq!(chat["desks"][0]["effort"], json!(effort));
        assert_eq!(chat["desks"][0]["fast"], json!(id == "b"));
        let answers: Vec<_> = chat["messages"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|m| m["speaker"]["role"] == "member")
            .collect();
        assert_eq!(answers[0]["speaker"]["effort"], "high");
        if answers.len() > 1 {
            assert_eq!(answers[1]["speaker"]["effort"], "low");
        }
        if answers.len() > 2 {
            assert!(answers[2]["speaker"]["effort"].is_null());
        }
    }
}

#[test]
fn office_messages_keep_identity_routes_and_review_id_when_published() {
    let dir = tempfile::tempdir().unwrap();
    let reader = Reader::new(dir.path().to_path_buf());
    let mut show = office_show("show", "2099-01-01T00:00:00Z", "2099-01-01T00:00:00Z");
    show["director"]["cwd"] = json!("/work/project-name");
    show["director"]["seats"][0]["model"] = json!("");
    show["director"]["seats"][0]["effort"] = json!("high");
    show["director"]["seats"][0]["fast"] = json!(true);
    show["director"]["seats"][0]["identity"] = named("seat:show:a", "@a #1");
    show["director"]["seats"].as_array_mut().unwrap().push(
        json!({"id": "c", "provider": "claude", "model": "", "role": "reviewer",
            "identity": named("seat:show:c", "@a #3")}),
    );
    // The old recipient model is native and its role is absent. Identity comes from seats.
    show["director"]["messages"] = json!([{"kind": "task", "round": 1, "text": "body @boss @all is not routing", "time": "2099-01-01T00:00:00Z", "recipients": [{"seat": "a", "provider": "claude", "model": "native"}]}]);
    show["director"]["round"] = json!({"number": 1, "order": "serial", "status": "review", "seats": [
            {"seat_id": "a", "status": "succeeded", "review": "pending", "reported_model": "claude-opus-5-5", "output": "answer"},
            {"seat_id": "c", "status": "not_started"}]});
    show["director"]["instructions"] = json!([{"round": 1, "seat_id": "a", "text": "secret", "time": "2099-01-01T00:00:00Z",
            "identity": named("seat:show:a", "@a #1")}]);
    save(dir.path(), &show);
    let path = format!("/app/chats/{MANAGER}");
    let chat = state(&reader, &path);
    assert_eq!(chat["project"], "project-name");
    assert_eq!(chat["title"], "房间 show");
    let messages = chat["messages"].as_array().unwrap();
    let prompt = messages.iter().find(|m| m["kind"] == "prompt").unwrap();
    assert_eq!(prompt["speaker"]["handle"], "@boss");
    // A serial round names every seat it called, the one not started yet included.
    assert_eq!(prompt["to"][0]["key"], prompt["recipients"][0]["key"]);
    assert_eq!(prompt["to"].as_array().unwrap().len(), 2);
    // Who answers is linked by desk key: a name can change or repeat.
    assert_eq!(prompt["answering"], json!(["seat:show:a", "seat:show:c"]));
    assert_eq!(prompt["to"][1]["identity"]["handle"], "@a #3");
    let instruction = messages
        .iter()
        .find(|m| m["kind"] == "instruction")
        .unwrap();
    assert_eq!(instruction["visibility"], "private");
    assert_eq!(instruction["to"][0]["key"], "seat:show:a");
    assert_eq!(instruction["to"][0]["handle"], "@a #1");
    assert_eq!(instruction["reply_to"], prompt["id"]);
    let answer = messages.iter().find(|m| m["status"] == "review").unwrap();
    assert_eq!(answer["text"], "answer");
    assert_eq!(answer["speaker"]["effort"], "high");
    assert_eq!(answer["to"], json!([{"key": "@boss", "handle": "@boss"}]));
    assert_eq!(answer["reply_to"], prompt["id"]);
    assert_eq!(answer["speaker"]["handle"], "@a #1");
    let desk = chat["desks"]
        .as_array()
        .unwrap()
        .iter()
        .find(|d| d["key"] == "seat:show:a")
        .unwrap();
    assert_eq!(desk["art_model"], "claude-opus-5-5");
    assert_eq!(desk["identity"]["handle"], "@a #1");
    assert_eq!(desk["effort"], "high");
    assert_eq!(desk["fast"], true);
    assert_eq!(
        chat["rooms"][0]["round"],
        json!({"number": 1, "order": "serial", "status": "review"})
    );
    // The meeting is still on, so all three at it count: the one who answered and the one yet to start too.
    assert_eq!(state(&reader, "/app/stage")["at_work"], 3);
    assert_eq!(reader.overview().count("running"), 0);
    assert_eq!(reader.overview().count("review"), 1);
    show["director"]["round"]["seats"][0]["review"] = json!("publish");
    show["director"]["messages"].as_array_mut().unwrap().push(json!({"kind": "answer", "speaker": "a", "round": 1, "text": "answer", "reported_model": "claude-opus-5-5", "time": "2099-01-01T00:00:01Z"}));
    // A host remark after the round shares its number but is not what the answer replies to.
    show["director"]["messages"].as_array_mut().unwrap().push(json!({"kind": "host", "speaker": "@host", "round": 1, "text": "remark", "time": "2099-01-01T00:00:02Z"}));
    save(dir.path(), &show);
    let published = state(&reader, &path);
    let answer2 = published["messages"]
        .as_array()
        .unwrap()
        .iter()
        .find(|m| m["text"] == "answer")
        .unwrap();
    assert_eq!(answer2["id"], answer["id"]);
    assert_eq!(answer2["visibility"], "public");
    assert_eq!(answer2["to"], json!([{"key": "@all", "handle": "@all"}]));
    assert_eq!(answer2["reply_to"], prompt["id"]);
    assert_eq!(answer2["round"], 1);
    assert_eq!(answer2["speaker"]["effort"], "high");
    let remark = published["messages"]
        .as_array()
        .unwrap()
        .iter()
        .find(|m| m["text"] == "remark")
        .unwrap();
    assert!(remark["round"].is_null());
    show["director"]["messages"].as_array_mut().unwrap().insert(0, json!({"kind":"host", "speaker":"@host", "round":0, "text":"opening", "time":"2098-12-31T23:59:59Z"}));
    save(dir.path(), &show);
    let unknown = state(&reader, &path);
    let opening = unknown["messages"]
        .as_array()
        .unwrap()
        .iter()
        .find(|m| m["text"] == "opening")
        .unwrap();
    assert!(opening["round"].is_null());
}

#[test]
fn office_counts_activities_and_threads_preserve_concurrent_calls() {
    let dir = tempfile::tempdir().unwrap();
    for id in ["one", "two"] {
        save(
            dir.path(),
            &office_show(id, "2099-01-01T00:00:00Z", "2099-01-01T00:00:00Z"),
        );
    }
    let mut task = task_snapshot("private", "running", "2099-01-01T00:00:00Z");
    task["director"]["tasks"][0]["provider"] = json!("claude");
    task["director"]["tasks"][0]["role"] = json!("reviewer");
    task["director"]["tasks"][0]["reported_model"] = json!("native-model");
    save(dir.path(), &task);
    let reader = Reader::new(dir.path().to_path_buf());
    assert_eq!(reader.overview().count("running"), 3);
    let chat = state(&reader, &format!("/app/chats/{MANAGER}"));
    let desks = chat["desks"].as_array().unwrap();
    let desk = |key: &str| desks.iter().find(|d| d["key"] == key).unwrap();
    // Each concurrent call is its own session, so its own desk: none hides another.
    for room in ["one", "two"] {
        let seat = desk(&format!("seat:{room}:a"));
        assert_eq!(seat["activities"].as_array().unwrap().len(), 1);
        assert_eq!(seat["meeting"]["room"], room);
    }
    let private = desk("task:private:t-private");
    assert_eq!(private["activities"][0]["kind"], "private");
    assert_eq!(private["art_model"], "native-model");
    let mut arts: Vec<_> = desks
        .iter()
        .filter_map(|d| d["art_model"].as_str())
        .collect();
    arts.sort();
    assert_eq!(arts, ["m", "m", "m", "m", "native-model"]);
    // Meeting seats are always available to the room and never consume a direct desk.
    crate::settings::save(dir.path(), &json!({"version": 1, "max_running": 1})).unwrap();
    let limited = state(&reader, &format!("/app/chats/{MANAGER}"));
    assert_eq!(limited["desks"], chat["desks"]);
    crate::settings::save(dir.path(), &json!({"version": 1, "office_desk_limit": 1})).unwrap();
    let limited = state(&reader, &format!("/app/chats/{MANAGER}"));
    assert_eq!(limited["desks"].as_array().unwrap().len(), 5);
    assert_eq!(limited["optimized"]["count"], 0);
    // The panel draws idle seats among the desks instead of folding them away.
    let stage = state(&reader, "/app/stage");
    assert_eq!(stage["managers"][0]["optimized"]["count"], 0);
    let drawn = stage["managers"][0]["desks"].as_array().unwrap();
    assert_eq!(
        drawn.iter().filter(|desk| desk["kind"] == "seat").count(),
        4
    );
    assert_eq!(chat["threads"].as_array().unwrap().len(), 3);
    // Two at each meeting and the one with a task of their own.
    assert_eq!(state(&reader, "/app/stage")["at_work"], 5);
}

#[test]
fn office_timeline_reports_omitted_and_counts_full_threads() {
    let dir = tempfile::tempdir().unwrap();
    let mut task = task_snapshot("many", "succeeded", "2099-01-01T00:00:00Z");
    let call = task["director"]["tasks"][0].clone();
    task["director"]["tasks"] = json!(
        (0..211)
            .map(|i| {
                let mut call = call.clone();
                call["id"] = json!(i.to_string());
                call
            })
            .collect::<Vec<_>>()
    );
    save(dir.path(), &task);
    let reader = Reader::new(dir.path().to_path_buf());
    let path = format!("/app/chats/{MANAGER}");
    let chat = state(&reader, &path);
    assert_eq!(chat["omitted"], 122);
    assert_eq!(chat["messages"].as_array().unwrap().len(), 300);
    // Calls without a native session are separate desks of two messages each.
    assert_eq!(chat["threads"].as_array().unwrap().len(), 211);
    assert_eq!(chat["threads"][0]["count"], 2);
    // The office draws as many desks as the office limit; the rest are "optimized", listed
    // up to 200 plus any the returned messages name, so every message finds its desk.
    let resolves = |chat: &Value| {
        let listed: Vec<_> = chat["desks"]
            .as_array()
            .unwrap()
            .iter()
            .chain(chat["optimized"]["desks"].as_array().unwrap())
            .map(|desk| desk["key"].clone())
            .collect();
        let listed_len = chat["optimized"]["desks"].as_array().unwrap().len();
        assert!(
            chat["messages"]
                .as_array()
                .unwrap()
                .iter()
                .all(|message| listed.contains(&message["desk"]))
        );
        listed_len
    };
    assert_eq!(chat["desks"].as_array().unwrap().len(), 6);
    assert_eq!(chat["optimized"]["count"], 205);
    assert!((200..=205).contains(&resolves(&chat)));
    crate::settings::save(dir.path(), &json!({"version": 1, "max_running": 3})).unwrap();
    assert_eq!(state(&reader, &path)["desks"], chat["desks"]);
    crate::settings::save(dir.path(), &json!({"version": 1, "office_desk_limit": 3})).unwrap();
    let limited = state(&reader, &path);
    assert_eq!(limited["desks"].as_array().unwrap().len(), 3);
    assert_eq!(limited["optimized"]["count"], 208);
    let stage = state(&reader, "/app/stage");
    // The panel ignores the running limit: running desks and the eight most recent others.
    assert_eq!(stage["managers"][0]["desks"].as_array().unwrap().len(), 8);
    assert_eq!(
        stage["managers"][0]["optimized"],
        json!({"count": 203, "desks": []})
    );
    assert_eq!(chat["messages"][1]["reply_to"], chat["messages"][0]["id"]);
    let focused = state(&reader, &format!("{path}/focus/many"));
    assert_eq!(focused["omitted"], 0);
    assert_eq!(focused["messages"].as_array().unwrap().len(), 422);
    let history = state(&reader, &format!("{path}/history"));
    assert_eq!(history["omitted"], 0);
    assert_eq!(history["messages"].as_array().unwrap().len(), 422);
    // Focusing the conversation returns every message, so every folded desk is listed.
    assert_eq!(resolves(&focused), 208);
}

#[test]
#[cfg_attr(
    windows,
    ignore = "fixture directories are POSIX paths, not absolute on Windows"
)]
fn boss_cwd_wins_project_grouping_across_sidebar_and_usage_with_dispatch_fallback() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let repo_boss = "/work/agentnave-boss-test";
    let repo_dispatch = "/work/t3code-dispatch-test";

    let boss_session = "11111111-2222-3333-4444-555555555555";
    let ws_boss = crate::data::boss_app::boss_key("antigravity", boss_session);
    let agy_root = root.join(".gemini/antigravity-cli");
    fs::create_dir_all(&agy_root).unwrap();
    let agy_conn = rusqlite::Connection::open(agy_root.join("conversation_summaries.db")).unwrap();
    agy_conn
        .execute_batch(
            "CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT, workspace_uris TEXT, last_modified_time TEXT);",
        )
        .unwrap();
    let boss_uri = format!("file://{repo_boss}");
    agy_conn
        .execute(
            "INSERT INTO conversation_summaries VALUES (?1, 'Boss', ?2, '2026-11-23T00:00:00Z')",
            rusqlite::params![boss_session, json!([boss_uri]).to_string()],
        )
        .unwrap();
    drop(agy_conn);

    // Earliest dispatch worked in t3code (66ms before the agentnave dispatch), while boss started in agentnave.
    let mut with_boss = task_snapshot("c-boss", "succeeded", "2026-11-23T00:00:01Z");
    with_boss["summary"]["manager_session"] = json!(ws_boss);
    with_boss["summary"]["host"] = json!("antigravity");
    with_boss["director"]["tasks"] = json!([
        {"id": "t1", "provider": "codebuddy", "model": "m", "cwd": repo_dispatch, "time": "2026-11-23T00:00:00.000Z", "status": "succeeded"},
        {"id": "t2", "provider": "codex", "model": "m", "cwd": repo_boss, "time": "2026-11-23T00:00:00.066Z", "status": "succeeded"},
    ]);
    save(root, &with_boss);

    // A second workspace whose boss record cannot be read falls back to its earliest dispatch (t3code).
    let ws_fallback = "s-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    let mut fallback = task_snapshot("c-fallback", "succeeded", "2026-11-23T00:00:02Z");
    fallback["summary"]["manager_session"] = json!(ws_fallback);
    fallback["summary"]["host"] = json!("gemini");
    fallback["director"]["tasks"] = json!([
        {"id": "t3", "provider": "codex", "model": "m", "cwd": repo_dispatch, "time": "2026-11-23T00:00:00Z", "status": "succeeded"},
    ]);
    save(root, &fallback);

    let conn = crate::db::write(root).unwrap().unwrap();
    conn.execute(
        "INSERT INTO workspaces (id, owner, owner_host, owner_file) VALUES (?1, ?1, 'antigravity', ?2), (?3, ?3, 'gemini', NULL)",
        rusqlite::params![
            ws_boss,
            agy_root.join("conversation_summaries.db").to_str().unwrap(),
            ws_fallback,
        ],
    )
    .unwrap();
    drop(conn);

    // Warm projects cache synchronously so both sidebar and usage_views observe resolved entries immediately.
    crate::projects::resolve_all([repo_boss.to_owned(), repo_dispatch.to_owned()]);

    let reader = Reader::new(root.to_path_buf());
    let chats = state(&reader, "/app/chats");
    let groups = chats["groups"].as_array().unwrap();
    let boss_group = groups.iter().find(|g| g["group"] == ws_boss).unwrap();
    let fallback_group = groups.iter().find(|g| g["group"] == ws_fallback).unwrap();
    assert_eq!(boss_group["project_label"], "agentnave-boss-test");
    assert_eq!(boss_group["project"], "agentnave-boss-test");
    assert_eq!(fallback_group["project_label"], "t3code-dispatch-test");
    assert_eq!(fallback_group["project"], "t3code-dispatch-test");

    let (_, usage_projects) = reader.usage_views();
    assert_eq!(usage_projects[&ws_boss].label, "agentnave-boss-test");
    assert_eq!(usage_projects[ws_fallback].label, "t3code-dispatch-test");
}

#[test]
fn derived_route_and_drv_chat_id_return_404() {
    let dir = tempfile::tempdir().unwrap();
    let reader = Reader::new(dir.path().to_path_buf());

    assert_eq!(reader.respond("/app/derived").status, 404);
    assert_eq!(
        reader
            .respond("/app/derived?workspace=s-1&desk=thread%3A1")
            .status,
        404
    );
    let drv_id = format!("drv-{}", "a".repeat(64));
    assert_eq!(reader.respond(&format!("/chat/{drv_id}")).status, 404);
}

mod cli_updates;
mod idle_cpu;
mod projects;
