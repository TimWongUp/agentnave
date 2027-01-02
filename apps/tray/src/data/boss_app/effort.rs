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
/// Bounded backward search on cold cache / shrink so long Codex turns (where `turn_context`
/// precedes >256 KiB of tool output) still resolve without scanning unbounded huge files.
/// 8 × 256 KiB = 2 MiB worst-case cold read; warm polls only read the 256 KiB tail (or 0 B on
/// unchanged metadata) and retain the cached effort when a growing file has no new header in tail.
const MAX_BACK_CHUNKS: usize = 8;

#[derive(Clone, Debug, PartialEq, Eq)]
enum Scan {
    Found(Option<String>),
    Missing,
}

#[derive(Clone)]
struct CachedEffort {
    len: u64,
    modified: Option<SystemTime>,
    read_at: Instant,
    effort: Option<String>,
}

static CACHE: LazyLock<Mutex<HashMap<PathBuf, CachedEffort>>> = LazyLock::new(Mutex::default);

pub(super) fn claude(file: &Path, files: &mut super::SessionFiles) -> Option<String> {
    cached(file, files, |file, len, floor, chunks| {
        scan_back(file, len, floor, chunks, parse_claude)
    })
}

pub(super) fn codex(file: &Path, files: &mut super::SessionFiles) -> Option<String> {
    // Archived `.zst` rollouts are not streamed in full just for an effort label.
    if file_name(file).ends_with(".zst") || file_name(file).ends_with(".zstd") {
        return None;
    }
    cached(file, files, |file, len, floor, chunks| {
        scan_back(file, len, floor, chunks, parse_codex)
    })
}

pub(super) fn pi(file: &Path, files: &mut super::SessionFiles) -> Option<String> {
    cached(file, files, |file, len, floor, chunks| {
        scan_back(file, len, floor, chunks, parse_pi)
    })
}

fn cached(
    file: &Path,
    files: &mut super::SessionFiles,
    read: impl FnOnce(&Path, u64, u64, usize) -> std::io::Result<Scan>,
) -> Option<String> {
    let meta = files.stamp(file)?;
    let (len, modified) = (meta.len, meta.modified);
    let known = CACHE
        .lock()
        .unwrap_or_else(|p| p.into_inner())
        .get(file)
        .cloned();
    if let Some(entry) = &known
        && ((entry.len == len && entry.modified == modified)
            || entry.read_at.elapsed() < EFFORT_READ_TTL)
    {
        return entry.effort.clone();
    }
    let growing = known.as_ref().is_some_and(|entry| len >= entry.len);
    // On file growth, scan back across the newly appended range down to the previous `len`
    // (still bounded by MAX_BACK_CHUNKS = 2 MiB): normal small deltas read 1 chunk, while a burst
    // >256 KiB containing a new turn_context near its start is not missed.
    let floor = if growing {
        known.as_ref().map_or(0, |entry| entry.len)
    } else {
        0
    };
    let effort = match read(file, len, floor, MAX_BACK_CHUNKS).ok()? {
        Scan::Found(found) => found,
        Scan::Missing if growing => known.and_then(|entry| entry.effort),
        Scan::Missing => None,
    };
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

#[cfg(test)]
pub(super) fn expire_cache_for_test(file: &Path) {
    if let Some(entry) = CACHE
        .lock()
        .unwrap_or_else(|p| p.into_inner())
        .get_mut(file)
    {
        entry.read_at -= EFFORT_READ_TTL + Duration::from_secs(1);
    }
}

fn scan_back(
    path: &Path,
    len: u64,
    floor: u64,
    max_chunks: usize,
    parse: impl Fn(&[u8]) -> Scan,
) -> std::io::Result<Scan> {
    let mut file = fs::File::open(path)?;
    let mut end = len;
    let mut chunk = Vec::new();
    for _ in 0..max_chunks {
        if end == 0 {
            break;
        }
        let start = end.saturating_sub(WINDOW);
        let size = (end - start) as usize;
        chunk.clear();
        file.seek(SeekFrom::Start(start))?;
        (&mut file).take(size as u64).read_to_end(&mut chunk)?;
        // When starting mid-file, skip a potentially split leading line and include it in the
        // preceding chunk so a boundary-straddling record is still parsed intact.
        let (slice, next_end) = if start > 0 {
            if let Some(nl) = chunk.iter().position(|&b| b == b'\n') {
                (&chunk[nl + 1..], start + nl as u64)
            } else {
                (&chunk[..0], start)
            }
        } else {
            (&chunk[..], 0)
        };
        if let found @ Scan::Found(_) = parse(slice) {
            return Ok(found);
        }
        // Stop once the chunk has reached strictly before `floor` (or file start), ensuring any
        // record starting at `floor` was already parsed intact.
        if start < floor || start == 0 {
            break;
        }
        end = next_end;
    }
    Ok(Scan::Missing)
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

fn parse_claude(chunk: &[u8]) -> Scan {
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
        return Scan::Found(clean_effort(
            entry["perTurnEffort"]
                .as_str()
                .or_else(|| entry["effort"].as_str())
                .or_else(|| entry["message"]["output_config"]["effort"].as_str()),
        ));
    }
    Scan::Missing
}

fn parse_codex(chunk: &[u8]) -> Scan {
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
        return Scan::Found(clean_effort(
            payload["effort"]
                .as_str()
                .or_else(|| payload["thread_settings"]["reasoning_effort"].as_str())
                .or_else(|| payload["collaboration_mode"]["settings"]["reasoning_effort"].as_str()),
        ));
    }
    Scan::Missing
}

fn parse_pi(chunk: &[u8]) -> Scan {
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
        return Scan::Found(clean_effort(
            message["thinkingLevel"]
                .as_str()
                .or_else(|| entry["thinkingLevel"].as_str()),
        ));
    }
    Scan::Missing
}
