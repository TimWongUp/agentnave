use super::{
    BotConfig, BotRoomConfig, BotRoomsFile, BotSkillRef, BotsFile, PERSONA_FILENAME, Provider,
    STEWARD_BOT_ID, short, skills, slug, team, trim, validate, validate_rooms,
};
use crate::accounts::Kind;
use crate::data_files::{create_private_dir, write_atomic};
use crate::preferences::general::text;
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::io::{ErrorKind, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::{Mutex, MutexGuard};
use std::time::Duration;

pub(crate) const BOTS_FILE: &str = "bots.json";
pub(crate) const ROOMS_FILE: &str = "bot-rooms.json";
const STEWARD_OFFERS_FILE: &str = "steward-offers.json";
const BOTS_ROOT_DIR: &str = ".agentnave-bots";
pub(crate) const DEFAULT_PROFILE_LIMIT_BYTES: u32 = 4096;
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

/// The store's write lock. It also serializes every change of the specialist or the general
/// memory root, and is always taken before `memory::sync_lock` and the settings write lock, so
/// two root changes can never both pass their overlap checks.
pub(crate) fn writing() -> MutexGuard<'static, ()> {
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

    pub fn gone(message: impl Into<String>) -> Self {
        Self {
            status: 410,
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

/// A Bot's home under the specialist root: `<root>/<id>` (ADR-0152 §1, ADR-0153).
pub(crate) fn bot_home(bots_root: &Path, id: &str) -> PathBuf {
    bots_root.join(id)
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

/// Platform-aware native OS path components for equality checks.
/// Canonicalizes the longest existing ancestor (resolving OS aliases like `/var` -> `/private/var`
/// and APFS/NTFS case spellings), preserves root components so `/` is never empty, and keeps
/// literal backslashes intact inside POSIX filenames.
pub(crate) fn physical_segments(path: &Path) -> Vec<String> {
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
                let stripped = super::picker::strip_verbatim_prefix(&raw);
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

/// Same folder or one nested in the other, by physical path segments.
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

/// Refuse a Bot home (or the specialist root itself) that is a link or is reached through one.
pub(crate) fn check_no_escaping_symlinks(
    path: &Path,
    home: &Path,
    bots_root: &Path,
) -> Result<(), String> {
    if let Ok(meta) = fs::symlink_metadata(path)
        && (!plain_entry(&meta) || !meta.is_dir())
    {
        return Err(text(
            "Bot 目录不能是符号链接或非目录",
            "The Specialist directory must be a regular directory, not a symlink",
        )
        .into());
    }
    if path.starts_with(bots_root)
        && let Ok(meta) = fs::symlink_metadata(bots_root)
        && (!plain_entry(&meta) || !meta.is_dir())
    {
        return Err(text(
            "Bot 根目录不能是符号链接",
            "The Specialist root cannot be a symlink",
        )
        .into());
    }
    if path.starts_with(home) {
        for ancestor in path.ancestors() {
            if ancestor == home {
                break;
            }
            if let Ok(meta) = fs::symlink_metadata(ancestor)
                && (!plain_entry(&meta) || !meta.is_dir())
            {
                return Err(text(
                    "Bot 路径经过符号链接，请改用真实目录",
                    "The Specialist path contains a symlink. Use the actual directory",
                )
                .into());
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
            return Err(text(
                "Bot 路径经过符号链接，请改用真实目录",
                "The Specialist path contains a symlink. Use the actual directory",
            )
            .into());
        }
    }
    Ok(())
}

fn safe_relative_parts(parts: &[&str]) -> Result<(), String> {
    for part in parts {
        if part.is_empty()
            || part.contains('\0')
            || part.starts_with('/')
            || part.starts_with('\\')
            || super::is_windows_drive(part)
        {
            return Err(text("记忆路径必须是相对路径", "The memory path must be relative").into());
        }
        if part
            .split(['/', '\\'])
            .any(|seg| seg.is_empty() || matches!(seg, "." | ".."))
        {
            return Err(text(
                "记忆路径不能包含 `.`、`..` 或空段",
                "The memory path cannot contain `.`, `..` or empty components",
            )
            .into());
        }
    }
    Ok(())
}

pub(crate) fn resolve_within_dir(base: &Path, parts: &[&str]) -> Result<PathBuf, String> {
    safe_relative_parts(parts)?;
    if !plain_dir(base) {
        return Err(text(
            "Bot 目录不存在或为符号链接",
            "The Specialist directory is missing or is a symlink",
        )
        .into());
    }
    let mut cur = base.to_path_buf();
    for (idx, part) in parts.iter().enumerate() {
        for seg in part.split(['/', '\\']) {
            cur.push(seg);
            if let Ok(meta) = fs::symlink_metadata(&cur) {
                if !plain_entry(&meta) {
                    return Err(
                        text("记忆路径包含符号链接", "The memory path contains a symlink").into(),
                    );
                }
                if idx + 1 < parts.len() && !meta.is_dir() {
                    return Err(text("记忆目录路径无效", "Invalid memory directory path").into());
                }
            }
        }
    }
    if cur.exists() {
        let base_real = real(base);
        let cur_real = real(&cur);
        if !cur_real.starts_with(&base_real) {
            return Err(text(
                "记忆路径越界",
                "The memory path is outside the allowed directory",
            )
            .into());
        }
    }
    Ok(cur)
}

pub(crate) fn has_specialists(root: &Path) -> bool {
    read_bots(root).is_ok_and(|doc| doc.bots.iter().any(|bot| bot.id != STEWARD_BOT_ID))
}

pub(crate) fn read_bots(root: &Path) -> Result<BotsFile, StoreError> {
    let content = match fs::read_to_string(root.join(BOTS_FILE)) {
        Ok(text) => text,
        Err(err) if err.kind() == ErrorKind::NotFound => {
            return Ok(BotsFile {
                version: 1,
                root: None,
                steward_enabled: true,
                bots: Vec::new(),
            });
        }
        Err(err) => {
            return Err(StoreError::conflict(
                text(
                    &format!("无法读取 {BOTS_FILE}：{err}"),
                    &format!("Cannot read {BOTS_FILE}: {err}"),
                )
                .to_owned(),
            ));
        }
    };
    validate(&content).map_err(|err| {
        StoreError::conflict(
            text(
                &format!("{BOTS_FILE} 格式错误：{err}"),
                &format!("Invalid format in {BOTS_FILE}: {err}"),
            )
            .to_owned(),
        )
    })?;
    serde_json::from_str(&content).map_err(|err| {
        StoreError::conflict(
            text(
                &format!("{BOTS_FILE} 损坏：{err}"),
                &format!("{BOTS_FILE} is corrupt: {err}"),
            )
            .to_owned(),
        )
    })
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
            return Err(StoreError::conflict(
                text(
                    &format!("无法读取 {ROOMS_FILE}：{err}"),
                    &format!("Cannot read {ROOMS_FILE}: {err}"),
                )
                .to_owned(),
            ));
        }
    };
    validate_rooms(&content).map_err(|err| {
        StoreError::conflict(
            text(
                &format!("{ROOMS_FILE} 格式错误：{err}"),
                &format!("Invalid format in {ROOMS_FILE}: {err}"),
            )
            .to_owned(),
        )
    })?;
    serde_json::from_str(&content).map_err(|err| {
        StoreError::conflict(
            text(
                &format!("{ROOMS_FILE} 损坏：{err}"),
                &format!("{ROOMS_FILE} is corrupt: {err}"),
            )
            .to_owned(),
        )
    })
}

fn encode_bots_doc(doc: &BotsFile) -> Result<Value, StoreError> {
    let value = serde_json::to_value(doc).map_err(|err| {
        StoreError::internal(
            text(
                &format!("序列化 {BOTS_FILE} 失败：{err}"),
                &format!("Failed to serialize {BOTS_FILE}: {err}"),
            )
            .to_owned(),
        )
    })?;
    let raw = serde_json::to_string_pretty(&value).map_err(|err| {
        StoreError::internal(
            text(
                &format!("序列化 {BOTS_FILE} 失败：{err}"),
                &format!("Failed to serialize {BOTS_FILE}: {err}"),
            )
            .to_owned(),
        )
    })?;
    validate(&raw).map_err(StoreError::bad_request)?;
    Ok(value)
}

pub(crate) fn save_bots_doc(root: &Path, doc: &BotsFile) -> Result<(), StoreError> {
    let value = encode_bots_doc(doc)?;
    write_atomic(root, BOTS_FILE, &value).map_err(StoreError::internal)
}

fn write_persona(dir: &Path, filename: &str, content: &str) -> Result<(), StoreError> {
    if !plain_dir(dir) {
        return Err(StoreError::bad_request(text(
            "Bot 目录不存在或为符号链接",
            "The Specialist directory is missing or is a symlink",
        )));
    }
    let target = resolve_within_dir(dir, &[filename]).map_err(StoreError::bad_request)?;
    if let Ok(meta) = fs::symlink_metadata(&target)
        && (!plain_entry(&meta) || !meta.is_file())
    {
        return Err(StoreError::bad_request(text(
            "人设文件不能是符号链接或目录",
            "The persona file cannot be a symlink or directory",
        )));
    }
    let write = || -> Result<(), Box<dyn std::error::Error>> {
        let mut tmp = tempfile::NamedTempFile::new_in(dir)?;
        tmp.write_all(content.as_bytes())?;
        tmp.as_file().sync_all()?;
        tmp.persist(&target)?;
        Ok(())
    };
    write().map_err(|err| {
        StoreError::internal(
            text(
                &format!("无法写入 {filename}：{err}"),
                &format!("Cannot write {filename}: {err}"),
            )
            .to_owned(),
        )
    })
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

fn read_log_facts(target_dir: &Path) -> Vec<Value> {
    let paths = log_paths(target_dir);
    let mut facts = Vec::new();
    for path in paths {
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if !plain_entry(&meta) || !meta.is_file() {
            continue;
        }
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
    facts
}

/// bots.json v3 layout inside a home, as the service reads it (`bot_projects.py`).
const METHODS_FILE: &str = "methods.md";
const METHODS_SUBDIR: &str = "methods";
const PROJECTS_DIR: &str = "projects";
const PROJECT_FILE: &str = "PROJECT.json";

fn is_method_index_line(line: &str) -> bool {
    let Some(rest) = line.strip_prefix("- methods/") else {
        return false;
    };
    let Some(dot_md) = rest.find(".md") else {
        return false;
    };
    let slug = &rest[..dot_md];
    if slug.is_empty()
        || slug.len() > 64
        || !slug
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
        || slug.starts_with('-')
    {
        return false;
    }
    let after = &rest[dot_md + 3..];
    after.is_empty() || after.starts_with(" —")
}

fn hex_run(text: &str, len: usize) -> bool {
    text.len() == len
        && text
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn valid_date(date: &str) -> bool {
    let b = date.as_bytes();
    b.len() == 10
        && b[4] == b'-'
        && b[7] == b'-'
        && [&b[0..4], &b[5..7], &b[8..10]]
            .iter()
            .all(|part| part.iter().all(u8::is_ascii_digit))
}

/// Legacy format: `- [YYYY-MM-DD] [m-xxxxxxxx] [from:<sources>] [evidence:<ref>] text`.
fn parse_legacy_method_line(line: &str) -> Option<Value> {
    let rest = line.strip_prefix("- [")?;
    let (date, rest) = rest.split_at_checked(10)?;
    let rest = rest.strip_prefix("] [m-")?;
    let (id, rest) = rest.split_at_checked(8)?;
    let rest = rest.strip_prefix("] [from:")?;
    let (sources, rest) = rest.split_once("] [evidence:")?;
    let (evidence, text) = rest.split_once("] ")?;
    let token = |s: &str| !s.is_empty() && !s.contains(|c: char| c == ']' || c.is_whitespace());
    if !valid_date(date) || !hex_run(id, 8) || !token(sources) || !token(evidence) {
        return None;
    }
    if text.is_empty() || text.contains('\n') {
        return None;
    }
    Some(json!({
        "date": date,
        "method_id": format!("m-{id}"),
        "sources": sources.split(',').collect::<Vec<_>>(),
        "evidence": evidence,
        "text": text,
    }))
}

/// Parse one method bullet in either legacy `[m-xxxxxxxx]` format or natural Markdown
/// (`- text [YYYY-MM-DD]` / `- text`, ADR-0154 §3).
fn parse_method_line(line: &str) -> Option<Value> {
    let line = line.strip_suffix('\r').unwrap_or(line);
    if let Some(legacy) = parse_legacy_method_line(line) {
        return Some(legacy);
    }
    let rest = line.strip_prefix("- ")?;
    let body = rest.trim();
    if body.is_empty() || body.contains('\n') {
        return None;
    }
    let (text, date) = match body.strip_suffix(']').and_then(|s| s.rsplit_once(" [")) {
        Some((before, maybe_date)) if valid_date(maybe_date) => {
            let trimmed = before.trim_end();
            if trimmed.is_empty() {
                return None;
            }
            (trimmed, maybe_date)
        }
        _ => (body, ""),
    };
    Some(json!({
        "date": date,
        "method_id": "",
        "sources": [],
        "evidence": "",
        "text": text,
    }))
}

fn parse_methods_body(body: &str, file: Option<&str>, methods: &mut Vec<Value>) {
    let mut current_section: Option<String> = None;
    let mut lines = body.split('\n').peekable();
    if lines.peek().is_some_and(|l| l.trim() == "---") {
        lines.next();
        for l in lines.by_ref() {
            if l.trim() == "---" {
                break;
            }
        }
    }
    for raw_line in lines {
        let line = raw_line.strip_suffix('\r').unwrap_or(raw_line);
        if let Some(heading) = line.strip_prefix("## ") {
            let title = heading.trim();
            current_section = (!title.is_empty()).then(|| title.to_owned());
            continue;
        }
        if line.starts_with("# ") {
            current_section = None;
            continue;
        }
        if is_method_index_line(line) {
            continue;
        }
        if let Some(mut item) = parse_method_line(line) {
            if let Some(obj) = item.as_object_mut() {
                if let Some(section) = &current_section {
                    obj.insert("section".to_owned(), json!(section));
                }
                if let Some(rel) = file {
                    obj.insert("file".to_owned(), json!(rel));
                }
            }
            methods.push(item);
        }
    }
}

/// The cross-project methods of a v3 home (legacy, natural Markdown, and one-level `methods/*.md`)
/// and the `methods.md` file fingerprint.
fn read_methods(target_dir: &Path) -> (String, Vec<Value>) {
    let raw = read_regular_bytes(target_dir, &[METHODS_FILE]).unwrap_or_default();
    let mut methods = Vec::new();
    parse_methods_body(&String::from_utf8_lossy(&raw), None, &mut methods);

    if let Ok(sub_dir) = resolve_within_dir(target_dir, &[METHODS_SUBDIR])
        && let Ok(meta) = fs::symlink_metadata(&sub_dir)
        && meta.file_type().is_dir()
        && let Ok(entries) = fs::read_dir(&sub_dir)
    {
        let mut names: Vec<String> = entries
            .flatten()
            .filter_map(|e| {
                let name = e.file_name().into_string().ok()?;
                if name.starts_with('.') || !name.ends_with(".md") {
                    return None;
                }
                let ftype = e.file_type().ok()?;
                (!ftype.is_symlink() && ftype.is_file()).then_some(name)
            })
            .collect();
        names.sort();
        for name in names {
            if let Some(sub_raw) = read_regular_bytes(target_dir, &[METHODS_SUBDIR, &name]) {
                let rel = format!("{METHODS_SUBDIR}/{name}");
                parse_methods_body(&String::from_utf8_lossy(&sub_raw), Some(&rel), &mut methods);
            }
        }
    }
    (sha256_hex(&raw), methods)
}

/// The projects a v3 home has experience in: identity metadata only, never their observations.
fn list_projects(target_dir: &Path) -> Vec<Value> {
    let Ok(base) = resolve_within_dir(target_dir, &[PROJECTS_DIR]) else {
        return Vec::new();
    };
    let Ok(entries) = fs::read_dir(&base) else {
        return Vec::new();
    };
    let mut keys: Vec<String> = entries
        .flatten()
        .filter_map(|entry| entry.file_name().into_string().ok())
        .filter(|name| name.strip_prefix("p-").is_some_and(|hex| hex_run(hex, 24)))
        .collect();
    keys.sort();
    keys.into_iter()
        .filter_map(|key| {
            let raw = read_regular_bytes(target_dir, &[PROJECTS_DIR, &key, PROJECT_FILE])?;
            let meta: serde_json::Map<String, Value> = serde_json::from_slice(&raw).ok()?;
            let field = |name: &str| meta.get(name).and_then(Value::as_str).unwrap_or_default();
            let identity = field("identity");
            (sha256_hex(identity.as_bytes())[..24] == key[2..])
                .then(|| json!({ "key": key, "identity": identity, "root": field("root") }))
        })
        .collect()
}

fn read_bot_persona(dir: &Path, provider: Option<Provider>) -> (&'static str, String) {
    if let Ok(path) = resolve_within_dir(dir, &[PERSONA_FILENAME])
        && plain_file(&path)
    {
        return (
            PERSONA_FILENAME,
            fs::read_to_string(path).unwrap_or_default(),
        );
    }
    if let Some(p) = provider {
        let legacy = p.persona_filename();
        if let Ok(path) = resolve_within_dir(dir, &[legacy])
            && plain_file(&path)
        {
            return (legacy, fs::read_to_string(path).unwrap_or_default());
        }
    }
    (PERSONA_FILENAME, String::new())
}

pub(crate) fn bot_view(bot: &BotConfig, bots_root: &Path) -> Value {
    let home = bot.home(bots_root);
    let dir = home.as_path();
    let dir_exists = plain_dir(dir);
    let (persona_filename, persona_text) = read_bot_persona(dir, bot.provider);
    let skill_statuses: Vec<skills::SkillStatus> =
        bot.skills.iter().map(skills::inspect_skill).collect();
    json!({
        "id": bot.id,
        "name": bot.name,
        "description": bot.description,
        "provider": bot.provider.map(Provider::as_str),
        "account": bot.account,
        "acp_profile": bot.acp_profile,
        "model": bot.model,
        "effort": bot.effort,
        "fast": bot.fast,
        "fallbacks": bot.fallbacks,
        "dir": dir.display().to_string(),
        "legacy_dir": bot.legacy_dir.is_some(),
        "profile_limit_bytes": bot.profile_limit_bytes,
        "log_window_bytes": bot.log_window_bytes,
        "references": bot.references,
        "skills": bot.skills,
        "skill_statuses": skill_statuses,
        "team": bot.team,
        "persona_filename": persona_filename,
        "persona_text": persona_text,
        "dir_exists": dir_exists,
    })
}

/// An old room as read-only history (ADR-0153): every conversation it ever had, newest first,
/// so a reset or an earlier segment stays reachable.
pub(crate) fn room_view(room: &BotRoomConfig, history: Option<&RoomHistory>) -> Value {
    let conversations = history.map_or(&[][..], |h| h.conversations.as_slice());
    json!({
        "id": room.id,
        "kind": room.kind.as_str(),
        "title": room.title,
        "bots": room.bots,
        "lead_bot": room.lead_bot,
        "cwd": room.cwd,
        "conversation_id": conversations.first(),
        "conversations": conversations,
    })
}

/// A room whose entry left `bot-rooms.json` but whose conversations remain: shown under its id
/// with the members its newest conversation seated.
fn removed_room_view(id: &str, history: &RoomHistory) -> Value {
    json!({
        "id": id,
        "kind": if history.bots.len() > 1 { "group" } else { "direct" },
        "title": id,
        "bots": history.bots,
        "lead_bot": Value::Null,
        "cwd": Value::Null,
        "removed": true,
        "conversation_id": history.conversations.first(),
        "conversations": history.conversations,
    })
}

#[derive(Default)]
pub(crate) struct RoomHistory {
    /// Newest first.
    conversations: Vec<String>,
    /// The Bots seated in the newest conversation.
    bots: Vec<String>,
}

/// Every bot-room conversation in `agentnave.db`, grouped by the `room_id` its seats recorded,
/// newest first. Read whatever the room's or its Bots' configuration has become since: rooms no
/// longer start rounds (ADR-0153).
pub(crate) fn room_conversations(root: &Path) -> Vec<(String, RoomHistory)> {
    let mut rooms: Vec<(String, RoomHistory)> = Vec::new();
    let Ok(Some(conn)) = crate::db::read(root) else {
        return rooms;
    };
    let Ok(mut stmt) = conn.prepare(
        "SELECT id, seats FROM conversations WHERE host = 'bot-room' ORDER BY created DESC, rowid DESC",
    ) else {
        return rooms;
    };
    let Ok(rows) = stmt.query_map([], |row| {
        Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
    }) else {
        return rooms;
    };
    for (conv_id, seats_raw) in rows.flatten() {
        let Ok(seats) = serde_json::from_str::<Vec<Value>>(&seats_raw) else {
            continue;
        };
        let Some(room_id) = seats.first().and_then(|s| s["room_id"].as_str()) else {
            continue;
        };
        let at = match rooms.iter().position(|(id, _)| id == room_id) {
            Some(at) => at,
            None => {
                let bots = seats
                    .iter()
                    .filter_map(|seat| seat["bot"].as_str().or_else(|| seat["id"].as_str()))
                    .map(str::to_owned)
                    .collect();
                let history = RoomHistory {
                    conversations: Vec::new(),
                    bots,
                };
                rooms.push((room_id.to_owned(), history));
                rooms.len() - 1
            }
        };
        rooms[at].1.conversations.push(conv_id);
    }
    rooms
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

fn seat_option(id: &str, label: Option<&str>, seat: &Value) -> Value {
    let provider = seat["provider"].as_str().unwrap_or_default();
    let model = seat["model"].as_str().unwrap_or_default();
    let display = label
        .map(trim)
        .filter(|s| !s.is_empty() && *s != id)
        .map_or_else(|| id.to_owned(), |role| format!("{role} ({id})"));
    json!({
        "id": id,
        "label": display,
        "provider": provider,
        "model": model,
    })
}

/// A seat table entry's name: a group card's group name and difficulty, a custom card's role.
fn seat_label(seat: &Value) -> Option<String> {
    let role = seat["role"].as_str()?;
    let kind = seat["kind"].as_str().unwrap_or_default();
    if crate::orchestration_roles::group_access(kind).is_none() {
        return Some(role.to_owned());
    }
    let name = crate::orchestration_roles::catalog()
        .as_array()?
        .iter()
        .find(|entry| entry["group"] == kind)
        .and_then(|entry| entry["name_zh"].as_str())
        .unwrap_or(role);
    Some(match seat["difficulty"].as_str() {
        Some(difficulty) => format!("{name} · {difficulty}"),
        None => name.to_owned(),
    })
}

/// The configured local text seats a dream schedule saved before direct model picks may still
/// name. Specialists never run on them (ADR-0159).
///
/// Lookup order matches `tray_private_client()` strictly: the seats `seats.json` offers (custom
/// cards and the groups turned on; ADR-0155) -> `review-slots.json` (with legacy `review.json`
/// fallback), using each file's existing compatible reader & normalizer (retired providers, etc.).
/// First source wins on identical IDs — never falls through to a later source when an earlier
/// source claims the same ID with an ineligible seat.
pub(crate) fn collect_text_seats(root: &Path) -> Vec<Value> {
    let mut out = Vec::new();
    let mut seen = std::collections::HashSet::new();
    let mut consider = |id: &str, label: Option<&str>, seat: &Value, is_image: bool| {
        if id.is_empty() || id == "auto" {
            return;
        }
        // First source owns the ID even if ineligible (image) so UI never
        // implicitly shadows an earlier source's seat with a later source.
        if !seen.insert(id.to_owned()) {
            return;
        }
        if !is_image {
            out.push(seat_option(id, label, seat));
        }
    };

    if let Ok(doc) = crate::seats::read(root) {
        for seat in crate::seats::offered(&doc) {
            let is_image = seat["kind"].as_str() == Some(crate::orchestration_roles::IMAGE_KIND);
            if let Some(id) = seat["id"].as_str() {
                let label = seat_label(seat);
                consider(id, label.as_deref(), seat, is_image);
            }
        }
    }

    if let Ok(doc) = crate::review_slots::resolve(root)
        && let Some(local) = doc.get("local").and_then(Value::as_object)
    {
        for slot in crate::review_slots::slots()
            .as_array()
            .into_iter()
            .flatten()
        {
            let Some(slot_id) = slot["id"].as_str() else {
                continue;
            };
            if let Some(seat) = local.get(slot_id)
                && seat.is_object()
            {
                consider(slot_id, slot["name_zh"].as_str(), seat, false);
            }
        }
    }

    out
}

pub(crate) fn list_state_with(root: &Path, home: &Path, models_by_provider: Value) -> Value {
    let (bots_version, bots_root, bots_list, steward_enabled, bots_error) = match read_bots(root) {
        Ok(file) => (
            file.version,
            file.bots_root(home),
            file.bots,
            file.steward_enabled,
            Value::Null,
        ),
        Err(err) => (
            1,
            default_bots_root_in(home),
            Vec::new(),
            true,
            json!(err.message),
        ),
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
                "shares": account.shares,
            })
        })
        .collect();
    let legacy_clean_permissions = crate::memory::clean::legacy_permission_warnings(root, home);
    let library = crate::library::read_library(root).unwrap_or(crate::library::LibraryFile {
        version: 1,
        skills: Vec::new(),
        mcps: Vec::new(),
        bot_mcps: Default::default(),
    });
    let bots: Vec<Value> = bots_list
        .iter()
        .map(|bot| {
            let mut view = bot_view(bot, &bots_root);
            if let Some(object) = view.as_object_mut() {
                object.insert(
                    "bot_mcps".into(),
                    json!(library.bot_mcps.get(&bot.id).cloned().unwrap_or_default()),
                );
            }
            view
        })
        .collect();
    let history = room_conversations(root);
    let pending_proposals_count = crate::library::pending_proposals(root).len();
    let of = |id: &str| history.iter().find(|(room, _)| room == id).map(|(_, h)| h);
    let rooms: Vec<Value> = rooms_list
        .iter()
        .map(|room| room_view(room, of(&room.id)))
        .chain(
            history
                .iter()
                .filter(|(id, _)| !rooms_list.iter().any(|room| &room.id == id))
                .map(|(id, h)| removed_room_view(id, h)),
        )
        .collect();
    let created_offers = read_created_offers(root);
    json!({
        "preview": crate::PREVIEW,
        "bots_version": bots_version,
        "bots_root": bots_root.display().to_string(),
        "bots_migration": super::roots::blocking_message(root),
        "steward_enabled": steward_enabled,
        "created_offers": created_offers,
        "bots_error": bots_error,
        "rooms_error": rooms_error,
        "clean_accounts": clean_accounts,
        "legacy_clean_permissions": legacy_clean_permissions,
        "models_by_provider": models_by_provider,
        "bots": bots,
        "rooms": rooms,
        "bot_mcps": library.bot_mcps,
        "pending_proposals_count": pending_proposals_count,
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
        Some(_) => Err(StoreError::bad_request(
            text(
                &format!("{key} 必须为字符串"),
                &format!("{key} must be a string"),
            )
            .to_owned(),
        )),
    }
}

fn opt_u32(value: &Value, key: &str) -> Result<Option<u32>, StoreError> {
    match value.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(raw) => {
            let num = raw
                .as_u64()
                .and_then(|v| u32::try_from(v).ok())
                .ok_or_else(|| {
                    StoreError::bad_request(
                        text(
                            &format!("{key} 必须为整数"),
                            &format!("{key} must be an integer"),
                        )
                        .to_owned(),
                    )
                })?;
            if !(512..=65_536).contains(&num) {
                return Err(StoreError::bad_request(
                    text(
                        &format!("{key} 必须在 512–65536 字节之间"),
                        &format!("{key} must be between 512 and 65536 bytes"),
                    )
                    .to_owned(),
                ));
            }
            Ok(Some(num))
        }
    }
}

pub(crate) struct UpgradeQuiescence<'a> {
    pub runtime: &'a super::client::BotRuntime,
    pub app_data: Option<&'a Path>,
    pub tool_dirs: Option<&'a crate::tool_dirs::ToolDirs>,
    pub wait_budget: Duration,
}

enum FieldPatch<T> {
    Omit,
    Clear,
    Set(T),
}

fn opt_provider_patch(value: &Value) -> Result<FieldPatch<Provider>, StoreError> {
    match value.get("provider") {
        None => Ok(FieldPatch::Omit),
        Some(Value::Null) => Ok(FieldPatch::Clear),
        Some(Value::String(raw)) if trim(raw).is_empty() => Ok(FieldPatch::Clear),
        Some(raw) => {
            let provider: Provider = serde_json::from_value(raw.clone()).map_err(|_| {
                StoreError::bad_request(text(
                    "provider 不是支持的 CLI",
                    "Choose a supported CLI for provider",
                ))
            })?;
            Ok(FieldPatch::Set(provider))
        }
    }
}

fn opt_string_patch(value: &Value, key: &str) -> Result<FieldPatch<String>, StoreError> {
    match value.get(key) {
        None => Ok(FieldPatch::Omit),
        Some(Value::Null) => Ok(FieldPatch::Clear),
        Some(Value::String(text)) => {
            let trimmed = trim(text);
            if trimmed.is_empty() {
                Ok(FieldPatch::Clear)
            } else {
                Ok(FieldPatch::Set(trimmed.to_owned()))
            }
        }
        Some(_) => Err(StoreError::bad_request(
            text(
                &format!("{key} 必须为字符串"),
                &format!("{key} must be a string"),
            )
            .to_owned(),
        )),
    }
}

fn opt_bool_patch(value: &Value, key: &str) -> Result<FieldPatch<bool>, StoreError> {
    match value.get(key) {
        None => Ok(FieldPatch::Omit),
        Some(Value::Null) => Ok(FieldPatch::Clear),
        Some(Value::Bool(on)) => Ok(FieldPatch::Set(*on)),
        Some(_) => Err(StoreError::bad_request(
            text(
                &format!("{key} 必须为布尔值"),
                &format!("{key} must be a boolean"),
            )
            .to_owned(),
        )),
    }
}

fn opt_fallbacks_patch(value: &Value) -> Result<FieldPatch<Vec<Value>>, StoreError> {
    match value.get("fallbacks") {
        None => Ok(FieldPatch::Omit),
        Some(Value::Null) => Ok(FieldPatch::Clear),
        Some(Value::Array(items)) => Ok(FieldPatch::Set(items.clone())),
        Some(_) => Err(StoreError::bad_request(text(
            "fallbacks 必须为数组",
            "fallbacks must be an array",
        ))),
    }
}

fn opt_skills_patch(
    value: &Value,
    bot_id: &str,
) -> Result<FieldPatch<Vec<BotSkillRef>>, StoreError> {
    match value.get("skills") {
        None => Ok(FieldPatch::Omit),
        Some(Value::Array(items)) => {
            let mut list = Vec::with_capacity(items.len());
            for item in items {
                let parsed: BotSkillRef = serde_json::from_value(item.clone()).map_err(|_| {
                    StoreError::bad_request(text(
                        "skills 每项必须仅包含字符串字段 root 和 path",
                        "Each skills entry must contain only the string fields root and path",
                    ))
                })?;
                list.push(parsed);
            }
            skills::validate_skills(bot_id, &list).map_err(StoreError::bad_request)?;
            Ok(FieldPatch::Set(list))
        }
        Some(_) => Err(StoreError::bad_request(text(
            "skills 必须为数组",
            "skills must be an array",
        ))),
    }
}

fn resolve_patch<T: Clone>(patch: FieldPatch<T>, existing: Option<&T>) -> Option<T> {
    match patch {
        FieldPatch::Omit => existing.cloned(),
        FieldPatch::Clear => None,
        FieldPatch::Set(v) => Some(v),
    }
}

struct FormatUpgradeGuard<'a> {
    root: &'a Path,
    lease_id: Option<String>,
}

impl Drop for FormatUpgradeGuard<'_> {
    fn drop(&mut self) {
        crate::update::guard::clear_owned(self.root, self.lease_id.as_deref());
    }
}

fn format_upgrade_blockers(blockers: &[crate::update::Blocker]) -> String {
    if blockers.is_empty() {
        return String::new();
    }
    let first = &blockers[0];
    if blockers.len() == 1 {
        format!("{}{}{}", first.summary, text("。", ". "), first.action)
    } else {
        text(
            &format!(
                "有 {} 项未结工作或未确认连接（如：{}）。请先完成答复、收取、取消或重启旧版宿主连接后重试。",
                blockers.len(),
                first.summary
            ),
            &format!(
                "Unfinished tasks or unverified connections: {} (for example, {}). Reply, collect results, cancel tasks or restart older host connections, then try again.",
                blockers.len(),
                first.summary
            ),
        ).to_owned()
    }
}

/// A specialist's seat names CLIs, models and accounts this machine knows. Clearing it is fine:
/// the specialist stays and cannot run until a seat is set again.
fn check_seat(root: &Path, seat: Option<&Value>) -> Result<(), StoreError> {
    let Some(seat) = seat else {
        return Ok(());
    };
    crate::members::validate_seat(seat, text("固定工位", "Dedicated Seat"))
        .map_err(StoreError::bad_request)?;
    let picks = std::iter::once(seat).chain(seat["fallbacks"].as_array().into_iter().flatten());
    let named: Vec<(&str, &str)> = picks
        .filter_map(|pick| Some((pick["provider"].as_str()?, pick["account"].as_str()?)))
        .collect();
    if named.is_empty() {
        return Ok(());
    }
    let accounts = crate::accounts::read(root).map_err(StoreError::conflict)?;
    for (provider, id) in named {
        if !accounts
            .iter()
            .any(|acc| acc.id == id && acc.provider == provider)
        {
            return Err(StoreError::bad_request(
                text(
                    &format!("账号 `{id}` 不是 {provider} 的已登记账号"),
                    &format!("Account `{id}` is not registered for {provider}"),
                )
                .to_owned(),
            ));
        }
    }
    Ok(())
}

pub(crate) fn save_bot_with(
    root: &Path,
    home: &Path,
    payload: &Value,
    quiescence: Option<&UpgradeQuiescence<'_>>,
) -> Result<Value, StoreError> {
    let guard = writing();
    save_bot_locked(root, home, payload, quiescence, &guard, None)
}

// Only App-generated IDs may change. Reserve a fresh leaf under the asset lock so a
// deleted employee's retained persona and memories never become the new one's.
fn reserve_bot_home(
    file: &BotsFile,
    home: &Path,
    root: &Path,
    base: &str,
) -> Result<String, StoreError> {
    check_no_escaping_symlinks(root, home, root).map_err(StoreError::bad_request)?;
    prepare_home(root)?;
    #[cfg(unix)]
    use std::os::unix::fs::DirBuilderExt;
    for n in 1..=u32::MAX {
        let id = if n == 1 {
            base.to_owned()
        } else {
            let suffix = format!("-{n}");
            format!("{}{suffix}", &base[..base.len().min(64 - suffix.len())])
        };
        if file.bots.iter().any(|other| other.id == id) {
            continue;
        }
        let dir = bot_home(root, &id);
        if fs::symlink_metadata(&dir).is_ok() {
            continue;
        }
        if file
            .bots
            .iter()
            .any(|other| dirs_overlap(&dir, &other.home(root)))
        {
            return Err(StoreError::conflict(text(
                "新员工目录与已有员工目录重叠",
                "The new Specialist directory overlaps an existing one",
            )));
        }
        let builder = &mut fs::DirBuilder::new();
        #[cfg(unix)]
        builder.mode(0o700);
        match builder.create(&dir) {
            Ok(()) => return Ok(id),
            Err(err) if err.kind() == ErrorKind::AlreadyExists => continue,
            Err(err) => {
                return Err(StoreError::internal(format!(
                    "{}{err}",
                    text(
                        "无法创建 Bot 目录：",
                        "Cannot create the Specialist directory: "
                    )
                )));
            }
        }
    }
    Err(StoreError::conflict(text(
        "无法分配新员工标识",
        "Cannot allocate a new Specialist ID",
    )))
}

pub(crate) fn save_bot_locked(
    root: &Path,
    home: &Path,
    payload: &Value,
    quiescence: Option<&UpgradeQuiescence<'_>>,
    _guard: &MutexGuard<'static, ()>,
    touched_home: Option<&mut bool>,
) -> Result<Value, StoreError> {
    let original_id = opt_nonblank_string(payload, "original_id")?;
    // ADR-0153: the steward keeps only its history and assets, and a steward proposal no longer
    // creates a Bot; neither path writes a Bot.
    if payload["setup_steward"].as_bool() == Some(true)
        || opt_nonblank_string(payload, "offer_id")?.is_some()
    {
        return Err(StoreError::gone(super::retired_message()));
    }
    let id = payload["id"]
        .as_str()
        .map(trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| StoreError::bad_request(text("请填写 Bot ID", "Enter a Specialist ID")))?
        .to_owned();
    if id == STEWARD_BOT_ID || original_id.as_deref() == Some(STEWARD_BOT_ID) {
        return Err(StoreError::bad_request(text(
            "总管已停用，只保留历史与资产，不能新建或修改",
            "The steward has been retired. History and assets are preserved, but you cannot create or edit the steward",
        )));
    }
    if !slug(&id) {
        return Err(StoreError::bad_request(text(
            "Bot ID 须为 1–64 位小写字母、数字、`-` 或 `_`，且不能使用保留词",
            "Use 1-64 lowercase letters, digits, `-` or `_` for the Specialist ID. Reserved words are unavailable",
        )));
    }
    if let Some(orig) = original_id.as_deref()
        && orig != id
    {
        return Err(StoreError::bad_request(text(
            "专业员工 ID 固定不可修改，请仅修改显示名称",
            "The Specialist ID is permanent. Edit the display name instead",
        )));
    }
    let name = opt_nonblank_string(payload, "name")?;
    let description = payload["description"]
        .as_str()
        .map(trim)
        .filter(|s| short(s, 200))
        .ok_or_else(|| {
            StoreError::bad_request(text(
                "Bot 简介需为 1–200 个字符",
                "Enter a Specialist description of 1-200 characters",
            ))
        })?
        .to_owned();
    let provider_patch = opt_provider_patch(payload)?;
    let account_patch = opt_string_patch(payload, "account")?;
    let acp_profile_patch = opt_string_patch(payload, "acp_profile")?;
    let model_patch = opt_string_patch(payload, "model")?;
    let effort_patch = opt_string_patch(payload, "effort")?;
    let fast_patch = opt_bool_patch(payload, "fast")?;
    let fallbacks_patch = opt_fallbacks_patch(payload)?;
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
                    .ok_or_else(|| {
                        StoreError::bad_request(text(
                            "references 每项须为非空字符串",
                            "Each entry in references must be a nonempty string",
                        ))
                    })?;
                list.push(text.to_owned());
            }
            if list.len() > 32 {
                return Err(StoreError::bad_request(text(
                    "references 最多 32 条",
                    "references can contain up to 32 entries",
                )));
            }
            list
        }
        Some(_) => {
            return Err(StoreError::bad_request(text(
                "references 必须为数组",
                "references must be an array",
            )));
        }
    };
    let skills_patch = opt_skills_patch(payload, &id)?;
    let persona_text = match payload.get("persona_text") {
        None | Some(Value::Null) => None,
        Some(Value::String(text)) => Some(text.as_str()),
        Some(_) => {
            return Err(StoreError::bad_request(text(
                "persona_text 必须为字符串",
                "persona_text must be a string",
            )));
        }
    };
    // Team rosters no longer dispatch anything (ADR-0153); a saved roster stays as it was.
    if payload["team"]
        .as_array()
        .is_some_and(|team| !team.is_empty())
    {
        return Err(StoreError::gone(super::retired_message()));
    }

    if let Some(message) = super::roots::blocking_message(root) {
        return Err(StoreError::conflict(message));
    }
    let mut file = read_bots(root)?;
    let locate = |file: &BotsFile| -> Result<Option<usize>, StoreError> {
        match original_id.as_deref() {
            Some(orig) => file
                .bots
                .iter()
                .position(|b| b.id == orig)
                .map(Some)
                .ok_or_else(|| {
                    StoreError::not_found(
                        text(
                            &format!("找不到 Bot `{orig}`"),
                            &format!("Specialist `{orig}` not found"),
                        )
                        .to_owned(),
                    )
                }),
            None if file.bots.iter().any(|b| b.id == id) => Err(StoreError::conflict(
                text(
                    &format!("Bot `{id}` 已存在"),
                    &format!("Specialist `{id}` already exists"),
                )
                .to_owned(),
            )),
            None => Ok(None),
        }
    };
    let mut existing_pos = locate(&file)?;

    let existing = existing_pos.map(|pos| &file.bots[pos]);
    let provider = resolve_patch(provider_patch, existing.and_then(|b| b.provider.as_ref()));
    let account = resolve_patch(account_patch, existing.and_then(|b| b.account.as_ref()));
    let acp_profile = resolve_patch(
        acp_profile_patch,
        existing.and_then(|b| b.acp_profile.as_ref()),
    );
    let model = resolve_patch(model_patch, existing.and_then(|b| b.model.as_ref()));
    let effort = resolve_patch(effort_patch, existing.and_then(|b| b.effort.as_ref()));
    let fast = resolve_patch(fast_patch, existing.map(|b| &b.fast)).unwrap_or_default();

    let fallbacks =
        resolve_patch(fallbacks_patch, existing.map(|b| &b.fallbacks)).unwrap_or_default();

    let mut bot = BotConfig {
        id: id.clone(),
        name,
        description,
        provider,
        account,
        acp_profile,
        model,
        effort,
        fast,
        fallbacks,
        retired_memory: None,
        legacy_dir: None,
        profile_limit_bytes,
        log_window_bytes,
        references,
        skills: Vec::new(),
        team: Vec::new(),
    };
    // Only a changed seat is checked: editing a specialist whose account was removed since must
    // still succeed (deleting an environment never loses the specialist, ADR-0153).
    // Compared by field, since half a seat reads as none.
    if existing.map(seat_fields) != Some(seat_fields(&bot)) {
        let seat = bot.seat();
        if seat.is_none() && seat_fields(&bot) != (None, None, None, None, None, false, &[][..]) {
            return Err(StoreError::bad_request(text(
                "固定工位需要同时选好 CLI 和模型",
                "Choose both a CLI and a model for the dedicated Seat",
            )));
        }
        check_seat(root, seat.as_ref())?;
    }

    // ADR-0153: the first save on a v1/v2 file (or on no file yet) moves it to v3 inside a
    // verified write-quiescence window reusing the update guard, after the tray's own private
    // service and every live host connection report exactly the version this tray writes. Legacy
    // `dir` homes are copied into the specialist root first; their folders and the legacy bindings
    // stay as they were.
    let mut quiescence_window = None;
    let mut switch = None;
    if file.version < super::roots::BOTS_VERSION {
        quiescence_window = Some(enter_quiescence(root, quiescence)?);
        // Re-read under quiescence to ensure no external concurrent change or future version.
        file = read_bots(root)?;
        existing_pos = locate(&file)?;
        switch = Some(super::roots::begin(root, home, &mut file, None)?);
    }
    // Every tray-side Bot asset write holds the lock the service writes under (a move already
    // holds it inside `switch`).
    let _assets = if switch.is_none() {
        // A v3 root already in use must still be one the service accepts.
        super::roots::check_current_root(root, home, &file)?;
        Some(super::roots::AssetsLock::for_write(root)?)
    } else {
        None
    };
    let existing = existing_pos.map(|pos| &file.bots[pos]);

    let bots_root = file.bots_root(home);
    if existing.is_none() && payload["auto_id"] == true {
        bot.id = reserve_bot_home(&file, home, &bots_root, &id)?;
    }
    let legacy_dir = existing
        .and_then(|b| b.legacy_dir.clone())
        .filter(|dir| Path::new(dir).is_absolute());
    let dir_buf = legacy_dir
        .as_deref()
        .map_or_else(|| bot_home(&bots_root, &bot.id), PathBuf::from);
    let dir_path = dir_buf.as_path();
    check_no_escaping_symlinks(dir_path, home, &bots_root).map_err(StoreError::bad_request)?;
    if let Some(other) = file.bots.iter().enumerate().find_map(|(idx, other)| {
        (existing_pos != Some(idx) && dirs_overlap(dir_path, &other.home(&bots_root)))
            .then_some(other)
    }) {
        return Err(StoreError::conflict(
            text(
                &format!(
                    "目录 `{}` 与 Bot `{}` 的目录相同或存在嵌套重叠",
                    dir_path.display(),
                    other.id
                ),
                &format!(
                    "Directory `{}` overlaps the directory for Specialist `{}`",
                    dir_path.display(),
                    other.id
                ),
            )
            .to_owned(),
        ));
    }
    let previous_provider = existing.and_then(|b| b.provider);
    let members = existing.map_or_else(Vec::new, |b| b.team.clone());
    let bot_skills = match skills_patch {
        FieldPatch::Omit => existing.map_or_else(Vec::new, |b| b.skills.clone()),
        FieldPatch::Clear => Vec::new(),
        FieldPatch::Set(list) => list,
    };
    bot.legacy_dir = legacy_dir;
    bot.skills = bot_skills;
    bot.team = members;

    if let Some(touched) = touched_home {
        *touched = true;
    }
    prepare_home(dir_path)?;
    if let Some(text) = persona_text {
        write_persona(dir_path, PERSONA_FILENAME, text)?;
    } else if let Some(old_provider) = previous_provider
        && bot.provider != Some(old_provider)
    {
        // V-D4: when an existing bot's legacy `provider` is cleared or changed without submitting
        // `persona_text`, preserve its legacy persona by materializing `PERSONA.md` before saving
        // so the persona remains readable after the old provider reference leaves `bots.json`.
        let persona_path =
            resolve_within_dir(dir_path, &[PERSONA_FILENAME]).map_err(StoreError::bad_request)?;
        if !plain_file(&persona_path) {
            let legacy_name = old_provider.persona_filename();
            let legacy_path =
                resolve_within_dir(dir_path, &[legacy_name]).map_err(StoreError::bad_request)?;
            if plain_file(&legacy_path) {
                let legacy_text = fs::read_to_string(&legacy_path).map_err(|err| {
                    StoreError::internal(
                        text(
                            &format!("无法读取旧人设文件 {legacy_name}：{err}"),
                            &format!("Cannot read the previous persona file {legacy_name}: {err}"),
                        )
                        .to_owned(),
                    )
                })?;
                write_persona(dir_path, PERSONA_FILENAME, &legacy_text)?;
            }
        }
    }

    match existing_pos {
        Some(pos) => file.bots[pos] = bot.clone(),
        None => file.bots.push(bot.clone()),
    }
    save_bots_doc(root, &file)?;
    if let Some(switch) = switch {
        switch.commit();
    }
    drop(quiescence_window);

    Ok(bot_view(&bot, &bots_root))
}

type SeatFields<'a> = (
    Option<Provider>,
    Option<&'a str>,
    Option<&'a str>,
    Option<&'a str>,
    Option<&'a str>,
    bool,
    &'a [Value],
);

fn seat_fields(bot: &BotConfig) -> SeatFields<'_> {
    (
        bot.provider,
        bot.account.as_deref(),
        bot.acp_profile.as_deref(),
        bot.model.as_deref(),
        bot.effort.as_deref(),
        bot.fast,
        &bot.fallbacks,
    )
}

/// Field order stops the heartbeat before the guard is cleared.
struct QuiescenceWindow<'a> {
    _heartbeat: crate::update::guard::GuardHeartbeat,
    _guard: FormatUpgradeGuard<'a>,
}

/// The verified write-quiescence window for changing the `bots.json` format or the specialist
/// root (ADR-0153): the update guard's draining state, kept fresh, plus the tray's private
/// service and every live host connection idle and reporting exactly the version this tray
/// writes. Dropping the returned window lifts the guard.
fn enter_quiescence<'a>(
    root: &'a Path,
    quiescence: Option<&UpgradeQuiescence<'_>>,
) -> Result<QuiescenceWindow<'a>, StoreError> {
    let version = super::roots::BOTS_VERSION;
    let Some(q) = quiescence else {
        return Err(StoreError::conflict(
            text(
                &format!("无法升级到 bots.json v{version}：缺少本机服务能力核验上下文"),
                &format!(
                    "Cannot upgrade to bots.json v{version}: the local service check is unavailable"
                ),
            )
            .to_owned(),
        ));
    };
    let guard_state =
        crate::update::guard::enter_format_upgrade(root, crate::update::INSTALL_VERSION)
            .map_err(StoreError::conflict)?;
    let cleanup = FormatUpgradeGuard {
        root,
        lease_id: guard_state.lease_id.clone(),
    };
    let heartbeat = crate::update::guard::GuardHeartbeat::start_with_lease(
        root.to_path_buf(),
        guard_state.lease_id.clone(),
    );
    let mut blockers = q
        .runtime
        .bots_format_preflight_blockers(root, q.app_data, q.tool_dirs);
    blockers.extend(crate::update::guard::preflight_connections_for_bots_format(
        root,
        guard_state.started_ms,
        q.wait_budget,
    ));
    if !blockers.is_empty() {
        let details = format_upgrade_blockers(&blockers);
        return Err(StoreError::conflict(text(
            &format!(
                "无法升级到 bots.json v{version}（需要写入静止窗口且排除旧版或不明版本的服务）：{details}"
            ),
            &format!(
                "Cannot upgrade to bots.json v{version} until writes stop and older or unrecognized services are ruled out: {details}"
            ),
        ).to_owned()));
    }
    Ok(QuiescenceWindow {
        _heartbeat: heartbeat,
        _guard: cleanup,
    })
}

/// Switch the specialist root to the empty folder `target` (ADR-0153): copy the current root and
/// any legacy homes there inside the quiescence window, then commit by saving `bots.json` v3.
/// The old root stays in place and is never treated as the latest copy again.
pub(crate) fn switch_root(
    root: &Path,
    home: &Path,
    target: &str,
    quiescence: Option<&UpgradeQuiescence<'_>>,
) -> Result<Value, StoreError> {
    let _guard = writing();
    if let Some(message) = super::roots::blocking_message(root) {
        return Err(StoreError::conflict(message));
    }
    let file = read_bots(root)?;
    let old_root = file.bots_root(home);
    // Surface target mistakes before pausing anything.
    super::roots::check_target_only(root, home, &file, target)?;
    let window = enter_quiescence(root, quiescence)?;
    let mut file = read_bots(root)?;
    let switch = super::roots::begin(root, home, &mut file, Some(target))?;
    save_bots_doc(root, &file)?;
    switch.commit();
    drop(window);
    Ok(json!({
        "ok": true,
        "root": file.bots_root(home).display().to_string(),
        "old_root": old_root.display().to_string(),
        "bots_version": file.version,
    }))
}

/// Create the Bot's home folder safely.
fn prepare_home(dir: &Path) -> Result<(), StoreError> {
    create_private_dir(dir).map_err(|err| {
        StoreError::internal(format!(
            "{}{err}",
            text(
                "无法创建 Bot 目录：",
                "Cannot create the Specialist directory: "
            )
        ))
    })?;
    if !plain_dir(dir) {
        return Err(StoreError::bad_request(text(
            "Bot 目录不是安全普通目录",
            "The Specialist directory is not a safe, regular directory",
        )));
    }
    Ok(())
}

/// The Bot's home when it is a plain folder right under `~/.agentnave-bots`, never a link.
fn deletable_bot_dir(bots: &Path, id: &str) -> Option<PathBuf> {
    let dir = bots.join(id);
    if !slug(id) || !plain_dir(bots) || !plain_dir(&dir) {
        return None;
    }
    dirs_same(&dir, &real(bots).join(id)).then_some(dir)
}

pub(crate) fn delete_bot(
    root: &Path,
    home: &Path,
    id: &str,
    remove_dir: bool,
) -> Result<bool, StoreError> {
    delete_bot_with(
        root,
        home,
        id,
        remove_dir,
        crate::library::save_library,
        save_bots_doc,
    )
}

pub(super) fn delete_bot_with<FLib, FBots>(
    root: &Path,
    home: &Path,
    id: &str,
    remove_dir: bool,
    save_lib: FLib,
    save_bots: FBots,
) -> Result<bool, StoreError>
where
    FLib: FnOnce(&Path, &crate::library::LibraryFile) -> Result<(), String>,
    FBots: FnOnce(&Path, &BotsFile) -> Result<(), StoreError>,
{
    let id = trim(id);
    if id.is_empty() {
        return Err(StoreError::bad_request(text(
            "缺少 Bot ID",
            "Missing Specialist ID",
        )));
    }
    if id == STEWARD_BOT_ID {
        return Err(StoreError::bad_request(text(
            "总管已停用，其历史与资产保留，不能删除",
            "The retired steward cannot be deleted. History and assets are preserved",
        )));
    }
    let _guard = writing();
    if let Some(message) = super::roots::blocking_message(root) {
        return Err(StoreError::conflict(message));
    }
    let _assets = super::roots::AssetsLock::for_write(root)?;
    let mut file = read_bots(root)?;
    let pos = file.bots.iter().position(|b| b.id == id).ok_or_else(|| {
        StoreError::not_found(
            text(
                &format!("找不到 Bot `{id}`"),
                &format!("Specialist `{id}` not found"),
            )
            .to_owned(),
        )
    })?;
    // Old rooms stay exactly as they were (ADR-0153): history only, exempt from cleanup.
    let removed = file.bots.remove(pos);
    team::forget(&mut file.bots, id);
    encode_bots_doc(&file)?;
    // Clean dependent `bot_mcps` in `library.json` before committing `bots.json` so a library
    // failure aborts cleanly without deleting the specialist or leaving an orphaned binding.
    let mut library = crate::library::read_library(root).map_err(|err| {
        StoreError::conflict(text(
            &format!(
                "未删除员工：{err}。请修复或移走 {} 后重试；移走会清空技能库、MCP 库和所有员工的 MCP 绑定，已存密钥仍留在 library-keys.json",
                root.join("library.json").display()
            ),
            &format!(
                "Specialist not deleted: {err}. Repair or move {} and try again. Moving it clears the Skill and MCP libraries and all Specialists' MCP assignments. Saved secrets remain in library-keys.json",
                root.join("library.json").display()
            ),
        ).to_owned())
    })?;
    let prev_library = if library.bot_mcps.remove(id).is_some() {
        let prev = fs::read(root.join("library.json")).map_err(|err| {
            StoreError::conflict(format!(
                "{}{err}",
                text(
                    "未删除员工：无法读取 library.json：",
                    "Specialist not deleted. Cannot read library.json: "
                )
            ))
        })?;
        save_lib(root, &library).map_err(|err| {
            StoreError::conflict(format!(
                "{}{err}",
                text(
                    "未删除员工：无法更新 library.json：",
                    "Specialist not deleted. Cannot update library.json: "
                )
            ))
        })?;
        Some(prev)
    } else {
        None
    };
    if let Err(err) = save_bots(root, &file) {
        if let Some(prev) = prev_library
            && let Err(rollback_err) =
                crate::data_files::write_atomic_bytes(root, "library.json", &prev)
        {
            return Err(StoreError {
                status: err.status,
                message: text(
                    &format!(
                        "{}（且回滚 library.json 失败：{rollback_err}）",
                        err.message
                    ),
                    &format!(
                        "{} (library.json rollback also failed: {rollback_err})",
                        err.message
                    ),
                )
                .to_owned(),
            });
        }
        return Err(err);
    }

    // A legacy `dir` lies outside the specialist root and is never deleted.
    let bots_root = file.bots_root(home);
    if remove_dir
        && removed.legacy_dir.is_none()
        && let Some(target) = deletable_bot_dir(&bots_root, &removed.id)
        && !file
            .bots
            .iter()
            .any(|other| dirs_overlap(&target, &other.home(&bots_root)))
    {
        fs::remove_dir_all(&target).map_err(|err| {
            StoreError::internal(text(
                &format!(
                    "员工已删除，但目录没有删掉，请手动删除 {}：{err}",
                    target.display()
                ),
                &format!(
                    "The Specialist was deleted, but the directory remains. Remove {} manually: {err}",
                    target.display()
                ),
            ).to_owned())
        })?;
        return Ok(true);
    }
    Ok(false)
}

pub(crate) fn find_bot(root: &Path, bot_id: &str) -> Result<BotConfig, StoreError> {
    let file = read_bots(root)?;
    file.bots
        .into_iter()
        .find(|b| b.id == bot_id)
        .ok_or_else(|| {
            StoreError::not_found(
                text(
                    &format!("找不到 Bot `{bot_id}`"),
                    &format!("Specialist `{bot_id}` not found"),
                )
                .to_owned(),
            )
        })
}

/// A Bot's home and the `bots.json` version it is read under, after the checks the service makes
/// before any use: a v3 root clear of the general memory root, and no link on the way.
fn find_bot_home(
    root: &Path,
    home: &Path,
    bot_id: &str,
) -> Result<(BotConfig, PathBuf, u8), StoreError> {
    let file = read_bots(root)?;
    let bots_root = file.bots_root(home);
    let version = file.version;
    let bot = file
        .bots
        .into_iter()
        .find(|b| b.id == bot_id)
        .ok_or_else(|| {
            StoreError::not_found(
                text(
                    &format!("找不到 Bot `{bot_id}`"),
                    &format!("Specialist `{bot_id}` not found"),
                )
                .to_owned(),
            )
        })?;
    if version == super::roots::BOTS_VERSION {
        super::roots::check_root_in_use(root, home, &bots_root)?;
    }
    let target_dir = bot.home(&bots_root);
    check_no_escaping_symlinks(&target_dir, home, &bots_root).map_err(StoreError::bad_request)?;
    Ok((bot, target_dir, version))
}

pub(crate) fn read_memory_overview(
    root: &Path,
    home: &Path,
    bot_id: &str,
) -> Result<Value, StoreError> {
    let bot_id = trim(bot_id);
    if bot_id.is_empty() {
        return Err(StoreError::bad_request("Missing bot parameter"));
    }
    let (bot, target_dir, version) = find_bot_home(root, home, bot_id)?;
    let profile_raw = read_regular_bytes(&target_dir, &["PROFILE.md"]).unwrap_or_default();
    let mut overview = json!({
        "bot": bot.id,
        "dir": target_dir.display().to_string(),
        "profile": String::from_utf8_lossy(&profile_raw),
        "profile_sha": sha256_hex(&profile_raw),
        "profile_bytes": profile_raw.len(),
        "profile_limit_bytes": bot.profile_limit_bytes.unwrap_or(DEFAULT_PROFILE_LIMIT_BYTES),
        "facts": read_log_facts(&target_dir),
        "export_prompt": IMPORT_EXPORT_PROMPT,
        "bots_version": version,
    });
    // v3 adds the verified methods and which projects have experience; no project's
    // observations are shown or merged here.
    if version == super::roots::BOTS_VERSION {
        let (methods_sha, methods) = read_methods(&target_dir);
        overview["methods_sha"] = json!(methods_sha);
        overview["methods"] = json!(methods);
        overview["projects"] = json!(list_projects(&target_dir));
    }
    Ok(overview)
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
        return Err(StoreError::bad_request("Missing bot parameter"));
    }
    let (_, private, version) = find_bot_home(root, home, bot_id)?;
    let capped = limit.clamp(1, MAX_RECALL_LIMIT);
    let words: Vec<String> = query.split_whitespace().map(|w| w.to_lowercase()).collect();
    if words.is_empty() || limit == 0 {
        return Ok(Vec::new());
    }
    let hit = |text: &str| {
        let folded = text.to_lowercase();
        words.iter().all(|word| folded.contains(word))
    };
    // As the service recalls without a task project: v3 searches verified methods and legacy
    // unscoped facts, each labelled, and never any project's observations.
    let scoped = version == super::roots::BOTS_VERSION;
    let mut matches: Vec<(String, Value)> = Vec::new();
    if scoped {
        for method in read_methods(&private).1 {
            let text = method["text"].as_str().unwrap_or_default();
            if hit(text) {
                let date = method["date"].as_str().unwrap_or_default().to_owned();
                let mut item = json!({ "scope": "method", "date": date, "text": text });
                if let Some(rel_file) = method["file"].as_str().filter(|s| !s.is_empty()) {
                    item["file"] = json!(rel_file);
                }
                matches.push((date, item));
            }
        }
    }
    let scope = if scoped { "legacy" } else { "private" };
    for fact in read_log_facts(&private) {
        let text = fact["text"].as_str().unwrap_or_default();
        if hit(text) {
            let date = fact["date"].as_str().unwrap_or_default().to_owned();
            matches.push((
                date.clone(),
                json!({ "scope": scope, "date": date, "fact_id": fact["fact_id"], "text": text }),
            ));
        }
    }
    // Newest first; equal dates keep source order, as the service's stable sort does.
    matches.sort_by(|a, b| b.0.cmp(&a.0));
    Ok(matches
        .into_iter()
        .take(capped)
        .map(|(_, val)| val)
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_method_line_supports_legacy_and_natural_markdown() {
        let legacy = parse_method_line(
            "- [2026-12-20] [m-1234abcd] [from:p-a/f-1] [evidence:pr-9] Use rustfmt before push",
        )
        .expect("legacy line parses");
        assert_eq!(legacy["date"], "2026-12-20");
        assert_eq!(legacy["method_id"], "m-1234abcd");
        assert_eq!(legacy["sources"], json!(["p-a/f-1"]));
        assert_eq!(legacy["evidence"], "pr-9");
        assert_eq!(legacy["text"], "Use rustfmt before push");

        let natural_dated =
            parse_method_line("- 发布前先跑契约回归（适用：跨端协议仓库） [2026-12-15]")
                .expect("natural dated line parses");
        assert_eq!(natural_dated["date"], "2026-12-15");
        assert_eq!(natural_dated["method_id"], "");
        assert_eq!(natural_dated["sources"], json!([]));
        assert_eq!(natural_dated["evidence"], "");
        assert_eq!(
            natural_dated["text"],
            "发布前先跑契约回归（适用：跨端协议仓库）"
        );

        let natural_undated =
            parse_method_line("- Always inspect lock ordering before refactoring")
                .expect("natural undated line parses");
        assert_eq!(natural_undated["date"], "");
        assert_eq!(natural_undated["method_id"], "");
        assert_eq!(
            natural_undated["text"],
            "Always inspect lock ordering before refactoring"
        );

        assert!(parse_method_line("-   ").is_none());
        assert!(parse_method_line("## Section heading").is_none());
        assert!(parse_method_line("plain paragraph").is_none());
    }

    #[test]
    fn read_methods_parses_mixed_legacy_and_natural_sections() {
        let dir = tempfile::tempdir().unwrap();
        let body = concat!(
            "# Cross-project methods\n",
            "- [2026-12-10] [m-deadbeef] [from:p-a/f-1] [evidence:ci:1] Legacy check\n",
            "\n",
            "## 契约与测试\n",
            "- 改跨进程合同先补双端夹具 [2026-12-15]\n",
            "- 手写补充说明无日期\n",
            "-   \n",
            "## 排障\n",
            "- [2026-12-11] [m-cafebabe] [from:p-b/f-2] [evidence:review:2] Legacy under section\n",
        );
        fs::write(dir.path().join(METHODS_FILE), body).unwrap();

        let (sha, methods) = read_methods(dir.path());
        assert_eq!(sha, sha256_hex(body.as_bytes()));
        assert_eq!(methods.len(), 4);

        assert_eq!(methods[0]["method_id"], "m-deadbeef");
        assert_eq!(methods[0]["text"], "Legacy check");
        assert!(methods[0].get("section").is_none());

        assert_eq!(methods[1]["method_id"], "");
        assert_eq!(methods[1]["date"], "2026-12-15");
        assert_eq!(methods[1]["text"], "改跨进程合同先补双端夹具");
        assert_eq!(methods[1]["section"], "契约与测试");

        assert_eq!(methods[2]["date"], "");
        assert_eq!(methods[2]["text"], "手写补充说明无日期");
        assert_eq!(methods[2]["section"], "契约与测试");

        assert_eq!(methods[3]["method_id"], "m-cafebabe");
        assert_eq!(methods[3]["text"], "Legacy under section");
        assert_eq!(methods[3]["section"], "排障");
    }

    #[test]
    fn read_methods_includes_one_level_subpages_and_skips_index_lines() {
        let dir = tempfile::tempdir().unwrap();
        let main_body = concat!(
            "# Cross-project methods\n",
            "- 核心总原则先测再改 [2026-12-15]\n",
            "\n",
            "## 子页目录\n",
            "- methods/rust.md — Rust 构建与排障\n",
        );
        fs::write(dir.path().join(METHODS_FILE), main_body).unwrap();
        let sub_dir = dir.path().join("methods");
        fs::create_dir_all(&sub_dir).unwrap();
        fs::write(
            sub_dir.join("rust.md"),
            "---\ndescription: Rust 构建与排障\n---\n\n- clippy 开全警告 [2026-12-15]\n",
        )
        .unwrap();
        fs::write(
            sub_dir.join(".hidden.md"),
            "- should be ignored [2026-12-15]\n",
        )
        .unwrap();

        let (sha, methods) = read_methods(dir.path());
        assert_eq!(sha, sha256_hex(main_body.as_bytes()));
        assert_eq!(methods.len(), 2);
        assert_eq!(methods[0]["text"], "核心总原则先测再改");
        assert!(methods[0].get("file").is_none());
        assert_eq!(methods[1]["text"], "clippy 开全警告");
        assert_eq!(methods[1]["file"], "methods/rust.md");
    }

    #[test]
    fn recall_local_preserves_subpage_file_field() {
        let dir = tempfile::tempdir().unwrap();
        let data_root = dir.path().join("data");
        let home = dir.path().join("home");
        let bots_root = dir.path().join("bots");
        let bot_dir = bots_root.join("coder");
        let sub_dir = bot_dir.join("methods");
        fs::create_dir_all(&data_root).unwrap();
        fs::create_dir_all(&home).unwrap();
        fs::create_dir_all(&sub_dir).unwrap();
        fs::write(
            data_root.join("bots.json"),
            json!({
                "version": 3,
                "root": bots_root.to_string_lossy(),
                "bots": [{"id": "coder", "name": "Coder", "description": "dev"}],
            })
            .to_string(),
        )
        .unwrap();
        fs::write(
            bot_dir.join(METHODS_FILE),
            "- 核心总原则 [2026-12-15]\n\n## 子页目录\n- methods/rust.md — Rust\n",
        )
        .unwrap();
        fs::write(
            sub_dir.join("rust.md"),
            "---\ndescription: Rust\n---\n\n- clippy 必开全警告 [2026-12-15]\n",
        )
        .unwrap();

        let hits = recall_local(&data_root, &home, "coder", "clippy", 10).unwrap();
        assert_eq!(hits.len(), 1);
        assert_eq!(hits[0]["scope"], "method");
        assert_eq!(hits[0]["file"], "methods/rust.md");
        assert_eq!(hits[0]["text"], "clippy 必开全警告");
    }
}
