//! review-settings.json (ADR-0172): the two review switches both clients share. The App writes it
//! and the service reads it; `review-slots.json` stays as older versions know it. A field left out
//! was never touched: `auto_depth` then follows `seats.json`'s picker and `prefer_different_family`
//! is on, so a save writes only the fields the user picked.

use crate::data_files::write_atomic;
use crate::response::{Response, with_payload};
use serde_json::{Map, Value, json};
use std::fs;
use std::io::ErrorKind;
use std::path::Path;
use std::sync::Mutex;

pub const FILE: &str = "review-settings.json";
const SWITCHES: [&str; 2] = ["auto_depth", "prefer_different_family"];

/// Held from reading the file to replacing it, so two saves never drop each other's field.
static SAVING: Mutex<()> = Mutex::new(());

fn check_switches<'a>(fields: impl Iterator<Item = (&'a String, &'a Value)>) -> Result<(), String> {
    for (key, value) in fields {
        if !SWITCHES.contains(&key.as_str()) {
            return Err(format!("{FILE} 含未知字段 {key}"));
        }
        if !value.is_boolean() {
            return Err(format!("{FILE} 的 {key} 必须为布尔值"));
        }
    }
    Ok(())
}

pub(crate) fn validate(document: &Value) -> Result<(), String> {
    let top = document
        .as_object()
        .ok_or_else(|| format!("{FILE} 必须为对象"))?;
    if top.get("version").and_then(Value::as_u64) != Some(1) {
        return Err(format!("{FILE} 的 version 必须为 1"));
    }
    check_switches(top.iter().filter(|(key, _)| *key != "version"))
}

/// The saved switches; a missing file has none set. A damaged one is an error, never the defaults.
pub fn read(root: &Path) -> Result<Value, String> {
    let content = match fs::read(root.join(FILE)) {
        Ok(content) => content,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(json!({"version": 1})),
        Err(error) => return Err(format!("无法读取 {FILE}：{error}")),
    };
    let document =
        serde_json::from_slice(&content).map_err(|error| format!("{FILE} 损坏：{error}"))?;
    validate(&document).map_err(|error| format!("{FILE} 格式错误：{error}"))?;
    Ok(document)
}

pub(crate) fn request(root: &Path, method: &str, action: Option<&str>, body: &[u8]) -> Response {
    match method {
        "GET" => {
            let (document, error) = match read(root) {
                Ok(document) => (document, Value::Null),
                Err(error) => (Value::Null, json!(error)),
            };
            Response::json(&json!({"document": document, "error": error}))
        }
        "POST" => with_payload(action, body, |payload| match payload.as_object() {
            Some(picked) if !picked.is_empty() => save_request(root, picked),
            _ => Response::error(400, "请求必须为至少含一个开关的对象"),
        }),
        _ => Response::error(405, "此路由只接受 GET 或 POST"),
    }
}

/// Sets the switches in the body and keeps the rest of the file, unset ones included.
fn save_request(root: &Path, picked: &Map<String, Value>) -> Response {
    if let Err(error) = check_switches(picked.iter()) {
        return Response::error(400, &error);
    }
    let _saving = SAVING.lock().unwrap_or_else(|p| p.into_inner());
    let mut document = match read(root) {
        Ok(document) => document,
        Err(error) => return Response::error(409, &error),
    };
    for (key, value) in picked {
        document[key.as_str()] = value.clone();
    }
    match write_atomic(root, FILE, &document) {
        Ok(()) => Response::json(&json!({"saved": true, "document": document})),
        Err(error) => Response::error(500, &error),
    }
}

#[cfg(test)]
mod tests;
