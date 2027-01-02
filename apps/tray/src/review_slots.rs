//! review-slots.json (ADR-0140): the three review slots (`review-main`, `review-quick`,
//! `review-verify`) for both local CLI picks and T3 Code candidate lists. Slot metadata and
//! legacy role mappings come from the single cross-language source `src/agentnave/review_seats.json`.

use crate::data_files::write_atomic;
use crate::hosts::{Hosts, rule_files, sync_orchestration};
use crate::preferences::general::text;
use crate::response::{Response, with_payload};
use serde_json::{Map, Value, json};
use std::fs;
use std::io::ErrorKind;
use std::path::Path;
use std::sync::{LazyLock, Mutex};

pub const FILE: &str = "review-slots.json";
const TOP_FIELDS: [&str; 3] = ["version", "local", "t3"];

static CONFIG: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../../src/agentnave/review_seats.json"))
        .expect("valid bundled review seats")
});

/// Slot metadata in display order, served to the settings page by `GET /app/review-slots`.
pub fn slots() -> &'static Value {
    &CONFIG["slots"]
}

pub fn is_slot_id(id: &str) -> bool {
    slots()
        .as_array()
        .into_iter()
        .flatten()
        .any(|slot| slot["id"].as_str() == Some(id))
}

pub fn is_legacy_role(id: &str) -> bool {
    CONFIG["legacy_roles"]
        .as_object()
        .is_some_and(|roles| roles.contains_key(id))
}

/// Both the three slot ids and the nine legacy review roles are reserved and cannot be reused
/// as custom task seat ids.
pub fn is_reserved_id(id: &str) -> bool {
    is_slot_id(id) || is_legacy_role(id)
}

fn legacy_verify_priority() -> Vec<&'static str> {
    CONFIG["legacy_verify_priority"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .collect()
}

#[cfg(test)]
pub fn empty() -> Value {
    json!({"version": 1, "local": {}, "t3": {}})
}

pub fn validate(document: &Value) -> Result<(), String> {
    let top = document.as_object().ok_or_else(|| {
        text(
            &format!("{FILE} 必须为对象"),
            &format!("{FILE} must be an object"),
        )
        .to_owned()
    })?;
    if let Some(key) = top.keys().find(|key| !TOP_FIELDS.contains(&key.as_str())) {
        return Err(text(
            &format!("{FILE} 含未知字段 {key}"),
            &format!("{FILE} contains unknown field {key}"),
        )
        .to_owned());
    }
    if top.get("version").and_then(Value::as_u64) != Some(1) {
        return Err(text(
            &format!("{FILE} 的 version 必须为 1"),
            &format!("{FILE} version must be 1"),
        )
        .to_owned());
    }
    if let Some(local) = top.get("local") {
        let local = local.as_object().ok_or_else(|| {
            text(
                &format!("{FILE} 的 local 必须为对象"),
                &format!("{FILE} local must be an object"),
            )
            .to_owned()
        })?;
        for (slot, seat) in local {
            if !is_slot_id(slot) {
                return Err(text(
                    &format!("local 含未知评审槽位 {slot}"),
                    &format!("local contains unknown review slot {slot}"),
                )
                .to_owned());
            }
            crate::members::validate_seat(seat, &format!("local.{slot}"))?;
        }
    }
    if let Some(t3) = top.get("t3") {
        let t3 = t3.as_object().ok_or_else(|| {
            text(
                &format!("{FILE} 的 t3 必须为对象"),
                &format!("{FILE} t3 must be an object"),
            )
            .to_owned()
        })?;
        for (slot, candidates) in t3 {
            if !is_slot_id(slot) {
                return Err(text(
                    &format!("t3 含未知评审槽位 {slot}"),
                    &format!("t3 contains unknown review slot {slot}"),
                )
                .to_owned());
            }
            crate::t3_seats::validate_candidates(candidates, &format!("t3.{slot}"), false)?;
        }
    }
    Ok(())
}

/// Reads `review-slots.json` directly when present; returns `Ok(None)` when absent.
/// A corrupt or schema-invalid file is reported as an error and never falls back to legacy files.
pub fn read_raw(root: &Path) -> Result<Option<Value>, String> {
    let content = match fs::read(root.join(FILE)) {
        Ok(content) => content,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(None),
        Err(error) => {
            return Err(text(
                &format!("无法读取 {FILE}：{error}"),
                &format!("Failed to read {FILE}: {error}"),
            )
            .to_owned());
        }
    };
    let mut document = serde_json::from_slice(&content).map_err(|error| {
        text(
            &format!("{FILE} 损坏：{error}"),
            &format!("{FILE} is corrupted: {error}"),
        )
        .to_owned()
    })?;
    crate::retired_providers::review_slots(&mut document);
    validate(&document).map_err(|error| {
        text(
            &format!("{FILE} 格式错误：{error}"),
            &format!("{FILE} has an invalid format: {error}"),
        )
        .to_owned()
    })?;
    Ok(Some(document))
}

fn normalized_view(document: Value) -> Value {
    let local = document
        .get("local")
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();
    let t3 = document
        .get("t3")
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();
    json!({"version": 1, "local": local, "t3": t3})
}

fn derive_local(root: &Path) -> Map<String, Value> {
    let mut local = Map::new();
    let Ok(review) = crate::members::read_review(root) else {
        return local;
    };
    let Some(seats) = review.get("seats").and_then(Value::as_object) else {
        return local;
    };
    if let Some(seat) = seats.get("correctness-reviewer") {
        local.insert("review-main".into(), seat.clone());
    }
    if let Some(seat) = seats.get("correctness-reviewer-easy") {
        local.insert("review-quick".into(), seat.clone());
    }
    for role in legacy_verify_priority() {
        if let Some(seat) = seats.get(role) {
            local.insert("review-verify".into(), seat.clone());
            break;
        }
    }
    local
}

fn non_empty_candidates(roles: &Map<String, Value>, role: &str) -> Option<Value> {
    let value = roles.get(role)?;
    value
        .as_array()
        .filter(|list| !list.is_empty())
        .map(|_| value.clone())
}

fn derive_t3_from_doc(doc: &Value) -> Map<String, Value> {
    let mut t3 = Map::new();
    let Some(roles) = doc.get("review").and_then(Value::as_object) else {
        return t3;
    };
    if let Some(list) = non_empty_candidates(roles, "correctness-reviewer") {
        t3.insert("review-main".into(), list);
    }
    if let Some(list) = non_empty_candidates(roles, "correctness-reviewer-easy") {
        t3.insert("review-quick".into(), list);
    }
    for role in legacy_verify_priority() {
        if let Some(list) = non_empty_candidates(roles, role) {
            t3.insert("review-verify".into(), list);
            break;
        }
    }
    t3
}

fn derive_t3(root: &Path) -> Map<String, Value> {
    match crate::t3_seats::read(root) {
        Ok(Some(doc)) => derive_t3_from_doc(&doc),
        _ => Map::new(),
    }
}

/// Whether a standalone legacy `t3-seats.json` document yields at least one derived T3 review slot.
pub fn has_derived_t3_candidates(t3_doc: &Value) -> bool {
    !derive_t3_from_doc(t3_doc).is_empty()
}

/// Whether effective T3 review slots have candidates for a candidate `t3-seats.json` being saved:
/// uses `review-slots.json` when present (ignoring legacy `t3_doc.review`), else derives from `t3_doc`.
pub fn has_t3_candidates_for_t3_doc(root: &Path, t3_doc: &Value) -> bool {
    match read_raw(root) {
        Ok(Some(document)) => has_t3_candidates(&document),
        Ok(None) => has_derived_t3_candidates(t3_doc),
        Err(_) => false,
    }
}

/// Read-only derivation from legacy `review.json` and `t3-seats.json`, returning the derived
/// document and whether any migratable entry was found.
fn derive_from_legacy(root: &Path) -> (Value, bool) {
    let local = derive_local(root);
    let t3 = derive_t3(root);
    let has_any = !local.is_empty() || !t3.is_empty();
    (json!({"version": 1, "local": local, "t3": t3}), has_any)
}

/// Resolves the effective review slots document without writing to disk: uses `review-slots.json`
/// when present, or derives read-only from legacy `review.json` + `t3-seats.json` when absent.
pub fn resolve(root: &Path) -> Result<Value, String> {
    match read_raw(root)? {
        Some(document) => Ok(normalized_view(document)),
        None => Ok(derive_from_legacy(root).0),
    }
}

/// Lossless automatic migration: writes `review-slots.json` once when it is missing, non-preview,
/// and at least one legacy review entry exists. Never modifies or deletes legacy files.
pub fn auto_migrate(root: &Path, preview: bool) -> Result<bool, String> {
    if preview || root.join(FILE).exists() {
        return Ok(false);
    }
    let (document, has_any) = derive_from_legacy(root);
    if !has_any {
        return Ok(false);
    }
    save(root, &document)?;
    Ok(true)
}

pub fn save(root: &Path, document: &Value) -> Result<(), String> {
    validate(document)?;
    write_atomic(root, FILE, document)
}

/// Whether `review-slots.json` has at least one non-empty T3 candidate list.
pub fn has_t3_candidates(document: &Value) -> bool {
    document
        .get("t3")
        .and_then(Value::as_object)
        .is_some_and(|t3| {
            t3.values()
                .any(|list| list.as_array().is_some_and(|items| !items.is_empty()))
        })
}

/// Whether the effective review slots in `root` carry any non-empty T3 candidate list.
pub fn has_t3_candidates_in_root(root: &Path) -> bool {
    resolve(root)
        .map(|doc| has_t3_candidates(&doc))
        .unwrap_or(false)
}

fn t3_active_in_root(root: &Path) -> bool {
    let Ok(Some(t3)) = crate::t3_seats::read(root) else {
        return false;
    };
    crate::t3_seats::is_active_with_review(&t3, has_t3_candidates_in_root(root))
}

pub(crate) fn request(
    root: &Path,
    host_state: &Mutex<Option<Hosts>>,
    method: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    if method == "GET" {
        let _ = auto_migrate(root, crate::PREVIEW);
        let (document, error) = match resolve(root) {
            Ok(document) => (document, Value::Null),
            Err(error) => (Value::Null, json!(error)),
        };
        return Response::json(&json!({
            "slots": slots(),
            "document": document,
            "error": error,
        }));
    }
    if method != "POST" {
        return Response::error(
            405,
            text(
                "此路由只接受 GET 或 POST",
                "This route only accepts GET or POST",
            ),
        );
    }
    with_payload(action, body, |payload| {
        save_request(root, host_state, payload)
    })
}

fn save_request(root: &Path, host_state: &Mutex<Option<Hosts>>, payload: Value) -> Response {
    if let Err(error) = validate(&payload) {
        return Response::error(400, &error);
    }
    let before_active = t3_active_in_root(root);
    let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    if let Err(error) = save(root, &payload) {
        return Response::error(500, &error);
    }
    let after_active = t3_active_in_root(root);
    let failures = if before_active != after_active {
        guard
            .as_ref()
            .map(|hosts| sync_orchestration(root, hosts, &[]))
            .unwrap_or_default()
    } else {
        Vec::new()
    };
    drop(guard);
    if before_active != after_active {
        let rules = rule_files(root, host_state);
        return Response::json(&json!({
            "saved": true,
            "failures": failures,
            "files": rules["files"],
            "bosses": rules["bosses"],
        }));
    }
    Response::json(&json!({ "saved": true }))
}

#[cfg(test)]
mod tests;
