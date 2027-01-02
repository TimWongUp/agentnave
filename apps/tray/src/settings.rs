//! App settings shared with the service: `settings.json` in the data root.
//!
//! The service reads `max_running` and `account_concurrency` before each start, retention
//! before each cleanup pass, and `memory` (ADR-0152) for the memory root and per-host switches. The App also caps how many desks an office draws. Only the App writes
//! the file.

pub(crate) mod extensions;

use std::fs;
use std::io::ErrorKind;
use std::path::{Component, Path, PathBuf};
use std::sync::Mutex;

use crate::preferences::general::text;
use serde_json::{Map, Value, json};

const FILE: &str = "settings.json";
pub const DEFAULT_MAX_RUNNING: u64 = 12;
const DEFAULT_OFFICE_DESK_LIMIT: u64 = 6;
const OFFICE_DESK_LIMIT: std::ops::RangeInclusive<u64> = 1..=12;
const LEGACY_OFFICE_DESK_LIMIT_MAX: u64 = 20;
const MAX_RUNNING: std::ops::RangeInclusive<u64> = 1..=32;
const ACCOUNT_CONCURRENCY: std::ops::RangeInclusive<u64> = 1..=10;
static WRITE: Mutex<()> = Mutex::new(());
/// Runs at once per account for a CLI that `account_concurrency` does not name (ADR-0127).
// Like the reader below, no tray view needs the effective limit yet; the tests pin it.
#[cfg_attr(not(test), allow(dead_code))]
pub const DEFAULT_ACCOUNT_CONCURRENCY: u64 = 6;

/// Turn extensions on or off for a test that needs them so.
#[cfg(test)]
pub(crate) fn switch(root: &Path, extensions: Value) {
    save(root, &json!({"version": 1, "extensions": extensions})).unwrap();
}

fn default_memory() -> Value {
    json!({"root": null, "apps": {}})
}

/// An indeterminate migration or unreadable settings must not authorize Skill removal.
pub(crate) fn score_skill_ready(root: &Path) -> Option<bool> {
    if extension(root, "score")? {
        crate::decision_model::ready(root)
    } else {
        Some(false)
    }
}

fn resolved_extensions(root: &Path) -> Result<extensions::Resolved, String> {
    Ok(match read_parts(root)? {
        Some((_, errors)) => errors.extensions,
        None => extensions::resolve(root, &json!({})),
    })
}

/// Every extension as it takes effect now; all are off while the settings cannot be read.
pub(crate) fn extensions(root: &Path) -> Value {
    resolved_extensions(root).map_or_else(
        |_| extensions::normalized(None),
        |found| Value::Object(found.values),
    )
}

/// One extension's switch; None while the settings or its earlier use cannot be read, when nothing
/// may start, and nothing the user has may be taken away either.
pub(crate) fn extension(root: &Path, key: &str) -> Option<bool> {
    resolved_extensions(root).ok()?.state(key)
}

pub(crate) fn extension_on(root: &Path, key: &str) -> bool {
    extension(root, key) == Some(true)
}

/// Persists an extension's currently inferred value if it has not been saved yet, so mutating its
/// own files (such as deleting the last voice API key) cannot flip the extension off unexpectedly.
pub(crate) fn pin_extension_if_missing(root: &Path, key: &str) -> Result<(), String> {
    if crate::PREVIEW {
        return Ok(());
    }
    let has_saved = fs::read(root.join(FILE))
        .ok()
        .and_then(|content| serde_json::from_slice::<Value>(&content).ok())
        .and_then(|doc| doc.get("extensions")?.as_object()?.get(key).cloned())
        .is_some();
    if has_saved {
        return Ok(());
    }
    let Some(on) = extension(root, key) else {
        return Ok(());
    };
    save_with_home(
        root,
        &json!({"version": 1, "extensions": { key: on }}),
        None,
    )
}

pub fn defaults() -> Value {
    json!({
        "version": 1,
        "max_running": DEFAULT_MAX_RUNNING,
        "office_desk_limit": DEFAULT_OFFICE_DESK_LIMIT,
        "history_retention_days": null,
        "account_concurrency": {},
        "memory": default_memory(),
        "extensions": extensions::normalized(None),
    })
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
        .ok_or_else(|| {
            text(
                "account_concurrency 必须为对象，值为 null 或 1–10 的整数",
                "account_concurrency must be an object with values of null or integers from 1 to 10",
            )
            .into()
        })
}

pub(crate) fn valid_dir_syntax(dir: &str) -> bool {
    if dir.trim().is_empty() || dir.chars().any(|c| c.is_control()) {
        return false;
    }
    let bytes = dir.as_bytes();
    dir.starts_with('/')
        || dir.starts_with("\\\\")
        || (bytes.len() >= 3
            && bytes[0].is_ascii_alphabetic()
            && bytes[1] == b':'
            && matches!(bytes[2], b'/' | b'\\'))
}

/// `memory`: `root` is an absolute path or `null` (the default `~/.agentnave-memory`), and `apps`
/// maps each boss host row to its effective switch. Defaults for rows live in `rules`, not here.
fn memory_settings(value: Option<&Value>) -> Result<Value, String> {
    let Some(value) = value else {
        return Ok(default_memory());
    };
    let object = value.as_object().ok_or_else(|| {
        text("memory 必须为 JSON 对象", "memory must be a JSON object").to_owned()
    })?;
    let root = match object.get("root") {
        None | Some(Value::Null) => Value::Null,
        Some(Value::String(root)) if valid_dir_syntax(root) => json!(root),
        Some(_) => {
            return Err(text(
                "memory.root 必须为 null 或绝对路径",
                "memory.root must be null or an absolute path",
            )
            .into());
        }
    };
    let apps = match object.get("apps") {
        None => Map::new(),
        Some(Value::Object(apps)) if apps.values().all(Value::is_boolean) => apps.clone(),
        Some(_) => {
            return Err(text(
                "memory.apps 必须为对象，值为 true 或 false",
                "memory.apps must be an object with boolean values",
            )
            .into());
        }
    };
    Ok(json!({"root": root, "apps": apps}))
}

fn clean_lexical(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for component in path.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                if out.parent().is_some() {
                    out.pop();
                }
            }
            other => out.push(other),
        }
    }
    out
}

fn same_path_lexical(left: &Path, right: &Path) -> bool {
    if cfg!(windows) {
        left.to_string_lossy().to_lowercase() == right.to_string_lossy().to_lowercase()
    } else {
        left == right
    }
}

#[cfg(unix)]
fn unix_identity(path: &Path) -> Option<(u64, u64)> {
    use std::os::unix::fs::MetadataExt;
    let meta = fs::metadata(path).ok()?;
    (meta.ino() != 0).then_some((meta.dev(), meta.ino()))
}

pub(crate) fn too_broad_dir(dir: &str, home: Option<&Path>) -> bool {
    // A verbatim `\\?\C:\…` path (what `canonicalize` returns on Windows) is a plain local path.
    let plain_dir = crate::projects::path::plain(Path::new(dir));
    let dir = plain_dir.to_str().unwrap_or(dir);
    let slash = dir.replace('/', "\\");
    if slash.starts_with("\\\\") || slash.starts_with("\\??\\") {
        return true;
    }
    let bytes = slash.as_bytes();
    if bytes.len() >= 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':' {
        let rest = &slash[2..];
        if rest.bytes().all(|b| b == b'\\') {
            return true;
        }
    }
    let path = Path::new(dir);
    let cleaned = clean_lexical(path);
    let canonical = fs::canonicalize(path)
        .ok()
        .map(|resolved| clean_lexical(&crate::projects::path::plain(&resolved)));
    let is_root = |candidate: &Path| {
        candidate.parent().is_none()
            || candidate == Path::new("/")
            || candidate == Path::new("/System/Volumes/Data")
    };
    if is_root(&cleaned) || canonical.as_ref().is_some_and(|c| is_root(c)) {
        return true;
    }
    if let Some(home) = home {
        let mut home_variants = vec![clean_lexical(&crate::projects::path::plain(home))];
        if let Ok(resolved_home) = fs::canonicalize(home) {
            home_variants.push(clean_lexical(&crate::projects::path::plain(&resolved_home)));
        }
        for variant in &home_variants {
            for ancestor in variant.ancestors() {
                if same_path_lexical(&cleaned, ancestor)
                    || canonical
                        .as_ref()
                        .is_some_and(|c| same_path_lexical(c, ancestor))
                {
                    return true;
                }
            }
        }
        #[cfg(unix)]
        if let Some(dir_id) = unix_identity(path) {
            let mut broad_ids = Vec::new();
            if let Some(root_id) = unix_identity(Path::new("/")) {
                broad_ids.push(root_id);
            }
            if cfg!(target_os = "macos")
                && let Some(data_vol_id) = unix_identity(Path::new("/System/Volumes/Data"))
            {
                broad_ids.push(data_vol_id);
            }
            for variant in &home_variants {
                for ancestor in variant.ancestors() {
                    if let Some(id) = unix_identity(ancestor) {
                        broad_ids.push(id);
                    }
                }
            }
            if broad_ids.contains(&dir_id) {
                return true;
            }
        }
    }
    false
}

fn desk_limit(document: &Value) -> Result<u64, String> {
    match document.get("office_desk_limit") {
        None => Ok(DEFAULT_OFFICE_DESK_LIMIT),
        Some(value) => value
            .as_u64()
            .filter(|n| OFFICE_DESK_LIMIT.contains(n))
            .ok_or_else(|| {
                text(
                    &format!(
                        "office_desk_limit 必须为 {}–{} 的整数",
                        OFFICE_DESK_LIMIT.start(),
                        OFFICE_DESK_LIMIT.end()
                    ),
                    &format!(
                        "office_desk_limit must be an integer from {} to {}",
                        OFFICE_DESK_LIMIT.start(),
                        OFFICE_DESK_LIMIT.end()
                    ),
                )
                .to_owned()
            }),
    }
}

/// Values 13–20 were valid before the cap was lowered to 12; clamp them on read so older
/// settings files stay valid without falling back to the default.
fn read_desk_limit(document: &Value) -> u64 {
    match document.get("office_desk_limit").and_then(Value::as_u64) {
        Some(n) if OFFICE_DESK_LIMIT.contains(&n) => n,
        Some(n) if (*OFFICE_DESK_LIMIT.end() + 1..=LEGACY_OFFICE_DESK_LIMIT_MAX).contains(&n) => {
            *OFFICE_DESK_LIMIT.end()
        }
        _ => DEFAULT_OFFICE_DESK_LIMIT,
    }
}

fn retention_days(value: Option<&Value>) -> Result<Option<u64>, String> {
    let retention = match value {
        None | Some(Value::Null) => None,
        Some(value) => Some(
            value
                .as_u64()
                .filter(|days| matches!(days, 30 | 90 | 180))
                .ok_or_else(|| {
                    text(
                        "history_retention_days 必须为 null、30、90 或 180",
                        "history_retention_days must be null, 30, 90, or 180",
                    )
                })?,
        ),
    };
    Ok(retention)
}

fn validate_core(document: &Value) -> Result<Map<String, Value>, String> {
    let object = document
        .as_object()
        .ok_or_else(|| text("设置必须为 JSON 对象", "Settings must be a JSON object"))?;
    if object.get("version").and_then(Value::as_u64) != Some(1) {
        return Err(text("version 必须为 1", "version must be 1").into());
    }
    let max_running = match object.get("max_running") {
        None => DEFAULT_MAX_RUNNING,
        Some(value) => value
            .as_u64()
            .filter(|value| MAX_RUNNING.contains(value))
            .ok_or_else(|| {
                text(
                    "max_running 必须为 1–32 的整数",
                    "max_running must be an integer from 1 to 32",
                )
            })?,
    };
    let retention = retention_days(object.get("history_retention_days"))?;
    let account_concurrency = account_limits(object.get("account_concurrency"))?;
    let mut normalized = Map::new();
    normalized.insert(
        "extensions".into(),
        extensions::normalized(object.get("extensions")),
    );
    normalized.insert("version".into(), json!(1));
    normalized.insert("max_running".into(), json!(max_running));
    normalized.insert("history_retention_days".into(), json!(retention));
    normalized.insert(
        "account_concurrency".into(),
        Value::Object(account_concurrency),
    );
    Ok(normalized)
}

/// The normalized known settings; the same rules as the service:
/// unknown keys are ignored and a missing `max_running` means the default. Older files may still
/// hold `antigravity_interactive` (retired in ADR-0136), `claude_interactive` (retired in
/// ADR-0056) or `scorer` (retired in ADR-0149); they are ignored like any unknown key.
pub fn validate(document: &Value) -> Result<Value, String> {
    let mut normalized = validate_core(document)?;
    normalized.insert("office_desk_limit".into(), json!(desk_limit(document)?));
    let memory = memory_settings(document.get("memory"))?;
    normalized.insert("memory".into(), memory);
    Ok(Value::Object(normalized))
}

/// Errors of the sections that are checked apart, so one broken section never invalidates the
/// rest of the file.
#[derive(Debug)]
pub(crate) struct SectionErrors {
    pub memory: Option<String>,
}

struct Parts {
    memory: Option<String>,
    extensions: extensions::Resolved,
}

/// Validates core settings strictly while isolating a broken `memory` block: an invalid one
/// falls back to its defaults and its error is returned separately.
pub(crate) fn validate_isolated(document: &Value) -> Result<(Value, SectionErrors), String> {
    let mut normalized = validate_core(document)?;
    normalized.insert("office_desk_limit".into(), json!(read_desk_limit(document)));
    let (memory, memory_error) = match memory_settings(document.get("memory")) {
        Ok(value) => (value, None),
        Err(error) => (default_memory(), Some(error)),
    };
    normalized.insert("memory".into(), memory);
    let errors = SectionErrors {
        memory: memory_error,
    };
    Ok((Value::Object(normalized), errors))
}

fn validate_for_save_with_home(document: &Value, home: Option<&Path>) -> Result<Value, String> {
    extensions::check_patch(document)?;
    let validated = validate(document)?;
    if let Some(root) = validated["memory"]["root"].as_str()
        && document.get("memory").is_some()
        && too_broad_dir(root, home)
    {
        return Err(text(
            "记忆根范围过大：不能使用根目录、主目录、主目录的上级目录、盘符根或 UNC 根",
            "Memory root is too broad: cannot use root, home, parent of home, drive root, or UNC root",
        )
        .into());
    }
    Ok(validated)
}

fn read_parts(root: &Path) -> Result<Option<(Value, Parts)>, String> {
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
    let document: Value = serde_json::from_slice(&content).map_err(|error| {
        text(
            &format!("{FILE} 损坏：{error}"),
            &format!("{FILE} is corrupted: {error}"),
        )
        .to_owned()
    })?;
    validate_isolated(&document)
        .map(|(mut validated, errors)| {
            let extensions = extensions::resolve(root, &document);
            validated["extensions"] = Value::Object(extensions.values.clone());
            let parts = Parts {
                memory: errors.memory,
                extensions,
            };
            Some((validated, parts))
        })
        .map_err(|error| {
            text(
                &format!("{FILE} 格式错误：{error}"),
                &format!("{FILE} has an invalid format: {error}"),
            )
            .to_owned()
        })
}

/// The saved document; `None` when there is none yet. A broken `memory` falls back
/// to defaults so it never invalidates `max_running`, retention, or per-account concurrency.
pub fn read(root: &Path) -> Result<Option<Value>, String> {
    read_parts(root).map(|opt| opt.map(|(document, _)| document))
}

/// `settings.json` as it is on disk, empty when there is none yet. Returns `Err` if the existing
/// file cannot be read or parsed as a JSON object (so startup never overwrites it).
fn raw_document(root: &Path) -> Result<Map<String, Value>, String> {
    let content = match fs::read(root.join(FILE)) {
        Ok(content) => content,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(Map::new()),
        Err(error) => {
            return Err(text(
                &format!("无法读取 {FILE}：{error}"),
                &format!("Failed to read {FILE}: {error}"),
            )
            .to_owned());
        }
    };
    let document: Value = serde_json::from_slice(&content).map_err(|error| {
        text(
            &format!("{FILE} 损坏：{error}"),
            &format!("{FILE} is corrupted: {error}"),
        )
        .to_owned()
    })?;
    match document {
        Value::Object(fields) => Ok(fields),
        _ => Err(text(
            &format!("{FILE} 格式错误：设置必须为 JSON 对象"),
            &format!("{FILE} has an invalid format: settings must be a JSON object"),
        )
        .to_owned()),
    }
}

/// Whether `settings.json` already contains a `"memory"` field on disk.
pub(crate) fn has_raw_memory_section(root: &Path) -> Result<bool, String> {
    raw_document(root).map(|document| document.contains_key("memory"))
}

/// The saved language of the hosts' rules (`rules::language`); None when none was saved yet.
pub(crate) fn rules_language(root: &Path) -> Result<Option<&'static str>, String> {
    let document = raw_document(root)?;
    let saved = document.get("rules_language").and_then(Value::as_str);
    Ok(saved.and_then(crate::rules::language::known))
}

/// Save only the rules language: every other key, the extensions still to be inferred included,
/// stays as it is, and a file that cannot be read is not replaced.
pub(crate) fn save_rules_language(root: &Path, language: &str) -> Result<(), String> {
    let _guard = WRITE.lock().unwrap_or_else(|e| e.into_inner());
    let mut document = raw_document(root)?;
    document.entry("version").or_insert(json!(1));
    document.insert("rules_language".into(), json!(language));
    crate::data_files::write_atomic(root, FILE, &Value::Object(document))
}

/// The saved memory root, `None` for the default `~/.agentnave-memory` (also when the file or its
/// `memory` section is missing or broken, or the root is not absolute on this platform).
pub fn memory_root(root: &Path) -> Option<PathBuf> {
    read(root)
        .ok()
        .flatten()
        .and_then(|document| document["memory"]["root"].as_str().map(PathBuf::from))
        .filter(|path| path.is_absolute())
}

/// The effective limit: the saved one, or the default when the file is missing or broken.
pub fn office_desk_limit(root: &Path) -> usize {
    read(root)
        .ok()
        .flatten()
        .and_then(|doc| doc["office_desk_limit"].as_u64())
        .unwrap_or(DEFAULT_OFFICE_DESK_LIMIT) as usize
}

#[cfg(test)]
pub fn max_running(root: &Path) -> u64 {
    read(root)
        .ok()
        .flatten()
        .and_then(|document| document["max_running"].as_u64())
        .unwrap_or(DEFAULT_MAX_RUNNING)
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
        None => Some(DEFAULT_ACCOUNT_CONCURRENCY),
    }
}

fn limits_meta() -> Value {
    json!({
        "office_desk_limit": {
            "min": *OFFICE_DESK_LIMIT.start(),
            "max": *OFFICE_DESK_LIMIT.end(),
            "default": DEFAULT_OFFICE_DESK_LIMIT,
        }
    })
}

fn defaults_for_root(root: &Path) -> Value {
    let mut doc = defaults();
    doc["extensions"] = Value::Object(extensions::resolve(root, &json!({})).values);
    doc
}

/// What the settings page shows; a broken file reports why and offers the defaults to save.
pub fn state(root: &Path) -> Value {
    let limits = limits_meta();
    match read_parts(root) {
        Ok(Some((document, errors))) => json!({
            "settings": document,
            "limits": limits,
            "saved": true,
            "error": null,
            "memory_error": errors.memory.map(|error| {
                text(
                    &format!("{FILE} 格式错误：{error}"),
                    &format!("{FILE} has an invalid format: {error}"),
                )
                .to_owned()
            }),
        }),
        Ok(None) => json!({
            "settings": defaults_for_root(root),
            "limits": limits,
            "saved": false,
            "error": null,
            "memory_error": null,
        }),
        Err(error) => json!({
            "settings": defaults(),
            "limits": limits,
            "saved": false,
            "error": error,
            "memory_error": null,
        }),
    }
}

/// Save over the file on disk: the given keys win and keys this build does not know stay,
/// so a page that saves one setting keeps the others, the service's and newer versions'.
#[cfg(test)]
pub fn save(root: &Path, document: &Value) -> Result<(), String> {
    save_with_home(root, document, dirs::home_dir().as_deref())
}

/// A changed general-memory root never shares or nests with the specialist root or a Bot home
/// (ADR-0153); an unchanged one is kept as the user chose it.
fn check_memory_root_clear_of_specialists(
    root: &Path,
    document: &Value,
    home: Option<&Path>,
) -> Result<(), String> {
    let Some(memory) = document.get("memory") else {
        return Ok(());
    };
    let home = home.map_or_else(|| dirs::home_dir().unwrap_or_default(), Path::to_path_buf);
    let next = memory["root"]
        .as_str()
        .map_or_else(|| crate::memory::default_root(&home), PathBuf::from);
    if next == crate::memory::effective_root(root, &home) {
        return Ok(());
    }
    crate::bots::roots::check_clear_of_specialists(root, &home, &next)
}

pub(crate) fn save_with_home(
    root: &Path,
    document: &Value,
    home: Option<&Path>,
) -> Result<(), String> {
    let given = document
        .as_object()
        .ok_or_else(|| text("设置必须为 JSON 对象", "Settings must be a JSON object"))?;
    validate_for_save_with_home(document, home)?;
    check_memory_root_clear_of_specialists(root, document, home)?;
    let _guard = WRITE.lock().unwrap_or_else(|e| e.into_inner());
    let mut merged = fs::read(root.join(FILE))
        .ok()
        .and_then(|content| serde_json::from_slice::<Value>(&content).ok())
        .and_then(|saved| saved.as_object().cloned())
        .unwrap_or_default();
    // Derived from the file as it was: what this save adds is no sign of earlier use.
    let mut extensions = extensions::resolve(root, &Value::Object(merged.clone())).into_saved();
    // A broken saved limit must not block saving other keys; it falls back to the default.
    let saved_limit = merged.get("max_running").and_then(Value::as_u64);
    if !saved_limit.is_some_and(|limit| MAX_RUNNING.contains(&limit)) {
        merged.remove("max_running");
    }
    match merged.get("office_desk_limit").and_then(Value::as_u64) {
        Some(n) if OFFICE_DESK_LIMIT.contains(&n) => {}
        Some(n) if (*OFFICE_DESK_LIMIT.end() + 1..=LEGACY_OFFICE_DESK_LIMIT_MAX).contains(&n) => {
            merged.insert("office_desk_limit".into(), json!(*OFFICE_DESK_LIMIT.end()));
        }
        _ => {
            merged.remove("office_desk_limit");
        }
    }
    // The same for a broken saved account map.
    if account_limits(merged.get("account_concurrency")).is_err() {
        merged.remove("account_concurrency");
    }
    if memory_settings(merged.get("memory")).is_err() {
        merged.remove("memory");
    }
    if retention_days(merged.get("history_retention_days")).is_err() {
        merged.remove("history_retention_days");
    }
    let mut changes = given.clone();
    if let Some(Value::Object(patch)) = changes.remove("extensions") {
        extensions.extend(patch);
    }
    merged.extend(changes);
    // The retired scorer section (ADR-0149) goes with the next save.
    merged.remove("scorer");
    let known = validate(&Value::Object(merged.clone()))?;
    merged.extend(known.as_object().cloned().unwrap_or_default());
    merged.insert("extensions".into(), Value::Object(extensions));
    crate::data_files::write_atomic(root, FILE, &Value::Object(merged))
}

pub(crate) fn pick_dir(
    app: Option<&tauri::AppHandle>,
    method: &str,
    action: Option<&str>,
    can_create: bool,
) -> crate::response::Response {
    crate::response::action(method, action, || {
        let Some(app) = app else {
            return crate::response::Response::error(
                500,
                text("无法打开文件夹选择器", "Failed to open folder picker"),
            );
        };
        match crate::video_packs::picker::choose(app, can_create) {
            Ok(path) => crate::response::Response::json(
                &json!({"path": path.map(|path| path.display().to_string())}),
            ),
            Err(error) => crate::response::Response::error(500, &error),
        }
    })
}

#[cfg(test)]
pub(crate) fn request(
    root: &std::path::Path,
    method: &str,
    action: Option<&str>,
    body: &[u8],
) -> crate::response::Response {
    request_with_home(root, method, action, body, dirs::home_dir().as_deref())
}

pub(crate) fn request_with_home(
    root: &std::path::Path,
    method: &str,
    action: Option<&str>,
    body: &[u8],
    home: Option<&Path>,
) -> crate::response::Response {
    use crate::response::{Response, save, with_payload};

    if method == "GET" {
        return Response::json(&crate::settings::state(root));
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
        if crate::PREVIEW && payload.get("extensions").is_some() {
            return Response::error(
                403,
                text(
                    "预览版不能修改扩展",
                    "Preview builds cannot modify extensions",
                ),
            );
        }
        save(
            root,
            &payload,
            |doc| validate_for_save_with_home(doc, home),
            |root, doc| {
                // A save that may change the general memory root is a root change: it runs under
                // the Bot store lock (see `bots::store::writing`).
                let _roots = doc
                    .get("memory")
                    .is_some()
                    .then(crate::bots::store::writing);
                save_with_home(root, doc, home)
            },
        )
    })
}

#[cfg(test)]
mod tests;
