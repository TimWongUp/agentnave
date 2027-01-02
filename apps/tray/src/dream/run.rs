//! One dream run for one day: ask the service for the plan, then run its items one at a time
//! and record what each one actually returned. Nothing is retried here.

use super::CallFailure;
use super::store::{self, Target};
use crate::preferences::general::{current_language, text};
use chrono::NaiveDate;
use serde_json::{Value, json};
use std::path::Path;
use std::time::Duration;

/// Listing the day's items only reads the service's records.
pub(crate) const PLAN_TIMEOUT: Duration = Duration::from_secs(120);
/// The service can run multiple sequential batches at up to two hours each. This is a
/// tray wait limit for the whole item, not the service's per-batch timeout.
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
    /// Why the saved pick cannot run now, from local files only (a legacy seat no longer a
    /// writable local seat, an account no longer registered); never a CLI probe.
    fn target_missing(&self, target: &Target) -> Option<String>;
    /// After an unknown outcome the service may still be working: keep the dream slot (and so
    /// the restart protection) until the service reports it can restart, or the channel ends.
    fn wait_until_safe(&self);
    fn now(&self) -> String;
}

pub(crate) struct Job<'a> {
    pub root: &'a Path,
    pub day: NaiveDate,
    pub target: &'a Target,
    pub prefilter: bool,
    pub trigger: Trigger,
    /// Minimum session idle time in minutes (0 for manual runs; 120 for background auto runs).
    pub idle_minutes: u32,
    /// Cross-day lookback in calendar days (0 for manual / enable day; up to 7 for auto runs).
    pub lookback_days: u32,
    /// Minimum ready idle sessions required for general dreaming in `dream_plan` (0 for manual).
    pub min_sessions: u32,
    /// Local schedule enable timestamp (`YYYY-MM-DDTHH:MM:SS`); auto runs never scan before it.
    pub since: Option<&'a str>,
    /// Let the general item backfill repositories' `docs/lessons.md` (the saved switch).
    pub repo_lessons: bool,
}

/// Check the plan against the protocol: the general item is `bot: null, scope: "general"`; a
/// specialist item has a non-empty stable id and an opaque scope; no steward, no duplicates.
pub(crate) fn plan_items(plan: &Value) -> Result<Vec<(Option<String>, String)>, String> {
    let items = plan["items"]
        .as_array()
        .ok_or_else(|| text("缺少 items 列表", "Missing items list"))?;
    let mut out: Vec<(Option<String>, String)> = Vec::new();
    for item in items {
        let scope = item["scope"]
            .as_str()
            .filter(|s| !s.trim().is_empty())
            .ok_or_else(|| text("每项都要有 scope", "Each item must have a scope"))?;
        let bot = match &item["bot"] {
            Value::Null if scope == "general" => None,
            Value::Null => {
                return Err(text(
                    "通用项的 scope 必须是 general",
                    "General item scope must be general",
                )
                .into());
            }
            Value::String(bot) if bot.trim().is_empty() => {
                return Err(text("员工 id 为空", "Specialist ID is empty").into());
            }
            Value::String(bot) if bot == crate::bots::STEWARD_BOT_ID => {
                return Err(text(
                    "计划里不能有总管",
                    "Dream plan must not include the steward",
                )
                .into());
            }
            Value::String(bot) => Some(bot.clone()),
            _ => {
                return Err(text(
                    "bot 必须是员工 id 或 null",
                    "bot must be a Specialist ID or null",
                )
                .into());
            }
        };
        let key = (bot, scope.to_owned());
        if out.contains(&key) {
            return Err(text("计划里有重复项", "Dream plan contains duplicate items").into());
        }
        out.push(key);
    }
    Ok(out)
}

fn record(job: &Job, started: &str, state: &str, error: Option<&str>, items: &[Value]) -> Value {
    let mut record = json!({
        "day": job.day.format("%Y-%m-%d").to_string(),
        "trigger": job.trigger.as_str(),
        "started_at": started,
        "state": state,
        "error": error,
        "items": items,
    });
    job.target.write_into(&mut record);
    record
}

fn plan_arguments(job: &Job, day: &str) -> Value {
    let mut arguments = json!({
        "action": "dream_plan",
        "lang": current_language(),
        "day": day,
    });
    if job.idle_minutes > 0 {
        arguments["idle_minutes"] = json!(job.idle_minutes);
    }
    if job.lookback_days > 0 {
        arguments["lookback_days"] = json!(job.lookback_days);
    }
    if job.min_sessions > 0 {
        arguments["min_sessions"] = json!(job.min_sessions);
    }
    if let Some(since) = job.since {
        arguments["since"] = json!(since);
    }
    arguments
}

/// One `dream_run` request: the pick goes flat beside the other fields, the direct one without
/// its unset `account`/`effort` and never with a seat.
fn run_arguments(job: &Job, day: &str, bot: Option<&str>, scope: &str) -> Value {
    let mut arguments = json!({
        "action": "dream_run",
        "day": day,
        "bot": bot,
        "scope": scope,
        "prefilter": job.prefilter,
        "lang": current_language(),
        "manager_session_id": MANAGER_SESSION,
    });
    if job.idle_minutes > 0 {
        arguments["idle_minutes"] = json!(job.idle_minutes);
    }
    if job.lookback_days > 0 {
        arguments["lookback_days"] = json!(job.lookback_days);
    }
    if let Some(since) = job.since {
        arguments["since"] = json!(since);
    }
    if job.repo_lessons && bot.is_none() {
        arguments["repo_lessons"] = json!(true);
    }
    job.target.write_into(&mut arguments);
    if let Some(fields) = arguments.as_object_mut() {
        fields.retain(|key, value| {
            !(matches!(key.as_str(), "account" | "effort") && value.is_null())
        });
    }
    arguments
}

fn save(job: &Job, last: &Value) {
    if let Err(error) = store::write_last(job.root, last, None) {
        eprintln!("Failed to save dream progress: {error}");
    }
}

fn item_result(outcome: Result<Value, CallFailure>) -> (String, String, Option<Value>, bool) {
    match outcome {
        Ok(value) => {
            let summary = value["summary"].as_str().unwrap_or_default().to_owned();
            match value["status"].as_str() {
                Some(status) if STATUSES.contains(&status) => {
                    (status.to_owned(), summary, Some(value), false)
                }
                _ => (
                    "unknown".to_owned(),
                    format!(
                        "{}{value}",
                        text(
                            "服务返回了无法识别的结果：",
                            "Service returned an unrecognized result: ",
                        )
                    ),
                    None,
                    true,
                ),
            }
        }
        Err(CallFailure::Rejected(error)) => ("failed".to_owned(), error, None, false),
        Err(CallFailure::Unknown(error)) => ("unknown".to_owned(), error, None, true),
    }
}

/// Run one pass. Returns the settled record; clean no-change runs never overwrite a useful
/// previous result in `dream-runs.json`.
pub(crate) fn run(job: &Job, backend: &dyn Backend) -> Value {
    let started = backend.now();
    let mut items: Vec<Value> = Vec::new();
    let finish = |state: &str, error: Option<&str>, items: &[Value]| {
        let mut settled = record(job, &started, state, error, items);
        settled["finished_at"] = json!(backend.now());
        if let Err(error) = store::write_settled(job.root, &settled) {
            eprintln!("Failed to save dream result: {error}");
        }
        settled
    };
    if let Some(reason) = backend.target_missing(job.target) {
        return finish("finished", Some(&reason), &items);
    }
    if let Some(reason) = backend.blocked() {
        return finish("finished", Some(&reason), &items);
    }
    let day = job.day.format("%Y-%m-%d").to_string();
    let plan = match backend.call(plan_arguments(job, &day), PLAN_TIMEOUT) {
        Ok(plan) => plan,
        Err(CallFailure::Rejected(error) | CallFailure::Unknown(error)) => {
            return finish(
                "finished",
                Some(&format!(
                    "{}{error}",
                    text("无法取得做梦计划：", "Failed to get dream plan: ")
                )),
                &items,
            );
        }
    };
    let planned = match plan_items(&plan) {
        Ok(planned) => planned,
        Err(error) => {
            return finish(
                "finished",
                Some(&format!(
                    "{}{error}",
                    text("做梦计划格式不对：", "Invalid dream plan format: ")
                )),
                &items,
            );
        }
    };
    if planned.is_empty() {
        return finish("finished", None, &items);
    }
    items = planned
        .iter()
        .map(|(bot, scope)| json!({"bot": bot, "scope": scope, "status": "pending", "summary": ""}))
        .collect();
    save(job, &record(job, &started, "running", None, &items));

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
            run_arguments(job, &day, bot.as_deref(), scope),
            ITEM_TIMEOUT,
        );
        let (status, summary, raw, unknown) = item_result(outcome);
        items[index]["status"] = json!(status);
        items[index]["summary"] = json!(summary);
        if let Some(value) = raw {
            for field in ["status_code", "reason_code", "stats", "changed"] {
                if let Some(v) = value.get(field)
                    && !v.is_null()
                {
                    items[index][field] = v.clone();
                }
            }
        }
        // The service may still be working on this item: starting the next one would no longer
        // be one at a time.
        if unknown {
            eprintln!(
                "Dream item outcome unknown after {}m tray wait limit; service may still be processing batches",
                ITEM_TIMEOUT.as_secs() / 60
            );
            stop = Some(
                text(
                    "上一项结果未知，本次不再继续",
                    "Previous item outcome is unknown; stopping remaining items",
                )
                .into(),
            );
        }
    }
    let settled = finish("finished", None, &items);
    if items.iter().any(|item| item["status"] == "unknown") {
        backend.wait_until_safe();
    }
    settled
}
