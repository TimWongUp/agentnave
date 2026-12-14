//! The two small data-root files the tray keeps for dreaming: the user's schedule
//! (`dream-schedule.json`) and the last run with the last scheduled day it consumed
//! (`dream-runs.json`). The service keeps its own dream diaries under `dreams/`.

use chrono::{NaiveDate, NaiveDateTime, NaiveTime};
use serde_json::{Value, json};
use std::fs;
use std::io::ErrorKind;
use std::path::Path;
use std::sync::{Mutex, MutexGuard};

const SCHEDULE_FILE: &str = "dream-schedule.json";
const RUNS_FILE: &str = "dream-runs.json";
const DEFAULT_TIME: (u32, u32) = (23, 30);
const SEAT_MAX: usize = 128;

static RUNS_LOCK: Mutex<()> = Mutex::new(());

fn runs_lock() -> MutexGuard<'static, ()> {
    RUNS_LOCK.lock().unwrap_or_else(|p| p.into_inner())
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct Schedule {
    pub enabled: bool,
    pub time: NaiveTime,
    pub seat: Option<String>,
    pub prefilter: bool,
    /// When the current schedule took effect; slots before it are never caught up.
    pub since: Option<NaiveDateTime>,
}

impl Default for Schedule {
    fn default() -> Self {
        Self {
            enabled: false,
            time: NaiveTime::from_hms_opt(DEFAULT_TIME.0, DEFAULT_TIME.1, 0).unwrap_or_default(),
            seat: None,
            prefilter: false,
            since: None,
        }
    }
}

fn read_json(root: &Path, name: &str) -> Result<Option<Value>, String> {
    match fs::read(root.join(name)) {
        Ok(bytes) => serde_json::from_slice(&bytes)
            .map(Some)
            .map_err(|error| format!("{name} 损坏：{error}")),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
        Err(error) => Err(format!("无法读取 {name}：{error}")),
    }
}

fn parse_time(text: &str) -> Option<NaiveTime> {
    let (h, m) = text.split_once(':')?;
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
        _ => Err("seat 必须是已有工位的 id 或 null".into()),
    }
}

/// The page's document: `{version: 1, enabled, time: "HH:MM", seat, prefilter}`.
pub(crate) fn validate(payload: &Value) -> Result<Schedule, String> {
    let Some(doc) = payload.as_object() else {
        return Err("做梦设置必须是 JSON 对象".into());
    };
    if let Some(key) = doc.keys().find(|k| {
        !matches!(
            k.as_str(),
            "version" | "enabled" | "time" | "seat" | "prefilter"
        )
    }) {
        return Err(format!("未知字段 {key}"));
    }
    if doc.get("version").and_then(Value::as_u64) != Some(1) {
        return Err("version 必须为 1".into());
    }
    let flag = |key: &str| match doc.get(key) {
        None => Ok(false),
        Some(Value::Bool(value)) => Ok(*value),
        Some(_) => Err(format!("{key} 必须是布尔值")),
    };
    let time = doc
        .get("time")
        .and_then(Value::as_str)
        .and_then(parse_time)
        .ok_or("time 必须是 HH:MM")?;
    let seat = parse_seat(doc.get("seat").unwrap_or(&Value::Null))?;
    let enabled = flag("enabled")?;
    if enabled && seat.is_none() {
        return Err("打开定时做梦前先选一个工位".into());
    }
    Ok(Schedule {
        enabled,
        time,
        seat,
        prefilter: flag("prefilter")?,
        since: None,
    })
}

pub(crate) fn read_schedule(root: &Path) -> Result<Schedule, String> {
    let Some(doc) = read_json(root, SCHEDULE_FILE)? else {
        return Ok(Schedule::default());
    };
    let mut page = doc.clone();
    if let Some(obj) = page.as_object_mut() {
        obj.remove("since");
    }
    let mut schedule =
        validate(&page).map_err(|error| format!("{SCHEDULE_FILE} 格式错误：{error}"))?;
    schedule.since = doc["since"]
        .as_str()
        .and_then(|s| NaiveDateTime::parse_from_str(s, "%Y-%m-%dT%H:%M:%S").ok());
    Ok(schedule)
}

pub(crate) fn schedule_json(schedule: &Schedule) -> Value {
    json!({
        "version": 1,
        "enabled": schedule.enabled,
        "time": schedule.time.format("%H:%M").to_string(),
        "seat": schedule.seat,
        "prefilter": schedule.prefilter,
    })
}

/// Save the page's choice. Turning the schedule on or moving its time starts a new `since`,
/// so a slot that passed before the change is not run as a missed one.
pub(crate) fn save_schedule(
    root: &Path,
    next: &Schedule,
    now: NaiveDateTime,
) -> Result<(), String> {
    let previous = read_schedule(root).unwrap_or_default();
    let since = if next.enabled
        && previous.enabled
        && previous.time == next.time
        && previous.since.is_some()
    {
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

/// `{version: 1, auto_day, last}`: the last scheduled day already run, and the last run record.
pub(crate) fn read_runs(root: &Path) -> Result<Value, String> {
    Ok(read_json(root, RUNS_FILE)?
        .filter(|doc| doc["version"] == 1)
        .unwrap_or_else(|| json!({"version": 1, "auto_day": null, "last": null})))
}

pub(crate) fn auto_day(runs: &Value) -> Option<NaiveDate> {
    runs["auto_day"]
        .as_str()
        .and_then(|s| NaiveDate::parse_from_str(s, "%Y-%m-%d").ok())
}

/// Replace the last run record; `consume` also marks that scheduled day as run.
pub(crate) fn write_last(
    root: &Path,
    last: &Value,
    consume: Option<NaiveDate>,
) -> Result<(), String> {
    let _lock = runs_lock();
    let mut runs = read_runs(root).unwrap_or_else(|_| json!({"version": 1, "auto_day": null}));
    runs["last"] = last.clone();
    if let Some(day) = consume {
        runs["auto_day"] = json!(day.format("%Y-%m-%d").to_string());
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
        eprintln!("无法记下中断的做梦：{error}");
    }
}
