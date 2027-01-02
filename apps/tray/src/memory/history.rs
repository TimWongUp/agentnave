use super::l0::write_bytes_atomic;
use crate::bots::store::{plain_dir, plain_entry, plain_file};
use crate::preferences::general::text;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fs;
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

pub const HISTORY_DIR: &str = "memory-history";
pub const GENERAL_LOG: &str = "general.jsonl";
const BASELINE_FILE: &str = "baseline.json";
const DREAMS_DIR: &str = "dreams";
const MANIFESTS_DIR: &str = "landed-manifests";
pub const HISTORY_DAYS: i64 = 90;
pub const HISTORY_MAX_LINES: usize = 1000;
const RECENT_EXTERNAL_WINDOW_US: i64 = 24 * 60 * 60 * 1_000_000;
const DP_MAX_LINES: usize = 2500;
/// Pages larger than this stay out of the baseline and the change history (matches service `MAX_PAGE_BYTES`).
pub const MAX_TRACKED_BYTES: u64 = 1024 * 1024;

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct FileSig {
    pub modified: Option<SystemTime>,
    pub size: u64,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub(crate) struct Baseline {
    pub root: String,
    pub files: BTreeMap<String, String>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub claimed_manifests: BTreeMap<String, String>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct HistoryEntry {
    pub by: String,
    pub file: String,
    pub added: Vec<String>,
    pub removed: Vec<String>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct ManifestChange {
    pub file: String,
    pub added: Vec<String>,
    pub removed: Vec<String>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct LandedManifest {
    pub manifest_id: String,
    pub by: String,
    pub at: Option<String>,
    pub changes: Vec<ManifestChange>,
}

#[derive(Default)]
pub(crate) struct Scan {
    pub sigs: BTreeMap<String, FileSig>,
    // A metadata error can also hide a whole subtree.
    pub unreadable: BTreeSet<String>,
}

/// None means we couldn't enumerate the root, never an empty directory.
pub(crate) fn scan_signatures(memory_root: &Path) -> Option<Scan> {
    if !plain_dir(memory_root) {
        return None;
    }
    let mut scan = Scan::default();
    let mut stack = vec![(memory_root.to_path_buf(), String::new())];
    while let Some((dir, prefix)) = stack.pop() {
        let entries =
            fs::read_dir(&dir).and_then(|items| items.collect::<std::io::Result<Vec<_>>>());
        let Ok(entries) = entries else {
            if prefix.is_empty() {
                return None;
            }
            scan.unreadable.insert(prefix);
            continue;
        };
        for item in entries {
            let name = item.file_name().to_string_lossy().into_owned();
            if name.starts_with('.') {
                continue;
            }
            let rel = if prefix.is_empty() {
                name.clone()
            } else {
                format!("{prefix}/{name}")
            };
            let Ok(meta) = item.metadata() else {
                scan.unreadable.insert(rel);
                continue;
            };
            if !plain_entry(&meta) {
                continue;
            }
            if meta.is_dir() {
                stack.push((item.path(), rel));
            } else if meta.is_file() && name.ends_with(".md") {
                scan.sigs.insert(
                    rel,
                    FileSig {
                        modified: meta.modified().ok(),
                        size: meta.len(),
                    },
                );
            }
        }
    }
    Some(scan)
}

pub(crate) struct Contents {
    pub files: BTreeMap<String, String>,
    pub oversized: BTreeSet<String>,
}

pub(crate) fn read_contents(root: &Path, scan: &mut Scan) -> Option<Contents> {
    let mut files = BTreeMap::new();
    let mut oversized = BTreeSet::new();
    for (rel, sig) in &scan.sigs {
        if sig.size > MAX_TRACKED_BYTES {
            oversized.insert(rel.clone());
            continue;
        }
        let full = rel
            .split('/')
            .fold(root.to_path_buf(), |path, seg| path.join(seg));
        if plain_file(&full)
            && let Ok(text) = fs::read_to_string(&full)
        {
            files.insert(rel.clone(), text);
        } else {
            scan.unreadable.insert(rel.clone());
        }
    }
    // A volume can disappear between enumeration and the reads.
    (plain_dir(root) && fs::read_dir(root).is_ok()).then_some(Contents { files, oversized })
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
    crate::data_files::create_private_dir(&dir).map_err(|error| {
        format!(
            "{}{error}",
            text("无法创建历史目录：", "Failed to create history directory: ")
        )
    })?;
    let path = dir.join(BASELINE_FILE);
    let bytes = serde_json::to_vec(baseline).map_err(|error| {
        format!(
            "{}{error}",
            text(
                "无法序列化记忆基线：",
                "Failed to serialize memory baseline: "
            )
        )
    })?;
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

/// Read-only scan of `<data_root>/dreams/landed-manifests/*.json`, skipping symlinks, invalid
/// JSON, and manifests already claimed in `baseline.json`. The tray never deletes files under `dreams/`.
pub(crate) fn load_unclaimed_manifests(
    data_root: &Path,
    claimed: &BTreeMap<String, String>,
) -> Vec<LandedManifest> {
    let dir = data_root.join(DREAMS_DIR).join(MANIFESTS_DIR);
    if !plain_dir(&dir) {
        return Vec::new();
    }
    let Ok(read_dir) = fs::read_dir(&dir) else {
        return Vec::new();
    };
    let mut manifests = Vec::new();
    for item in read_dir.flatten() {
        let Ok(meta) = item.metadata() else {
            continue;
        };
        if !plain_entry(&meta) || !meta.is_file() {
            continue;
        }
        let path = item.path();
        if !path
            .extension()
            .is_some_and(|ext| ext.eq_ignore_ascii_case("json"))
        {
            continue;
        }
        let Ok(bytes) = fs::read(&path) else {
            continue;
        };
        let Ok(doc) = serde_json::from_slice::<Value>(&bytes) else {
            continue;
        };
        let Some(run_id) = doc
            .get("run_id")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
        else {
            continue;
        };
        let stem = path.file_stem().and_then(|s| s.to_str()).unwrap_or(run_id);
        let manifest_id = doc
            .get("manifest_id")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .unwrap_or(stem)
            .to_owned();
        if claimed.contains_key(&manifest_id) {
            continue;
        }
        let by = doc
            .get("by")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| format!("dream:{run_id}"));
        let at = doc
            .get("at")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .map(ToOwned::to_owned);
        let Some(raw_changes) = doc.get("changes").and_then(Value::as_array) else {
            continue;
        };
        let mut changes = Vec::new();
        for ch in raw_changes {
            let Some(file) = ch
                .get("file")
                .and_then(Value::as_str)
                .filter(|s| !s.trim().is_empty())
            else {
                continue;
            };
            if claimed.contains_key(&format!("{manifest_id}::{file}")) {
                continue;
            }
            let str_vec = |key: &str| {
                ch.get(key)
                    .and_then(Value::as_array)
                    .map(|arr| {
                        arr.iter()
                            .filter_map(Value::as_str)
                            .map(|s| s.strip_suffix('\r').unwrap_or(s).to_owned())
                            .filter(|s| !s.trim().is_empty())
                            .collect::<Vec<_>>()
                    })
                    .unwrap_or_default()
            };
            let added = str_vec("added");
            let removed = str_vec("removed");
            if !added.is_empty() || !removed.is_empty() {
                changes.push(ManifestChange {
                    file: file.to_owned(),
                    added,
                    removed,
                });
            }
        }
        if !changes.is_empty() {
            manifests.push(LandedManifest {
                manifest_id,
                by,
                at,
                changes,
            });
        }
    }
    manifests.sort_by(|a, b| {
        a.at.cmp(&b.at)
            .then_with(|| a.manifest_id.cmp(&b.manifest_id))
    });
    manifests
}

/// Split file diffs into precisely attributed dream/adopt/undo entries and leftover `"file-change"`
/// entries, returning the manifest ids that matched at least one changed line.
pub(crate) fn attribute_diffs(
    diffs: &[(String, Vec<String>, Vec<String>)],
    manifests: &[LandedManifest],
    now_iso: &str,
) -> (Vec<HistoryEntry>, BTreeMap<String, String>) {
    let mut entries = Vec::new();
    let mut newly_claimed = BTreeMap::new();
    for (file, added, removed) in diffs {
        let mut rem_added = added.clone();
        let mut rem_removed = removed.clone();
        for manifest in manifests {
            let mut matched_added = Vec::new();
            let mut matched_removed = Vec::new();
            for change in &manifest.changes {
                if &change.file != file {
                    continue;
                }
                for line in &change.added {
                    if let Some(pos) = rem_added.iter().position(|x| x == line) {
                        matched_added.push(rem_added.remove(pos));
                    }
                }
                for line in &change.removed {
                    if let Some(pos) = rem_removed.iter().position(|x| x == line) {
                        matched_removed.push(rem_removed.remove(pos));
                    }
                }
            }
            if !matched_added.is_empty() || !matched_removed.is_empty() {
                entries.push(HistoryEntry {
                    by: manifest.by.clone(),
                    file: file.clone(),
                    added: matched_added,
                    removed: matched_removed,
                });
                let claim_key = if manifest.changes.len() > 1 {
                    format!("{}::{file}", manifest.manifest_id)
                } else {
                    manifest.manifest_id.clone()
                };
                newly_claimed
                    .entry(claim_key)
                    .or_insert_with(|| manifest.at.clone().unwrap_or_else(|| now_iso.to_owned()));
            }
        }
        if !rem_added.is_empty() || !rem_removed.is_empty() {
            entries.push(HistoryEntry {
                by: "file-change".to_owned(),
                file: file.clone(),
                added: rem_added,
                removed: rem_removed,
            });
        }
    }
    (entries, newly_claimed)
}

/// Keep claimed manifest records for at most `HISTORY_DAYS` (90 days) to prevent unbounded growth.
pub(crate) fn prune_claimed_manifests(claimed: &mut BTreeMap<String, String>, now: i64) {
    let cutoff = now.saturating_sub(HISTORY_DAYS * 86_400 * 1_000_000);
    claimed.retain(|_, at| crate::time_format::timestamp(at).is_some_and(|ts| ts >= cutoff));
}

/// Append attributed entries to `<data_root>/memory-history/general.jsonl` and prune existing
/// lines to at most 90 days and 1000 lines.
pub(crate) fn append_entries_and_prune(
    data_root: &Path,
    entries: &[HistoryEntry],
    now: i64,
) -> Result<(), String> {
    let filtered: Vec<_> = entries
        .iter()
        .filter(|e| !e.added.is_empty() || !e.removed.is_empty())
        .collect();
    if filtered.is_empty() {
        return Ok(());
    }
    let dir = data_root.join(HISTORY_DIR);
    crate::data_files::create_private_dir(&dir).map_err(|error| {
        format!(
            "{}{error}",
            text("无法创建历史目录：", "Failed to create history directory: ")
        )
    })?;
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
    for entry in filtered {
        let doc = json!({
            "at": at,
            "by": entry.by,
            "file": entry.file,
            "added": entry.added,
            "removed": entry.removed,
        });
        kept.push(doc.to_string());
    }

    let start = kept.len().saturating_sub(HISTORY_MAX_LINES);
    let mut payload = kept[start..].join("\n");
    payload.push('\n');
    write_bytes_atomic(&path, payload.as_bytes())
}

/// Whether a single line is a valid `- [stated] <text>` memory line.
pub(crate) fn is_stated_line(line: &str) -> bool {
    !line.contains(['\n', '\r'])
        && line
            .trim_start()
            .strip_prefix("- [stated] ")
            .is_some_and(|rest| !rest.trim().is_empty())
}

fn is_dream_attribution(by: &str) -> bool {
    by.starts_with("dream:") || by.starts_with("dream-adopt:") || by.starts_with("dream-undo:")
}

/// Count exact non-frontmatter body lines in a memory page (stripping optional UTF-8 BOM and
/// trailing `\r`), returning `None` if the page is missing, invalid, or exceeds `MAX_TRACKED_BYTES`.
fn page_body_line_counts(memory_root: &Path, page: &str) -> Option<HashMap<String, usize>> {
    let path = crate::dream::resolve_memory_page(memory_root, page).ok()?;
    let meta = fs::symlink_metadata(&path).ok()?;
    if !plain_entry(&meta) || !meta.is_file() || meta.len() > MAX_TRACKED_BYTES {
        return None;
    }
    let text = fs::read_to_string(&path).ok()?;
    let body = text.strip_prefix('\u{feff}').unwrap_or(&text);
    let segments: Vec<&str> = body.split_inclusive('\n').collect();
    let start = super::l0::frontmatter_close(&segments).map_or(0, |close| close + 1);
    let mut counts = HashMap::new();
    for seg in &segments[start..] {
        let content = seg
            .strip_suffix('\n')
            .unwrap_or(seg)
            .strip_suffix('\r')
            .unwrap_or_else(|| seg.strip_suffix('\n').unwrap_or(seg));
        *counts.entry(content.to_owned()).or_insert(0) += 1;
    }
    Some(counts)
}

/// External `- [stated] ` lines added in the last 24 hours from `<data_root>/memory-history/general.jsonl`
/// that still exist in their target memory page, sorted newest-first.
pub(crate) fn read_recent_external_stated(data_root: &Path, memory_root: &Path) -> Vec<Value> {
    read_recent_external_stated_at(data_root, memory_root, now_us())
}

pub(crate) fn read_recent_external_stated_at(
    data_root: &Path,
    memory_root: &Path,
    now: i64,
) -> Vec<Value> {
    let path = data_root.join(HISTORY_DIR).join(GENERAL_LOG);
    if !plain_file(&path) {
        return Vec::new();
    }
    let Ok(raw) = fs::read_to_string(&path) else {
        return Vec::new();
    };
    let cutoff = now.saturating_sub(RECENT_EXTERNAL_WINDOW_US);
    let max_ts = now.saturating_add(60_000_000);
    // Deduplicate by (page, line), keeping the newest event (including removals and dream events).
    let mut latest: HashMap<(String, String), (i64, String, String, bool)> = HashMap::new();
    for entry_line in raw.lines() {
        let trimmed = entry_line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let Ok(doc) = serde_json::from_str::<Value>(trimmed) else {
            continue;
        };
        let Some(at) = doc.get("at").and_then(Value::as_str) else {
            continue;
        };
        let Some(ts) = crate::time_format::timestamp(at) else {
            continue;
        };
        if ts < cutoff || ts > max_ts {
            continue;
        }
        let Some(by) = doc.get("by").and_then(Value::as_str) else {
            continue;
        };
        if by.trim().is_empty() {
            continue;
        }
        let Some(file) = doc
            .get("file")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
        else {
            continue;
        };
        let external = !is_dream_attribution(by);
        if let Some(removed) = doc.get("removed").and_then(Value::as_array) {
            for item in removed {
                let Some(line) = item.as_str() else {
                    continue;
                };
                let line = line.strip_suffix('\r').unwrap_or(line);
                if !is_stated_line(line) {
                    continue;
                }
                let key = (file.to_owned(), line.to_owned());
                if latest
                    .get(&key)
                    .is_none_or(|(prev_ts, _, _, _)| ts >= *prev_ts)
                {
                    latest.insert(key, (ts, at.to_owned(), by.to_owned(), false));
                }
            }
        }
        if !external {
            continue;
        }
        if let Some(added) = doc.get("added").and_then(Value::as_array) {
            for item in added {
                let Some(line) = item.as_str() else {
                    continue;
                };
                let line = line.strip_suffix('\r').unwrap_or(line);
                if !is_stated_line(line) {
                    continue;
                }
                let key = (file.to_owned(), line.to_owned());
                if latest
                    .get(&key)
                    .is_none_or(|(prev_ts, _, _, _)| ts >= *prev_ts)
                {
                    latest.insert(key, (ts, at.to_owned(), by.to_owned(), true));
                }
            }
        }
    }
    if latest.is_empty() {
        return Vec::new();
    }
    let mut page_cache: HashMap<String, Option<HashMap<String, usize>>> = HashMap::new();
    let mut rows: Vec<(i64, String, String, String, String)> = Vec::new();
    for ((page, line), (ts, at, by, is_external_add)) in latest {
        if !is_external_add {
            continue;
        }
        let counts = page_cache
            .entry(page.clone())
            .or_insert_with(|| page_body_line_counts(memory_root, &page));
        let exists = counts
            .as_ref()
            .and_then(|map| map.get(&line))
            .is_some_and(|&count| count > 0);
        if exists {
            rows.push((ts, at, by, page, line));
        }
    }
    rows.sort_by(|a, b| {
        b.0.cmp(&a.0)
            .then_with(|| b.1.cmp(&a.1))
            .then_with(|| a.3.cmp(&b.3))
            .then_with(|| a.4.cmp(&b.4))
    });
    rows.into_iter()
        .map(|(_, at, by, page, line)| {
            json!({
                "at": at,
                "by": by,
                "page": page,
                "line": line,
            })
        })
        .collect()
}

/// Append per-file `"file-change"` diffs to `<data_root>/memory-history/general.jsonl` and
/// prune existing lines to at most 90 days and 1000 lines.
#[cfg(test)]
pub(crate) fn append_and_prune(
    data_root: &Path,
    entries: &[(String, Vec<String>, Vec<String>)],
    now: i64,
) -> Result<(), String> {
    let wrapped: Vec<HistoryEntry> = entries
        .iter()
        .map(|(file, added, removed)| HistoryEntry {
            by: "file-change".to_owned(),
            file: file.clone(),
            added: added.clone(),
            removed: removed.clone(),
        })
        .collect();
    append_entries_and_prune(data_root, &wrapped, now)
}
