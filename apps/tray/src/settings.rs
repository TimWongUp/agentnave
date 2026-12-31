//! App settings shared with the service: `settings.json` in the data root.
//!
//! The service reads `max_running` and `account_concurrency` before each start, retention
//! before each cleanup pass, and `memory` (ADR-0152) for the memory root and per-host switches. The App also caps how many desks an office draws. Only the App writes
//! the file.

use std::fs;
use std::io::ErrorKind;
use std::path::{Component, Path, PathBuf};
use std::sync::Mutex;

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

fn default_memory() -> Value {
    json!({"root": null, "apps": {}})
}

fn normalized_extensions(value: Option<&Value>) -> Value {
    let mut map = value
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();
    let score = map.get("score").and_then(Value::as_bool).unwrap_or(false);
    map.insert("score".into(), Value::Bool(score));
    Value::Object(map)
}

fn legacy_score(root: &Path) -> Option<bool> {
    if crate::scores::has_history(root) {
        crate::decision_model::ready(root)
    } else {
        Some(false)
    }
}

fn legacy_extensions(root: &Path) -> Value {
    json!({"score": legacy_score(root).unwrap_or(false)})
}

/// An indeterminate migration or unreadable settings must not authorize Skill removal.
pub(crate) fn score_skill_ready(root: &Path) -> Option<bool> {
    match read_parts(root).ok()? {
        None => legacy_score(root),
        Some((_, errors)) if errors.pending_score => None,
        Some((doc, _)) if doc["extensions"]["score"] == true => crate::decision_model::ready(root),
        Some(_) => Some(false),
    }
}

pub(crate) fn extensions(root: &Path) -> Value {
    match read(root) {
        Ok(Some(doc)) => doc["extensions"].clone(),
        Ok(None) => legacy_extensions(root),
        Err(_) => normalized_extensions(None),
    }
}

pub fn defaults() -> Value {
    json!({
        "version": 1,
        "max_running": DEFAULT_MAX_RUNNING,
        "office_desk_limit": DEFAULT_OFFICE_DESK_LIMIT,
        "history_retention_days": null,
        "account_concurrency": {},
        "memory": default_memory(),
        "extensions": normalized_extensions(None),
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
        .ok_or_else(|| "account_concurrency 必须为对象，值为 null 或 1–10 的整数".into())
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
    let object = value
        .as_object()
        .ok_or_else(|| "memory 必须为 JSON 对象".to_string())?;
    let root = match object.get("root") {
        None | Some(Value::Null) => Value::Null,
        Some(Value::String(root)) if valid_dir_syntax(root) => json!(root),
        Some(_) => return Err("memory.root 必须为 null 或绝对路径".into()),
    };
    let apps = match object.get("apps") {
        None => Map::new(),
        Some(Value::Object(apps)) if apps.values().all(Value::is_boolean) => apps.clone(),
        Some(_) => return Err("memory.apps 必须为对象，值为 true 或 false".into()),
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
                format!(
                    "office_desk_limit 必须为 {}–{} 的整数",
                    OFFICE_DESK_LIMIT.start(),
                    OFFICE_DESK_LIMIT.end()
                )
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
                .ok_or("history_retention_days 必须为 null、30、90 或 180")?,
        ),
    };
    Ok(retention)
}

fn validate_core(document: &Value) -> Result<Map<String, Value>, String> {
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
    let retention = retention_days(object.get("history_retention_days"))?;
    let account_concurrency = account_limits(object.get("account_concurrency"))?;
    let mut normalized = Map::new();
    normalized.insert(
        "extensions".into(),
        normalized_extensions(object.get("extensions")),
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
#[derive(Debug, Default)]
pub(crate) struct SectionErrors {
    pub memory: Option<String>,
    pending_score: bool,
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
        pending_score: false,
    };
    Ok((Value::Object(normalized), errors))
}

fn validate_for_save_with_home(document: &Value, home: Option<&Path>) -> Result<Value, String> {
    if let Some(patch) = document.get("extensions") {
        let values = patch.as_object().ok_or("extensions 必须为对象")?;
        if values.get("score").is_some_and(|v| !v.is_boolean()) {
            return Err("extensions.score 必须为布尔值".into());
        }
    }
    let validated = validate(document)?;
    if let Some(root) = validated["memory"]["root"].as_str()
        && document.get("memory").is_some()
        && too_broad_dir(root, home)
    {
        return Err(
            "记忆根范围过大：不能使用根目录、主目录、主目录的上级目录、盘符根或 UNC 根".into(),
        );
    }
    Ok(validated)
}

fn read_parts(root: &Path) -> Result<Option<(Value, SectionErrors)>, String> {
    let content = match fs::read(root.join(FILE)) {
        Ok(content) => content,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(format!("无法读取 {FILE}：{error}")),
    };
    let document: Value =
        serde_json::from_slice(&content).map_err(|error| format!("{FILE} 损坏：{error}"))?;
    validate_isolated(&document)
        .map(|(mut validated, mut errors)| {
            if document.get("extensions").is_none() {
                let score = legacy_score(root);
                errors.pending_score = score.is_none();
                validated["extensions"]["score"] = json!(score.unwrap_or(false));
            }
            Some((validated, errors))
        })
        .map_err(|error| format!("{FILE} 格式错误：{error}"))
}

/// The saved document; `None` when there is none yet. A broken `memory` falls back
/// to defaults so it never invalidates `max_running`, retention, or per-account concurrency.
pub fn read(root: &Path) -> Result<Option<Value>, String> {
    read_parts(root).map(|opt| opt.map(|(document, _)| document))
}

/// Whether `settings.json` already contains a `"memory"` field on disk. Returns `Err` if the
/// existing file cannot be read or parsed as a JSON object (so startup never overwrites it).
pub(crate) fn has_raw_memory_section(root: &Path) -> Result<bool, String> {
    let content = match fs::read(root.join(FILE)) {
        Ok(content) => content,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(false),
        Err(error) => return Err(format!("无法读取 {FILE}：{error}")),
    };
    let document: Value =
        serde_json::from_slice(&content).map_err(|error| format!("{FILE} 损坏：{error}"))?;
    let object = document
        .as_object()
        .ok_or_else(|| format!("{FILE} 格式错误：设置必须为 JSON 对象"))?;
    Ok(object.contains_key("memory"))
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
    doc["extensions"] = legacy_extensions(root);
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
            "memory_error": errors.memory.map(|error| format!("{FILE} 格式错误：{error}")),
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
    let given = document.as_object().ok_or("设置必须为 JSON 对象")?;
    validate_for_save_with_home(document, home)?;
    check_memory_root_clear_of_specialists(root, document, home)?;
    let _guard = WRITE.lock().unwrap_or_else(|e| e.into_inner());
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
    let extension_patch = changes.remove("extensions");
    let patch = extension_patch.as_ref().and_then(Value::as_object);
    if !merged.contains_key("extensions") && !patch.is_some_and(|p| p.contains_key("score")) {
        if let Some(score) = legacy_score(root) {
            merged.insert("extensions".into(), json!({"score":score}));
        } else if patch.is_some_and(|p| !p.is_empty()) {
            return Err("暂时无法确定打分扩展状态".into());
        }
    }
    if let Some(values) = patch.filter(|p| !p.is_empty()) {
        let mut extensions = normalized_extensions(merged.get("extensions"));
        for (key, value) in values {
            extensions[key] = value.clone();
        }
        merged.insert("extensions".into(), extensions);
    }
    let pending = !merged.contains_key("extensions");
    merged.extend(changes);
    // The retired scorer section (ADR-0149) goes with the next save.
    merged.remove("scorer");
    let known = validate(&Value::Object(merged.clone()))?;
    merged.extend(known.as_object().cloned().unwrap_or_default());
    if pending {
        merged.remove("extensions");
    }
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
            return crate::response::Response::error(500, "无法打开文件夹选择器");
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
        return Response::error(405, "此路由只接受 GET 或 POST");
    }
    with_payload(action, body, |payload| {
        if crate::PREVIEW && payload.get("extensions").is_some() {
            return Response::error(403, "预览版不能修改扩展");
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
