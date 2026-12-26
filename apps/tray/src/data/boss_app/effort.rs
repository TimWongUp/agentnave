//! Real supervisor effort levels read from existing local CLI session records without scanning
//! whole files: Claude Code (`effort` / `perTurnEffort` on main `assistant` lines), Codex
//! (`payload.effort` / `reasoning_effort` on `turn_context` lines), and Pi
//! (`message.thinkingLevel` on `assistant` lines). Hosts without a recorded effort return `None`.

use std::collections::HashMap;
use std::fs;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::{LazyLock, Mutex};
use std::time::{Duration, Instant, SystemTime};

use serde_json::Value;

use super::{WINDOW, file_name};

const EFFORT_READ_TTL: Duration = Duration::from_secs(5);

#[derive(Clone)]
struct CachedEffort {
    len: u64,
    modified: Option<SystemTime>,
    read_at: Instant,
    effort: Option<String>,
}

static CACHE: LazyLock<Mutex<HashMap<PathBuf, CachedEffort>>> = LazyLock::new(Mutex::default);

pub(super) fn claude(file: &Path) -> Option<String> {
    cached(file, |file, len| tail(file, len, parse_claude))
}

pub(super) fn codex(file: &Path) -> Option<String> {
    // Archived `.zst` rollouts are not streamed in full just for an effort label.
    if file_name(file).ends_with(".zst") || file_name(file).ends_with(".zstd") {
        return None;
    }
    cached(file, |file, len| tail(file, len, parse_codex))
}

pub(super) fn pi(file: &Path) -> Option<String> {
    cached(file, |file, len| tail(file, len, parse_pi))
}

fn cached(
    file: &Path,
    read: impl FnOnce(&Path, u64) -> std::io::Result<Option<String>>,
) -> Option<String> {
    let meta = fs::metadata(file).ok()?;
    let (len, modified) = (meta.len(), meta.modified().ok());
    let known = CACHE
        .lock()
        .unwrap_or_else(|p| p.into_inner())
        .get(file)
        .cloned();
    if let Some(entry) = known
        && ((entry.len == len && entry.modified == modified)
            || entry.read_at.elapsed() < EFFORT_READ_TTL)
    {
        return entry.effort;
    }
    let effort = read(file, len).ok()?;
    CACHE.lock().unwrap_or_else(|p| p.into_inner()).insert(
        file.to_owned(),
        CachedEffort {
            len,
            modified,
            read_at: Instant::now(),
            effort: effort.clone(),
        },
    );
    effort
}

fn tail(
    path: &Path,
    len: u64,
    parse: impl Fn(&[u8]) -> Option<String>,
) -> std::io::Result<Option<String>> {
    let mut file = fs::File::open(path)?;
    let mut chunk = Vec::new();
    file.seek(SeekFrom::Start(len.saturating_sub(WINDOW)))?;
    file.take(WINDOW).read_to_end(&mut chunk)?;
    Ok(parse(&chunk))
}

fn clean_effort(value: Option<&str>) -> Option<String> {
    let raw = value?;
    if raw.len() > 40 || raw.chars().any(char::is_control) {
        return None;
    }
    let trimmed = raw.trim();
    (!trimmed.is_empty() && !matches!(trimmed, "unknown" | "<synthetic>"))
        .then(|| trimmed.to_owned())
}

fn contains(line: &[u8], needle: &[u8]) -> bool {
    line.windows(needle.len()).any(|window| window == needle)
}

fn parse_claude(chunk: &[u8]) -> Option<String> {
    for line in chunk.split(|&b| b == b'\n').rev() {
        if !contains(line, b"\"assistant\"") {
            continue;
        }
        let Ok(entry) = serde_json::from_slice::<Value>(line) else {
            continue;
        };
        if entry["type"] != "assistant"
            || entry["isSidechain"] == Value::Bool(true)
            || !entry["parent_tool_use_id"].is_null()
        {
            continue;
        }
        // Only count real main-assistant responses (skip entries without a real model).
        let model = entry["message"]["model"].as_str().map(str::trim);
        if model.is_none_or(|m| m.is_empty() || matches!(m, "unknown" | "<synthetic>")) {
            continue;
        }
        return clean_effort(
            entry["perTurnEffort"]
                .as_str()
                .or_else(|| entry["effort"].as_str())
                .or_else(|| entry["message"]["output_config"]["effort"].as_str()),
        );
    }
    None
}

fn parse_codex(chunk: &[u8]) -> Option<String> {
    for line in chunk.split(|&b| b == b'\n').rev() {
        if !contains(line, b"\"turn_context\"") {
            continue;
        }
        let Ok(entry) = serde_json::from_slice::<Value>(line) else {
            continue;
        };
        if entry["type"] != "turn_context" {
            continue;
        }
        let payload = &entry["payload"];
        let model = payload["model"].as_str().map(str::trim);
        if model.is_none_or(|m| m.is_empty() || matches!(m, "unknown" | "<synthetic>")) {
            continue;
        }
        return clean_effort(
            payload["effort"]
                .as_str()
                .or_else(|| payload["thread_settings"]["reasoning_effort"].as_str())
                .or_else(|| payload["collaboration_mode"]["settings"]["reasoning_effort"].as_str()),
        );
    }
    None
}

fn parse_pi(chunk: &[u8]) -> Option<String> {
    for line in chunk.split(|&b| b == b'\n').rev() {
        if !contains(line, b"\"assistant\"") {
            continue;
        }
        let Ok(entry) = serde_json::from_slice::<Value>(line) else {
            continue;
        };
        let message = &entry["message"];
        if message["role"] != "assistant" {
            continue;
        }
        let model = message["responseModel"]
            .as_str()
            .or_else(|| message["model"].as_str())
            .map(str::trim);
        if model.is_none_or(|m| m.is_empty() || matches!(m, "unknown" | "<synthetic>")) {
            continue;
        }
        return clean_effort(
            message["thinkingLevel"]
                .as_str()
                .or_else(|| entry["thinkingLevel"].as_str()),
        );
    }
    None
}
