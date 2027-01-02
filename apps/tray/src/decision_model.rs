//! decision-model.json and decision-keys.json (ADR-0123, ADR-0149, ADR-0155): the decision model's
//! platform, model and address, and each platform's API key. The settings page sets the model up
//! front, whoever picks the seats; the scorer and memory classification use it too. Only the App
//! writes these files; the Python service reads them on every call. The checks here mirror the
//! service's, so a file this module writes is one the service accepts.
//!
//! The older decision-seats.json is read once, when the App first runs this version, to copy its
//! decision model here; it is never written (ADR-0155 §6).

mod keys;
mod models;

use crate::data_files::write_atomic;
use crate::orchestration_roles::object;
use crate::preferences::general::text;
use serde_json::{Map, Value, json};
use std::fs;
use std::io::ErrorKind;
use std::path::Path;

pub(crate) use keys::{key_previews, keys_state, no_keys, save_key};
use models::{Address, Key, Model, Source, source};
pub(crate) use models::{fetch_models, providers};

pub(crate) const FILE: &str = "decision-model.json";
/// The file an older App kept the decision model in, with the seats it recommended from.
pub(crate) const LEGACY_FILE: &str = "decision-seats.json";
/// The fields this file holds besides `version`; the older file held the same three.
pub(crate) const FIELDS: [&str; 3] = ["decision_provider", "decision_model", "decision_base_url"];

/// The address of a source that takes one, as it is saved; the checks are those of the summary
/// service's custom address.
fn normalize_address(address: &str) -> Result<String, String> {
    let address = address.trim();
    if address.chars().count() > 512 {
        return Err(text(
            "决策模型 API 地址过长",
            "Decision model API URL is too long",
        )
        .into());
    }
    crate::endpoint::normalize_endpoint(address, text("决策模型 API", "Decision model API"))
}

/// The source the file names, the default one while it names none.
fn source_of(top: &Map<String, Value>) -> Result<&'static Source, String> {
    let id = match top.get("decision_provider") {
        None => models::DEFAULT_SOURCE,
        Some(Value::String(id)) => id,
        Some(_) => {
            return Err(text("决策来源必须为字符串", "Decision provider must be a string").into());
        }
    };
    source(id).ok_or_else(|| text("决策来源不受支持", "Unsupported decision provider").into())
}

fn validate_source(top: &Map<String, Value>) -> Result<(), String> {
    let source = source_of(top)?;
    let address = match top.get("decision_base_url") {
        None | Some(Value::Null) => "",
        Some(Value::String(address)) => address.as_str(),
        Some(_) => {
            return Err(text(
                "decision_base_url 必须为字符串",
                "decision_base_url must be a string",
            )
            .into());
        }
    };
    match source.address {
        Address::None if !address.trim().is_empty() => {
            return Err(text(
                &format!("{} 不使用自定义 API 地址", source.id),
                &format!("{} does not use a custom API URL", source.id),
            )
            .to_owned());
        }
        Address::Required => drop(normalize_address(address)?),
        _ => {}
    }
    let model = match top.get("decision_model") {
        None => None,
        Some(Value::String(model)) => Some(model.trim()),
        Some(_) => {
            return Err(text("决策模型必须为字符串", "Decision model must be a string").into());
        }
    };
    match (&source.model, model) {
        (Model::Fixed(fixed), Some(model)) if model != *fixed => {
            Err(text("决策模型不受支持", "Unsupported decision model").into())
        }
        (Model::Free, None) => Err(text("请填写决策模型", "Enter a decision model").into()),
        (_, Some(model)) if !models::valid_model_id(model) => Err(text(
            "决策模型需为 1 到 200 个可见 ASCII 字符",
            "Decision model must be 1 to 200 visible ASCII characters",
        )
        .into()),
        _ => Ok(()),
    }
}

/// decision-model.json: `{"version": 1, "decision_provider"?: "gemini" | "openai" | "typesafe" |
/// "openrouter" | "custom" | "perplexity", "decision_model"?, "decision_base_url"?: only for
/// "custom"}`.
pub fn validate(document: &Value) -> Result<(), String> {
    let top = object(document, FILE)?;
    if let Some(key) = top
        .keys()
        .find(|key| key.as_str() != "version" && !FIELDS.contains(&key.as_str()))
    {
        return Err(text(
            &format!("{FILE} 含未知字段 {key}"),
            &format!("{FILE} contains unknown field {key}"),
        )
        .to_owned());
    }
    if document["version"].as_u64() != Some(1) {
        return Err(text(
            &format!("{FILE} 的 version 必须为 1"),
            &format!("{FILE} version must be 1"),
        )
        .to_owned());
    }
    validate_source(top)
}

/// The document as the page sends it, made ready to save: the source's own model named when the
/// page names none, the address as the service reads it, and the default source left implicit.
pub fn normalize(document: &mut Value) {
    // Anything but an object is left as it is, for `validate` to refuse.
    let Some(top) = document.as_object_mut() else {
        return;
    };
    // A source that is not one is left for `validate` too.
    let Ok(source) = source_of(top) else {
        return;
    };
    if let Some(model) = top.get("decision_model").and_then(Value::as_str) {
        top.insert("decision_model".into(), json!(model.trim()));
    }
    if let Some(default) = source.default_model() {
        top.entry("decision_model").or_insert(json!(default));
    }
    if source.id == models::DEFAULT_SOURCE {
        top.remove("decision_provider");
        if top
            .get("decision_base_url")
            .and_then(Value::as_str)
            .is_some_and(|address| address.trim().is_empty())
        {
            top.remove("decision_base_url");
        }
    } else if let Some(address) = top.get("decision_base_url").and_then(Value::as_str) {
        // The address as it is saved when it is a good one; a bad one is left for `validate`.
        match normalize_address(address) {
            Ok(address) => top.insert("decision_base_url".into(), json!(address)),
            Err(_) if address.trim().is_empty() => top.remove("decision_base_url"),
            Err(_) => None,
        };
    }
}

/// A source the service no longer offers reads with its name only, which the page shows as no
/// source chosen; saving it is still refused (ADR-0149). Returns its name.
fn take_retired(document: &mut Value) -> Option<String> {
    let top = document.as_object_mut()?;
    let id = top.get("decision_provider")?.as_str()?.to_owned();
    crate::retired_providers::RETIRED_DECISION_SOURCES
        .contains(&id.as_str())
        .then(|| {
            for field in FIELDS {
                top.remove(field);
            }
            id
        })
}

fn read_file(root: &Path) -> Result<Option<Value>, String> {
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
    let retired = take_retired(&mut document);
    validate(&document).map_err(|error| {
        text(
            &format!("{FILE} 格式错误：{error}"),
            &format!("{FILE} has an invalid format: {error}"),
        )
        .to_owned()
    })?;
    if let Some(id) = retired {
        document["decision_provider"] = json!(id);
    }
    Ok(Some(document))
}

/// None while no decision model is set up. A preview build that finds this version never ran
/// here reads what the first run would copy, without writing it.
pub fn read(root: &Path) -> Result<Option<Value>, String> {
    read_as(root, crate::PREVIEW)
}

pub(crate) fn read_as(root: &Path, preview: bool) -> Result<Option<Value>, String> {
    let document = read_file(root)?;
    if document.is_none() && preview && !crate::seats::exists(root) {
        return Ok(legacy(root));
    }
    Ok(document)
}

fn is_symlink_entry(path: &Path) -> Result<bool, String> {
    match fs::symlink_metadata(path) {
        Ok(meta) => Ok(meta.file_type().is_symlink()),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(false),
        Err(error) => Err(text(
            &format!("无法读取 {}：{error}", path.display()),
            &format!("Failed to read {}: {error}", path.display()),
        )
        .to_owned()),
    }
}

/// Whether the decision model can answer a call: a source still offered, a model, the address a
/// source needs and its key when it takes one; with no file, the default source and its key.
/// None while either file is a symlink (including a dangling one) or cannot be read, or in a
/// preview build, so nothing is installed or removed on a guess.
pub(crate) fn ready(root: &Path) -> Option<bool> {
    if crate::PREVIEW {
        return None;
    }
    if is_symlink_entry(&root.join(FILE)).ok()? {
        return None;
    }
    let document = read_file(root).ok()?;
    if document.is_none() && legacy_names_one(root) {
        return Some(false);
    }
    let field = |name: &str| {
        document
            .as_ref()
            .and_then(|document| document[name].as_str())
            .map(str::trim)
            .filter(|value| !value.is_empty())
    };
    let provider = field("decision_provider").unwrap_or(models::DEFAULT_SOURCE);
    let has_key = keys::has_key_plain(root, provider).ok()?;
    let Some(source) = source(provider) else {
        // A removed source reads with its name only; every call refuses it.
        return Some(false);
    };
    if field("decision_model").or(source.default_model()).is_none()
        || (matches!(source.address, Address::Required) && field("decision_base_url").is_none())
    {
        return Some(false);
    }
    Some(matches!(source.key, Key::Optional) || has_key)
}

pub fn save(root: &Path, document: &Value) -> Result<(), String> {
    validate(document)?;
    write_atomic(root, FILE, document)
}

/// Whether decision-seats.json still names a decision model, or cannot be read to tell. With no
/// decision-model.json the service then refuses its default source (ADR-0155 §6), so the page
/// offers to save even the default.
pub(crate) fn legacy_names_one(root: &Path) -> bool {
    match fs::read(root.join(LEGACY_FILE)) {
        Ok(bytes) => serde_json::from_slice::<Value>(&bytes).map_or(true, |old| {
            FIELDS
                .iter()
                .any(|field| old.get(field).is_some_and(|value| !value.is_null()))
        }),
        Err(error) => error.kind() != ErrorKind::NotFound,
    }
}

/// The decision model decision-seats.json names, as decision-model.json would hold it; None when
/// that file is missing, unreadable, names none, or names one this version would refuse (a
/// removed source among them).
pub(crate) fn legacy(root: &Path) -> Option<Value> {
    let content = fs::read(root.join(LEGACY_FILE)).ok()?;
    let old: Value = serde_json::from_slice(&content).ok()?;
    let old = old.as_object()?;
    let mut document = json!({"version": 1});
    let mut named = false;
    for field in FIELDS {
        if let Some(value) = old.get(field).filter(|value| !value.is_null()) {
            document[field] = value.clone();
            named = true;
        }
    }
    (named && validate(&document).is_ok()).then_some(document)
}

#[cfg(test)]
mod tests;
