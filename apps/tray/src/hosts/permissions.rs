use super::config::{DirsChange, Removable, update_claude_memory_dirs, update_codex_memory_roots};
use super::{CONFIG_BACKUP, Hosts, backup_bytes, safe_path};
use crate::preferences::general::text;
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::collections::hash_map::DefaultHasher;
use std::fs;
use std::hash::{Hash, Hasher};
use std::io::Write;
use std::path::{Path, PathBuf};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub(crate) enum PermKind {
    ClaudeSettings,
    CodexConfig,
}

#[derive(Clone, Debug)]
struct TargetEntry {
    kind: PermKind,
    path: PathBuf,
    host_id: String,
    enabled: bool,
    cleanup_only: bool,
}

fn canonical_file_path(path: &Path) -> Option<PathBuf> {
    let mut current = path.to_path_buf();
    for _ in 0..16 {
        if let Ok(real) = fs::canonicalize(&current) {
            return Some(real);
        }
        if current.is_symlink() {
            let target = fs::read_link(&current).ok()?;
            current = if target.is_absolute() {
                target
            } else {
                current.parent()?.join(target)
            };
            continue;
        }
        let parent = current.parent()?.canonicalize().ok()?;
        return Some(parent.join(current.file_name()?));
    }
    None
}

/// An account whose settings file symlinks to another confirmed active account's non-symlink file
/// (for example `~/.claude_personal/settings.json -> ~/.claude/settings.json`, matching
/// `rules::share_linked`) shares that real file so it is written once and the link is neither
/// replaced nor reported as blocked. Cleanup-only `also_targets` never act as merge destinations
/// so unbinding an account cannot receive new permissions; links outside active safe targets stay
/// untouched so `safe_path` still rejects them.
fn share_linked_targets(mut targets: Vec<TargetEntry>, home: &Path) -> Vec<TargetEntry> {
    let safe_real: Vec<(usize, PermKind, PathBuf)> = targets
        .iter()
        .enumerate()
        .filter(|(_, target)| !target.cleanup_only && safe_path(&target.path, home).is_ok())
        .filter_map(|(index, target)| {
            Some((index, target.kind, canonical_file_path(&target.path)?))
        })
        .collect();
    let mut merged = vec![false; targets.len()];
    for (index, flag) in merged.iter_mut().enumerate() {
        if safe_path(&targets[index].path, home).is_ok() {
            continue;
        }
        let Some(real) = canonical_file_path(&targets[index].path) else {
            continue;
        };
        let kind = targets[index].kind;
        if let Some(&(dest, _, _)) = safe_real
            .iter()
            .find(|(_, other_kind, other_real)| *other_kind == kind && *other_real == real)
        {
            targets[dest].enabled |= targets[index].enabled;
            *flag = true;
        }
    }
    targets
        .into_iter()
        .enumerate()
        .filter_map(|(index, target)| (!merged[index]).then_some(target))
        .collect()
}

fn read_bytes(path: &Path, home: &Path) -> Result<Option<Vec<u8>>, String> {
    safe_path(path, home)?;
    match fs::read(path) {
        Ok(bytes) => Ok(Some(bytes)),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(_) => Err(text(
            "write_failed:无法读取配置",
            "write_failed:Cannot read the configuration",
        )
        .into()),
    }
}

/// Tray-only record, in the data root, of the memory-root entries AgentNave itself added to each
/// host config file (keyed by the file's path); only those are ever removed again. A missing,
/// unreadable or malformed file counts as no record, so nothing is removed.
pub(crate) const OWNERS_FILE: &str = "memory-permissions.json";

type Owners = BTreeMap<String, Vec<String>>;

fn read_owners(data: &Path) -> Owners {
    let Ok(bytes) = fs::read(data.join(OWNERS_FILE)) else {
        return Owners::new();
    };
    let Ok(document) = serde_json::from_slice::<Value>(&bytes) else {
        return Owners::new();
    };
    if document["version"] != 1 {
        return Owners::new();
    }
    serde_json::from_value(document["added"].clone()).unwrap_or_default()
}

fn save_owners(data: &Path, owners: &Owners) -> Result<(), String> {
    crate::data_files::write_atomic(data, OWNERS_FILE, &json!({"version": 1, "added": owners}))
}

fn bytes_hash(bytes: &Option<Vec<u8>>) -> u64 {
    let mut hasher = DefaultHasher::new();
    bytes.hash(&mut hasher);
    hasher.finish()
}

/// `backup` names the App's data folder and the host id to back the file up under; a clean
/// account's file goes without one. Returns what the edit changed, `None` when nothing.
fn edit_permission_file(
    backup: Option<(&Path, &str)>,
    home: &Path,
    path: &Path,
    kind: PermKind,
    add_root: Option<&Path>,
    remove_roots: &[PathBuf],
    removable: Removable<'_>,
) -> Result<Option<DirsChange>, String> {
    if let Some((app, _)) = backup {
        safe_path(&app.join("backups"), home)?;
    }
    for _ in 0..3 {
        let original = read_bytes(path, home)?;
        if original.is_none() && add_root.is_none() {
            return Ok(None);
        }
        let raw = std::str::from_utf8(original.as_deref().unwrap_or_default()).map_err(|_| {
            text(
                "parse_failed:配置编码无效",
                "parse_failed:Invalid configuration encoding",
            )
        })?;

        // When only removing and the relevant key is not even mentioned, leave unrelated configs alone.
        if add_root.is_none() {
            let marker = match kind {
                PermKind::ClaudeSettings => "additionalDirectories",
                PermKind::CodexConfig => "writable_roots",
            };
            if !raw.contains(marker) {
                return Ok(None);
            }
        }

        let updated = match kind {
            PermKind::ClaudeSettings => {
                update_claude_memory_dirs(raw, add_root, remove_roots, removable, home)?
            }
            PermKind::CodexConfig => {
                update_codex_memory_roots(raw, add_root, remove_roots, removable, home)?
            }
        };
        let Some((expected, change)) = updated else {
            return Ok(None);
        };

        let parent = path.parent().ok_or(text(
            "write_failed:配置路径无父目录",
            "write_failed:The configuration path has no parent directory",
        ))?;
        safe_path(path, home)?;
        fs::create_dir_all(parent).map_err(|_| {
            text(
                "write_failed:无法创建配置目录",
                "write_failed:Cannot create the configuration directory",
            )
        })?;
        let mut tmp = tempfile::NamedTempFile::new_in(parent).map_err(|_| {
            text(
                "write_failed:无法暂存配置",
                "write_failed:Cannot stage the configuration",
            )
        })?;
        if let Ok(meta) = fs::metadata(path) {
            tmp.as_file()
                .set_permissions(meta.permissions())
                .map_err(|_| {
                    text(
                        "write_failed:无法保留文件权限",
                        "write_failed:Cannot preserve file permissions",
                    )
                })?;
        }
        tmp.write_all(expected.as_bytes())
            .and_then(|_| tmp.as_file().sync_all())
            .map_err(|_| {
                text(
                    "write_failed:无法暂存配置",
                    "write_failed:Cannot stage the configuration",
                )
            })?;

        let current = read_bytes(path, home)?;
        if bytes_hash(&current) != bytes_hash(&original) || current != original {
            continue;
        }
        if let (Some(bytes), Some((app, host_id))) = (original.as_ref(), backup) {
            backup_bytes(app, CONFIG_BACKUP, host_id, path, bytes, home)?;
        }
        if read_bytes(path, home)? != original {
            continue;
        }
        safe_path(path, home)?;
        tmp.persist(path).map_err(|_| {
            text(
                "write_failed:无法原子替换配置",
                "write_failed:Cannot replace the configuration file atomically",
            )
        })?;
        return Ok(Some(change));
    }
    Err(text(
        "conflict:配置连续发生并发变化，请稍后重试",
        "conflict:Another process keeps changing the configuration. Try again later",
    )
    .into())
}

impl Hosts {
    pub(crate) fn memory_permission_targets(&self) -> Vec<(PermKind, PathBuf, String)> {
        let mut out = Vec::new();
        for host in self.registry() {
            let entry = match host.boss {
                "claude" => (
                    PermKind::ClaudeSettings,
                    host.root.path.join("settings.json"),
                ),
                "codex" => (PermKind::CodexConfig, host.config.clone()),
                _ => continue,
            };
            if !out.iter().any(|(k, p, _)| *k == entry.0 && *p == entry.1) {
                out.push((entry.0, entry.1, host.id.to_owned()));
            }
        }
        out
    }

    pub(crate) fn sync_memory_permissions(
        &self,
        also_targets: &[(PermKind, PathBuf, String)],
        extra_remove_roots: &[PathBuf],
        saved_apps: &Value,
    ) -> Vec<Value> {
        if crate::PREVIEW {
            return Vec::new();
        }
        let memory_root = crate::memory::effective_root(&self.context.data, &self.context.home);
        let connected = if self.uninstalling {
            Vec::new()
        } else {
            self.connected_rule_apps()
        };
        let switches = if self.uninstalling {
            json!({})
        } else {
            let Some(saved) = self.memory_switches(&connected, saved_apps) else {
                return Vec::new();
            };
            crate::rules::memory_switches(&connected, &self.context.home, &saved)
        };

        let mut targets: Vec<TargetEntry> = Vec::new();
        let rows = self.registry();
        for host in &rows {
            if !host.root.confirmed && !self.uninstalling {
                continue;
            }
            let (kind, path) = match host.boss {
                "claude" => (
                    PermKind::ClaudeSettings,
                    host.root.path.join("settings.json"),
                ),
                "codex" => (PermKind::CodexConfig, host.config.clone()),
                _ => continue,
            };
            let enabled = !self.uninstalling
                && self.is_connected(&rows, host)
                && switches.get(host.id).and_then(Value::as_bool) == Some(true);
            if let Some(existing) = targets
                .iter_mut()
                .find(|t| t.kind == kind && t.path == path)
            {
                existing.enabled |= enabled;
            } else {
                targets.push(TargetEntry {
                    kind,
                    path,
                    host_id: host.id.to_owned(),
                    enabled,
                    cleanup_only: false,
                });
            }
        }
        for (kind, path, host_id) in also_targets {
            if !targets.iter().any(|t| t.kind == *kind && t.path == *path) {
                targets.push(TargetEntry {
                    kind: *kind,
                    path: path.clone(),
                    host_id: host_id.clone(),
                    enabled: false,
                    cleanup_only: true,
                });
            }
        }

        let targets = share_linked_targets(targets, &self.context.home);
        let mut failures = Vec::new();
        let mut owners = read_owners(&self.context.data);
        let mut owners_changed = false;
        for target in targets {
            let add_root = target.enabled.then_some(memory_root.as_path());
            let mut remove_roots: Vec<PathBuf> = extra_remove_roots.to_vec();
            if !target.enabled {
                remove_roots.push(memory_root.clone());
            }
            let key = target.path.display().to_string();
            let owned = owners.get(&key).cloned().unwrap_or_default();
            match edit_permission_file(
                Some((&self.context.app, &target.host_id)),
                &self.context.home,
                &target.path,
                target.kind,
                add_root,
                &remove_roots,
                Removable::Only(&owned),
            ) {
                Ok(Some(change)) => {
                    let mut next = owned;
                    next.retain(|entry| !change.removed.contains(entry));
                    next.extend(change.added);
                    if next.is_empty() {
                        owners.remove(&key);
                    } else {
                        owners.insert(key, next);
                    }
                    owners_changed = true;
                }
                Ok(None) => {}
                Err(error) => failures.push(json!({"path": target.path, "error": error})),
            }
        }
        if owners_changed && let Err(error) = save_owners(&self.context.data, &owners) {
            failures.push(json!({"path": self.context.data.join(OWNERS_FILE), "error": error}));
        }
        failures
    }
}
