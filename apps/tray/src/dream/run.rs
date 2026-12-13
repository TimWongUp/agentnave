//! One dream run for one day: ask the service for the plan, then run its items one at a time
//! and record what each one actually returned. Nothing is retried here.

use super::CallFailure;
use super::store;
use chrono::NaiveDate;
use serde_json::{Value, json};
use std::path::Path;
use std::time::Duration;

/// Listing the day's items only reads the service's records.
pub(crate) const PLAN_TIMEOUT: Duration = Duration::from_secs(120);
/// One item is one model task the service runs and settles before answering. The service gives
/// the model itself up to two hours and then still lands or discards its work, so the tray
/// waits longer than that; this is not a retry budget.
pub(crate) const ITEM_TIMEOUT: Duration = Duration::from_secs(150 * 60);
const MANAGER_SESSION: &str = "tray-dream";
const STATUSES: [&str; 4] = ["completed", "skipped", "failed", "conflict"];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Trigger {
    Auto,
    Manual,
}

impl Trigger {
    fn as_str(self) -> &'static str {
        match self {
            Self::Auto => "auto",
            Self::Manual => "manual",
        }
    }
}

/// What a run needs from the outside, so tests can stand in for the service.
pub(crate) trait Backend {
    /// One `bot_memory_action` call.
    fn call(&self, arguments: Value, timeout: Duration) -> Result<Value, CallFailure>;
    /// Why new work may not start now (an update is draining), checked before every call.
    fn blocked(&self) -> Option<String>;
    /// The chosen seat is no longer a configured writable local seat.
    fn seat_missing(&self, seat: &str) -> bool;
    /// After an unknown outcome the service may still be working: keep the dream slot (and so
    /// the restart protection) until the service reports it can restart, or the channel ends.
    fn wait_until_safe(&self);
    fn now(&self) -> String;
}

pub(crate) struct Job<'a> {
    pub root: &'a Path,
    pub day: NaiveDate,
    pub seat: &'a str,
    pub prefilter: bool,
    pub trigger: Trigger,
    /// The scheduled day this run uses up once the service accepts the plan, so the scheduler
    /// never runs it twice.
    pub consume: Option<NaiveDate>,
}

/// Check the plan against the protocol: the general item is `bot: null, scope: "general"`; a
/// specialist item has a non-empty stable id and an opaque scope; no steward, no duplicates.
pub(crate) fn plan_items(plan: &Value) -> Result<Vec<(Option<String>, String)>, String> {
    let items = plan["items"].as_array().ok_or("缺少 items 列表")?;
    let mut out: Vec<(Option<String>, String)> = Vec::new();
    for item in items {
        let scope = item["scope"]
            .as_str()
            .filter(|s| !s.trim().is_empty())
            .ok_or("每项都要有 scope")?;
        let bot = match &item["bot"] {
            Value::Null if scope == "general" => None,
            Value::Null => return Err("通用项的 scope 必须是 general".into()),
            Value::String(bot) if bot.trim().is_empty() => return Err("员工 id 为空".into()),
            Value::String(bot) if bot == crate::bots::STEWARD_BOT_ID => {
                return Err("计划里不能有总管".into());
            }
            Value::String(bot) => Some(bot.clone()),
            _ => return Err("bot 必须是员工 id 或 null".into()),
        };
        let key = (bot, scope.to_owned());
        if out.contains(&key) {
            return Err("计划里有重复项".into());
        }
        out.push(key);
    }
    Ok(out)
}

fn record(job: &Job, started: &str, state: &str, error: Option<&str>, items: &[Value]) -> Value {
    json!({
        "day": job.day.format("%Y-%m-%d").to_string(),
        "trigger": job.trigger.as_str(),
        "seat": job.seat,
        "started_at": started,
        "state": state,
        "error": error,
        "items": items,
    })
}

fn save(job: &Job, last: &Value) {
    if let Err(error) = store::write_last(job.root, last, None) {
        eprintln!("无法记下做梦进度：{error}");
    }
}

fn item_result(outcome: Result<Value, CallFailure>) -> (String, String, bool) {
    match outcome {
        Ok(value) => {
            let summary = value["summary"].as_str().unwrap_or_default().to_owned();
            match value["status"].as_str() {
                Some(status) if STATUSES.contains(&status) => (status.to_owned(), summary, false),
                _ => (
                    "unknown".to_owned(),
                    format!("服务返回了无法识别的结果：{value}"),
                    true,
                ),
            }
        }
        Err(CallFailure::Rejected(error)) => ("failed".to_owned(), error, false),
        Err(CallFailure::Unknown(error)) => ("unknown".to_owned(), error, true),
    }
}

/// Run one day. The returned record is also what was saved last.
pub(crate) fn run(job: &Job, backend: &dyn Backend) -> Value {
    let started = backend.now();
    let mut items: Vec<Value> = Vec::new();
    let finish = |state: &str, error: Option<&str>, items: &[Value]| {
        let mut last = record(job, &started, state, error, items);
        last["finished_at"] = json!(backend.now());
        if let Err(error) = store::write_last(job.root, &last, None) {
            eprintln!("无法记下做梦结果：{error}");
        }
        last
    };
    save(job, &record(job, &started, "running", None, &items));
    if backend.seat_missing(job.seat) {
        return finish(
            "finished",
            Some("所选工位已不可用，请在记忆页重新选择"),
            &items,
        );
    }
    if let Some(reason) = backend.blocked() {
        return finish("finished", Some(&reason), &items);
    }
    let day = job.day.format("%Y-%m-%d").to_string();
    let plan = match backend.call(json!({"action": "dream_plan", "day": day}), PLAN_TIMEOUT) {
        Ok(plan) => plan,
        Err(CallFailure::Rejected(error) | CallFailure::Unknown(error)) => {
            return finish(
                "finished",
                Some(&format!("无法取得做梦计划：{error}")),
                &items,
            );
        }
    };
    let planned = match plan_items(&plan) {
        Ok(planned) => planned,
        Err(error) => {
            return finish(
                "finished",
                Some(&format!("做梦计划格式不对：{error}")),
                &items,
            );
        }
    };
    items = planned
        .iter()
        .map(|(bot, scope)| json!({"bot": bot, "scope": scope, "status": "pending", "summary": ""}))
        .collect();
    // The scheduled day is used up only once the service accepted the plan: an interrupted run
    // from here on shows as unknown and is not run again on its own.
    if let Err(error) = store::write_last(
        job.root,
        &record(job, &started, "running", None, &items),
        job.consume,
    ) {
        eprintln!("无法记下做梦开始：{error}");
    }

    let mut stop: Option<String> = None;
    for (index, (bot, scope)) in planned.iter().enumerate() {
        if let Some(reason) = stop.clone().or_else(|| backend.blocked()) {
            items[index]["status"] = json!("not_run");
            items[index]["summary"] = json!(reason);
            stop = Some(reason);
            continue;
        }
        items[index]["status"] = json!("running");
        save(job, &record(job, &started, "running", None, &items));
        let outcome = backend.call(
            json!({
                "action": "dream_run",
                "day": day,
                "bot": bot,
                "scope": scope,
                "seat": job.seat,
                "prefilter": job.prefilter,
                "manager_session_id": MANAGER_SESSION,
            }),
            ITEM_TIMEOUT,
        );
        let (status, summary, unknown) = item_result(outcome);
        items[index]["status"] = json!(status);
        items[index]["summary"] = json!(summary);
        // The service may still be working on this item: starting the next one would no longer
        // be one at a time.
        if unknown {
            stop = Some("上一项结果未知，本次不再继续".into());
        }
    }
    let last = finish("finished", None, &items);
    if items.iter().any(|item| item["status"] == "unknown") {
        backend.wait_until_safe();
    }
    last
}
