//! The user's `members.json`: which model + CLI pairs each mode may dispatch, and their
//! defaults. The tray is its only writer; Python servers read it on every call. Checks here are
//! structural and referential only; Python Adapters validate option semantics.

use crate::data_files::write_atomic;
use crate::preferences::general::text;
use crate::providers::PROVIDERS;
use std::fs;
use std::io::{ErrorKind, Write};
use std::path::{Path, PathBuf};
use std::sync::{Condvar, Mutex};
use std::time::Duration;

use serde_json::{Map, Value, json};

const MODES: [&str; 2] = ["task", "discussion"];
const FILE: &str = "members.json";
const DISABLED_FILE: &str = "members-disabled.json";
const REVIEW_FILE: &str = "review.json";
const PERMISSIONS_FILE: &str = "permissions.json";
const ORCHESTRATION_FILE: &str = "orchestration.json";
/// Where the file keeps a meeting with a pinned model: a service from before ADR-0166, still
/// running for an open session, ignores this key but refuses the whole file over a `pinned` seat.
const PINNED_MEETING: &str = "meeting_pinned";
/// Per-CLI permission tiers; the server maps each to that CLI's own options. Pi has none.
const TIERS: [&str; 2] = ["auto", "full"];

pub fn empty() -> Value {
    json!({"version": 1, "clis": {}, "modes": {}})
}

fn object<'a>(value: &'a Value, what: &str) -> Result<&'a Map<String, Value>, String> {
    value.as_object().ok_or_else(|| {
        text(
            &format!("{what} 必须为对象"),
            &format!("{what} must be an object"),
        )
        .to_owned()
    })
}

fn only(fields: &Map<String, Value>, allowed: &[&str], what: &str) -> Result<(), String> {
    match fields.keys().find(|key| !allowed.contains(&key.as_str())) {
        Some(key) => Err(text(
            &format!("{what} 含未知字段 {key}"),
            &format!("{what} contains unknown field {key}"),
        )
        .to_owned()),
        None => Ok(()),
    }
}

/// `efforts`, `effort`, `options` and `notes`, shared by a model and by a mode override.
fn settings(value: &Value, what: &str) -> Result<(), String> {
    let fields = object(value, what)?;
    only(fields, &["efforts", "effort", "options", "notes"], what)?;
    if let Some(efforts) = fields.get("efforts") {
        let list = efforts.as_array().ok_or_else(|| {
            text(
                &format!("{what} 的 efforts 必须为数组"),
                &format!("{what}.efforts must be an array"),
            )
            .to_owned()
        })?;
        if !list.iter().all(Value::is_string) {
            return Err(text(
                &format!("{what} 的 efforts 只能含字符串"),
                &format!("{what}.efforts must contain only strings"),
            )
            .to_owned());
        }
    }
    if fields
        .get("effort")
        .is_some_and(|effort| !effort.is_string())
    {
        return Err(text(
            &format!("{what} 的 effort 必须为字符串"),
            &format!("{what}.effort must be a string"),
        )
        .to_owned());
    }
    if let Some(options) = fields.get("options") {
        let options = object(
            options,
            text(&format!("{what} 的 options"), &format!("{what}.options")),
        )?;
        if options.contains_key("model") || options.contains_key("effort") {
            return Err(text(
                &format!("{what} 的 options 不能含 model 或 effort"),
                &format!("{what}.options must not contain model or effort"),
            )
            .to_owned());
        }
        if options
            .values()
            .any(|value| !(value.is_string() || value.is_number() || value.is_boolean()))
        {
            return Err(text(
                &format!("{what} 的参数值只支持字符串、数字或布尔值"),
                &format!("{what} option values must be strings, numbers, or booleans"),
            )
            .to_owned());
        }
    }
    if fields.get("notes").is_some_and(|notes| !notes.is_string()) {
        return Err(text(
            &format!("{what} 的 notes 必须为字符串"),
            &format!("{what}.notes must be a string"),
        )
        .to_owned());
    }
    Ok(())
}

/// The default effort must be one of the allowed efforts, after a mode override replaced fields.
fn effort_allowed(shared: &Value, modal: Option<&Value>, what: &str) -> Result<(), String> {
    let pick = |key: &str| {
        modal
            .and_then(|modal| modal.get(key))
            .or_else(|| shared.get(key))
    };
    let efforts = pick("efforts").and_then(Value::as_array);
    if let (Some(effort), Some(efforts)) = (pick("effort"), efforts)
        && !efforts.is_empty()
        && !efforts.contains(effort)
    {
        return Err(text(
            &format!("{what} 的默认 effort 不在允许的 efforts 中"),
            &format!("{what} default effort is not in the allowed efforts list"),
        )
        .to_owned());
    }
    Ok(())
}

pub fn validate(document: &Value) -> Result<(), String> {
    let top = object(document, "members.json")?;
    only(
        top,
        &["version", "clis", "modes", "defaults"],
        "members.json",
    )?;
    if document["version"].as_u64() != Some(1) {
        return Err(text(
            "members.json 的 version 必须为 1",
            "members.json version must be 1",
        )
        .into());
    }
    let (Some(clis), Some(modes)) = (top.get("clis"), top.get("modes")) else {
        return Err(text(
            "members.json 必须含 version、clis 与 modes",
            "members.json must contain version, clis, and modes",
        )
        .into());
    };
    let empty = Map::new();
    let clis = object(clis, "clis")?;
    validate_clis(clis)?;
    let modes = object(modes, "modes")?;
    for (mode, members) in modes {
        if !MODES.contains(&mode.as_str()) {
            return Err(format!("{}{mode}", text("未知模式：", "Unknown mode: ")));
        }
        for (provider, member) in object(members, &format!("modes.{mode}"))? {
            let what = format!("modes.{mode}.{provider}");
            if !PROVIDERS.contains(&provider.as_str()) {
                return Err(format!(
                    "{}{provider}",
                    text("不支持的 CLI：", "Unsupported CLI: ")
                ));
            }
            let fields = object(member, &what)?;
            only(fields, &["models", "default", "overrides"], &what)?;
            let known = clis
                .get(provider)
                .and_then(|cli| cli.get("models"))
                .and_then(Value::as_object)
                .unwrap_or(&empty);
            let mut listed = Vec::new();
            {
                let models = fields
                    .get("models")
                    .ok_or_else(|| {
                        text(
                            &format!("{what} 缺少 models（空列表表示不限模型）"),
                            &format!(
                                "{what} is missing models (use an empty list for unrestricted)"
                            ),
                        )
                        .to_owned()
                    })?
                    .as_array()
                    .ok_or_else(|| {
                        text(
                            &format!("{what}.models 必须为数组"),
                            &format!("{what}.models must be an array"),
                        )
                        .to_owned()
                    })?;
                for model in models {
                    let model = model.as_str().ok_or_else(|| {
                        text(
                            &format!("{what}.models 只能含字符串"),
                            &format!("{what}.models must contain only strings"),
                        )
                        .to_owned()
                    })?;
                    if !known.contains_key(model) {
                        return Err(text(
                            &format!("{what} 引用了未配置的模型 {model}"),
                            &format!("{what} references unconfigured model {model}"),
                        )
                        .to_owned());
                    }
                    listed.push(model);
                }
            }
            if let Some(default) = fields.get("default") {
                let default = default.as_str().ok_or_else(|| {
                    text(
                        &format!("{what}.default 必须为字符串"),
                        &format!("{what}.default must be a string"),
                    )
                    .to_owned()
                })?;
                // A CLI's own list replaces the scene's. A default outside it stays readable: the
                // App reports it and the server refuses to run it.
                let pooled = clis
                    .get(provider)
                    .is_some_and(|cli| cli.get("allowed_models").is_some());
                if !known.contains_key(default)
                    || !(pooled || listed.is_empty() || listed.contains(&default))
                {
                    return Err(text(
                        &format!("{what} 的默认模型 {default} 不在允许的模型中"),
                        &format!("{what} default model {default} is not in the allowed models"),
                    )
                    .to_owned());
                }
            }
            if let Some(overrides) = fields.get("overrides") {
                for (model, modal) in object(overrides, &format!("{what}.overrides"))? {
                    // Like the server, an override only needs a configured model.
                    if !known.contains_key(model) {
                        return Err(text(
                            &format!("{what} 覆盖了未配置的模型 {model}"),
                            &format!("{what} overrides unconfigured model {model}"),
                        )
                        .to_owned());
                    }
                    let what = format!("{what} / {model}");
                    settings(modal, &what)?;
                    effort_allowed(&known[model], Some(modal), &what)?;
                }
            }
        }
    }
    // Default models kept for unrestricted modes after the user turned the allow-list off.
    if let Some(defaults) = top.get("defaults") {
        for (mode, members) in object(defaults, "defaults")? {
            if !MODES.contains(&mode.as_str()) {
                return Err(format!("{}{mode}", text("未知模式：", "Unknown mode: ")));
            }
            if modes.contains_key(mode) {
                return Err(text(
                    &format!("defaults.{mode} 只用于未自选的场景"),
                    &format!("defaults.{mode} is only allowed for modes without custom selection"),
                )
                .to_owned());
            }
            for (provider, model) in object(members, &format!("defaults.{mode}"))? {
                let what = format!("defaults.{mode}.{provider}");
                let model = model.as_str().ok_or_else(|| {
                    text(
                        &format!("{what} 必须为字符串"),
                        &format!("{what} must be a string"),
                    )
                    .to_owned()
                })?;
                let known = clis
                    .get(provider)
                    .and_then(|cli| cli.get("models"))
                    .and_then(Value::as_object)
                    .unwrap_or(&empty);
                if !known.contains_key(model) {
                    return Err(text(
                        &format!("{what} 引用了未配置的模型 {model}"),
                        &format!("{what} references unconfigured model {model}"),
                    )
                    .to_owned());
                }
            }
        }
    }
    Ok(())
}

pub fn read(root: &Path) -> Result<Option<Value>, String> {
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
    crate::retired_providers::members(&mut document);
    validate(&document).map_err(|error| {
        text(
            &format!("{FILE} 格式错误：{error}"),
            &format!("{FILE} has an invalid format: {error}"),
        )
        .to_owned()
    })?;
    Ok(Some(document))
}

// The tray keeps only scene selections here. Shared model settings stay in members.json.
fn restore_scenes(document: &mut Value, provider: &str, scenes: &Map<String, Value>) {
    let pooled = document["clis"][provider].get("allowed_models").is_some();
    for (mode, scene) in scenes {
        let mut scene = scene.clone();
        let default = scene.get("default").cloned();
        if !pooled
            && let Some(default) = &default
            && let Some(models) = scene.get_mut("models").and_then(Value::as_array_mut)
            && !models.is_empty()
            && !models.contains(default)
        {
            models.push(default.clone());
        }
        let listed = scene["models"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str);
        let overrides = scene["overrides"]
            .as_object()
            .into_iter()
            .flat_map(Map::keys)
            .map(String::as_str);
        for model in listed.chain(scene["default"].as_str()).chain(overrides) {
            if document["clis"][provider]["models"].get(model).is_none() {
                document["clis"][provider]["models"][model] = json!({});
            }
        }
        document["modes"][mode][provider] = scene;
    }
}

fn validate_disabled(document: &Value) -> Result<(), String> {
    only(
        object(document, DISABLED_FILE)?,
        &["version", "providers"],
        DISABLED_FILE,
    )?;
    if document["version"].as_u64() != Some(1) {
        return Err(text(
            &format!("{DISABLED_FILE} 的 version 必须为 1"),
            &format!("{DISABLED_FILE} version must be 1"),
        )
        .to_owned());
    }
    // Validate the same ModeCLI contract without depending on today's shared model catalog.
    let mut scratch = empty();
    for (provider, scenes) in object(&document["providers"], "providers")? {
        let scenes = object(scenes, provider)?;
        only(scenes, &MODES, provider)?;
        if scenes.is_empty() {
            return Err(text(
                &format!("{provider} 至少需要一个场景"),
                &format!("{provider} requires at least one mode"),
            )
            .to_owned());
        }
        restore_scenes(&mut scratch, provider, scenes);
    }
    validate(&scratch)
}

enum DisabledRead {
    Missing,
    Valid(Map<String, Value>),
    Corrupt { raw: Vec<u8>, reason: String },
    IoError(String),
}

fn read_disabled_status(root: &Path) -> DisabledRead {
    let content = match fs::read(root.join(DISABLED_FILE)) {
        Ok(content) => content,
        Err(error) if error.kind() == ErrorKind::NotFound => return DisabledRead::Missing,
        Err(error) => {
            return DisabledRead::IoError(
                text(
                    &format!("无法读取 {DISABLED_FILE}：{error}"),
                    &format!("Failed to read {DISABLED_FILE}: {error}"),
                )
                .to_owned(),
            );
        }
    };
    let parse = || -> Result<Map<String, Value>, String> {
        let mut document: Value =
            serde_json::from_slice(&content).map_err(|error| error.to_string())?;
        crate::retired_providers::disabled_members(&mut document);
        validate_disabled(&document)?;
        Ok(std::mem::take(
            document["providers"].as_object_mut().unwrap(),
        ))
    };
    match parse() {
        Ok(providers) => DisabledRead::Valid(providers),
        Err(reason) => DisabledRead::Corrupt {
            raw: content,
            reason,
        },
    }
}

fn read_disabled(root: &Path) -> Map<String, Value> {
    match read_disabled_status(root) {
        DisabledRead::Missing => Map::new(),
        DisabledRead::Valid(providers) => providers,
        DisabledRead::Corrupt { reason, .. } => {
            eprintln!("{DISABLED_FILE} is corrupted: {reason}");
            Map::new()
        }
        DisabledRead::IoError(error) => {
            eprintln!("{error}");
            Map::new()
        }
    }
}

/// Serializes all read-modify-write operations on `members.json` and `members-disabled.json`
/// (`save`, `toggle_provider`, `confirm_host`, `migrate`) plus consistent snapshots in `state()`.
/// Lock ordering invariant: `Reader.hosts` ALWAYS precedes `MEMBERS_LOCK`; never acquire
/// `Reader.hosts` or run CLI detection (`crate::detect::detected`) while holding `MEMBERS_LOCK`.
static MEMBERS_LOCK: Mutex<()> = Mutex::new(());

fn backup_corrupt_disabled(root: &Path, raw: &[u8]) -> Result<PathBuf, String> {
    crate::data_files::create_private_dir(root).map_err(|error| {
        text(
            &format!("无法备份损坏的 {DISABLED_FILE}：{error}"),
            &format!("Failed to back up corrupted {DISABLED_FILE}: {error}"),
        )
        .to_owned()
    })?;
    for index in 0u32..1000 {
        let name = if index == 0 {
            "members-disabled.corrupt.json".to_owned()
        } else {
            format!("members-disabled.corrupt.{index}.json")
        };
        let path = root.join(name);
        let mut options = fs::OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        match options.open(&path) {
            Ok(mut file) => {
                if let Err(error) = file.write_all(raw).and_then(|()| file.sync_all()) {
                    let _ = fs::remove_file(&path);
                    return Err(text(
                        &format!("无法备份损坏的 {DISABLED_FILE}：{error}"),
                        &format!("Failed to back up corrupted {DISABLED_FILE}: {error}"),
                    )
                    .to_owned());
                }
                return Ok(path);
            }
            Err(error) if error.kind() == ErrorKind::AlreadyExists => continue,
            Err(error) => {
                return Err(text(
                    &format!("无法备份损坏的 {DISABLED_FILE}：{error}"),
                    &format!("Failed to back up corrupted {DISABLED_FILE}: {error}"),
                )
                .to_owned());
            }
        }
    }
    Err(text(
        &format!("无法备份损坏的 {DISABLED_FILE}：备份文件过多"),
        &format!("Failed to back up corrupted {DISABLED_FILE}: too many backup files"),
    )
    .to_owned())
}

fn save_disabled(root: &Path, providers: &Map<String, Value>) -> Result<(), String> {
    if crate::PREVIEW {
        return Ok(());
    }
    if providers.is_empty() {
        return match fs::remove_file(root.join(DISABLED_FILE)) {
            Ok(()) => Ok(()),
            Err(error) if error.kind() == ErrorKind::NotFound => Ok(()),
            Err(error) => Err(text(
                &format!("无法删除 {DISABLED_FILE}：{error}"),
                &format!("Failed to remove {DISABLED_FILE}: {error}"),
            )
            .to_owned()),
        };
    }
    let document = json!({"version": 1, "providers": providers});
    validate_disabled(&document)?;
    write_atomic(root, DISABLED_FILE, &document)
}

fn enabled(document: &Value, provider: &str) -> bool {
    MODES
        .iter()
        .any(|mode| document["modes"][mode].get(provider).is_some())
}

fn filtered_disabled(root: &Path, document: &Value) -> Map<String, Value> {
    let mut disabled = read_disabled(root);
    disabled.retain(|provider, _| !enabled(document, provider));
    disabled
}

fn save_locked_with<WM, WD>(
    root: &Path,
    document: &Value,
    mut write_members: WM,
    mut write_disabled: WD,
) -> Result<(), String>
where
    WM: FnMut(&Path, &Value) -> Result<(), String>,
    WD: FnMut(&Path, &Map<String, Value>) -> Result<(), String>,
{
    validate(document)?;
    if crate::PREVIEW {
        return write_members(root, document);
    }
    let previous = read(root)?;
    let mut newly_disabled = Map::new();
    if let Some(previous) = &previous {
        for provider in PROVIDERS {
            if !enabled(document, provider) && enabled(previous, provider) {
                let mut scenes = Map::new();
                for mode in MODES {
                    if let Some(scene) = previous["modes"][mode].get(provider) {
                        scenes.insert(mode.into(), scene.clone());
                    }
                }
                newly_disabled.insert(provider.into(), Value::Object(scenes));
            }
        }
    }

    let (existing, corrupt) = match read_disabled_status(root) {
        DisabledRead::Missing => (Map::new(), None),
        DisabledRead::Valid(providers) => (providers, None),
        DisabledRead::Corrupt { raw, reason } => (Map::new(), Some((raw, reason))),
        DisabledRead::IoError(error) => return Err(error),
    };

    let re_enabled: Vec<&str> = PROVIDERS
        .iter()
        .copied()
        .filter(|provider| enabled(document, provider) && existing.contains_key(*provider))
        .collect();

    // Phase 1: persist newly disabled settings before mutating members.json so no model config
    // can be lost on a crash or write failure. If the stash file is corrupt, back it up first.
    let mut after_phase1 = existing.clone();
    let phase1_written = if !newly_disabled.is_empty() {
        if let Some((raw, reason)) = &corrupt {
            eprintln!("{DISABLED_FILE} is corrupted; backing up before writing: {reason}");
            backup_corrupt_disabled(root, raw)?;
        }
        for (provider, scenes) in newly_disabled {
            after_phase1.insert(provider, scenes);
        }
        write_disabled(root, &after_phase1)?;
        true
    } else {
        false
    };

    // Phase 2: commit members.json. On failure, best-effort restore the stash so disk matches
    // the untouched members.json (and state() also filters enabled providers if a crash beats
    // this rollback).
    if let Err(error) = write_members(root, document) {
        if phase1_written {
            let _ = write_disabled(root, &existing);
        }
        return Err(error);
    }

    // Phase 3: prune providers that are now re-enabled in members.json. Because members.json is
    // already committed, a prune failure logs and succeeds so the UI stays consistent with disk;
    // state() ignores stashed entries for enabled providers and the next save retries pruning.
    if !re_enabled.is_empty() {
        let mut after_phase3 = after_phase1;
        for provider in re_enabled {
            after_phase3.remove(provider);
        }
        if let Err(error) = write_disabled(root, &after_phase3) {
            eprintln!("Failed to clean up re-enabled entries in {DISABLED_FILE}: {error}");
        }
    }
    Ok(())
}

#[cfg(test)]
fn save_with<WM, WD>(
    root: &Path,
    document: &Value,
    write_members: WM,
    write_disabled: WD,
) -> Result<(), String>
where
    WM: FnMut(&Path, &Value) -> Result<(), String>,
    WD: FnMut(&Path, &Map<String, Value>) -> Result<(), String>,
{
    let _guard = MEMBERS_LOCK.lock().unwrap_or_else(|p| p.into_inner());
    save_locked_with(root, document, write_members, write_disabled)
}

#[derive(Debug)]
enum SaveError {
    Validation(String),
    Io(String),
}

#[derive(Debug)]
struct MergedSave {
    document: Value,
    disabled_members: Map<String, Value>,
    dropped_providers: Vec<String>,
}

fn normalize_scene_entry(entry: Option<&Value>) -> Option<Value> {
    let entry = entry?;
    let mut obj = entry.as_object()?.clone();
    if !obj.contains_key("overrides") {
        obj.insert("overrides".into(), json!({}));
    }
    Some(Value::Object(obj))
}

fn base_scene_entry(
    base: &Value,
    mode: &str,
    provider: &str,
    doc_entry: Option<&Value>,
) -> Option<Value> {
    if let Some(selection) = base["modes"].get(mode).and_then(Value::as_object) {
        return normalize_scene_entry(selection.get(provider));
    }
    // Older open-scene base (modes[mode] omitted): defaults[mode][provider] was the explicit
    // baseline; otherwise an absent doc_entry means the old UI never tracked that provider
    // (preserve disk), while a present doc_entry compares against plain confirmScenes normalization.
    if let Some(model) = base["defaults"][mode].get(provider).and_then(Value::as_str) {
        return Some(json!({"models": [], "default": model, "overrides": {}}));
    }
    doc_entry.map(|_| json!({"models": [], "overrides": {}}))
}

/// Three-way merge of `members.json` under `MEMBERS_LOCK`:
/// - `modes` merges by `(mode, provider)`;
/// - `clis` merges by `provider`, then by top-level field (`allowed_models`, `executable_source`)
///   and per-model entry in `models`;
/// - unchanged items (`document == base`) keep `current`; changed items take `document`.
/// - Single rule for closed-elsewhere scenes: if `(mode, provider)` existed in `base` and is
///   absent in `current` (while `current.modes` has `mode`), edits to it are dropped instead of
///   re-opening it, other edits in the same save proceed, and the provider is returned in
///   `dropped_providers`.
fn merge_members(
    base: &Value,
    document: &Value,
    current: Option<&Value>,
) -> Result<(Value, Vec<String>), SaveError> {
    let Some(current) = current else {
        let mut out = document.clone();
        if let Some(obj) = out.as_object_mut() {
            obj.remove("defaults");
        }
        validate(&out).map_err(SaveError::Validation)?;
        return Ok((out, Vec::new()));
    };

    let mut merged = current.clone();
    if let Some(obj) = merged.as_object_mut() {
        obj.remove("defaults");
    }

    // Merge `clis` per provider -> per field & per model entry.
    let empty_map = Map::new();
    let base_clis = base["clis"].as_object().unwrap_or(&empty_map);
    let doc_clis = document["clis"].as_object().unwrap_or(&empty_map);
    let cur_clis = current["clis"].as_object().unwrap_or(&empty_map);
    let mut merged_clis = cur_clis.clone();
    for provider in PROVIDERS {
        let b_cli = base_clis.get(provider);
        let d_cli = doc_clis.get(provider);
        if d_cli == b_cli {
            continue;
        }
        let b_obj = b_cli.and_then(Value::as_object).unwrap_or(&empty_map);
        let d_obj = d_cli.and_then(Value::as_object).unwrap_or(&empty_map);
        let c_obj = cur_clis
            .get(provider)
            .and_then(Value::as_object)
            .unwrap_or(&empty_map);
        let mut next_cli = c_obj.clone();
        for field in ["allowed_models", "executable_source"] {
            if d_obj.get(field) != b_obj.get(field) {
                match d_obj.get(field) {
                    Some(v) => {
                        next_cli.insert(field.into(), v.clone());
                    }
                    None => {
                        next_cli.remove(field);
                    }
                }
            }
        }
        let b_models = b_obj
            .get("models")
            .and_then(Value::as_object)
            .unwrap_or(&empty_map);
        let d_models = d_obj
            .get("models")
            .and_then(Value::as_object)
            .unwrap_or(&empty_map);
        let c_models = c_obj
            .get("models")
            .and_then(Value::as_object)
            .unwrap_or(&empty_map);
        let mut next_models = c_models.clone();
        let mut model_keys: Vec<&String> = b_models
            .keys()
            .chain(d_models.keys())
            .chain(c_models.keys())
            .collect();
        model_keys.sort();
        model_keys.dedup();
        for model in model_keys {
            if d_models.get(model) != b_models.get(model) {
                match d_models.get(model) {
                    Some(v) => {
                        next_models.insert(model.clone(), v.clone());
                    }
                    None => {
                        next_models.remove(model);
                    }
                }
            }
        }
        if d_cli.is_none()
            && next_models.is_empty()
            && !next_cli.contains_key("allowed_models")
            && !next_cli.contains_key("executable_source")
        {
            merged_clis.remove(provider);
        } else {
            next_cli.insert("models".into(), Value::Object(next_models));
            merged_clis.insert(provider.into(), Value::Object(next_cli));
        }
    }
    merged["clis"] = Value::Object(merged_clis);

    // Merge `modes` by (mode, provider).
    let mut dropped_providers: Vec<String> = Vec::new();
    let mut merged_modes = merged["modes"].as_object().cloned().unwrap_or_default();
    for mode in MODES {
        if !current["modes"]
            .as_object()
            .is_some_and(|m| m.contains_key(mode))
        {
            if let Some(doc_mode) = document["modes"].get(mode) {
                merged_modes.insert(mode.into(), doc_mode.clone());
            }
            continue;
        }
        let mut next_mode = merged_modes
            .get(mode)
            .and_then(Value::as_object)
            .cloned()
            .unwrap_or_default();
        for provider in PROVIDERS {
            let doc_entry = document["modes"].get(mode).and_then(|m| m.get(provider));
            let b_entry = base_scene_entry(base, mode, provider, doc_entry);
            let d_entry = normalize_scene_entry(doc_entry);
            if d_entry == b_entry {
                continue;
            }
            let cur_has = current["modes"][mode].get(provider).is_some();
            if b_entry.is_some() && !cur_has {
                if doc_entry.is_some() && !dropped_providers.iter().any(|p| p == provider) {
                    dropped_providers.push((*provider).into());
                }
                continue;
            }
            match doc_entry {
                Some(v) => {
                    next_mode.insert(provider.into(), v.clone());
                }
                None => {
                    next_mode.remove(provider);
                }
            }
        }
        merged_modes.insert(mode.into(), Value::Object(next_mode));
    }
    merged["modes"] = Value::Object(merged_modes);

    validate(&merged).map_err(SaveError::Validation)?;
    Ok((merged, dropped_providers))
}

fn save_merged_with_disabled(
    root: &Path,
    base: &Value,
    document: &Value,
) -> Result<MergedSave, SaveError> {
    validate(base).map_err(SaveError::Validation)?;
    validate(document).map_err(SaveError::Validation)?;
    let _guard = MEMBERS_LOCK.lock().unwrap_or_else(|p| p.into_inner());
    let current = read(root).map_err(SaveError::Io)?;
    let (merged, dropped_providers) = merge_members(base, document, current.as_ref())?;
    save_locked_with(
        root,
        &merged,
        |root, doc| write_atomic(root, FILE, doc),
        save_disabled,
    )
    .map_err(SaveError::Io)?;
    let disabled_members = filtered_disabled(root, &merged);
    Ok(MergedSave {
        document: merged,
        disabled_members,
        dropped_providers,
    })
}

fn same_model_spelling(provider: &str, a: &str, b: &str) -> bool {
    if a == b {
        return true;
    }
    if provider == "codex" {
        return a.strip_prefix("codex/").unwrap_or(a) == b.strip_prefix("codex/").unwrap_or(b);
    }
    false
}

/// Holds `MEMBERS_LOCK` across a proposal confirmation so concurrent `/app/members` writes cannot
/// interleave between adding missing models and rolling back on failure (ADR-0175).
pub(crate) struct MembersTransaction {
    _guard: std::sync::MutexGuard<'static, ()>,
    root: PathBuf,
    pub document: Option<Value>,
    previous: Option<Option<Vec<u8>>>,
}

impl MembersTransaction {
    /// Restores `members.json` under the held `MEMBERS_LOCK`; never overwrites or removes a symlink.
    pub(crate) fn rollback(&self) {
        let Some(previous) = &self.previous else {
            return;
        };
        let path = self.root.join(FILE);
        match previous {
            Some(bytes) => {
                if let Ok(meta) = fs::symlink_metadata(&path)
                    && (!meta.is_file() || meta.file_type().is_symlink())
                {
                    return;
                }
                if let Ok(mut tmp) = tempfile::NamedTempFile::new_in(&self.root)
                    && tmp.write_all(bytes).is_ok()
                    && tmp.as_file().sync_all().is_ok()
                {
                    let _ = tmp.persist(&path);
                }
            }
            None => {
                if fs::symlink_metadata(&path)
                    .is_ok_and(|m| m.is_file() && !m.file_type().is_symlink())
                {
                    let _ = fs::remove_file(&path);
                }
            }
        }
    }
}

/// Atomically checks `allowed_models` and records any missing models for proposal `new_bots`
/// under `MEMBERS_LOCK` (ADR-0175). Keeps `MEMBERS_LOCK` held in the returned `MembersTransaction`
/// until the confirmation finishes or rolls back.
pub(crate) fn begin_seat_models(
    root: &Path,
    picks: &[(&str, &str)],
) -> Result<Option<MembersTransaction>, (u16, String)> {
    if picks.is_empty() || crate::PREVIEW {
        return Ok(None);
    }
    let guard = MEMBERS_LOCK.lock().unwrap_or_else(|p| p.into_inner());
    let path = root.join(FILE);
    let previous = match fs::symlink_metadata(&path) {
        Err(err) if err.kind() == ErrorKind::NotFound => None,
        Err(err) => {
            return Err((
                409,
                text(
                    &format!("无法读取 {FILE}：{err}"),
                    &format!("Failed to read {FILE}: {err}"),
                )
                .to_owned(),
            ));
        }
        Ok(meta) if !meta.is_file() || meta.file_type().is_symlink() => {
            return Err((
                409,
                text(
                    &format!("{FILE} 必须是普通文件"),
                    &format!("{FILE} must be a regular file"),
                )
                .to_owned(),
            ));
        }
        Ok(_) => Some(fs::read(&path).map_err(|err| {
            (
                409,
                text(
                    &format!("无法读取 {FILE}：{err}"),
                    &format!("Failed to read {FILE}: {err}"),
                )
                .to_owned(),
            )
        })?),
    };
    let mut doc = match read(root).map_err(|e| (409, e))? {
        Some(doc) => doc,
        None => {
            let mut doc = empty();
            doc["modes"] = json!({"task": {}, "discussion": {}});
            doc
        }
    };
    let mut dirty = false;
    for &(provider, model) in picks {
        if let Some(pool) = doc["clis"][provider]["allowed_models"].as_array()
            && !pool.iter().any(|item| {
                item.as_str()
                    .is_some_and(|m| same_model_spelling(provider, m, model))
            })
        {
            return Err((
                400,
                text(
                    &format!("{model} 不在 {provider} 的可用模型里"),
                    &format!("{model} is not in {provider}'s available models"),
                )
                .to_owned(),
            ));
        }
        let already = doc["clis"][provider]["models"]
            .as_object()
            .is_some_and(|models| {
                models
                    .keys()
                    .any(|known| same_model_spelling(provider, known, model))
            });
        if !already {
            if !doc["clis"].is_object() {
                doc["clis"] = json!({});
            }
            let clis = doc["clis"].as_object_mut().expect("clis object");
            let cli = clis
                .entry(provider.to_owned())
                .or_insert_with(|| json!({"models": {}}));
            if !cli["models"].is_object() {
                cli["models"] = json!({});
            }
            cli["models"]
                .as_object_mut()
                .expect("models object")
                .insert(model.to_owned(), json!({}));
            dirty = true;
        }
    }
    if !dirty {
        return Ok(None);
    }
    validate(&doc).map_err(|e| (400, e))?;
    write_atomic(root, FILE, &doc).map_err(|e| (409, e))?;
    Ok(Some(MembersTransaction {
        _guard: guard,
        root: root.to_path_buf(),
        document: Some(doc),
        previous: Some(previous),
    }))
}

#[cfg(test)]
pub fn save(root: &Path, document: &Value) -> Result<(), String> {
    let _guard = MEMBERS_LOCK.lock().unwrap_or_else(|p| p.into_inner());
    save_locked_with(
        root,
        document,
        |root, doc| write_atomic(root, FILE, doc),
        save_disabled,
    )
}

/// Atomically toggles one provider's "Can run tasks" switch on disk, stashing or restoring its
/// per-scene settings under `MEMBERS_LOCK`, and returns the updated document and disabled map.
pub fn toggle_provider(root: &Path, provider: &str, enable: bool) -> Result<Value, String> {
    if !PROVIDERS.contains(&provider) {
        return Err(format!(
            "{}{provider}",
            text("不支持的 CLI：", "Unsupported CLI: ")
        ));
    }
    if crate::PREVIEW {
        return Err(text("预览版不保存设置", "Preview builds do not save settings").into());
    }
    // Probe CLIs outside MEMBERS_LOCK if an older file still has open scenes.
    let needs_probe = match read(root)? {
        Some(document) => MODES
            .iter()
            .any(|mode| document["modes"].get(mode).is_none()),
        None => false,
    };
    let detected = if needs_probe {
        crate::detect::detected(false, codex_source)
    } else {
        Value::Null
    };

    let _guard = MEMBERS_LOCK.lock().unwrap_or_else(|p| p.into_inner());
    let mut document = match read(root)? {
        Some(document) => document,
        None => {
            let mut document = empty();
            document["modes"] = json!({"task": {}, "discussion": {}});
            document
        }
    };
    if MODES
        .iter()
        .any(|mode| document["modes"].get(mode).is_none())
    {
        confirm_scenes(&mut document, &detected);
    }
    let stashed = match read_disabled_status(root) {
        DisabledRead::Missing => Map::new(),
        DisabledRead::Valid(providers) => providers,
        DisabledRead::Corrupt { reason, .. } => {
            eprintln!("{DISABLED_FILE} is corrupted: {reason}");
            Map::new()
        }
        DisabledRead::IoError(error) => return Err(error),
    };
    if enable {
        if !enabled(&document, provider) {
            if let Some(scenes) = stashed.get(provider).and_then(Value::as_object) {
                restore_scenes(&mut document, provider, scenes);
            } else {
                for mode in MODES {
                    document["modes"][mode]
                        .as_object_mut()
                        .unwrap()
                        .entry(provider)
                        .or_insert_with(|| json!({"models": [], "overrides": {}}));
                }
            }
        }
    } else {
        for mode in MODES {
            if let Some(selection) = document["modes"][mode].as_object_mut() {
                selection.remove(provider);
            }
        }
    }
    save_locked_with(
        root,
        &document,
        |root, doc| write_atomic(root, FILE, doc),
        save_disabled,
    )?;
    let disabled_members = filtered_disabled(root, &document);
    Ok(json!({
        "saved": true,
        "document": document,
        "disabled_members": Value::Object(disabled_members),
    }))
}

/// review.json: `{"version": 1, "seats": {role: {provider, model, effort?}}}`. Kept out of
/// members.json so a server that predates review seats still reads its members.
/// Seats stay structural only: a seat whose model was removed later is reported by the server
/// and replaced when the review Skill dispatches. A seat may add `fallbacks`.
pub fn validate_review(document: &Value) -> Result<(), String> {
    let top = object(document, REVIEW_FILE)?;
    only(top, &["version", "seats"], REVIEW_FILE)?;
    if document["version"].as_u64() != Some(1) {
        return Err(text(
            &format!("{REVIEW_FILE} 的 version 必须为 1"),
            &format!("{REVIEW_FILE} version must be 1"),
        )
        .to_owned());
    }
    for (role, seat) in object(&document["seats"], "seats")? {
        if !crate::review_slots::is_legacy_role(role) {
            return Err(format!(
                "{}{role}",
                text("未知评审角色：", "Unknown review role: ")
            ));
        }
        validate_seat(seat, &format!("seats.{role}"))?;
    }
    Ok(())
}

/// One picked CLI and model, with an optional account, effort and up to three fallbacks
/// (ADR-0089, ADR-0108); shared by review and orchestration seats.
pub(crate) fn validate_seat(seat: &Value, what: &str) -> Result<(), String> {
    let fields = object(seat, what)?;
    only(
        fields,
        &[
            "provider",
            "account",
            "acp_profile",
            "model",
            "effort",
            "fast",
            "weight",
            "fallbacks",
        ],
        what,
    )?;
    validate_pick(fields, what, false)?;
    validate_fallbacks(fields, what, false)
}

/// The largest share of a random draw a candidate may take (ADR-0093).
pub(crate) const MAX_WEIGHT: u64 = 10;

/// The optional `weight` of a candidate: an integer 1–10, 1 when it is missing. Only a task seat
/// draws by weight, so an image seat or a review slot (`weighted` false) keeps it at 1.
pub(crate) fn validate_weight(
    fields: &Map<String, Value>,
    what: &str,
    weighted: bool,
) -> Result<(), String> {
    let Some(weight) = fields.get("weight") else {
        return Ok(());
    };
    let Some(weight) = weight
        .as_u64()
        .filter(|weight| (1..=MAX_WEIGHT).contains(weight))
    else {
        return Err(text(
            &format!("{what} 的权重必须为 1 到 {MAX_WEIGHT} 的整数"),
            &format!("{what} weight must be an integer from 1 to {MAX_WEIGHT}"),
        )
        .to_owned());
    };
    if weight != 1 && !weighted {
        return Err(text(
            &format!("{what} 不按权重抽取，不能设置权重"),
            &format!("{what} does not use weighted selection and cannot set a weight"),
        )
        .to_owned());
    }
    Ok(())
}

/// Drops every `weight` of 1 from a candidate list's objects, so a table nobody weighted saves
/// byte for byte as before.
pub(crate) fn drop_default_weight(fields: &mut Map<String, Value>) {
    if fields.get("weight").and_then(Value::as_u64) == Some(1) {
        fields.remove("weight");
    }
}

/// The provider, model and optional effort a seat or one of its fallbacks names.
fn validate_pick(fields: &Map<String, Value>, what: &str, weighted: bool) -> Result<(), String> {
    validate_weight(fields, what, weighted)?;
    if !fields
        .get("provider")
        .and_then(Value::as_str)
        .is_some_and(|provider| PROVIDERS.contains(&provider))
    {
        return Err(text(
            &format!("{what} 的 CLI 不受支持"),
            &format!("{what} uses an unsupported CLI"),
        )
        .to_owned());
    }
    if !fields
        .get("model")
        .and_then(Value::as_str)
        .is_some_and(|model| !model.trim().is_empty())
    {
        return Err(text(
            &format!("{what} 缺少模型"),
            &format!("{what} is missing a model"),
        )
        .to_owned());
    }
    if fields
        .get("effort")
        .is_some_and(|effort| !effort.is_string())
    {
        return Err(text(
            &format!("{what} 的 effort 必须为字符串"),
            &format!("{what}.effort must be a string"),
        )
        .to_owned());
    }
    validate_fast(fields, what)?;
    validate_acp_profile(fields, what)?;
    validate_account(fields, what)
}

/// The optional `acp_profile` of a pick: allowed only when `provider == "acp"` (ADR-0183).
pub(crate) fn validate_acp_profile(fields: &Map<String, Value>, what: &str) -> Result<(), String> {
    let Some(profile) = fields.get("acp_profile").filter(|value| !value.is_null()) else {
        return Ok(());
    };
    if fields.get("provider").and_then(Value::as_str) != Some("acp") {
        return Err(text(
            &format!("{what} 的 acp_profile 仅允许用于 acp"),
            &format!("{what}.acp_profile is only allowed for acp"),
        )
        .to_owned());
    }
    if !profile.as_str().is_some_and(crate::acp_profiles::valid_id) {
        return Err(text(
            &format!("{what} 的 acp_profile 无效"),
            &format!("{what}.acp_profile is invalid"),
        )
        .to_owned());
    }
    Ok(())
}

/// The optional `fast` of a pick: the CLI's fast mode, off when it is missing. Whether the model
/// has one is the service's check at dispatch, since a CLI's list changes (ADR-0171).
pub(crate) fn validate_fast(fields: &Map<String, Value>, what: &str) -> Result<(), String> {
    match fields.get("fast") {
        None | Some(Value::Bool(_)) => Ok(()),
        Some(_) => Err(text(
            &format!("{what} 的 fast 必须为布尔值"),
            &format!("{what}.fast must be a boolean"),
        )
        .to_owned()),
    }
}

/// The optional `account` of a pick: the id of a named account, which only Claude has. The file
/// stays valid when no such account is registered; the service then skips that pick.
pub(crate) fn validate_account(fields: &Map<String, Value>, what: &str) -> Result<(), String> {
    // `null` is no account, as the service reads it.
    let Some(account) = fields.get("account").filter(|value| !value.is_null()) else {
        return Ok(());
    };
    if !account.as_str().is_some_and(crate::accounts::valid_id) {
        return Err(text(
            &format!("{what} 的账号无效"),
            &format!("{what} has an invalid account"),
        )
        .to_owned());
    }
    if !fields
        .get("provider")
        .and_then(Value::as_str)
        .is_some_and(crate::accounts::takes_account)
    {
        return Err(text(
            &format!("{what} 的账号只能用于 Claude Code、Codex 或 Antigravity"),
            &format!("{what} account is only supported for Claude Code, Codex, or Antigravity"),
        )
        .to_owned());
    }
    Ok(())
}

const MAX_FALLBACKS: usize = 3;

/// The seat's `fallbacks`: at most three picks of the same shape in order, none the same CLI,
/// account and model as the seat or as an earlier one (effort does not tell them apart). The
/// seat's own provider and model must already have passed `validate_pick`.
pub(crate) fn validate_fallbacks(
    fields: &Map<String, Value>,
    what: &str,
    weighted: bool,
) -> Result<(), String> {
    let Some(list) = fields.get("fallbacks") else {
        return Ok(());
    };
    let list = list.as_array().ok_or_else(|| {
        text(
            &format!("{what} 的 fallbacks 必须为数组"),
            &format!("{what}.fallbacks must be an array"),
        )
        .to_owned()
    })?;
    if list.len() > MAX_FALLBACKS {
        return Err(text(
            &format!("{what} 的备选最多 {MAX_FALLBACKS} 个"),
            &format!("{what} allows at most {MAX_FALLBACKS} fallbacks"),
        )
        .to_owned());
    }
    let pair = |fields: &Map<String, Value>| {
        let text = |key: &str| {
            fields
                .get(key)
                .and_then(Value::as_str)
                .unwrap_or_default()
                .trim()
                .to_owned()
        };
        (
            text("provider"),
            text("account"),
            text("model"),
            text("acp_profile"),
        )
    };
    let mut taken = vec![pair(fields)];
    for (index, item) in list.iter().enumerate() {
        let what = format!("{what}.fallbacks[{index}]");
        let item = object(item, &what)?;
        only(
            item,
            &[
                "provider",
                "account",
                "acp_profile",
                "model",
                "effort",
                "fast",
                "weight",
            ],
            &what,
        )?;
        validate_pick(item, &what, weighted)?;
        let picked = pair(item);
        if taken.contains(&picked) {
            return Err(text(
                &format!("{what} 与主选或其他备选重复"),
                &format!("{what} duplicates the primary choice or another fallback"),
            )
            .to_owned());
        }
        taken.push(picked);
    }
    Ok(())
}

fn validate_options_object<'a>(
    value: &'a Value,
    allowed: &[&str],
    what: &str,
) -> Result<&'a Map<String, Value>, String> {
    let options = object(value, what)?;
    only(options, allowed, what)?;
    if !options.values().all(Value::is_boolean) {
        return Err(text(
            &format!("{what} 的值必须为 true 或 false"),
            &format!("{what} values must be true or false"),
        )
        .to_owned());
    }
    Ok(options)
}

/// Migrate legacy `parallel` preset and `parallel_options` in memory into `split` + `split_options`.
/// Only `preset` and `apps` decide which modes were in use; `effective_apps` is renamed only. The
/// retired `decision` mode reads as `split`: the decision model now picks seats for every mode that
/// dispatches when seats.json says so (ADR-0155), and its own switches are gone.
pub fn normalize_orchestration(document: &mut Value) -> Result<(), String> {
    let Some(top) = document.as_object_mut() else {
        return Ok(());
    };
    if top.get("preset").and_then(Value::as_str) == Some("decision") {
        top.insert("preset".into(), json!("split"));
    }
    for key in ["apps", "effective_apps"] {
        for mode in top
            .get_mut(key)
            .and_then(Value::as_object_mut)
            .into_iter()
            .flat_map(|apps| apps.values_mut())
        {
            if mode == "decision" {
                *mode = json!("split");
            }
        }
    }
    top.remove("decision_options");
    let parallel_meetings = match top.get("parallel_options") {
        None => true,
        Some(options) => validate_options_object(options, &["meetings"], "parallel_options")?
            .get("meetings")
            .and_then(Value::as_bool)
            .unwrap_or(true),
    };
    let uses = |target: &str| {
        top.get("preset").and_then(Value::as_str) == Some(target)
            || top
                .get("apps")
                .and_then(Value::as_object)
                .is_some_and(|apps| apps.values().any(|mode| mode.as_str() == Some(target)))
    };
    let (has_split, has_parallel) = (uses("split"), uses("parallel"));
    if top.get("preset").and_then(Value::as_str) == Some("parallel") {
        top.insert("preset".into(), json!("split"));
    }
    for key in ["apps", "effective_apps"] {
        if let Some(apps) = top.get_mut(key).and_then(Value::as_object_mut) {
            for mode in apps.values_mut() {
                if mode.as_str() == Some("parallel") {
                    *mode = json!("split");
                }
            }
        }
    }
    top.remove("parallel_options");
    if !has_parallel {
        return Ok(());
    }
    let split_meetings = match top.get("split_options") {
        None => false,
        Some(options) => {
            validate_options_object(options, &["parallel_writes", "meetings"], "split_options")?
                .get("meetings")
                .and_then(Value::as_bool)
                .unwrap_or(false)
        }
    };
    let (parallel_writes, meetings) = if has_split {
        (false, split_meetings && parallel_meetings)
    } else {
        (true, parallel_meetings)
    };
    let mut next = Map::new();
    if parallel_writes {
        next.insert("parallel_writes".into(), Value::Bool(true));
    }
    if meetings {
        next.insert("meetings".into(), Value::Bool(true));
    }
    if next.is_empty() {
        top.remove("split_options");
    } else {
        top.insert("split_options".into(), Value::Object(next));
    }
    Ok(())
}

/// orchestration.json: `{"version": 1, "preset": "off" | "meetings" | "split" | "custom",
/// "custom": text, "apps": {row: mode}, "effective_apps": {row: mode},
/// "host_cli": {row: "subagent" | "launch" | "skip"} (a row left out uses its host default), "enabled_roles": [group],
/// group: {"easy" | "medium" | "hard": seat} (medium optional), "image_generation": seat,
/// "meeting": {"count": 2..=6, "seats"?: [seat | null]}}`, with one group per catalog entry.
/// A turned-off group keeps its seats. Interface Workers, the image seat and meeting defaults have
/// keys of their own so servers that predate them ignore them rather than reject the file. The App
/// writes the chosen rules into the boss apps' global rules and
/// `effective_apps`, every connected row's mode as its group applies it, for the server.
/// The seat fields (`enabled_roles`, the groups, `image_generation`) are an older App's: this one
/// keeps them as they are and takes its seats from seats.json (ADR-0155).
pub fn validate_orchestration(document: &Value) -> Result<(), String> {
    let top = object(document, ORCHESTRATION_FILE)?;
    let groups = crate::orchestration_roles::legacy_groups();
    let mut fields = vec![
        "version",
        "preset",
        "custom",
        "apps",
        "effective_apps",
        "host_cli",
        "enabled_roles",
        "image_generation",
        "meeting",
        "meetings_options",
        "split_options",
        "auto_specialists",
        "lead_only",
        "boss_core",
    ];
    fields.extend(&groups);
    only(top, &fields, ORCHESTRATION_FILE)?;
    if document["version"].as_u64() != Some(1) {
        return Err(text(
            &format!("{ORCHESTRATION_FILE} 的 version 必须为 1"),
            &format!("{ORCHESTRATION_FILE} version must be 1"),
        )
        .to_owned());
    }
    match top.get("custom") {
        None => {}
        Some(Value::String(raw)) => crate::rules::check_custom(raw)?,
        Some(_) => {
            return Err(text(
                "自定义编排必须为文本",
                "Custom orchestration must be a string",
            )
            .into());
        }
    }
    let mut modes = vec![&document["preset"]];
    for key in ["apps", "effective_apps"] {
        if let Some(apps) = top.get(key) {
            modes.extend(object(apps, key)?.values());
        }
    }
    if !modes.iter().all(|mode| {
        mode.as_str()
            .is_some_and(|mode| crate::rules::PRESETS.contains(&mode))
    }) {
        return Err(text("编排档位无效", "Invalid orchestration preset").into());
    }
    if modes.iter().any(|mode| *mode == "custom")
        && !document["custom"]
            .as_str()
            .is_some_and(|raw| !raw.trim().is_empty())
    {
        return Err(text(
            "自定义编排不能为空",
            "Custom orchestration must not be empty",
        )
        .into());
    }
    if let Some(choices) = top.get("host_cli")
        && !object(choices, "host_cli")?
            .values()
            .all(|choice| matches!(choice.as_str(), Some("subagent" | "launch" | "skip")))
    {
        return Err(text(
            "host_cli 的值必须为 subagent、launch 或 skip",
            "host_cli values must be subagent, launch, or skip",
        )
        .into());
    }
    crate::orchestration_roles::checked_groups(document, groups.clone())?;
    for role in groups {
        let Some(seats) = top.get(role) else { continue };
        for (difficulty, seat) in object(seats, role)? {
            if !matches!(difficulty.as_str(), "easy" | "medium" | "hard") {
                return Err(text(
                    &format!("{role} 只有 easy、medium 与 hard 三档"),
                    &format!("{role} only allows easy, medium, and hard difficulties"),
                )
                .to_owned());
            }
            validate_seat(seat, &format!("{role}.{difficulty}"))?;
        }
    }
    if let Some(seat) = top.get("image_generation").filter(|seat| !seat.is_null()) {
        validate_seat(seat, "image_generation")?;
    }
    if let Some(meeting) = top.get("meeting") {
        validate_meeting(meeting)?;
    }
    for (key, allowed) in [
        ("meetings_options", &["meetings"][..]),
        ("split_options", &["parallel_writes", "meetings"]),
    ] {
        if let Some(options) = top.get(key) {
            validate_options_object(options, allowed, key)?;
        }
    }
    for key in ["lead_only", "boss_core", "auto_specialists"] {
        if top.get(key).is_some_and(|on| !on.is_boolean()) {
            return Err(text(
                &format!("{key} 必须为 true 或 false"),
                &format!("{key} must be true or false"),
            )
            .to_owned());
        }
    }
    if ["lead_only", "boss_core"]
        .iter()
        .all(|key| top.get(*key) == Some(&Value::Bool(true)))
    {
        return Err(text(
            "lead_only 与 boss_core 不能同时打开",
            "lead_only and boss_core cannot both be enabled",
        )
        .into());
    }
    Ok(())
}

fn validate_meeting(meeting: &Value) -> Result<(), String> {
    let fields = object(meeting, "meeting")?;
    only(fields, &["count", "seats"], "meeting")?;
    let Some(count) = fields
        .get("count")
        .and_then(Value::as_u64)
        .filter(|count| (2..=6).contains(count))
    else {
        return Err(text(
            "meeting.count 必须为 2–6 的整数",
            "meeting.count must be an integer from 2 to 6",
        )
        .into());
    };
    if let Some(seats) = fields.get("seats") {
        let list = seats
            .as_array()
            .ok_or_else(|| text("meeting.seats 必须为数组", "meeting.seats must be an array"))?;
        if list.len() > count as usize {
            return Err(text(
                "meeting.seats 不能超过 meeting.count",
                "meeting.seats cannot exceed meeting.count",
            )
            .into());
        }
        for (index, seat) in list.iter().enumerate() {
            if !seat.is_null() {
                validate_meeting_seat(seat, &format!("meeting.seats[{index}]"))?;
            }
        }
    }
    Ok(())
}

/// A meeting seat names its CLI, optional account and optional `pinned` model; without one it
/// follows the App's meeting setting. A `model` or `effort` an older file still keeps beside them
/// is accepted and ignored (ADR-0166).
fn validate_meeting_seat(seat: &Value, what: &str) -> Result<(), String> {
    let fields = object(seat, what)?;
    only(
        fields,
        &[
            "provider",
            "account",
            "pinned",
            "model",
            "effort",
            "fallbacks",
        ],
        what,
    )?;
    validate_meeting_choice(fields, what)?;
    validate_meeting_fallbacks(fields, what)
}

fn validate_meeting_choice(fields: &Map<String, Value>, what: &str) -> Result<(), String> {
    if !fields
        .get("provider")
        .and_then(Value::as_str)
        .is_some_and(|provider| PROVIDERS.contains(&provider))
    {
        return Err(text(
            &format!("{what} 的 CLI 不受支持"),
            &format!("{what} uses an unsupported CLI"),
        )
        .to_owned());
    }
    if let Some(pinned) = fields.get("pinned") {
        let what = format!("{what}.pinned");
        let pinned = object(pinned, &what)?;
        only(pinned, &["model", "effort"], &what)?;
        let filled = |value: &Value| value.as_str().is_some_and(|raw| !raw.trim().is_empty());
        if !pinned.get("model").is_some_and(filled) || !pinned.get("effort").is_none_or(filled) {
            return Err(text(
                &format!("{what} 的模型和思考档位不能为空"),
                &format!("{what} model and reasoning effort must not be empty"),
            )
            .to_owned());
        }
    }
    validate_account(fields, what)
}

fn validate_meeting_fallbacks(fields: &Map<String, Value>, what: &str) -> Result<(), String> {
    let Some(list) = fields.get("fallbacks") else {
        return Ok(());
    };
    let list = list.as_array().ok_or_else(|| {
        text(
            &format!("{what} 的 fallbacks 必须为数组"),
            &format!("{what}.fallbacks must be an array"),
        )
        .to_owned()
    })?;
    if list.len() > MAX_FALLBACKS {
        return Err(text(
            &format!("{what} 的备选最多 {MAX_FALLBACKS} 个"),
            &format!("{what} allows at most {MAX_FALLBACKS} fallbacks"),
        )
        .to_owned());
    }
    let pair = |item: &Map<String, Value>| {
        let text = |key: &str| {
            item.get(key)
                .and_then(Value::as_str)
                .unwrap_or_default()
                .trim()
                .to_owned()
        };
        let model = item
            .get("pinned")
            .and_then(|pinned| pinned["model"].as_str());
        (text("provider"), text("account"), model.map(str::to_owned))
    };
    let mut taken = vec![pair(fields)];
    for (index, item) in list.iter().enumerate() {
        let what = format!("{what}.fallbacks[{index}]");
        let item = object(item, &what)?;
        only(item, &["provider", "account", "pinned"], &what)?;
        validate_meeting_choice(item, &what)?;
        let picked = pair(item);
        if taken.contains(&picked) {
            return Err(text(
                &format!("{what} 与主选或其他备选重复"),
                &format!("{what} duplicates the primary choice or another fallback"),
            )
            .to_owned());
        }
        taken.push(picked);
    }
    Ok(())
}

/// The saved orchestration settings, or "off" with no seats when none was written yet.
pub fn read_orchestration(root: &Path) -> Result<Value, String> {
    read_orchestration_as(root, crate::PREVIEW)
}

pub(crate) fn read_orchestration_as(root: &Path, preview: bool) -> Result<Value, String> {
    let content = match fs::read(root.join(ORCHESTRATION_FILE)) {
        Ok(content) => content,
        Err(error) if error.kind() == ErrorKind::NotFound => {
            return Ok(json!({"version": 1, "preset": "off"}));
        }
        Err(error) => {
            return Err(text(
                &format!("无法读取 {ORCHESTRATION_FILE}：{error}"),
                &format!("Failed to read {ORCHESTRATION_FILE}: {error}"),
            )
            .to_owned());
        }
    };
    let mut document: Value = serde_json::from_slice(&content).map_err(|error| {
        text(
            &format!("{ORCHESTRATION_FILE} 损坏：{error}"),
            &format!("{ORCHESTRATION_FILE} is corrupted: {error}"),
        )
        .to_owned()
    })?;
    move_key(&mut document, PINNED_MEETING, "meeting");
    // A preview build that finds this version never ran here reads what its first run would write.
    if preview && !crate::seats::exists(root) {
        crate::seats::migrate_orchestration(&mut document);
    }
    crate::retired_providers::orchestration(&mut document);
    normalize_orchestration(&mut document)
        .and_then(|()| validate_orchestration(&document))
        .map_err(|error| {
            text(
                &format!("{ORCHESTRATION_FILE} 格式错误：{error}"),
                &format!("{ORCHESTRATION_FILE} has an invalid format: {error}"),
            )
            .to_owned()
        })?;
    Ok(document)
}

pub fn save_orchestration(root: &Path, document: &Value) -> Result<(), String> {
    validate_orchestration(document)?;
    let mut document = document.clone();
    let has_pin = |choice: &Value| choice.get("pinned").is_some();
    let pinned = document
        .pointer("/meeting/seats")
        .and_then(Value::as_array)
        .is_some_and(|seats| {
            seats.iter().any(|seat| {
                has_pin(seat)
                    || seat["fallbacks"]
                        .as_array()
                        .is_some_and(|list| list.iter().any(has_pin))
            })
        });
    if pinned {
        move_key(&mut document, "meeting", PINNED_MEETING);
    }
    write_atomic(root, ORCHESTRATION_FILE, &document)
}

fn move_key(document: &mut Value, from: &str, to: &str) {
    if let Some(top) = document.as_object_mut()
        && let Some(value) = top.remove(from)
    {
        top.insert(to.to_owned(), value);
    }
}

/// The saved review seats, or an empty file when none was written yet.
pub fn read_review(root: &Path) -> Result<Value, String> {
    let content = match fs::read(root.join(REVIEW_FILE)) {
        Ok(content) => content,
        Err(error) if error.kind() == ErrorKind::NotFound => {
            return Ok(json!({"version": 1, "seats": {}}));
        }
        Err(error) => {
            return Err(text(
                &format!("无法读取 {REVIEW_FILE}：{error}"),
                &format!("Failed to read {REVIEW_FILE}: {error}"),
            )
            .to_owned());
        }
    };
    let mut document = serde_json::from_slice(&content).map_err(|error| {
        text(
            &format!("{REVIEW_FILE} 损坏：{error}"),
            &format!("{REVIEW_FILE} is corrupted: {error}"),
        )
        .to_owned()
    })?;
    crate::retired_providers::review(&mut document);
    validate_review(&document).map_err(|error| {
        text(
            &format!("{REVIEW_FILE} 格式错误：{error}"),
            &format!("{REVIEW_FILE} has an invalid format: {error}"),
        )
        .to_owned()
    })?;
    Ok(document)
}

pub fn save_review(root: &Path, document: &Value) -> Result<(), String> {
    validate_review(document)?;
    write_atomic(root, REVIEW_FILE, document)
}

/// permissions.json: `{"version": 1, "clis": {provider: "auto" | "full"}}`. Kept out of
/// members.json so a server that predates permission tiers still reads its members. A missing
/// file or CLI runs "full".
pub fn validate_permissions(document: &Value) -> Result<(), String> {
    let top = object(document, PERMISSIONS_FILE)?;
    only(top, &["version", "clis"], PERMISSIONS_FILE)?;
    if document["version"].as_u64() != Some(1) {
        return Err(text(
            &format!("{PERMISSIONS_FILE} 的 version 必须为 1"),
            &format!("{PERMISSIONS_FILE} version must be 1"),
        )
        .to_owned());
    }
    for (provider, tier) in object(&document["clis"], "clis")? {
        if !PROVIDERS.contains(&provider.as_str()) || provider == "pi" {
            return Err(text(
                &format!("{provider} 不支持权限档位"),
                &format!("{provider} does not support permission tiers"),
            )
            .to_owned());
        }
        if !tier.as_str().is_some_and(|tier| TIERS.contains(&tier)) {
            return Err(text(
                &format!("{provider} 的权限档位只能是 auto 或 full"),
                &format!("{provider} permission tier must be auto or full"),
            )
            .to_owned());
        }
    }
    Ok(())
}

pub fn read_permissions(root: &Path) -> Result<Option<Value>, String> {
    let content = match fs::read(root.join(PERMISSIONS_FILE)) {
        Ok(content) => content,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(None),
        Err(error) => {
            return Err(text(
                &format!("无法读取 {PERMISSIONS_FILE}：{error}"),
                &format!("Failed to read {PERMISSIONS_FILE}: {error}"),
            )
            .to_owned());
        }
    };
    let mut document = serde_json::from_slice(&content).map_err(|error| {
        text(
            &format!("{PERMISSIONS_FILE} 损坏：{error}"),
            &format!("{PERMISSIONS_FILE} is corrupted: {error}"),
        )
        .to_owned()
    })?;
    crate::retired_providers::permissions(&mut document);
    validate_permissions(&document).map_err(|error| {
        text(
            &format!("{PERMISSIONS_FILE} 格式错误：{error}"),
            &format!("{PERMISSIONS_FILE} has an invalid format: {error}"),
        )
        .to_owned()
    })?;
    Ok(Some(document))
}

pub fn save_permissions(root: &Path, document: &Value) -> Result<(), String> {
    validate_permissions(document)?;
    write_atomic(root, PERMISSIONS_FILE, document)
}

/// Freeze previously unrestricted scenes at the installed CLIs, keeping their defaults.
fn confirm_scenes(document: &mut Value, detected: &Value) -> bool {
    let before = document.clone();
    for mode in MODES {
        if document["modes"].get(mode).is_some() {
            continue;
        }
        let kept = document["defaults"][mode]
            .as_object()
            .cloned()
            .unwrap_or_default();
        let mut selection = Map::new();
        for provider in PROVIDERS {
            if detected[provider]["installed"] != true && !kept.contains_key(provider) {
                continue;
            }
            let mut member = json!({"models": [], "overrides": {}});
            if let Some(model) = kept.get(provider) {
                member["default"] = model.clone();
            }
            selection.insert(provider.into(), member);
        }
        document["modes"][mode] = Value::Object(selection);
        if let Some(defaults) = document.get_mut("defaults").and_then(Value::as_object_mut) {
            defaults.remove(mode);
        }
    }
    if document["defaults"].as_object().is_some_and(Map::is_empty) {
        document.as_object_mut().unwrap().remove("defaults");
    }
    *document != before
}

fn migrate_locked(root: &Path, detected: &Value, has_boss: bool) -> Result<(), String> {
    if crate::PREVIEW {
        return Ok(());
    }
    let mut document = match read(root)? {
        Some(document) => document,
        None if has_boss => empty(),
        None => return Ok(()),
    };
    if confirm_scenes(&mut document, detected) {
        save_locked_with(
            root,
            &document,
            |root, doc| write_atomic(root, FILE, doc),
            save_disabled,
        )?;
    }
    Ok(())
}

fn migrate(root: &Path, detected: &Value, has_boss: bool) -> Result<(), String> {
    let _guard = MEMBERS_LOCK.lock().unwrap_or_else(|p| p.into_inner());
    migrate_locked(root, detected, has_boss)
}

/// Whether AgentNave ran here before: a boss was connected or has dispatched work. A missing
/// file then meant every CLI, so the migration keeps them.
pub fn used_before(root: &Path, hosts: &Value) -> bool {
    // A boss counts once its config carries the AgentNave entry, even while it needs repair.
    let connected = hosts["hosts"].as_array().is_some_and(|hosts| {
        hosts.iter().any(|host| {
            host["status"] == "connected"
                || host["layers"]
                    .as_array()
                    .is_some_and(|layers| layers.iter().any(|layer| layer["has_entry"] == true))
        })
    });
    connected
        || crate::db::read(root).ok().flatten().is_some_and(|db| {
            db.query_row("SELECT EXISTS (SELECT 1 FROM conversations)", [], |row| {
                row.get(0)
            })
            .unwrap_or(false)
        })
}

/// Run once after host detection, while host actions are locked out of the migration.
pub fn prepare(root: &Path, hosts: &Value, detected: &Value) {
    if let Err(error) = migrate(root, detected, used_before(root, hosts)) {
        eprintln!("Failed to migrate members list: {error}");
    }
}

/// The employee page waits for the start-up migration, so it never edits the list from before.
static PREPARED: Mutex<bool> = Mutex::new(false);
static PREPARED_CHANGED: Condvar = Condvar::new();

/// Called once the start-up migration ran or was skipped.
pub fn mark_prepared() {
    *PREPARED.lock().unwrap_or_else(|p| p.into_inner()) = true;
    PREPARED_CHANGED.notify_all();
}

fn wait_prepared() {
    if cfg!(test) {
        return;
    }
    let ready = PREPARED.lock().unwrap_or_else(|p| p.into_inner());
    // Probing the CLIs bounds the wait; past it the page shows the file as it is.
    let _ = PREPARED_CHANGED.wait_timeout_while(ready, Duration::from_secs(60), |ready| !*ready);
}

/// Successful boss connections confirm only their own CLI; existing selections stay intact.
/// `used` is whether AgentNave ran here before this connection, judged by the caller from the
/// hosts as they were before it.
pub fn confirm_host(root: &Path, id: &str, used: bool) -> Result<(), String> {
    if crate::PREVIEW {
        return Ok(());
    }
    let boss = crate::providers::boss_of(id);
    let provider = if boss == "workbuddy" {
        "codebuddy"
    } else {
        boss
    };
    // Probe CLIs outside MEMBERS_LOCK if an open scene still needs start-up migration.
    let open = match read(root)? {
        None => used,
        Some(document) => MODES
            .iter()
            .any(|mode| document["modes"].get(mode).is_none()),
    };
    let detected = if open {
        crate::detect::detected(false, codex_source)
    } else {
        Value::Null
    };

    let _guard = MEMBERS_LOCK.lock().unwrap_or_else(|p| p.into_inner());
    let still_open = match read(root)? {
        None => used,
        Some(document) => MODES
            .iter()
            .any(|mode| document["modes"].get(mode).is_none()),
    };
    if still_open {
        migrate_locked(root, &detected, used)?;
    }
    let mut document = read(root)?.unwrap_or_else(empty);
    // Even a boss that is no employee (Hermes) writes the lists, so a later start-up does not
    // take this install for one that ran before.
    let mut changed = confirm_scenes(&mut document, &Value::Null);
    if PROVIDERS.contains(&provider) {
        if !enabled(&document, provider) {
            let stashed = match read_disabled_status(root) {
                DisabledRead::Missing => Map::new(),
                DisabledRead::Valid(providers) => providers,
                DisabledRead::Corrupt { reason, .. } => {
                    eprintln!("{DISABLED_FILE} is corrupted: {reason}");
                    Map::new()
                }
                DisabledRead::IoError(error) => return Err(error),
            };
            if let Some(scenes) = stashed.get(provider).and_then(Value::as_object) {
                restore_scenes(&mut document, provider, scenes);
                changed = true;
            } else {
                for mode in MODES {
                    let selection = document["modes"][mode].as_object_mut().unwrap();
                    if !selection.contains_key(provider) {
                        selection.insert(provider.into(), json!({"models": [], "overrides": {}}));
                        changed = true;
                    }
                }
            }
        } else {
            for mode in MODES {
                let selection = document["modes"][mode].as_object_mut().unwrap();
                if !selection.contains_key(provider) {
                    selection.insert(provider.into(), json!({"models": [], "overrides": {}}));
                    changed = true;
                }
            }
        }
    }
    if changed {
        save_locked_with(
            root,
            &document,
            |root, doc| write_atomic(root, FILE, doc),
            save_disabled,
        )?;
    }
    Ok(())
}

/// The editable document and why it cannot be saved. Without the file nothing is written:
/// every CLI keeps its own default model and effort.
fn document_state(root: &Path) -> (Value, Value) {
    match read(root) {
        // Without the file no CLI is confirmed yet: both scenes start with an empty list.
        Ok(document) => (
            document.unwrap_or_else(|| {
                let mut document = empty();
                document["modes"] = json!({"task": {}, "discussion": {}});
                document
            }),
            Value::Null,
        ),
        Err(error) => (empty(), json!(error)),
    }
}

pub(crate) fn codex_source() -> Option<String> {
    read(&crate::data_files::data_root())
        .ok()
        .flatten()
        .and_then(|doc| {
            doc["clis"]["codex"]["executable_source"]
                .as_str()
                .map(str::to_owned)
        })
}

/// Option keys governed by permission tiers, matching `PERMISSION_KEYS` in `agentnave.members`.
fn permission_keys() -> Value {
    json!({
        "zcode": ["permission_mode"],
        "claude": ["permission_mode", "permission_fallback"],
        "codebuddy": ["permission_mode"],
        "grok": ["permission_mode", "sandbox"],
        "antigravity": ["mode", "sandbox", "dangerously_skip_permissions"],
        "codex": ["approve_for_me", "dangerously_bypass_approvals_and_sandbox", "sandbox"],
        "deepseek": ["permission_mode"],
        "opencode": ["permission_mode"],
        "acp": ["permission_mode"],
        "pi": [],
    })
}

/// `/settings/members`: the document, why it cannot be edited, and the detected CLIs.
pub fn state(root: &Path, refresh: bool) -> Value {
    wait_prepared();
    let detected = crate::detect::detected(refresh, codex_source);
    let (document, error, disabled_members) = {
        let _guard = MEMBERS_LOCK.lock().unwrap_or_else(|p| p.into_inner());
        let (document, error) = document_state(root);
        let mut disabled_members = read_disabled(root);
        if error.is_null() {
            disabled_members.retain(|provider, _| !enabled(&document, provider));
        }
        (document, error, disabled_members)
    };
    let (review, review_error) = match read_review(root) {
        Ok(review) => (review, Value::Null),
        Err(error) => (Value::Null, json!(error)),
    };
    // Null until the user first picks a tier; every CLI then runs "full".
    let (permissions, permissions_error) = match read_permissions(root) {
        Ok(permissions) => (permissions.unwrap_or(Value::Null), Value::Null),
        Err(error) => (Value::Null, json!(error)),
    };
    json!({
        "document": document,
        "disabled_members": Value::Object(disabled_members),
        "error": error,
        "review": review,
        "review_error": review_error,
        "permissions": permissions,
        "permissions_error": permissions_error,
        "permission_keys": permission_keys(),
        "detected": detected,
        "provider_health": crate::provider_health::read(root),
        "accounts": crate::accounts::state(root),
    })
}

fn validate_clis(clis: &Map<String, Value>) -> Result<(), String> {
    for (provider, cli) in clis {
        if !PROVIDERS.contains(&provider.as_str()) {
            return Err(format!(
                "{}{provider}",
                text("不支持的 CLI：", "Unsupported CLI: ")
            ));
        }
        let fields = object(cli, &format!("clis.{provider}"))?;
        only(
            fields,
            &["models", "allowed_models", "executable_source"],
            &format!("clis.{provider}"),
        )?;
        if let Some(source) = fields.get("executable_source")
            && (provider != "codex" || !matches!(source.as_str(), Some("desktop" | "standalone")))
        {
            return Err(text(
                &format!("clis.{provider}.executable_source 只支持 Codex 的 desktop 或 standalone"),
                &format!("clis.{provider}.executable_source only supports desktop or standalone for Codex"),
            )
            .to_owned());
        }
        let models = fields.get("models").ok_or_else(|| {
            text(
                &format!("clis.{provider} 缺少 models"),
                &format!("clis.{provider} is missing models"),
            )
            .to_owned()
        })?;
        for (model, shared) in object(models, &format!("clis.{provider}.models"))? {
            if model.trim().is_empty() {
                return Err(text(
                    &format!("clis.{provider} 的模型 ID 不能为空"),
                    &format!("clis.{provider} model ID must not be empty"),
                )
                .to_owned());
            }
            let what = format!("{provider} / {model}");
            settings(shared, &what)?;
            effort_allowed(shared, None, &what)?;
        }
        if let Some(pool) = fields.get("allowed_models").filter(|pool| !pool.is_null()) {
            validate_pool(pool, object(models, "models")?, provider)?;
        }
    }
    Ok(())
}

/// The models a CLI may run, for every scene and seat; absent or null means any.
fn validate_pool(pool: &Value, models: &Map<String, Value>, provider: &str) -> Result<(), String> {
    let what = format!("clis.{provider}.allowed_models");
    let pool = pool
        .as_array()
        .filter(|pool| !pool.is_empty())
        .ok_or_else(|| {
            text(
                &format!("{what} 必须为非空数组"),
                &format!("{what} must be a non-empty array"),
            )
            .to_owned()
        })?;
    for (index, model) in pool.iter().enumerate() {
        let name = model.as_str().ok_or_else(|| {
            text(
                &format!("{what} 只能含字符串"),
                &format!("{what} must contain only strings"),
            )
            .to_owned()
        })?;
        if !models.contains_key(name) {
            return Err(text(
                &format!("{what} 引用了未配置的模型 {name}"),
                &format!("{what} references unconfigured model {name}"),
            )
            .to_owned());
        }
        if pool[..index].contains(model) {
            return Err(text(
                &format!("{what} 重复列出模型 {name}"),
                &format!("{what} lists duplicate model {name}"),
            )
            .to_owned());
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests;

pub(crate) fn request(
    root: &Path,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> crate::response::Response {
    use crate::response::{post, save};
    if path == "/app/review" {
        return post(method, action, body, |payload| {
            save(
                root,
                &payload,
                crate::members::validate_review,
                crate::members::save_review,
            )
        });
    }
    if path == "/app/permissions" {
        return post(method, action, body, |payload| {
            save(
                root,
                &payload,
                crate::members::validate_permissions,
                crate::members::save_permissions,
            )
        });
    }
    if path == "/app/members" {
        return post(method, action, body, |payload| {
            let body_label = text("请求体", "Request body");
            let fields = match object(&payload, body_label)
                .and_then(|fields| only(fields, &["base", "document"], body_label).map(|()| fields))
            {
                Ok(fields) => fields,
                Err(error) => return crate::response::Response::error(400, &error),
            };
            let (Some(base), Some(document)) = (fields.get("base"), fields.get("document")) else {
                return crate::response::Response::error(
                    400,
                    text(
                        "请求体必须含 base 与 document",
                        "Request body must contain base and document",
                    ),
                );
            };
            if let Err(error) =
                crate::members::validate(base).and_then(|()| crate::members::validate(document))
            {
                return crate::response::Response::error(400, &error);
            }
            match save_merged_with_disabled(root, base, document) {
                Ok(saved) => crate::response::Response::json(&json!({
                    "saved": true,
                    "document": saved.document,
                    "disabled_members": Value::Object(saved.disabled_members),
                    "dropped_providers": saved.dropped_providers,
                })),
                Err(SaveError::Validation(error)) => crate::response::Response::error(400, &error),
                Err(SaveError::Io(error)) => crate::response::Response::error(500, &error),
            }
        });
    }
    if path == "/app/members/toggle" {
        return post(method, action, body, |payload| {
            let Some(provider) = payload.get("provider").and_then(Value::as_str) else {
                return crate::response::Response::error(
                    400,
                    text("缺少 provider", "Missing provider"),
                );
            };
            if !PROVIDERS.contains(&provider) {
                return crate::response::Response::error(
                    400,
                    &format!("{}{provider}", text("不支持的 CLI：", "Unsupported CLI: ")),
                );
            }
            let Some(enable) = payload.get("enabled").and_then(Value::as_bool) else {
                return crate::response::Response::error(
                    400,
                    text("缺少 enabled", "Missing enabled"),
                );
            };
            match crate::members::toggle_provider(root, provider, enable) {
                Ok(result) => crate::response::Response::json(&result),
                Err(error) => crate::response::Response::error(500, &error),
            }
        });
    }
    // The entry dispatches by the same paths; a mismatch answers 404 instead of panicking.
    crate::response::Response::not_found()
}
