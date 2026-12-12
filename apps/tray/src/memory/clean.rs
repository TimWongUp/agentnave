//! The memory block and memory-root write access in clean accounts a Bot runs on (ADR-0152 §6).
//! Clean accounts never join the host registry and get nothing else from the App: no
//! orchestration block, MCP entry or Skill. A clean account no Bot names gets neither, and loses
//! what an earlier sync gave it.

use crate::accounts::{Account, Kind};
use serde_json::{Value, json};
use std::collections::HashSet;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

static SYNCING: Mutex<()> = Mutex::new(());

/// Bring every clean account in line with `bots.json` and the current memory root; the roots in
/// `remove_roots` (a memory root moved away from) leave their write access too.
pub(crate) fn sync(data_root: &Path, home: &Path, remove_roots: &[PathBuf]) -> Vec<Value> {
    if crate::PREVIEW {
        return Vec::new();
    }
    let _guard = SYNCING.lock().unwrap_or_else(|p| p.into_inner());
    let accounts = match clean_accounts(data_root) {
        Ok(accounts) => accounts,
        Err(failure) => return vec![failure],
    };
    // An unreadable `bots.json` changes nothing: it must not read as "no Bot uses any account".
    let used: HashSet<String> = match crate::bots::store::read_bots(data_root) {
        Ok(file) => file.bots.into_iter().map(|bot| bot.account).collect(),
        Err(error) => return vec![json!({"path": data_root, "error": error.message})],
    };
    let memory_root = super::effective_root(data_root, home);
    let l0 = super::l0::generate(&memory_root);
    let mut failures = Vec::new();
    for account in &accounts {
        let wanted = used.contains(&account.id).then_some(l0.as_str());
        failures.extend(apply(account, home, &memory_root, wanted, remove_roots));
    }
    failures
}

/// Take the block and write access out of one clean account, before it is unbound.
pub(crate) fn clear_account(account: &Account, data_root: &Path, home: &Path) -> Vec<Value> {
    if crate::PREVIEW || account.kind != Kind::Clean {
        return Vec::new();
    }
    let _guard = SYNCING.lock().unwrap_or_else(|p| p.into_inner());
    apply(
        account,
        home,
        &super::effective_root(data_root, home),
        None,
        &[],
    )
}

/// Take the block and write access out of every clean account, on uninstall.
pub(crate) fn clear_all(data_root: &Path, home: &Path) -> Vec<Value> {
    if crate::PREVIEW {
        return Vec::new();
    }
    let _guard = SYNCING.lock().unwrap_or_else(|p| p.into_inner());
    let accounts = match clean_accounts(data_root) {
        Ok(accounts) => accounts,
        Err(failure) => return vec![failure],
    };
    let memory_root = super::effective_root(data_root, home);
    let mut failures = Vec::new();
    for account in &accounts {
        failures.extend(apply(account, home, &memory_root, None, &[]));
    }
    failures
}

fn clean_accounts(data_root: &Path) -> Result<Vec<Account>, Value> {
    let accounts = crate::accounts::read(data_root)
        .map_err(|error| json!({"path": data_root.join(crate::accounts::FILE), "error": error}))?;
    Ok(accounts
        .into_iter()
        .filter(|account| account.kind == Kind::Clean)
        .collect())
}

fn apply(
    account: &Account,
    home: &Path,
    memory_root: &Path,
    l0: Option<&str>,
    remove_roots: &[PathBuf],
) -> Vec<Value> {
    let mut failures = crate::rules::sync_clean_memory(&account.provider, &account.dir, home, l0);
    let add_root = l0.is_some().then_some(memory_root);
    let mut remove: Vec<PathBuf> = remove_roots.to_vec();
    if add_root.is_none() {
        remove.push(memory_root.to_path_buf());
    }
    if let Err(error) = crate::hosts::sync_clean_permission(
        &account.provider,
        &account.dir,
        home,
        add_root,
        &remove,
    ) {
        failures.push(json!({"path": account.dir, "error": error}));
    }
    failures
}
