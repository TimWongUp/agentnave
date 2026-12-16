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
pub const DEFAULT_MAX_RUNNING: u64 = 8;
pub const MAX_SCORER_ALLOWED_DIRS: usize = 20;
const MAX_RUNNING: std::ops::RangeInclusive<u64> = 1..=32;
const ACCOUNT_CONCURRENCY: std::ops::RangeInclusive<u64> = 1..=10;
static WRITE: Mutex<()> = Mutex::new(());
/// Runs at once per account for a CLI that `account_concurrency` does not name (ADR-0127).
// Like the helper below, no tray view needs the effective limit yet; the tests pin it.
#[cfg_attr(not(test), allow(dead_code))]
pub const DEFAULT_ACCOUNT_CONCURRENCY: u64 = 5;

fn default_scorer() -> Value {
    json!({"default_source": null, "allowed_dirs": []})
}

fn default_memory() -> Value {
    json!({"root": null, "apps": {}})
}

pub fn defaults() -> Value {
    json!({
        "version": 1,
        "max_running": DEFAULT_MAX_RUNNING,
        "history_retention_days": null,
        "account_concurrency": {},
        "scorer": default_scorer(),
        "memory": default_memory(),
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

fn scorer_settings(value: Option<&Value>) -> Result<Value, String> {
    let Some(value) = value else {
        return Ok(default_scorer());
    };
    let object = value
        .as_object()
        .ok_or_else(|| "scorer 必须为 JSON 对象".to_string())?;
    let default_source = match object.get("default_source") {
        None | Some(Value::Null) => Value::Null,
        Some(Value::String(source)) if crate::decision_model::has_source(source) => {
            json!(source)
        }
        Some(_) => return Err("scorer.default_source 必须为 null 或在用的决策来源名".into()),
    };
    let allowed_dirs = match object.get("allowed_dirs") {
        None => Vec::new(),
        Some(Value::Array(items)) => {
            if items.len() > MAX_SCORER_ALLOWED_DIRS {
                return Err(format!(
                    "scorer.allowed_dirs 最多允许 {MAX_SCORER_ALLOWED_DIRS} 个目录"
                ));
            }
            let mut dirs = Vec::with_capacity(items.len());
            for item in items {
                let Some(dir) = item.as_str().filter(|dir| valid_dir_syntax(dir)) else {
                    return Err("scorer.allowed_dirs 每项都必须为绝对路径".into());
                };
                dirs.push(Value::String(dir.to_owned()));
            }
            dirs
        }
        Some(_) => return Err("scorer.allowed_dirs 必须为绝对路径数组".into()),
    };
    Ok(json!({
        "default_source": default_source,
        "allowed_dirs": allowed_dirs,
    }))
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

fn check_scorer_dirs_not_broad(scorer: &Value, home: Option<&Path>) -> Result<(), String> {
    let Some(dirs) = scorer.get("allowed_dirs").and_then(Value::as_array) else {
        return Ok(());
    };
    for item in dirs {
        if let Some(dir) = item.as_str()
            && too_broad_dir(dir, home)
        {
            return Err(
                "允许目录范围过大：不能使用根目录、主目录、主目录的上级目录、盘符根或 UNC 根"
                    .into(),
            );
        }
    }
    Ok(())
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
    let retention = match object.get("history_retention_days") {
        None | Some(Value::Null) => None,
        Some(value) => Some(
            value
                .as_u64()
                .filter(|days| matches!(days, 30 | 90 | 180))
                .ok_or("history_retention_days 必须为 null、30、90 或 180")?,
        ),
    };
    let account_concurrency = account_limits(object.get("account_concurrency"))?;
    let mut normalized = Map::new();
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
/// hold `antigravity_interactive` (retired in ADR-0136) or `claude_interactive` (retired in
/// ADR-0056); they are ignored like any unknown key.
pub fn validate(document: &Value) -> Result<Value, String> {
    let mut normalized = validate_core(document)?;
    let scorer = scorer_settings(document.get("scorer"))?;
    normalized.insert("scorer".into(), scorer);
    let memory = memory_settings(document.get("memory"))?;
    normalized.insert("memory".into(), memory);
    Ok(Value::Object(normalized))
}

/// Errors of the sections that are checked apart, so one broken section never invalidates the
/// rest of the file.
#[derive(Debug, Default)]
pub(crate) struct SectionErrors {
    pub scorer: Option<String>,
    pub memory: Option<String>,
}

/// Validates core settings strictly while isolating a broken `scorer` or `memory` block: an
/// invalid one falls back to its defaults and its error is returned separately.
pub(crate) fn validate_isolated(document: &Value) -> Result<(Value, SectionErrors), String> {
    let mut normalized = validate_core(document)?;
    let isolate = |checked: Result<Value, String>, default: fn() -> Value| match checked {
        Ok(value) => (value, None),
        Err(error) => (default(), Some(error)),
    };
    let (scorer, scorer_error) = isolate(scorer_settings(document.get("scorer")), default_scorer);
    let (memory, memory_error) = isolate(memory_settings(document.get("memory")), default_memory);
    normalized.insert("scorer".into(), scorer);
    normalized.insert("memory".into(), memory);
    let errors = SectionErrors {
        scorer: scorer_error,
        memory: memory_error,
    };
    Ok((Value::Object(normalized), errors))
}

fn validate_for_save_with_home(document: &Value, home: Option<&Path>) -> Result<Value, String> {
    let validated = validate(document)?;
    if document.get("scorer").is_some() {
        check_scorer_dirs_not_broad(&validated["scorer"], home)?;
    }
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
        .map(Some)
        .map_err(|error| format!("{FILE} 格式错误：{error}"))
}

/// The saved document; `None` when there is none yet. A broken `scorer` or `memory` falls back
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
    match read_parts(root) {
        Ok(Some((document, errors))) => json!({
            "settings": document,
            "saved": true,
            "error": null,
            "scorer_error": errors.scorer.map(|error| format!("{FILE} 格式错误：{error}")),
            "memory_error": errors.memory.map(|error| format!("{FILE} 格式错误：{error}")),
        }),
        Ok(None) => json!({
            "settings": defaults(),
            "saved": false,
            "error": null,
            "scorer_error": null,
            "memory_error": null,
        }),
        Err(error) => json!({
            "settings": defaults(),
            "saved": false,
            "error": error,
            "scorer_error": null,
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
    // The same for a broken saved account map or scorer object.
    if account_limits(merged.get("account_concurrency")).is_err() {
        merged.remove("account_concurrency");
    }
    if scorer_settings(merged.get("scorer")).is_err() {
        merged.remove("scorer");
    }
    if memory_settings(merged.get("memory")).is_err() {
        merged.remove("memory");
    }
    merged.extend(given.clone());
    let known = validate(&Value::Object(merged.clone()))?;
    merged.extend(known.as_object().cloned().unwrap_or_default());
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
