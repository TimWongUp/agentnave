//! The two small data-root files the tray keeps for dreaming: the user's schedule
//! (`dream-schedule.json`) and the last run with the last scheduled day it consumed
//! (`dream-runs.json`). The service keeps its own dream diaries under `dreams/`.

use crate::preferences::general::{text, text_for};
use chrono::{NaiveDate, NaiveDateTime, NaiveTime};
use serde_json::{Value, json};
use std::fs;
use std::io::ErrorKind;
use std::path::Path;
use std::sync::{Mutex, MutexGuard};

const SCHEDULE_FILE: &str = "dream-schedule.json";
const RUNS_FILE: &str = "dream-runs.json";
const DREAMS_DIR: &str = "dreams";
const AUDIT_RUNS_DIR: &str = "runs";
const MAX_AUDIT_RUNS: usize = 30;
const RECENT_ADOPT_WINDOW_US: i64 = 24 * 60 * 60 * 1_000_000;
const DEFAULT_TIME: (u32, u32) = (23, 30);
const SEAT_MAX: usize = 128;
const NAME_MAX: usize = 128;
const AUDIT_RUN_KEYS: [&str; 18] = [
    "version",
    "run_id",
    "scope",
    "bot",
    "day",
    "at",
    "status",
    "status_code",
    "reason_code",
    "stats",
    "summary",
    "sources",
    "digests",
    "applied",
    "unapplied",
    "files",
    "undone",
    "undone_at",
];

const AUDIT_STAT_KEYS: [&str; 14] = [
    "sources",
    "applied",
    "memory_applied",
    "lesson_applied",
    "added",
    "removed",
    "splits",
    "unapplied",
    "adoptable",
    "deferred",
    "unsliceable",
    "promoted",
    "replaced",
    "retracted",
];

fn sanitize_audit_code(val: &Value) -> Option<Value> {
    let text = val.as_str()?.trim();
    if text.is_empty()
        || text.len() > 64
        || !text
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'.'))
    {
        return None;
    }
    Some(json!(text))
}

fn sanitize_audit_stats(val: &Value) -> Option<Value> {
    let map = val.as_object()?;
    let mut out = serde_json::Map::new();
    for key in AUDIT_STAT_KEYS {
        if let Some(n) = map.get(key).and_then(Value::as_u64) {
            out.insert(key.to_owned(), json!(n));
        }
    }
    (!out.is_empty()).then_some(Value::Object(out))
}

static RUNS_LOCK: Mutex<()> = Mutex::new(());

fn runs_lock() -> MutexGuard<'static, ()> {
    RUNS_LOCK.lock().unwrap_or_else(|p| p.into_inner())
}

/// What a dream runs on: the user's own pick of a local CLI, account, text model and level, or
/// the seat an older schedule named, kept as it was until the user picks again.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum Target {
    Seat(String),
    Direct {
        provider: String,
        /// None is the CLI's default account.
        account: Option<String>,
        model: String,
        /// None follows the CLI's own default.
        effort: Option<String>,
    },
}

impl Target {
    pub(crate) fn seat(&self) -> Option<&str> {
        match self {
            Self::Seat(seat) => Some(seat),
            Self::Direct { .. } => None,
        }
    }

    /// The flat fields a request, the saved file and a run record carry: `seat`, or
    /// `provider`/`account`/`model`/`effort`, never both.
    pub(crate) fn write_into(&self, doc: &mut Value) {
        match self {
            Self::Seat(seat) => doc["seat"] = json!(seat),
            Self::Direct {
                provider,
                account,
                model,
                effort,
            } => {
                doc["provider"] = json!(provider);
                doc["account"] = json!(account);
                doc["model"] = json!(model);
                doc["effort"] = json!(effort);
            }
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct Schedule {
    pub enabled: bool,
    pub time: NaiveTime,
    pub target: Option<Target>,
    pub prefilter: bool,
    /// Whether general dreaming may backfill repositories' `docs/lessons.md`; absent is off.
    pub repo_lessons: bool,
    /// Host app keys whose chat sessions are still collected even when their memory switch is off.
    pub collect_disabled_apps: Vec<String>,
    /// When the current schedule took effect; slots before it are never caught up.
    pub since: Option<NaiveDateTime>,
}

impl Default for Schedule {
    fn default() -> Self {
        Self {
            enabled: false,
            time: NaiveTime::from_hms_opt(DEFAULT_TIME.0, DEFAULT_TIME.1, 0).unwrap_or_default(),
            target: None,
            prefilter: false,
            repo_lessons: false,
            collect_disabled_apps: Vec::new(),
            since: None,
        }
    }
}

fn read_json(root: &Path, name: &str) -> Result<Option<Value>, String> {
    match fs::read(root.join(name)) {
        Ok(bytes) => serde_json::from_slice(&bytes).map(Some).map_err(|error| {
            text(
                &format!("{name} 损坏：{error}"),
                &format!("{name} is corrupted: {error}"),
            )
            .to_owned()
        }),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
        Err(error) => Err(text(
            &format!("无法读取 {name}：{error}"),
            &format!("Failed to read {name}: {error}"),
        )
        .to_owned()),
    }
}

fn parse_time(raw: &str) -> Option<NaiveTime> {
    let (h, m) = raw.split_once(':')?;
    if h.len() != 2 || m.len() != 2 {
        return None;
    }
    NaiveTime::from_hms_opt(h.parse().ok()?, m.parse().ok()?, 0)
}

fn parse_seat(value: &Value) -> Result<Option<String>, String> {
    match value {
        Value::Null => Ok(None),
        Value::String(seat)
            if !seat.is_empty()
                && seat.len() <= SEAT_MAX
                && seat.trim() == seat
                && !seat.chars().any(char::is_control) =>
        {
            Ok(Some(seat.clone()))
        }
        _ => Err(text(
            "seat 必须是已有工位的 id 或 null",
            "seat must be an existing seat ID or null",
        )
        .into()),
    }
}

/// An optional plain name: absent or null is none; otherwise a trimmed, non-empty string.
fn parse_name(doc: &serde_json::Map<String, Value>, key: &str) -> Result<Option<String>, String> {
    match doc.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(name))
            if !name.is_empty()
                && name.len() <= NAME_MAX
                && name.trim() == name
                && !name.chars().any(char::is_control) =>
        {
            Ok(Some(name.clone()))
        }
        Some(_) => Err(text(
            &format!("{key} 必须是非空字符串或 null"),
            &format!("{key} must be a non-empty string or null"),
        )
        .to_owned()),
    }
}

/// The page's pick: a legacy `seat`, or `provider` + `model` with an optional `account` and
/// `effort`; mixing them, or half a pick, is refused.
fn parse_target(doc: &serde_json::Map<String, Value>) -> Result<Option<Target>, String> {
    let seat = parse_seat(doc.get("seat").unwrap_or(&Value::Null))?;
    let provider = parse_name(doc, "provider")?;
    let account = parse_name(doc, "account")?;
    let model = parse_name(doc, "model")?;
    let effort = parse_name(doc, "effort")?;
    let direct = provider.is_some() || account.is_some() || model.is_some() || effort.is_some();
    if let Some(seat) = seat {
        if direct {
            return Err(text(
                "直选客户端与模型时不能同时带工位 seat",
                "Cannot specify seat together with a direct CLI and model pick",
            )
            .into());
        }
        return Ok(Some(Target::Seat(seat)));
    }
    if !direct {
        return Ok(None);
    }
    let (Some(provider), Some(model)) = (provider, model) else {
        return Err(text(
            "做梦要同时选好客户端 provider 和模型 model",
            "Dreaming requires both a CLI provider and a model",
        )
        .into());
    };
    if !crate::providers::PROVIDERS.contains(&provider.as_str()) {
        return Err(format!(
            "{}{provider}",
            text("不支持的客户端：", "Unsupported CLI: ")
        ));
    }
    if let Some(account) = account.as_deref() {
        if !crate::accounts::valid_id(account) {
            return Err(text(
                "account 必须是已登记账号的 id 或 null",
                "account must be a registered account ID or null",
            )
            .into());
        }
        if !crate::accounts::takes_account(&provider) {
            return Err(text(
                &format!("{provider} 不支持指定账号"),
                &format!("{provider} does not support specifying an account"),
            )
            .to_owned());
        }
    }
    Ok(Some(Target::Direct {
        provider,
        account,
        model,
        effort,
    }))
}

fn valid_app_key(key: &str) -> bool {
    !key.is_empty()
        && key.len() <= NAME_MAX
        && key.bytes().all(|b| {
            b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'-' | b'_' | b'@' | b'.')
        })
}

fn parse_collect_disabled_apps(
    doc: &serde_json::Map<String, Value>,
) -> Result<Vec<String>, String> {
    match doc.get("collect_disabled_apps") {
        None | Some(Value::Null) => Ok(Vec::new()),
        Some(Value::Array(items)) => {
            let mut out = Vec::new();
            for item in items {
                let Some(raw) = item.as_str() else {
                    return Err(text(
                        "collect_disabled_apps 必须是字符串数组",
                        "collect_disabled_apps must be an array of strings",
                    )
                    .into());
                };
                let normalized = raw.trim().to_ascii_lowercase();
                if valid_app_key(&normalized) && !out.contains(&normalized) {
                    out.push(normalized);
                }
            }
            out.sort();
            Ok(out)
        }
        Some(_) => Err(text(
            "collect_disabled_apps 必须是字符串数组",
            "collect_disabled_apps must be an array of strings",
        )
        .into()),
    }
}

/// The page's document: `{version: 1, enabled, time: "HH:MM", prefilter, repo_lessons, collect_disabled_apps}` with
/// the pick as `provider`/`account`/`model`/`effort`, or the legacy `seat`.
pub(crate) fn validate(payload: &Value) -> Result<Schedule, String> {
    let Some(doc) = payload.as_object() else {
        return Err(text(
            "做梦设置必须是 JSON 对象",
            "Dream settings must be a JSON object",
        )
        .into());
    };
    if let Some(key) = doc.keys().find(|k| {
        !matches!(
            k.as_str(),
            "version"
                | "enabled"
                | "time"
                | "seat"
                | "prefilter"
                | "repo_lessons"
                | "collect_disabled_apps"
                | "provider"
                | "account"
                | "model"
                | "effort"
        )
    }) {
        return Err(text(&format!("未知字段 {key}"), &format!("Unknown field {key}")).to_owned());
    }
    if doc.get("version").and_then(Value::as_u64) != Some(1) {
        return Err(text("version 必须为 1", "version must be 1").into());
    }
    let flag = |key: &str| match doc.get(key) {
        None => Ok(false),
        Some(Value::Bool(value)) => Ok(*value),
        Some(_) => Err(text(
            &format!("{key} 必须是布尔值"),
            &format!("{key} must be a boolean"),
        )
        .to_owned()),
    };
    let time = match doc.get("time") {
        None | Some(Value::Null) => {
            NaiveTime::from_hms_opt(DEFAULT_TIME.0, DEFAULT_TIME.1, 0).unwrap_or_default()
        }
        Some(Value::String(raw)) => {
            parse_time(raw).ok_or_else(|| text("time 必须是 HH:MM", "time must be HH:MM"))?
        }
        Some(_) => return Err(text("time 必须是 HH:MM", "time must be HH:MM").into()),
    };
    let target = parse_target(doc)?;
    let enabled = flag("enabled")?;
    if enabled && target.is_none() {
        return Err(text(
            "打开自动整理前先选好客户端和模型",
            "Choose a CLI and model before enabling automatic dreaming",
        )
        .into());
    }
    Ok(Schedule {
        enabled,
        time,
        target,
        prefilter: flag("prefilter")?,
        repo_lessons: flag("repo_lessons")?,
        collect_disabled_apps: parse_collect_disabled_apps(doc)?,
        since: None,
    })
}

/// Drop the seat an older schedule names, with auto-organize, which needs a pick: the seat table is
/// a new user's after the update (ADR-0155). Returns whether anything changed.
fn drop_seat(doc: &mut Value) -> bool {
    let Some(fields) = doc.as_object_mut() else {
        return false;
    };
    if fields.get("seat").is_none_or(Value::is_null) {
        return false;
    }
    fields.remove("seat");
    fields.insert("enabled".into(), json!(false));
    fields.insert("since".into(), Value::Null);
    true
}

/// The first run of the seat table resets the dream's seat to a new user's (none); a direct pick
/// of a CLI and model stays. A damaged file is left for the memory page to report.
pub(crate) fn forget_seat(root: &Path) -> Result<(), String> {
    let Some(mut doc) = crate::data_files::read_to_migrate(root, SCHEDULE_FILE)? else {
        return Ok(());
    };
    if drop_seat(&mut doc) {
        crate::data_files::write_atomic(root, SCHEDULE_FILE, &doc)?;
    }
    Ok(())
}

pub(crate) fn read_schedule(root: &Path) -> Result<Schedule, String> {
    read_schedule_as(root, crate::PREVIEW)
}

pub(crate) fn read_schedule_as(root: &Path, preview: bool) -> Result<Schedule, String> {
    let Some(mut doc) = read_json(root, SCHEDULE_FILE)? else {
        return Ok(Schedule::default());
    };
    // A preview build reads what the first run of the seat table would write.
    if preview && !crate::seats::exists(root) {
        drop_seat(&mut doc);
    }
    let mut page = doc.clone();
    if let Some(obj) = page.as_object_mut() {
        obj.remove("since");
    }
    let mut schedule = validate(&page).map_err(|error| {
        text(
            &format!("{SCHEDULE_FILE} 格式错误：{error}"),
            &format!("{SCHEDULE_FILE} has an invalid format: {error}"),
        )
        .to_owned()
    })?;
    schedule.since = doc["since"]
        .as_str()
        .and_then(|s| NaiveDateTime::parse_from_str(s, "%Y-%m-%dT%H:%M:%S").ok());
    Ok(schedule)
}

/// The saved and shown document. The pick's four fields are always there (null when unset);
/// `seat` only while a legacy schedule still names one, so picking anew drops it.
/// `repo_lessons` only while on, so a file that never turned it on stays as older trays read it.
pub(crate) fn schedule_json(schedule: &Schedule) -> Value {
    let mut doc = json!({
        "version": 1,
        "enabled": schedule.enabled,
        "time": schedule.time.format("%H:%M").to_string(),
        "prefilter": schedule.prefilter,
        "provider": null,
        "account": null,
        "model": null,
        "effort": null,
    });
    if let Some(target) = &schedule.target {
        target.write_into(&mut doc);
    }
    if schedule.repo_lessons {
        doc["repo_lessons"] = json!(true);
    }
    if !schedule.collect_disabled_apps.is_empty() {
        doc["collect_disabled_apps"] = json!(schedule.collect_disabled_apps);
    }
    doc
}

/// Save the page's choice. Turning auto-organize on records `since`, so the first day enabled
/// never rescans sessions from before that date; changing the model while already enabled keeps
/// the existing `since`.
pub(crate) fn save_schedule(
    root: &Path,
    next: &Schedule,
    now: NaiveDateTime,
) -> Result<(), String> {
    let previous = read_schedule(root).unwrap_or_default();
    let since = if next.enabled && previous.enabled && previous.since.is_some() {
        previous.since
    } else if next.enabled {
        Some(now)
    } else {
        None
    };
    let mut doc = schedule_json(next);
    doc["since"] = json!(since.map(|t| t.format("%Y-%m-%dT%H:%M:%S").to_string()));
    crate::data_files::write_atomic(root, SCHEDULE_FILE, &doc)
}

/// `{version: 1, auto_day, last, last_effective}`: the last visible run record and the last run
/// that produced actual changes (preserved across no-change checks and transient errors).
pub(crate) fn read_runs(root: &Path) -> Result<Value, String> {
    let mut runs = read_json(root, RUNS_FILE)?
        .filter(|doc| doc["version"] == 1)
        .unwrap_or_else(
            || json!({"version": 1, "auto_day": null, "last": null, "last_effective": null}),
        );
    if runs.get("last_effective").is_none() {
        let promoted = if has_actual_change(&runs["last"]) {
            runs["last"].clone()
        } else {
            Value::Null
        };
        runs["last_effective"] = promoted;
    }
    Ok(runs)
}

/// Whether a finished run record produced at least one actual memory/method change.
pub(crate) fn has_actual_change(record: &Value) -> bool {
    if record["state"] != "finished" || !record["error"].is_null() {
        return false;
    }
    record["items"].as_array().is_some_and(|items| {
        items.iter().any(|item| {
            if item["status"] == "completed" {
                if let Some(changed) = item["changed"].as_bool() {
                    return changed;
                }
                if let Some(applied) = item["stats"]["memory_applied"].as_u64() {
                    return applied > 0;
                }
                if item["status_code"].as_str() == Some("no_changes") {
                    return false;
                }
            }
            let summary = item["summary"].as_str().unwrap_or_default();
            let legacy_no_change = summary.contains(text_for("zh", "没有改动", "no changes"))
                || summary.to_ascii_lowercase().contains("no changes");
            item["status"] == "completed" && !(item["bot"].is_null() && legacy_no_change)
        })
    })
}

/// Whether a run record ended with an error, conflict, unknown item, or interruption.
pub(crate) fn has_problem(record: &Value) -> bool {
    if record["error"].is_string() || record["state"] == "interrupted" {
        return true;
    }
    record["items"].as_array().is_some_and(|items| {
        items.iter().any(|item| {
            matches!(
                item["status"].as_str(),
                Some("failed" | "conflict" | "unknown")
            )
        })
    })
}

/// Replace the in-progress or error `last` record without clobbering `last_effective`.
pub(crate) fn write_last(
    root: &Path,
    last: &Value,
    consume: Option<NaiveDate>,
) -> Result<(), String> {
    let _lock = runs_lock();
    let mut runs = read_runs(root).unwrap_or_else(
        |_| json!({"version": 1, "auto_day": null, "last": null, "last_effective": null}),
    );
    runs["last"] = last.clone();
    if has_actual_change(last) {
        runs["last_effective"] = last.clone();
    }
    if let Some(day) = consume {
        runs["auto_day"] = json!(day.format("%Y-%m-%d").to_string());
    }
    crate::data_files::write_atomic(root, RUNS_FILE, &runs)
}

/// Whether a run record left any item unexecuted (e.g. stopped mid-run for an update drain).
pub(crate) fn has_not_run(record: &Value) -> bool {
    record["items"]
        .as_array()
        .is_some_and(|items| items.iter().any(|item| item["status"] == "not_run"))
}

/// Whether a finished run completed the general-memory item cleanly with no errors or unexecuted
/// items (used for auto cadence gating).
pub(crate) fn has_completed_general(record: &Value) -> bool {
    if record["state"] != "finished" || has_problem(record) || has_not_run(record) {
        return false;
    }
    record["items"].as_array().is_some_and(|items| {
        items
            .iter()
            .any(|item| item["bot"].is_null() && item["status"] == "completed")
    })
}

/// Whether a finished run left every specialist item done, whatever became of the general one;
/// with general memory off this gates the automatic cadence instead (ADR-0181).
fn has_completed_specialists(record: &Value) -> bool {
    let done = |item: &Value| matches!(item["status"].as_str(), Some("completed" | "skipped"));
    let mut items = specialist_items(record).peekable();
    record["state"] == "finished"
        && record["error"].is_null()
        && items.peek().is_some()
        && items.all(done)
}

fn specialist_items(record: &Value) -> impl Iterator<Item = &Value> {
    let items = record["items"].as_array().into_iter().flatten();
    items.filter(|item| !item["bot"].is_null())
}

/// Last RFC3339 timestamp when a general-memory dream run completed cleanly.
#[cfg(test)]
pub(crate) fn last_completed_at(root: &Path) -> Option<String> {
    let runs = read_runs(root).ok()?;
    runs["last_completed_at"].as_str().map(ToOwned::to_owned)
}

/// Timestamp used to gate automatic polling: returns `None` (bypassing the 6h shortcut) when
/// the latest recorded run ended with a problem/conflict or left `not_run` items needing recovery.
/// Without `general` only what became of the specialists counts.
pub(crate) fn auto_gate_timestamp(root: &Path, general: bool) -> Option<String> {
    let runs = read_runs(root).ok()?;
    if !general {
        let last = &runs["last"];
        if specialist_items(last).next().is_some() && !has_completed_specialists(last) {
            return None;
        }
        return runs["specialists_completed_at"]
            .as_str()
            .map(ToOwned::to_owned);
    }
    if has_problem(&runs["last"]) || has_not_run(&runs["last"]) {
        return None;
    }
    runs["last_completed_at"].as_str().map(ToOwned::to_owned)
}

/// Record a finished run:
/// - Actual changes update both `last` and `last_effective`.
/// - Errors/conflicts/unknown items update `last` while preserving `last_effective`.
/// - Clean automatic empty-plan polls do nothing (never wash away `last` or wipe an error).
/// - Runs that actually executed (or manual runs, even with an empty plan) update `last`
///   without overwriting `last_effective`, so the user can see the latest run had no changes.
/// - Cleanly completed general runs also record `last_completed_at` for automatic cadence gating.
pub(crate) fn write_settled(root: &Path, settled: &Value) -> Result<(), String> {
    let _lock = runs_lock();
    let mut runs = read_runs(root).unwrap_or_else(
        |_| json!({"version": 1, "auto_day": null, "last": null, "last_effective": null}),
    );
    if has_actual_change(settled) {
        runs["last"] = settled.clone();
        runs["last_effective"] = settled.clone();
    } else if has_problem(settled) {
        runs["last"] = settled.clone();
    } else {
        let is_auto_empty = settled["trigger"] == "auto"
            && settled["items"]
                .as_array()
                .is_none_or(|items| items.is_empty());
        if is_auto_empty {
            return Ok(());
        }
        runs["last"] = settled.clone();
    }
    if has_completed_general(settled)
        && let Some(finished_at) = settled["finished_at"].as_str()
    {
        runs["last_completed_at"] = json!(finished_at);
    }
    if has_completed_specialists(settled)
        && let Some(finished_at) = settled["finished_at"].as_str()
    {
        runs["specialists_completed_at"] = json!(finished_at);
    }
    crate::data_files::write_atomic(root, RUNS_FILE, &runs)
}

/// A record still `running` when the tray starts belongs to a process that is gone: its
/// unfinished items have no known result.
pub(crate) fn settle_interrupted(root: &Path) {
    let _lock = runs_lock();
    let Ok(mut runs) = read_runs(root) else {
        return;
    };
    if runs["last"]["state"] != "running" {
        return;
    }
    runs["last"]["state"] = json!("interrupted");
    if let Some(items) = runs["last"]["items"].as_array_mut() {
        for item in items {
            if matches!(item["status"].as_str(), Some("pending" | "running")) {
                item["status"] = json!("unknown");
            }
        }
    }
    if let Err(error) = crate::data_files::write_atomic(root, RUNS_FILE, &runs) {
        eprintln!("Failed to record interrupted dream run: {error}");
    }
}

/// True when a general dream run still holds an unadopted, undismissed resident-page proposal.
fn has_pending_proposal(doc: &Value) -> bool {
    if !doc["bot"].is_null() {
        return false;
    }
    doc["unapplied"].as_array().is_some_and(|items| {
        items.iter().any(|item| {
            item["adoptable"] == true && item["adopted"] != true && item["dismissed"] != true
        })
    })
}

/// True when a general dream run holds an adopted, non-reverted resident-page proposal whose
/// `adopted_at` is within the 24-hour regret window.
fn has_recent_adopted(doc: &Value, now_us: i64) -> bool {
    if !doc["bot"].is_null() {
        return false;
    }
    let cutoff = now_us.saturating_sub(RECENT_ADOPT_WINDOW_US);
    doc["unapplied"].as_array().is_some_and(|items| {
        items.iter().any(|item| {
            item["adopted"] == true
                && item["reverted"] != true
                && item["adopted_at"]
                    .as_str()
                    .and_then(crate::time_format::timestamp)
                    .is_some_and(|ts| ts >= cutoff)
        })
    })
}

/// Read-only scan of `<data_root>/dreams/runs/*.json` (ADR-0154 §6): plain files only, symlinks
/// refused, malformed entries skipped, sorted newest-first by `at`, keeping the latest 30 runs
/// plus any older run that still has an unadopted, undismissed resident-page proposal or an
/// adopted proposal still within the 24-hour regret window.
/// Only allowlisted audit fields are projected so no local absolute path ever leaks.
/// Only the runs of the extensions that are on are listed (ADR-0181).
pub(crate) fn read_audit_runs(root: &Path, kinds: super::Kinds) -> Vec<Value> {
    read_audit_runs_at(root, crate::memory::history::now_us(), kinds)
}

pub(crate) fn read_audit_runs_at(root: &Path, now_us: i64, kinds: super::Kinds) -> Vec<Value> {
    let dir = root.join(DREAMS_DIR).join(AUDIT_RUNS_DIR);
    if !crate::bots::store::plain_dir(&dir) {
        return Vec::new();
    }
    let Ok(read_dir) = fs::read_dir(&dir) else {
        return Vec::new();
    };
    let mut records: Vec<(String, String, Value)> = Vec::new();
    for item in read_dir.flatten() {
        let Ok(meta) = item.metadata() else {
            continue;
        };
        if !crate::bots::store::plain_entry(&meta) || !meta.is_file() {
            continue;
        }
        let path = item.path();
        if !path
            .extension()
            .is_some_and(|ext| ext.eq_ignore_ascii_case("json"))
        {
            continue;
        }
        let Ok(bytes) = fs::read(&path) else {
            continue;
        };
        let Ok(Value::Object(raw)) = serde_json::from_slice::<Value>(&bytes) else {
            continue;
        };
        let Some(run_id) = raw
            .get("run_id")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .map(ToOwned::to_owned)
        else {
            continue;
        };
        let Some(at) = raw
            .get("at")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .map(ToOwned::to_owned)
        else {
            continue;
        };
        let general = raw.get("bot").is_none_or(Value::is_null);
        if !(if general {
            kinds.general
        } else {
            kinds.specialists
        }) {
            continue;
        }
        let mut projected = serde_json::Map::new();
        for key in AUDIT_RUN_KEYS {
            if let Some(val) = raw.get(key) {
                match key {
                    "status_code" | "reason_code" => {
                        if let Some(clean) = sanitize_audit_code(val) {
                            projected.insert(key.to_owned(), clean);
                        }
                    }
                    "stats" => {
                        if let Some(clean) = sanitize_audit_stats(val) {
                            projected.insert(key.to_owned(), clean);
                        }
                    }
                    _ => {
                        projected.insert(key.to_owned(), val.clone());
                    }
                }
            }
        }
        records.push((at, run_id, Value::Object(projected)));
    }
    records.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| b.1.cmp(&a.1)));
    let mut out = Vec::new();
    for (idx, (_, _, val)) in records.into_iter().enumerate() {
        if idx < MAX_AUDIT_RUNS || has_pending_proposal(&val) || has_recent_adopted(&val, now_us) {
            out.push(val);
        }
    }
    out
}
