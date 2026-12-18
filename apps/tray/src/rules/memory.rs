//! The memory block's per-boss switches and wanted files (ADR-0152).

use super::{App, BlockOp, existing, groups, targets, write_blocks};
use serde_json::{Value, json};
use std::path::{Path, PathBuf};

/// The boss rows whose global rules carried Keepygaga's memory block (`~/.claude/CLAUDE.md`,
/// `~/.codex/AGENTS.md`, `~/.gemini/AGENTS.md`, `~/.grok/AGENTS.md`, `~/.hermes/SOUL.md`), so the
/// memory block starts on for them and off for the rest (ADR-0152). The only copy of this default:
/// the service treats a row missing from `settings.memory.apps` as off.
const MEMORY_ON_BY_DEFAULT: [&str; 5] = ["claude", "codex", "antigravity", "grok", "hermes"];

fn default_memory_on(app: &App) -> bool {
    MEMORY_ON_BY_DEFAULT.contains(&app.key) || crate::hosts::is_t3_antigravity_row(app.key)
}

/// Each row's effective memory switch for `settings.memory.apps`. Rows that read one another's
/// rules files share one switch: the first saved among them, else on when any of them is on by
/// default.
pub fn memory_switches(apps: &[App], home: &Path, saved: &Value) -> Value {
    let mut switches = serde_json::Map::new();
    for group in groups(apps, home) {
        let on = group
            .iter()
            .find_map(|app| saved[app.key].as_bool())
            .unwrap_or_else(|| group.iter().any(|app| default_memory_on(app)));
        switches.extend(group.iter().map(|app| (app.key.to_owned(), json!(on))));
    }
    Value::Object(switches)
}

/// Connected boss groups with their shared memory switch, for the Memory settings page.
pub fn memory_bosses(connected: &[App], home: &Path, saved: &Value) -> Vec<Value> {
    let switches = memory_switches(connected, home, saved);
    groups(connected, home)
        .into_iter()
        .map(|group| {
            let enabled = switches
                .get(group[0].key)
                .and_then(Value::as_bool)
                .unwrap_or(false);
            json!({
                "keys": group.iter().map(|app| app.key).collect::<Vec<_>>(),
                "labels": group.iter().map(|app| app.label).collect::<Vec<_>>(),
                "ids": group.iter().map(|app| app.id).collect::<Vec<_>>(),
                "mark": group[0].id,
                "enabled": enabled,
            })
        })
        .collect()
}

pub(super) fn wanted_memory(
    connected: &[App],
    home: &Path,
    saved_apps: &Value,
    l0: Option<&str>,
) -> Vec<(PathBuf, String)> {
    let Some(l0_text) = l0.map(str::trim).filter(|text| !text.is_empty()) else {
        return Vec::new();
    };
    let switches = memory_switches(connected, home, saved_apps);
    let mut wanted = Vec::new();
    for group in groups(connected, home) {
        let on = group
            .iter()
            .any(|app| switches.get(app.key).and_then(Value::as_bool) == Some(true));
        if !on {
            continue;
        }
        for path in targets(&group, home) {
            wanted.push((path, l0_text.to_owned()));
        }
    }
    wanted
}

/// A clean account's rules as its CLI reads them under its own folder (ADR-0152 §6): Claude's and
/// Codex's folder is their config root; Antigravity's is the `HOME` it runs under, so its root is
/// `<dir>/.gemini/config` and the folder above that counts too.
fn clean_app(provider: &str, dir: &Path) -> Option<App> {
    let (id, root) = match provider {
        "claude" => ("claude", dir.to_path_buf()),
        "codex" => ("codex", dir.to_path_buf()),
        "antigravity" => ("antigravity", dir.join(".gemini").join("config")),
        _ => return None,
    };
    Some(App {
        key: id,
        id,
        label: id,
        root,
    })
}

/// Put the memory block alone into the rules file a clean account's CLI reads, or take it out of
/// every file it could read when `l0` is None. Clean accounts never get the orchestration block,
/// and their files are not backed up: the App made the folder, and the block is all it writes.
pub fn sync_clean_memory(provider: &str, dir: &Path, home: &Path, l0: Option<&str>) -> Vec<Value> {
    let Some(app) = clean_app(provider, dir) else {
        return Vec::new();
    };
    let text = l0.map(str::trim).filter(|text| !text.is_empty());
    let target = text.and_then(|_| targets(&[&app], home).into_iter().next());
    let mut paths = existing(std::slice::from_ref(&app), home);
    if let Some(target) = &target
        && !paths.contains(target)
    {
        paths.push(target.clone());
    }
    let no_backup = |_: &Path, _: &[u8]| Ok(());
    let mut failures = Vec::new();
    for path in paths {
        let op = match (&target, text) {
            (Some(target), Some(text)) if *target == path => BlockOp::Set(text),
            _ => BlockOp::Remove,
        };
        if let Err(error) = write_blocks(&path, home, BlockOp::Keep, op, &no_backup) {
            failures.push(json!({"path": path, "error": error}));
        }
    }
    failures
}
