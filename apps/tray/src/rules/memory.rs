//! The memory block's per-boss switches and wanted files (ADR-0151).

use super::{App, groups, targets};
use serde_json::{Value, json};
use std::path::{Path, PathBuf};

/// The boss rows whose global rules carried Keepygaga's memory block (`~/.claude/CLAUDE.md`,
/// `~/.codex/AGENTS.md`, `~/.gemini/AGENTS.md`, `~/.grok/AGENTS.md`, `~/.hermes/SOUL.md`), so the
/// memory block starts on for them and off for the rest (ADR-0151). The only copy of this default:
/// the service treats a row missing from `settings.memory.apps` as off.
const MEMORY_ON_BY_DEFAULT: [&str; 5] = ["claude", "codex", "antigravity", "grok", "hermes"];

/// Each row's effective memory switch for `settings.memory.apps`. Rows that read one another's
/// rules files share one switch: the first saved among them, else on when any of them is on by
/// default.
pub fn memory_switches(apps: &[App], home: &Path, saved: &Value) -> Value {
    let mut switches = serde_json::Map::new();
    for group in groups(apps, home) {
        let on = group
            .iter()
            .find_map(|app| saved[app.key].as_bool())
            .unwrap_or_else(|| {
                group
                    .iter()
                    .any(|app| MEMORY_ON_BY_DEFAULT.contains(&app.key))
            });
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
