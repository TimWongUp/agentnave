pub(crate) mod clean;
pub(crate) mod history;
pub(crate) mod keepygaga;
pub(crate) mod l0;
pub(crate) mod relocate;
mod request;

#[cfg(test)]
mod tests;

pub(crate) use request::request;

use history::{Baseline, FileSig};
use serde_json::{Map, Value, json};
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard};

const DEFAULT_MEMORY_DIR: &str = ".agentnave-bots";
static MEMORY_SYNC: Mutex<()> = Mutex::new(());

pub(crate) fn sync_lock() -> MutexGuard<'static, ()> {
    MEMORY_SYNC
        .lock()
        .unwrap_or_else(|poison| poison.into_inner())
}

pub(crate) fn default_root(home: &Path) -> PathBuf {
    home.join(DEFAULT_MEMORY_DIR)
}

pub(crate) fn effective_root(data_root: &Path, home: &Path) -> PathBuf {
    crate::settings::memory_root(data_root).unwrap_or_else(|| default_root(home))
}

pub(crate) fn saved_apps(data_root: &Path) -> Value {
    crate::settings::read(data_root)
        .ok()
        .flatten()
        .and_then(|doc| doc.get("memory").and_then(|m| m.get("apps")).cloned())
        .filter(Value::is_object)
        .unwrap_or_else(|| json!({}))
}

/// The L0 block for the current memory root, computed afresh (ADR-0152 §2).
pub(crate) fn current_l0(data_root: &Path, home: &Path) -> String {
    l0::generate(&effective_root(data_root, home))
}

/// First-time memory initialization: when `settings.memory` is absent from `settings.json` on
/// disk, inspect Keepygaga's config read-only to prefill `memory.root` (else `null` for
/// `~/.agentnave-bots`). Never runs the `keepygaga` CLI.
pub(crate) fn ensure_initialized(data_root: &Path, home: &Path) {
    ensure_initialized_with(data_root, home, || keepygaga::detect_memory_root(home));
}

pub(crate) fn ensure_initialized_with<F>(data_root: &Path, home: &Path, detect_keepygaga: F)
where
    F: FnOnce() -> Option<PathBuf>,
{
    if crate::PREVIEW {
        return;
    }
    let _guard = sync_lock();
    match crate::settings::has_raw_memory_section(data_root) {
        Ok(true) | Err(_) => return,
        Ok(false) => {}
    }
    let prefill = detect_keepygaga().map(|path| path.display().to_string());
    let doc = json!({
        "version": 1,
        "memory": {
            "root": prefill,
            "apps": {},
        }
    });
    if let Err(error) = crate::settings::save_with_home(data_root, &doc, Some(home)) {
        eprintln!("无法初始化记忆设置：{error}");
    }
}

/// Compute `memory_switches()` for the currently connected hosts, merge with saved host choices
/// for currently disconnected rows, and persist `settings.memory.apps` when changed.
pub(crate) fn sync_apps_settings(data_root: &Path, hosts: &crate::hosts::Hosts) -> Value {
    let saved = saved_apps(data_root);
    let connected = hosts.connected_rule_apps();
    let computed = crate::rules::memory_switches(&connected, &hosts.context.home, &saved);
    let mut merged = saved.as_object().cloned().unwrap_or_default();
    if let Some(computed_obj) = computed.as_object() {
        for (key, value) in computed_obj {
            merged.insert(key.clone(), value.clone());
        }
    }
    let next_apps = Value::Object(merged);
    if crate::PREVIEW || hosts.is_uninstalling() {
        return next_apps;
    }
    let state = crate::settings::state(data_root);
    if !state["error"].is_null() || !state["memory_error"].is_null() {
        return next_apps;
    }
    if next_apps != saved {
        let configured_root = state["settings"]["memory"]["root"].clone();
        let doc = json!({
            "version": 1,
            "memory": {
                "root": configured_root,
                "apps": next_apps,
            }
        });
        if let Err(error) =
            crate::settings::save_with_home(data_root, &doc, Some(&hosts.context.home))
        {
            eprintln!("无法更新 memory.apps：{error}");
        }
    }
    next_apps
}

/// Reconcile the baseline, `settings.memory.apps`, host and clean-account rules, and their write
/// permissions after `POST /app/settings` updates `settings.json`.
pub(crate) fn sync_after_settings_save(
    data_root: &Path,
    home: &Path,
    old_root: &Path,
    host_state: &Mutex<Option<crate::hosts::Hosts>>,
) -> Vec<Value> {
    if crate::PREVIEW {
        return Vec::new();
    }
    let new_root = {
        let _guard = sync_lock();
        let new_root = effective_root(data_root, home);
        if new_root != old_root {
            let contents = history::read_contents(&new_root);
            let _ = history::save_baseline(
                data_root,
                &Baseline {
                    root: new_root.display().to_string(),
                    files: contents,
                },
            );
        }
        new_root
    };
    let remove_roots: Vec<PathBuf> = if new_root != old_root {
        vec![old_root.to_path_buf()]
    } else {
        Vec::new()
    };
    let mut failures = clean::sync(data_root, home, &remove_roots);
    let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    let Some(hosts) = guard.as_ref() else {
        return failures;
    };
    let saved_apps = sync_apps_settings(data_root, hosts);
    failures.extend(hosts.sync_memory_rules_with(&saved_apps));
    failures.extend(hosts.sync_memory_permissions(&[], &remove_roots, &saved_apps));
    failures
}

/// Normalize a `settings.memory` map for `save_apps` when `hosts` is available: ensure shared
/// rule-file groups share one boolean before writing.
pub(crate) fn normalize_incoming_settings_payload(
    payload: &mut Value,
    host_state: &Mutex<Option<crate::hosts::Hosts>>,
) {
    let Some(memory) = payload.get_mut("memory").and_then(Value::as_object_mut) else {
        return;
    };
    let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    let Some(hosts) = guard.as_ref() else {
        return;
    };
    let incoming_apps = memory
        .get("apps")
        .filter(|v| v.is_object())
        .cloned()
        .unwrap_or_else(|| Value::Object(Map::new()));
    let connected = hosts.connected_rule_apps();
    let switches = crate::rules::memory_switches(&connected, &hosts.context.home, &incoming_apps);
    let mut merged = incoming_apps.as_object().cloned().unwrap_or_default();
    if let Some(obj) = switches.as_object() {
        for (k, v) in obj {
            merged.insert(k.clone(), v.clone());
        }
    }
    memory.insert("apps".into(), Value::Object(merged));
}

pub(crate) struct Watcher {
    data_root: PathBuf,
    home: PathBuf,
    last_root: Option<PathBuf>,
    last_sigs: BTreeMap<String, FileSig>,
}

impl Watcher {
    pub(crate) fn new(data_root: &Path, home: &Path) -> Self {
        Self {
            data_root: data_root.to_path_buf(),
            home: home.to_path_buf(),
            last_root: None,
            last_sigs: BTreeMap::new(),
        }
    }

    /// Startup pass: delete the L0 file earlier versions kept, diff against a persisted baseline
    /// if it matches the current memory root (recording offline edits to `general.jsonl`), else
    /// seed the baseline cleanly without spurious diffs.
    pub(crate) fn startup_sync(&mut self) {
        if crate::PREVIEW {
            return;
        }
        let _guard = sync_lock();
        let legacy = self.data_root.join(l0::LEGACY_L0_FILE);
        if fs::symlink_metadata(&legacy).is_ok_and(|meta| meta.is_file())
            && let Err(error) = fs::remove_file(&legacy)
        {
            eprintln!("无法删除旧的 {}：{error}", legacy.display());
        }
        let root = effective_root(&self.data_root, &self.home);
        let sigs = history::scan_signatures(&root);
        let contents = history::read_contents(&root);
        let root_str = root.display().to_string();
        let existing = history::load_baseline(&self.data_root);
        match existing {
            Some(base) if base.root == root_str => {
                let diffs = history::diff_file_maps(&base.files, &contents);
                if !diffs.is_empty() {
                    if let Err(error) =
                        history::append_and_prune(&self.data_root, &diffs, history::now_us())
                    {
                        eprintln!("无法记录记忆改动历史：{error}");
                    }
                    if let Err(error) = history::save_baseline(
                        &self.data_root,
                        &Baseline {
                            root: root_str,
                            files: contents,
                        },
                    ) {
                        eprintln!("无法更新记忆基线：{error}");
                    }
                }
            }
            _ => {
                if let Err(error) = history::save_baseline(
                    &self.data_root,
                    &Baseline {
                        root: root_str,
                        files: contents,
                    },
                ) {
                    eprintln!("无法保存初始记忆基线：{error}");
                }
            }
        }
        self.last_root = Some(root);
        self.last_sigs = sigs;
    }

    /// Poll memory root `.md` mtime & size. Returns `true` when the memory blocks in host and
    /// clean-account rules should be refreshed.
    pub(crate) fn poll_if_changed(&mut self) -> bool {
        if crate::PREVIEW {
            return false;
        }
        let _guard = sync_lock();
        let root = effective_root(&self.data_root, &self.home);
        let sigs = history::scan_signatures(&root);
        if self.last_root.as_ref() == Some(&root) && self.last_sigs == sigs {
            return false;
        }

        let contents = history::read_contents(&root);
        let root_str = root.display().to_string();
        let baseline = history::load_baseline(&self.data_root);
        match baseline {
            Some(base) if base.root == root_str => {
                let diffs = history::diff_file_maps(&base.files, &contents);
                if !diffs.is_empty() {
                    if let Err(error) =
                        history::append_and_prune(&self.data_root, &diffs, history::now_us())
                    {
                        eprintln!("无法记录记忆改动历史：{error}");
                    }
                    if let Err(error) = history::save_baseline(
                        &self.data_root,
                        &Baseline {
                            root: root_str,
                            files: contents,
                        },
                    ) {
                        eprintln!("无法更新记忆基线：{error}");
                    }
                }
            }
            _ => {
                if let Err(error) = history::save_baseline(
                    &self.data_root,
                    &Baseline {
                        root: root_str,
                        files: contents,
                    },
                ) {
                    eprintln!("无法更新记忆基线：{error}");
                }
            }
        }
        self.last_root = Some(root);
        self.last_sigs = sigs;
        true
    }
}
