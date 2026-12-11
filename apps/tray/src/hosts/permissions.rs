use super::config::{update_claude_memory_dirs, update_codex_memory_roots};
use super::{CONFIG_BACKUP, Hosts, backup_bytes, safe_path};
use serde_json::{Value, json};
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
}

fn read_bytes(path: &Path, home: &Path) -> Result<Option<Vec<u8>>, String> {
    safe_path(path, home)?;
    match fs::read(path) {
        Ok(bytes) => Ok(Some(bytes)),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(_) => Err("write_failed:无法读取配置".into()),
    }
}

fn bytes_hash(bytes: &Option<Vec<u8>>) -> u64 {
    let mut hasher = DefaultHasher::new();
    bytes.hash(&mut hasher);
    hasher.finish()
}

/// `backup` names the App's data folder and the host id to back the file up under; a clean
/// account's file goes without one.
fn edit_permission_file(
    backup: Option<(&Path, &str)>,
    home: &Path,
    path: &Path,
    kind: PermKind,
    add_root: Option<&Path>,
    remove_roots: &[PathBuf],
) -> Result<bool, String> {
    if let Some((app, _)) = backup {
        safe_path(&app.join("backups"), home)?;
    }
    for _ in 0..3 {
        let original = read_bytes(path, home)?;
        if original.is_none() && add_root.is_none() {
            return Ok(false);
        }
        let raw = std::str::from_utf8(original.as_deref().unwrap_or_default())
            .map_err(|_| "parse_failed:配置编码无效")?;

        // When only removing and the relevant key is not even mentioned, leave unrelated configs alone.
        if add_root.is_none() {
            let marker = match kind {
                PermKind::ClaudeSettings => "additionalDirectories",
                PermKind::CodexConfig => "writable_roots",
            };
            if !raw.contains(marker) {
                return Ok(false);
            }
        }

        let updated = match kind {
            PermKind::ClaudeSettings => {
                update_claude_memory_dirs(raw, add_root, remove_roots, home)?
            }
            PermKind::CodexConfig => update_codex_memory_roots(raw, add_root, remove_roots, home)?,
        };
        let Some(expected) = updated else {
            return Ok(false);
        };

        let parent = path.parent().ok_or("write_failed:配置路径无父目录")?;
        safe_path(path, home)?;
        fs::create_dir_all(parent).map_err(|_| "write_failed:无法创建配置目录")?;
        let mut tmp =
            tempfile::NamedTempFile::new_in(parent).map_err(|_| "write_failed:无法暂存配置")?;
        if let Ok(meta) = fs::metadata(path) {
            tmp.as_file()
                .set_permissions(meta.permissions())
                .map_err(|_| "write_failed:无法保留文件权限")?;
        }
        tmp.write_all(expected.as_bytes())
            .and_then(|_| tmp.as_file().sync_all())
            .map_err(|_| "write_failed:无法暂存配置")?;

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
        tmp.persist(path)
            .map_err(|_| "write_failed:无法原子替换配置")?;
        return Ok(true);
    }
    Err("conflict:配置连续发生并发变化，请稍后重试".into())
}

/// A clean account's memory-root write access (ADR-0152 §6): `permissions.additionalDirectories`
/// in Claude's `<dir>/settings.json`, `sandbox_workspace_write.writable_roots` in Codex's
/// `<dir>/config.toml`. Antigravity has no such setting, so it gets none.
pub(crate) fn sync_clean_permission(
    provider: &str,
    dir: &Path,
    home: &Path,
    add_root: Option<&Path>,
    remove_roots: &[PathBuf],
) -> Result<(), String> {
    let (kind, path) = match provider {
        "claude" => (PermKind::ClaudeSettings, dir.join("settings.json")),
        "codex" => (PermKind::CodexConfig, dir.join("config.toml")),
        _ => return Ok(()),
    };
    edit_permission_file(None, home, &path, kind, add_root, remove_roots).map(drop)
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
            crate::rules::memory_switches(&connected, &self.context.home, saved_apps)
        };

        let mut targets: Vec<TargetEntry> = Vec::new();
        for host in self.registry() {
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
                && self.state(&host)["status"] == "connected"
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
                });
            }
        }

        let mut failures = Vec::new();
        for target in targets {
            let add_root = target.enabled.then_some(memory_root.as_path());
            let mut remove_roots: Vec<PathBuf> = extra_remove_roots.to_vec();
            if !target.enabled {
                remove_roots.push(memory_root.clone());
            }
            if let Err(error) = edit_permission_file(
                Some((&self.context.app, &target.host_id)),
                &self.context.home,
                &target.path,
                target.kind,
                add_root,
                &remove_roots,
            ) {
                failures.push(json!({"path": target.path, "error": error}));
            }
        }
        failures
    }
}
