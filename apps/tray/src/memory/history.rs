use super::l0::write_bytes_atomic;
use crate::bots::store::{plain_dir, plain_entry, plain_file};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fs;
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

pub const HISTORY_DIR: &str = "memory-history";
pub const GENERAL_LOG: &str = "general.jsonl";
const BASELINE_FILE: &str = "baseline.json";
pub const HISTORY_DAYS: i64 = 90;
pub const HISTORY_MAX_LINES: usize = 1000;
const DP_MAX_LINES: usize = 2500;
/// Pages larger than this stay out of the baseline and the change history.
pub const MAX_TRACKED_BYTES: u64 = 256 * 1024;

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct FileSig {
    pub modified: Option<SystemTime>,
    pub size: u64,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub(crate) struct Baseline {
    pub root: String,
    pub files: BTreeMap<String, String>,
}

/// Collect `(relative_posix_path -> FileSig)` for all `.md` files under `memory_root`, subpages
/// included, excluding `.`-prefixed dirs/files, symlinks and junctions.
pub(crate) fn scan_signatures(memory_root: &Path) -> BTreeMap<String, FileSig> {
    let mut sigs = BTreeMap::new();
    if !plain_dir(memory_root) {
        return sigs;
    }
    let mut stack = vec![(memory_root.to_path_buf(), String::new())];
    while let Some((dir, prefix)) = stack.pop() {
        let Ok(read_dir) = fs::read_dir(&dir) else {
            continue;
        };
        for item in read_dir.flatten() {
            // `DirEntry::metadata` does not follow links; junctions are refused like symlinks.
            let Ok(meta) = item.metadata() else {
                continue;
            };
            if !plain_entry(&meta) {
                continue;
            }
            let name = item.file_name().to_string_lossy().into_owned();
            if name.starts_with('.') {
                continue;
            }
            let rel = if prefix.is_empty() {
                name.clone()
            } else {
                format!("{prefix}/{name}")
            };
            if meta.is_dir() {
                stack.push((item.path(), rel));
            } else if meta.is_file()
                && Path::new(&name)
                    .extension()
                    .is_some_and(|ext| ext.eq_ignore_ascii_case("md"))
            {
                sigs.insert(
                    rel,
                    FileSig {
                        modified: meta.modified().ok(),
                        size: meta.len(),
                    },
                );
            }
        }
    }
    sigs
}

/// Read all watched `.md` file contents under `memory_root` (matching `scan_signatures`), except
/// pages over `MAX_TRACKED_BYTES`, whose relative paths come back separately.
pub(crate) fn read_contents(memory_root: &Path) -> (BTreeMap<String, String>, BTreeSet<String>) {
    let sigs = scan_signatures(memory_root);
    let mut out = BTreeMap::new();
    let mut oversized = BTreeSet::new();
    for (rel, sig) in &sigs {
        if sig.size > MAX_TRACKED_BYTES {
            oversized.insert(rel.clone());
            continue;
        }
        let full = rel
            .split('/')
            .fold(memory_root.to_path_buf(), |p, part| p.join(part));
        if plain_file(&full)
            && let Ok(text) = fs::read_to_string(&full)
        {
            out.insert(rel.clone(), text);
        }
    }
    (out, oversized)
}

fn non_blank_lines(text: &str) -> Vec<&str> {
    text.strip_prefix('\u{feff}')
        .unwrap_or(text)
        .lines()
        .map(|line| line.strip_suffix('\r').unwrap_or(line))
        .filter(|line| !line.trim().is_empty())
        .collect()
}

/// Compute `(added, removed)` non-blank lines between `old` and `new`, preserving line order.
pub(crate) fn diff_lines(old: &str, new: &str) -> (Vec<String>, Vec<String>) {
    let old_lines = non_blank_lines(old);
    let new_lines = non_blank_lines(new);

    let mut prefix = 0;
    while prefix < old_lines.len()
        && prefix < new_lines.len()
        && old_lines[prefix] == new_lines[prefix]
    {
        prefix += 1;
    }
    let mut suffix = 0;
    while suffix + prefix < old_lines.len()
        && suffix + prefix < new_lines.len()
        && old_lines[old_lines.len() - 1 - suffix] == new_lines[new_lines.len() - 1 - suffix]
    {
        suffix += 1;
    }

    let old_mid = &old_lines[prefix..old_lines.len() - suffix];
    let new_mid = &new_lines[prefix..new_lines.len() - suffix];
    if old_mid.is_empty() && new_mid.is_empty() {
        return (Vec::new(), Vec::new());
    }
    if old_mid.is_empty() {
        return (
            new_mid.iter().map(|s| (*s).to_owned()).collect(),
            Vec::new(),
        );
    }
    if new_mid.is_empty() {
        return (
            Vec::new(),
            old_mid.iter().map(|s| (*s).to_owned()).collect(),
        );
    }

    if old_mid.len() <= DP_MAX_LINES && new_mid.len() <= DP_MAX_LINES {
        return lcs_diff(old_mid, new_mid);
    }

    // Fallback for huge files when the changed middle exceeds DP_MAX_LINES.
    let mut counts: HashMap<&str, isize> = HashMap::new();
    for &line in old_mid {
        *counts.entry(line).or_default() += 1;
    }
    let mut added = Vec::new();
    for &line in new_mid {
        let entry = counts.entry(line).or_default();
        if *entry > 0 {
            *entry -= 1;
        } else {
            added.push(line.to_owned());
        }
    }
    let mut new_counts: HashMap<&str, isize> = HashMap::new();
    for &line in new_mid {
        *new_counts.entry(line).or_default() += 1;
    }
    let mut removed = Vec::new();
    for &line in old_mid {
        let entry = new_counts.entry(line).or_default();
        if *entry > 0 {
            *entry -= 1;
        } else {
            removed.push(line.to_owned());
        }
    }
    (added, removed)
}

fn lcs_diff(old: &[&str], new: &[&str]) -> (Vec<String>, Vec<String>) {
    let n = old.len();
    let m = new.len();
    let cols = m + 1;
    let mut dp = vec![0u32; (n + 1) * cols];
    for i in (0..n).rev() {
        for j in (0..m).rev() {
            dp[i * cols + j] = if old[i] == new[j] {
                dp[(i + 1) * cols + (j + 1)] + 1
            } else {
                dp[(i + 1) * cols + j].max(dp[i * cols + (j + 1)])
            };
        }
    }
    let mut added = Vec::new();
    let mut removed = Vec::new();
    let (mut i, mut j) = (0, 0);
    while i < n && j < m {
        if old[i] == new[j] {
            i += 1;
            j += 1;
        } else if dp[(i + 1) * cols + j] >= dp[i * cols + (j + 1)] {
            removed.push(old[i].to_owned());
            i += 1;
        } else {
            added.push(new[j].to_owned());
            j += 1;
        }
    }
    while i < n {
        removed.push(old[i].to_owned());
        i += 1;
    }
    while j < m {
        added.push(new[j].to_owned());
        j += 1;
    }
    (added, removed)
}

pub(crate) fn diff_file_maps(
    old: &BTreeMap<String, String>,
    new: &BTreeMap<String, String>,
) -> Vec<(String, Vec<String>, Vec<String>)> {
    let mut keys: Vec<&str> = old.keys().chain(new.keys()).map(String::as_str).collect();
    keys.sort_unstable();
    keys.dedup();
    let mut diffs = Vec::new();
    for file in keys {
        let before = old.get(file).map_or("", String::as_str);
        let after = new.get(file).map_or("", String::as_str);
        if before == after {
            continue;
        }
        let (added, removed) = diff_lines(before, after);
        if !added.is_empty() || !removed.is_empty() {
            diffs.push((file.to_owned(), added, removed));
        }
    }
    diffs
}

pub(crate) fn load_baseline(data_root: &Path) -> Option<Baseline> {
    let path = data_root.join(HISTORY_DIR).join(BASELINE_FILE);
    let meta = fs::symlink_metadata(&path).ok()?;
    if meta.file_type().is_symlink() || !meta.is_file() {
        return None;
    }
    let bytes = fs::read(&path).ok()?;
    serde_json::from_slice(&bytes).ok()
}

pub(crate) fn save_baseline(data_root: &Path, baseline: &Baseline) -> Result<(), String> {
    let dir = data_root.join(HISTORY_DIR);
    crate::data_files::create_private_dir(&dir)
        .map_err(|error| format!("无法创建历史目录：{error}"))?;
    let path = dir.join(BASELINE_FILE);
    let bytes =
        serde_json::to_vec(baseline).map_err(|error| format!("无法序列化记忆基线：{error}"))?;
    write_bytes_atomic(&path, &bytes)
}

pub(crate) fn now_us() -> i64 {
    i64::try_from(
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_micros(),
    )
    .unwrap_or(i64::MAX)
}

/// Append per-file `"file-change"` diffs to `<data_root>/memory-history/general.jsonl` and
/// prune existing lines to at most 90 days and 1000 lines.
pub(crate) fn append_and_prune(
    data_root: &Path,
    entries: &[(String, Vec<String>, Vec<String>)],
    now: i64,
) -> Result<(), String> {
    let filtered: Vec<_> = entries
        .iter()
        .filter(|(_, added, removed)| !added.is_empty() || !removed.is_empty())
        .collect();
    if filtered.is_empty() {
        return Ok(());
    }
    let dir = data_root.join(HISTORY_DIR);
    crate::data_files::create_private_dir(&dir)
        .map_err(|error| format!("无法创建历史目录：{error}"))?;
    let path = dir.join(GENERAL_LOG);
    let cutoff = now.saturating_sub(HISTORY_DAYS * 86_400 * 1_000_000);

    let mut kept: Vec<String> = Vec::new();
    if let Ok(existing) = fs::read_to_string(&path) {
        for raw in existing.lines() {
            let trimmed = raw.trim();
            if trimmed.is_empty() {
                continue;
            }
            let Ok(value) = serde_json::from_str::<Value>(trimmed) else {
                continue;
            };
            let Some(ts) = value
                .get("at")
                .and_then(Value::as_str)
                .and_then(crate::time_format::timestamp)
            else {
                continue;
            };
            if ts >= cutoff {
                kept.push(trimmed.to_owned());
            }
        }
    }

    let at = crate::time_format::iso(now);
    for (file, added, removed) in filtered {
        let entry = json!({
            "at": at,
            "by": "file-change",
            "file": file,
            "added": added,
            "removed": removed,
        });
        kept.push(entry.to_string());
    }

    let start = kept.len().saturating_sub(HISTORY_MAX_LINES);
    let mut payload = kept[start..].join("\n");
    payload.push('\n');
    write_bytes_atomic(&path, payload.as_bytes())
}
