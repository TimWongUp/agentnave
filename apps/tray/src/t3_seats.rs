//! t3-seats.json (ADR-0121): the T3 Code orchestration switch, random-candidates flag, the bosses it
//! is on for, task seat catalog and review roles. The App writes it; the Python service (`src/agentnave/t3_seats.py`)
//! reads it on T3 main threads. Schema checks here mirror `T3SeatsFile` so any file the App writes
//! is one the service accepts.

use crate::data_files::write_atomic;
use crate::orchestration_roles::{
    MAX_SEATS, object, trim_text, validate_seat_cards, validate_seat_metadata,
};
use crate::preferences::general::text;
use serde_json::{Value, json};
use std::fs;
use std::io::ErrorKind;
use std::path::Path;

pub const FILE: &str = "t3-seats.json";
const MAX_CANDIDATES: usize = 4;
const MAX_OPTIONS: usize = 1;
const TOP_FIELDS: [&str; 6] = [
    "version",
    "enabled",
    "random_candidates",
    "bosses",
    "seats",
    "review",
];
const SEAT_FIELDS: [&str; 7] = [
    "id",
    "kind",
    "role",
    "description",
    "access",
    "difficulty",
    "candidates",
];
const CANDIDATE_FIELDS: [&str; 4] = ["instance", "model", "options", "weight"];
const OPTION_FIELDS: [&str; 2] = ["id", "value"];

/// Options that govern permissions, sandbox, execution mode or service tiers must never be stored
/// in T3 seat candidates (mirrors `FORBIDDEN_T3_OPTION_IDS` in `src/agentnave/t3_seats.py`).
pub(crate) const FORBIDDEN_OPTION_IDS: [&str; 11] = [
    "mode",
    "sandbox",
    "multitask",
    "permission",
    "permissionmode",
    "approvalpolicy",
    "runtimemode",
    "fastmode",
    "ultracode",
    "servicetier",
    "cyberaccessprogram",
];

pub(crate) fn is_forbidden_option_id(id: &str) -> bool {
    FORBIDDEN_OPTION_IDS.contains(&id.to_lowercase().as_str())
}

fn non_empty_trimmed(value: &str) -> bool {
    !value.is_empty() && value == value.trim()
}

fn validate_option(option: &Value, what: &str) -> Result<(), String> {
    let fields = object(option, what)?;
    if let Some(key) = fields
        .keys()
        .find(|key| !OPTION_FIELDS.contains(&key.as_str()))
    {
        return Err(text(
            &format!("{what} 含未知字段 {key}"),
            &format!("{what} contains unknown field {key}"),
        )
        .to_owned());
    }
    let Some(id) = fields.get("id").and_then(Value::as_str) else {
        return Err(text(
            &format!("{what} 缺少推理档标识"),
            &format!("{what} is missing reasoning option ID"),
        )
        .to_owned());
    };
    if !non_empty_trimmed(id) {
        return Err(text(
            &format!("{what} 的推理档标识不能为空且不能含首尾空白"),
            &format!("{what} reasoning option ID must be non-empty without leading or trailing whitespace"),
        )
        .to_owned());
    }
    if is_forbidden_option_id(id) {
        return Err(text(
            &format!("{what} 不能保存权限或模式类选项 {id}"),
            &format!("{what} must not store permission or mode option {id}"),
        )
        .to_owned());
    }
    let Some(value) = fields.get("value").and_then(Value::as_str) else {
        return Err(text(
            &format!("{what} 缺少推理档取值"),
            &format!("{what} is missing reasoning option value"),
        )
        .to_owned());
    };
    if value.trim().is_empty() {
        return Err(text(
            &format!("{what} 的推理档取值不能为空"),
            &format!("{what} reasoning option value must not be empty"),
        )
        .to_owned());
    }
    Ok(())
}

fn validate_candidate(candidate: &Value, what: &str, weighted: bool) -> Result<(), String> {
    let fields = object(candidate, what)?;
    if let Some(key) = fields
        .keys()
        .find(|key| !CANDIDATE_FIELDS.contains(&key.as_str()))
    {
        return Err(text(
            &format!("{what} 含未知字段 {key}"),
            &format!("{what} contains unknown field {key}"),
        )
        .to_owned());
    }
    if !fields
        .get("instance")
        .and_then(Value::as_str)
        .is_some_and(non_empty_trimmed)
    {
        return Err(text(
            &format!("{what} 的实例标识无效"),
            &format!("{what} has an invalid instance ID"),
        )
        .to_owned());
    }
    if !fields
        .get("model")
        .and_then(Value::as_str)
        .is_some_and(non_empty_trimmed)
    {
        return Err(text(
            &format!("{what} 的模型名无效"),
            &format!("{what} has an invalid model name"),
        )
        .to_owned());
    }
    crate::members::validate_weight(fields, what, weighted)?;
    if let Some(options) = fields.get("options") {
        let list = options.as_array().ok_or_else(|| {
            text(
                &format!("{what} 的 options 必须为数组"),
                &format!("{what}.options must be an array"),
            )
            .to_owned()
        })?;
        if list.len() > MAX_OPTIONS {
            return Err(text(
                &format!("{what} 最多只能带 {MAX_OPTIONS} 个推理档选项"),
                &format!("{what} allows at most {MAX_OPTIONS} reasoning option"),
            )
            .to_owned());
        }
        for (index, option) in list.iter().enumerate() {
            validate_option(option, &format!("{what}.options[{index}]"))?;
        }
    }
    Ok(())
}

/// A candidate list; `weighted` only for a task seat's, as an image seat or a review slot keeps
/// its order and every weight at 1.
pub(crate) fn validate_candidates(value: &Value, what: &str, weighted: bool) -> Result<(), String> {
    let list = value.as_array().ok_or_else(|| {
        text(
            &format!("{what} 必须为数组"),
            &format!("{what} must be an array"),
        )
        .to_owned()
    })?;
    if list.len() > MAX_CANDIDATES {
        return Err(text(
            &format!("{what} 最多 {MAX_CANDIDATES} 个候选"),
            &format!("{what} allows at most {MAX_CANDIDATES} candidates"),
        )
        .to_owned());
    }
    for (index, candidate) in list.iter().enumerate() {
        validate_candidate(candidate, &format!("{what}[{index}]"), weighted)?;
    }
    Ok(())
}

fn validate_seat(seat: &Value, what: &str) -> Result<(), String> {
    let fields = object(seat, what)?;
    if let Some(key) = fields
        .keys()
        .find(|key| !SEAT_FIELDS.contains(&key.as_str()))
    {
        return Err(text(
            &format!("{what} 含未知字段 {key}"),
            &format!("{what} contains unknown field {key}"),
        )
        .to_owned());
    }
    validate_seat_metadata(fields, what)?;
    if let Some(id) = fields.get("id").and_then(Value::as_str)
        && crate::review_slots::is_reserved_id(id)
    {
        return Err(text(
            &format!("{what} 的标识与评审角色重名"),
            &format!("{what} ID conflicts with a review role"),
        )
        .to_owned());
    }
    if let Some(candidates) = fields.get("candidates") {
        let weighted = fields.get("kind").and_then(Value::as_str)
            != Some(crate::orchestration_roles::IMAGE_KIND);
        validate_candidates(candidates, &format!("{what}.candidates"), weighted)?;
    }
    Ok(())
}

/// Validates `t3-seats.json` against the exact `T3SeatsFile` schema on the server.
pub fn validate(document: &Value) -> Result<(), String> {
    let top = object(document, FILE)?;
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
    for flag in ["enabled", "random_candidates"] {
        if top.get(flag).is_some_and(|value| !value.is_boolean()) {
            return Err(text(
                &format!("{flag} 必须为布尔值"),
                &format!("{flag} must be a boolean"),
            )
            .to_owned());
        }
    }
    if let Some(bosses) = top.get("bosses").filter(|bosses| !bosses.is_null()) {
        let list = bosses
            .as_array()
            .ok_or_else(|| text("bosses 必须为数组", "bosses must be an array"))?;
        for (index, boss) in list.iter().enumerate() {
            let Some(id) = boss.as_str().filter(|id| {
                crate::rules::T3_BOSSES.contains(id) || crate::rules::LEGACY_T3_BOSSES.contains(id)
            }) else {
                return Err(text(
                    &format!("bosses[{index}] 不是 T3 支持的 CLI"),
                    &format!("bosses[{index}] is not a T3-supported CLI"),
                )
                .to_owned());
            };
            if list[..index]
                .iter()
                .any(|earlier| earlier.as_str() == Some(id))
            {
                return Err(text(
                    &format!("bosses 含重复的 {id}"),
                    &format!("bosses contains duplicate entry {id}"),
                )
                .to_owned());
            }
        }
    }
    let seats = match top.get("seats") {
        None => &Vec::new(),
        Some(seats) => seats
            .as_array()
            .ok_or_else(|| text("seats 必须为数组", "seats must be an array"))?,
    };
    if seats.len() > MAX_SEATS {
        return Err(text(
            &format!("工位最多 {MAX_SEATS} 个"),
            &format!("At most {MAX_SEATS} seats are allowed"),
        )
        .to_owned());
    }
    for (index, seat) in seats.iter().enumerate() {
        validate_seat(seat, &format!("seats[{index}]"))?;
    }
    validate_seat_cards(seats)?;
    if let Some(review) = top.get("review") {
        let roles = object(review, "review")?;
        for (role, candidates) in roles {
            if !crate::review_slots::is_legacy_role(role) {
                return Err(text(
                    &format!("review 含未知评审角色 {role}"),
                    &format!("review contains unknown review role {role}"),
                )
                .to_owned());
            }
            validate_candidates(candidates, &format!("review.{role}"), false)?;
        }
    }
    Ok(())
}

/// Whether at least one task seat has a candidate configured.
pub fn has_task_candidates(document: &Value) -> bool {
    document
        .get("seats")
        .and_then(Value::as_array)
        .is_some_and(|seats| {
            seats.iter().any(|seat| {
                seat.get("candidates")
                    .and_then(Value::as_array)
                    .is_some_and(|list| !list.is_empty())
            })
        })
}

/// Whether a validated `t3-seats.json` activates T3 orchestration without a separate `review-slots.json`.
#[cfg(test)]
pub fn is_active(document: &Value) -> bool {
    is_active_with_review(
        document,
        crate::review_slots::has_derived_t3_candidates(document),
    )
}

/// Whether `t3-seats.json` activates T3 orchestration given whether effective T3 review slots
/// (from `review-slots.json` when present, else derived from legacy `review`) have candidates.
pub fn is_active_with_review(document: &Value, review_has_t3: bool) -> bool {
    document.get("enabled").and_then(Value::as_bool) == Some(true)
        && (has_task_candidates(document) || review_has_t3)
}

/// Schema validation plus the App save gate: turning T3 orchestration on requires at least one
/// candidate across task seats or effective review slots.
#[cfg(test)]
pub fn validate_for_save(document: &Value) -> Result<(), String> {
    validate_for_save_with_review(
        document,
        crate::review_slots::has_derived_t3_candidates(document),
    )
}

pub fn validate_for_save_with_review(document: &Value, review_has_t3: bool) -> Result<(), String> {
    validate(document)?;
    if document.get("enabled").and_then(Value::as_bool) == Some(true)
        && !has_task_candidates(document)
        && !review_has_t3
    {
        return Err(text(
            "开启 T3 编排前，至少要为一个任务工位或评审槽位选定候选模型",
            "Select at least one candidate model for a task seat or review slot before enabling T3 orchestration",
        )
        .into());
    }
    Ok(())
}

/// Trims seat roles and descriptions using the shared table before validation and saving, and
/// drops the bosses T3 orchestration no longer lists (an explicit empty list stays empty).
pub fn normalize(document: &mut Value) {
    let Some(top) = document.as_object_mut() else {
        return;
    };
    if let Some(bosses) = top.get_mut("bosses").and_then(Value::as_array_mut) {
        bosses.retain(|boss| {
            !boss
                .as_str()
                .is_some_and(|id| crate::rules::LEGACY_T3_BOSSES.contains(&id))
        });
    }
    for seat in top
        .get_mut("seats")
        .and_then(Value::as_array_mut)
        .into_iter()
        .flatten()
    {
        if let Some(fields) = seat.as_object_mut() {
            for key in ["role", "description"] {
                if let Some(value) = fields
                    .get(key)
                    .and_then(Value::as_str)
                    .map(|text| trim_text(text).to_owned())
                {
                    fields.insert(key.into(), json!(value));
                }
            }
            // A weight of 1 is left out, so a table nobody weighted saves as before.
            for candidate in fields
                .get_mut("candidates")
                .and_then(Value::as_array_mut)
                .into_iter()
                .flatten()
                .filter_map(Value::as_object_mut)
            {
                crate::members::drop_default_weight(candidate);
            }
        }
    }
}

/// None while the file is missing, which means T3 orchestration has not been configured yet.
pub fn read(root: &Path) -> Result<Option<Value>, String> {
    read_as(root, crate::PREVIEW)
}

pub(crate) fn read_as(root: &Path, preview: bool) -> Result<Option<Value>, String> {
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
    if preview {
        crate::seats::convert_groups(&mut document, true);
    }
    validate(&document).map_err(|error| {
        text(
            &format!("{FILE} 格式错误：{error}"),
            &format!("{FILE} has an invalid format: {error}"),
        )
        .to_owned()
    })?;
    Ok(Some(document))
}

#[cfg(test)]
pub fn save(root: &Path, document: &Value) -> Result<(), String> {
    save_with_review(root, document, false)
}

pub fn save_with_review(root: &Path, document: &Value, review_has_t3: bool) -> Result<(), String> {
    validate_for_save_with_review(document, review_has_t3)?;
    write_atomic(root, FILE, document)
}

#[cfg(test)]
mod tests;
