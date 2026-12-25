//! In-memory read-only summary cache for host config files.
//!
//! Only read paths (`snapshot`, `reload`, `faults`, read-only `connected_rule_apps`, etc.)
//! consult this cache; every write path and write-time decision (`Host::read`, `transaction::edit`,
//! `ensure_skill`, `sync_rules`, `sync_memory_rules`, `sync_memory_permissions`, `effective_apps`)
//! reads the disk directly. Summaries keep only the `agentnave` MCP entry and Claude project paths
//! that define one, never other servers' secrets or the raw file, and never touch disk or logs.

use super::config::{Document, Format};
use super::read_regular;
use crate::config_paths::safe_path;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

/// Within this window after a file's mtime/ctime (or NTFS ChangeTime), same-tick in-place
/// rewrites can share a timestamp; re-read and compare SHA-256 instead of trusting metadata alone.
const RACY_WINDOW: Duration = Duration::from_secs(2);
const MAX_ENTRIES: usize = 64;

#[cfg(windows)]
const WINDOWS_TO_UNIX_EPOCH_100NS: i64 = 116_444_736_000_000_000;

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
    volume_serial: u32,
    #[cfg(windows)]
    file_index: u64,
    #[cfg(windows)]
    creation_time: i64,
    #[cfg(windows)]
    last_write_time: i64,
    #[cfg(windows)]
    change_time: i64,
    #[cfg(windows)]
    file_attributes: u32,
}

impl FileStamp {
    fn capture(path: &Path) -> std::io::Result<Self> {
        #[cfg(unix)]
        {
            use std::os::unix::fs::MetadataExt;
            let meta = fs::metadata(path)?;
            if !meta.is_file() {
                return Err(std::io::Error::other("not a regular file"));
            }
            let canonical = fs::canonicalize(path)?;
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
            use std::mem::size_of;
            use std::os::windows::fs::OpenOptionsExt;
            use std::os::windows::io::AsRawHandle;
            use windows::Win32::Foundation::HANDLE;
            use windows::Win32::Storage::FileSystem::{
                BY_HANDLE_FILE_INFORMATION, FILE_BASIC_INFO, FileBasicInfo,
                GetFileInformationByHandle, GetFileInformationByHandleEx,
            };

            // Open with full sharing (read | write | delete) so concurrent renames/replaces by
            // CLIs or editors are never blocked, while also surfacing ACL read revocations.
            let file = fs::OpenOptions::new()
                .read(true)
                .share_mode(0x7)
                .open(path)?;
            let meta = file.metadata()?;
            if !meta.is_file() {
                return Err(std::io::Error::other("not a regular file"));
            }
            let canonical = fs::canonicalize(path)?;
            let handle = HANDLE(file.as_raw_handle());
            let mut info = BY_HANDLE_FILE_INFORMATION::default();
            // SAFETY: `handle` is live for the duration of this call and `info` is valid writable memory.
            unsafe { GetFileInformationByHandle(handle, &mut info) }
                .map_err(|e| std::io::Error::other(e.to_string()))?;
            let mut basic = FILE_BASIC_INFO::default();
            // SAFETY: `handle` is live and `basic` matches the `FileBasicInfo` layout and size.
            unsafe {
                GetFileInformationByHandleEx(
                    handle,
                    FileBasicInfo,
                    (&mut basic as *mut FILE_BASIC_INFO).cast(),
                    size_of::<FILE_BASIC_INFO>() as u32,
                )
            }
            .map_err(|e| std::io::Error::other(e.to_string()))?;
            let file_index = ((info.nFileIndexHigh as u64) << 32) | (info.nFileIndexLow as u64);
            Ok(Self {
                canonical,
                len: meta.len(),
                modified: meta.modified().ok(),
                volume_serial: info.dwVolumeSerialNumber,
                file_index,
                creation_time: basic.CreationTime,
                last_write_time: basic.LastWriteTime,
                change_time: basic.ChangeTime,
                file_attributes: basic.FileAttributes,
            })
        }
        #[cfg(not(any(unix, windows)))]
        {
            let meta = fs::metadata(path)?;
            if !meta.is_file() {
                return Err(std::io::Error::other("not a regular file"));
            }
            let canonical = fs::canonicalize(path)?;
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
        #[cfg(windows)]
        {
            let change_time = if self.change_time <= WINDOWS_TO_UNIX_EPOCH_100NS {
                None
            } else {
                let ticks = (self.change_time - WINDOWS_TO_UNIX_EPOCH_100NS) as u64;
                UNIX_EPOCH.checked_add(Duration::new(
                    ticks / 10_000_000,
                    ((ticks % 10_000_000) * 100) as u32,
                ))
            };
            if change_time.is_none_or(recent) {
                return true;
            }
        }
        false
    }
}

struct CachedEntry {
    stamp: FileStamp,
    sha256: [u8; 32],
    /// Whether `stamp` was still inside the racy window when last verified against file bytes.
    /// Until a subsequent read verifies the file *after* it exits the racy window, metadata
    /// equality alone cannot be trusted (catches same-tick rewrites that keep the same stamp).
    racy_when_cached: bool,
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
        self.read_at(home, path, format, key, SystemTime::now())
    }

    pub(super) fn read_at(
        &self,
        home: &Path,
        path: &Path,
        format: Format,
        key: &'static str,
        now: SystemTime,
    ) -> Result<ReadSummary, String> {
        // Always check symlink safety live so a newly introduced symlink is never masked.
        safe_path(path, home)?;
        let cache_key = CacheKey {
            path: path.to_path_buf(),
            format,
            key,
        };
        let stamp = match FileStamp::capture(path) {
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
        let stamp_is_racy = stamp.is_racy(now);
        if !stamp_is_racy {
            let guard = self.entries.lock().unwrap_or_else(|p| p.into_inner());
            if let Some(cached) = guard.get(&cache_key)
                && !cached.racy_when_cached
                && cached.stamp == stamp
            {
                return cached.result.clone();
            }
        }
        // Either the file is newly written (racy window), was cached while racy and needs one
        // post-window verification, changed metadata, or is not yet cached.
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
        let stamp_after = FileStamp::capture(path).ok();
        let stable = stamp_after.as_ref() == Some(&stamp);
        {
            let mut guard = self.entries.lock().unwrap_or_else(|p| p.into_inner());
            if let Some(cached) = guard.get_mut(&cache_key)
                && cached.sha256 == sha256
            {
                if stable {
                    cached.stamp = stamp;
                    cached.racy_when_cached = stamp_is_racy;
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
                    racy_when_cached: stamp_is_racy,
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

pub(super) fn read_fresh(
    home: &Path,
    path: &Path,
    format: Format,
    key: &'static str,
) -> Result<ReadSummary, String> {
    safe_path(path, home)?;
    let raw = match read_regular(path) {
        Ok(raw) => raw,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            return Ok(ReadSummary::default());
        }
        Err(_) => return Err("无法读取宿主配置".into()),
    };
    parse_summary(&raw, format, key)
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

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn racy_cached_entry_rechecks_bytes_after_window_even_when_stamp_matches() {
        let temp = tempfile::tempdir().unwrap();
        let home = temp.path().canonicalize().unwrap();
        let path = home.join(".claude.json");
        let first = serde_json::to_string_pretty(&json!({
            "mcpServers": { "agentnave": { "command": "/bin/aaa", "args": [] } }
        }))
        .unwrap();
        let second = serde_json::to_string_pretty(&json!({
            "mcpServers": { "agentnave": { "command": "/bin/bbb", "args": [] } }
        }))
        .unwrap();
        assert_eq!(first.len(), second.len());
        fs::write(&path, &first).unwrap();

        let cache = ReadCache::default();
        let now = SystemTime::now();
        let r1 = cache
            .read_at(&home, &path, Format::Json, "mcpServers", now)
            .unwrap();
        assert_eq!(r1.entry.unwrap()["command"], "/bin/aaa");

        // Overwrite with second content, then set cached stamp equal to the new file's stamp while
        // keeping `racy_when_cached = true` to deterministically reproduce a same-tick rewrite
        // (such as HFS+ 1s / NTFS 15.6ms granularity) even on nanosecond filesystems like APFS.
        fs::write(&path, &second).unwrap();
        let new_stamp = FileStamp::capture(&path).unwrap();
        let key = CacheKey {
            path: path.clone(),
            format: Format::Json,
            key: "mcpServers",
        };
        {
            let mut guard = cache.entries.lock().unwrap();
            let entry = guard.get_mut(&key).unwrap();
            assert!(entry.racy_when_cached);
            entry.stamp = new_stamp;
        }

        // 10s later (past the 2s racy window), stamp matches exactly, yet `racy_when_cached`
        // forces byte verification and surfaces `/bin/bbb`.
        let after_window = now + Duration::from_secs(10);
        let r2 = cache
            .read_at(&home, &path, Format::Json, "mcpServers", after_window)
            .unwrap();
        assert_eq!(r2.entry.unwrap()["command"], "/bin/bbb");
        assert!(
            !cache
                .entries
                .lock()
                .unwrap()
                .get(&key)
                .unwrap()
                .racy_when_cached
        );
    }
}
