//! The optional built-ins in `settings.json#extensions` (ADR-0181). A key saved before stays as
//! saved; a missing one follows whether the feature was in use, as the service's `extensions.py`
//! derives it. Only this side saves the answer, and never one it could not work out.

use serde_json::{Map, Value, json};
use std::fs;
use std::io::ErrorKind;
use std::path::Path;

use crate::bots::store::{plain_dir, plain_file};

pub(crate) const KEYS: [&str; 4] = ["score", "specialists", "memory_dream", "voice"];

pub(super) struct Resolved {
    /// Every known key as a boolean, an undecided one as off, beside keys this build ignores.
    pub values: Map<String, Value>,
    /// Missing keys whose files are there but cannot be read: they stay missing on save.
    pub pending: Vec<&'static str>,
}

impl Resolved {
    pub(super) fn state(&self, key: &str) -> Option<bool> {
        (!self.pending.contains(&key)).then(|| self.values[key] == true)
    }

    /// What a save writes: undecided keys are left for a later read to settle.
    pub(super) fn into_saved(mut self) -> Map<String, Value> {
        for key in self.pending {
            self.values.remove(key);
        }
        self.values
    }
}

/// The section as saved, with nothing derived from files.
pub(super) fn normalized(section: Option<&Value>) -> Value {
    let mut values = section
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();
    for key in KEYS {
        let on = values.get(key) == Some(&Value::Bool(true));
        values.insert(key.into(), json!(on));
    }
    Value::Object(values)
}

pub(super) fn resolve(root: &Path, document: &Value) -> Resolved {
    let section = document.get("extensions");
    let Value::Object(mut values) = normalized(section) else {
        unreachable!("a normalized section is an object");
    };
    let mut pending = Vec::new();
    if section.is_none_or(Value::is_object) {
        for key in KEYS {
            if section.is_some_and(|saved| saved.get(key).is_some()) {
                continue;
            }
            let used = was_used(root, document, key);
            if used.is_none() {
                pending.push(key);
            }
            values.insert(key.into(), json!(used == Some(true)));
        }
    }
    Resolved { values, pending }
}

pub(super) fn check_patch(document: &Value) -> Result<(), String> {
    let Some(patch) = document.get("extensions") else {
        return Ok(());
    };
    let values = patch.as_object().ok_or_else(|| {
        crate::preferences::general::text("extensions 必须为对象", "extensions must be an object")
    })?;
    match KEYS
        .iter()
        .find(|key| values.get(**key).is_some_and(|value| !value.is_boolean()))
    {
        Some(key) => Err(crate::preferences::general::text(
            &format!("extensions.{key} 必须为布尔值"),
            &format!("extensions.{key} must be a boolean"),
        )
        .to_owned()),
        None => Ok(()),
    }
}

/// None when the files that would tell are there but cannot be read.
fn was_used(root: &Path, settings: &Value, key: &str) -> Option<bool> {
    match key {
        "score" => match crate::scores::has_history(root) {
            Some(true) => crate::decision_model::ready(root),
            found => found,
        },
        "specialists" => used_specialists(root),
        "memory_dream" => used_memory(root, &settings["memory"]),
        "voice" => used_voice(root),
        _ => Some(false),
    }
}

fn present(path: &Path) -> bool {
    !matches!(fs::symlink_metadata(path), Err(error) if error.kind() == ErrorKind::NotFound)
}

/// A JSON file that is no link: `Null` when missing, None when it cannot be read.
fn plain_json(path: &Path) -> Option<Value> {
    if !present(path) {
        return Some(Value::Null);
    }
    let bytes = plain_file(path).then(|| fs::read(path).ok()).flatten()?;
    serde_json::from_slice(&bytes).ok().filter(Value::is_object)
}

fn used_specialists(root: &Path) -> Option<bool> {
    let bots = root.join("bots.json");
    let found = if present(&bots) {
        let file = plain_file(&bots)
            .then(|| crate::bots::store::read_bots(root).ok())
            .flatten()?;
        file.bots
            .iter()
            .any(|bot| bot.id != crate::bots::STEWARD_BOT_ID)
    } else {
        false
    };
    // While the specialist root moves, an empty list may not be the last word.
    (found || !present(&root.join(crate::bots::roots::MIGRATION_FILE))).then_some(found)
}

fn text(value: &Value) -> bool {
    value.as_str().is_some_and(|text| !text.trim().is_empty())
}

fn used_memory(root: &Path, memory: &Value) -> Option<bool> {
    let apps = memory["apps"].as_object();
    if memory["root"].as_str().is_some_and(super::valid_dir_syntax)
        || apps.is_some_and(|apps| apps.values().any(|on| *on == true))
    {
        return Some(true);
    }
    let schedule = plain_json(&root.join("dream-schedule.json"));
    let scheduled = schedule.as_ref().is_some_and(|doc| {
        doc["enabled"] == true
            || text(&doc["seat"])
            || (text(&doc["provider"]) && text(&doc["model"]))
    });
    let (log, dream) = (has_memory_log(root), has_general_dream(root));
    if scheduled || log == Some(true) || dream == Some(true) {
        return Some(true);
    }
    schedule.and(log).and(dream).map(|_| false)
}

/// A folder that is no link: `Some(false)` when missing, None when it is anything else.
fn folder(path: &Path) -> Option<bool> {
    if !present(path) {
        return Some(false);
    }
    plain_dir(path).then_some(true)
}

fn has_memory_log(root: &Path) -> Option<bool> {
    let dir = root.join("memory-history");
    let log = dir.join("general.jsonl");
    if !folder(&dir)? || !present(&log) {
        return Some(false);
    }
    if !plain_file(&log) {
        return None;
    }
    fs::metadata(&log).ok().map(|meta| meta.len() > 0)
}

fn has_general_dream(root: &Path) -> Option<bool> {
    let dir = root.join("dreams");
    if !folder(&dir)? {
        return Some(false);
    }
    let mut unread = false;
    for entry in fs::read_dir(&dir).ok()? {
        let Ok(entry) = entry else {
            unread = true;
            continue;
        };
        let name = entry.file_name();
        let name = name.to_string_lossy();
        if name.starts_with("general-") && name.ends_with(".json") {
            if plain_file(&entry.path()) {
                return Some(true);
            }
            unread = true;
        }
    }
    (!unread).then_some(false)
}

fn used_voice(root: &Path) -> Option<bool> {
    let settings = plain_json(&root.join("voice.json"));
    if let Some(doc) = settings.as_ref() {
        if doc["enabled"] == true {
            return Some(true);
        }
        if doc["enabled"] == false {
            return Some(false);
        }
    }
    let keys = plain_json(&root.join("voice-keys.json"));
    let signed_in = keys.as_ref().is_some_and(|doc| {
        // `chatgpt_host` names this device's sign-in, it is no credential.
        text(&doc["chatgpt"]["refresh"])
            || doc.as_object().is_some_and(|keys| {
                keys.iter()
                    .any(|(name, value)| name != "chatgpt_host" && text(value))
            })
    });
    if signed_in {
        return Some(true);
    }
    settings.and(keys).map(|_| false)
}
