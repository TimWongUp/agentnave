use super::*;

const CLAUDE_SESSION: &str = "11111111-2222-3333-4444-555555555555";
const CODEX_SESSION: &str = "66666666-7777-8888-9999-aaaaaaaaaaaa";

/// A zstd frame holding `data` in one raw block, as an archived rollout is packed.
fn packed(data: &[u8]) -> Vec<u8> {
    let block = (u32::try_from(data.len()).unwrap() << 3) | 1;
    let mut frame = vec![
        0x28,
        0xB5,
        0x2F,
        0xFD,
        0x20,
        u8::try_from(data.len()).unwrap(),
    ];
    frame.extend_from_slice(&block.to_le_bytes()[..3]);
    frame.extend_from_slice(data);
    frame
}

fn write(path: &Path, text: &str) {
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, text).unwrap();
}

fn connection() -> rusqlite::Connection {
    let connection = rusqlite::Connection::open_in_memory().unwrap();
    connection
        .execute_batch(
            "CREATE TABLE conversations (manager_session TEXT, host TEXT);
             CREATE TABLE workspaces (id TEXT, owner TEXT, owner_host TEXT, owner_file TEXT);",
        )
        .unwrap();
    connection
}

fn older_chat(connection: &rusqlite::Connection, host: &str, session: &str) -> String {
    let key = boss_key(host, session);
    connection
        .execute(
            "INSERT INTO conversations VALUES (?1, ?2)",
            rusqlite::params![key, host],
        )
        .unwrap();
    key
}

#[test]
fn session_file_hits_and_misses_live_for_one_pass() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("session.jsonl");
    let mut first = SessionFiles::default();
    assert!(!first.is_file(&path));
    write(&path, "abc");
    assert!(first.stamp(&path).is_none());

    let mut next = SessionFiles::default();
    assert!(next.is_file(&path));
    fs::remove_file(&path).unwrap();
    assert_eq!(next.stamp(&path).unwrap().len, 3);
    assert!(!SessionFiles::default().is_file(&path));
}

#[test]
fn route_rechecks_records_and_indexes_even_with_the_same_boss_rows() {
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path().join("codex");
    let other = dir.path().join("other");
    let relative = format!("sessions/2026/01/01/rollout-1-{CODEX_SESSION}.jsonl");
    let saved = home.join(&relative);
    let boss = || Boss {
        workspace: "ws".into(),
        key: boss_key("codex", CODEX_SESSION),
        host: "codex".into(),
        file: Some(saved.clone()),
    };
    let rows = BossRows {
        bosses: vec![boss()],
        cwd_bosses: vec![boss()],
        ..Default::default()
    };
    let apps = BossApps::new();
    let route = |root: &Path| {
        apps.route_data_from(&rows, || Homes {
            codex: vec![root.to_owned()],
            ..Default::default()
        })
    };
    let record = |root: &Path, name: &str, level: &str| {
        let cwd = dir.path().join(name);
        let header = serde_json::json!({"payload":{"originator":"codex_cli_rs","cwd":cwd}});
        let turn =
            serde_json::json!({"type":"turn_context","payload":{"model":"gpt-5.4","effort":level}});
        write(&root.join(&relative), &format!("{header}\n{turn}\n"));
        write(
            &root.join("session_index.jsonl"),
            &serde_json::json!({"id":CODEX_SESSION,"thread_name":name}).to_string(),
        );
    };
    let check = |root: &Path, name: &str, level: &str| {
        let (apps, titles, cwds, efforts) = route(root);
        assert_eq!(apps, vec![("ws".to_owned(), CODEX_CLI)]);
        assert_eq!(titles[0].1.text, name);
        assert_eq!(Path::new(&cwds["ws"]), dir.path().join(name));
        assert_eq!(efforts["ws"], level);
    };

    assert_eq!(route(&home), RouteData::default());
    record(&home, "first", "low");
    check(&home, "first", "low");
    check(&home, "first", "low");
    record(&home, "renamed", "high");
    effort::expire_cache_for_test(&saved);
    check(&home, "renamed", "high");

    fs::remove_file(&saved).unwrap();
    let (apps, titles, cwds, efforts) = route(&home);
    assert!(apps.is_empty() && cwds.is_empty() && efforts.is_empty());
    assert_eq!(titles[0].1.text, "renamed");
    record(&other, "moved", "medium");
    check(&other, "moved", "medium");
    assert!(route(&home).3.is_empty());
}

#[test]
fn boss_keys_match_the_service() {
    // Python: "s-" + sha256(json.dumps([host, id], ensure_ascii=False).encode()).hexdigest()[:32]
    assert_eq!(
        boss_key("claude", CLAUDE_SESSION),
        "s-b05cc072347fe5d96ecec95864f12552"
    );
    assert_eq!(
        boss_key("codex", CODEX_SESSION),
        "s-f0fbe2aac7cf2a31d1e053814f45f640"
    );
}

#[test]
fn chats_without_a_saved_path_are_found_by_their_session_id() {
    let dir = tempfile::tempdir().unwrap();
    let claude = dir.path().join("claude");
    let codex = dir.path().join("codex");
    let connection = connection();

    // Older chat; a session that changed folders leaves copies, and the newest one counts.
    let key = older_chat(&connection, "claude", CLAUDE_SESSION);
    let stale = claude.join(format!("projects/old/{CLAUDE_SESSION}.jsonl"));
    write(&stale, "{\"entrypoint\":\"cli\"}\n");
    let older = fs::metadata(&stale).unwrap().modified().unwrap();
    fs::File::options()
        .write(true)
        .open(&stale)
        .unwrap()
        .set_modified(older - std::time::Duration::from_secs(60))
        .unwrap();
    write(
        &claude.join(format!("projects/new/{CLAUDE_SESSION}.jsonl")),
        "{\"entrypoint\":\"claude-desktop\"}\n",
    );

    // A recorded workspace whose saved path has gone: Codex archived and packed the rollout.
    let codex_key = boss_key("codex", CODEX_SESSION);
    connection
        .execute(
            "INSERT INTO workspaces VALUES ('s-codex', ?1, 'codex', '/gone/rollout.jsonl')",
            [&codex_key],
        )
        .unwrap();
    let archived = codex.join(format!(
        "archived_sessions/rollout-2026-10-01T00-00-00-{CODEX_SESSION}_{CLAUDE_SESSION}.jsonl.zst"
    ));
    fs::create_dir_all(archived.parent().unwrap()).unwrap();
    fs::write(
        &archived,
        packed(b"{\"payload\":{\"originator\":\"codex_cli_rs\"}}\n"),
    )
    .unwrap();

    let homes = || Homes {
        claude: vec![claude],
        codex: vec![Path::new("/missing").to_owned(), codex],
        desktop: Vec::new(),
        other: Vec::new(),
    };
    assert_eq!(
        BossApps::new().of(&connection, homes),
        vec![(key, CLAUDE_DESKTOP), ("s-codex".to_owned(), CODEX_CLI)]
    );
}

#[test]
fn desktop_records_name_chats_whose_transcript_is_gone() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("Claude");
    write(
        &data.join("claude-code-sessions/account/org/local_x.json"),
        &format!(
            "{{\"sessionId\":\"local_x\",\"priorCliSessionIds\":[\"{CLAUDE_SESSION}\"],\"cliSessionId\":\"other\"}}"
        ),
    );
    let connection = connection();
    let key = older_chat(&connection, "claude", CLAUDE_SESSION);
    let unknown = older_chat(&connection, "claude", CODEX_SESSION);
    let cowork = "77777777-7777-7777-7777-777777777777";
    write(
        &data.join("local-agent-mode-sessions/account/org/local_y.json"),
        &format!("{{\"sessionId\":\"local_y\",\"cliSessionId\":\"{cowork}\"}}"),
    );
    let cowork = older_chat(&connection, "claude", cowork);
    let found = BossApps::new().of(&connection, || Homes {
        desktop: vec![data],
        ..Homes::default()
    });
    let mut known = vec![(key, CLAUDE_DESKTOP), (cowork, CLAUDE_DESKTOP)];
    known.sort_unstable();
    assert_eq!(found, known);
    assert!(!found.iter().any(|(workspace, _)| *workspace == unknown));
}

#[test]
fn only_known_codex_entries_are_named() {
    for (originator, app) in [
        ("Codex Desktop", Some(CODEX_DESKTOP)),
        ("codex_work_desktop", Some(CODEX_DESKTOP)),
        ("codex_cli_rs", Some(CODEX_CLI)),
        ("codex_exec", Some(CODEX_CLI)),
        ("codex_vscode", None),
    ] {
        assert_eq!(codex_app(originator), app, "{originator}");
    }
    assert_eq!(claude_app("claude-desktop-3p"), CLAUDE_DESKTOP);
    assert_eq!(claude_app("sdk-cli"), CLAUDE_CLI);
}

#[test]
fn antigravity_apps_follow_records_and_cached_cli_lookup() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path().join(".gemini/antigravity-cli");
    write(&root.join(format!("conversations/{CODEX_SESSION}.db")), "");
    let desktop_root = dir.path().join(".gemini/antigravity");
    write(
        &desktop_root.join(format!("conversations/{CLAUDE_SESSION}.db")),
        "",
    );
    let connection = connection();
    for (workspace, key, file) in [
        (
            "desktop",
            "desktop-key".to_owned(),
            Some("/home/user/.gemini/antigravity/brain/id/transcript.jsonl".to_owned()),
        ),
        (
            "cli",
            "cli-key".to_owned(),
            Some(
                root.join("conversations/id.db")
                    .to_string_lossy()
                    .into_owned(),
            ),
        ),
        ("found", boss_key("antigravity", CODEX_SESSION), None),
        (
            "found-desktop",
            boss_key("antigravity", CLAUDE_SESSION),
            None,
        ),
        ("unknown", "unknown-key".to_owned(), None),
        (
            "other",
            "other-key".to_owned(),
            Some("/elsewhere/record.db".to_owned()),
        ),
    ] {
        connection
            .execute(
                "INSERT INTO workspaces VALUES (?1, ?2, 'antigravity', ?3)",
                rusqlite::params![workspace, key, file],
            )
            .unwrap();
    }
    let apps = BossApps::new();
    let homes = || Homes {
        other: vec![("antigravity".to_owned(), root.clone())],
        ..Homes::default()
    };
    let expected = vec![
        ("cli".to_owned(), ANTIGRAVITY_CLI),
        ("desktop".to_owned(), ANTIGRAVITY_DESKTOP),
        ("found".to_owned(), ANTIGRAVITY_CLI),
        ("found-desktop".to_owned(), ANTIGRAVITY_DESKTOP),
        ("other".to_owned(), ANTIGRAVITY_CLI),
    ];
    assert_eq!(apps.of(&connection, homes), expected);
    fs::remove_dir_all(root.join("conversations")).unwrap();
    fs::remove_dir_all(desktop_root.join("conversations")).unwrap();
    assert_eq!(apps.of(&connection, homes), expected);
}

#[test]
fn a_startup_miss_is_retried_when_probed_roots_arrive() {
    let dir = tempfile::tempdir().unwrap();
    let codex = dir.path().join("codex-work");
    write(
        &codex.join(format!("sessions/2026/10/31/rollout-{CODEX_SESSION}.jsonl")),
        "{\"payload\":{\"originator\":\"Codex Desktop\"}}\n",
    );
    let connection = connection();
    let key = older_chat(&connection, "codex", CODEX_SESSION);
    let apps = BossApps::new();
    assert!(apps.of(&connection, Homes::default).is_empty());
    assert_eq!(
        apps.of(&connection, || Homes {
            codex: vec![codex],
            ..Homes::default()
        }),
        vec![(key, CODEX_DESKTOP)],
    );
}

/// A terminal continues a chat by the ID its session record names, only when that ID's key is the
/// chat's own.
#[test]
fn a_chat_is_continued_by_the_id_whose_key_matches() {
    let dir = tempfile::tempdir().unwrap();
    let id = "01a1ef3a-944a-7fc1-b936-694b4760a644";
    let key = boss_key("codex", id);
    let rollout =
        Path::new("/s/rollout-2026-11-18T23-15-56-01a1ef3a-944a-7fc1-b936-694b4760a644.jsonl");
    assert_eq!(
        native_session("codex", &key, Some(rollout))
            .map(|found| found.0)
            .as_deref(),
        Some(id)
    );
    assert_eq!(native_session("codex", "s-other", Some(rollout)), None);
    let claude = boss_key("claude", id);
    let transcript = PathBuf::from(format!("/p/x/{id}.jsonl"));
    assert_eq!(
        native_session("claude", &claude, Some(&transcript))
            .map(|found| found.0)
            .as_deref(),
        Some(id)
    );
    assert_eq!(native_session("pi", &claude, Some(&transcript)), None);

    // Grok: matches by owner_file (chat_history.jsonl) and falls back to sweeping summary.json.
    let grok_key = boss_key("grok", id);
    let grok_home = dir.path().join("grok");
    let grok_chat = grok_home.join(format!("sessions/e/{id}/chat_history.jsonl"));
    let grok_summary = grok_home.join(format!("sessions/e/{id}/summary.json"));
    write(&grok_chat, "");
    write(
        &grok_summary,
        &serde_json::json!({"info": {"id": id, "cwd": "/work/grok"}}).to_string(),
    );
    assert_eq!(
        native_session("grok", &grok_key, Some(&grok_chat))
            .map(|found| found.0)
            .as_deref(),
        Some(id)
    );
    assert_eq!(native_session("grok", "s-other", Some(&grok_chat)), None);
    let grok_homes = Homes {
        other: vec![("grok".to_owned(), grok_home)],
        ..Homes::default()
    };
    assert_eq!(
        native_session_in(&grok_homes, "grok", &grok_key, None)
            .map(|found| found.0)
            .as_deref(),
        Some(id)
    );

    // Antigravity CLI: resumes CLI records, rejects desktop app records.
    let agy_key = boss_key("antigravity", id);
    let agy_cli_home = dir.path().join("antigravity-cli");
    let agy_cli_transcript = agy_cli_home.join(format!(
        "brain/{id}/.system_generated/logs/transcript_full.jsonl"
    ));
    write(&agy_cli_transcript, "");
    assert_eq!(
        native_session("antigravity", &agy_key, Some(&agy_cli_transcript))
            .map(|found| found.0)
            .as_deref(),
        Some(id)
    );
    assert_eq!(
        native_session("antigravity", "s-other", Some(&agy_cli_transcript)),
        None
    );
    let agy_desktop_transcript = dir.path().join(format!(
        "antigravity/brain/{id}/.system_generated/logs/transcript_full.jsonl"
    ));
    write(&agy_desktop_transcript, "");
    let agy_homes = Homes {
        other: vec![("antigravity".to_owned(), agy_cli_home.clone())],
        ..Homes::default()
    };
    assert_eq!(
        native_session_in(
            &agy_homes,
            "antigravity",
            &agy_key,
            Some(&agy_desktop_transcript)
        ),
        None
    );

    // Fallback to conversation_summaries.db when owner_file is missing.
    let agy_db = agy_cli_home.join("conversation_summaries.db");
    let conn = rusqlite::Connection::open(&agy_db).unwrap();
    conn.execute_batch(
        "CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT '',
            workspace_uris TEXT NOT NULL DEFAULT '[]',
            last_modified_time TEXT NOT NULL DEFAULT ''
        );",
    )
    .unwrap();
    conn.execute(
        "INSERT INTO conversation_summaries VALUES (?1, 'Agy title', '[\"file:///work/agy\"]', '2026-11-20 04:00:00+00:00')",
        [id],
    )
    .unwrap();
    drop(conn);
    assert_eq!(
        native_session_in(&agy_homes, "antigravity", &agy_key, None)
            .map(|found| found.0)
            .as_deref(),
        Some(id)
    );
}

#[test]
#[cfg_attr(
    windows,
    ignore = "fixture directories are POSIX paths, not absolute on Windows"
)]
fn boss_cwds_cover_supported_hosts_and_preserve_handoff_origin() {
    let dir = tempfile::tempdir().unwrap();
    let at = |rel: &str| dir.path().join(rel);
    let conn = rusqlite::Connection::open_in_memory().unwrap();
    conn.execute_batch(
        "CREATE TABLE conversations (manager_session TEXT, host TEXT);
         CREATE TABLE workspaces (
            id TEXT PRIMARY KEY,
            owner TEXT NOT NULL,
            origin TEXT,
            owner_host TEXT,
            owner_file TEXT,
            previous_host TEXT,
            previous_file TEXT
         );",
    )
    .unwrap();

    let claude_ws = boss_key("claude", CLAUDE_SESSION);
    let claude_rec = at(&format!("claude/projects/p/{CLAUDE_SESSION}.jsonl"));
    write(&claude_rec, "{\"cwd\":\"/work/claude\"}\n");

    let desktop_id = "77777777-7777-7777-7777-777777777777";
    let desktop_ws = boss_key("claude", desktop_id);
    write(
        &at("Claude/claude-code-sessions/acc/org/local_1.json"),
        &format!(
            "{{\"sessionId\":\"local_1\",\"cliSessionId\":\"{desktop_id}\",\"originCwd\":\"/work/claude-desktop\"}}"
        ),
    );

    let codex_ws = boss_key("codex", CODEX_SESSION);
    let codex_rec = at(&format!(
        "codex/archived_sessions/rollout-2026-11-23T00-00-00-{CODEX_SESSION}.jsonl.zst"
    ));
    fs::create_dir_all(codex_rec.parent().unwrap()).unwrap();
    fs::write(
        &codex_rec,
        packed(b"{\"type\":\"session_meta\",\"payload\":{\"cwd\":\"/work/codex\"}}\n"),
    )
    .unwrap();

    let agy_ws = boss_key("antigravity", CLAUDE_SESSION);
    let agy_root = at(".gemini/antigravity-cli");
    fs::create_dir_all(&agy_root).unwrap();
    let agy_db = rusqlite::Connection::open(agy_root.join("conversation_summaries.db")).unwrap();
    agy_db
        .execute_batch(
            "CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT, workspace_uris TEXT, last_modified_time TEXT);",
        )
        .unwrap();
    agy_db
        .execute(
            "INSERT INTO conversation_summaries VALUES (?1, 'T', '[\"file:///work/agy\"]', '2026-11-23T00:00:00Z')",
            [CLAUDE_SESSION],
        )
        .unwrap();
    drop(agy_db);

    let cb_rec = at("cb/projects/p/cb.jsonl");
    write(&cb_rec, "{\"cwd\":\"/work/codebuddy\"}\n");
    let wb_rec = at("wb/projects/p/wb.jsonl");
    write(&wb_rec, "{\"cwd\":\"/work/workbuddy\"}\n");
    let pi_rec = at("pi/sessions/p/2026_11.jsonl");
    write(&pi_rec, "{\"type\":\"session\",\"cwd\":\"/work/pi\"}\n");
    let grok_rec = at("grok/sessions/e/g1/chat_history.jsonl");
    write(&grok_rec, "");
    write(
        &at("grok/sessions/e/g1/summary.json"),
        "{\"info\":{\"cwd\":\"/work/grok\"}}",
    );
    let dsh_rec = at("dsh/sessions/e/session-1/session.v4.jsonl.zstd");
    fs::create_dir_all(dsh_rec.parent().unwrap()).unwrap();
    fs::write(
        &dsh_rec,
        packed(b"{\"type\":\"session\",\"cwd\":\"/work/dsh\"}\n"),
    )
    .unwrap();

    let zcode_db = at("zcode/db.sqlite");
    fs::create_dir_all(zcode_db.parent().unwrap()).unwrap();
    let zc = rusqlite::Connection::open(&zcode_db).unwrap();
    zc.execute_batch("CREATE TABLE session (id TEXT PRIMARY KEY, directory TEXT);")
        .unwrap();
    zc.execute("INSERT INTO session VALUES ('zc-1', '/work/zcode')", [])
        .unwrap();
    drop(zc);

    let hermes_db = at("hermes/state.db");
    fs::create_dir_all(hermes_db.parent().unwrap()).unwrap();
    let hc = rusqlite::Connection::open(&hermes_db).unwrap();
    hc.execute_batch("CREATE TABLE sessions (id TEXT PRIMARY KEY, cwd TEXT);")
        .unwrap();
    hc.execute(
        "INSERT INTO sessions VALUES ('hm-1', '/work/hermes'), ('hm-null', NULL)",
        [],
    )
    .unwrap();
    drop(hc);

    let insert_ws = |id: &str,
                     owner: &str,
                     origin: Option<&str>,
                     host: &str,
                     file: Option<&Path>,
                     prev_host: Option<&str>,
                     prev_file: Option<&Path>| {
        conn.execute(
            "INSERT INTO workspaces VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            rusqlite::params![
                id,
                owner,
                origin,
                host,
                file.map(|p| p.to_str().unwrap()),
                prev_host,
                prev_file.map(|p| p.to_str().unwrap()),
            ],
        )
        .unwrap();
    };

    insert_ws(
        &claude_ws,
        &claude_ws,
        Some(&claude_ws),
        "claude",
        Some(&claude_rec),
        None,
        None,
    );
    insert_ws(
        &desktop_ws,
        &desktop_ws,
        Some(&desktop_ws),
        "claude",
        None,
        None,
        None,
    );
    insert_ws(
        &codex_ws,
        &codex_ws,
        Some(&codex_ws),
        "codex",
        None,
        None,
        None,
    );
    insert_ws(
        &agy_ws,
        &agy_ws,
        Some(&agy_ws),
        "antigravity",
        None,
        None,
        None,
    );
    insert_ws(
        "ws-cb",
        "ws-cb",
        Some("ws-cb"),
        "codebuddy",
        Some(&cb_rec),
        None,
        None,
    );
    insert_ws(
        "ws-wb",
        "ws-wb",
        Some("ws-wb"),
        "workbuddy",
        Some(&wb_rec),
        None,
        None,
    );
    insert_ws(
        "ws-pi",
        "ws-pi",
        Some("ws-pi"),
        "pi",
        Some(&pi_rec),
        None,
        None,
    );
    insert_ws(
        "ws-grok",
        "ws-grok",
        Some("ws-grok"),
        "grok",
        Some(&grok_rec),
        None,
        None,
    );
    insert_ws(
        "ws-dsh",
        "ws-dsh",
        Some("ws-dsh"),
        "deepseek",
        Some(&dsh_rec),
        None,
        None,
    );
    insert_ws(
        &boss_key("zcode", "zc-1"),
        &boss_key("zcode", "zc-1"),
        None,
        "zcode",
        Some(&zcode_db),
        None,
        None,
    );
    insert_ws(
        &boss_key("hermes", "hm-1"),
        &boss_key("hermes", "hm-1"),
        None,
        "hermes",
        Some(&hermes_db),
        None,
        None,
    );
    insert_ws(
        &boss_key("hermes", "hm-null"),
        &boss_key("hermes", "hm-null"),
        None,
        "hermes",
        Some(&hermes_db),
        None,
        None,
    );
    // Legacy handoff: claiming boss's cwd must not replace the workspace's original project;
    // when `previous_host`/`previous_file` exist, the creator's cwd is still used.
    insert_ws(
        "ws-legacy-no-prev",
        "new-boss",
        Some("ws-legacy-no-prev"),
        "claude",
        Some(&claude_rec),
        None,
        None,
    );
    insert_ws(
        "ws-legacy-prev",
        "new-boss-2",
        Some(&claude_ws),
        "codex",
        Some(&codex_rec),
        Some("claude"),
        Some(&claude_rec),
    );
    insert_ws(
        "ws-retired",
        "ws-retired",
        None,
        "gemini",
        Some(&claude_rec),
        None,
        None,
    );

    let homes = Homes {
        claude: vec![at("claude")],
        codex: vec![at("codex")],
        desktop: vec![at("Claude")],
        other: vec![("antigravity".to_owned(), agy_root)],
    };
    let cwds = BossApps::new().cwds(&conn, || homes);
    assert_eq!(cwds[&claude_ws], "/work/claude");
    assert_eq!(cwds[&desktop_ws], "/work/claude-desktop");
    assert_eq!(cwds[&codex_ws], "/work/codex");
    assert_eq!(cwds[&agy_ws], "/work/agy");
    assert_eq!(cwds["ws-cb"], "/work/codebuddy");
    assert_eq!(cwds["ws-wb"], "/work/workbuddy");
    assert_eq!(cwds["ws-pi"], "/work/pi");
    assert_eq!(cwds["ws-grok"], "/work/grok");
    assert_eq!(cwds["ws-dsh"], "/work/dsh");
    assert_eq!(cwds[&boss_key("zcode", "zc-1")], "/work/zcode");
    assert_eq!(cwds[&boss_key("hermes", "hm-1")], "/work/hermes");
    assert!(!cwds.contains_key(&boss_key("hermes", "hm-null")));
    assert!(!cwds.contains_key("ws-legacy-no-prev"));
    assert_eq!(cwds["ws-legacy-prev"], "/work/claude");
    assert!(!cwds.contains_key("ws-retired"));
}

fn titled(kind: &str, key: &str, text: &str) -> String {
    format!("{{\"type\":\"{kind}\",\"{key}\":\"{text}\",\"sessionId\":\"{CLAUDE_SESSION}\"}}\n")
}

/// A Claude chat is called by the name the user gave it, else by the one Claude wrote; empty
/// names count for nothing and the latest entry of each kind wins.
#[test]
fn a_claude_title_prefers_the_users_own_and_the_latest_entry() {
    let dir = tempfile::tempdir().unwrap();
    let auto = |text| titled("ai-title", "aiTitle", text);
    let custom = |text| titled("custom-title", "customTitle", text);
    let named = |text: &str, custom: bool| title::CliTitle {
        text: text.to_owned(),
        custom,
    };

    let write_to = |name: &str, text: String| {
        let file = dir.path().join(name);
        fs::write(&file, text).unwrap();
        title::claude(&file, &mut SessionFiles::default())
    };
    assert_eq!(write_to("none", "{\"type\":\"user\"}\n".to_owned()), None);
    assert_eq!(
        write_to("auto", [auto("first"), auto("second")].concat()),
        Some(named("second", false))
    );
    // A name the user gave wins over anything Claude wrote, before or after it.
    assert_eq!(
        write_to(
            "mine",
            [auto("a"), custom("mine"), auto("b"), custom("")].concat()
        ),
        Some(named("mine", true))
    );
    assert_eq!(
        write_to(
            "newer",
            [custom("mine"), custom("newer"), auto("b")].concat()
        ),
        Some(named("newer", true))
    );
}

/// A long transcript is read from its end, and from its start when the end has no user-given name.
#[test]
fn a_claude_title_far_from_the_end_is_still_found_at_the_start() {
    let dir = tempfile::tempdir().unwrap();
    let filler = format!("{{\"type\":\"user\",\"text\":\"{}\"}}\n", "x".repeat(1000));
    let body = filler.repeat(WINDOW as usize / filler.len() + 10);

    let early = dir.path().join("long-early.jsonl");
    fs::write(
        &early,
        [titled("ai-title", "aiTitle", "early"), body.clone()].concat(),
    )
    .unwrap();
    assert_eq!(
        title::claude(&early, &mut SessionFiles::default())
            .map(|t| t.text)
            .as_deref(),
        Some("early")
    );

    // The same title written again near the end is the one a tail read sees.
    let late = dir.path().join("long-late.jsonl");
    fs::write(
        &late,
        [
            titled("ai-title", "aiTitle", "early"),
            body.clone(),
            titled("ai-title", "aiTitle", "late"),
        ]
        .concat(),
    )
    .unwrap();
    assert_eq!(
        title::claude(&late, &mut SessionFiles::default())
            .map(|t| t.text)
            .as_deref(),
        Some("late")
    );

    // A tail ai-title must not mask a user-given custom-title in the opening window.
    let custom_then_auto = dir.path().join("long-custom-then-auto.jsonl");
    fs::write(
        &custom_then_auto,
        [
            titled("custom-title", "customTitle", "user named"),
            body,
            titled("ai-title", "aiTitle", "late auto"),
        ]
        .concat(),
    )
    .unwrap();
    assert_eq!(
        title::claude(&custom_then_auto, &mut SessionFiles::default()),
        Some(title::CliTitle {
            text: "user named".to_owned(),
            custom: true,
        })
    );
}

#[test]
fn codex_names_come_from_its_session_index_and_the_latest_line_wins() {
    let dir = tempfile::tempdir().unwrap();
    write(
        &dir.path().join("session_index.jsonl"),
        &format!(
            "{{\"id\":\"{CODEX_SESSION}\",\"thread_name\":\"old\"}}\n\
             {{\"id\":\"other\",\"thread_name\":\"x\"}}\n\
             broken line\n\
             {{\"id\":\"{CODEX_SESSION}\",\"thread_name\":\"renamed\"}}\n"
        ),
    );
    let homes = vec![PathBuf::from("/missing"), dir.path().to_owned()];
    assert_eq!(
        title::codex(&homes, CODEX_SESSION, &mut SessionFiles::default())
            .map(|t| (t.text, t.custom)),
        Some(("renamed".to_owned(), false))
    );
    assert_eq!(
        title::codex(&homes, "unknown", &mut SessionFiles::default()),
        None
    );
}

/// Each workspace gets its boss chat's CLI name: Claude's from the transcript, Codex's from the
/// index by the rollout's ID; a chat whose record is unreadable gets none.
#[test]
fn workspaces_are_titled_by_their_clis_names_for_the_chats() {
    let dir = tempfile::tempdir().unwrap();
    let (claude, codex) = (dir.path().join("claude"), dir.path().join("codex"));
    let connection = connection();
    let transcript = claude.join(format!("projects/p/{CLAUDE_SESSION}.jsonl"));
    write(&transcript, &titled("ai-title", "aiTitle", "Claude chat"));
    let rollout = codex.join(format!(
        "sessions/2026/11/19/rollout-2026-11-19T01-00-00-{CODEX_SESSION}.jsonl"
    ));
    write(
        &rollout,
        "{\"payload\":{\"originator\":\"codex_cli_rs\"}}\n",
    );
    write(
        &codex.join("session_index.jsonl"),
        &format!("{{\"id\":\"{CODEX_SESSION}\",\"thread_name\":\"Codex chat\"}}\n"),
    );
    let (claude_key, codex_key) = (
        boss_key("claude", CLAUDE_SESSION),
        boss_key("codex", CODEX_SESSION),
    );
    for (workspace, key, host) in [
        ("s-claude", &claude_key, "claude"),
        ("s-codex", &codex_key, "codex"),
    ] {
        connection
            .execute(
                "INSERT INTO workspaces VALUES (?1, ?2, ?3, NULL)",
                rusqlite::params![workspace, key, host],
            )
            .unwrap();
    }
    older_chat(
        &connection,
        "claude",
        "88888888-8888-8888-8888-888888888888",
    );
    let titles = BossApps::new().titles(&connection, || Homes {
        claude: vec![claude],
        codex: vec![codex],
        desktop: Vec::new(),
        other: Vec::new(),
    });
    let text = |workspace: &str| {
        titles
            .iter()
            .find(|(id, _)| id == workspace)
            .map(|(_, title)| title.text.as_str())
    };
    assert_eq!(text("s-claude"), Some("Claude chat"));
    assert_eq!(text("s-codex"), Some("Codex chat"));
    assert_eq!(titles.len(), 2);
}

/// Codex moves an archived chat's rollout away, but its index still names the chat.
#[test]
fn a_codex_chat_keeps_its_name_after_its_rollout_is_gone() {
    let dir = tempfile::tempdir().unwrap();
    let codex = dir.path().join("codex");
    let connection = connection();
    write(
        &codex.join("session_index.jsonl"),
        &format!("{{\"id\":\"{CODEX_SESSION}\",\"thread_name\":\"Codex chat\"}}\n"),
    );
    let gone = codex.join(format!(
        "sessions/2026/11/19/rollout-2026-11-19T01-00-00-{CODEX_SESSION}.jsonl"
    ));
    connection
        .execute(
            "INSERT INTO workspaces VALUES ('s-codex', ?1, 'codex', ?2)",
            rusqlite::params![boss_key("codex", CODEX_SESSION), gone.display().to_string()],
        )
        .unwrap();
    let titles = BossApps::new().titles(&connection, || Homes {
        codex: vec![codex],
        ..Homes::default()
    });
    assert_eq!(titles.len(), 1);
    assert_eq!(titles[0].1.text, "Codex chat");
}

/// Each other CLI's chat name is read from the session record a workspace saved.
#[test]
fn other_clis_name_their_chats_in_their_own_records() {
    let dir = tempfile::tempdir().unwrap();
    let at = |name: &str| dir.path().join(name);
    // CodeBuddy and WorkBuddy write Claude's title entries.
    write(
        &at("cb/projects/p/x.jsonl"),
        &titled("ai-title", "aiTitle", "Buddy auto"),
    );
    write(
        &at("wb/projects/p/y.jsonl"),
        &[
            titled("ai-title", "aiTitle", "a"),
            titled("custom-title", "customTitle", "WB mine"),
        ]
        .concat(),
    );
    // Grok: the title it generated, else the summary; the record is the chat history beside it.
    write(
        &at("grok/sessions/e/s1/summary.json"),
        "{\"info\":{\"id\":\"s1\",\"cwd\":\"/w\"},\"generated_title\":\"Grok title\",\"session_summary\":\"sum\"}",
    );
    write(&at("grok/sessions/e/s1/chat_history.jsonl"), "");
    write(
        &at("grok/sessions/e/s2/summary.json"),
        "{\"info\":{\"id\":\"s2\"},\"generated_title\":\"\",\"session_summary\":\"Only summary\"}",
    );
    write(&at("grok/sessions/e/s2/chat_history.jsonl"), "");
    // Pi: the name the user gave with /name, the latest one.
    write(
        &at("pi/sessions/p/2026_id.jsonl"),
        "{\"type\":\"session\",\"id\":\"id\",\"cwd\":\"/w\"}\n\
         {\"type\":\"session_info\",\"name\":\"old name\"}\n\
         {\"type\":\"message\",\"text\":\"session_info is not a name\"}\n\
         {\"type\":\"session_info\",\"name\":\"Pi name\"}\n",
    );
    // DeepSeek: the logged title event, in a zstd-packed session or a plain one.
    let events = "{\"type\":\"user/message\"}\n\
        {\"type\":\"session/title-llm-request\",\"data\":{}}\n\
        {\"type\":\"session/title\",\"seq\":13,\"data\":{\"title\":\"DeepSeek title\"}}\n";
    write(&at("dsh/sessions/e/session-1/session.v4.jsonl"), events);
    let packed_path = at("dsh/sessions/e/session-2/session.v4.jsonl.zstd");
    fs::create_dir_all(packed_path.parent().unwrap()).unwrap();
    fs::write(&packed_path, packed(events.as_bytes())).unwrap();

    let name = |host: &str, record: &str| {
        other::title_of(host, &at(record), &mut SessionFiles::default()).map(|t| (t.text, t.custom))
    };
    let some = |text: &str, custom| Some((text.to_owned(), custom));
    assert_eq!(
        name("codebuddy", "cb/projects/p/x.jsonl"),
        some("Buddy auto", false)
    );
    assert_eq!(
        name("workbuddy", "wb/projects/p/y.jsonl"),
        some("WB mine", true)
    );
    assert_eq!(
        name("grok", "grok/sessions/e/s1/chat_history.jsonl"),
        some("Grok title", false)
    );
    assert_eq!(
        name("grok", "grok/sessions/e/s2/chat_history.jsonl"),
        some("Only summary", false)
    );
    assert_eq!(
        name("pi", "pi/sessions/p/2026_id.jsonl"),
        some("Pi name", true)
    );
    assert_eq!(
        name("deepseek", "dsh/sessions/e/session-1/session.v4.jsonl"),
        some("DeepSeek title", false)
    );
    assert_eq!(
        name("deepseek", "dsh/sessions/e/session-2/session.v4.jsonl.zstd"),
        some("DeepSeek title", false)
    );
    // A record that is missing, or a CLI whose records are not read, has no name.
    assert_eq!(name("pi", "pi/missing.jsonl"), None);
    assert_eq!(name("zcode", "cb/projects/p/x.jsonl"), None);

    // And through the workspace's saved record.
    let connection = connection();
    for (workspace, host, record) in [
        ("w-grok", "grok", "grok/sessions/e/s1/chat_history.jsonl"),
        ("w-pi", "pi", "pi/sessions/p/2026_id.jsonl"),
        ("w-claude-only", "zcode", "cb/projects/p/x.jsonl"),
    ] {
        connection
            .execute(
                "INSERT INTO workspaces VALUES (?1, 'k', ?2, ?3)",
                rusqlite::params![workspace, host, at(record).display().to_string()],
            )
            .unwrap();
    }
    let titles = BossApps::new().titles(&connection, Homes::default);
    let ids: Vec<&str> = titles.iter().map(|(id, _)| id.as_str()).collect();
    assert_eq!(ids, ["w-grok", "w-pi"]);
}

#[test]
fn title_cache_throttles_rereads_of_growing_files_within_window() {
    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("growing.jsonl");
    fs::write(&file, "first\n").unwrap();

    let mut reads = 0usize;
    let first = title::cached_with(
        &file,
        &mut SessionFiles::default(),
        Duration::from_secs(60),
        |_, _| {
            reads += 1;
            Ok(Some(title::CliTitle {
                text: "v1".to_owned(),
                custom: false,
            }))
        },
    );
    assert_eq!(reads, 1);
    assert_eq!(first.as_ref().map(|t| t.text.as_str()), Some("v1"));

    // File grows within the throttle window: return cached value without re-reading.
    fs::write(&file, "first\nsecond line makes file longer\n").unwrap();
    let throttled = title::cached_with(
        &file,
        &mut SessionFiles::default(),
        Duration::from_secs(60),
        |_, _| {
            reads += 1;
            Ok(Some(title::CliTitle {
                text: "v2".to_owned(),
                custom: false,
            }))
        },
    );
    assert_eq!(reads, 1);
    assert_eq!(throttled.as_ref().map(|t| t.text.as_str()), Some("v1"));

    // Once the throttle window has elapsed, the changed file is read again.
    let refreshed = title::cached_with(
        &file,
        &mut SessionFiles::default(),
        Duration::ZERO,
        |_, _| {
            reads += 1;
            Ok(Some(title::CliTitle {
                text: "v2".to_owned(),
                custom: false,
            }))
        },
    );
    assert_eq!(reads, 2);
    assert_eq!(refreshed.as_ref().map(|t| t.text.as_str()), Some("v2"));
}

#[test]
fn grok_summary_titles_are_cached_and_throttled() {
    let dir = tempfile::tempdir().unwrap();
    let record = dir.path().join("grok/sessions/e/s1/chat_history.jsonl");
    let summary = dir.path().join("grok/sessions/e/s1/summary.json");
    write(&record, "");
    write(&summary, "{\"generated_title\":\"Grok initial\"}");

    assert_eq!(
        other::title_of("grok", &record, &mut SessionFiles::default())
            .map(|t| t.text)
            .as_deref(),
        Some("Grok initial")
    );

    // Updating summary.json immediately within the throttle window serves the cached title.
    write(
        &summary,
        "{\"generated_title\":\"Grok updated much longer title\"}",
    );
    assert_eq!(
        other::title_of("grok", &record, &mut SessionFiles::default())
            .map(|t| t.text)
            .as_deref(),
        Some("Grok initial")
    );
}

#[test]
fn antigravity_summaries_tolerate_nulls_read_uncheckpointed_wal_and_decode_windows_uris() {
    let dir = tempfile::tempdir().unwrap();
    let src_root = dir.path().join("src");
    fs::create_dir_all(&src_root).unwrap();
    let src_db = src_root.join("conversation_summaries.db");
    let conn = rusqlite::Connection::open(&src_db).unwrap();
    conn.execute_batch(
        "PRAGMA journal_mode=WAL;
         PRAGMA wal_autocheckpoint=0;
         CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY,
            title TEXT,
            workspace_uris TEXT,
            last_modified_time
        );",
    )
    .unwrap();
    conn.execute(
        "INSERT INTO conversation_summaries VALUES (?1, NULL, '[\"file:///work/null%20title\"]', NULL)",
        [CLAUDE_SESSION],
    )
    .unwrap();
    conn.execute_batch("PRAGMA wal_checkpoint(TRUNCATE);")
        .unwrap();

    // Write a new record that remains uncheckpointed in `-wal`, then copy `.db` and `-wal`
    // without `-shm` to verify standard read-only mode recovers `-wal` frames.
    conn.execute(
        "INSERT INTO conversation_summaries VALUES (?1, 'Wal new title', '[\"file:///work/wal\"]', 1763614627)",
        [CODEX_SESSION],
    )
    .unwrap();

    let root = dir.path().join("antigravity-cli");
    fs::create_dir_all(&root).unwrap();
    fs::copy(&src_db, root.join("conversation_summaries.db")).unwrap();
    fs::copy(
        src_root.join("conversation_summaries.db-wal"),
        root.join("conversation_summaries.db-wal"),
    )
    .unwrap();
    drop(conn);
    assert!(!root.join("conversation_summaries.db-shm").exists());

    assert_eq!(antigravity::title_for_id(&root, CLAUDE_SESSION), None);
    assert_eq!(
        antigravity::title_for_id(&root, CODEX_SESSION)
            .map(|t| t.text)
            .as_deref(),
        Some("Wal new title")
    );

    // URI decoding for both POSIX and Windows forms.
    assert_eq!(
        antigravity::decode_file_uri_for("file:///work/space%20one", false),
        Some(PathBuf::from("/work/space one"))
    );
    assert_eq!(
        antigravity::decode_file_uri_for("file://remote/work/a", false),
        None
    );
    assert_eq!(
        antigravity::decode_file_uri_for("file:///C:/Users/Tim/app", true),
        Some(PathBuf::from(r"C:\Users\Tim\app"))
    );
    assert_eq!(
        antigravity::decode_file_uri_for("file:///c%3A/Users/Tim", true),
        Some(PathBuf::from(r"C:\Users\Tim"))
    );
    assert_eq!(
        antigravity::decode_file_uri_for("file:///C:", true),
        Some(PathBuf::from(r"C:\"))
    );
    assert_eq!(
        antigravity::decode_file_uri_for("file://C:/Users/Tim/app", true),
        Some(PathBuf::from(r"C:\Users\Tim\app"))
    );
    assert_eq!(
        antigravity::decode_file_uri_for("file://C:", true),
        Some(PathBuf::from(r"C:\"))
    );
    assert_eq!(
        antigravity::decode_file_uri_for("file://file%20server/share/dir%201", true),
        Some(PathBuf::from(r"\\file server\share\dir 1"))
    );
}

#[test]
fn t3_antigravity_acp_records_provide_cwd_but_are_not_resumable_cli_or_desktop() {
    let dir = tempfile::tempdir().unwrap();
    let acp_root = dir
        .path()
        .join(".t3/userdata/providers/antigravity/ac0a3dfd/antigravity-acp");
    fs::create_dir_all(
        acp_root
            .join("brain")
            .join(CODEX_SESSION)
            .join(".system_generated/logs"),
    )
    .unwrap();
    let transcript = acp_root
        .join("brain")
        .join(CODEX_SESSION)
        .join(".system_generated/logs/transcript_full.jsonl");
    write(&transcript, "{}\n");
    let db = acp_root.join("conversation_summaries.db");
    let conn = rusqlite::Connection::open(&db).unwrap();
    conn.execute_batch(
        "CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY,
            title TEXT,
            workspace_uris TEXT,
            last_modified_time TEXT
        );",
    )
    .unwrap();
    let (uri_proj, expected_proj, uri_key, expected_key) = if cfg!(windows) {
        (
            r#"["file:///C:/work/t3-proj"]"#,
            r"C:\work\t3-proj",
            r#"["file:///C:/work/t3-key"]"#,
            r"C:\work\t3-key",
        )
    } else {
        (
            r#"["file:///work/t3-proj"]"#,
            "/work/t3-proj",
            r#"["file:///work/t3-key"]"#,
            "/work/t3-key",
        )
    };
    conn.execute(
        "INSERT INTO conversation_summaries VALUES (?1, 'T3 chat', ?2, '2026-11-24T10:00:00Z')",
        [CODEX_SESSION, uri_proj],
    )
    .unwrap();
    conn.execute(
        "INSERT INTO conversation_summaries VALUES (?1, 'T3 key-only', ?2, '2026-11-24T10:00:00Z')",
        [CLAUDE_SESSION, uri_key],
    )
    .unwrap();
    drop(conn);

    let key_with_file = boss_key("antigravity", CODEX_SESSION);
    let key_only = boss_key("antigravity", CLAUDE_SESSION);
    let homes = Homes {
        other: vec![("antigravity-acp".to_owned(), acp_root.clone())],
        ..Homes::default()
    };

    // Never resumable via AgentNave's embedded CLI terminal, nor mislabeled as desktop.
    assert_eq!(
        native_session_in(&homes, "antigravity", &key_with_file, Some(&transcript)),
        None
    );
    assert_eq!(
        native_session_in(&homes, "antigravity", &key_only, None),
        None
    );

    let ws_db = rusqlite::Connection::open_in_memory().unwrap();
    ws_db
        .execute_batch(
            "CREATE TABLE workspaces (
                id TEXT PRIMARY KEY,
                origin TEXT,
                owner TEXT,
                owner_host TEXT,
                owner_file TEXT,
                previous_host TEXT,
                previous_file TEXT
            );
            CREATE TABLE conversations (
                manager_session TEXT,
                host TEXT
            );",
        )
        .unwrap();
    ws_db
        .execute(
            "INSERT INTO workspaces VALUES ('ws-file', ?1, ?1, 'antigravity', ?2, NULL, NULL)",
            rusqlite::params![&key_with_file, transcript.to_string_lossy().as_ref()],
        )
        .unwrap();
    ws_db
        .execute(
            "INSERT INTO workspaces VALUES ('ws-key', ?1, ?1, 'antigravity', NULL, NULL, NULL)",
            rusqlite::params![&key_only],
        )
        .unwrap();

    let apps = BossApps::new();
    assert!(apps.of(&ws_db, || homes.clone()).is_empty());
    let cwds = apps.cwds(&ws_db, || homes.clone());
    assert_eq!(cwds.get("ws-file").map(String::as_str), Some(expected_proj));
    assert_eq!(cwds.get("ws-key").map(String::as_str), Some(expected_key));
}

#[test]
fn boss_efforts_read_real_levels_from_claude_codex_and_pi_transcripts() {
    let dir = tempfile::tempdir().unwrap();
    let claude = dir
        .path()
        .join(format!("claude/projects/p/{CLAUDE_SESSION}.jsonl"));
    write(
        &claude,
        concat!(
            r#"{"type":"assistant","effort":"high","message":{"model":"claude-opus-4-6"}}"#,
            "\n",
            r#"{"type":"assistant","isSidechain":true,"effort":"low","message":{"model":"claude-haiku"}}"#,
            "\n",
        ),
    );
    let codex = dir.path().join(format!(
        "codex/sessions/2026/01/01/rollout-1-{CODEX_SESSION}.jsonl"
    ));
    write(
        &codex,
        r#"{"type":"turn_context","payload":{"model":"gpt-5.4","effort":"xhigh"}}"#,
    );
    let pi = dir
        .path()
        .join(format!("pi/sessions/p/2026-01-01_{CLAUDE_SESSION}.jsonl"));
    write(
        &pi,
        r#"{"type":"message","message":{"role":"assistant","model":"gemini-helium","thinkingLevel":"medium"}}"#,
    );
    let no_effort = dir
        .path()
        .join("claude/projects/p/01a14d5a-d23d-7263-b50d-ca6b5ac429ee.jsonl");
    write(
        &no_effort,
        r#"{"type":"assistant","message":{"model":"claude-sonnet-4-6"}}"#,
    );

    let ws_db = rusqlite::Connection::open_in_memory().unwrap();
    ws_db
        .execute_batch(
            "CREATE TABLE workspaces (
                id TEXT PRIMARY KEY,
                origin TEXT,
                owner TEXT,
                owner_host TEXT,
                owner_file TEXT,
                previous_host TEXT,
                previous_file TEXT
            );
            CREATE TABLE conversations (
                manager_session TEXT,
                host TEXT
            );",
        )
        .unwrap();
    for (ws, host, file) in [
        ("ws-claude", "claude", &claude),
        ("ws-codex", "codex", &codex),
        ("ws-pi", "pi", &pi),
        ("ws-none", "claude", &no_effort),
    ] {
        ws_db
            .execute(
                "INSERT INTO workspaces VALUES (?1, ?1, ?1, ?2, ?3, NULL, NULL)",
                rusqlite::params![ws, host, file.to_string_lossy().as_ref()],
            )
            .unwrap();
    }

    let (rows, ok) = BossRows::load(&ws_db);
    assert!(ok);
    let apps = BossApps::new();
    let (_, _, _, efforts) = apps.route_data_from(&rows, Homes::default);
    assert_eq!(efforts.get("ws-claude").map(String::as_str), Some("high"));
    assert_eq!(efforts.get("ws-codex").map(String::as_str), Some("xhigh"));
    assert_eq!(efforts.get("ws-pi").map(String::as_str), Some("medium"));
    assert_eq!(efforts.get("ws-none"), None);
}

#[test]
fn boss_efforts_never_leak_previous_pi_owner_after_handoff() {
    let dir = tempfile::tempdir().unwrap();
    let pi_old = dir
        .path()
        .join(format!("pi/sessions/p/2026-01-01_{CLAUDE_SESSION}.jsonl"));
    write(
        &pi_old,
        r#"{"type":"message","message":{"role":"assistant","model":"gemini-helium","thinkingLevel":"medium"}}"#,
    );
    let claude_new = dir
        .path()
        .join("claude/projects/p/01a14d5a-d23d-7263-b50d-ca6b5ac429ee.jsonl");
    write(
        &claude_new,
        r#"{"type":"assistant","message":{"model":"claude-haiku-4-5"}}"#,
    );
    let pi_key = boss_key("pi", CLAUDE_SESSION);
    let pi_home = dir.path().join("pi");

    let ws_db = rusqlite::Connection::open_in_memory().unwrap();
    ws_db
        .execute_batch(
            "CREATE TABLE workspaces (
                id TEXT PRIMARY KEY,
                origin TEXT,
                owner TEXT,
                owner_host TEXT,
                owner_file TEXT,
                previous_host TEXT,
                previous_file TEXT
            );
            CREATE TABLE conversations (
                manager_session TEXT,
                host TEXT
            );",
        )
        .unwrap();
    // Handed off from Pi (with medium effort) to Claude (no effort recorded) and to Grok (no effort).
    ws_db
        .execute(
            "INSERT INTO workspaces VALUES ('ws-ho-claude', ?1, 'new-claude', 'claude', ?2, 'pi', ?3)",
            rusqlite::params![
                &pi_key,
                claude_new.to_string_lossy().as_ref(),
                pi_old.to_string_lossy().as_ref()
            ],
        )
        .unwrap();
    ws_db
        .execute(
            "INSERT INTO workspaces VALUES ('ws-ho-grok', ?1, 'new-grok', 'grok', NULL, 'pi', ?2)",
            rusqlite::params![&pi_key, pi_old.to_string_lossy().as_ref()],
        )
        .unwrap();
    // Current owner is Pi without saved owner_file: should still resolve by owner key.
    ws_db
        .execute(
            "INSERT INTO workspaces VALUES ('ws-pi-key', ?1, ?1, 'pi', NULL, NULL, NULL)",
            rusqlite::params![&pi_key],
        )
        .unwrap();

    let homes = Homes {
        other: vec![("pi".to_owned(), pi_home)],
        ..Homes::default()
    };
    let (rows, ok) = BossRows::load(&ws_db);
    assert!(ok);
    let apps = BossApps::new();
    let (_, _, _, efforts) = apps.route_data_from(&rows, || homes.clone());
    assert_eq!(efforts.get("ws-ho-claude"), None);
    assert_eq!(efforts.get("ws-ho-grok"), None);
    assert_eq!(efforts.get("ws-pi-key").map(String::as_str), Some("medium"));
}

#[test]
fn codex_effort_survives_long_turns_beyond_tail_window_and_clears_on_explicit_none() {
    use std::io::Write;
    let dir = tempfile::tempdir().unwrap();
    let codex = dir.path().join(format!(
        "codex/sessions/2026/01/01/rollout-long-{CODEX_SESSION}.jsonl"
    ));
    let pad = format!(
        "{{\"type\":\"response_item\",\"payload\":\"{}\"}}\n",
        "x".repeat(4096)
    );
    let mut initial = String::from(
        "{\"type\":\"turn_context\",\"payload\":{\"model\":\"gpt-5.4\",\"effort\":\"xhigh\"}}\n",
    );
    // Push turn_context ~320 KiB behind EOF (beyond single 256 KiB WINDOW).
    for _ in 0..80 {
        initial.push_str(&pad);
    }
    write(&codex, &initial);

    // Cold read steps back across bounded chunks and finds xhigh.
    assert_eq!(
        effort::codex(&codex, &mut SessionFiles::default()).as_deref(),
        Some("xhigh")
    );

    // Growing file appends another ~320 KiB of tool output without a new turn_context:
    // warm tail scan misses turn_context and retains cached xhigh instead of clearing.
    effort::expire_cache_for_test(&codex);
    {
        let mut f = fs::OpenOptions::new().append(true).open(&codex).unwrap();
        for _ in 0..80 {
            f.write_all(pad.as_bytes()).unwrap();
        }
    }
    assert_eq!(
        effort::codex(&codex, &mut SessionFiles::default()).as_deref(),
        Some("xhigh")
    );

    // Growing file appends a new `low` turn_context followed by >256 KiB of tool output in one
    // burst: bounded scan back to previous `len` catches the new effort instead of staying stuck.
    effort::expire_cache_for_test(&codex);
    {
        let mut f = fs::OpenOptions::new().append(true).open(&codex).unwrap();
        writeln!(
            f,
            "{{\"type\":\"turn_context\",\"payload\":{{\"model\":\"gpt-5.4\",\"effort\":\"low\"}}}}"
        )
        .unwrap();
        for _ in 0..80 {
            f.write_all(pad.as_bytes()).unwrap();
        }
    }
    assert_eq!(
        effort::codex(&codex, &mut SessionFiles::default()).as_deref(),
        Some("low")
    );

    // Explicit new turn_context with no effort field clears the cached effort.
    effort::expire_cache_for_test(&codex);
    {
        let mut f = fs::OpenOptions::new().append(true).open(&codex).unwrap();
        writeln!(
            f,
            "{{\"type\":\"turn_context\",\"payload\":{{\"model\":\"gpt-5.4\"}}}}"
        )
        .unwrap();
    }
    assert_eq!(effort::codex(&codex, &mut SessionFiles::default()), None);
}
