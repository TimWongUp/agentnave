//! What an account has spent in its weekly quota period, estimated from the local session logs
//! (ADR-0145): the cost at list prices and the tokens of the calls the subscription pays for.

use super::{Event, pricing};
use rusqlite::{Connection, params};
use serde_json::{Value, json};
use std::collections::HashSet;
use std::path::PathBuf;

const WEEK_MINUTES: i64 = 7 * 24 * 60;
const WEEK_MS: i64 = WEEK_MINUTES * 60_000;

/// Whose calls count: one CLI's, and for Claude only the sessions kept in `folders` (an
/// account's folder and those of the clean accounts that spend its quota). No folders is every
/// session of the CLI, as for a CLI with one account.
pub(super) struct Spender<'a> {
    pub provider: &'a str,
    pub folders: &'a [PathBuf],
}

/// Whether the subscription pays for `model`: a model routed elsewhere (`google/…` in Codex) is
/// paid there, and each Antigravity group meters its own models.
fn paid_by(provider: &str, group: Option<&str>, model: &str) -> bool {
    match provider {
        "claude" => model.starts_with("claude"),
        "codex" => !model.contains('/') || model.starts_with("codex/"),
        "antigravity" => {
            model.starts_with("gemini") == group.is_some_and(|name| name.contains("Gemini"))
        }
        _ => true,
    }
}

/// The weekly window a group's period follows; Codex's model-specific limits have none of their
/// own spending to tell.
fn period_start(provider: &str, group: &Value) -> Option<i64> {
    if provider == "codex" && !group["name"].is_null() {
        return None;
    }
    group["windows"]
        .as_array()?
        .iter()
        .find(|window| window["minutes"] == WEEK_MINUTES && window["model"].is_null())
        .and_then(|window| window["resets_at"].as_i64())
        .map(|reset| reset - WEEK_MS)
}

/// The Claude sessions kept under `folders`, by session id: a session's log is
/// `<folder>/projects/<project>/<id>.jsonl`, its subagents' under `<id>/subagents/`.
fn sessions(conn: &Connection, folders: &[PathBuf]) -> rusqlite::Result<HashSet<String>> {
    let prefixes: Vec<String> = folders
        .iter()
        .map(|folder| {
            format!(
                "{}/projects/",
                folder.to_string_lossy().trim_end_matches('/')
            )
        })
        .collect();
    let mut stmt = conn.prepare("SELECT source_path FROM source_cursors WHERE provider = ?1")?;
    let paths = stmt.query_map(params!["claude"], |row| row.get::<_, String>(0))?;
    let mut found = HashSet::new();
    for path in paths {
        let path = path?;
        let Some(rest) = prefixes.iter().find_map(|prefix| path.strip_prefix(prefix)) else {
            continue;
        };
        if let Some(id) = rest.split('/').nth(1) {
            found.insert(id.trim_end_matches(".jsonl").to_owned());
        }
    }
    Ok(found)
}

/// Adds `period` (`from`, `cost_usd`, `tokens`, `unpriced_tokens`) to each group with a weekly
/// window that has started.
pub(super) fn add(conn: &Connection, spender: &Spender, groups: &mut [Value], now: i64) {
    let starts: Vec<Option<i64>> = groups
        .iter()
        .map(|group| period_start(spender.provider, group).filter(|from| *from <= now))
        .collect();
    let Some(earliest) = starts.iter().flatten().min().copied() else {
        return;
    };
    let Ok(events) = super::db::events(conn, earliest, now.saturating_add(1)) else {
        return;
    };
    let sessions = if spender.folders.is_empty() {
        None
    } else {
        match sessions(conn, spender.folders) {
            Ok(found) => Some(found),
            Err(_) => return,
        }
    };
    let mine = |event: &&Event| {
        event.provider == spender.provider
            && sessions
                .as_ref()
                .is_none_or(|found| found.contains(&event.root) || found.contains(&event.session))
    };
    let events: Vec<&Event> = events.iter().filter(mine).collect();
    for (group, from) in groups.iter_mut().zip(starts) {
        let Some(from) = from else { continue };
        let name = group["name"].as_str().map(str::to_owned);
        let (mut cost, mut tokens, mut unpriced) = (0.0, 0_i64, 0_i64);
        for event in events.iter().filter(|event| {
            event.ts >= from && paid_by(spender.provider, name.as_deref(), &event.model)
        }) {
            tokens = tokens.saturating_add(event.total());
            match pricing::cost(event) {
                Some(value) => cost += value,
                None => unpriced = unpriced.saturating_add(event.total()),
            }
        }
        group["period"] = json!({
            "from": from,
            "cost_usd": cost,
            "tokens": tokens,
            "unpriced_tokens": unpriced,
        });
    }
}
