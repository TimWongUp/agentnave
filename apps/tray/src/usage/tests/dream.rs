use super::*;
use crate::data::snapshot::{Item, Snapshot, dream_manager_session};
use crate::projects::Project;
use chrono::{Local, TimeZone};

fn windows() -> Vec<query::Window> {
    let snapshot = Snapshot {
        item: Item {
            id: "organize".into(),
            title: String::new(),
            mode: "task".into(),
            host: Some("codex".into()),
            manager_session: Some(dream_manager_session(Some("codex"))),
            status: String::new(),
            updated: String::new(),
        },
        view: Arc::new(json!({"director":{"tasks":[{
            "role":"dream", "thread":"dream-thread", "time":"2026-11-20T10:00:00Z", "elapsed_ms":3000
        }]}})),
        live: false,
        live_updated: None,
    };
    query::attribution([&snapshot], &Default::default()).0
}

#[test]
fn dream_matches_task_window_or_temp_directory_component() {
    let windows = windows();
    let mut resolver = scan::ProjectResolver::with_classifier(&windows, &[], |_| Project::other());
    let mut e = Event {
        thread: "dream-thread".into(),
        ts: windows[0].start + 100,
        ..Default::default()
    };
    assert_eq!(resolver.resolve(&e).1, "dream");
    e.ts += 10_000;
    assert_eq!(resolver.resolve(&e).1, "native");
    for (cwd, expected) in [
        ("/tmp/agentnave-dream-42", "dream"),
        (r"C:\Temp\agentnave-sdream-42\sub", "dream"),
        ("/tmp/my-agentnave-dream-42", "native"),
        ("/tmp/agentnave-dream", "native"),
    ] {
        e.cwd = cwd.into();
        assert_eq!(resolver.resolve(&e).1, expected);
    }
}

#[test]
fn upgrade_moves_only_matching_details_once_and_keeps_usage_totals() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("usage.db");
    let windows = windows();
    let ts = windows[0].start;
    let project = Project::other();
    let mut e = Event {
        provider: "claude".into(),
        model: "claude-opus-4-5".into(),
        ts,
        fresh: 100,
        read: 20,
        output: 10,
        calls: 2,
        ..Default::default()
    };
    let conn = db::open_at_time(&path, ts).unwrap();
    for (key, role, cwd) in [
        ("normal", "native", "/tmp/other-agentnave-dream-test"),
        ("window", "worker", ""),
        ("general", "worker", "/tmp/agentnave-dream-x"),
        ("specialist", "native", r"C:\tmp\agentnave-sdream-y"),
    ] {
        e.key = key.into();
        e.thread = if key == "window" { "dream-thread" } else { key }.into();
        e.cwd = cwd.into();
        db::save_event(&conn, &e, &project, role, ts).unwrap();
    }
    let report = |conn: &rusqlite::Connection| {
        query::respond_db(
            conn,
            &parse_usage_query(Some("range=30d")).unwrap(),
            ts,
            vec![],
        )
        .unwrap()
    };
    let before = report(&conn);
    // A fork that replays a normal message in a dream directory cannot claim it.
    let fork = Event {
        key: "normal".into(),
        thread: "dream-thread".into(),
        ..e.clone()
    };
    db::save_event(&conn, &fork, &project, "dream", ts).unwrap();
    drop(conn);
    let mut conn = db::open_at_time(&path, ts).unwrap();
    for _ in 0..2 {
        scan::backfill_dreams(&mut conn, &windows).unwrap();
    }
    let after = report(&conn);
    assert_eq!(before["overall"]["total_tokens"], 520);
    assert_eq!(
        after["overall"]["total_tokens"],
        before["overall"]["total_tokens"]
    );
    assert_eq!(after["overall"]["total_calls"], 8);
    let cost = |v: &Value| v["cost_usd"].as_f64().unwrap();
    assert!((cost(&before["overall"]) - cost(&after["overall"])).abs() < 1e-12);
    let p = &after["projects"][0];
    assert_eq!(p["total"]["total_tokens"], 520);
    assert_eq!(p["native"]["total_tokens"], 130);
    assert_eq!(p["workers"]["total_tokens"], 390);
    assert_eq!(p["by_provider"][0]["worker_tokens"], 390);
    assert_eq!(after["providers"][0]["total_tokens"], 520);
    assert_eq!(query::dream_usage(&conn, ts).unwrap()["today"]["calls"], 6);
    // A later revision with no snapshot subtracts the original from the dream bucket.
    e.output += 1;
    db::save_event(&conn, &e, &project, "native", ts).unwrap();
    assert_eq!(
        query::dream_usage(&conn, ts).unwrap()["today"]["total_tokens"],
        391
    );
    assert_eq!(report(&conn)["overall"]["total_tokens"], 521);
    assert_eq!(
        conn.query_row("PRAGMA user_version", [], |row| row.get::<_, i64>(0))
            .unwrap(),
        3
    );
}

#[test]
fn dream_periods_include_sealed_hours_and_unpriced_tokens() {
    let dir = tempfile::tempdir().unwrap();
    let conn = db::open_at(&dir.path().join("usage.db")).unwrap();
    let noon = Local.with_ymd_and_hms(2026, 11, 20, 12, 0, 0).unwrap();
    let now_ms = noon.timestamp_millis();
    let mut e = Event {
        provider: "claude".into(),
        fresh: 50,
        read: 20,
        write5: 10,
        output: 20,
        ..Default::default()
    };
    for days in [0, 6, 7, 29, 30] {
        e.ts = (noon - chrono::Days::new(days)).timestamp_millis();
        e.key = format!("day-{days}");
        e.model = if days == 0 {
            "claude-opus-4-5"
        } else {
            "unknown"
        }
        .into();
        db::save_event(&conn, &e, &Project::other(), "dream", now_ms).unwrap();
    }
    let periods = query::dream_usage(&conn, now_ms).unwrap();
    assert!(periods["today"]["cost_usd"].as_f64().unwrap() > 0.0);
    for (range, n) in [("today", 1), ("7d", 2), ("30d", 4)] {
        assert_eq!(periods[range]["total_tokens"], 100 * n);
        assert_eq!(periods[range]["unpriced_tokens"], 100 * (n - 1));
        assert_eq!(periods[range]["cost_usd"], periods["today"]["cost_usd"]);
        assert_eq!(periods[range]["calls"], n);
    }
}

#[test]
fn dream_usage_route_is_get_only_and_returns_all_periods() {
    let dir = tempfile::tempdir().unwrap();
    let reader = Reader::new(dir.path().to_owned());
    let response = request(&reader, "GET", "/app/usage/dream", None, None);
    assert_eq!(response.status, 200);
    let body: Value = serde_json::from_slice(&response.body).unwrap();
    for range in ["today", "7d", "30d"] {
        assert_eq!(body[range]["total_tokens"], 0);
    }
    assert_eq!(
        request(&reader, "POST", "/app/usage/dream", None, None).status,
        405
    );
}
