//! Local CLI usage, owned entirely by the tray (ADR-0106, ADR-0129).
mod buckets;
mod db;
mod discover;
mod frames;
mod hermes;
mod parsers;
mod period;
mod pricing;
mod pricing_refresh;
mod query;
mod quota;
mod scan;
#[cfg(test)]
mod tests;
pub(crate) mod zcode;

use crate::{data::Reader, response::Response};
use serde_json::{Value, json};
use std::io::Read;
use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicI64, Ordering};
use std::time::Duration;

pub(crate) const COVERED_PROVIDERS: [&str; 15] = [
    "claude",
    "claude-desktop",
    "codex",
    "antigravity",
    "pi",
    "codebuddy",
    "workbuddy",
    "deepseek",
    "grok",
    "zcode",
    "hermes",
    "opencode",
    "kimi",
    "minimax",
    "devin",
];

const MAX_META_JSON: u64 = 1024 * 1024;

static SCANNING: AtomicBool = AtomicBool::new(false);
static UPDATED: AtomicI64 = AtomicI64::new(0);
/// Start timestamp of the latest error-free full scan (used to decide when desk usage is settled).
static SETTLED_AT: AtomicI64 = AtomicI64::new(0);

struct ScanningGuard;

impl Drop for ScanningGuard {
    fn drop(&mut self) {
        SCANNING.store(false, Ordering::Release);
    }
}

pub(super) fn read_small_json(path: &Path) -> Option<Value> {
    let meta = std::fs::symlink_metadata(path).ok()?;
    if !meta.is_file() {
        return None;
    }
    let file = std::fs::File::open(path).ok()?;
    if !file.metadata().ok()?.is_file() {
        return None;
    }
    let mut bytes = Vec::new();
    file.take(MAX_META_JSON + 1).read_to_end(&mut bytes).ok()?;
    if bytes.len() as u64 > MAX_META_JSON {
        return None;
    }
    serde_json::from_slice(&bytes).ok()
}

#[derive(Clone, Debug, Default)]
struct Event {
    key: String,
    provider: String,
    session: String,
    root: String,
    thread: String,
    ts: i64,
    model: String,
    fresh: i64,
    read: i64,
    write5: i64,
    write1: i64,
    output: i64,
    unknown: bool,
    cwd: String,
    calls: i64,
}

impl Event {
    fn prompt(&self) -> i64 {
        self.fresh
            .saturating_add(self.read)
            .saturating_add(self.write5)
            .saturating_add(self.write1)
    }
    fn total(&self) -> i64 {
        self.prompt().saturating_add(self.output)
    }
}

fn now() -> i64 {
    chrono::Utc::now().timestamp_millis()
}

const MIN_REFRESH_MS: i64 = 10_000;
const BACKGROUND_POLL: Duration = Duration::from_secs(600);

fn refresh(force: bool, reader: &Reader) {
    pricing_refresh::maybe_refresh();
    if !force && now() - UPDATED.load(Ordering::Relaxed) < MIN_REFRESH_MS {
        return;
    }
    if SCANNING
        .compare_exchange(false, true, Ordering::AcqRel, Ordering::Relaxed)
        .is_err()
    {
        return;
    }
    let homes = reader.boss_homes();
    let (snapshots, ws_projects) = reader.usage_views();
    let (windows, bosses) = query::attribution(&snapshots, &ws_projects);
    std::thread::spawn(move || {
        let _guard = ScanningGuard;
        match scan::run_with(&crate::data_files::data_root(), &homes, &windows, &bosses) {
            Err(error) => eprintln!("Usage scan failed: {error}"),
            Ok(settled_ms) => {
                if let Some(ts) = settled_ms {
                    SETTLED_AT.store(ts, Ordering::Relaxed);
                }
                UPDATED.store(now(), Ordering::Relaxed);
            }
        }
    });
}

pub(crate) fn start(reader: Arc<Reader>) {
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_secs(5));
        loop {
            refresh(false, reader.as_ref());
            std::thread::sleep(BACKGROUND_POLL);
        }
    });
}

fn query_param<'a>(query: Option<&'a str>, key: &str) -> Option<&'a str> {
    let prefix = format!("{key}=");
    query?
        .split('&')
        .find_map(|part| part.strip_prefix(&prefix))
}

fn parse_usage_query(query: Option<&str>) -> Result<query::QuerySpec<'_>, &'static str> {
    let range = query_param(query, "range").unwrap_or("today");
    if !matches!(range, "24h" | "today" | "7d" | "30d" | "90d" | "custom") {
        return Err(crate::preferences::general::text(
            "无效的时间范围",
            "Invalid time range",
        ));
    }
    let granularity = match query_param(query, "granularity") {
        None | Some("") => None,
        Some(g @ ("hour" | "day" | "week")) => Some(g),
        Some(_) => {
            return Err(crate::preferences::general::text(
                "无效的统计粒度",
                "Invalid granularity",
            ));
        }
    };
    let custom = if range == "custom" {
        let raw_from = query_param(query, "from")
            .and_then(|v| v.parse::<i64>().ok())
            .ok_or_else(|| {
                crate::preferences::general::text(
                    "缺少或无效的起始时间",
                    "Missing or invalid start time",
                )
            })?;
        let raw_to = query_param(query, "to")
            .and_then(|v| v.parse::<i64>().ok())
            .ok_or_else(|| {
                crate::preferences::general::text(
                    "缺少或无效的结束时间",
                    "Missing or invalid end time",
                )
            })?;
        if raw_from >= raw_to {
            return Err(crate::preferences::general::text(
                "结束时间必须晚于起始时间",
                "End time must be after start time",
            ));
        }
        let from_ms = buckets::hour_ts_utc(raw_from);
        let to_ms = if raw_to.rem_euclid(buckets::HOUR) == 0 {
            raw_to
        } else {
            buckets::hour_ts_utc(raw_to)
                .checked_add(buckets::HOUR)
                .ok_or_else(|| {
                    crate::preferences::general::text("时间范围溢出", "Time range overflow")
                })?
        };
        let span = to_ms.checked_sub(from_ms).ok_or_else(|| {
            crate::preferences::general::text("时间范围溢出", "Time range overflow")
        })?;
        if span <= 0 || span > buckets::RETENTION_WINDOW_MS {
            return Err(crate::preferences::general::text(
                "自定义时间跨度不能超过 92 天",
                "Custom time range cannot exceed 92 days",
            ));
        }
        Some((from_ms, to_ms))
    } else {
        None
    };
    Ok(query::QuerySpec {
        range,
        custom,
        granularity,
    })
}

pub(crate) fn request(
    reader: &Reader,
    method: &str,
    path: &str,
    query: Option<&str>,
    action: Option<&str>,
) -> Response {
    if path == "/app/usage/quota/refresh" {
        return crate::response::action(method, action, || Response::json(&quota::report(true)));
    }
    if path == "/app/usage/refresh" {
        return crate::response::action(method, action, || {
            refresh(true, reader);
            Response::json(&json!({"ok": true, "scanning": true}))
        });
    }
    if method != "GET" {
        return Response::error(
            405,
            crate::preferences::general::text("此路由只接受 GET", "This route only accepts GET"),
        );
    }
    if path == "/app/usage/quota" {
        return Response::json(&quota::report(false));
    }
    if path == "/app/usage/dream" {
        if query_param(query, "refresh") == Some("1") {
            refresh(false, reader);
        }
        let scanning = SCANNING.load(Ordering::Acquire);
        return match db::open(reader.root()).and_then(|conn| query::dream_usage(&conn, now())) {
            Ok(mut v) => {
                v["scanning"] = json!(scanning);
                Response::json(&v)
            }
            Err(e) => Response::error(500, &e.to_string()),
        };
    }
    if path == "/app/usage/workspace" {
        let Some(group) = query_group(query) else {
            return Response::error(
                400,
                crate::preferences::general::text("缺少工作区", "Missing workspace"),
            );
        };
        return match query::workspace(reader, &group) {
            Ok(v) => Response::json(&v),
            Err(e) => Response::error(500, &e.to_string()),
        };
    }
    if path == "/app/usage/desk" {
        let Some(group) = query_decoded(query, "group") else {
            return Response::error(
                400,
                crate::preferences::general::text("缺少工作区", "Missing workspace"),
            );
        };
        let Some(desk) = query_decoded(query, "desk") else {
            return Response::error(
                400,
                crate::preferences::general::text("缺少工位", "Missing seat"),
            );
        };
        return match query::desk(reader, &group, &desk) {
            Ok(v) => Response::json(&v),
            Err(e) => Response::error(500, &e.to_string()),
        };
    }
    let spec = match parse_usage_query(query) {
        Ok(spec) => spec,
        Err(msg) => return Response::error(400, msg),
    };
    refresh(false, reader);
    match query::respond(reader, &spec) {
        Ok(v) => Response::json(&v),
        Err(e) => Response::error(500, &e.to_string()),
    }
}

fn query_decoded(query: Option<&str>, key: &str) -> Option<String> {
    let raw = query_param(query, key)?;
    let value = percent_decode(raw)?;
    (!value.is_empty()).then_some(value)
}

fn query_group(query: Option<&str>) -> Option<String> {
    query_decoded(query, "group")
}

pub(crate) fn percent_decode(input: &str) -> Option<String> {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' {
            if i + 2 >= bytes.len() {
                return None;
            }
            out.push((hex(bytes[i + 1])? << 4) | hex(bytes[i + 2])?);
            i += 3;
        } else {
            out.push(bytes[i]);
            i += 1;
        }
    }
    String::from_utf8(out).ok()
}

fn hex(byte: u8) -> Option<u8> {
    Some(match byte {
        b'0'..=b'9' => byte - b'0',
        b'a'..=b'f' => byte - b'a' + 10,
        b'A'..=b'F' => byte - b'A' + 10,
        _ => return None,
    })
}
