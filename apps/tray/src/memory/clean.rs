//! Clean-account memory cleanup and legacy permission inspection (ADR-0153 Phase 2).
//!
//! Permanent general-memory sync to clean accounts is retired: clean environments never receive
//! the memory block or extra directory write permissions from AgentNave. Existing provably
//! AGN-managed memory blocks (`<!-- AGENTNAVE:MEMORY:START --> ... <!-- AGENTNAVE:MEMORY:END -->`)
//! are stripped on cleanup, while legacy native permission entries (`additionalDirectories` in
//! Claude's `settings.json`, `writable_roots` in Codex's `config.toml`) have no per-entry
//! ownership record and are NEVER deleted automatically — instead they are preserved as-is and
//! surfaced as explicit warnings.

use crate::accounts::{Account, Kind};
use crate::preferences::general::text;
use serde_json::{Value, json};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

static SYNCING: Mutex<()> = Mutex::new(());

/// Strip any leftover AGN-managed memory blocks from every clean account. Never writes a memory
/// block and never deletes unowned native directory permissions (ADR-0153).
pub(crate) fn sync(data_root: &Path, home: &Path, _remove_roots: &[PathBuf]) -> Vec<Value> {
    clear_all(data_root, home)
}

/// Remove only the provably AGN-managed memory block from one clean account before unbinding.
/// Unowned native permission entries are preserved untouched.
pub(crate) fn clear_account(account: &Account, _data_root: &Path, home: &Path) -> Vec<Value> {
    if crate::PREVIEW || account.kind != Kind::Clean {
        return Vec::new();
    }
    let _guard = SYNCING.lock().unwrap_or_else(|p| p.into_inner());
    crate::rules::sync_clean_memory(&account.provider, &account.dir, home, None)
}

/// Remove only provably AGN-managed memory blocks from every clean account (on cleanup or
/// uninstall). Unowned native permission entries are preserved untouched.
pub(crate) fn clear_all(data_root: &Path, home: &Path) -> Vec<Value> {
    if crate::PREVIEW {
        return Vec::new();
    }
    let _guard = SYNCING.lock().unwrap_or_else(|p| p.into_inner());
    let accounts = match clean_accounts(data_root) {
        Ok(accounts) => accounts,
        Err(failure) => return vec![failure],
    };
    let mut failures = Vec::new();
    for account in &accounts {
        failures.extend(crate::rules::sync_clean_memory(
            &account.provider,
            &account.dir,
            home,
            None,
        ));
    }
    failures
}

/// Inspect every clean account for residual native directory permissions whose ownership cannot
/// be proven (Claude `permissions.additionalDirectories`, Codex `sandbox_workspace_write.writable_roots`).
/// Read-only; never modifies any file.
pub(crate) fn legacy_permission_warnings(data_root: &Path, home: &Path) -> Vec<Value> {
    let Ok(accounts) = clean_accounts(data_root) else {
        return Vec::new();
    };
    let memory_root = super::effective_root(data_root, home);
    let mut warnings = Vec::new();
    for account in &accounts {
        let Some((config_path, setting_key, paths)) = inspect_account_permissions(account) else {
            continue;
        };
        if paths.is_empty() {
            continue;
        }
        let includes_memory_root = paths
            .iter()
            .any(|entry| path_matches_root(entry, &memory_root, home));
        let joined_paths = paths.join(text("、", ", "));
        let message = text(
            &format!(
                "独立环境「{}」（{}）的 {} 仍保留 {}：{}。旧版未记录逐项归属，无法确认是否由 AgentNave 添加，已原样保留、未自动撤销；该环境原生仍可访问上述目录，如需收紧请手动编辑该文件。",
                account.label,
                account.provider,
                config_path.display(),
                setting_key,
                joined_paths,
            ),
            &format!(
                "Isolated environment \"{}\" ({}) still keeps {} in {}: {}. Earlier versions did not record per-entry ownership, so it was preserved unchanged rather than removed automatically; this environment still has native access to those directories. Edit the file manually to tighten access.",
                account.label,
                account.provider,
                setting_key,
                config_path.display(),
                joined_paths,
            ),
        )
        .to_owned();
        warnings.push(json!({
            "account_id": account.id,
            "account_label": account.label,
            "provider": account.provider,
            "config_path": config_path.display().to_string(),
            "setting_key": setting_key,
            "paths": paths,
            "includes_memory_root": includes_memory_root,
            "message": message,
        }));
    }
    warnings
}

fn clean_accounts(data_root: &Path) -> Result<Vec<Account>, Value> {
    let accounts = crate::accounts::read(data_root)
        .map_err(|error| json!({"path": data_root.join(crate::accounts::FILE), "error": error}))?;
    Ok(accounts
        .into_iter()
        .filter(|account| account.kind == Kind::Clean)
        .collect())
}

fn inspect_account_permissions(account: &Account) -> Option<(PathBuf, &'static str, Vec<String>)> {
    if !crate::bots::store::plain_dir(&account.dir) {
        return None;
    }
    match account.provider.as_str() {
        "claude" => {
            let path = account.dir.join("settings.json");
            if !crate::bots::store::plain_file(&path) {
                return None;
            }
            let raw = fs::read_to_string(&path).ok()?;
            let doc: Value = serde_json::from_str(&raw).ok()?;
            let dirs = doc
                .get("permissions")?
                .get("additionalDirectories")?
                .as_array()?
                .iter()
                .filter_map(|v| v.as_str().map(str::trim).filter(|s| !s.is_empty()))
                .map(str::to_owned)
                .collect::<Vec<_>>();
            Some((path, "permissions.additionalDirectories", dirs))
        }
        "codex" => {
            let path = account.dir.join("config.toml");
            if !crate::bots::store::plain_file(&path) {
                return None;
            }
            let raw = fs::read_to_string(&path).ok()?;
            let table: toml::Table = toml::from_str(&raw).ok()?;
            let dirs = table
                .get("sandbox_workspace_write")?
                .as_table()?
                .get("writable_roots")?
                .as_array()?
                .iter()
                .filter_map(|v| v.as_str().map(str::trim).filter(|s| !s.is_empty()))
                .map(str::to_owned)
                .collect::<Vec<_>>();
            Some((path, "sandbox_workspace_write.writable_roots", dirs))
        }
        _ => None,
    }
}

fn path_matches_root(entry: &str, memory_root: &Path, home: &Path) -> bool {
    let trimmed = entry.trim();
    let candidate = if let Some(rest) = trimmed
        .strip_prefix("~/")
        .or_else(|| trimmed.strip_prefix("~\\"))
    {
        home.join(rest)
    } else {
        PathBuf::from(trimmed)
    };
    if !candidate.is_absolute() {
        return false;
    }
    crate::bots::store::dirs_overlap(&candidate, memory_root)
}
