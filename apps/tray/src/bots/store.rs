use super::{
    Access, BotConfig, BotRoomConfig, BotRoomsFile, BotsFile, Provider, RoomKind, STEWARD_BOT_ID,
    absolute, dir_key, dir_leaf, short, slug, team, trim, validate, validate_rooms,
};
use crate::accounts::Kind;
use crate::data_files::{create_private_dir, write_atomic};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::{ErrorKind, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::{Mutex, MutexGuard};

pub(crate) const BOTS_FILE: &str = "bots.json";
pub(crate) const ROOMS_FILE: &str = "bot-rooms.json";
const STEWARD_OFFERS_FILE: &str = "steward-offers.json";
const BOTS_ROOT_DIR: &str = ".agentnave-bots";
const SHARED_DIR: &str = "_shared";
pub(crate) const DEFAULT_PROFILE_LIMIT_BYTES: u32 = 4096;
const DEFAULT_DREAM_LOG_ENTRIES: usize = 30;
const DEFAULT_DREAM_LOG_BYTES: u64 = 12_288;
pub(crate) const DEFAULT_RECALL_LIMIT: usize = 20;
pub(crate) const MAX_RECALL_LIMIT: usize = 100;

pub(crate) const IMPORT_EXPORT_PROMPT: &str = "Export durable facts about me in these five Markdown sections. Use one fact per bullet in the form `- [YYYY-MM-DD] fact`. Use the date on record when available, and flag inferred or uncertain information.

## Instructions
Durable instructions I explicitly gave.
## Identity
Core identity and stable personal details.
## Career
Long-lived work and professional context.
## Projects
Ongoing projects and durable decisions.
## Preferences
Stable language, communication, and work preferences.

Omit credentials, payment card numbers, and any other secrets.";

static WRITING: Mutex<()> = Mutex::new(());

fn writing() -> MutexGuard<'static, ()> {
    WRITING.lock().unwrap_or_else(|poison| poison.into_inner())
}

#[derive(Debug, Clone)]
pub(crate) struct StoreError {
    pub status: u16,
    pub message: String,
}

impl StoreError {
    pub fn bad_request(message: impl Into<String>) -> Self {
        Self {
            status: 400,
            message: message.into(),
        }
    }

    pub fn not_found(message: impl Into<String>) -> Self {
        Self {
            status: 404,
            message: message.into(),
        }
    }

    pub fn conflict(message: impl Into<String>) -> Self {
        Self {
            status: 409,
            message: message.into(),
        }
    }

    pub fn internal(message: impl Into<String>) -> Self {
        Self {
            status: 500,
            message: message.into(),
        }
    }
}

pub(crate) fn default_bots_root() -> PathBuf {
    default_bots_root_in(&dirs::home_dir().unwrap_or_default())
}

pub(crate) fn default_bots_root_in(home: &Path) -> PathBuf {
    home.join(BOTS_ROOT_DIR)
}

pub(crate) fn shared_dir_for_bot(_bot: Option<&BotConfig>, home: &Path) -> PathBuf {
    default_bots_root_in(home).join(SHARED_DIR)
}

pub(crate) fn plain_entry(meta: &fs::Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if meta.file_attributes() & 0x400 != 0 {
            return false;
        }
    }
    !meta.is_symlink()
}

pub(crate) fn plain_dir(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok_and(|meta| meta.is_dir() && plain_entry(&meta))
}

pub(crate) fn plain_file(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok_and(|meta| meta.is_file() && plain_entry(&meta))
}

fn real(path: &Path) -> PathBuf {
    if cfg!(windows) {
        return path.to_owned();
    }
    fs::canonicalize(path).unwrap_or_else(|_| path.to_owned())
}

/// Platform-aware native OS path components for overlap & equality checks.
/// Canonicalizes the longest existing ancestor (resolving OS aliases like `/var` -> `/private/var`
/// and APFS/NTFS case spellings), preserves root components so `/` is never empty, and keeps
/// literal backslashes intact inside POSIX filenames.
fn physical_segments(path: &Path) -> Vec<String> {
    let mut existing = path.to_path_buf();
    let mut tail: Vec<std::ffi::OsString> = Vec::new();
    while !existing.exists() {
        let Some(name) = existing.file_name() else {
            break;
        };
        tail.push(name.to_os_string());
        let Some(parent) = existing.parent() else {
            break;
        };
        existing = parent.to_path_buf();
    }
    let base = fs::canonicalize(&existing).unwrap_or(existing);
    let mut full = base;
    for part in tail.into_iter().rev() {
        full.push(part);
    }
    let case_insensitive = cfg!(any(target_os = "macos", windows));
    let mut out = Vec::new();
    for comp in full.components() {
        match comp {
            Component::Prefix(prefix) => {
                let raw = prefix.as_os_str().to_string_lossy();
                let stripped = raw.strip_prefix(r"\\?\").unwrap_or(&raw);
                out.push(stripped.to_lowercase());
            }
            Component::RootDir => out.push("/".to_owned()),
            Component::Normal(part) => {
                let s = part.to_string_lossy();
                out.push(if case_insensitive {
                    s.to_lowercase()
                } else {
                    s.into_owned()
                });
            }
            Component::CurDir | Component::ParentDir => {}
        }
    }
    out
}

pub(crate) fn dirs_overlap(a: &Path, b: &Path) -> bool {
    let sa = physical_segments(a);
    let sb = physical_segments(b);
    if sa.is_empty() || sb.is_empty() {
        return false;
    }
    sa.starts_with(&sb) || sb.starts_with(&sa)
}

pub(crate) fn dirs_same(a: &Path, b: &Path) -> bool {
    if !a.is_absolute() || !b.is_absolute() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if let (Ok(ma), Ok(mb)) = (fs::symlink_metadata(a), fs::symlink_metadata(b)) {
            if !plain_entry(&ma) || !plain_entry(&mb) {
                return false;
            }
            return ma.dev() == mb.dev() && ma.ino() == mb.ino();
        }
    }
    #[cfg(windows)]
    {
        if let (Ok(ma), Ok(mb)) = (fs::symlink_metadata(a), fs::symlink_metadata(b)) {
            if !plain_entry(&ma) || !plain_entry(&mb) {
                return false;
            }
            // `fs::canonicalize` uses `GetFinalPathNameByHandleW`, returning the exact NTFS
            // canonical spelling: identical for case-aliases in case-insensitive dirs, and
            // distinct for sibling dirs in case-sensitive NTFS dirs.
            if let (Ok(ca), Ok(cb)) = (fs::canonicalize(a), fs::canonicalize(b)) {
                return ca == cb;
            }
        }
    }
    let sa = physical_segments(a);
    let sb = physical_segments(b);
    !sa.is_empty() && sa == sb
}

fn check_no_escaping_symlinks(path: &Path, home: &Path) -> Result<(), String> {
    if let Ok(meta) = fs::symlink_metadata(path)
        && (!plain_entry(&meta) || !meta.is_dir())
    {
        return Err("Bot 目录不能是符号链接或非目录".into());
    }
    let bots_root = default_bots_root_in(home);
    if path.starts_with(&bots_root)
        && let Ok(meta) = fs::symlink_metadata(&bots_root)
        && (!plain_entry(&meta) || !meta.is_dir())
    {
        return Err("默认 Bot 根目录不能是符号链接".into());
    }
    if path.starts_with(home) {
        for ancestor in path.ancestors() {
            if ancestor == home {
                break;
            }
            if let Ok(meta) = fs::symlink_metadata(ancestor)
                && (!plain_entry(&meta) || !meta.is_dir())
            {
                return Err("Bot 路径经过符号链接，请改用真实目录".into());
            }
        }
        return Ok(());
    }
    // Outside `home`: inspect existing ancestors below top-level OS symlinks (e.g. macOS `/var` -> `/private/var`).
    let total = path.components().count();
    for ancestor in path.ancestors() {
        let depth = ancestor.components().count();
        if depth <= 2 && cfg!(unix) {
            break;
        }
        if depth < total
            && let Ok(meta) = fs::symlink_metadata(ancestor)
            && (!plain_entry(&meta) || !meta.is_dir())
        {
            return Err("Bot 路径经过符号链接，请改用真实目录".into());
        }
    }
    Ok(())
}

pub(crate) fn safe_bot_dir(dir: &Path, home: &Path) -> Result<(), String> {
    let raw = dir.to_string_lossy();
    if !dir.is_absolute() || !absolute(&raw) {
        return Err("Bot 目录必须是当前平台的绝对路径且不含 `.` / `..`".into());
    }
    if dir.parent().is_none() || dir.file_name().is_none() {
        return Err("Bot 目录不能是文件系统根目录".into());
    }
    if dir
        .components()
        .any(|c| matches!(c, Component::CurDir | Component::ParentDir))
    {
        return Err("Bot 目录不能包含 `.` 或 `..`".into());
    }
    if dir_leaf(&raw).eq_ignore_ascii_case(SHARED_DIR) {
        return Err("Bot 目录不能使用保留名称 `_shared`".into());
    }
    let shared_dir = default_bots_root_in(home).join(SHARED_DIR);
    if dirs_overlap(dir, &shared_dir) {
        return Err("Bot 目录不能与全局共享记忆目录 `_shared` 重叠".into());
    }
    check_no_escaping_symlinks(dir, home)
}

fn safe_relative_parts(parts: &[&str]) -> Result<(), String> {
    for part in parts {
        if part.is_empty()
            || part.contains('\0')
            || part.starts_with('/')
            || part.starts_with('\\')
            || super::is_windows_drive(part)
        {
            return Err("记忆路径必须是相对路径".into());
        }
        if part
            .split(['/', '\\'])
            .any(|seg| seg.is_empty() || matches!(seg, "." | ".."))
        {
            return Err("记忆路径不能包含 `.`、`..` 或空段".into());
        }
    }
    Ok(())
}

pub(crate) fn resolve_within_dir(base: &Path, parts: &[&str]) -> Result<PathBuf, String> {
    safe_relative_parts(parts)?;
    if !plain_dir(base) {
        return Err("Bot 目录不存在或为符号链接".into());
    }
    let mut cur = base.to_path_buf();
    for (idx, part) in parts.iter().enumerate() {
        for seg in part.split(['/', '\\']) {
            cur.push(seg);
            if let Ok(meta) = fs::symlink_metadata(&cur) {
                if !plain_entry(&meta) {
                    return Err("记忆路径包含符号链接".into());
                }
                if idx + 1 < parts.len() && !meta.is_dir() {
                    return Err("记忆目录路径无效".into());
                }
            }
        }
    }
    if cur.exists() {
        let base_real = real(base);
        let cur_real = real(&cur);
        if !cur_real.starts_with(&base_real) {
            return Err("记忆路径越界".into());
        }
    }
    Ok(cur)
}

pub(crate) fn read_bots(root: &Path) -> Result<BotsFile, StoreError> {
    let content = match fs::read_to_string(root.join(BOTS_FILE)) {
        Ok(text) => text,
        Err(err) if err.kind() == ErrorKind::NotFound => {
            return Ok(BotsFile {
                version: 1,
                steward_enabled: true,
                bots: Vec::new(),
            });
        }
        Err(err) => return Err(StoreError::conflict(format!("无法读取 {BOTS_FILE}：{err}"))),
    };
    validate(&content)
        .map_err(|err| StoreError::conflict(format!("{BOTS_FILE} 格式错误：{err}")))?;
    serde_json::from_str(&content)
        .map_err(|err| StoreError::conflict(format!("{BOTS_FILE} 损坏：{err}")))
}

pub(crate) fn read_rooms(root: &Path) -> Result<BotRoomsFile, StoreError> {
    let content = match fs::read_to_string(root.join(ROOMS_FILE)) {
        Ok(text) => text,
        Err(err) if err.kind() == ErrorKind::NotFound => {
            return Ok(BotRoomsFile {
                version: 1,
                rooms: Vec::new(),
            });
        }
        Err(err) => {
            return Err(StoreError::conflict(format!(
                "无法读取 {ROOMS_FILE}：{err}"
            )));
        }
    };
    validate_rooms(&content)
        .map_err(|err| StoreError::conflict(format!("{ROOMS_FILE} 格式错误：{err}")))?;
    serde_json::from_str(&content)
        .map_err(|err| StoreError::conflict(format!("{ROOMS_FILE} 损坏：{err}")))
}

fn save_bots_doc(root: &Path, doc: &BotsFile) -> Result<(), StoreError> {
    let value = serde_json::to_value(doc)
        .map_err(|err| StoreError::internal(format!("序列化 {BOTS_FILE} 失败：{err}")))?;
    let raw = serde_json::to_string_pretty(&value)
        .map_err(|err| StoreError::internal(format!("序列化 {BOTS_FILE} 失败：{err}")))?;
    validate(&raw).map_err(StoreError::bad_request)?;
    write_atomic(root, BOTS_FILE, &value).map_err(StoreError::internal)
}

fn validate_rooms_doc(doc: &BotRoomsFile) -> Result<Value, StoreError> {
    let value = serde_json::to_value(doc)
        .map_err(|err| StoreError::internal(format!("序列化 {ROOMS_FILE} 失败：{err}")))?;
    let raw = serde_json::to_string_pretty(&value)
        .map_err(|err| StoreError::internal(format!("序列化 {ROOMS_FILE} 失败：{err}")))?;
    validate_rooms(&raw).map_err(StoreError::bad_request)?;
    Ok(value)
}

fn save_rooms_doc(root: &Path, doc: &BotRoomsFile) -> Result<(), StoreError> {
    let value = validate_rooms_doc(doc)?;
    write_atomic(root, ROOMS_FILE, &value).map_err(StoreError::internal)
}

fn write_persona(dir: &Path, filename: &str, text: &str) -> Result<(), StoreError> {
    if !plain_dir(dir) {
        return Err(StoreError::bad_request("Bot 目录不存在或为符号链接"));
    }
    let target = resolve_within_dir(dir, &[filename]).map_err(StoreError::bad_request)?;
    if let Ok(meta) = fs::symlink_metadata(&target)
        && (!plain_entry(&meta) || !meta.is_file())
    {
        return Err(StoreError::bad_request("人设文件不能是符号链接或目录"));
    }
    let write = || -> Result<(), Box<dyn std::error::Error>> {
        let mut tmp = tempfile::NamedTempFile::new_in(dir)?;
        tmp.write_all(text.as_bytes())?;
        tmp.as_file().sync_all()?;
        tmp.persist(&target)?;
        Ok(())
    };
    write().map_err(|err| StoreError::internal(format!("无法写入 {filename}：{err}")))
}

fn read_persona(dir: &Path, filename: &str) -> String {
    let Ok(path) = resolve_within_dir(dir, &[filename]) else {
        return String::new();
    };
    if !plain_file(&path) {
        return String::new();
    }
    fs::read_to_string(path).unwrap_or_default()
}

fn read_regular_bytes(base: &Path, parts: &[&str]) -> Option<Vec<u8>> {
    let path = resolve_within_dir(base, parts).ok()?;
    if !plain_file(&path) {
        return None;
    }
    fs::read(path).ok()
}

pub(crate) fn sha256_hex(bytes: &[u8]) -> String {
    let digest = Sha256::digest(bytes);
    digest.iter().map(|b| format!("{b:02x}")).collect()
}

pub(crate) fn profile_fingerprint(target_dir: &Path) -> String {
    let bytes = read_regular_bytes(target_dir, &["PROFILE.md"]).unwrap_or_default();
    sha256_hex(&bytes)
}

fn log_paths(base: &Path) -> Vec<PathBuf> {
    let Ok(logs_dir) = resolve_within_dir(base, &["logs"]) else {
        return Vec::new();
    };
    if !plain_dir(&logs_dir) {
        return Vec::new();
    }
    let mut paths = Vec::new();
    let Ok(entries) = fs::read_dir(&logs_dir) else {
        return paths;
    };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(name_str) = name.to_str() else {
            continue;
        };
        if !name_str.ends_with(".md") {
            continue;
        }
        if let Ok(resolved) = resolve_within_dir(base, &["logs", name_str])
            && plain_file(&resolved)
        {
            paths.push(resolved);
        }
    }
    paths.sort();
    paths
}

pub(crate) fn parse_fact_line(line: &str) -> Option<(String, String, String)> {
    let line = line.trim_end_matches(['\r', '\n']);
    let rest = line.strip_prefix("- [")?;
    let (date, rest) = rest.split_at_checked(10)?;
    let date_bytes = date.as_bytes();
    if !(date_bytes[0..4].iter().all(u8::is_ascii_digit)
        && date_bytes[4] == b'-'
        && date_bytes[5..7].iter().all(u8::is_ascii_digit)
        && date_bytes[7] == b'-'
        && date_bytes[8..10].iter().all(u8::is_ascii_digit))
    {
        return None;
    }
    let rest = rest.strip_prefix("] [")?;
    let (fact_id, rest) = rest.split_once("] ")?;
    let id_suffix = fact_id.strip_prefix("f-")?;
    if id_suffix.len() != 8
        || !id_suffix
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return None;
    }
    if rest.is_empty() {
        return None;
    }
    Some((date.to_owned(), fact_id.to_owned(), rest.to_owned()))
}

fn read_log_facts(target_dir: &Path) -> (Vec<Value>, bool) {
    let paths = log_paths(target_dir);
    let mut total_bytes: u64 = 0;
    let mut facts = Vec::new();
    for path in paths {
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if !plain_entry(&meta) || !meta.is_file() {
            continue;
        }
        total_bytes = total_bytes.saturating_add(meta.len());
        let Ok(content) = fs::read_to_string(&path) else {
            continue;
        };
        let file_str = path.display().to_string();
        for line in content.lines() {
            if let Some((date, fact_id, text)) = parse_fact_line(line) {
                facts.push(json!({
                    "date": date,
                    "fact_id": fact_id,
                    "text": text,
                    "file": file_str,
                }));
            }
        }
    }
    let dream_needed =
        total_bytes >= DEFAULT_DREAM_LOG_BYTES || facts.len() >= DEFAULT_DREAM_LOG_ENTRIES;
    (facts, dream_needed)
}

fn read_pending(target_dir: &Path) -> Vec<Value> {
    let Some(bytes) = read_regular_bytes(target_dir, &["pending.json"]) else {
        return Vec::new();
    };
    let Ok(Value::Array(items)) = serde_json::from_slice::<Value>(&bytes) else {
        return Vec::new();
    };
    items
        .into_iter()
        .filter(|item| item["status"] == "pending")
        .collect()
}

fn read_updates(target_dir: &Path) -> Vec<Value> {
    let Some(bytes) = read_regular_bytes(target_dir, &["updates.json"]) else {
        return Vec::new();
    };
    let Ok(Value::Array(items)) = serde_json::from_slice::<Value>(&bytes) else {
        return Vec::new();
    };
    items.into_iter().filter(Value::is_object).collect()
}

pub(crate) fn bot_view(bot: &BotConfig) -> Value {
    let dir = Path::new(&bot.dir);
    let dir_exists = plain_dir(dir);
    let persona_filename = bot.provider.persona_filename();
    let persona_text = read_persona(dir, persona_filename);
    let pending_count = read_pending(dir).len();
    let (_, dream_needed) = read_log_facts(dir);
    json!({
        "id": bot.id,
        "name": bot.name,
        "description": bot.description,
        "provider": bot.provider.as_str(),
        "account": bot.account,
        "model": bot.model,
        "effort": bot.effort,
        "dir": bot.dir,
        "profile_limit_bytes": bot.profile_limit_bytes,
        "log_window_bytes": bot.log_window_bytes,
        "references": bot.references,
        "team": bot.team,
        "persona_filename": persona_filename,
        "persona_text": persona_text,
        "dir_exists": dir_exists,
        "pending_count": pending_count,
        "dream_needed": dream_needed,
    })
}

pub(crate) fn room_view(room: &BotRoomConfig, conversation_id: Option<&str>) -> Value {
    json!({
        "id": room.id,
        "kind": room.kind.as_str(),
        "title": room.title,
        "bots": room.bots,
        "lead_bot": room.lead_bot,
        "cwd": room.cwd,
        "access": room.access.as_str(),
        "conversation_id": conversation_id,
    })
}

fn seat_matches_room_config(
    seat: &Value,
    room: &BotRoomConfig,
    bot: &BotConfig,
    expected_cwd: &Path,
) -> bool {
    if seat["room_id"].as_str() != Some(room.id.as_str()) {
        return false;
    }
    let seat_access = seat["access"].as_str().unwrap_or("read");
    if seat_access != room.access.as_str() {
        return false;
    }
    if seat["provider"].as_str() != Some(bot.provider.as_str()) {
        return false;
    }
    if seat["account"].as_str() != Some(bot.account.as_str()) {
        return false;
    }
    let seat_cwd = seat["cwd"].as_str().unwrap_or_default();
    if !dirs_same(Path::new(seat_cwd), expected_cwd) {
        return false;
    }
    let seat_bot_dir = seat["bot_dir"].as_str().unwrap_or_default();
    if !dirs_same(Path::new(seat_bot_dir), Path::new(&bot.dir)) {
        return false;
    }
    let opts = seat.get("provider_options").and_then(Value::as_object);
    let model = opts.and_then(|o| o.get("model")).and_then(Value::as_str);
    if model != Some(bot.model.as_str()) {
        return false;
    }
    // Python `_bot_provider_options` stores the reasoning level under `"effort"` for all providers.
    let seat_effort = opts.and_then(|o| o.get("effort")).and_then(Value::as_str);
    seat_effort == bot.effort.as_deref()
}

fn conversation_matches_room(
    seats: &[Value],
    room: &BotRoomConfig,
    bots_by_id: &HashMap<&str, &BotConfig>,
) -> bool {
    if seats.len() != room.bots.len() {
        return false;
    }
    let Some(first_bot) = room.bots.first().and_then(|id| bots_by_id.get(id.as_str())) else {
        return false;
    };
    let expected_cwd = Path::new(room.cwd.as_deref().unwrap_or(first_bot.dir.as_str()));
    let mut seen = HashSet::new();
    for seat in seats {
        let Some(seat_id) = seat["id"].as_str() else {
            return false;
        };
        if !seen.insert(seat_id) {
            return false;
        }
        let Some(bot) = bots_by_id.get(seat_id) else {
            return false;
        };
        if !seat_matches_room_config(seat, room, bot, expected_cwd) {
            return false;
        }
    }
    room.bots.iter().all(|id| seen.contains(id.as_str()))
}

/// Best-effort lookup of the latest `conversation_id` per `room_id` from `agentnave.db` whose saved
/// seats still match the room's and bots' current configuration.
pub(crate) fn room_conversations(
    root: &Path,
    rooms: &[BotRoomConfig],
    bots: &[BotConfig],
) -> HashMap<String, String> {
    let mut map = HashMap::new();
    let Ok(Some(conn)) = crate::db::read(root) else {
        return map;
    };
    let Ok(mut stmt) = conn.prepare(
        "SELECT id, seats FROM conversations WHERE host = 'bot-room' ORDER BY created DESC, rowid DESC",
    ) else {
        return map;
    };
    let Ok(rows) = stmt.query_map([], |row| {
        Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
    }) else {
        return map;
    };
    let rooms_by_id: HashMap<&str, &BotRoomConfig> =
        rooms.iter().map(|r| (r.id.as_str(), r)).collect();
    let bots_by_id: HashMap<&str, &BotConfig> = bots.iter().map(|b| (b.id.as_str(), b)).collect();
    for row in rows.flatten() {
        let (conv_id, seats_raw) = row;
        let Ok(seats) = serde_json::from_str::<Vec<Value>>(&seats_raw) else {
            continue;
        };
        let Some(room_id) = seats
            .first()
            .and_then(|s| s["room_id"].as_str())
            .filter(|id| !id.is_empty())
        else {
            continue;
        };
        if map.contains_key(room_id) {
            continue;
        }
        if let Some(room) = rooms_by_id.get(room_id)
            && conversation_matches_room(&seats, room, &bots_by_id)
        {
            map.insert(room_id.to_owned(), conv_id);
        }
    }
    map
}

pub(crate) fn models_by_provider_from_detected(detected: &Value) -> Value {
    let mut map = Map::new();
    for provider in ["claude", "codex", "antigravity"] {
        let models = detected[provider]["models"]
            .as_array()
            .cloned()
            .unwrap_or_default();
        map.insert(provider.to_owned(), Value::Array(models));
    }
    Value::Object(map)
}

fn read_created_offers(root: &Path) -> HashMap<String, String> {
    let Ok(content) = fs::read_to_string(root.join(STEWARD_OFFERS_FILE)) else {
        return HashMap::new();
    };
    let Ok(Value::Object(map)) = serde_json::from_str::<Value>(&content) else {
        return HashMap::new();
    };
    map.into_iter()
        .filter_map(|(k, v)| v.as_str().map(|s| (k, s.to_owned())))
        .collect()
}

fn save_created_offers(root: &Path, offers: &HashMap<String, String>) -> Result<(), StoreError> {
    let value = serde_json::to_value(offers)
        .map_err(|err| StoreError::internal(format!("序列化 {STEWARD_OFFERS_FILE} 失败：{err}")))?;
    write_atomic(root, STEWARD_OFFERS_FILE, &value).map_err(StoreError::internal)
}

pub(crate) fn set_steward_enabled(root: &Path, enabled: bool) -> Result<bool, StoreError> {
    let _guard = writing();
    let mut file = read_bots(root)?;
    file.steward_enabled = enabled;
    save_bots_doc(root, &file)?;
    Ok(enabled)
}

pub(crate) fn list_state_with(root: &Path, home: &Path, models_by_provider: Value) -> Value {
    let (bots_list, steward_enabled, bots_error) = match read_bots(root) {
        Ok(file) => (file.bots, file.steward_enabled, Value::Null),
        Err(err) => (Vec::new(), true, json!(err.message)),
    };
    let (rooms_list, rooms_error) = match read_rooms(root) {
        Ok(file) => (file.rooms, Value::Null),
        Err(err) => (Vec::new(), json!(err.message)),
    };
    let clean_accounts: Vec<Value> = crate::accounts::read(root)
        .unwrap_or_default()
        .into_iter()
        .filter(|account| account.kind == Kind::Clean)
        .map(|account| {
            json!({
                "id": account.id,
                "provider": account.provider,
                "label": account.label,
                "dir": account.dir.display().to_string(),
            })
        })
        .collect();
    let bots: Vec<Value> = bots_list.iter().map(bot_view).collect();
    let shared_dir = default_bots_root_in(home).join(SHARED_DIR);
    let shared_pending_count = read_pending(&shared_dir).len();
    let (_, shared_dream_needed) = read_log_facts(&shared_dir);
    let conv_map = room_conversations(root, &rooms_list, &bots_list);
    let rooms: Vec<Value> = rooms_list
        .iter()
        .map(|room| room_view(room, conv_map.get(&room.id).map(String::as_str)))
        .collect();
    let created_offers = read_created_offers(root);
    json!({
        "preview": crate::PREVIEW,
        "default_bots_root": default_bots_root_in(home).display().to_string(),
        "steward_enabled": steward_enabled,
        "created_offers": created_offers,
        "bots_error": bots_error,
        "rooms_error": rooms_error,
        "clean_accounts": clean_accounts,
        "models_by_provider": models_by_provider,
        "bots": bots,
        "shared_pending_count": shared_pending_count,
        "shared_dream_needed": shared_dream_needed,
        "rooms": rooms,
        "available_seats": team::available_seats(root),
    })
}

pub(crate) fn list_state(root: &Path, home: &Path) -> Value {
    let detected = crate::detect::detected(false, crate::members::codex_source);
    let models = models_by_provider_from_detected(&detected);
    list_state_with(root, home, models)
}

fn opt_nonblank_string(value: &Value, key: &str) -> Result<Option<String>, StoreError> {
    match value.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(text)) => {
            let trimmed = trim(text);
            Ok((!trimmed.is_empty()).then(|| trimmed.to_owned()))
        }
        Some(_) => Err(StoreError::bad_request(format!("{key} 必须为字符串"))),
    }
}

fn opt_u32(value: &Value, key: &str) -> Result<Option<u32>, StoreError> {
    match value.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(raw) => {
            let num = raw
                .as_u64()
                .and_then(|v| u32::try_from(v).ok())
                .ok_or_else(|| StoreError::bad_request(format!("{key} 必须为整数")))?;
            if !(512..=65_536).contains(&num) {
                return Err(StoreError::bad_request(format!(
                    "{key} 必须在 512–65536 字节之间"
                )));
            }
            Ok(Some(num))
        }
    }
}

pub(crate) fn save_bot(root: &Path, home: &Path, payload: &Value) -> Result<Value, StoreError> {
    let original_id = opt_nonblank_string(payload, "original_id")?;
    let setup_steward = payload["setup_steward"].as_bool().unwrap_or(false);
    let offer_id = opt_nonblank_string(payload, "offer_id")?;
    let id = payload["id"]
        .as_str()
        .map(trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| StoreError::bad_request("请填写 Bot ID"))?
        .to_owned();
    let is_steward = id == STEWARD_BOT_ID;
    if is_steward {
        if original_id.as_deref() != Some(STEWARD_BOT_ID) && !setup_steward {
            return Err(StoreError::bad_request(
                "Bot ID `steward` 为内置总管保留词，不能用于普通新建",
            ));
        }
    } else {
        if original_id.as_deref() == Some(STEWARD_BOT_ID) {
            return Err(StoreError::bad_request("内置总管的 ID 不能修改"));
        }
        if !slug(&id) {
            return Err(StoreError::bad_request(
                "Bot ID 须为 1–64 位小写字母、数字、`-` 或 `_`，且不能使用保留词",
            ));
        }
    }
    let name = opt_nonblank_string(payload, "name")?;
    let description = payload["description"]
        .as_str()
        .map(trim)
        .filter(|s| short(s, 200))
        .ok_or_else(|| StoreError::bad_request("Bot 简介需为 1–200 个字符"))?
        .to_owned();
    let provider: Provider = serde_json::from_value(payload["provider"].clone())
        .map_err(|_| StoreError::bad_request("provider 仅支持 claude、codex 或 antigravity"))?;
    if cfg!(windows) && provider == Provider::Antigravity {
        return Err(StoreError::bad_request(
            "Windows 暂不支持 Antigravity 干净账号",
        ));
    }
    let account_id = payload["account"]
        .as_str()
        .map(trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| StoreError::bad_request("Bot 必须选择干净账号"))?
        .to_owned();
    let model = payload["model"]
        .as_str()
        .map(trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| StoreError::bad_request("Bot 必须选择模型"))?
        .to_owned();
    let effort = opt_nonblank_string(payload, "effort")?;
    let profile_limit_bytes = opt_u32(payload, "profile_limit_bytes")?;
    let log_window_bytes = opt_u32(payload, "log_window_bytes")?;
    let references = match payload.get("references") {
        None | Some(Value::Null) => Vec::new(),
        Some(Value::Array(items)) => {
            let mut list = Vec::with_capacity(items.len());
            for item in items {
                let text = item
                    .as_str()
                    .map(trim)
                    .filter(|s| !s.is_empty())
                    .ok_or_else(|| StoreError::bad_request("references 每项须为非空字符串"))?;
                list.push(text.to_owned());
            }
            if list.len() > 32 {
                return Err(StoreError::bad_request("references 最多 32 条"));
            }
            list
        }
        Some(_) => return Err(StoreError::bad_request("references 必须为数组")),
    };
    let persona_text = match payload.get("persona_text") {
        None | Some(Value::Null) => None,
        Some(Value::String(text)) => Some(text.as_str()),
        Some(_) => return Err(StoreError::bad_request("persona_text 必须为字符串")),
    };
    let members = team::parse(payload)?;
    if is_steward && !members.is_empty() {
        return Err(StoreError::bad_request(
            "总管自动使用全员名单，不能手动配置团队",
        ));
    }

    let accounts = crate::accounts::read(root).map_err(StoreError::conflict)?;
    let valid_account = accounts.iter().any(|acc| {
        acc.id == account_id && acc.provider == provider.as_str() && acc.kind == Kind::Clean
    });
    if !valid_account {
        return Err(StoreError::bad_request(format!(
            "账号 `{account_id}` 必须是 {} 的已登记干净账号",
            provider.as_str()
        )));
    }

    let _guard = writing();
    let mut created_offers = if offer_id.is_some() {
        Some(read_created_offers(root))
    } else {
        None
    };
    if let (Some(oid), Some(offers)) = (offer_id.as_deref(), created_offers.as_ref())
        && offers.contains_key(oid)
    {
        return Err(StoreError::conflict(
            "该提议已创建过 Bot，同一提议只能创建一次",
        ));
    }
    let mut file = read_bots(root)?;
    let existing_pos = match original_id.as_deref() {
        Some(orig) => {
            let pos = file
                .bots
                .iter()
                .position(|b| b.id == orig)
                .ok_or_else(|| StoreError::not_found(format!("找不到 Bot `{orig}`")))?;
            if orig != id && file.bots.iter().any(|b| b.id == id) {
                return Err(StoreError::conflict(format!("Bot `{id}` 已存在")));
            }
            Some(pos)
        }
        None => {
            if file.bots.iter().any(|b| b.id == id) {
                return Err(StoreError::conflict(format!("Bot `{id}` 已存在")));
            }
            None
        }
    };

    let dir = match opt_nonblank_string(payload, "dir")? {
        Some(custom) => custom,
        None => match existing_pos {
            Some(pos) => file.bots[pos].dir.clone(),
            None => default_bots_root_in(home).join(&id).display().to_string(),
        },
    };
    let dir_path = Path::new(&dir);
    safe_bot_dir(dir_path, home).map_err(StoreError::bad_request)?;
    let new_dir_key = dir_key(&dir);
    for (idx, other) in file.bots.iter().enumerate() {
        if existing_pos != Some(idx)
            && (dir_key(&other.dir) == new_dir_key || dirs_overlap(dir_path, Path::new(&other.dir)))
        {
            return Err(StoreError::bad_request(format!(
                "目录 `{dir}` 与 Bot `{}` 的目录相同或存在嵌套重叠",
                other.id
            )));
        }
    }
    let own: Vec<&str> = [Some(id.as_str()), original_id.as_deref()]
        .into_iter()
        .flatten()
        .collect();
    team::check(&members, &own, &file.bots, &team::available_seats(root))?;
    // Validate updated `bot-rooms.json` before modifying `bots.json` when renaming a Bot.
    let mut renamed_rooms: Option<BotRoomsFile> = None;
    if let Some(orig) = original_id.as_deref()
        && orig != id
    {
        let mut rooms_doc = read_rooms(root)?;
        let mut changed = false;
        for room in &mut rooms_doc.rooms {
            for member in &mut room.bots {
                if member == orig {
                    *member = id.clone();
                    changed = true;
                }
            }
            if room.lead_bot.as_deref() == Some(orig) {
                room.lead_bot = Some(id.clone());
                changed = true;
            }
        }
        if changed {
            validate_rooms_doc(&rooms_doc)?;
            renamed_rooms = Some(rooms_doc);
        }
    }

    create_private_dir(dir_path)
        .map_err(|err| StoreError::internal(format!("无法创建 Bot 目录：{err}")))?;
    if !plain_dir(dir_path) {
        return Err(StoreError::bad_request("Bot 目录不是安全普通目录"));
    }
    // Re-check overlap after directory creation resolves the real filesystem identity.
    for (idx, other) in file.bots.iter().enumerate() {
        if existing_pos != Some(idx) && dirs_overlap(dir_path, Path::new(&other.dir)) {
            return Err(StoreError::bad_request(format!(
                "目录 `{dir}` 与 Bot `{}` 的目录相同或存在嵌套重叠",
                other.id
            )));
        }
    }
    if let Some(text) = persona_text {
        write_persona(dir_path, provider.persona_filename(), text)?;
    }

    let previous_bots = file.clone();
    let bot = BotConfig {
        id: id.clone(),
        name,
        description,
        provider,
        account: account_id,
        model,
        effort,
        dir: dir.clone(),
        profile_limit_bytes,
        log_window_bytes,
        references,
        team: members,
    };
    match existing_pos {
        Some(pos) => file.bots[pos] = bot.clone(),
        None => file.bots.push(bot.clone()),
    }
    // Other bots' teams follow a rename in the same write as the bot itself.
    if let Some(orig) = original_id.as_deref()
        && orig != id
    {
        team::rename(&mut file.bots, orig, &id);
    }
    save_bots_doc(root, &file)?;

    if let Some(rooms_doc) = renamed_rooms
        && let Err(err) = save_rooms_doc(root, &rooms_doc)
    {
        if let Err(rb) = save_bots_doc(root, &previous_bots) {
            return Err(StoreError::internal(format!(
                "{}（且回滚 {BOTS_FILE} 失败：{}）",
                err.message, rb.message
            )));
        }
        return Err(err);
    }

    if let (Some(oid), Some(mut offers)) = (offer_id, created_offers.take()) {
        offers.insert(oid, id.clone());
        save_created_offers(root, &offers)?;
    }

    Ok(bot_view(&bot))
}

fn deletable_bot_dir(bot_dir: &Path, home: &Path, remaining_bots: &[BotConfig]) -> Option<PathBuf> {
    let bots_root = default_bots_root_in(home);
    if !plain_dir(&bots_root) || !plain_dir(bot_dir) {
        return None;
    }
    let parent = bot_dir.parent()?;
    if !dirs_same(parent, &bots_root) {
        return None;
    }
    let name = bot_dir.file_name()?;
    if name.to_string_lossy().eq_ignore_ascii_case(SHARED_DIR) {
        return None;
    }
    let expected = bots_root.join(name);
    if !plain_dir(&expected) {
        return None;
    }
    if !dirs_same(bot_dir, &expected) || !dirs_same(&expected, &real(&bots_root).join(name)) {
        return None;
    }
    let shared_dir = bots_root.join(SHARED_DIR);
    if dirs_overlap(bot_dir, &shared_dir) {
        return None;
    }
    if remaining_bots
        .iter()
        .any(|other| dirs_overlap(bot_dir, Path::new(&other.dir)))
    {
        return None;
    }
    // Return the exact verified `bot_dir` path rather than an independently joined spelling.
    Some(bot_dir.to_path_buf())
}

pub(crate) fn delete_bot(
    root: &Path,
    home: &Path,
    id: &str,
    remove_dir: bool,
) -> Result<bool, StoreError> {
    let id = trim(id);
    if id.is_empty() {
        return Err(StoreError::bad_request("缺少 Bot ID"));
    }
    if id == STEWARD_BOT_ID {
        return Err(StoreError::bad_request("总管不可删除，可在设置中关闭"));
    }
    let _guard = writing();
    let mut file = read_bots(root)?;
    let pos = file
        .bots
        .iter()
        .position(|b| b.id == id)
        .ok_or_else(|| StoreError::not_found(format!("找不到 Bot `{id}`")))?;
    // Read & pre-validate updated `bot-rooms.json` before modifying `bots.json`.
    let mut rooms_doc = read_rooms(root)?;
    let previous_bots = file.clone();
    let removed = file.bots.remove(pos);
    team::forget(&mut file.bots, id);

    let before = rooms_doc.rooms.len();
    let mut rooms_changed = false;
    rooms_doc.rooms.retain_mut(|room| match room.kind {
        RoomKind::Direct => !room.bots.iter().any(|b| b == id),
        RoomKind::Group => {
            let old_len = room.bots.len();
            room.bots.retain(|b| b != id);
            if room.bots.len() != old_len {
                rooms_changed = true;
            }
            if room.lead_bot.as_deref() == Some(id) {
                room.lead_bot = None;
                rooms_changed = true;
            }
            !room.bots.is_empty()
        }
    });
    let write_rooms = rooms_changed || rooms_doc.rooms.len() != before;
    if write_rooms {
        validate_rooms_doc(&rooms_doc)?;
    }
    save_bots_doc(root, &file)?;
    if write_rooms && let Err(err) = save_rooms_doc(root, &rooms_doc) {
        if let Err(rb) = save_bots_doc(root, &previous_bots) {
            return Err(StoreError::internal(format!(
                "{}（且回滚 {BOTS_FILE} 失败：{}）",
                err.message, rb.message
            )));
        }
        return Err(err);
    }

    if remove_dir && let Some(target) = deletable_bot_dir(Path::new(&removed.dir), home, &file.bots)
    {
        fs::remove_dir_all(&target)
            .map_err(|err| StoreError::internal(format!("无法删除 Bot 目录：{err}")))?;
        return Ok(true);
    }
    Ok(false)
}

pub(crate) fn save_room(root: &Path, payload: &Value) -> Result<Value, StoreError> {
    let original_id = opt_nonblank_string(payload, "original_id")?;
    let id = payload["id"]
        .as_str()
        .map(trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| StoreError::bad_request("请填写房间 ID"))?
        .to_owned();
    if !slug(&id) {
        return Err(StoreError::bad_request(
            "房间 ID 须为 1–64 位小写字母、数字、`-` 或 `_`，且不能使用保留词",
        ));
    }
    let kind: RoomKind = serde_json::from_value(payload["kind"].clone())
        .map_err(|_| StoreError::bad_request("房间类型仅支持 direct 或 group"))?;
    let title = payload["title"]
        .as_str()
        .map(trim)
        .filter(|s| short(s, 120))
        .ok_or_else(|| StoreError::bad_request("房间标题需为 1–120 个字符"))?
        .to_owned();
    let bots_arr = payload["bots"]
        .as_array()
        .ok_or_else(|| StoreError::bad_request("bots 必须为数组"))?;
    let mut bots = Vec::with_capacity(bots_arr.len());
    let mut seen = HashSet::new();
    for item in bots_arr {
        let member_id = item
            .as_str()
            .map(trim)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| StoreError::bad_request("房间成员必须为 Bot ID"))?;
        let valid_member = match kind {
            RoomKind::Direct => super::bot_id(member_id),
            RoomKind::Group => slug(member_id),
        };
        if !valid_member || !seen.insert(member_id.to_owned()) {
            return Err(StoreError::bad_request(format!(
                "房间成员 `{member_id}` 无效或重复"
            )));
        }
        bots.push(member_id.to_owned());
    }
    match kind {
        RoomKind::Direct if bots.len() != 1 => {
            return Err(StoreError::bad_request("单聊房只能包含 1 个 Bot"));
        }
        RoomKind::Group if !(1..=16).contains(&bots.len()) => {
            return Err(StoreError::bad_request("群聊房须包含 1–16 个 Bot"));
        }
        _ => {}
    }
    let lead_bot = opt_nonblank_string(payload, "lead_bot")?;
    if let Some(lead) = &lead_bot {
        if lead == STEWARD_BOT_ID {
            return Err(StoreError::bad_request("总管不能设为默认响应成员"));
        }
        if !bots.contains(lead) {
            return Err(StoreError::bad_request("lead_bot 必须是房间成员"));
        }
    }
    let cwd = opt_nonblank_string(payload, "cwd")?;
    if let Some(path) = &cwd {
        let dir = Path::new(path);
        if !dir.is_absolute() || !absolute(path) {
            return Err(StoreError::bad_request(
                "cwd 必须是当前平台的绝对路径且不含 `.` / `..`",
            ));
        }
        if dir.exists() && !plain_dir(dir) {
            return Err(StoreError::bad_request("cwd 存在但不是安全的普通目录"));
        }
    }
    let access: Access = match payload.get("access") {
        None | Some(Value::Null) => Access::Read,
        Some(raw) => serde_json::from_value(raw.clone())
            .map_err(|_| StoreError::bad_request("access 仅支持 read 或 write"))?,
    };

    let _guard = writing();
    let bots_doc = read_bots(root)?;
    let known: HashSet<&str> = bots_doc.bots.iter().map(|b| b.id.as_str()).collect();
    for bot_id in &bots {
        if !known.contains(bot_id.as_str()) {
            return Err(StoreError::bad_request(format!(
                "Bot `{bot_id}` 未在 bots.json 中登记"
            )));
        }
    }

    let mut rooms_doc = read_rooms(root)?;
    let existing_pos = match original_id.as_deref() {
        Some(orig) => {
            let pos = rooms_doc
                .rooms
                .iter()
                .position(|r| r.id == orig)
                .ok_or_else(|| StoreError::not_found(format!("找不到房间 `{orig}`")))?;
            if orig != id && rooms_doc.rooms.iter().any(|r| r.id == id) {
                return Err(StoreError::conflict(format!("房间 `{id}` 已存在")));
            }
            Some(pos)
        }
        None => {
            if rooms_doc.rooms.iter().any(|r| r.id == id) {
                return Err(StoreError::conflict(format!("房间 `{id}` 已存在")));
            }
            None
        }
    };

    let room = BotRoomConfig {
        id: id.clone(),
        kind,
        title,
        bots,
        lead_bot,
        cwd,
        access,
    };
    match existing_pos {
        Some(pos) => rooms_doc.rooms[pos] = room.clone(),
        None => rooms_doc.rooms.push(room.clone()),
    }
    save_rooms_doc(root, &rooms_doc)?;
    let conv_id = room_conversations(root, &rooms_doc.rooms, &bots_doc.bots).remove(&room.id);
    Ok(room_view(&room, conv_id.as_deref()))
}

pub(crate) fn delete_room(root: &Path, id: &str) -> Result<(), StoreError> {
    let id = trim(id);
    if id.is_empty() {
        return Err(StoreError::bad_request("缺少房间 ID"));
    }
    let _guard = writing();
    let mut rooms_doc = read_rooms(root)?;
    let pos = rooms_doc
        .rooms
        .iter()
        .position(|r| r.id == id)
        .ok_or_else(|| StoreError::not_found(format!("找不到房间 `{id}`")))?;
    rooms_doc.rooms.remove(pos);
    save_rooms_doc(root, &rooms_doc)
}

pub(crate) fn find_bot(root: &Path, bot_id: &str) -> Result<BotConfig, StoreError> {
    let file = read_bots(root)?;
    file.bots
        .into_iter()
        .find(|b| b.id == bot_id)
        .ok_or_else(|| StoreError::not_found(format!("找不到 Bot `{bot_id}`")))
}

pub(crate) fn find_room(root: &Path, room_id: &str) -> Result<BotRoomConfig, StoreError> {
    let file = read_rooms(root)?;
    file.rooms
        .into_iter()
        .find(|r| r.id == room_id)
        .ok_or_else(|| StoreError::not_found(format!("找不到房间 `{room_id}`")))
}

pub(crate) fn resolve_memory_target(
    root: &Path,
    home: &Path,
    bot_id: Option<&str>,
    scope: &str,
) -> Result<(PathBuf, u32), StoreError> {
    let bot_id = bot_id.map(trim).filter(|s| !s.is_empty());
    match scope {
        "private" => {
            let id = bot_id.ok_or_else(|| StoreError::bad_request("私域记忆需要指定 bot"))?;
            let bot = find_bot(root, id)?;
            let limit = bot
                .profile_limit_bytes
                .unwrap_or(DEFAULT_PROFILE_LIMIT_BYTES);
            Ok((PathBuf::from(bot.dir), limit))
        }
        "shared" => {
            let bot = match bot_id {
                Some(id) => Some(find_bot(root, id)?),
                None => None,
            };
            let dir = shared_dir_for_bot(bot.as_ref(), home);
            Ok((dir, DEFAULT_PROFILE_LIMIT_BYTES))
        }
        _ => Err(StoreError::bad_request("scope 仅支持 private 或 shared")),
    }
}

pub(crate) fn read_memory_overview(
    root: &Path,
    home: &Path,
    bot_id: Option<&str>,
    scope: &str,
) -> Result<Value, StoreError> {
    let normalized_bot = bot_id.map(trim).filter(|s| !s.is_empty());
    let (target_dir, profile_limit_bytes) =
        resolve_memory_target(root, home, normalized_bot, scope)?;
    check_no_escaping_symlinks(&target_dir, home).map_err(StoreError::bad_request)?;
    let profile_raw = read_regular_bytes(&target_dir, &["PROFILE.md"]).unwrap_or_default();
    let profile_bytes = profile_raw.len();
    let profile = String::from_utf8_lossy(&profile_raw).into_owned();
    let profile_sha = sha256_hex(&profile_raw);
    let (facts, dream_needed) = read_log_facts(&target_dir);
    let pending = read_pending(&target_dir);
    let updates = read_updates(&target_dir);

    Ok(json!({
        "scope": scope,
        "bot": normalized_bot,
        "dir": target_dir.display().to_string(),
        "profile": profile,
        "profile_sha": profile_sha,
        "profile_bytes": profile_bytes,
        "profile_limit_bytes": profile_limit_bytes,
        "facts": facts,
        "pending": pending,
        "updates": updates,
        "dream_needed": dream_needed,
        "export_prompt": IMPORT_EXPORT_PROMPT,
    }))
}

pub(crate) fn recall_local(
    root: &Path,
    home: &Path,
    bot_id: &str,
    query: &str,
    limit: usize,
) -> Result<Vec<Value>, StoreError> {
    let bot_id = trim(bot_id);
    if bot_id.is_empty() {
        return Err(StoreError::bad_request("缺少 bot 参数"));
    }
    let bot = find_bot(root, bot_id)?;
    let capped = limit.clamp(1, MAX_RECALL_LIMIT);
    let words: Vec<String> = query.split_whitespace().map(|w| w.to_lowercase()).collect();
    if words.is_empty() || limit == 0 {
        return Ok(Vec::new());
    }
    let private_dir = PathBuf::from(&bot.dir);
    let shared_dir = shared_dir_for_bot(Some(&bot), home);
    check_no_escaping_symlinks(&private_dir, home).map_err(StoreError::bad_request)?;
    check_no_escaping_symlinks(&shared_dir, home).map_err(StoreError::bad_request)?;
    let mut matches: Vec<(String, Value)> = Vec::new();
    for (scope, dir) in [("private", private_dir), ("shared", shared_dir)] {
        let paths = log_paths(&dir);
        for path in paths.into_iter().rev() {
            let Ok(content) = fs::read_to_string(&path) else {
                continue;
            };
            let lines: Vec<&str> = content.lines().collect();
            for line in lines.into_iter().rev() {
                let Some((date, fact_id, text)) = parse_fact_line(line) else {
                    continue;
                };
                let folded = text.to_lowercase();
                if words.iter().all(|word| folded.contains(word)) {
                    matches.push((
                        date.clone(),
                        json!({
                            "scope": scope,
                            "date": date,
                            "fact_id": fact_id,
                            "text": text,
                        }),
                    ));
                }
            }
        }
    }
    matches.sort_by(|a, b| b.0.cmp(&a.0));
    Ok(matches
        .into_iter()
        .take(capped)
        .map(|(_, val)| val)
        .collect())
}
