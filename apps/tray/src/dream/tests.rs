use super::run::{self, Backend, Job, Trigger};
use super::store::{self, Schedule, Target};
use super::{
    AUTO_BATCH_MIN_SESSIONS, AUTO_IDLE_MINUTES, AUTO_MAX_LOOKBACK_DAYS, CallFailure, Kinds,
    auto_lookback_days, auto_min_sessions,
};
use crate::bots::BotRuntime;
use chrono::{DateTime, NaiveDate, NaiveDateTime, NaiveTime, Utc};
use serde_json::{Value, json};
use std::cell::RefCell;
use std::collections::VecDeque;
use std::fs;
use std::time::Duration;

const ALL: Kinds = Kinds {
    general: true,
    specialists: true,
};

fn at(text: &str) -> NaiveDateTime {
    NaiveDateTime::parse_from_str(text, "%Y-%m-%d %H:%M").unwrap()
}

fn day(text: &str) -> NaiveDate {
    NaiveDate::parse_from_str(text, "%Y-%m-%d").unwrap()
}

fn seat_a() -> Target {
    Target::Seat("seat-a".into())
}

fn direct(account: Option<&str>, effort: Option<&str>) -> Target {
    Target::Direct {
        provider: "claude".into(),
        account: account.map(Into::into),
        model: "opus".into(),
        effort: effort.map(Into::into),
    }
}

fn on(time: &str, since: &str) -> Schedule {
    Schedule {
        enabled: true,
        time: NaiveTime::parse_from_str(time, "%H:%M").unwrap(),
        target: Some(seat_a()),
        prefilter: false,
        repo_lessons: false,
        collect_disabled_apps: Vec::new(),
        since: Some(at(since)),
    }
}

#[test]
fn auto_lookback_days_grows_since_enable_and_caps_at_seven_days() {
    let same_day = on("23:30", "2026-12-14 10:00");
    assert_eq!(auto_lookback_days(day("2026-12-13"), &same_day), 0);
    assert_eq!(auto_lookback_days(day("2026-12-14"), &same_day), 0);
    assert_eq!(auto_lookback_days(day("2026-12-15"), &same_day), 1);
    assert_eq!(auto_lookback_days(day("2026-12-17"), &same_day), 3);
    assert_eq!(
        auto_lookback_days(day("2026-12-21"), &same_day),
        AUTO_MAX_LOOKBACK_DAYS
    );
    assert_eq!(
        auto_lookback_days(day("2026-12-30"), &same_day),
        AUTO_MAX_LOOKBACK_DAYS
    );

    let no_since = Schedule {
        since: None,
        ..same_day
    };
    assert_eq!(auto_lookback_days(day("2026-12-15"), &no_since), 0);
}

#[test]
fn auto_min_sessions_gates_by_six_hour_batch_and_twenty_four_hour_fallback() {
    let utc = |s: &str| DateTime::parse_from_rfc3339(s).unwrap().with_timezone(&Utc);
    let now = utc("2026-12-19T12:00:00Z");

    // Never completed or unparseable / far-future timestamp -> fallback 1 session.
    assert_eq!(auto_min_sessions(None, now), Some(1));
    assert_eq!(auto_min_sessions(Some("not-a-timestamp"), now), Some(1));
    assert_eq!(
        auto_min_sessions(Some("2026-12-19T12:05:00Z"), now),
        Some(1)
    );

    // Within 6h (including tiny clock skew <= 60s) -> skip poll.
    assert_eq!(auto_min_sessions(Some("2026-12-19T12:00:30Z"), now), None);
    assert_eq!(auto_min_sessions(Some("2026-12-19T06:00:01Z"), now), None);

    // 6h..24h -> batch threshold (3 sessions).
    assert_eq!(
        auto_min_sessions(Some("2026-12-19T06:00:00Z"), now),
        Some(AUTO_BATCH_MIN_SESSIONS)
    );
    assert_eq!(
        auto_min_sessions(Some("2026-12-18T12:00:01Z"), now),
        Some(AUTO_BATCH_MIN_SESSIONS)
    );

    // >= 24h -> 1-session fallback.
    assert_eq!(
        auto_min_sessions(Some("2026-12-18T12:00:00Z"), now),
        Some(1)
    );
}

#[test]
fn settings_are_strict_compatible_and_preserve_since_while_enabled() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    assert_eq!(store::read_schedule(root).unwrap(), Schedule::default());
    assert!(!Schedule::default().enabled && !Schedule::default().prefilter);
    for bad in [
        json!({"version": 1, "enabled": true, "seat": null}),
        json!({"version": 1, "time": "7:30"}),
        json!({"version": 1, "retry": true}),
        json!({"version": 1, "seat": " a"}),
        json!({"version": 2}),
    ] {
        assert!(store::validate(&bad).is_err(), "{bad}");
    }
    // New minimal payload without `time` or `prefilter` is valid.
    let minimal = store::validate(&json!({
        "version": 1,
        "enabled": true,
        "provider": "claude",
        "account": null,
        "model": "opus",
        "effort": null,
    }))
    .unwrap();
    assert!(minimal.enabled);
    assert!(!minimal.prefilter);

    // Legacy payload with `time`, `prefilter`, `seat` remains compatible.
    let page = json!({"version": 1, "enabled": true, "time": "23:30", "seat": "seat-a", "prefilter": true,
        "provider": null, "account": null, "model": null, "effort": null});
    let first = store::validate(&page).unwrap();
    store::save_schedule(root, &first, at("2026-12-14 10:00")).unwrap();
    store::save_schedule(root, &first, at("2026-12-14 12:00")).unwrap();
    let saved = store::read_schedule(root).unwrap();
    assert_eq!(saved.since, Some(at("2026-12-14 10:00")));
    assert!(saved.prefilter);
    assert_eq!(store::schedule_json(&saved), page);

    // Disabling clears `since`; re-enabling later records the new enable time.
    let off = store::validate(&json!({"version": 1, "enabled": false, "seat": "seat-a"})).unwrap();
    store::save_schedule(root, &off, at("2026-12-14 13:00")).unwrap();
    assert_eq!(store::read_schedule(root).unwrap().since, None);
    store::save_schedule(root, &first, at("2026-12-15 08:00")).unwrap();
    assert_eq!(
        store::read_schedule(root).unwrap().since,
        Some(at("2026-12-15 08:00"))
    );
}

struct Fake {
    replies: RefCell<VecDeque<Result<Value, CallFailure>>>,
    calls: RefCell<Vec<Value>>,
    blocked: Option<String>,
    missing: Option<String>,
    waited: RefCell<usize>,
}

impl Fake {
    fn new(replies: Vec<Result<Value, CallFailure>>) -> Self {
        Self {
            replies: RefCell::new(replies.into()),
            calls: RefCell::new(Vec::new()),
            blocked: None,
            missing: None,
            waited: RefCell::new(0),
        }
    }
}

impl Backend for Fake {
    fn call(&self, arguments: Value, _timeout: Duration) -> Result<Value, CallFailure> {
        self.calls.borrow_mut().push(arguments);
        self.replies
            .borrow_mut()
            .pop_front()
            .expect("unexpected call")
    }
    fn blocked(&self) -> Option<String> {
        self.blocked.clone()
    }
    fn target_missing(&self, _target: &Target) -> Option<String> {
        self.missing.clone()
    }
    fn wait_until_safe(&self) {
        *self.waited.borrow_mut() += 1;
    }
    fn now(&self) -> String {
        "2026-12-14T23:30:00Z".into()
    }
}

static SEAT_A: std::sync::LazyLock<Target> = std::sync::LazyLock::new(seat_a);

fn job(root: &std::path::Path, idle_minutes: u32, lookback_days: u32) -> Job<'_> {
    Job {
        root,
        day: day("2026-12-14"),
        target: &SEAT_A,
        prefilter: true,
        trigger: if idle_minutes > 0 {
            Trigger::Auto
        } else {
            Trigger::Manual
        },
        idle_minutes,
        lookback_days,
        min_sessions: 0,
        since: None,
        repo_lessons: false,
    }
}

fn statuses(record: &Value) -> Vec<&str> {
    record["items"]
        .as_array()
        .unwrap()
        .iter()
        .map(|i| i["status"].as_str().unwrap())
        .collect()
}

#[test]
fn a_run_asks_for_the_plan_then_runs_each_item_once_in_order() {
    let temp = tempfile::tempdir().unwrap();
    let fake = Fake::new(vec![
        Ok(json!({"items": [
            {"bot": null, "scope": "general"},
            {"bot": "video", "scope": "p-1"},
            {"bot": "video", "scope": "p-2"},
        ]})),
        Ok(json!({"status": "completed", "summary": "改了 2 行"})),
        Err(CallFailure::Rejected("范围已不存在".into())),
        Ok(json!({"status": "conflict", "summary": "档案已被改动"})),
    ]);
    let mut auto_job = job(temp.path(), AUTO_IDLE_MINUTES, 1);
    auto_job.min_sessions = AUTO_BATCH_MIN_SESSIONS;
    auto_job.since = Some("2026-12-13T11:00:00");
    let record = run::run(&auto_job, &fake);
    assert_eq!(statuses(&record), ["completed", "failed", "conflict"]);
    assert_eq!(record["state"], "finished");
    assert_eq!(record["items"][1]["summary"], "范围已不存在");
    let calls = fake.calls.borrow();
    assert_eq!(
        calls[0],
        json!({
            "action": "dream_plan",
            "lang": "zh",
            "day": "2026-12-14",
            "idle_minutes": 120,
            "lookback_days": 1,
            "min_sessions": 3,
            "since": "2026-12-13T11:00:00",
        })
    );
    assert_eq!(
        calls[2],
        json!({
            "action": "dream_run", "day": "2026-12-14", "bot": "video", "scope": "p-1",
            "seat": "seat-a", "prefilter": true, "lang": "zh", "manager_session_id": "tray-dream",
            "idle_minutes": 120, "lookback_days": 1, "since": "2026-12-13T11:00:00",
        })
    );
    assert_eq!(calls[1]["bot"], Value::Null);
    let runs = store::read_runs(temp.path()).unwrap();
    assert_eq!(runs["last"], record);
    assert_eq!(runs["last_effective"], record);
    // Run had a failed/conflict item, so last_completed_at must NOT be updated and auto_gate_timestamp bypasses 6h.
    assert_eq!(store::last_completed_at(temp.path()), None);
    assert_eq!(store::auto_gate_timestamp(temp.path(), true), None);
}

#[test]
fn empty_plan_and_no_change_runs_preserve_last_useful_result_while_errors_stay_visible() {
    let temp = tempfile::tempdir().unwrap();
    // 1. A real change sets both `last` and `last_effective`.
    let fake_change = Fake::new(vec![
        Ok(json!({"items": [{"bot": null, "scope": "general"}]})),
        Ok(
            json!({"status": "completed", "summary": "通用记忆 2026-12-14：1 个来源，work.md +2/-0。"}),
        ),
    ]);
    let effective = run::run(&job(temp.path(), AUTO_IDLE_MINUTES, 0), &fake_change);
    let runs = store::read_runs(temp.path()).unwrap();
    assert_eq!(runs["last"], effective);
    assert_eq!(runs["last_effective"], effective);
    assert_eq!(
        store::last_completed_at(temp.path()).as_deref(),
        Some("2026-12-14T23:30:00Z")
    );

    // 2. An empty-plan background poll does NOT overwrite `last` or `last_effective`.
    let fake_empty = Fake::new(vec![Ok(json!({"items": []}))]);
    let empty_rec = run::run(&job(temp.path(), AUTO_IDLE_MINUTES, 0), &fake_empty);
    assert_eq!(empty_rec["items"].as_array().unwrap().len(), 0);
    assert_eq!(fake_empty.calls.borrow().len(), 1);
    let runs = store::read_runs(temp.path()).unwrap();
    assert_eq!(runs["last"], effective);
    assert_eq!(runs["last_effective"], effective);
    assert_eq!(
        store::last_completed_at(temp.path()).as_deref(),
        Some("2026-12-14T23:30:00Z")
    );

    // 3. A subsequent error stays visible in `last`, while `last_effective` is still preserved.
    let fake_err = Fake::new(vec![Err(CallFailure::Rejected("服务不可用".into()))]);
    let err_rec = run::run(&job(temp.path(), AUTO_IDLE_MINUTES, 0), &fake_err);
    assert!(err_rec["error"].as_str().unwrap().contains("服务不可用"));
    let runs = store::read_runs(temp.path()).unwrap();
    assert_eq!(runs["last"], err_rec);
    assert_eq!(runs["last_effective"], effective);

    // 4. An automatic empty-plan poll does NOT wipe out the prior error or overwrite `last_effective`.
    let fake_auto_empty = Fake::new(vec![Ok(json!({"items": []}))]);
    run::run(&job(temp.path(), AUTO_IDLE_MINUTES, 0), &fake_auto_empty);
    let runs = store::read_runs(temp.path()).unwrap();
    assert_eq!(runs["last"], err_rec);
    assert_eq!(runs["last_effective"], effective);

    // 5. A manual run with empty plan records `last` (no new items) while keeping `last_effective`.
    let fake_manual_empty = Fake::new(vec![Ok(json!({"items": []}))]);
    let manual_empty = run::run(&job(temp.path(), 0, 0), &fake_manual_empty);
    assert_eq!(manual_empty["trigger"], "manual");
    let runs = store::read_runs(temp.path()).unwrap();
    assert_eq!(runs["last"], manual_empty);
    assert_eq!(runs["last_effective"], effective);

    // 6. An auto run that actually executes items with no changes updates `last` while keeping `last_effective`.
    let fake_auto_nochange = Fake::new(vec![
        Ok(json!({"items": [{"bot": null, "scope": "general"}]})),
        Ok(json!({"status": "completed", "summary": "通用记忆 2026-12-14：1 个来源，没有改动。"})),
    ]);
    let auto_nochange = run::run(&job(temp.path(), AUTO_IDLE_MINUTES, 0), &fake_auto_nochange);
    let runs = store::read_runs(temp.path()).unwrap();
    assert_eq!(runs["last"], auto_nochange);
    assert_eq!(runs["last_effective"], effective);
    assert_eq!(
        store::auto_gate_timestamp(temp.path(), true).as_deref(),
        Some("2026-12-14T23:30:00Z")
    );
}

#[test]
fn last_completed_at_and_auto_gate_handle_specialist_only_skipped_not_run_conflict_and_legacy_file()
{
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();

    // Legacy dream-runs.json without `last_completed_at` reads cleanly as None.
    fs::write(
        root.join("dream-runs.json"),
        json!({"version": 1, "auto_day": null, "last": null, "last_effective": null}).to_string(),
    )
    .unwrap();
    assert_eq!(store::last_completed_at(root), None);
    assert_eq!(store::auto_gate_timestamp(root, true), None);

    // Specialist-only completed run must NOT set last_completed_at.
    let specialist_only = Fake::new(vec![
        Ok(json!({"items": [{"bot": "video", "scope": "p-1"}]})),
        Ok(json!({"status": "completed", "summary": "新增 1 条方法"})),
    ]);
    run::run(&job(root, AUTO_IDLE_MINUTES, 1), &specialist_only);
    assert_eq!(store::last_completed_at(root), None);

    // General skipped run must NOT set last_completed_at.
    let general_skipped = Fake::new(vec![
        Ok(json!({"items": [{"bot": null, "scope": "general"}]})),
        Ok(json!({"status": "skipped", "summary": "没有新增来源"})),
    ]);
    run::run(&job(root, AUTO_IDLE_MINUTES, 1), &general_skipped);
    assert_eq!(store::last_completed_at(root), None);

    // General completed followed by a `not_run` specialist item must NOT set last_completed_at.
    let not_run_rec = json!({
        "day": "2026-12-14",
        "trigger": "auto",
        "started_at": "2026-12-14T23:00:00Z",
        "finished_at": "2026-12-14T23:01:00Z",
        "state": "finished",
        "error": null,
        "items": [
            {"bot": null, "scope": "general", "status": "completed", "summary": "ok"},
            {"bot": "video", "scope": "p-1", "status": "not_run", "summary": "正在更新"},
        ],
    });
    store::write_settled(root, &not_run_rec).unwrap();
    assert_eq!(store::last_completed_at(root), None);
    assert_eq!(store::auto_gate_timestamp(root, true), None);

    // Clean general completed run sets both last_completed_at and auto_gate_timestamp.
    let clean_general = Fake::new(vec![
        Ok(json!({"items": [{"bot": null, "scope": "general"}]})),
        Ok(json!({"status": "completed", "summary": "ok"})),
    ]);
    run::run(&job(root, 0, 0), &clean_general);
    assert_eq!(
        store::last_completed_at(root).as_deref(),
        Some("2026-12-14T23:30:00Z")
    );
    assert_eq!(
        store::auto_gate_timestamp(root, true).as_deref(),
        Some("2026-12-14T23:30:00Z")
    );

    // Subsequent manual conflict keeps last_completed_at but makes auto_gate_timestamp return None
    // so pending_ops recovery is not blocked for 6 hours.
    let conflict_run = Fake::new(vec![
        Ok(json!({"items": [{"bot": null, "scope": "general"}]})),
        Ok(json!({"status": "conflict", "summary": "并发改动"})),
    ]);
    run::run(&job(root, 0, 0), &conflict_run);
    assert_eq!(
        store::last_completed_at(root).as_deref(),
        Some("2026-12-14T23:30:00Z")
    );
    assert_eq!(store::auto_gate_timestamp(root, true), None);

    // Subsequent run with a `not_run` item after an existing last_completed_at also bypasses 6h gating
    // without overwriting last_completed_at.
    store::write_settled(root, &not_run_rec).unwrap();
    assert_eq!(
        store::last_completed_at(root).as_deref(),
        Some("2026-12-14T23:30:00Z")
    );
    assert_eq!(store::auto_gate_timestamp(root, true), None);
}

#[test]
fn an_unknown_outcome_is_never_counted_as_done_and_stops_the_rest() {
    let temp = tempfile::tempdir().unwrap();
    let fake = Fake::new(vec![
        Ok(json!({"items": [{"bot": null, "scope": "general"}, {"bot": "video", "scope": "p-1"}]})),
        Err(CallFailure::Unknown("本地服务调用超时（7200 秒）".into())),
    ]);
    let record = run::run(&job(temp.path(), 0, 0), &fake);
    assert_eq!(statuses(&record), ["unknown", "not_run"]);
    assert_eq!(fake.calls.borrow().len(), 2);
    // The service may still be finishing: the run keeps its slot until the service is safe.
    assert_eq!(*fake.waited.borrow(), 1);
    std::fs::remove_file(temp.path().join("dream-runs.json")).unwrap();
    // A status outside the protocol is unknown too.
    let fake = Fake::new(vec![
        Ok(json!({"items": [{"bot": null, "scope": "general"}]})),
        Ok(json!({"status": "started"})),
    ]);
    assert_eq!(
        statuses(&run::run(&job(temp.path(), 0, 0), &fake)),
        ["unknown"]
    );
}

#[test]
fn a_bad_plan_a_draining_update_or_a_missing_seat_runs_nothing() {
    let temp = tempfile::tempdir().unwrap();
    let fake = Fake::new(vec![Err(CallFailure::Rejected("计划被拒".into()))]);
    let record = run::run(&job(temp.path(), 0, 0), &fake);
    assert!(record["error"].as_str().unwrap().contains("计划被拒"));
    for plan in [
        json!({"items": [{"bot": "steward", "scope": "p"}]}),
        json!({"items": [{"bot": null, "scope": "p"}]}),
        json!({"items": [{"bot": "", "scope": "p"}]}),
        json!({"items": [{"bot": "a", "scope": "p"}, {"bot": "a", "scope": "p"}]}),
        json!({}),
    ] {
        let fake = Fake::new(vec![Ok(plan.clone())]);
        let record = run::run(&job(temp.path(), 0, 0), &fake);
        assert!(
            record["error"].as_str().unwrap().contains("格式不对"),
            "{plan}"
        );
        assert_eq!(fake.calls.borrow().len(), 1);
    }
    let mut fake = Fake::new(vec![]);
    fake.blocked = Some("更新进行中".into());
    assert_eq!(
        run::run(&job(temp.path(), 0, 0), &fake)["error"],
        "更新进行中"
    );
    let mut fake = Fake::new(vec![]);
    fake.missing = Some("原先选的工位已不可用".into());
    let record = run::run(&job(temp.path(), 0, 0), &fake);
    assert!(record["error"].as_str().unwrap().contains("工位"));
    assert!(fake.calls.borrow().is_empty());
    assert_eq!(*fake.waited.borrow(), 0);
}

#[test]
fn only_writable_seats_can_dream() {
    let table = json!({"seats": [
        {"id": "s-writer", "access": "write"},
        {"id": "s-reader", "access": "read"},
        {"id": "explorer-easy", "access": "read"},
        {"id": "worker-hard", "access": "write"},
    ]});
    assert_eq!(super::seat_access(Some(&table), "s-writer"), Some("write"));
    assert_eq!(super::seat_access(Some(&table), "s-reader"), Some("read"));
    assert_eq!(
        super::seat_access(Some(&table), "explorer-easy"),
        Some("read")
    );
    assert_eq!(
        super::seat_access(Some(&table), "worker-hard"),
        Some("write")
    );
    // A group seat not in the table, review slots and anything unknown cannot dream.
    assert_eq!(super::seat_access(Some(&table), "worker-easy"), None);
    assert_eq!(super::seat_access(Some(&table), "review-1"), None);
    assert_eq!(super::seat_access(None, "worker-hard"), None);
}

#[test]
fn forgetting_the_seat_keeps_the_time_and_turns_auto_organize_off() {
    let temp = tempfile::tempdir().unwrap();
    // Nothing saved, or a damaged file: nothing to forget and nothing written.
    super::forget_seat(temp.path()).unwrap();
    assert!(!temp.path().join("dream-schedule.json").exists());
    fs::write(temp.path().join("dream-schedule.json"), "{broken").unwrap();
    super::forget_seat(temp.path()).unwrap();
    assert_eq!(
        fs::read_to_string(temp.path().join("dream-schedule.json")).unwrap(),
        "{broken"
    );
    let saved = json!({"version": 1, "enabled": true, "time": "04:00", "prefilter": false,
        "seat": "worker-hard", "since": "2026-12-01T00:00:00"});
    fs::write(temp.path().join("dream-schedule.json"), saved.to_string()).unwrap();
    super::forget_seat(temp.path()).unwrap();
    let after: Value =
        serde_json::from_slice(&fs::read(temp.path().join("dream-schedule.json")).unwrap())
            .unwrap();
    assert_eq!(
        after,
        json!({"version": 1, "enabled": false, "time": "04:00", "prefilter": false,
            "since": null})
    );
}

#[test]
fn a_run_left_running_by_a_gone_tray_reads_as_interrupted_with_unknown_items() {
    let temp = tempfile::tempdir().unwrap();
    let last = json!({"state": "running", "items": [
        {"bot": null, "scope": "general", "status": "completed"},
        {"bot": "video", "scope": "p", "status": "running"},
        {"bot": "video", "scope": "q", "status": "pending"},
    ]});
    store::write_last(temp.path(), &last, Some(day("2026-12-13"))).unwrap();
    store::settle_interrupted(temp.path());
    let runs = store::read_runs(temp.path()).unwrap();
    assert_eq!(runs["last"]["state"], "interrupted");
    assert_eq!(statuses(&runs["last"]), ["completed", "unknown", "unknown"]);
}

#[test]
fn one_dream_at_a_time_and_a_running_dream_blocks_updates() {
    let runtime = BotRuntime::default();
    assert!(runtime.update_preflight_blockers().is_empty());
    let hold = runtime.hold_dream().expect("free slot");
    assert!(runtime.hold_dream().is_none());
    assert!(runtime.dreaming());
    let blockers = runtime.update_preflight_blockers();
    assert!(
        blockers.iter().any(|b| b.kind == "memory_dream"),
        "{blockers:?}"
    );
    assert!(!runtime.recycle_idle_client());
    drop(hold);
    assert!(!runtime.dreaming());
    assert!(runtime.update_preflight_blockers().is_empty());
}

#[cfg(unix)]
#[test]
fn a_long_private_call_tells_a_rejection_from_an_unknown_outcome() {
    use std::os::unix::fs::PermissionsExt;
    let temp = tempfile::tempdir().unwrap();
    let fake_mcp = temp.path().join("fake-agentnave-mcp");
    std::fs::write(
        &fake_mcp,
        r#"#!/usr/bin/env python3
import json, sys, time
for line in sys.stdin:
    msg = json.loads(line)
    mid = msg.get("id")
    if msg.get("method") == "initialize":
        out = {"protocolVersion": "2025-03-26", "capabilities": {}}
    elif msg.get("method") == "tools/call":
        action = msg["params"]["arguments"]["action"]
        if action == "dream_plan":
            out = {"isError": True, "content": [{"type": "text", "text": "no plan"}]}
        else:
            time.sleep(2)
            out = {"structuredContent": {"status": "completed", "summary": "late"}}
    else:
        continue
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": out}) + "\n")
    sys.stdout.flush()
"#,
    )
    .unwrap();
    std::fs::set_permissions(&fake_mcp, std::fs::Permissions::from_mode(0o755)).unwrap();
    let runtime = BotRuntime::with_launcher(fake_mcp);
    let call = |action: &str, timeout| {
        runtime.call_tool_waiting(
            temp.path(),
            None,
            None,
            "bot_memory_action",
            json!({"action": action}),
            timeout,
        )
    };
    assert_eq!(
        call("dream_plan", Duration::from_secs(10)),
        Err(CallFailure::Rejected("no plan".into()))
    );
    assert!(matches!(
        call("dream_run", Duration::from_millis(300)),
        Err(CallFailure::Unknown(_))
    ));
    runtime.shutdown_now();
}

#[test]
fn a_direct_pick_is_flat_strict_and_never_mixed_with_a_seat() {
    let base = json!({"version": 1, "enabled": true, "time": "23:30"});
    let with = |extra: Value| {
        let mut doc = base.clone();
        for (key, value) in extra.as_object().unwrap() {
            doc[key] = value.clone();
        }
        doc
    };
    for bad in [
        json!({"seat": "seat-a", "provider": "claude", "model": "opus"}),
        json!({"seat": "seat-a", "effort": "high"}),
        json!({"provider": "claude"}),
        json!({"model": "opus"}),
        json!({"effort": "high", "account": "work"}),
        json!({"provider": "nope", "model": "m"}),
        json!({"provider": "pi", "account": "work", "model": "m"}),
        json!({"provider": "claude", "model": "opus", "account": "default"}),
        json!({"provider": "claude", "model": " opus"}),
        json!({"provider": "claude", "model": "opus", "effort": ""}),
        json!({"provider": "claude", "model": "opus", "permission": "full"}),
        json!({"provider": "claude", "model": "opus", "path": "/bin/claude"}),
    ] {
        assert!(store::validate(&with(bad.clone())).is_err(), "{bad}");
    }
    // Nothing picked: it may be saved off, never on.
    assert!(store::validate(&with(json!({"enabled": false}))).is_ok());
    assert!(store::validate(&with(json!({"provider": null, "seat": null}))).is_err());
    let picked = store::validate(&with(
        json!({"provider": "claude", "model": "opus", "seat": null}),
    ))
    .unwrap();
    assert_eq!(picked.target, Some(direct(None, None)));
    let full = store::validate(&with(
        json!({"provider": "claude", "account": "work", "model": "opus", "effort": "high"}),
    ))
    .unwrap();
    assert_eq!(full.target, Some(direct(Some("work"), Some("high"))));
}

#[test]
fn a_legacy_seat_schedule_reads_as_before_and_picking_anew_drops_the_seat() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    // A file written before direct picks existed.
    std::fs::write(
        root.join("dream-schedule.json"),
        r#"{"version":1,"enabled":true,"time":"23:30","seat":"seat-a","prefilter":false,"since":"2026-12-01T10:00:00"}"#,
    )
    .unwrap();
    let legacy = store::read_schedule(root).unwrap();
    assert_eq!(legacy.target, Some(seat_a()));
    let shown = store::schedule_json(&legacy);
    assert_eq!(shown["seat"], "seat-a");
    assert_eq!(shown["provider"], Value::Null);
    let page = json!({"version": 1, "enabled": true, "time": "23:30", "seat": null,
        "provider": "claude", "account": null, "model": "opus", "effort": "high"});
    let next = store::validate(&page).unwrap();
    store::save_schedule(root, &next, at("2026-12-14 12:00")).unwrap();
    let raw: Value =
        serde_json::from_slice(&std::fs::read(root.join("dream-schedule.json")).unwrap()).unwrap();
    assert!(raw.get("seat").is_none(), "{raw}");
    assert_eq!(raw["provider"], "claude");
    assert_eq!(raw["account"], Value::Null);
    assert_eq!(raw["model"], "opus");
    assert_eq!(raw["effort"], "high");
    // Same time and still on: catch-up keeps its start.
    assert_eq!(raw["since"], "2026-12-01T10:00:00");
    assert_eq!(
        store::read_schedule(root).unwrap().target,
        Some(direct(None, Some("high")))
    );
    let mut get = page.clone();
    get.as_object_mut().unwrap().remove("seat");
    get["prefilter"] = json!(false);
    assert_eq!(
        store::schedule_json(&store::read_schedule(root).unwrap()),
        get
    );
}

#[test]
fn the_page_cannot_pick_a_new_seat_and_a_kept_one_must_still_be_there_to_turn_on() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let schedule = |enabled, target| Schedule {
        enabled,
        target: Some(target),
        ..Schedule::default()
    };
    let other = Target::Seat("seat-b".into());
    assert!(
        super::save_problem(root, Some(&seat_a()), &schedule(false, other.clone()))
            .unwrap()
            .contains("不能再选工位")
    );
    assert!(super::save_problem(root, None, &schedule(false, seat_a())).is_some());
    // Kept as it was: other fields still save; turning it on needs the seat to exist.
    assert_eq!(
        super::save_problem(root, Some(&seat_a()), &schedule(false, seat_a())),
        None
    );
    assert!(
        super::save_problem(root, Some(&seat_a()), &schedule(true, seat_a()))
            .unwrap()
            .contains("工位已不可用")
    );
    // An unchanged direct pick stays turn-off-able without asking any CLI...
    let pick = direct(Some("work"), None);
    assert_eq!(
        super::save_problem_with(root, Some(&pick), &schedule(false, pick.clone()), || {
            panic!("turning off an unchanged direct pick must not probe CLIs")
        }),
        None
    );
    // ...but turning it ON (false -> true) re-checks account and model catalog, rejecting invalid picks.
    assert!(
        super::save_problem_with(root, Some(&pick), &schedule(true, pick.clone()), || {
            panic!("missing account should reject before probing CLIs")
        })
        .unwrap()
        .contains("账号 work")
    );
    let default_pick = direct(None, None);
    assert!(
        super::save_problem_with(
            root,
            Some(&default_pick),
            &schedule(true, default_pick.clone()),
            || json!({"claude": {"installed": false, "models": []}}),
        )
        .unwrap()
        .contains("未安装")
    );
    // Repairing an invalid saved pick by choosing a valid direct target succeeds.
    assert_eq!(
        super::save_problem_with(
            root,
            Some(&pick),
            &schedule(true, default_pick.clone()),
            || json!({"claude": {"installed": true, "models": [{"id": "opus"}]}}),
        ),
        None
    );
    // A new pick naming an account this machine does not have is refused before any probe.
    assert!(
        super::save_problem(root, Some(&seat_a()), &schedule(true, pick.clone()))
            .unwrap()
            .contains("账号 work")
    );
    assert!(super::target_missing(root, &pick).is_some());
    assert_eq!(super::target_missing(root, &direct(None, None)), None);
}

#[test]
fn a_direct_pick_must_be_in_the_loaded_catalog() {
    use super::catalog::model_problem;
    let detected = json!({
        "claude": {"installed": true, "efforts": ["low", "medium", "high"], "models": [
            {"id": "opus", "label": "Opus"},
            {"id": "haiku", "label": "Haiku", "efforts": []},
        ]},
        "codex": {"installed": true, "error": "探测失败", "models": [], "efforts": []},
        "grok": {"installed": false, "models": [{"id": "g"}]},
    });
    let members = json!({
        "version": 1,
        "modes": {
            "task": {
                "claude": {"models": [], "overrides": {"haiku": {"effort": "max"}}},
                "codex": {"models": []},
            },
            "discussion": {},
        },
        "clis": {
            "codex": {"models": {"gpt": {"efforts": ["xhigh"]}}, "allowed_models": ["gpt"]},
            "claude": {"models": {"opus": {"efforts": ["low", "medium"]}}},
        }
    });
    let check =
        |provider, model, effort| model_problem(provider, model, effort, &detected, Some(&members));
    assert_eq!(check("claude", "opus", None), None);
    assert_eq!(check("claude", "opus", Some("low")), None);
    assert_eq!(check("claude", "opus", Some("medium")), None);
    // Non-empty `clis.<p>.models.<m>.efforts` restricts allowed levels (matching `members.py`).
    assert!(
        check("claude", "opus", Some("high"))
            .unwrap()
            .contains("推理档")
    );
    assert!(
        check("claude", "opus", Some("max"))
            .unwrap()
            .contains("推理档")
    );
    // A model's own empty list replaces its CLI's; scene overrides are ignored (`scenario=False`).
    assert!(check("claude", "haiku", Some("high")).is_some());
    assert!(check("claude", "haiku", Some("max")).is_some());
    assert!(check("claude", "sonnet", None).unwrap().contains("模型"));
    // Without a listing the configured models stand in, within the CLI's allowed pool.
    assert_eq!(check("codex", "gpt", Some("xhigh")), None);
    assert!(check("codex", "other", None).is_some());
    assert!(check("grok", "g", None).unwrap().contains("未安装"));
    assert!(check("pi", "m", None).is_some());

    // Disabled CLI in `members.json` (absent from both `task` and `discussion`) is rejected.
    let disabled_codex = json!({
        "version": 1,
        "modes": {"task": {"claude": {"models": []}}, "discussion": {}},
        "clis": {"codex": {"models": {"gpt": {}}}},
    });
    assert!(
        model_problem("codex", "gpt", None, &detected, Some(&disabled_codex))
            .unwrap()
            .contains("未在应用里启用")
    );
    // When `members.json` is absent or has no `modes`, any installed CLI is allowed (no seats needed).
    assert_eq!(
        model_problem("claude", "opus", Some("high"), &detected, None),
        None
    );

    // Explicit `allowed_models` restricts the pool; explicit `null` lifts legacy scene lists.
    let mut pool = members.clone();
    pool["clis"]["claude"]["allowed_models"] = json!(["opus"]);
    assert!(model_problem("claude", "haiku", None, &detected, Some(&pool)).is_some());

    // Legacy `modes.task.<p>.models` restricts models when `clis.<p>.allowed_models` is omitted.
    let legacy_pool = json!({
        "version": 1,
        "modes": {"task": {"claude": {"models": ["opus"]}}, "discussion": {}},
        "clis": {"claude": {"models": {"opus": {}}}},
    });
    assert_eq!(
        model_problem("claude", "opus", None, &detected, Some(&legacy_pool)),
        None
    );
    assert!(
        model_problem("claude", "haiku", None, &detected, Some(&legacy_pool))
            .unwrap()
            .contains("模型")
    );
    let mut lifted = legacy_pool.clone();
    lifted["clis"]["claude"]["allowed_models"] = Value::Null;
    assert_eq!(
        model_problem("claude", "haiku", None, &detected, Some(&lifted)),
        None
    );

    // Without a listing, a model only an older scene list names is offered too (when CLI is enabled).
    let mut scenes = members.clone();
    scenes["modes"]["task"]
        .as_object_mut()
        .unwrap()
        .remove("codex");
    scenes["modes"]["discussion"] = json!({"codex": {"models": ["old"]}});
    scenes["clis"]["codex"]
        .as_object_mut()
        .unwrap()
        .remove("allowed_models");
    assert_eq!(
        model_problem("codex", "old", None, &detected, Some(&scenes)),
        None
    );
    assert!(
        model_problem("codex", "gpt", None, &detected, Some(&scenes))
            .unwrap()
            .contains("模型")
    );

    // A Codex model saved under its other name matches the listing, the pool and its restricted levels.
    let gateway = json!({"codex": {"installed": true, "efforts": ["low"], "models": [
        {"id": "codex/gpt-9", "aliases": ["gpt-9"], "efforts": ["high"]},
    ]}});
    let aliased = json!({"version": 1, "modes": {}, "clis": {"codex": {
        "models": {"gpt-9": {"efforts": ["xhigh"]}}, "allowed_models": ["gpt-9"]}}});
    for name in ["gpt-9", "codex/gpt-9"] {
        for level in [None, Some("xhigh")] {
            assert_eq!(
                model_problem("codex", name, level, &gateway, Some(&aliased)),
                None,
                "{name} {level:?}"
            );
        }
        assert!(model_problem("codex", name, Some("high"), &gateway, Some(&aliased)).is_some());
        assert!(model_problem("codex", name, Some("low"), &gateway, Some(&aliased)).is_some());
    }
    assert!(model_problem("codex", "codex/gpt-8", None, &gateway, Some(&aliased)).is_some());
}

#[test]
fn manual_dream_success_resets_auto_failure_cooldown_while_failure_keeps_it() {
    use std::time::Instant;
    let mut poller = super::AutoPoller::new();
    let now = Instant::now();
    *poller.next_allowed.lock().unwrap() = now + super::FAILURE_COOLDOWN;

    // A failed, conflicted or unknown manual run must NOT clear the cooldown.
    for failed in [
        json!({"state": "finished", "error": "服务不可用", "items": []}),
        json!({"state": "finished", "error": null, "items": [{"status": "failed"}]}),
        json!({"state": "finished", "error": null, "items": [{"status": "conflict"}]}),
        json!({"state": "finished", "error": null, "items": [{"status": "unknown"}]}),
        json!({"state": "interrupted", "error": null, "items": []}),
    ] {
        super::reset_failure_cooldown_if_ok(&failed);
        poller.sync_gen(now);
        assert!(*poller.next_allowed.lock().unwrap() > now, "{failed}");
    }

    // A successful manual run clears the failure cooldown immediately.
    let ok = json!({
        "state": "finished",
        "error": null,
        "items": [{"bot": null, "scope": "general", "status": "completed", "summary": "ok"}],
    });
    super::reset_failure_cooldown_if_ok(&ok);
    poller.sync_gen(now);
    assert_eq!(*poller.next_allowed.lock().unwrap(), now);
}

#[test]
fn repo_lessons_is_off_unless_saved_on_and_only_reaches_the_general_item() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    // Missing (new installs and older files) reads as off; a bad type is refused.
    assert!(!Schedule::default().repo_lessons);
    let old = json!({"version": 1, "enabled": false, "provider": "claude", "model": "opus"});
    fs::write(root.join("dream-schedule.json"), old.to_string()).unwrap();
    assert!(!store::read_schedule(root).unwrap().repo_lessons);
    assert!(store::validate(&json!({"version": 1, "repo_lessons": "yes"})).is_err());

    // Saved only while on, so a file that never turned it on keeps its old shape.
    let on = store::validate(&json!({"version": 1, "repo_lessons": true})).unwrap();
    store::save_schedule(root, &on, at("2026-12-14 10:00")).unwrap();
    assert!(store::read_schedule(root).unwrap().repo_lessons);
    assert_eq!(store::schedule_json(&on)["repo_lessons"], true);
    let off = store::validate(&json!({"version": 1, "repo_lessons": false})).unwrap();
    assert!(store::schedule_json(&off).get("repo_lessons").is_none());

    let fake = Fake::new(vec![
        Ok(json!({"items": [{"bot": null, "scope": "general"}, {"bot": "video", "scope": "p-1"}]})),
        Ok(json!({"status": "completed", "summary": ""})),
        Ok(json!({"status": "completed", "summary": ""})),
    ]);
    let job = Job {
        repo_lessons: true,
        ..job(root, 0, 0)
    };
    run::run(&job, &fake);
    let calls = fake.calls.borrow();
    assert!(calls[0].get("repo_lessons").is_none());
    assert_eq!(calls[1]["repo_lessons"], true);
    assert!(calls[2].get("repo_lessons").is_none());
}

#[test]
fn dream_run_carries_the_pick_flat_without_a_seat() {
    let temp = tempfile::tempdir().unwrap();
    let plan = || Ok(json!({"items": [{"bot": null, "scope": "general"}]}));
    let done = || Ok(json!({"status": "completed", "summary": ""}));
    for (target, expected) in [
        (
            direct(None, None),
            json!({"provider": "claude", "model": "opus"}),
        ),
        (
            direct(Some("work"), Some("high")),
            json!({"provider": "claude", "account": "work", "model": "opus", "effort": "high"}),
        ),
    ] {
        let fake = Fake::new(vec![plan(), done()]);
        let job = Job {
            target: &target,
            ..job(temp.path(), 0, 0)
        };
        let record = run::run(&job, &fake);
        let mut want = json!({"action": "dream_run", "day": "2026-12-14", "bot": null,
            "scope": "general", "prefilter": true, "lang": "zh", "manager_session_id": "tray-dream"});
        for (key, value) in expected.as_object().unwrap() {
            want[key] = value.clone();
        }
        assert_eq!(fake.calls.borrow()[1], want);
        assert!(record.get("seat").is_none());
        assert_eq!(record["provider"], "claude");
    }
}

#[test]
fn background_dream_records_stay_hidden_from_office_and_manage_without_hurting_same_title_or_usage()
{
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let dream_ms = crate::data::snapshot::dream_manager_session(None);
    let user_ms = "s-11111111111111111111111111111111";

    // 1. Background dream conversation (same structural shape as both legacy and new dream runs).
    let dream_view = json!({
        "version": 1,
        "summary": {
            "id": "conv-dream-1",
            "title": "通用记忆整理 · 2026-12-14",
            "mode": "task",
            "host": null,
            "manager_session": dream_ms,
            "status": "succeeded",
            "updated": "2026-12-14T10:00:00Z",
        },
        "director": {
            "tasks": [{
                "id": "t-dream-1",
                "provider": "claude",
                "model": "opus",
                "role": "dream",
                "status": "succeeded",
                "prompt": "dream",
            }]
        }
    });
    crate::db::put(
        root,
        "conv-dream-1",
        &json!({"kind": "task", "title": "通用记忆整理 · 2026-12-14", "created": "2026-12-14T10:00:00Z"}),
        &dream_view,
    );
    // 2. Ordinary user task with the EXACT SAME title (must NOT be hidden!).
    let user_view = json!({
        "version": 1,
        "summary": {
            "id": "conv-user-1",
            "title": "通用记忆整理 · 2026-12-14",
            "mode": "task",
            "host": "claude",
            "manager_session": user_ms,
            "status": "succeeded",
            "updated": "2026-12-14T10:05:00Z",
        },
        "director": {
            "tasks": [{
                "id": "t-user-1",
                "provider": "claude",
                "model": "opus",
                "role": "通用执行",
                "status": "succeeded",
                "prompt": "user task with same title",
            }]
        }
    });
    crate::db::put(
        root,
        "conv-user-1",
        &json!({"kind": "task", "title": "通用记忆整理 · 2026-12-14", "created": "2026-12-14T10:05:00Z"}),
        &user_view,
    );
    let conn = crate::db::write(root).unwrap().unwrap();
    conn.execute(
        "UPDATE conversations SET host = NULL, manager_session = ?1 WHERE id = 'conv-dream-1'",
        [&dream_ms],
    )
    .unwrap();
    conn.execute(
        "UPDATE conversations SET host = 'claude', manager_session = ?1 WHERE id = 'conv-user-1'",
        [user_ms],
    )
    .unwrap();
    drop(conn);

    let reader = crate::data::Reader::new(root.to_path_buf());
    // Office stage & chats hide conv-dream-1, keep conv-user-1.
    let chats: Value = serde_json::from_slice(&reader.respond("/app/chats").body).unwrap();
    let groups = chats["groups"].as_array().unwrap();
    assert_eq!(groups.len(), 1);
    assert_eq!(groups[0]["group"], user_ms);

    let stage: Value = serde_json::from_slice(&reader.respond("/app/stage").body).unwrap();
    let managers = stage["managers"].as_array().unwrap();
    assert_eq!(managers.len(), 1);
    assert_eq!(managers[0]["group"], user_ms);

    assert_eq!(
        reader.respond(&format!("/app/chats/{dream_ms}")).status,
        404
    );

    // Ordinary session management list hides conv-dream-1, keeps conv-user-1.
    let managed = crate::manage::list(root, reader.overview());
    let managed_ids: Vec<&str> = managed["items"]
        .as_array()
        .unwrap()
        .iter()
        .map(|i| i["id"].as_str().unwrap())
        .collect();
    assert_eq!(managed_ids, ["conv-user-1"]);

    // Raw record stays in SQLite and usage attribution still sees both conversations!
    let (usage_snaps, _) = reader.usage_views();
    let usage_ids: Vec<&str> = usage_snaps.iter().map(|s| s.item.id.as_str()).collect();
    assert!(usage_ids.contains(&"conv-dream-1"));
    assert!(usage_ids.contains(&"conv-user-1"));
}

#[test]
fn read_audit_runs_sorts_newest_first_caps_at_30_skips_bad_and_symlinks_and_strips_paths() {
    let temp = tempfile::tempdir().unwrap();
    let runs_dir = temp.path().join("dreams").join("runs");
    std::fs::create_dir_all(&runs_dir).unwrap();

    for idx in 0..35u32 {
        let day = format!("2026-12-{:02}", (idx % 28) + 1);
        let at = format!("2026-12-14T{:02}:{:02}:00Z", idx / 60, idx % 60);
        let rec = json!({
            "version": 1,
            "run_id": format!("run-{idx:02}"),
            "scope": "general",
            "bot": null,
            "day": day,
            "at": at,
            "status": "completed",
            "summary": "ok",
            "digests": [],
            "applied": [],
            "unapplied": [],
            "files": [],
            "undone": false,
            "path": "/Users/secret/should-never-leak.jsonl",
        });
        std::fs::write(
            runs_dir.join(format!("run-{idx:02}.json")),
            serde_json::to_vec(&rec).unwrap(),
        )
        .unwrap();
    }
    std::fs::write(runs_dir.join("corrupt.json"), "{bad").unwrap();
    std::fs::write(runs_dir.join("missing-at.json"), r#"{"run_id":"x"}"#).unwrap();
    #[cfg(unix)]
    {
        let outside = temp.path().join("outside.json");
        std::fs::write(
            &outside,
            r#"{"run_id":"linked","at":"2099-01-01T00:00:00Z","scope":"general"}"#,
        )
        .unwrap();
        std::os::unix::fs::symlink(&outside, runs_dir.join("linked.json")).unwrap();
    }

    let runs = store::read_audit_runs(temp.path(), ALL);
    assert_eq!(runs.len(), 30);
    assert_eq!(runs[0]["run_id"], "run-34");
    assert_eq!(runs[29]["run_id"], "run-05");
    assert!(runs.iter().all(|r| r.get("path").is_none()));
    assert!(runs.iter().all(|r| r["run_id"] != "linked"));
}

#[test]
fn resolve_memory_page_and_obsidian_detection_enforce_boundaries() {
    let temp = tempfile::tempdir().unwrap();
    let vault = temp.path().join("Vault");
    let mem_root = vault.join("agents-memory");
    std::fs::create_dir_all(mem_root.join("work")).unwrap();
    std::fs::write(mem_root.join("work.md"), "# Work\n").unwrap();
    std::fs::write(mem_root.join("work/sub.md"), "# Sub\n").unwrap();
    std::fs::write(mem_root.join("notes.txt"), "txt").unwrap();
    std::fs::write(mem_root.join(".hidden.md"), "hidden").unwrap();

    assert!(super::resolve_memory_page(&mem_root, "work.md").is_ok());
    assert!(super::resolve_memory_page(&mem_root, "work/sub.md").is_ok());
    for bad in [
        "",
        "../outside.md",
        "/etc/passwd",
        "work.txt",
        ".hidden.md",
        "missing.md",
        "work\\sub.md",
    ] {
        assert!(super::resolve_memory_page(&mem_root, bad).is_err(), "{bad}");
    }
    #[cfg(unix)]
    {
        let outside = temp.path().join("outside.md");
        std::fs::write(&outside, "secret").unwrap();
        std::os::unix::fs::symlink(&outside, mem_root.join("escape.md")).unwrap();
        assert!(super::resolve_memory_page(&mem_root, "escape.md").is_err());
    }

    assert!(!super::has_obsidian_vault(&mem_root));
    std::fs::create_dir_all(vault.join(".obsidian")).unwrap();
    assert!(super::has_obsidian_vault(&mem_root));

    let url = super::obsidian_open_url(&mem_root.join("work.md"));
    assert!(url.starts_with("obsidian://open?path="));
    assert!(url.contains("work.md"));
    assert!(!url.contains(' '));
    #[cfg(windows)]
    {
        assert!(
            !super::resolve_memory_page(&mem_root, "work.md")
                .unwrap()
                .to_string_lossy()
                .starts_with(r"\\?\")
        );
        for (path, encoded) in [
            (
                r"\\?\C:\A & B\%var%^.md",
                "C%3A%2FA%20%26%20B%2F%25var%25%5E.md",
            ),
            (
                r"\\?\UNC\server\share\work.md",
                "%2F%2Fserver%2Fshare%2Fwork.md",
            ),
        ] {
            assert_eq!(
                super::obsidian_open_url(std::path::Path::new(path)),
                format!("obsidian://open?path={encoded}")
            );
        }
    }
}

#[test]
fn read_audit_runs_retains_older_runs_with_pending_adoptable_proposals() {
    let temp = tempfile::tempdir().unwrap();
    let runs_dir = temp.path().join("dreams").join("runs");
    std::fs::create_dir_all(&runs_dir).unwrap();

    // Write 35 newer runs plus 1 older run that still has an unadopted proposal.
    for i in 1..=35 {
        let doc = json!({
            "version": 1,
            "run_id": format!("run-{i:02}"),
            "scope": "general",
            "bot": null,
            "day": "2026-12-15",
            "at": format!("2026-12-15T00:{:02}:00Z", i),
            "status": "completed",
            "applied": [],
            "unapplied": [],
        });
        std::fs::write(runs_dir.join(format!("run-{i:02}.json")), doc.to_string()).unwrap();
    }
    let pending_old = json!({
        "version": 1,
        "run_id": "run-old-pending",
        "scope": "general",
        "bot": null,
        "day": "2026-10-01",
        "at": "2026-10-01T00:00:00Z",
        "status": "completed",
        "applied": [],
        "unapplied": [{
            "page": "preferences.md",
            "action": "add",
            "new_text": "- [stated] 一直显示直到采纳 [2026-10-01]",
            "adoptable": true,
            "adopted": false,
        }],
    });
    std::fs::write(
        runs_dir.join("run-old-pending.json"),
        pending_old.to_string(),
    )
    .unwrap();

    let runs = store::read_audit_runs(temp.path(), ALL);
    assert_eq!(runs.len(), 31);
    assert_eq!(runs[0]["run_id"], "run-35");
    assert_eq!(runs[30]["run_id"], "run-old-pending");

    // V16 / M2: An older (>30) run whose resident-page proposal was adopted within 24h stays
    // visible in the rolling memory list until the 24h regret window expires or it is reverted.
    let now_us = crate::time_format::timestamp("2026-12-15T12:00:00Z").unwrap();
    let recent_adopted = json!({
        "version": 1,
        "run_id": "run-old-recent-adopt",
        "scope": "general",
        "bot": null,
        "day": "2026-10-02",
        "at": "2026-10-02T00:00:00Z",
        "status": "completed",
        "applied": [],
        "unapplied": [{
            "page": "preferences.md",
            "action": "add",
            "new_text": "- [stated] 刚采纳进滚动记忆 [2026-10-02]",
            "adoptable": true,
            "adopted": true,
            "adopted_at": "2026-12-15T06:00:00Z",
        }],
    });
    let expired_adopted = json!({
        "version": 1,
        "run_id": "run-old-expired-adopt",
        "scope": "general",
        "bot": null,
        "day": "2026-10-03",
        "at": "2026-10-03T00:00:00Z",
        "status": "completed",
        "applied": [],
        "unapplied": [{
            "page": "preferences.md",
            "action": "add",
            "new_text": "- [stated] 已过24小时 [2026-10-03]",
            "adoptable": true,
            "adopted": true,
            "adopted_at": "2026-12-13T00:00:00Z",
        }],
    });
    std::fs::write(
        runs_dir.join("run-old-recent-adopt.json"),
        recent_adopted.to_string(),
    )
    .unwrap();
    std::fs::write(
        runs_dir.join("run-old-expired-adopt.json"),
        expired_adopted.to_string(),
    )
    .unwrap();

    let runs_at = store::read_audit_runs_at(temp.path(), now_us, ALL);
    let ids: Vec<&str> = runs_at
        .iter()
        .filter_map(|r| r["run_id"].as_str())
        .collect();
    assert!(ids.contains(&"run-old-pending"));
    assert!(ids.contains(&"run-old-recent-adopt"));
    assert!(!ids.contains(&"run-old-expired-adopt"));
}

#[test]
fn collect_disabled_apps_validates_normalizes_omits_when_empty_and_roundtrips() {
    let default_json = store::schedule_json(&Schedule::default());
    assert!(default_json.get("collect_disabled_apps").is_none());

    // Invalid types are rejected
    assert!(store::validate(&json!({"version": 1, "collect_disabled_apps": "zcode"})).is_err());
    assert!(store::validate(&json!({"version": 1, "collect_disabled_apps": [123]})).is_err());

    // Normalizes case, trims, deduplicates, sorts, and filters invalid entries
    let parsed = store::validate(&json!({
        "version": 1,
        "enabled": false,
        "collect_disabled_apps": [" ZCode ", "claude", "zcode", "", "bad/path", "codex@work", "bad space"]
    }))
    .unwrap();
    assert_eq!(
        parsed.collect_disabled_apps,
        vec!["claude", "codex@work", "zcode"]
    );

    let temp = tempfile::tempdir().unwrap();
    let now = NaiveDate::from_ymd_opt(2026, 12, 18)
        .unwrap()
        .and_hms_opt(22, 0, 0)
        .unwrap();
    store::save_schedule(temp.path(), &parsed, now).unwrap();
    let loaded = store::read_schedule(temp.path()).unwrap();
    assert_eq!(
        loaded.collect_disabled_apps,
        vec!["claude", "codex@work", "zcode"]
    );

    // Clearing omits the field from disk again
    let cleared = store::validate(&json!({
        "version": 1,
        "enabled": false,
        "collect_disabled_apps": []
    }))
    .unwrap();
    store::save_schedule(temp.path(), &cleared, now).unwrap();
    let raw: Value =
        serde_json::from_slice(&std::fs::read(temp.path().join("dream-schedule.json")).unwrap())
            .unwrap();
    assert!(raw.get("collect_disabled_apps").is_none());
}

/// General memory and specialists dream under their own switch; the automatic cadence of one never
/// waits for the other (ADR-0181).
#[test]
fn specialists_alone_keep_their_own_cadence_and_records() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let settle = |items: Value, at: &str| {
        let record = json!({"day": "2026-12-14", "trigger": "auto", "started_at": at,
            "finished_at": at, "state": "finished", "error": null, "items": items});
        store::write_settled(root, &record).unwrap();
    };
    let item = |bot: Option<&str>, status: &str| json!({"bot": bot, "scope": "s", "status": status, "summary": ""});
    let gate = || store::auto_gate_timestamp(root, false);

    // General runs, done or failed, neither hold specialists back nor start them again.
    settle(json!([item(None, "completed")]), "2026-12-14T01:00:00Z");
    assert_eq!(gate(), None);
    settle(
        json!([item(Some("video"), "completed")]),
        "2026-12-14T02:00:00Z",
    );
    assert_eq!(gate().as_deref(), Some("2026-12-14T02:00:00Z"));
    settle(json!([item(None, "failed")]), "2026-12-14T03:00:00Z");
    assert_eq!(gate().as_deref(), Some("2026-12-14T02:00:00Z"));
    settle(
        json!([item(None, "conflict"), item(Some("video"), "completed")]),
        "2026-12-14T04:00:00Z",
    );
    assert_eq!(gate().as_deref(), Some("2026-12-14T04:00:00Z"));
    settle(
        json!([item(Some("video"), "failed")]),
        "2026-12-14T05:00:00Z",
    );
    assert_eq!(gate(), None);

    let dir = root.join("dreams/runs");
    fs::create_dir_all(&dir).unwrap();
    for (id, bot) in [("a", Value::Null), ("b", json!("video"))] {
        let run = json!({"run_id": id, "at": "2026-12-14T01:00:00Z", "bot": bot});
        fs::write(dir.join(format!("{id}.json")), run.to_string()).unwrap();
    }
    for (general, specialists) in [(false, false), (false, true), (true, false), (true, true)] {
        crate::settings::switch(
            root,
            json!({"memory_dream": general, "specialists": specialists}),
        );
        let kinds = Kinds::of(root);
        assert_eq!(
            kinds,
            Kinds {
                general,
                specialists
            }
        );
        assert_eq!(kinds.any(), general || specialists);
        assert_eq!(kinds.allows("/app/memory/dream/adopt"), general);
        assert_eq!(kinds.allows("/app/memory/dream/undo"), kinds.any());
        let ids: Vec<Value> = store::read_audit_runs(root, kinds)
            .iter()
            .map(|run| run["run_id"].clone())
            .collect();
        assert_eq!(ids.contains(&json!("a")), general);
        assert_eq!(ids.contains(&json!("b")), specialists);
    }
}

#[test]
fn audit_run_projection_sanitizes_status_reason_and_stats_fields() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let runs_dir = root.join("dreams/runs");
    fs::create_dir_all(&runs_dir).unwrap();
    let run = json!({
        "run_id": "20261214T010000Z-a1b2c3d4",
        "at": "2026-12-14T01:00:00Z",
        "bot": null,
        "status": "completed",
        "status_code": "completed",
        "reason_code": "/Users/secret/private/path.md",
        "stats": {
            "sources": 2,
            "added": 1,
            "secret_path": "/Users/secret/file.md",
            "removed": "not-a-number"
        }
    });
    fs::write(runs_dir.join("r1.json"), run.to_string()).unwrap();
    let items = store::read_audit_runs(
        root,
        Kinds {
            general: true,
            specialists: true,
        },
    );
    assert_eq!(items.len(), 1);
    assert_eq!(items[0]["status_code"], "completed");
    assert!(items[0].get("reason_code").is_none());
    assert_eq!(items[0]["stats"], json!({"sources": 2, "added": 1}));
}

#[test]
fn dream_run_passes_resolved_ui_language() {
    let temp = tempfile::tempdir().unwrap();
    let target = direct(None, None);
    for lang in ["zh", "en"] {
        crate::preferences::general::with_test_language(lang, || {
            let fake = Fake::new(vec![
                Ok(json!({"items": [{"bot": null, "scope": "general"}]})),
                Ok(json!({"status": "completed", "summary": ""})),
            ]);
            let job = Job {
                target: &target,
                ..job(temp.path(), 0, 0)
            };
            run::run(&job, &fake);
            assert_eq!(fake.calls.borrow()[0]["lang"], lang);
            assert_eq!(fake.calls.borrow()[1]["lang"], lang);
        });
    }
}

#[test]
fn dream_validation_and_page_errors_are_english_without_cjk_in_en_mode() {
    crate::preferences::general::with_test_language("en", || {
        let dir = tempfile::tempdir().unwrap();
        let errors = [
            store::validate(&json!({"version": 1, "enabled": true})).unwrap_err(),
            store::validate(&json!({"version": 1, "time": "bad"})).unwrap_err(),
            run::plan_items(&json!({})).unwrap_err(),
            super::resolve_memory_page(dir.path(), "../escape.md").unwrap_err(),
            super::resolve_memory_page(dir.path(), "missing.md").unwrap_err(),
        ];
        for err in errors {
            assert!(
                !err.chars().any(|c| ('\u{3400}'..='\u{9fff}').contains(&c)),
                "unexpected CJK in English error: {err}"
            );
            assert!(
                !err.chars().any(|c| "：（）「」、。！？".contains(c)),
                "unexpected Chinese punctuation in English error: {err}"
            );
        }
    });
}
