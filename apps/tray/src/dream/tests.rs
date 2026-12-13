use super::run::{self, Backend, Job, Trigger};
use super::store::{self, Schedule, Target};
use super::{CallFailure, due_day};
use crate::bots::BotRuntime;
use chrono::{NaiveDate, NaiveDateTime, NaiveTime};
use serde_json::{Value, json};
use std::cell::RefCell;
use std::collections::VecDeque;
use std::time::Duration;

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
        since: Some(at(since)),
    }
}

#[test]
fn only_the_latest_unrun_slot_since_the_schedule_took_effect_is_due() {
    let schedule = on("23:30", "2026-12-01 10:00");
    // Before today's time the slot is yesterday's; after it, today's.
    assert_eq!(
        due_day(at("2026-12-14 09:00"), &schedule, Some(day("2026-12-10"))),
        Some(day("2026-12-13"))
    );
    assert_eq!(
        due_day(at("2026-12-14 23:31"), &schedule, Some(day("2026-12-13"))),
        Some(day("2026-12-14"))
    );
    assert_eq!(
        due_day(at("2026-12-14 23:31"), &schedule, Some(day("2026-12-14"))),
        None
    );
    // Turned on at 10:00 today: last night's slot is not a missed one.
    let fresh = on("23:30", "2026-12-14 10:00");
    assert_eq!(due_day(at("2026-12-14 11:00"), &fresh, None), None);
    assert_eq!(
        due_day(at("2026-12-14 23:30"), &fresh, None),
        Some(day("2026-12-14"))
    );
    let off = Schedule {
        enabled: false,
        ..schedule
    };
    assert_eq!(due_day(at("2026-12-14 23:31"), &off, None), None);
}

#[test]
fn settings_are_strict_and_moving_the_time_restarts_catch_up() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    assert_eq!(store::read_schedule(root).unwrap(), Schedule::default());
    assert!(!Schedule::default().enabled && !Schedule::default().prefilter);
    for bad in [
        json!({"version": 1, "enabled": true, "time": "23:30", "seat": null}),
        json!({"version": 1, "time": "7:30"}),
        json!({"version": 1, "time": "23:30", "retry": true}),
        json!({"version": 1, "time": "23:30", "seat": " a"}),
        json!({"version": 2, "time": "23:30"}),
    ] {
        assert!(store::validate(&bad).is_err(), "{bad}");
    }
    let page = json!({"version": 1, "enabled": true, "time": "23:30", "seat": "seat-a", "prefilter": true,
        "provider": null, "account": null, "model": null, "effort": null});
    let first = store::validate(&page).unwrap();
    store::save_schedule(root, &first, at("2026-12-14 10:00")).unwrap();
    store::save_schedule(root, &first, at("2026-12-14 12:00")).unwrap();
    let saved = store::read_schedule(root).unwrap();
    assert_eq!(saved.since, Some(at("2026-12-14 10:00")));
    assert!(saved.prefilter);
    assert_eq!(store::schedule_json(&saved), page);
    let moved =
        store::validate(&json!({"version": 1, "enabled": true, "time": "08:00", "seat": "seat-a"}))
            .unwrap();
    store::save_schedule(root, &moved, at("2026-12-14 12:00")).unwrap();
    assert_eq!(
        store::read_schedule(root).unwrap().since,
        Some(at("2026-12-14 12:00"))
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

fn job(root: &std::path::Path, consume: Option<NaiveDate>) -> Job<'_> {
    Job {
        root,
        day: day("2026-12-14"),
        target: &SEAT_A,
        prefilter: true,
        trigger: Trigger::Auto,
        consume,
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
    let record = run::run(&job(temp.path(), Some(day("2026-12-14"))), &fake);
    assert_eq!(statuses(&record), ["completed", "failed", "conflict"]);
    assert_eq!(record["state"], "finished");
    assert_eq!(record["items"][1]["summary"], "范围已不存在");
    let calls = fake.calls.borrow();
    assert_eq!(
        calls[0],
        json!({"action": "dream_plan", "day": "2026-12-14"})
    );
    assert_eq!(
        calls[2],
        json!({
            "action": "dream_run", "day": "2026-12-14", "bot": "video", "scope": "p-1",
            "seat": "seat-a", "prefilter": true, "manager_session_id": "tray-dream",
        })
    );
    assert_eq!(calls[1]["bot"], Value::Null);
    let runs = store::read_runs(temp.path()).unwrap();
    assert_eq!(runs["last"], record);
    assert_eq!(store::auto_day(&runs), Some(day("2026-12-14")));
}

#[test]
fn an_unknown_outcome_is_never_counted_as_done_and_stops_the_rest() {
    let temp = tempfile::tempdir().unwrap();
    let fake = Fake::new(vec![
        Ok(json!({"items": [{"bot": null, "scope": "general"}, {"bot": "video", "scope": "p-1"}]})),
        Err(CallFailure::Unknown("本地服务调用超时（7200 秒）".into())),
    ]);
    let record = run::run(&job(temp.path(), Some(day("2026-12-14"))), &fake);
    assert_eq!(statuses(&record), ["unknown", "not_run"]);
    assert_eq!(fake.calls.borrow().len(), 2);
    // The service may still be finishing: the run keeps its slot until the service is safe.
    assert_eq!(*fake.waited.borrow(), 1);
    // The plan was accepted, so the scheduled day is used up and not run again on its own.
    assert_eq!(
        store::auto_day(&store::read_runs(temp.path()).unwrap()),
        Some(day("2026-12-14"))
    );
    std::fs::remove_file(temp.path().join("dream-runs.json")).unwrap();
    // A status outside the protocol is unknown too.
    let fake = Fake::new(vec![
        Ok(json!({"items": [{"bot": null, "scope": "general"}]})),
        Ok(json!({"status": "started"})),
    ]);
    assert_eq!(
        statuses(&run::run(&job(temp.path(), None), &fake)),
        ["unknown"]
    );
    assert_eq!(
        store::auto_day(&store::read_runs(temp.path()).unwrap()),
        None
    );
}

#[test]
fn a_bad_plan_a_draining_update_or_a_missing_seat_runs_nothing_and_keeps_the_day_due() {
    let temp = tempfile::tempdir().unwrap();
    let today = Some(day("2026-12-14"));
    let fake = Fake::new(vec![Err(CallFailure::Rejected("计划被拒".into()))]);
    let record = run::run(&job(temp.path(), today), &fake);
    assert!(record["error"].as_str().unwrap().contains("计划被拒"));
    for plan in [
        json!({"items": [{"bot": "steward", "scope": "p"}]}),
        json!({"items": [{"bot": null, "scope": "p"}]}),
        json!({"items": [{"bot": "", "scope": "p"}]}),
        json!({"items": [{"bot": "a", "scope": "p"}, {"bot": "a", "scope": "p"}]}),
        json!({}),
    ] {
        let fake = Fake::new(vec![Ok(plan.clone())]);
        let record = run::run(&job(temp.path(), today), &fake);
        assert!(
            record["error"].as_str().unwrap().contains("格式不对"),
            "{plan}"
        );
        assert_eq!(fake.calls.borrow().len(), 1);
    }
    let mut fake = Fake::new(vec![]);
    fake.blocked = Some("更新进行中".into());
    assert_eq!(
        run::run(&job(temp.path(), today), &fake)["error"],
        "更新进行中"
    );
    let mut fake = Fake::new(vec![]);
    fake.missing = Some("原先选的工位已不可用".into());
    let record = run::run(&job(temp.path(), Some(day("2026-12-14"))), &fake);
    assert!(record["error"].as_str().unwrap().contains("工位"));
    assert!(fake.calls.borrow().is_empty());
    // Without an accepted plan the day stays due; the scheduler tries it again only after
    // the next tray start, not every minute.
    assert_eq!(
        store::auto_day(&store::read_runs(temp.path()).unwrap()),
        None
    );
    assert_eq!(*fake.waited.borrow(), 0);
}

#[test]
fn only_writable_seats_can_dream() {
    let decision = json!({"seats": [
        {"id": "writer", "access": "write"},
        {"id": "reader", "access": "read"},
        // A decision seat owns its id even when it looks like a role seat.
        {"id": "explorer-easy", "access": "write"},
    ]});
    assert_eq!(super::seat_access(Some(&decision), "writer"), Some("write"));
    assert_eq!(super::seat_access(Some(&decision), "reader"), Some("read"));
    assert_eq!(
        super::seat_access(Some(&decision), "explorer-easy"),
        Some("write")
    );
    let catalog = crate::orchestration_roles::catalog().as_array().unwrap();
    for access in ["read", "write"] {
        let role = catalog
            .iter()
            .find(|role| role["access"] == access && role["seat_prefix"].is_string())
            .unwrap();
        let id = format!("{}-hard", role["seat_prefix"].as_str().unwrap());
        assert_eq!(super::seat_access(None, &id), Some(access), "{id}");
    }
    // Review slots and anything unknown are read-only for dreaming.
    assert_eq!(super::seat_access(None, "review-1"), None);
    assert_eq!(super::seat_access(None, "explorer-extreme"), None);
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
    assert_eq!(store::auto_day(&runs), Some(day("2026-12-13")));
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
    // An unchanged direct pick is kept without asking any CLI.
    let pick = direct(Some("work"), None);
    assert_eq!(
        super::save_problem(root, Some(&pick), &schedule(true, pick.clone())),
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
        "claude": {"installed": true, "efforts": ["low", "high"], "models": [
            {"id": "opus", "label": "Opus"},
            {"id": "haiku", "label": "Haiku", "efforts": []},
        ]},
        "codex": {"installed": true, "error": "探测失败", "models": [], "efforts": []},
        "grok": {"installed": false, "models": [{"id": "g"}]},
    });
    let members = json!({"version": 1, "modes": {"task": {"claude": {"models": [], "overrides": {"haiku": {"effort": "max"}}}}},
        "clis": {"codex": {"models": {"gpt": {"efforts": ["xhigh"]}}, "allowed_models": ["gpt"]},
                 "claude": {"models": {"opus": {"efforts": ["ultra"]}}}}});
    let check =
        |provider, model, effort| model_problem(provider, model, effort, &detected, Some(&members));
    assert_eq!(check("claude", "opus", None), None);
    assert_eq!(check("claude", "opus", Some("high")), None);
    assert_eq!(check("claude", "opus", Some("ultra")), None);
    assert!(
        check("claude", "opus", Some("max"))
            .unwrap()
            .contains("推理档")
    );
    // A model's own empty list replaces its CLI's; a scene override still counts.
    assert!(check("claude", "haiku", Some("high")).is_some());
    assert_eq!(check("claude", "haiku", Some("max")), None);
    assert!(check("claude", "sonnet", None).unwrap().contains("模型"));
    // Without a listing the configured models stand in, within the CLI's allowed pool.
    assert_eq!(check("codex", "gpt", Some("xhigh")), None);
    assert!(check("codex", "other", None).is_some());
    assert!(check("grok", "g", None).unwrap().contains("未安装"));
    assert!(check("pi", "m", None).is_some());
    let mut pool = members.clone();
    pool["clis"]["claude"]["allowed_models"] = json!(["opus"]);
    assert!(model_problem("claude", "haiku", None, &detected, Some(&pool)).is_some());
    // Without a listing, a model only an older scene list names is offered too.
    let mut scenes = members.clone();
    scenes["modes"]["discussion"] = json!({"codex": {"models": ["old"]}});
    scenes["clis"]["codex"]
        .as_object_mut()
        .unwrap()
        .remove("allowed_models");
    assert_eq!(
        model_problem("codex", "old", None, &detected, Some(&scenes)),
        None
    );
    // A Codex model saved under its other name matches the listing, the pool and its levels.
    let gateway = json!({"codex": {"installed": true, "efforts": ["low"], "models": [
        {"id": "codex/gpt-9", "aliases": ["gpt-9"], "efforts": ["high"]},
    ]}});
    let aliased = json!({"version": 1, "modes": {}, "clis": {"codex": {
        "models": {"gpt-9": {"efforts": ["xhigh"]}}, "allowed_models": ["gpt-9"]}}});
    for name in ["gpt-9", "codex/gpt-9"] {
        for level in [None, Some("high"), Some("xhigh")] {
            assert_eq!(
                model_problem("codex", name, level, &gateway, Some(&aliased)),
                None,
                "{name} {level:?}"
            );
        }
        assert!(model_problem("codex", name, Some("low"), &gateway, Some(&aliased)).is_some());
    }
    assert!(model_problem("codex", "codex/gpt-8", None, &gateway, Some(&aliased)).is_some());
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
            ..job(temp.path(), None)
        };
        let record = run::run(&job, &fake);
        let mut want = json!({"action": "dream_run", "day": "2026-12-14", "bot": null,
            "scope": "general", "prefilter": true, "manager_session_id": "tray-dream"});
        for (key, value) in expected.as_object().unwrap() {
            want[key] = value.clone();
        }
        assert_eq!(fake.calls.borrow()[1], want);
        assert!(record.get("seat").is_none());
        assert_eq!(record["provider"], "claude");
    }
}
