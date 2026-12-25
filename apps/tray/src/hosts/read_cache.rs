//! In-memory read-only summary cache for host config files.
//!
//! Only read paths (`snapshot`, `reload`, `faults`, `connected_rule_apps`, etc.) consult this
//! cache; every write path (`Host::read`, `transaction::edit`) reads the disk directly.
//! Summaries keep only the `agentnave` MCP entry and Claude project paths that define one,
//! never other servers' secrets or the raw file, and never touch disk or logs.

use super::config::{Document, Format};
use super::read_regular;
use crate::config_paths::safe_path;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::fs::{self, Metadata};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

/// Within this window after a file's mtime/ctime, same-tick in-place rewrites can share a
/// timestamp; re-read and compare SHA-256 instead of trusting metadata alone.
const RACY_WINDOW: Duration = Duration::from_secs(2);
const MAX_ENTRIES: usize = 64;

#[derive(Clone, Debug, Default)]
pub(super) struct ReadSummary {
    pub(super) entry: Option<Value>,
    /// Project directories in a Claude config whose `projects[dir].mcpServers` defines `agentnave`.
    pub(super) claude_project_entries: HashSet<String>,
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
struct CacheKey {
    path: PathBuf,
    format: Format,
    key: &'static str,
}

#[derive(Clone, Debug, PartialEq, Eq)]
struct FileStamp {
    canonical: PathBuf,
    len: u64,
    modified: Option<SystemTime>,
    #[cfg(unix)]
    dev: u64,
    #[cfg(unix)]
    ino: u64,
    #[cfg(unix)]
    ctime: i64,
    #[cfg(unix)]
    ctime_nsec: i64,
    #[cfg(windows)]
    creation_time: u64,
    #[cfg(windows)]
    last_write_time: u64,
    #[cfg(windows)]
    file_attributes: u32,
}

impl FileStamp {
    fn capture(path: &Path, meta: &Metadata) -> std::io::Result<Self> {
        let canonical = fs::canonicalize(path)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::MetadataExt;
            Ok(Self {
                canonical,
                len: meta.len(),
                modified: meta.modified().ok(),
                dev: meta.dev(),
                ino: meta.ino(),
                ctime: meta.ctime(),
                ctime_nsec: meta.ctime_nsec(),
            })
        }
        #[cfg(windows)]
        {
            use std::os::windows::fs::MetadataExt;
            Ok(Self {
                canonical,
                len: meta.len(),
                modified: meta.modified().ok(),
                creation_time: meta.creation_time(),
                last_write_time: meta.last_write_time(),
                file_attributes: meta.file_attributes(),
            })
        }
        #[cfg(not(any(unix, windows)))]
        {
            Ok(Self {
                canonical,
                len: meta.len(),
                modified: meta.modified().ok(),
            })
        }
    }

    fn is_racy(&self, now: SystemTime) -> bool {
        let recent = |time: SystemTime| match now.duration_since(time) {
            Ok(age) => age < RACY_WINDOW,
            Err(_) => true,
        };
        if self.modified.is_none_or(recent) {
            return true;
        }
        #[cfg(unix)]
        {
            let ctime = if self.ctime < 0 || self.ctime_nsec < 0 {
                None
            } else {
                UNIX_EPOCH.checked_add(Duration::new(self.ctime as u64, self.ctime_nsec as u32))
            };
            if ctime.is_none_or(recent) {
                return true;
            }
        }
        false
    }
}

struct CachedEntry {
    stamp: FileStamp,
    sha256: [u8; 32],
    result: Result<ReadSummary, String>,
}

#[derive(Default)]
pub(super) struct ReadCache {
    entries: Mutex<HashMap<CacheKey, CachedEntry>>,
}

impl ReadCache {
    pub(super) fn read(
        &self,
        home: &Path,
        path: &Path,
        format: Format,
        key: &'static str,
    ) -> Result<ReadSummary, String> {
        // Always check symlink safety live so a newly introduced symlink is never masked.
        safe_path(path, home)?;
        let cache_key = CacheKey {
            path: path.to_path_buf(),
            format,
            key,
        };
        let meta = match fs::metadata(path) {
            Ok(meta) if meta.is_file() => meta,
            Ok(_) => {
                self.remove(&cache_key);
                return Err("无法读取宿主配置".into());
            }
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                self.remove(&cache_key);
                return Ok(ReadSummary::default());
            }
            Err(_) => {
                self.remove(&cache_key);
                return Err("无法读取宿主配置".into());
            }
        };
        let stamp = match FileStamp::capture(path, &meta) {
            Ok(stamp) => stamp,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                self.remove(&cache_key);
                return Ok(ReadSummary::default());
            }
            Err(_) => {
                self.remove(&cache_key);
                return Err("无法读取宿主配置".into());
            }
        };
        let now = SystemTime::now();
        if !stamp.is_racy(now) {
            let guard = self.entries.lock().unwrap_or_else(|p| p.into_inner());
            if let Some(cached) = guard.get(&cache_key)
                && cached.stamp == stamp
            {
                return cached.result.clone();
            }
        }
        // Either the file is newly written (racy window), changed, or not yet cached.
        let raw = match read_regular(path) {
            Ok(raw) => raw,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                self.remove(&cache_key);
                return Ok(ReadSummary::default());
            }
            Err(_) => {
                self.remove(&cache_key);
                return Err("无法读取宿主配置".into());
            }
        };
        let sha256: [u8; 32] = Sha256::digest(raw.as_bytes()).into();
        let stamp_after = fs::metadata(path)
            .ok()
            .filter(Metadata::is_file)
            .and_then(|m| FileStamp::capture(path, &m).ok());
        let stable = stamp_after.as_ref() == Some(&stamp);
        {
            let mut guard = self.entries.lock().unwrap_or_else(|p| p.into_inner());
            if let Some(cached) = guard.get_mut(&cache_key)
                && cached.sha256 == sha256
            {
                if stable {
                    cached.stamp = stamp;
                }
                return cached.result.clone();
            }
        }
        let result = parse_summary(&raw, format, key);
        if stable {
            let mut guard = self.entries.lock().unwrap_or_else(|p| p.into_inner());
            if guard.len() >= MAX_ENTRIES && !guard.contains_key(&cache_key) {
                guard.clear();
            }
            guard.insert(
                cache_key,
                CachedEntry {
                    stamp,
                    sha256,
                    result: result.clone(),
                },
            );
        } else {
            self.remove(&cache_key);
        }
        result
    }

    pub(super) fn invalidate(&self, path: &Path) {
        let mut guard = self.entries.lock().unwrap_or_else(|p| p.into_inner());
        guard.retain(|key, _| key.path != path);
    }

    fn remove(&self, key: &CacheKey) {
        self.entries
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .remove(key);
    }
}

fn parse_summary(raw: &str, format: Format, key: &'static str) -> Result<ReadSummary, String> {
    let document = Document::parse(raw, format, key)?;
    let mut claude_project_entries = HashSet::new();
    if matches!(format, Format::Json)
        && key == "mcpServers"
        && let Some(projects) = document.rest.get("projects").and_then(Value::as_object)
    {
        for (project_dir, project_cfg) in projects {
            if project_cfg
                .get("mcpServers")
                .and_then(Value::as_object)
                .is_some_and(|servers| servers.contains_key("agentnave"))
            {
                claude_project_entries.insert(project_dir.clone());
            }
        }
    }
    Ok(ReadSummary {
        entry: document.entry,
        claude_project_entries,
    })
}
