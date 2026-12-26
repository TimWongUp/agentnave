use super::*;
use std::time::Instant;

fn fake_uuid(seed: usize) -> String {
    format!(
        "{:08x}-{:04x}-4{:03x}-8{:03x}-{:012x}",
        seed,
        (seed * 31) & 0xffff,
        (seed * 17) & 0x0fff,
        (seed * 13) & 0x0fff,
        (seed as u64).wrapping_mul(2654435761) & 0xffffffffffff,
    )
}

fn synthetic_view_json(
    conv_id: &str,
    group_id: &str,
    host: &str,
    cwd: &str,
    pad_bytes: usize,
) -> String {
    let pad = "x".repeat(pad_bytes);
    json!({
        "version": 1,
        "summary": {
            "id": conv_id,
            "title": format!("Synthetic task {conv_id}"),
            "mode": "task",
            "host": host,
            "manager_session": group_id,
            "status": "succeeded",
            "updated": "2026-12-20T10:00:00+08:00",
        },
        "director": {
            "mode": "task",
            "status": "succeeded",
            "created": "2026-12-20T09:50:00+08:00",
            "cwd": cwd,
            "tasks": [
                {
                    "id": format!("t-{conv_id}-1"),
                    "role": "coder",
                    "provider": "claude",
                    "model": "claude-sonnet-4-5",
                    "status": "succeeded",
                    "cwd": cwd,
                    "time": "2026-12-20T09:50:01+08:00",
                    "finished": "2026-12-20T09:55:00+08:00",
                    "prompt": format!("Implement task {conv_id}"),
                    "output": pad,
                }
            ],
            "messages": [],
        }
    })
    .to_string()
}

/// Real-machine scale fixture: 2,424 views (~22 MB body), 467 workspaces (antigravity 113,
/// claude 188 w/ 17 missing owner_file, codex 84 w/ 12 missing, workbuddy 53, grok 15, pi 14),
/// 915 claude transcripts across 290 dirs, 800 codex + 248 archived, 1,524 grok summary.json,
/// 135 Claude Desktop local_*.json.
fn build_realistic_fixture() -> (tempfile::TempDir, Reader, String, u64, usize) {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    fs::create_dir_all(&root).unwrap();
    let workspace_dir = temp.path().join("repo");
    fs::create_dir_all(workspace_dir.join(".git")).unwrap();
    let cwd_str = workspace_dir.to_string_lossy().into_owned();

    let claude_home = temp.path().join("claude_home");
    let codex_home = temp.path().join("codex_home");
    let desktop_dir = temp.path().join("claude_desktop");
    let grok_home = temp.path().join("grok_home");
    let agy_home = temp.path().join("agy_home");
    let wb_home = temp.path().join("wb_home");
    let pi_home = temp.path().join("pi_home");
    for d in [
        &claude_home,
        &codex_home,
        &desktop_dir,
        &grok_home,
        &agy_home,
        &wb_home,
        &pi_home,
    ] {
        fs::create_dir_all(d).unwrap();
    }

    let mut total_session_files = 0usize;

    // 1) Claude transcripts: 915 files across 290 project directories
    let mut claude_sessions = Vec::new();
    for p in 0..290 {
        let proj = claude_home.join("projects").join(format!("proj-{p:03}"));
        fs::create_dir_all(&proj).unwrap();
        let count = if p < 45 { 4 } else { 3 }; // 45*4 + 245*3 = 915
        for _ in 0..count {
            let idx = claude_sessions.len();
            let uuid = fake_uuid(10_000 + idx);
            let path = proj.join(format!("{uuid}.jsonl"));
            let line = format!(
                "{{\"type\":\"user\",\"entrypoint\":\"cli\",\"cwd\":{cwd}}}\n{{\"type\":\"ai-title\",\"aiTitle\":\"Claude Session {idx}\"}}\n",
                cwd = serde_json::to_string(&cwd_str).unwrap()
            );
            fs::write(&path, line).unwrap();
            claude_sessions.push((uuid, path));
            total_session_files += 1;
        }
    }

    // 2) Codex rollouts: 800 active across 25 days + 248 archived
    let mut codex_sessions = Vec::new();
    let mut codex_index = String::new();
    for d in 1..=25 {
        let day_dir = codex_home.join(format!("sessions/2026/12/{d:02}"));
        fs::create_dir_all(&day_dir).unwrap();
        for f in 0..32 {
            let idx = (d - 1) * 32 + f;
            let uuid = fake_uuid(20_000 + idx);
            let path = day_dir.join(format!("rollout-2026-12-{d:02}T10-00-00-{uuid}.jsonl"));
            let line = format!(
                "{{\"originator\":\"codex_cli_rs\",\"cwd\":{cwd}}}\n",
                cwd = serde_json::to_string(&cwd_str).unwrap()
            );
            fs::write(&path, line).unwrap();
            codex_index.push_str(&format!(
                "{{\"id\":\"{uuid}\",\"thread_name\":\"Codex Thread {idx}\"}}\n"
            ));
            codex_sessions.push((uuid, path));
            total_session_files += 1;
        }
    }
    let arch_dir = codex_home.join("archived_sessions");
    fs::create_dir_all(&arch_dir).unwrap();
    for i in 0..248 {
        let uuid = fake_uuid(25_000 + i);
        let path = arch_dir.join(format!("rollout-2026-11-01T10-00-00-{uuid}.jsonl"));
        fs::write(
            &path,
            format!(
                "{{\"originator\":\"codex_cli_rs\",\"cwd\":{cwd}}}\n",
                cwd = serde_json::to_string(&cwd_str).unwrap()
            ),
        )
        .unwrap();
        total_session_files += 1;
    }
    fs::write(codex_home.join("session_index.jsonl"), codex_index).unwrap();

    // 3) Claude Desktop local_*.json: 135 files (~3 KB each)
    let desktop_acct = desktop_dir.join("claude-code-sessions/org1/acct1");
    fs::create_dir_all(&desktop_acct).unwrap();
    for i in 0..135 {
        let uuid = fake_uuid(30_000 + i);
        let path = desktop_acct.join(format!("local_{uuid}.json"));
        let body = json!({
            "sessionId": format!("local_{uuid}"),
            "cliSessionId": uuid,
            "originCwd": cwd_str,
            "padding": "p".repeat(2500),
        });
        fs::write(&path, body.to_string()).unwrap();
        total_session_files += 1;
    }

    // 4) Grok summary.json: 1,524 files across 12 month folders
    let mut grok_sessions = Vec::new();
    for i in 0..1524 {
        let uuid = fake_uuid(40_000 + i);
        let month = (i % 12) + 1;
        let dir = grok_home
            .join(format!("sessions/2026-{month:02}"))
            .join(&uuid);
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("summary.json");
        let body = json!({
            "generated_title": format!("Grok Chat {i}"),
            "info": { "cwd": cwd_str }
        });
        fs::write(&path, body.to_string()).unwrap();
        if grok_sessions.len() < 20 {
            grok_sessions.push((uuid, path));
        }
        total_session_files += 1;
    }

    // 5) Antigravity summaries DB (150 rows) + 113 conversations/*.db + 113 brain/*
    let agy_db_path = agy_home.join("conversation_summaries.db");
    let agy_conn = rusqlite::Connection::open(&agy_db_path).unwrap();
    agy_conn
        .execute_batch(
            "CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT, workspace_uris TEXT);",
        )
        .unwrap();
    let agy_convs = agy_home.join("conversations");
    let agy_brain = agy_home.join("brain");
    fs::create_dir_all(&agy_convs).unwrap();
    fs::create_dir_all(&agy_brain).unwrap();
    let mut agy_sessions = Vec::new();
    let uri = if cfg!(windows) {
        format!("file:///{}", cwd_str.replace('\\', "/"))
    } else {
        format!("file://{cwd_str}")
    };
    let uris_json = json!([uri]).to_string();
    for i in 0..150 {
        let uuid = fake_uuid(50_000 + i);
        agy_conn
            .execute(
                "INSERT INTO conversation_summaries (conversation_id, title, workspace_uris) VALUES (?1, ?2, ?3)",
                rusqlite::params![uuid, format!("Agy Chat {i}"), uris_json],
            )
            .unwrap();
        if i < 113 {
            let db_file = agy_convs.join(format!("{uuid}.db"));
            fs::write(&db_file, b"").unwrap();
            let b_dir = agy_brain.join(&uuid);
            fs::create_dir_all(&b_dir).unwrap();
            agy_sessions.push((uuid, db_file));
        }
    }
    drop(agy_conn);

    // 6) WorkBuddy (53) + Pi (14)
    let wb_proj = wb_home.join("projects/wb-1");
    fs::create_dir_all(&wb_proj).unwrap();
    let mut wb_sessions = Vec::new();
    for i in 0..53 {
        let uuid = fake_uuid(60_000 + i);
        let path = wb_proj.join(format!("{uuid}.jsonl"));
        fs::write(
            &path,
            format!(
                "{{\"type\":\"user\",\"cwd\":{}}}\n",
                serde_json::to_string(&cwd_str).unwrap()
            ),
        )
        .unwrap();
        wb_sessions.push((uuid, path));
    }

    // 7) Build agentnave.db (2,424 views, ~22 MB body, 467 workspaces)
    let conn = crate::db::create(&root);
    let tx = conn.unchecked_transaction().unwrap();
    let mut groups: Vec<(String, &'static str, Option<String>)> = Vec::new();

    // 188 claude: 171 with owner_file, 12 without (found), 5 missing (triggers 15s TTL)
    for (i, (uuid, path)) in claude_sessions.iter().enumerate().take(188) {
        let key = if i < 183 {
            boss_app::boss_key("claude", uuid)
        } else {
            boss_app::boss_key("claude", &fake_uuid(90_000 + i))
        };
        let file = (i < 171).then(|| path.to_string_lossy().into_owned());
        groups.push((key, "claude", file));
    }
    // 84 codex: 72 with owner_file, 8 without (found), 4 missing
    for (i, (uuid, path)) in codex_sessions.iter().enumerate().take(84) {
        let key = if i < 80 {
            boss_app::boss_key("codex", uuid)
        } else {
            boss_app::boss_key("codex", &fake_uuid(91_000 + i))
        };
        let file = (i < 72).then(|| path.to_string_lossy().into_owned());
        groups.push((key, "codex", file));
    }
    // 113 antigravity: 100 with owner_file, 8 without (found), 5 missing
    for (i, (uuid, path)) in agy_sessions.iter().enumerate().take(113) {
        let key = if i < 108 {
            boss_app::boss_key("antigravity", uuid)
        } else {
            boss_app::boss_key("antigravity", &fake_uuid(92_000 + i))
        };
        let file = (i < 100).then(|| path.to_string_lossy().into_owned());
        groups.push((key, "antigravity", file));
    }
    // 53 workbuddy
    for (uuid, path) in &wb_sessions {
        groups.push((
            boss_app::boss_key("workbuddy", uuid),
            "workbuddy",
            Some(path.to_string_lossy().into_owned()),
        ));
    }
    // 15 grok: 10 with owner_file, 5 without
    for (i, (uuid, path)) in grok_sessions.iter().enumerate().take(15) {
        let key = boss_app::boss_key("grok", uuid);
        let file = (i < 10).then(|| path.to_string_lossy().into_owned());
        groups.push((key, "grok", file));
    }
    // 14 pi (total 467)
    for i in 0..14 {
        groups.push((boss_app::boss_key("pi", &fake_uuid(93_000 + i)), "pi", None));
    }
    assert_eq!(groups.len(), 467);

    for (key, host, file) in &groups {
        tx.execute(
            "INSERT INTO workspaces (id, owner, owner_host, owner_file, origin) VALUES (?1, ?1, ?2, ?3, ?1)",
            rusqlite::params![key, host, file],
        )
        .unwrap();
    }

    for c in 0..2424 {
        let (group_id, host, _) = &groups[c % groups.len()];
        let conv_id = format!("conv-{c:04}");
        tx.execute(
            "INSERT INTO conversations (id, kind, title, created, host, host_source, manager_session, cwd, review, isolated, seats, sessions, rev) \
             VALUES (?1, 'task', ?2, '2026-12-20T09:50:00+08:00', ?3, 'env', ?4, ?5, 0, 0, '[]', '{}', 1)",
            rusqlite::params![conv_id, format!("Conv {c}"), host, group_id, cwd_str],
        )
        .unwrap();
        let body = synthetic_view_json(&conv_id, group_id, host, &cwd_str, 8700);
        tx.execute(
            "INSERT INTO views (conversation_id, rev, written_ms, body) VALUES (?1, 1, 1766200000000, ?2)",
            rusqlite::params![conv_id, body],
        )
        .unwrap();
    }
    tx.commit().unwrap();
    let _ = conn.pragma_update(None, "wal_checkpoint", "TRUNCATE");
    drop(conn);

    let db_bytes = fs::metadata(crate::db::path(&root)).unwrap().len();
    let selected = groups[0].0.clone();

    let reader = Reader::new(root);
    *reader.boss_homes.lock().unwrap() = boss_app::Homes {
        claude: vec![claude_home],
        codex: vec![codex_home],
        desktop: vec![desktop_dir],
        other: vec![
            ("grok".to_owned(), grok_home),
            ("antigravity".to_owned(), agy_home),
            ("workbuddy".to_owned(), wb_home),
            ("pi".to_owned(), pi_home),
        ],
    };

    (temp, reader, selected, db_bytes, total_session_files)
}

#[test]
#[ignore = "manual benchmark: run with --release -- --ignored --nocapture"]
fn benchmark_idle_data_scan_realistic() {
    let (_temp, reader, selected, db_bytes, files) = build_realistic_fixture();
    let chat_path = format!("/app/chats/{selected}");

    // Wait >2s so fixture mtimes represent an idle system.
    std::thread::sleep(Duration::from_millis(2200));

    let median_range = |mut vals: Vec<f64>| -> (f64, f64, f64) {
        vals.sort_by(|a, b| a.total_cmp(b));
        (vals[vals.len() / 2], vals[0], vals[vals.len() - 1])
    };

    let run_5x = |label: &str| {
        // Warm up
        for _ in 0..3 {
            let _ = reader.overview();
            let _ = reader.alert_observations();
            let _ = reader.request("GET", "/app/chats", None, &[]);
            let _ = reader.request("GET", &chat_path, None, &[]);
        }
        let mut ov_v = Vec::new();
        let mut al_v = Vec::new();
        let mut ch_v = Vec::new();
        let mut dt_v = Vec::new();
        let mut ttl_v = Vec::new();
        let mut hid_v = Vec::new();
        let mut opn_v = Vec::new();
        let iters = 15;
        let measure = |f: &dyn Fn()| -> f64 {
            let start = Instant::now();
            for _ in 0..iters {
                f();
            }
            start.elapsed().as_secs_f64() * 1000.0 / (iters as f64)
        };
        for _ in 0..5 {
            let ov = measure(&|| {
                let _ = reader.overview();
            });
            let al = measure(&|| {
                let _ = reader.alert_observations();
            });
            let ch = measure(&|| {
                let resp = reader.request("GET", "/app/chats", None, &[]);
                assert_eq!(resp.status, 200);
            });
            let dt = measure(&|| {
                let resp = reader.request("GET", &chat_path, None, &[]);
                assert_eq!(resp.status, 200);
            });
            let start = Instant::now();
            for _ in 0..4 {
                reader.boss_apps.clear_searched_for_test();
                let resp = reader.request("GET", "/app/chats", None, &[]);
                assert_eq!(resp.status, 200);
            }
            let ttl = start.elapsed().as_secs_f64() * 1000.0 / 4.0;
            let hid = (ov * 30.0 + al * 30.0) / 1000.0;
            let opn = hid + (ch * 36.0 + ttl * 4.0 + dt * 40.0) / 1000.0;
            ov_v.push(ov);
            al_v.push(al);
            ch_v.push(ch);
            dt_v.push(dt);
            ttl_v.push(ttl);
            hid_v.push(hid);
            opn_v.push(opn);
        }
        let (ov_m, _, _) = median_range(ov_v);
        let (al_m, _, _) = median_range(al_v);
        let (ch_m, _, _) = median_range(ch_v);
        let (dt_m, _, _) = median_range(dt_v);
        let (ttl_m, ttl_lo, ttl_hi) = median_range(ttl_v);
        let (hid_m, hid_lo, hid_hi) = median_range(hid_v);
        let (opn_m, opn_lo, opn_hi) = median_range(opn_v);
        println!(
            "{label:<24} | ov={ov_m:4.2}ms al={al_m:4.2}ms chats={ch_m:4.2}ms det={dt_m:4.2}ms ttl={ttl_m:5.2}ms [{ttl_lo:.2}..{ttl_hi:.2}] | hidden={hid_m:.3}s/m [{hid_lo:.3}..{hid_hi:.3}] ({:4.2}%) | open={opn_m:.3}s/m [{opn_lo:.3}..{opn_hi:.3}] ({:4.2}%)",
            hid_m / 60.0 * 100.0,
            opn_m / 60.0 * 100.0,
        );
    };

    println!(
        "\n=== Real-Scale 5x Median Benchmark (DB {:.1} MB, 2424 views, 467 ws, {files} files, 4x/min 15s TTL) ===",
        db_bytes as f64 / (1024.0 * 1024.0),
    );
    run_5x("FINAL");
}

#[test]
#[ignore = "manual profiler: run with --release -- --ignored --nocapture"]
fn profile_route_hit_breakdown() {
    let (_temp, reader, selected, _db_bytes, _files) = build_realistic_fixture();
    let chat_path = format!("/app/chats/{selected}");
    std::thread::sleep(Duration::from_millis(2200));

    // Warm up
    let _ = reader.request("GET", "/app/chats", None, &[]);
    let _ = reader.request("GET", &chat_path, None, &[]);

    let iters = 20;
    let avg = |f: &dyn Fn()| -> f64 {
        let t = Instant::now();
        for _ in 0..iters {
            f();
        }
        t.elapsed().as_secs_f64() * 1000.0 / (iters as f64)
    };

    let scan = reader.scan_snapshot(true);
    let homes = reader.boss_homes();
    let t_scan = avg(&|| {
        let _ = reader.scan_snapshot(true);
    });
    let t_route_data = avg(&|| {
        let _ = reader
            .boss_apps
            .route_data_from(&scan.boss_rows, || reader.boss_homes());
    });
    let t_apps_only = avg(&|| {
        let conn = crate::db::read(&reader.root).unwrap().unwrap();
        let _ = reader.boss_apps.of(&conn, || homes.clone());
    });
    let t_titles_only = avg(&|| {
        let conn = crate::db::read(&reader.root).unwrap().unwrap();
        let _ = reader.boss_apps.titles(&conn, || homes.clone());
    });
    let t_cwds_only = avg(&|| {
        let conn = crate::db::read(&reader.root).unwrap().unwrap();
        let _ = reader.boss_apps.cwds(&conn, || homes.clone());
    });
    let (_, _, boss_cwds, _) = reader
        .boss_apps
        .route_data_from(&scan.boss_rows, || homes.clone());
    let t_origins = avg(&|| {
        let _ = crate::stage::origin_cwds_with_fallback(
            &scan.origin_chats,
            &scan.origin_fallback,
            &scan.handoff_map,
            &boss_cwds,
        );
    });
    let origins = crate::stage::origin_cwds_with_fallback(
        &scan.origin_chats,
        &scan.origin_fallback,
        &scan.handoff_map,
        &boss_cwds,
    );
    let t_projects = avg(&|| {
        let _ = crate::projects::lookup(&origins, scan.complete);
    });
    let t_misc = avg(&|| {
        let _ = crate::settings::office_desk_limit(&reader.root);
        let _ = crate::accounts::Names::read(&reader.root);
        let _ = crate::manage::renamed_titles(&reader.projects_dir);
        let _ = crate::isolated::read(&reader.root);
        let _ = crate::projects::manual::list(&reader.projects_dir);
        let _ = crate::projects::sidebar::load(&reader.projects_dir);
    });
    let t_sources = avg(&|| {
        let _s: Vec<_> = scan
            .visible_snapshots
            .iter()
            .map(crate::stage::source_key)
            .collect();
        let _v: Vec<_> = scan
            .visible_snapshots
            .iter()
            .map(|s| s.view.clone())
            .collect();
    });
    let t_chats_total = avg(&|| {
        let resp = reader.request("GET", "/app/chats", None, &[]);
        assert_eq!(resp.status, 200);
    });
    let t_detail_total = avg(&|| {
        let resp = reader.request("GET", &chat_path, None, &[]);
        assert_eq!(resp.status, 200);
    });

    println!(
        "\n=== Route Hit Stage Breakdown (ms/call, 2424 views, 467 ws) ===\n\
         GET /app/chats total : {t_chats_total:6.2} ms\n\
         GET /app/chats/id    : {t_detail_total:6.2} ms\n\
         ----------------------------------------------\n\
         1. scan_snapshot     : {t_scan:6.2} ms\n\
         2. route_data_from   : {t_route_data:6.2} ms\n\
            (ref: of={t_apps_only:.2}ms, titles={t_titles_only:.2}ms, cwds={t_cwds_only:.2}ms)\n\
         3. origins_fallback  : {t_origins:6.2} ms\n\
         4. projects::lookup  : {t_projects:6.2} ms\n\
         5. misc reads        : {t_misc:6.2} ms\n\
         6. source_key+views  : {t_sources:6.2} ms\n"
    );
}

fn reset_scan_counters() {
    DB_SCAN_COUNT.with(|c| c.set(0));
    boss_app::SWEEP_COUNT.with(|c| c.set(0));
}

fn small_view(
    conv_id: &str,
    group_id: &str,
    host: &str,
    status: &str,
    title: &str,
    cwd: &str,
) -> Value {
    json!({
        "version": 1,
        "summary": {
            "id": conv_id,
            "title": title,
            "mode": "task",
            "host": host,
            "manager_session": group_id,
            "status": status,
            "updated": "2026-12-20T10:00:00+08:00",
        },
        "director": {
            "mode": "task",
            "status": status,
            "created": "2026-12-20T09:50:00+08:00",
            "cwd": cwd,
            "tasks": [
                {
                    "id": format!("t-{conv_id}-1"),
                    "role": "coder",
                    "provider": "claude",
                    "model": "claude-sonnet-4-5",
                    "status": status,
                    "cwd": cwd,
                    "time": "2026-12-20T09:50:01+08:00",
                    "finished": "2026-12-20T09:55:00+08:00",
                    "prompt": title,
                    "output": "done",
                }
            ],
            "messages": [],
        }
    })
}

fn put_view_row(
    conn: &rusqlite::Connection,
    conv_id: &str,
    group_id: &str,
    host: &str,
    status: &str,
    title: &str,
    cwd: &str,
) {
    conn.execute(
        "INSERT INTO conversations (id, kind, title, created, host, host_source, manager_session, cwd, review, isolated, seats, sessions, rev) \
         VALUES (?1, 'task', ?2, '2026-12-20T09:50:00+08:00', ?3, 'env', ?4, ?5, 0, 0, '[]', '{}', 1) \
         ON CONFLICT (id) DO UPDATE SET title = excluded.title, rev = rev + 1",
        rusqlite::params![conv_id, title, host, group_id, cwd],
    )
    .unwrap();
    let body = small_view(conv_id, group_id, host, status, title, cwd).to_string();
    conn.execute(
        "INSERT INTO views (conversation_id, rev, written_ms, body) VALUES (?1, 1, 1766200000000, ?2) \
         ON CONFLICT (conversation_id) DO UPDATE SET rev = rev + 1, written_ms = written_ms + 1000, body = excluded.body",
        rusqlite::params![conv_id, body],
    )
    .unwrap();
}

#[test]
fn idle_polls_share_cached_db_scan_across_overview_alerts_and_routes() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    fs::create_dir_all(&root).unwrap();
    let repo = temp.path().join("repo");
    fs::create_dir_all(repo.join(".git")).unwrap();
    let cwd = repo.to_string_lossy().into_owned();

    let grok_home = temp.path().join("grok_home");
    let grok_uuid = fake_uuid(4100);
    let grok_dir = grok_home.join("sessions/2026").join(&grok_uuid);
    fs::create_dir_all(&grok_dir).unwrap();
    fs::write(
        grok_dir.join("summary.json"),
        json!({"generated_title": "Grok Title", "info": {"cwd": cwd}}).to_string(),
    )
    .unwrap();
    let grok_key = boss_app::boss_key("grok", &grok_uuid);

    let claude_key = boss_app::boss_key("claude", &fake_uuid(4101));
    let conn = crate::db::create(&root);
    conn.execute(
        "INSERT INTO workspaces (id, owner, owner_host, owner_file, origin) VALUES (?1, ?1, 'grok', NULL, ?1)",
        [&grok_key],
    )
    .unwrap();
    conn.execute(
        "INSERT INTO workspaces (id, owner, owner_host, owner_file, origin) VALUES (?1, ?1, 'claude', NULL, ?1)",
        [&claude_key],
    )
    .unwrap();
    put_view_row(
        &conn,
        "c-grok",
        &grok_key,
        "grok",
        "succeeded",
        "Grok Task",
        &cwd,
    );
    put_view_row(
        &conn,
        "c-claude",
        &claude_key,
        "claude",
        "succeeded",
        "Claude Task",
        &cwd,
    );
    drop(conn);

    let reader = Reader::new(root);
    *reader.boss_homes.lock().unwrap() = boss_app::Homes {
        other: vec![("grok".to_owned(), grok_home)],
        ..boss_app::Homes::default()
    };

    reset_scan_counters();
    let ov1 = reader.overview();
    assert_eq!(ov1.items.len(), 2);
    let _ = reader.alert_observations().unwrap();
    let r1 = reader.request("GET", "/app/chats", None, &[]);
    assert_eq!(r1.status, 200);
    let r2 = reader.request("GET", &format!("/app/chats/{grok_key}"), None, &[]);
    assert_eq!(r2.status, 200);
    // All four idle callers share the single DB scan, and grok title reuses the single sweep.
    assert_eq!(DB_SCAN_COUNT.with(|c| c.get()), 1);
    assert_eq!(boss_app::SWEEP_COUNT.with(|c| c.get()), 1);

    // Second idle round: zero DB scans and zero sweeps.
    reset_scan_counters();
    let _ = reader.overview();
    let _ = reader.alert_observations().unwrap();
    assert_eq!(reader.request("GET", "/app/chats", None, &[]).status, 200);
    assert_eq!(
        reader
            .request("GET", &format!("/app/chats/{grok_key}"), None, &[])
            .status,
        200
    );
    assert_eq!(DB_SCAN_COUNT.with(|c| c.get()), 0);
    assert_eq!(boss_app::SWEEP_COUNT.with(|c| c.get()), 0);
}

#[test]
fn db_changes_invalidate_cached_scan_on_next_refresh() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    fs::create_dir_all(&root).unwrap();
    let repo = temp.path().join("repo");
    fs::create_dir_all(repo.join(".git")).unwrap();
    let cwd = repo.to_string_lossy().into_owned();

    let group_a = boss_app::boss_key("claude", &fake_uuid(4201));
    let group_b = boss_app::boss_key("claude", &fake_uuid(4202));
    let conn = crate::db::create(&root);
    put_view_row(
        &conn,
        "c-1",
        &group_a,
        "claude",
        "succeeded",
        "Initial Title",
        &cwd,
    );
    drop(conn);

    let reader = Reader::new(root.clone());
    assert_eq!(reader.overview().items.len(), 1);
    let body1: Value =
        serde_json::from_slice(&reader.request("GET", "/app/chats", None, &[]).body).unwrap();
    assert_eq!(body1["groups"].as_array().unwrap().len(), 1);
    assert_eq!(body1["groups"][0]["title"], "Initial Title");

    // 1) New conversation appears on the very next refresh.
    let conn = crate::db::write(&root).unwrap().unwrap();
    put_view_row(
        &conn,
        "c-2",
        &group_b,
        "claude",
        "succeeded",
        "Second Session",
        &cwd,
    );
    drop(conn);
    assert_eq!(reader.overview().items.len(), 2);
    let body2: Value =
        serde_json::from_slice(&reader.request("GET", "/app/chats", None, &[]).body).unwrap();
    assert_eq!(body2["groups"].as_array().unwrap().len(), 2);

    // 2) Title rename appears on the very next refresh.
    let conn = crate::db::write(&root).unwrap().unwrap();
    put_view_row(
        &conn,
        "c-1",
        &group_a,
        "claude",
        "succeeded",
        "Renamed Title",
        &cwd,
    );
    drop(conn);
    let body3: Value =
        serde_json::from_slice(&reader.request("GET", "/app/chats", None, &[]).body).unwrap();
    let titles: Vec<&str> = body3["groups"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|g| g["title"].as_str())
        .collect();
    assert!(titles.contains(&"Renamed Title"));

    // 3) Task status transition (succeeded -> failed) appears on next overview & alerts.
    let conn = crate::db::write(&root).unwrap().unwrap();
    put_view_row(
        &conn,
        "c-1",
        &group_a,
        "claude",
        "failed",
        "Renamed Title",
        &cwd,
    );
    drop(conn);
    let ov = reader.overview();
    assert!(
        ov.items
            .iter()
            .any(|item| item.id == "c-1" && item.status == "failed")
    );
    let obs = reader.alert_observations().unwrap();
    assert!(
        obs.get("c-1")
            .and_then(|v| v.as_ref())
            .is_some_and(|v| !v.is_empty())
    );
}

#[test]
fn missing_antigravity_does_not_trigger_claude_codex_sweep() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    fs::create_dir_all(&root).unwrap();
    let agy_key = boss_app::boss_key("antigravity", &fake_uuid(4401));
    let conn = crate::db::create(&root);
    conn.execute(
        "INSERT INTO workspaces (id, owner, owner_host, owner_file, origin) VALUES (?1, ?1, 'antigravity', NULL, ?1)",
        [&agy_key],
    )
    .unwrap();
    let apps = boss_app::BossApps::new();
    let homes = boss_app::Homes::default();
    reset_scan_counters();
    let _ = apps.of(&conn, || homes.clone());
    assert_eq!(boss_app::SWEEP_COUNT.with(|c| c.get()), 0);
}

#[test]
fn unfinished_conversation_bypasses_cached_scan_for_orphan_recovery() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    fs::create_dir_all(&root).unwrap();
    let repo = temp.path().join("repo");
    fs::create_dir_all(repo.join(".git")).unwrap();
    let cwd = repo.to_string_lossy().into_owned();

    let group = boss_app::boss_key("claude", &fake_uuid(4501));
    let conn = crate::db::create(&root);
    put_view_row(
        &conn,
        "c-run",
        &group,
        "claude",
        "running",
        "Running Task",
        &cwd,
    );
    drop(conn);

    let reader = Reader::new(root);
    reset_scan_counters();
    let _ = reader.overview();
    let _ = reader.overview();
    // Unfinished conversations must keep probing lock files on every scan.
    assert_eq!(DB_SCAN_COUNT.with(|c| c.get()), 2);
}

#[test]
fn probe_stamp_preserves_sqlite_write_lock_against_other_processes() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    fs::create_dir_all(&root).unwrap();
    let repo = temp.path().join("repo");
    fs::create_dir_all(repo.join(".git")).unwrap();
    let cwd = repo.to_string_lossy().into_owned();

    let group = boss_app::boss_key("claude", &fake_uuid(4601));
    let conn = crate::db::create(&root);
    put_view_row(&conn, "c-init", &group, "claude", "succeeded", "Init", &cwd);
    drop(conn);

    let reader = Reader::new(root.clone());
    assert_eq!(reader.overview().items.len(), 1);

    // Hold an active uncommitted write transaction in the same process.
    let writer = crate::db::write(&root).unwrap().unwrap();
    writer.execute_batch("BEGIN IMMEDIATE").unwrap();
    put_view_row(
        &writer,
        "c-in-tx",
        &group,
        "claude",
        "succeeded",
        "In Tx",
        &cwd,
    );

    // Polling while the write transaction is open must not drop the process's POSIX SQLite lock.
    let _ = reader.overview();

    let db_path = crate::db::path(&root);
    let python = if cfg!(windows) { "python" } else { "python3" };
    let script = [
        "import sqlite3, sys",
        "c = sqlite3.connect(sys.argv[1], timeout=0, isolation_level=None)",
        "try:",
        "    c.execute('BEGIN IMMEDIATE')",
        "    print('ACQUIRED')",
        "except sqlite3.OperationalError as e:",
        "    print('LOCKED:', e)",
    ]
    .join("\n");
    let output = std::process::Command::new(python)
        .args(["-c", &script])
        .arg(&db_path)
        .output()
        .expect("python sqlite3 probe should run");
    let stdout = String::from_utf8_lossy(&output.stdout);
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(
        output.status.success() && stdout.contains("LOCKED:"),
        "another process acquired the SQLite write lock while our transaction was open (stdout={stdout:?}, stderr={stderr:?})"
    );

    writer.execute_batch("COMMIT").unwrap();
    drop(writer);
    let after = reader.overview();
    assert_eq!(after.items.len(), 2);
    assert!(after.items.iter().any(|item| item.id == "c-in-tx"));
}

#[test]
fn open_writer_wal_commits_and_checkpoint_invalidate_cached_scan() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("data");
    fs::create_dir_all(&root).unwrap();
    let repo = temp.path().join("repo");
    fs::create_dir_all(repo.join(".git")).unwrap();
    let cwd = repo.to_string_lossy().into_owned();

    let group = boss_app::boss_key("claude", &fake_uuid(4701));
    // Keep the writer connection open to simulate a live MCP server with an active WAL.
    let writer = crate::db::create(&root);
    put_view_row(&writer, "c-1", &group, "claude", "succeeded", "First", &cwd);

    let reader = Reader::new(root);
    reset_scan_counters();
    assert_eq!(reader.overview().items.len(), 1);
    let _ = reader.alert_observations().unwrap();
    assert_eq!(reader.request("GET", "/app/chats", None, &[]).status, 200);
    assert_eq!(
        reader
            .request("GET", &format!("/app/chats/{group}"), None, &[])
            .status,
        200
    );
    assert_eq!(DB_SCAN_COUNT.with(|c| c.get()), 1);

    // Second idle round with open writer still shares the cached scan.
    reset_scan_counters();
    assert_eq!(reader.overview().items.len(), 1);
    let _ = reader.alert_observations().unwrap();
    assert_eq!(DB_SCAN_COUNT.with(|c| c.get()), 0);

    // Commit another row while writer stays open (active WAL append).
    put_view_row(
        &writer,
        "c-2",
        &group,
        "claude",
        "succeeded",
        "Second",
        &cwd,
    );
    assert_eq!(reader.overview().items.len(), 2);

    // Checkpoint WAL and write again (WAL reset).
    let _ = writer.pragma_update(None, "wal_checkpoint", "TRUNCATE");
    put_view_row(&writer, "c-3", &group, "claude", "succeeded", "Third", &cwd);
    assert_eq!(reader.overview().items.len(), 3);
    drop(writer);
}
