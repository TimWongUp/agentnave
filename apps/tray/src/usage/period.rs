//! What an account has spent in its weekly quota period, from the local session logs, and the
//! whole period's quota that spending implies (ADR-0145): the cost at list prices and the tokens
//! of the calls the subscription pays for. Each period's latest estimate is kept in
//! `quota_periods`, so what a subscription gives can be followed week by week.

use super::{Event, pricing};
use rusqlite::{Connection, params};
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};

const WEEK_MINUTES: i64 = 7 * 24 * 60;
const WEEK_MS: i64 = WEEK_MINUTES * 60_000;
/// Below this share used, a percentage rounded by the CLI moves the estimate too far.
const MIN_USED: f64 = 10.0;

/// Whose calls count: one CLI's, and for Claude only the sessions kept in `folders` (an
/// account's folder and those of the clean accounts that spend its quota) plus the Claude
/// Desktop sessions (in `desktop`, its data folders) of the accounts those folders sign in to.
/// No folders is every session of the CLI, as for a CLI with one account.
pub(super) struct Spender<'a> {
    pub provider: &'a str,
    pub account: &'a str,
    pub folders: &'a [PathBuf],
    pub desktop: &'a [PathBuf],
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

/// The weekly window a group's period follows, as its end and the share used; Codex's
/// model-specific limits have none of their own spending to tell.
fn weekly(provider: &str, group: &Value) -> Option<(i64, f64)> {
    if provider == "codex" && !group["name"].is_null() {
        return None;
    }
    let window = group["windows"]
        .as_array()?
        .iter()
        .find(|window| window["minutes"] == WEEK_MINUTES && window["model"].is_null())?;
    Some((
        window["resets_at"].as_i64()?,
        window["used_percent"].as_f64()?,
    ))
}

/// What a folder's `.claude.json` says of the Claude account it signs in to (`oauthAccount`'s
/// `field`); the default `~/.claude` signs in through the file beside it, `~/.claude.json`, and
/// may hold a `.claude.json` of its own that names no account.
pub(super) fn signed_in(folder: &Path, field: &str) -> Option<String> {
    let named = |file: PathBuf| {
        let config: Value = serde_json::from_slice(&std::fs::read(file).ok()?).ok()?;
        config["oauthAccount"][field]
            .as_str()
            .filter(|value| !value.is_empty())
            .map(str::to_owned)
    };
    named(folder.join(".claude.json")).or_else(|| {
        (folder.file_name()? == ".claude").then(|| named(folder.parent()?.join(".claude.json")))?
    })
}

fn path_text(path: &Path) -> String {
    path.to_string_lossy().trim_end_matches('/').to_owned()
}

/// Claude Desktop's code sessions by the account that ran them: Desktop keeps each session's
/// metadata, after its log is gone too, in `claude-code-sessions/<account>/<org>/*.json`
/// (`cliSessionId`). Their logs go to the default `~/.claude` whichever account Desktop signs in
/// to, so this, not the log's folder, says whose they are.
fn desktop_owners(desktop: &[PathBuf]) -> HashMap<String, String> {
    let mut owners = HashMap::new();
    let entries = |dir: &Path| std::fs::read_dir(dir).into_iter().flatten().flatten();
    for dir in desktop {
        for account in entries(&dir.join("claude-code-sessions")) {
            let id = account.file_name().to_string_lossy().into_owned();
            for org in entries(&account.path()) {
                for entry in entries(&org.path()) {
                    let path = entry.path();
                    if path.extension().is_none_or(|ext| ext != "json") {
                        continue;
                    }
                    let Some(meta) = super::read_small_json(&path) else {
                        continue;
                    };
                    for key in ["cliSessionId", "lastAssistantCliSessionId"] {
                        if let Some(session) = meta[key].as_str() {
                            owners.insert(session.to_owned(), id.clone());
                        }
                    }
                }
            }
        }
    }
    owners
}

/// The sessions whose spending is this account's, by session id: Claude Code's under each folder
/// (`<folder>/projects/<project>/<id>.jsonl`, subagents under `<id>/subagents/`) that Desktop
/// does not name as another account's, then Claude Desktop's of the same accounts, its
/// agent-mode logs being
/// `local-agent-mode-sessions/<account>/<org>/local_*/.claude/projects/<project>/<id>.jsonl`.
fn sessions(conn: &Connection, spender: &Spender) -> rusqlite::Result<HashSet<String>> {
    let mut stmt = conn.prepare("SELECT provider, source_path FROM source_cursors")?;
    let paths: Vec<(String, String)> = stmt
        .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?
        .collect::<rusqlite::Result<_>>()?;
    let stem = |name: &str| name.trim_end_matches(".jsonl").to_owned();
    let owners = desktop_owners(spender.desktop);
    let mut found = HashSet::new();
    let folders: Vec<String> = spender
        .folders
        .iter()
        .map(|folder| format!("{}/projects/", path_text(folder)))
        .collect();
    let accounts: HashSet<String> = spender
        .folders
        .iter()
        .filter_map(|f| signed_in(f, "accountUuid"))
        .collect();
    for (provider, path) in &paths {
        if provider == "claude" {
            if let Some(rest) = folders
                .iter()
                .find_map(|prefix| path.strip_prefix(prefix.as_str()))
            {
                let session = rest.split('/').nth(1).map(stem);
                found.extend(
                    session
                        .filter(|id| owners.get(id).is_none_or(|owner| accounts.contains(owner))),
                );
            }
        } else if provider == "claude-desktop" {
            let mine = spender.desktop.iter().any(|dir| {
                accounts.iter().any(|account| {
                    let prefix = format!("{}/local-agent-mode-sessions/{account}/", path_text(dir));
                    path.starts_with(&prefix)
                })
            });
            if mine {
                found.extend(path.rsplit('/').next().map(stem));
            }
        }
    }
    found.extend(
        owners
            .into_iter()
            .filter(|(_, owner)| accounts.contains(owner))
            .map(|(session, _)| session),
    );
    Ok(found)
}

/// Adds `period` to each group with a weekly window that has started: `from`, what was spent
/// (`cost_usd`, `tokens`, `unpriced_tokens`) and `estimate`, the whole period's quota as that
/// spending over the share used (null while too little is used to tell).
pub(super) fn add(conn: &Connection, spender: &Spender, groups: &mut [Value], now: i64) {
    let weeks: Vec<Option<(i64, f64)>> = groups
        .iter()
        .map(|group| weekly(spender.provider, group).filter(|(end, _)| end - WEEK_MS <= now))
        .collect();
    let Some(earliest) = weeks.iter().flatten().map(|(end, _)| end - WEEK_MS).min() else {
        return;
    };
    let Ok(events) = super::db::events(conn, earliest, now.saturating_add(1)) else {
        return;
    };
    let sessions = if spender.folders.is_empty() {
        None
    } else {
        match sessions(conn, spender) {
            Ok(found) => Some(found),
            Err(_) => return,
        }
    };
    let mine = |event: &&Event| {
        (event.provider == spender.provider
            || (spender.provider == "claude" && event.provider == "claude-desktop"))
            && sessions
                .as_ref()
                .is_none_or(|found| found.contains(&event.root) || found.contains(&event.session))
    };
    let events: Vec<&Event> = events.iter().filter(mine).collect();
    for (group, week) in groups.iter_mut().zip(weeks) {
        let Some((end, used)) = week else { continue };
        let from = end - WEEK_MS;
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
        let estimate = (used >= MIN_USED && tokens > 0).then(|| {
            let whole = 100.0 / used.min(100.0);
            (cost * whole, (tokens as f64 * whole).round() as i64)
        });
        if let Some((estimate_usd, estimate_tokens)) = estimate {
            let _ = conn.execute(
                "INSERT INTO quota_periods VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)
                 ON CONFLICT (provider, account, quota, period_end) DO UPDATE SET
                    used_percent = excluded.used_percent, spent_usd = excluded.spent_usd,
                    spent_tokens = excluded.spent_tokens, estimate_usd = excluded.estimate_usd,
                    estimate_tokens = excluded.estimate_tokens, updated_at = excluded.updated_at",
                params![
                    spender.provider,
                    spender.account,
                    name.as_deref().unwrap_or_default(),
                    // A reset reported to the millisecond drifts either way between readings.
                    (end + 30_000) / 60_000 * 60_000,
                    used,
                    cost,
                    tokens,
                    estimate_usd,
                    estimate_tokens,
                    now,
                ],
            );
        }
        group["period"] = json!({
            "from": from,
            "cost_usd": cost,
            "tokens": tokens,
            "unpriced_tokens": unpriced,
            "estimate": estimate.map(|(cost_usd, tokens)| json!({"cost_usd": cost_usd, "tokens": tokens})),
        });
    }
}
