//! The names the CLIs themselves give a chat, read from their session records and never written
//! back (ADR-0103). Claude Code appends `custom-title` (the user named it) and `ai-title` (it
//! named the chat itself) entries to the transcript; Codex lists each chat's `thread_name` in
//! `session_index.jsonl`. Anything unreadable is simply no title.

use std::collections::HashMap;
use std::fs;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock, Mutex};
use std::time::{Duration, Instant, SystemTime};

use super::WINDOW;

/// A chat's name in its CLI, and whether the user chose it there (else the CLI wrote it).
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub(crate) struct CliTitle {
    pub text: String,
    pub custom: bool,
}

/// Minimum interval between actual re-reads of a growing title file.
const TITLE_READ_TTL: Duration = Duration::from_secs(5);

#[derive(Clone)]
struct CachedTitle {
    len: u64,
    modified: Option<SystemTime>,
    read_at: Instant,
    title: Option<CliTitle>,
}

type ClaudeCache = Mutex<HashMap<PathBuf, CachedTitle>>;
static CLAUDE: LazyLock<ClaudeCache> = LazyLock::new(Mutex::default);

/// A Codex session index read whole, with the length and time it was read at.
struct Index {
    len: u64,
    modified: Option<SystemTime>,
    names: Arc<HashMap<String, String>>,
}
static CODEX: LazyLock<Mutex<HashMap<PathBuf, Index>>> = LazyLock::new(Mutex::default);

/// The title in a Claude Code transcript: the user's own when there is one, else Claude's. A
/// transcript repeats its title entries as it grows, so the last 256 KiB hold the latest ones;
/// the first 256 KiB are looked at only when those have none.
pub(crate) fn claude(file: &Path, files: &mut super::SessionFiles) -> Option<CliTitle> {
    cached(file, files, |file, len| windows(file, len, claude_entries))
}

/// The name a Pi session was given (`session_info`), by the same windows of the session file.
pub(super) fn pi(file: &Path, files: &mut super::SessionFiles) -> Option<CliTitle> {
    cached(file, files, |file, len| windows(file, len, pi_entries))
}

/// What `read` finds in a record, read again only when the record changed and the throttle
/// window has elapsed.
pub(super) fn cached(
    file: &Path,
    files: &mut super::SessionFiles,
    read: impl FnOnce(&Path, u64) -> std::io::Result<Option<CliTitle>>,
) -> Option<CliTitle> {
    cached_with(file, files, TITLE_READ_TTL, read)
}

pub(super) fn cached_with(
    file: &Path,
    files: &mut super::SessionFiles,
    ttl: Duration,
    read: impl FnOnce(&Path, u64) -> std::io::Result<Option<CliTitle>>,
) -> Option<CliTitle> {
    let meta = files.stamp(file)?;
    let (len, modified) = (meta.len, meta.modified);
    let known = CLAUDE
        .lock()
        .unwrap_or_else(|p| p.into_inner())
        .get(file)
        .cloned();
    if let Some(entry) = known
        && ((entry.len == len && entry.modified == modified) || entry.read_at.elapsed() < ttl)
    {
        return entry.title;
    }
    let title = read(file, len).ok()?;
    CLAUDE.lock().unwrap_or_else(|p| p.into_inner()).insert(
        file.to_owned(),
        CachedTitle {
            len,
            modified,
            read_at: Instant::now(),
            title: title.clone(),
        },
    );
    title
}

/// The title `parse` finds in the last 256 KiB of a record, checking the first 256 KiB too when
/// the tail has no user-given name so an early `custom-title` is not masked by a later `ai-title`.
fn windows(
    file: &Path,
    len: u64,
    parse: impl Fn(&[u8]) -> Option<CliTitle>,
) -> std::io::Result<Option<CliTitle>> {
    let mut file = fs::File::open(file)?;
    let mut chunk = Vec::new();
    file.seek(SeekFrom::Start(len.saturating_sub(WINDOW)))?;
    (&mut file).take(WINDOW).read_to_end(&mut chunk)?;
    let found = parse(&chunk);
    if found.as_ref().is_some_and(|title| title.custom) || len <= WINDOW {
        return Ok(found);
    }
    chunk.clear();
    file.seek(SeekFrom::Start(0))?;
    file.take(WINDOW).read_to_end(&mut chunk)?;
    let head = parse(&chunk);
    Ok(match (found, head) {
        (_, Some(head)) if head.custom => Some(head),
        (Some(tail), _) => Some(tail),
        (None, head) => head,
    })
}

/// The latest `session_info` name in a stretch of Pi session lines; the user gave it with /name.
fn pi_entries(chunk: &[u8]) -> Option<CliTitle> {
    let mut named = None;
    for line in chunk.split(|&byte| byte == b'\n') {
        if !line.windows(12).any(|window| window == b"session_info") {
            continue;
        }
        let Ok(entry) = serde_json::from_slice::<serde_json::Value>(line) else {
            continue;
        };
        if entry["type"] == "session_info"
            && let Some(name) = entry["name"].as_str().map(str::trim)
            && !name.is_empty()
        {
            named = Some(name.to_owned());
        }
    }
    named.map(|text| CliTitle { text, custom: true })
}

/// The latest `custom-title` and `ai-title` entries in a stretch of transcript lines.
fn claude_entries(chunk: &[u8]) -> Option<CliTitle> {
    let (mut custom, mut auto) = (None, None);
    for line in chunk.split(|&byte| byte == b'\n') {
        let mentions = |key: &[u8]| line.windows(key.len()).any(|window| window == key);
        if !(mentions(b"customTitle") || mentions(b"aiTitle")) {
            continue;
        }
        // A window that starts mid-line leaves a fragment that does not parse; it is skipped.
        let Ok(entry) = serde_json::from_slice::<serde_json::Value>(line) else {
            continue;
        };
        let text = |key: &str| {
            entry[key]
                .as_str()
                .map(str::trim)
                .filter(|text| !text.is_empty())
                .map(str::to_owned)
        };
        match entry["type"].as_str() {
            Some("custom-title") => custom = text("customTitle").or(custom),
            Some("ai-title") => auto = text("aiTitle").or(auto),
            _ => {}
        }
    }
    custom
        .map(|text| CliTitle { text, custom: true })
        .or(auto.map(|text| CliTitle {
            text,
            custom: false,
        }))
}

/// The thread name Codex lists for a session in any of its homes.
pub(crate) fn codex(
    homes: &[PathBuf],
    id: &str,
    files: &mut super::SessionFiles,
) -> Option<CliTitle> {
    homes.iter().find_map(|home| {
        let names = codex_index(&home.join("session_index.jsonl"), files)?;
        let text = names.get(id)?.clone();
        Some(CliTitle {
            text,
            custom: false,
        })
    })
}

/// Every thread name in an index, the latest line of an id winning; read again only when the
/// file has changed.
fn codex_index(
    path: &Path,
    files: &mut super::SessionFiles,
) -> Option<Arc<HashMap<String, String>>> {
    let meta = files.stamp(path)?;
    let (len, modified) = (meta.len, meta.modified);
    let mut cache = CODEX.lock().unwrap_or_else(|p| p.into_inner());
    if let Some(index) = cache.get(path)
        && index.len == len
        && index.modified == modified
    {
        return Some(index.names.clone());
    }
    let text = fs::read_to_string(path).ok()?;
    let mut names = HashMap::new();
    for line in text.lines() {
        let Ok(entry) = serde_json::from_str::<serde_json::Value>(line) else {
            continue;
        };
        if let (Some(id), Some(name)) = (entry["id"].as_str(), entry["thread_name"].as_str())
            && !name.trim().is_empty()
        {
            names.insert(id.to_owned(), name.trim().to_owned());
        }
    }
    let names = Arc::new(names);
    cache.insert(
        path.to_owned(),
        Index {
            len,
            modified,
            names: names.clone(),
        },
    );
    Some(names)
}
