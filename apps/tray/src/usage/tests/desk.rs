use super::*;
use crate::data::snapshot::{Item, Snapshot};
use serde_json::json;
use std::sync::Arc;

fn ts(iso: &str) -> i64 {
    chrono::DateTime::parse_from_rfc3339(iso)
        .unwrap()
        .timestamp_millis()
}

fn task_snapshot(group: &str, conv_id: &str, tasks: serde_json::Value) -> Snapshot {
    Snapshot {
        item: Item {
            id: conv_id.into(),
            title: String::new(),
            mode: "task".into(),
            host: Some("claude".into()),
            manager_session: Some(group.into()),
            status: "idle".into(),
            updated: "2026-12-26T00:10:00Z".into(),
        },
        view: Arc::new(json!({ "director": { "tasks": tasks } })),
        live: false,
        live_updated: None,
    }
}

fn make_event(
    key: &str,
    provider: &str,
    thread: &str,
    at_ms: i64,
    model: &str,
    (fresh, read, output): (i64, i64, i64),
) -> Event {
    Event {
        key: key.into(),
        provider: provider.into(),
        session: thread.into(),
        root: thread.into(),
        thread: thread.into(),
        ts: at_ms,
        model: model.into(),
        fresh,
        read,
        output,
        calls: 1,
        ..Default::default()
    }
}

#[test]
fn desk_returns_has_data_false_when_missing_or_outside_window() {
    let group = "s-test-missing";
    let start = ts("2026-12-26T00:00:00Z");
    let snapshots = [task_snapshot(
        group,
        "c1",
        json!([{
            "id": "t1",
            "thread": "th111",
            "time": "2026-12-26T00:00:00Z",
            "elapsed_ms": 5000,
            "status": "succeeded",
        }]),
    )];
    // Event outside window (external resume 60s later) and event for another thread.
    let events = [
        make_event(
            "e1",
            "claude",
            "th111",
            start + 60_000,
            "claude-sonnet-4-5",
            (100, 50, 20),
        ),
        make_event(
            "e2",
            "claude",
            "other",
            start + 1_000,
            "claude-sonnet-4-5",
            (100, 50, 20),
        ),
    ];

    let missing = query::desk_of(&snapshots, &events, group, "thread:th111", start + 100_000);
    assert_eq!(missing["has_data"], false);
    assert_eq!(missing["total"]["calls"], 0);
    assert_eq!(missing["total"]["total_tokens"], 0);
    assert!(missing["team"].is_null());

    // Meeting seat keys and unknown desks also return has_data=false.
    let seat = query::desk_of(&snapshots, &events, group, "seat:c1:s1", start + 100_000);
    assert_eq!(seat["has_data"], false);
}

#[test]
fn desk_unpriced_model_preserves_tokens_and_hit_rate_with_zero_cost() {
    let group = "s-test-unpriced";
    let start = ts("2026-12-26T00:00:00Z");
    let snapshots = [task_snapshot(
        group,
        "c1",
        json!([{
            "id": "t1",
            "thread": "th-unpriced",
            "time": "2026-12-26T00:00:00Z",
            "elapsed_ms": 4000,
            "status": "succeeded",
        }]),
    )];
    let events = [make_event(
        "e-unpriced",
        "claude",
        "th-unpriced",
        start + 1500,
        "totally-unknown-unpriced-model-xyz",
        (200, 800, 100),
    )];

    let v = query::desk_of(
        &snapshots,
        &events,
        group,
        "thread:th-unpriced",
        start + 10_000,
    );
    assert_eq!(v["has_data"], true);
    assert_eq!(v["total"]["total_tokens"], 1100);
    assert_eq!(v["total"]["unpriced_tokens"], 1100);
    assert_eq!(v["total"]["cost_usd"], 0.0);
    assert!((v["total"]["cache_hit_rate"].as_f64().unwrap() - 0.8).abs() < 1e-9);
}

#[test]
fn desk_multi_turn_splits_cleanly_without_double_counting() {
    let group = "s-test-multi";
    let t1 = ts("2026-12-26T00:00:00Z");
    let t2 = ts("2026-12-26T00:01:00Z");
    let snapshots = [task_snapshot(
        group,
        "c1",
        json!([
            {
                "id": "t1",
                "thread": "th-multi",
                "time": "2026-12-26T00:00:00Z",
                "elapsed_ms": 10_000,
                "status": "succeeded",
                "turn_index": 1,
            },
            {
                "id": "t2",
                "thread": "th-multi",
                "time": "2026-12-26T00:01:00Z",
                "elapsed_ms": 10_000,
                "status": "succeeded",
                "turn_index": 2,
            }
        ]),
    )];
    let events = [
        make_event(
            "e1",
            "claude",
            "th-multi",
            t1 + 2000,
            "claude-sonnet-4-5",
            (100, 400, 50),
        ),
        // Duplicate event_key must never be double-counted.
        make_event(
            "e1",
            "claude",
            "th-multi",
            t1 + 2000,
            "claude-sonnet-4-5",
            (100, 400, 50),
        ),
        // Slightly before t2 start (like real Antigravity -600ms clock skew), still unambiguous.
        make_event(
            "e2",
            "antigravity",
            "th-multi",
            t2 - 600,
            "gemini-2.5-pro",
            (300, 700, 100),
        ),
    ];

    let v = query::desk_of(&snapshots, &events, group, "thread:th-multi", t2 + 20_000);
    assert_eq!(v["has_data"], true);
    assert_eq!(v["turn_split"], true);
    assert_eq!(v["total"]["calls"], 2);
    assert_eq!(v["total"]["total_tokens"], 550 + 1100);
    assert_eq!(v["turns"]["c1:task:t1"]["total_tokens"], 550);
    assert_eq!(v["turns"]["c1:task:t2"]["total_tokens"], 1100);
}

#[test]
fn desk_multi_turn_falls_back_to_whole_session_when_ambiguous_or_hermes() {
    let group = "s-test-ambig";
    let t1 = ts("2026-12-26T00:00:00Z");
    // Turn 2 starts 500ms after turn 1 ends; event falls in the gap within 2s of both turns.
    let snapshots = [task_snapshot(
        group,
        "c1",
        json!([
            {
                "id": "t1",
                "thread": "th-ambig",
                "time": "2026-12-26T00:00:00Z",
                "elapsed_ms": 5000,
                "status": "succeeded",
            },
            {
                "id": "t2",
                "thread": "th-ambig",
                "time": "2026-12-26T00:00:05.500Z",
                "elapsed_ms": 5000,
                "status": "succeeded",
            }
        ]),
    )];
    let events = [
        make_event(
            "e1",
            "claude",
            "th-ambig",
            t1 + 2000,
            "claude-sonnet-4-5",
            (100, 0, 50),
        ),
        make_event(
            "e-gap",
            "claude",
            "th-ambig",
            t1 + 5250,
            "claude-sonnet-4-5",
            (200, 0, 50),
        ),
        make_event(
            "e2",
            "claude",
            "th-ambig",
            t1 + 8000,
            "claude-sonnet-4-5",
            (300, 0, 50),
        ),
    ];

    let v = query::desk_of(&snapshots, &events, group, "thread:th-ambig", t1 + 20_000);
    assert_eq!(v["has_data"], true);
    assert_eq!(v["turn_split"], false);
    assert_eq!(v["turns"].as_object().unwrap().len(), 0);
    // Whole session total still exact, zero double counting.
    assert_eq!(v["total"]["calls"], 3);
    assert_eq!(v["total"]["total_tokens"], 750);

    // Hermes only emits session-level aggregates so multi-turn Hermes also stays whole-session.
    let hermes_events = [make_event(
        "hermes:s1:m",
        "hermes",
        "th-ambig",
        t1 + 8000,
        "claude-sonnet-4-5",
        (500, 0, 100),
    )];
    let vh = query::desk_of(
        &snapshots,
        &hermes_events,
        group,
        "thread:th-ambig",
        t1 + 20_000,
    );
    assert_eq!(vh["has_data"], true);
    assert_eq!(vh["turn_split"], false);
    assert_eq!(vh["total"]["total_tokens"], 600);
}

#[test]
fn desk_team_lead_computes_own_and_deduped_team_total_excluding_unrelated_turns() {
    let group = "s-test-team";
    let t0 = ts("2026-12-26T00:00:00Z");
    let snapshots = [task_snapshot(
        group,
        "c1",
        json!([
            {
                "id": "lead-1",
                "thread": "th-lead",
                "time": "2026-12-26T00:00:00Z",
                "elapsed_ms": 30_000,
                "status": "succeeded",
                "invocation_id": "inv-lead",
                "swarm_role": "sub_boss",
            },
            {
                "id": "w1-team",
                "thread": "th-w1",
                "time": "2026-12-26T00:00:05Z",
                "elapsed_ms": 10_000,
                "status": "succeeded",
                "invocation_id": "inv-w1",
                "parent_invocation_id": "inv-lead",
                "root_invocation_id": "inv-lead",
                "swarm_role": "worker",
            },
            {
                // Same worker session reused later outside the team — must NOT be counted in team total.
                "id": "w1-other",
                "thread": "th-w1",
                "time": "2026-12-26T00:05:00Z",
                "elapsed_ms": 10_000,
                "status": "succeeded",
                "invocation_id": "inv-solo",
            },
            {
                "id": "w2-nested",
                "thread": "th-w2",
                "time": "2026-12-26T00:00:10Z",
                "elapsed_ms": 10_000,
                "status": "succeeded",
                "invocation_id": "inv-w2",
                "parent_invocation_id": "inv-w1",
                "root_invocation_id": "inv-lead",
                "swarm_role": "worker",
            },
            {
                "id": "other-solo",
                "thread": "th-other",
                "time": "2026-12-26T00:00:05Z",
                "elapsed_ms": 10_000,
                "status": "succeeded",
                "invocation_id": "inv-other",
            }
        ]),
    )];

    let events = [
        make_event(
            "e-lead",
            "claude",
            "th-lead",
            t0 + 2000,
            "claude-sonnet-4-5",
            (100, 900, 50),
        ),
        make_event(
            "e-w1",
            "claude",
            "th-w1",
            t0 + 8000,
            "claude-sonnet-4-5",
            (200, 800, 100),
        ),
        make_event(
            "e-w1-solo",
            "claude",
            "th-w1",
            t0 + 305_000,
            "claude-sonnet-4-5",
            (9999, 0, 1),
        ),
        make_event(
            "e-w2",
            "antigravity",
            "th-w2",
            t0 + 12_000,
            "gemini-2.5-pro",
            (300, 700, 200),
        ),
        make_event(
            "e-other",
            "claude",
            "th-other",
            t0 + 8000,
            "claude-sonnet-4-5",
            (8888, 0, 1),
        ),
    ];

    let lead = query::desk_of(&snapshots, &events, group, "thread:th-lead", t0 + 400_000);
    assert_eq!(lead["has_data"], true);
    assert_eq!(lead["is_lead"], true);
    assert_eq!(lead["total"]["total_tokens"], 1050);
    assert_eq!(lead["team"]["total_tokens"], 1050 + 1100 + 1200);
    assert_eq!(lead["team"]["calls"], 3);

    // Non-lead worker does not get a team total.
    let worker = query::desk_of(&snapshots, &events, group, "thread:th-w2", t0 + 400_000);
    assert_eq!(worker["has_data"], true);
    assert_eq!(worker["is_lead"], false);
    assert!(worker["team"].is_null());
    assert_eq!(worker["total"]["total_tokens"], 1200);
}

#[test]
fn desk_http_route_and_thread_index_query_work_end_to_end() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let group = "s-route-test";
    let start_iso = chrono::Utc::now().to_rfc3339();
    let start_ms = ts(&start_iso);

    // Seed agentnave.db with a conversation & view snapshot so Reader::usage_views reads it.
    let app_db = rusqlite::Connection::open(root.join("agentnave.db")).unwrap();
    app_db
        .execute_batch(
            "PRAGMA user_version = 6;
             CREATE TABLE conversations(id TEXT PRIMARY KEY, kind TEXT, title TEXT, created TEXT, host TEXT, host_source TEXT, manager_session TEXT, cwd TEXT, review INTEGER, isolated INTEGER, seats TEXT, sessions TEXT, rev INTEGER);
             CREATE TABLE views(conversation_id TEXT PRIMARY KEY, rev INTEGER, written_ms INTEGER, body TEXT);",
        )
        .unwrap();
    let view = json!({
        "version": 1,
        "summary": {
            "id": "conv1",
            "title": "t",
            "mode": "task",
            "host": "claude",
            "manager_session": group,
            "status": "idle",
            "updated": start_iso,
        },
        "director": {
            "id": "conv1",
            "mode": "task",
            "created": start_iso,
            "tasks": [{
                "id": "task1",
                "thread": "deadbeef12345678",
                "time": start_iso,
                "elapsed_ms": 5000,
                "status": "succeeded",
                "provider": "claude",
            }]
        }
    });
    app_db
        .execute(
            "INSERT INTO conversations VALUES('conv1','task','t',?1,'claude','cli',?2,'',0,0,'[]','{}',1)",
            rusqlite::params![start_iso, group],
        )
        .unwrap();
    app_db
        .execute(
            "INSERT INTO views VALUES('conv1',1,?1,?2)",
            rusqlite::params![start_ms, view.to_string()],
        )
        .unwrap();

    // Seed usage.db with matching event and an unrelated thread event.
    let udb = db::open_at(&db::path(root, crate::PREVIEW)).unwrap();
    db::save(
        &udb,
        &make_event(
            "k1",
            "claude",
            "deadbeef12345678",
            start_ms + 1000,
            "claude-sonnet-4-5",
            (1000, 4000, 500),
        ),
    )
    .unwrap();
    db::save(
        &udb,
        &make_event(
            "k2",
            "claude",
            "0000000000000000",
            start_ms + 1000,
            "claude-sonnet-4-5",
            (9999, 0, 1),
        ),
    )
    .unwrap();

    // Indexed lookup only fetches the requested thread.
    let fetched = db::events_by_threads(&udb, &["deadbeef12345678".into()]).unwrap();
    assert_eq!(fetched.len(), 1);
    assert_eq!(fetched[0].key, "k1");

    let reader = crate::data::Reader::new(root.to_path_buf());
    assert_eq!(
        request(
            &reader,
            "POST",
            "/app/usage/desk",
            Some("group=g&desk=d"),
            None
        )
        .status,
        405
    );
    assert_eq!(
        request(&reader, "GET", "/app/usage/desk", Some("group=g"), None).status,
        400
    );
    let resp = request(
        &reader,
        "GET",
        "/app/usage/desk",
        Some("group=s-route-test&desk=thread%3Adeadbeef12345678"),
        None,
    );
    assert_eq!(resp.status, 200);
    let body: Value = serde_json::from_slice(&resp.body).unwrap();
    assert_eq!(body["has_data"], true);
    assert_eq!(body["total"]["total_tokens"], 5500);
    assert!((body["total"]["cache_hit_rate"].as_f64().unwrap() - 0.8).abs() < 1e-9);
    assert!(body["total"]["cost_usd"].as_f64().unwrap() > 0.0);
}

#[test]
fn desk_settled_flag_tracks_last_scan_watermark() {
    let group = "s-test-settled";
    let start = ts("2026-12-26T00:00:00Z");
    let end = start + 5_000;
    let snapshots = [task_snapshot(
        group,
        "c1",
        json!([{
            "id": "t1",
            "thread": "th-settle",
            "time": "2026-12-26T00:00:00Z",
            "elapsed_ms": 5000,
            "status": "succeeded",
        }]),
    )];
    let events = [make_event(
        "e1",
        "claude",
        "th-settle",
        start + 1000,
        "claude-sonnet-4-5",
        (100, 0, 50),
    )];

    // Scan started BEFORE task end and finished AFTER end + 2s: still unsettled!
    let straddling = query::desk_of_at(
        &snapshots,
        &events,
        group,
        "thread:th-settle",
        end + 4_000,
        end + 4_000,
        end - 1_000,
    );
    assert_eq!(straddling["settled"], false);
    assert_eq!(straddling["updated_at"], end + 4_000);
    assert_eq!(straddling["settled_at"], end - 1_000);

    // Once an error-free scan starts after end + 2s slack: settled, UI stops polling.
    let after = query::desk_of_at(
        &snapshots,
        &events,
        group,
        "thread:th-settle",
        end + 5_000,
        end + 4_000,
        end + 3_000,
    );
    assert_eq!(after["settled"], true);
    assert_eq!(after["settled_at"], end + 3_000);
}

#[test]
fn desk_team_omits_mixed_hermes_or_devin_worker_reused_outside_team() {
    let group = "s-test-hermes-mix";
    let t0 = ts("2026-12-26T00:00:00Z");
    // Case 1: team first, then outside team (cumulative event lands in outside window).
    let snaps_team_first = [task_snapshot(
        group,
        "c1",
        json!([
            {
                "id": "lead",
                "thread": "th-lead",
                "time": "2026-12-26T00:00:00Z",
                "elapsed_ms": 20_000,
                "status": "succeeded",
                "invocation_id": "inv-lead",
                "swarm_role": "sub_boss",
            },
            {
                "id": "w-in",
                "thread": "th-hermes",
                "time": "2026-12-26T00:00:05Z",
                "elapsed_ms": 10_000,
                "status": "succeeded",
                "invocation_id": "inv-w-in",
                "parent_invocation_id": "inv-lead",
                "root_invocation_id": "inv-lead",
                "swarm_role": "worker",
            },
            {
                "id": "w-out",
                "thread": "th-hermes",
                "time": "2026-12-26T00:05:00Z",
                "elapsed_ms": 10_000,
                "status": "succeeded",
                "invocation_id": "inv-w-out",
            }
        ]),
    )];
    let evs_team_first = [
        make_event(
            "e-lead",
            "claude",
            "th-lead",
            t0 + 2000,
            "claude-sonnet-4-5",
            (10, 0, 0),
        ),
        make_event(
            "hermes:h1:m",
            "hermes",
            "th-hermes",
            t0 + 305_000,
            "claude-sonnet-4-5",
            (9100, 0, 0),
        ),
    ];
    let v1 = query::desk_of(
        &snaps_team_first,
        &evs_team_first,
        group,
        "thread:th-lead",
        t0 + 400_000,
    );
    assert_eq!(v1["total"]["total_tokens"], 10);
    assert!(v1["team"].is_null());

    // Case 2: outside team first, then inside team (cumulative event lands in team window).
    let snaps_outside_first = [task_snapshot(
        group,
        "c1",
        json!([
            {
                "id": "w-out",
                "thread": "th-hermes",
                "time": "2026-12-26T00:00:00Z",
                "elapsed_ms": 10_000,
                "status": "succeeded",
                "invocation_id": "inv-w-out",
            },
            {
                "id": "lead",
                "thread": "th-lead",
                "time": "2026-12-26T00:05:00Z",
                "elapsed_ms": 20_000,
                "status": "succeeded",
                "invocation_id": "inv-lead",
                "swarm_role": "sub_boss",
            },
            {
                "id": "w-in",
                "thread": "th-hermes",
                "time": "2026-12-26T00:05:05Z",
                "elapsed_ms": 10_000,
                "status": "succeeded",
                "invocation_id": "inv-w-in",
                "parent_invocation_id": "inv-lead",
                "root_invocation_id": "inv-lead",
                "swarm_role": "worker",
            }
        ]),
    )];
    let evs_outside_first = [
        make_event(
            "e-lead",
            "claude",
            "th-lead",
            t0 + 302_000,
            "claude-sonnet-4-5",
            (10, 0, 0),
        ),
        make_event(
            "hermes:h1:m",
            "hermes",
            "th-hermes",
            t0 + 310_000,
            "claude-sonnet-4-5",
            (9100, 0, 0),
        ),
    ];
    let v2 = query::desk_of(
        &snaps_outside_first,
        &evs_outside_first,
        group,
        "thread:th-lead",
        t0 + 400_000,
    );
    assert_eq!(v2["total"]["total_tokens"], 10);
    assert!(v2["team"].is_null());

    // Case 3: Hermes worker used purely inside the team IS included in team total.
    let snaps_pure = [task_snapshot(
        group,
        "c1",
        json!([
            {
                "id": "lead",
                "thread": "th-lead",
                "time": "2026-12-26T00:00:00Z",
                "elapsed_ms": 20_000,
                "status": "succeeded",
                "invocation_id": "inv-lead",
                "swarm_role": "sub_boss",
            },
            {
                "id": "w-in",
                "thread": "th-hermes",
                "time": "2026-12-26T00:00:05Z",
                "elapsed_ms": 10_000,
                "status": "succeeded",
                "invocation_id": "inv-w-in",
                "parent_invocation_id": "inv-lead",
                "root_invocation_id": "inv-lead",
                "swarm_role": "worker",
            }
        ]),
    )];
    let evs_pure = [
        make_event(
            "e-lead",
            "claude",
            "th-lead",
            t0 + 2000,
            "claude-sonnet-4-5",
            (10, 0, 0),
        ),
        make_event(
            "hermes:h1:m",
            "hermes",
            "th-hermes",
            t0 + 10_000,
            "claude-sonnet-4-5",
            (900, 0, 0),
        ),
    ];
    let v3 = query::desk_of(&snaps_pure, &evs_pure, group, "thread:th-lead", t0 + 60_000);
    assert_eq!(v3["total"]["total_tokens"], 10);
    assert_eq!(v3["team"]["total_tokens"], 910);
}

#[test]
fn desk_hides_incomplete_total_when_session_spans_past_7d_detail_window() {
    let group = "s-test-7d";
    let old_iso = "2026-12-18T00:00:00Z";
    let new_iso = "2026-12-26T00:00:00Z";
    let now_ms = ts("2026-12-26T01:00:00Z");
    let snapshots = [task_snapshot(
        group,
        "c1",
        json!([
            {
                "id": "t-old",
                "thread": "th-7d",
                "time": old_iso,
                "elapsed_ms": 5000,
                "status": "succeeded",
            },
            {
                "id": "t-new",
                "thread": "th-7d",
                "time": new_iso,
                "elapsed_ms": 5000,
                "status": "succeeded",
            }
        ]),
    )];
    // Only the recent turn survives in usage_events after 7d prune.
    let events = [make_event(
        "e-new",
        "claude",
        "th-7d",
        ts(new_iso) + 1000,
        "claude-sonnet-4-5",
        (1000, 0, 0),
    )];

    let v = query::desk_of(&snapshots, &events, group, "thread:th-7d", now_ms);
    assert_eq!(v["truncated_7d"], true);
    assert_eq!(v["has_data"], false);
    assert_eq!(v["turn_split"], false);
    assert_eq!(v["total"]["total_tokens"], 0);

    // Worker-only >7d truncation hides team total while preserving lead's own total.
    let team_snaps = [task_snapshot(
        group,
        "c2",
        json!([
            {
                "id": "lead-new",
                "thread": "th-lead-7d",
                "time": new_iso,
                "elapsed_ms": 5000,
                "status": "succeeded",
                "invocation_id": "inv-lead-7d",
                "swarm_role": "sub_boss",
            },
            {
                "id": "w-old",
                "thread": "th-w-old",
                "time": old_iso,
                "elapsed_ms": 5000,
                "status": "succeeded",
                "invocation_id": "inv-w-old",
                "parent_invocation_id": "inv-lead-7d",
                "root_invocation_id": "inv-lead-7d",
                "swarm_role": "worker",
            }
        ]),
    )];
    let team_evs = [make_event(
        "e-lead-new",
        "claude",
        "th-lead-7d",
        ts(new_iso) + 1000,
        "claude-sonnet-4-5",
        (500, 0, 0),
    )];
    let vt = query::desk_of(&team_snaps, &team_evs, group, "thread:th-lead-7d", now_ms);
    assert_eq!(vt["truncated_7d"], true);
    assert_eq!(vt["has_data"], true);
    assert_eq!(vt["total"]["total_tokens"], 500);
    assert!(vt["team"].is_null());
}
