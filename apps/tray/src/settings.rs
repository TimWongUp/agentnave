//! App settings shared with the service: `settings.json` in the data root.
//!
//! The service reads `max_running` and `account_concurrency` before each start, retention
//! before each cleanup pass and `card_avatar` on each dispatch card refresh (ADR-0140). The App also caps how many desks an office draws. Only the App writes
//! the file.

use std::fs;
use std::io::ErrorKind;
use std::path::Path;

use serde_json::{Map, Value, json};

const FILE: &str = "settings.json";
pub const DEFAULT_MAX_RUNNING: u64 = 8;
const MAX_RUNNING: std::ops::RangeInclusive<u64> = 1..=32;
const ACCOUNT_CONCURRENCY: std::ops::RangeInclusive<u64> = 1..=10;
/// Runs at once per account for a CLI that `account_concurrency` does not name (ADR-0127).
// Like the helper below, no tray view needs the effective limit yet; the tests pin it.
#[cfg_attr(not(test), allow(dead_code))]
pub const DEFAULT_ACCOUNT_CONCURRENCY: u64 = 5;

pub fn defaults() -> Value {
    json!({"version": 1, "max_running": DEFAULT_MAX_RUNNING, "history_retention_days": null, "claude_interactive": true, "account_concurrency": {}, "card_avatar": "logo"})
}

/// Each CLI's per-account limit: a missing map is empty and `null` means no limit. Unknown CLIs
/// are held to the same values and kept.
fn account_limits(value: Option<&Value>) -> Result<Map<String, Value>, String> {
    let Some(value) = value else {
        return Ok(Map::new());
    };
    let allowed = |limit: &Value| {
        limit.is_null()
            || limit
                .as_u64()
                .is_some_and(|n| ACCOUNT_CONCURRENCY.contains(&n))
    };
    value
        .as_object()
        .filter(|limits| limits.values().all(allowed))
        .cloned()
        .ok_or_else(|| "account_concurrency 必须为对象，值为 null 或 1–10 的整数".into())
}

/// The normalized known settings; the same rules as the service:
/// unknown keys are ignored and a missing `max_running` means the default. Older files may still
/// hold `antigravity_interactive`; agy has only its interactive runtime now (ADR-0136), so that
/// key is ignored like any unknown one.
pub fn validate(document: &Value) -> Result<Value, String> {
    let object = document.as_object().ok_or("设置必须为 JSON 对象")?;
    if object.get("version").and_then(Value::as_u64) != Some(1) {
        return Err("version 必须为 1".into());
    }
    let max_running = match object.get("max_running") {
        None => DEFAULT_MAX_RUNNING,
        Some(value) => value
            .as_u64()
            .filter(|value| MAX_RUNNING.contains(value))
            .ok_or("max_running 必须为 1–32 的整数")?,
    };
    let retention = match object.get("history_retention_days") {
        None | Some(Value::Null) => None,
        Some(value) => Some(
            value
                .as_u64()
                .filter(|days| matches!(days, 30 | 90 | 180))
                .ok_or("history_retention_days 必须为 null、30、90 或 180")?,
        ),
    };
    let claude_interactive = match object.get("claude_interactive") {
        None => true,
        Some(value) => value.as_bool().ok_or("claude_interactive 必须为布尔值")?,
    };
    let account_concurrency = account_limits(object.get("account_concurrency"))?;
    let card_avatar = match object.get("card_avatar") {
        None => "logo",
        Some(value) => value
            .as_str()
            .filter(|mode| matches!(*mode, "logo" | "character"))
            .ok_or("card_avatar 必须为 logo 或 character")?,
    };
    Ok(json!({
        "version": 1,
        "max_running": max_running,
        "history_retention_days": retention,
        "claude_interactive": claude_interactive,
        "account_concurrency": account_concurrency,
        "card_avatar": card_avatar,
    }))
}

/// The saved document; `None` when there is none yet.
pub fn read(root: &Path) -> Result<Option<Value>, String> {
    let content = match fs::read(root.join(FILE)) {
        Ok(content) => content,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(format!("无法读取 {FILE}：{error}")),
    };
    let document: Value =
        serde_json::from_slice(&content).map_err(|error| format!("{FILE} 损坏：{error}"))?;
    validate(&document)
        .map(Some)
        .map_err(|error| format!("{FILE} 格式错误：{error}"))
}

/// The effective limit: the saved one, or the default when the file is missing or broken.
pub fn max_running(root: &Path) -> u64 {
    read(root)
        .ok()
        .flatten()
        .and_then(|document| document["max_running"].as_u64())
        .unwrap_or(DEFAULT_MAX_RUNNING)
}

/// Default per-account limit when `account_concurrency` omits a CLI: 5 for Codex, Antigravity
/// and Claude, unlimited for the rest (ADR-0127).
#[cfg_attr(not(test), allow(dead_code))]
pub fn default_account_concurrency(provider: &str) -> Option<u64> {
    matches!(provider, "codex" | "antigravity" | "claude").then_some(DEFAULT_ACCOUNT_CONCURRENCY)
}

/// A CLI's effective per-account limit, `None` for no limit; the default when the file is missing
/// or broken.
#[cfg_attr(not(test), allow(dead_code))]
pub fn account_concurrency(root: &Path, provider: &str) -> Option<u64> {
    let document = read(root).ok().flatten();
    match document
        .as_ref()
        .and_then(|document| document["account_concurrency"].get(provider))
    {
        Some(limit) => limit.as_u64(),
        None => default_account_concurrency(provider),
    }
}

/// What the settings page shows; a broken file reports why and offers the defaults to save.
pub fn state(root: &Path) -> Value {
    match read(root) {
        Ok(Some(document)) => json!({"settings": document, "saved": true, "error": null}),
        Ok(None) => json!({"settings": defaults(), "saved": false, "error": null}),
        Err(error) => json!({"settings": defaults(), "saved": false, "error": error}),
    }
}

/// Save over the file on disk: the given keys win and keys this build does not know stay,
/// so a page that saves one setting keeps the others, the service's and newer versions'.
pub fn save(root: &Path, document: &Value) -> Result<(), String> {
    let given = document.as_object().ok_or("设置必须为 JSON 对象")?;
    let mut merged = fs::read(root.join(FILE))
        .ok()
        .and_then(|content| serde_json::from_slice::<Value>(&content).ok())
        .and_then(|saved| saved.as_object().cloned())
        .unwrap_or_default();
    // A broken saved limit must not block saving other keys; it falls back to the default.
    let saved_limit = merged.get("max_running").and_then(Value::as_u64);
    if !saved_limit.is_some_and(|limit| MAX_RUNNING.contains(&limit)) {
        merged.remove("max_running");
    }
    // The same for a broken saved account map.
    if account_limits(merged.get("account_concurrency")).is_err() {
        merged.remove("account_concurrency");
    }
    // And for a card avatar mode this build does not know.
    if merged
        .get("card_avatar")
        .is_some_and(|mode| !matches!(mode.as_str(), Some("logo" | "character")))
    {
        merged.remove("card_avatar");
    }
    merged.extend(given.clone());
    let known = validate(&Value::Object(merged.clone()))?;
    merged.extend(known.as_object().cloned().unwrap_or_default());
    crate::data_files::write_atomic(root, FILE, &Value::Object(merged))
}

pub(crate) fn request(
    root: &std::path::Path,
    method: &str,
    action: Option<&str>,
    body: &[u8],
) -> crate::response::Response {
    use crate::response::{Response, save, with_payload};

    if method == "GET" {
        return Response::json(&crate::settings::state(root));
    }
    if method != "POST" {
        return Response::error(405, "此路由只接受 GET 或 POST");
    }
    with_payload(action, body, |payload| {
        save(
            root,
            &payload,
            crate::settings::validate,
            crate::settings::save,
        )
    })
}

#[cfg(test)]
mod tests;
