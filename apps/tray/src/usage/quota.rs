//! Subscription quota as each CLI's own read-only query reports it, or for Grok the billing read
//! its CLI makes with the sign-in it keeps (ADR-0145). The answers go to the page that asked and
//! to the data root's `quota.json`, which the service reads to skip spent accounts (ADR-0150):
//! only each period's estimated quota is kept (see `period`), never the log. A failed look keeps
//! the account's last answer, and the tray starts from the snapshot it wrote last, so the page does
//! not blank out on a slow or failed query; this follows T3 Code's (MIT) handling, no code copied.

use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Mutex, mpsc};
use std::time::{Duration, Instant};

const LIMIT: Duration = Duration::from_secs(30);
const ANTIGRAVITY_LIMIT: Duration = Duration::from_secs(60);
const ANTIGRAVITY_MAX_STDOUT: usize = 2 * 1024 * 1024;
const ANTIGRAVITY_PARSE_ERROR: &str = "CLI returned no quota data (requires agy 1.5.22 or later)";
/// How long an answer, or a failure, stands before the next look.
const KEEP_MS: i64 = 5 * 60_000;
/// The shortest gap a refresh may force between two looks at one account.
const RETRY_MS: i64 = 60_000;
const SESSION_MINUTES: i64 = 5 * 60;
const DAY_MINUTES: i64 = 24 * 60;
const WEEK_MINUTES: i64 = 7 * DAY_MINUTES;
const MONTH_MINUTES: i64 = 30 * DAY_MINUTES;
const SNAPSHOT: &str = "quota.json";

/// One account of one CLI: `account` is "default" or a named account's id. `dir` is a named
/// Claude account's folder, or Grok's home. `spends` are the Claude folders whose sessions spend
/// this account's quota; empty is every session of the CLI.
#[derive(Clone)]
pub(super) struct Target {
    pub provider: &'static str,
    pub account: String,
    pub label: Option<String>,
    pub dir: Option<PathBuf>,
    pub program: PathBuf,
    pub spends: Vec<PathBuf>,
}

/// One account's looks: `checked_at` is the last look, answered or not; `groups` are the last
/// answer, from `answered_at`, kept through failed looks; `error` is why the last look failed.
#[derive(Clone, Default, Debug, PartialEq)]
pub(super) struct Entry {
    pub checked_at: i64,
    pub answered_at: i64,
    pub running: bool,
    pub groups: Vec<Value>,
    pub error: Option<String>,
    pub error_code: Option<String>,
    pub error_params: Option<Value>,
    /// The account has no subscription quota at all: nothing to show, nothing to keep.
    pub unsupported: bool,
}

fn error_code_of(error: &str) -> (Option<String>, Option<Value>) {
    let trimmed = error.trim();
    if trimmed == NO_SUBSCRIPTION {
        return (Some("quota.no_subscription".to_owned()), None);
    }
    if trimmed == ANTIGRAVITY_PARSE_ERROR {
        return (Some("quota.antigravity_parse_failed".to_owned()), None);
    }
    if let Some(rest) = trimmed.strip_prefix("Grok quota check failed (HTTP ")
        && let Some(status) = rest.strip_suffix(')')
    {
        return (
            Some("quota.grok_http_error".to_owned()),
            Some(json!({"status": status})),
        );
    }
    let code = match trimmed {
        "Could not start quota check" => Some("quota.start_failed"),
        "Quota check failed" => Some("quota.query_failed"),
        "CLI returned no quota data" => Some("quota.no_data"),
        "Could not start CLI" => Some("quota.cli_spawn_failed"),
        "Could not send request to CLI" => Some("quota.cli_write_failed"),
        "Quota check timed out" => Some("quota.timeout"),
        "Not signed in to Grok" => Some("quota.grok_not_logged_in"),
        "Could not read Grok sign-in file" => Some("quota.grok_auth_unreadable"),
        "Grok sign-in expired; open grok once to renew it" => Some("quota.grok_expired"),
        "Grok sign-in is invalid; open grok once to sign in again" => Some("quota.grok_invalid"),
        "Could not create network connection" => Some("quota.grok_network_failed"),
        "Could not connect to Grok" => Some("quota.grok_connect_failed"),
        "Grok returned no quota data" => Some("quota.grok_no_data"),
        _ => None,
    };
    (code.map(str::to_owned), None)
}

/// What Claude says of an account without a subscription (an API key, say).
pub(super) const NO_SUBSCRIPTION: &str = "This account has no subscription quota";

static CACHE: Mutex<BTreeMap<String, Entry>> = Mutex::new(BTreeMap::new());
/// Whether the cache has started from the last snapshot yet.
static WARMED: AtomicBool = AtomicBool::new(false);

fn now_ms() -> i64 {
    chrono::Utc::now().timestamp_millis()
}

fn key(target: &Target) -> String {
    format!("{}:{}", target.provider, target.account)
}

/// The default account of each installed CLI with a query, then each named Claude account. A
/// clean account spends another account's quota, so it is not looked at on its own.
fn targets() -> Vec<Target> {
    let detected = crate::detect::detected(false, crate::members::codex_source);
    let program = |provider: &str| {
        detected[provider]["installed"]
            .as_bool()
            .filter(|installed| *installed)
            .and(detected[provider]["path"].as_str())
            .map(PathBuf::from)
    };
    let home = dirs::home_dir().unwrap_or_default();
    let data_root = crate::data_files::data_root();
    let claude_accounts: Vec<_> = crate::accounts::read(&data_root)
        .unwrap_or_default()
        .into_iter()
        .filter(|account| account.provider == "claude")
        .collect();
    // The folders of the clean accounts that spend the quota of `owner` (None: the default one).
    let clean_of = |owner: Option<&str>| {
        claude_accounts
            .iter()
            .filter(move |account| {
                account.kind == crate::accounts::Kind::Clean && account.shares.as_deref() == owner
            })
            .map(|account| account.dir.clone())
            .collect::<Vec<_>>()
    };
    let mut targets = Vec::new();
    for provider in ["claude", "codex", "antigravity", "grok"] {
        if let Some(program) = program(provider) {
            // The default Claude folder is the one the query's `claude` uses.
            let spends = if provider == "claude" {
                let default = std::env::var_os(crate::accounts::auth::CONFIG_VARIABLE)
                    .filter(|dir| !dir.is_empty())
                    .map_or_else(|| home.join(".claude"), PathBuf::from);
                std::iter::once(default).chain(clean_of(None)).collect()
            } else {
                Vec::new()
            };
            targets.push(Target {
                provider,
                account: "default".to_owned(),
                // The name the user gave the default account, if any.
                label: crate::accounts::default_label(&data_root, provider),
                dir: (provider == "grok").then(|| home.join(".grok")),
                program,
                spends,
            });
        }
    }
    if let Some(program) = program("claude") {
        let named = claude_accounts
            .iter()
            .filter(|account| account.kind == crate::accounts::Kind::Named);
        targets.extend(named.map(|account| {
            Target {
                provider: "claude",
                account: account.id.clone(),
                label: Some(account.label.clone()),
                dir: Some(account.dir.clone()),
                program: program.clone(),
                spends: std::iter::once(account.dir.clone())
                    .chain(clean_of(Some(&account.id)))
                    .collect(),
            }
        }));
    }
    targets
}

/// What the page shows. Stale accounts are looked at again in the background; `force` is the
/// page's refresh button.
pub(super) fn report(force: bool) -> Value {
    let targets = targets();
    let now = now_ms();
    let mut cache = CACHE.lock().unwrap_or_else(|poison| poison.into_inner());
    if !WARMED.swap(true, Ordering::SeqCst)
        && let Some(document) = load_snapshot(&crate::data_files::data_root(), crate::PREVIEW)
    {
        for (name, entry) in warmed(&document, now) {
            cache.entry(name).or_insert(entry);
        }
    }
    cache.retain(|name, _| targets.iter().any(|target| key(target) == *name));
    let accounts: Vec<Value> = targets
        .iter()
        .map(|target| {
            let entry = cache.entry(key(target)).or_default();
            let age = now - entry.checked_at;
            if !entry.running && (age >= KEEP_MS || (force && age >= RETRY_MS)) {
                entry.running = true;
                let target = target.clone();
                let started = std::thread::Builder::new().spawn(move || {
                    let _settled = Settled(key(&target));
                    let answer = query(&target).map(|groups| with_period(&target, groups));
                    let mut cache = CACHE.lock().unwrap_or_else(|poison| poison.into_inner());
                    let Some(entry) = cache.get_mut(&key(&target)) else {
                        return;
                    };
                    *entry = settle(entry, answer, now_ms());
                    let pending = snapshot_of(&cache);
                    drop(cache);
                    save_snapshot(pending);
                });
                if started.is_err() {
                    entry.running = false;
                    entry.checked_at = now;
                    entry.error = Some("Could not start quota check".to_owned());
                    entry.error_code = Some("quota.start_failed".to_owned());
                    entry.error_params = None;
                }
            }
            json!({
                "provider": target.provider,
                "account": target.account,
                "label": target.label,
                // Named on the page beside the label when a CLI has several accounts.
                "email": (target.provider == "claude")
                    .then(|| target.spends.first().and_then(|folder| super::period::signed_in(folder, "emailAddress")))
                    .flatten()
                    .as_deref()
                    .and_then(masked),
                "checked_at": (entry.checked_at > 0).then_some(entry.checked_at),
                "answered_at": (entry.answered_at > 0).then_some(entry.answered_at),
                "running": entry.running,
                "groups": entry.groups,
                "error": entry.error,
                "error_code": entry.error_code,
                "error_params": entry.error_params,
                "unsupported": entry.unsupported,
            })
        })
        .collect();
    json!({ "accounts": accounts })
}

/// The entry after a look: an answer replaces everything; an account without a subscription keeps
/// nothing; any other failure keeps the last answer's windows still running, with its own time,
/// beside the reason, so the page keeps its bars and the snapshot is not emptied by a failure.
pub(super) fn settle(previous: &Entry, answer: Result<Vec<Value>, String>, now: i64) -> Entry {
    match answer {
        Ok(groups) => Entry {
            checked_at: now,
            answered_at: now,
            groups,
            ..Entry::default()
        },
        Err(error) if error == NO_SUBSCRIPTION => Entry {
            checked_at: now,
            error_code: Some("quota.no_subscription".to_owned()),
            error: Some(error),
            unsupported: true,
            ..Entry::default()
        },
        Err(error) => {
            let (error_code, error_params) = error_code_of(&error);
            let groups = current(&previous.groups, now);
            Entry {
                checked_at: now,
                answered_at: if groups.is_empty() {
                    0
                } else {
                    previous.answered_at
                },
                groups,
                error: Some(error),
                error_code,
                error_params,
                ..Entry::default()
            }
        }
    }
}

/// The groups without the windows whose reset has passed, which no longer say what is left; none
/// when no window is left at all.
fn current(groups: &[Value], now: i64) -> Vec<Value> {
    let kept: Vec<Value> = groups
        .iter()
        .map(|group| {
            let mut group = group.clone();
            if let Some(windows) = group["windows"].as_array_mut() {
                windows.retain(|window| window["resets_at"].as_i64().is_none_or(|at| at > now));
            }
            group
        })
        .collect();
    with_windows(kept).unwrap_or_default()
}

/// The snapshot as it stands in the data root, for the cache to start from. A preview build never
/// reads the data root's snapshot, as it never writes it.
pub(super) fn load_snapshot(root: &Path, preview: bool) -> Option<Value> {
    if preview {
        return None;
    }
    serde_json::from_slice(&std::fs::read(root.join(SNAPSHOT)).ok()?).ok()
}

/// The cache entries a snapshot gives back: each account's windows still running, answered when
/// the snapshot says, so they are looked at again once that answer is old. A Codex limit's windows
/// carry the limit's name as their model only in the snapshot, and lose it here again. Periods are
/// not in the snapshot; the next look adds them.
pub(super) fn warmed(document: &Value, now: i64) -> BTreeMap<String, Entry> {
    if document["version"] != 1 {
        return BTreeMap::new();
    }
    let accounts = document["accounts"].as_array().into_iter().flatten();
    accounts
        .filter_map(|item| {
            let provider = item["provider"].as_str().filter(|p| !p.is_empty())?;
            let account = match &item["account"] {
                Value::Null => "default",
                Value::String(account) if !account.is_empty() => account,
                _ => return None,
            };
            let answered_at = item["checked_at"].as_i64().filter(|at| *at > 0)?.min(now);
            let groups: Vec<Value> = item["groups"]
                .as_array()?
                .iter()
                .enumerate()
                .map(|(index, item)| {
                    let name = item["name"].as_str();
                    let windows: Vec<Value> = item["windows"]
                        .as_array()
                        .into_iter()
                        .flatten()
                        .filter_map(|w| {
                            let model = w["model"].as_str();
                            let model = model.filter(|m| {
                                !(provider == "codex" && index > 0 && Some(*m) == name)
                            });
                            window(
                                w["minutes"].as_i64()?,
                                model,
                                w["used_percent"].as_f64()?,
                                w["resets_at"].as_i64(),
                            )
                        })
                        .collect();
                    group(name, windows)
                })
                .collect();
            let groups = current(&groups, now);
            (!groups.is_empty()).then(|| {
                (
                    format!("{provider}:{account}"),
                    Entry {
                        checked_at: answered_at,
                        answered_at,
                        groups,
                        ..Entry::default()
                    },
                )
            })
        })
        .collect()
}

/// The address as the page shows it: its first two characters and its domain, so two accounts
/// on different services tell apart while the page never holds the whole address.
pub(super) fn masked(email: &str) -> Option<String> {
    let at = email.rfind('@').filter(|&at| at > 0)?;
    let local = &email[..at];
    let keep = local.chars().count().saturating_sub(1).clamp(1, 2);
    let head: String = local.chars().take(keep).collect();
    Some(format!("{head}***{}", &email[at..]))
}

/// Ends a look that stopped without an answer, so the account is looked at again later.
struct Settled(String);

impl Drop for Settled {
    fn drop(&mut self) {
        if !std::thread::panicking() {
            return;
        }
        let mut cache = CACHE.lock().unwrap_or_else(|poison| poison.into_inner());
        let Some(entry) = cache.get_mut(&self.0) else {
            return;
        };
        *entry = settle(entry, Err("Quota check failed".to_owned()), now_ms());
        let pending = snapshot_of(&cache);
        drop(cache);
        save_snapshot(pending);
    }
}

/// Numbers each snapshot in the order the cache changed; taken under the cache lock.
static GENERATION: AtomicU64 = AtomicU64::new(0);
/// The newest generation written, held while writing so an older snapshot never lands last.
static WRITTEN: Mutex<u64> = Mutex::new(0);

/// Every account's latest answer, numbered; built under the cache lock, written after it. An
/// answer kept through a failed look stays, with the time it was answered.
fn snapshot_of(cache: &BTreeMap<String, Entry>) -> (u64, Value) {
    let answered = cache.iter().filter_map(|(name, entry)| {
        let (provider, account) = name.split_once(':')?;
        (entry.answered_at > 0 && !entry.groups.is_empty()).then_some((
            provider,
            account,
            entry.answered_at,
            entry.groups.as_slice(),
        ))
    });
    (
        GENERATION.fetch_add(1, Ordering::SeqCst) + 1,
        snapshot(answered),
    )
}

/// Replaces `quota.json` unless a newer snapshot was already written. Preview builds leave the
/// data root alone.
fn save_snapshot((generation, document): (u64, Value)) {
    if crate::PREVIEW {
        return;
    }
    let mut written = WRITTEN.lock().unwrap_or_else(|poison| poison.into_inner());
    if generation <= *written {
        return;
    }
    *written = generation;
    if let Err(error) = write_snapshot(&crate::data_files::data_root(), &document) {
        eprintln!("agentnave: quota snapshot: {error}");
    }
}

pub(super) fn write_snapshot(root: &Path, document: &Value) -> Result<(), String> {
    crate::data_files::write_atomic(root, SNAPSHOT, document)
}

/// The snapshot the service reads (ADR-0150): `(provider, account, checked_at, groups)` per
/// answered account, the default account as `null`. A failed query is left out: failing is not
/// being spent. Only names and windows are kept, nothing the page adds for itself.
pub(super) fn snapshot<'a>(
    answered: impl IntoIterator<Item = (&'a str, &'a str, i64, &'a [Value])>,
) -> Value {
    let accounts: Vec<Value> = answered
        .into_iter()
        .map(|(provider, account, checked_at, groups)| {
            let groups: Vec<Value> = groups
                .iter()
                .enumerate()
                .map(|(index, group)| {
                    let name = group["name"].as_str();
                    // A Codex limit after the account's main one meters only the models it names.
                    let named = (provider == "codex" && index > 0).then_some(name);
                    let windows: Vec<Value> = group["windows"]
                        .as_array()
                        .into_iter()
                        .flatten()
                        .filter_map(|window| {
                            let model = match named {
                                // Unnamed, it cannot be told which models it meters: left out.
                                Some(name) => Some(window["model"].as_str().or(name)?),
                                None => window["model"].as_str(),
                            };
                            Some(snapshot_window(window, model))
                        })
                        .collect();
                    json!({ "name": name, "windows": windows })
                })
                .collect();
            json!({
                "provider": provider,
                "account": (account != "default").then_some(account),
                "checked_at": checked_at,
                "groups": groups,
            })
        })
        .collect();
    json!({ "version": 1, "accounts": accounts })
}

fn snapshot_window(window: &Value, model: Option<&str>) -> Value {
    json!({
        "minutes": window["minutes"],
        "model": model,
        "used_percent": window["used_percent"],
        "resets_at": window["resets_at"],
    })
}

/// The groups with what the account spent in each weekly period; left as they are when the
/// usage log cannot be read.
fn with_period(target: &Target, mut groups: Vec<Value>) -> Vec<Value> {
    if let Ok(conn) = super::db::open(&crate::data_files::data_root()) {
        let spender = super::period::Spender {
            provider: target.provider,
            account: &target.account,
            folders: &target.spends,
            desktop: &super::discover::live_desktop_dirs(),
        };
        super::period::add(&conn, &spender, &mut groups, now_ms());
    }
    groups
}

pub(super) fn query(target: &Target) -> Result<Vec<Value>, String> {
    let groups = match target.provider {
        "claude" => claude(&target.program, target.dir.as_deref()),
        "codex" => codex(&target.program),
        "grok" => grok(target.dir.as_deref().ok_or("Not signed in to Grok")?),
        _ => antigravity(&target.program),
    }?;
    with_windows(groups)
}

/// An answer naming no window is no answer: the page says so rather than show an empty card.
pub(super) fn with_windows(groups: Vec<Value>) -> Result<Vec<Value>, String> {
    let any = groups
        .iter()
        .any(|group| group["windows"].as_array().is_some_and(|w| !w.is_empty()));
    if any {
        Ok(groups)
    } else {
        Err("CLI returned no quota data".to_owned())
    }
}

/// The CLI with the same quiet setup as the sign-in check.
fn command(program: &Path) -> Command {
    let mut command = Command::new(program);
    command.current_dir(crate::temp_dir::usable());
    for name in crate::terminal::parent_session_names(std::env::vars_os()) {
        command.env_remove(name);
    }
    crate::temp_dir::apply_to_command(&mut command);
    if let Some(path) = crate::detect::search_path(program) {
        command.env("PATH", path);
    }
    command
}

/// Writes `input` and reads lines until `answer` picks one, then stops the process: these CLIs
/// keep running while their stdin stays open.
fn ask(
    mut command: Command,
    input: &[u8],
    answer: impl Fn(&Value) -> Option<Value>,
) -> Result<Value, String> {
    #[cfg(unix)]
    std::os::unix::process::CommandExt::process_group(&mut command, 0);
    crate::process::hide_window(&mut command);
    let mut child = command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| "Could not start CLI".to_owned())?;
    let mut stdin = child.stdin.take();
    let stdout = child.stdout.take();
    let (lines, received) = mpsc::channel();
    if let Some(stdout) = stdout {
        std::thread::spawn(move || {
            for line in BufReader::new(stdout).lines() {
                let Ok(line) = line else { break };
                if lines.send(line).is_err() {
                    break;
                }
            }
        });
    }
    let written = stdin
        .as_mut()
        .is_some_and(|pipe| pipe.write_all(input).and_then(|()| pipe.flush()).is_ok());
    let deadline = Instant::now() + LIMIT;
    let result = loop {
        if !written {
            break Err("Could not send request to CLI".to_owned());
        }
        let left = deadline.saturating_duration_since(Instant::now());
        // A CLI that keeps talking past the deadline is still out of time.
        if left.is_zero() {
            break Err("Quota check timed out".to_owned());
        }
        match received.recv_timeout(left) {
            Ok(line) => {
                if let Some(found) = serde_json::from_str::<Value>(&line)
                    .ok()
                    .and_then(|line| answer(&line))
                {
                    break Ok(found);
                }
            }
            Err(mpsc::RecvTimeoutError::Timeout) => break Err("Quota check timed out".to_owned()),
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                break Err("CLI returned no quota data".to_owned());
            }
        }
    };
    drop(stdin);
    crate::process::stop(&mut child, true);
    result
}

// Claude: the Agent SDK's `get_usage` control request, without a prompt, MCP servers or hooks.

const CLAUDE_REQUESTS: &str = concat!(
    r#"{"type":"control_request","request_id":"1","request":{"subtype":"initialize"}}"#,
    "\n",
    r#"{"type":"control_request","request_id":"2","request":{"subtype":"get_usage","skip_behaviors":true}}"#,
    "\n",
);

fn claude(program: &Path, dir: Option<&Path>) -> Result<Vec<Value>, String> {
    let mut command = command(program);
    command.args([
        "--output-format",
        "stream-json",
        "--verbose",
        "--input-format",
        "stream-json",
        "--no-session-persistence",
        "--strict-mcp-config",
        "--settings",
        r#"{"disableAllHooks":true}"#,
    ]);
    // Nor the account's claude.ai connectors, which --strict-mcp-config leaves on (ADR-0144).
    command.env("ENABLE_CLAUDEAI_MCP_SERVERS", "false");
    if let Some(dir) = dir {
        command.env(crate::accounts::auth::CONFIG_VARIABLE, dir);
    }
    let reply = ask(command, CLAUDE_REQUESTS.as_bytes(), |line| {
        (line["type"] == "control_response" && line["response"]["request_id"] == "2")
            .then(|| line["response"].clone())
    })?;
    claude_groups(&reply)
}

/// Claude's `get_usage`, as T3 Code reads it: `five_hour`, `seven_day` and each `model_scoped`
/// window with its `utilization` (already 0-100), or the older `limits` list. No subscription at
/// all is told apart from an answer without windows.
pub(super) fn claude_groups(reply: &Value) -> Result<Vec<Value>, String> {
    if reply["subtype"] != "success" {
        return Err("CLI returned no quota data".to_owned());
    }
    let usage = &reply["response"];
    if usage["rate_limits_available"] == false {
        return Err(NO_SUBSCRIPTION.to_owned());
    }
    let limits = &usage["rate_limits"];
    let named = [("five_hour", SESSION_MINUTES), ("seven_day", WEEK_MINUTES)];
    let newer = named.iter().any(|(name, _)| limits[*name].is_object())
        || limits["model_scoped"].is_array();
    let windows: Vec<Value> = if newer {
        let scoped = limits["model_scoped"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|item| {
                Some((
                    WEEK_MINUTES,
                    Some(item["display_name"].as_str().filter(|m| !m.is_empty())?),
                    item,
                ))
            });
        named
            .iter()
            .map(|(name, minutes)| (*minutes, None, &limits[*name]))
            .chain(scoped)
            .filter_map(|(minutes, model, item)| {
                window(
                    minutes,
                    model,
                    item["utilization"].as_f64()?,
                    rfc3339(&item["resets_at"]),
                )
            })
            .collect()
    } else {
        limits["limits"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|limit| {
                let minutes = match limit["kind"].as_str()? {
                    "session" => SESSION_MINUTES,
                    "weekly_all" | "weekly_scoped" => WEEK_MINUTES,
                    _ => return None,
                };
                let model = limit["scope"]["model"]["display_name"].as_str();
                // A model's own window that names no model cannot stand for the whole account.
                if limit["kind"] == "weekly_scoped" && model.is_none() {
                    return None;
                }
                let used = limit["percent_precise"]
                    .as_f64()
                    .or_else(|| limit["percent"].as_f64())?;
                window(minutes, model, used, rfc3339(&limit["resets_at"]))
            })
            .collect()
    };
    Ok(vec![group(None, windows)])
}

// Codex: the app-server's `account/rateLimits/read`, as the service asks it on a quota failure.

const CODEX_REQUESTS: &str = concat!(
    r#"{"method":"initialize","id":1,"params":{"clientInfo":{"name":"agentnave","title":"AgentNave","version":"0"}}}"#,
    "\n",
    r#"{"method":"initialized"}"#,
    "\n",
    r#"{"method":"account/rateLimits/read","id":2}"#,
    "\n",
);

fn codex(program: &Path) -> Result<Vec<Value>, String> {
    let mut command = command(program);
    command.arg("app-server");
    let reply = ask(command, CODEX_REQUESTS.as_bytes(), |line| {
        (line["id"] == 2).then(|| line.clone())
    })?;
    codex_groups(&reply)
}

/// Each limit's windows. As T3 Code reads them, `primary` and `secondary` are positions: without
/// `windowDurationMins`, `primary` is the 5-hour window (30 days on the Free and Go plans) and
/// `secondary` the weekly one; an `individualLimit` is a monthly credit limit given as what is left.
pub(super) fn codex_groups(reply: &Value) -> Result<Vec<Value>, String> {
    let result = &reply["result"];
    if !result.is_object() {
        return Err("CLI returned no quota data".to_owned());
    }
    let main = &result["rateLimits"];
    let mut limits: Vec<&Value> = match result["rateLimitsByLimitId"].as_object() {
        Some(by_id) if !by_id.is_empty() => by_id.values().collect(),
        _ => vec![main],
    };
    // The account's main limit first, the model-specific ones after it.
    limits.sort_by_key(|limit| limit["limitId"] != main["limitId"]);
    Ok(limits
        .into_iter()
        .map(|limit| {
            let plan = limit["planType"]
                .as_str()
                .or_else(|| main["planType"].as_str());
            let first = if matches!(plan, Some("free" | "go")) {
                MONTH_MINUTES
            } else {
                SESSION_MINUTES
            };
            let seconds = |value: &Value| {
                value
                    .as_i64()
                    .filter(|seconds| *seconds > 0)
                    .and_then(|seconds| seconds.checked_mul(1000))
            };
            let mut windows: Vec<Value> = [("primary", first), ("secondary", WEEK_MINUTES)]
                .iter()
                .filter_map(|(name, fallback)| {
                    let item = &limit[*name];
                    let minutes = item["windowDurationMins"].as_i64().unwrap_or(*fallback);
                    window(
                        minutes,
                        None,
                        item["usedPercent"].as_f64()?,
                        seconds(&item["resetsAt"]),
                    )
                })
                .collect();
            let individual = &limit["individualLimit"];
            if let Some(left) = individual["remainingPercent"].as_f64() {
                windows.extend(window(
                    MONTH_MINUTES,
                    None,
                    100.0 - left,
                    seconds(&individual["resetsAt"]),
                ));
            }
            group(limit["limitName"].as_str(), windows)
        })
        .collect())
}

// Antigravity: `agy usage --json`, one group of models per row. Streams stdout and stops the
// process tree as soon as the quota JSON arrives, avoiding the CLI's 5s telemetry shutdown tail.

fn has_antigravity_groups(value: &Value) -> bool {
    value["command"]["data"]["groups"].is_array()
}

/// Ensures the spawned CLI process tree is terminated and reaped on every exit path, including
/// early return, thread-spawn failure, timeout, and unwinding.
struct ChildTree {
    child: Child,
    guard: crate::process::ProcessTreeGuard,
}

impl Drop for ChildTree {
    fn drop(&mut self) {
        self.guard.terminate();
        #[cfg(windows)]
        {
            let _ = self.child.kill();
            let _ = self.child.wait();
        }
        #[cfg(not(windows))]
        crate::process::stop(&mut self.child, true);
    }
}

/// Scans `buffer` for a complete top-level JSON object containing `command.data.groups`, skipping
/// any leading non-JSON noise and draining already-scanned prefixes so memory stays bounded.
fn take_antigravity_reply(buffer: &mut Vec<u8>) -> Option<Value> {
    let mut cursor = 0;
    while cursor < buffer.len() {
        let Some(rel_start) = buffer[cursor..].iter().position(|&b| b == b'{') else {
            buffer.clear();
            return None;
        };
        let start = cursor + rel_start;
        let mut depth = 0usize;
        let mut in_string = false;
        let mut escaped = false;
        let mut end = None;
        for (idx, &b) in buffer[start..].iter().enumerate() {
            if in_string {
                if escaped {
                    escaped = false;
                } else if b == b'\\' {
                    escaped = true;
                } else if b == b'"' {
                    in_string = false;
                }
                continue;
            }
            match b {
                b'"' => in_string = true,
                b'{' => depth += 1,
                b'}' => {
                    depth = depth.saturating_sub(1);
                    if depth == 0 {
                        end = Some(start + idx);
                        break;
                    }
                }
                _ => {}
            }
        }
        let Some(end) = end else {
            // Incomplete candidate still streaming in; drop everything before its opening `{`.
            if start > 0 {
                buffer.drain(..start);
            }
            return None;
        };
        match serde_json::from_slice::<Value>(&buffer[start..=end]) {
            Ok(value) if has_antigravity_groups(&value) => return Some(value),
            Ok(_) => cursor = end + 1,
            Err(_) => cursor = start + 1,
        }
    }
    buffer.clear();
    None
}

fn antigravity(program: &Path) -> Result<Vec<Value>, String> {
    antigravity_with_limit(program, ANTIGRAVITY_LIMIT)
}

pub(super) fn antigravity_with_limit(
    program: &Path,
    limit: Duration,
) -> Result<Vec<Value>, String> {
    let mut command = command(program);
    command.args(["usage", "--json"]);
    command.env("AGY_CLI_DISABLE_AUTO_UPDATE", "true");
    command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    let (child, guard) = crate::process::spawn_process_tree(&mut command)
        .map_err(|_| "Could not start CLI".to_owned())?;
    let mut tree = ChildTree { child, guard };
    let stdout = tree.child.stdout.take();
    let (chunks, received) = mpsc::sync_channel::<Vec<u8>>(64);
    if let Some(mut stdout) = stdout {
        std::thread::Builder::new()
            .spawn(move || {
                let mut buf = [0u8; 4096];
                loop {
                    match stdout.read(&mut buf) {
                        Ok(0) | Err(_) => break,
                        Ok(n) => {
                            if chunks.send(buf[..n].to_vec()).is_err() {
                                break;
                            }
                        }
                    }
                }
            })
            .map_err(|_| "Could not start quota check".to_owned())?;
    }
    let deadline = Instant::now() + limit;
    let mut buffer = Vec::new();
    let reply = loop {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            break Err("Quota check timed out".to_owned());
        }
        match received.recv_timeout(left) {
            Ok(chunk) => {
                if buffer.len().saturating_add(chunk.len()) > ANTIGRAVITY_MAX_STDOUT {
                    break Err(ANTIGRAVITY_PARSE_ERROR.to_owned());
                }
                buffer.extend_from_slice(&chunk);
                if let Some(value) = take_antigravity_reply(&mut buffer) {
                    break Ok(value);
                }
            }
            Err(mpsc::RecvTimeoutError::Timeout) => break Err("Quota check timed out".to_owned()),
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                break take_antigravity_reply(&mut buffer)
                    .ok_or_else(|| ANTIGRAVITY_PARSE_ERROR.to_owned());
            }
        }
    };
    drop(tree);
    antigravity_groups(&reply?)
}

pub(super) fn antigravity_groups(reply: &Value) -> Result<Vec<Value>, String> {
    let Some(groups) = reply["command"]["data"]["groups"].as_array() else {
        return Err("CLI returned no quota data".to_owned());
    };
    Ok(groups
        .iter()
        .map(|item| {
            let windows = item["buckets"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|bucket| {
                    let minutes = match bucket["window"].as_str()? {
                        "5h" => SESSION_MINUTES,
                        "weekly" => WEEK_MINUTES,
                        _ => return None,
                    };
                    let left = bucket["remaining_fraction"].as_f64()?;
                    // A window that has not started yet reports the epoch as its reset.
                    let at = rfc3339(&bucket["reset_time"]).filter(|at| *at > 0);
                    window(minutes, None, (1.0 - left) * 100.0, at)
                })
                .collect();
            group(item["name"].as_str(), windows)
        })
        .collect())
}

// Grok: `grok usage` needs its background service, so the tray makes the billing read the CLI
// makes, with the sign-in the CLI keeps in auth.json. The file is only read; the CLI renews it.

const GROK_BILLING: &str = "https://cli-chat-proxy.grok.com/v1/billing?format=credits";
const GROK_ISSUER: &str = "https://auth.x.ai";
/// A token this close to its end may lapse before the read arrives.
const GROK_SKEW_MS: i64 = 5 * 60_000;

/// The xAI sign-in in auth.json as the token and its user id; an alternate issuer's token (Grok
/// Build's Cursor sign-in) is refused by billing, so it is not used.
pub(super) fn grok_session(auth: &Value, now: i64) -> Result<(String, Option<String>), String> {
    let entry = auth
        .as_object()
        .into_iter()
        .flatten()
        .find(|(issuer, entry)| {
            (*issuer == GROK_ISSUER || issuer.starts_with(&format!("{GROK_ISSUER}::")))
                && entry["key"].as_str().is_some_and(|key| !key.is_empty())
        })
        .map(|(_, entry)| entry)
        .ok_or("Not signed in to Grok")?;
    if rfc3339(&entry["expires_at"]).is_some_and(|end| end - now < GROK_SKEW_MS) {
        return Err("Grok sign-in expired; open grok once to renew it".to_owned());
    }
    Ok((
        entry["key"].as_str().unwrap_or_default().to_owned(),
        entry["user_id"].as_str().map(str::to_owned),
    ))
}

fn grok(home: &Path) -> Result<Vec<Value>, String> {
    let auth =
        std::fs::read(home.join("auth.json")).map_err(|_| "Not signed in to Grok".to_owned())?;
    let auth =
        serde_json::from_slice(&auth).map_err(|_| "Could not read Grok sign-in file".to_owned())?;
    let (key, user) = grok_session(&auth, now_ms())?;
    let _ = rustls::crypto::ring::default_provider().install_default();
    let client = reqwest::blocking::Client::builder()
        .timeout(LIMIT)
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .map_err(|_| "Could not create network connection".to_owned())?;
    let mut request = client
        .get(GROK_BILLING)
        .bearer_auth(key)
        .header("X-XAI-Token-Auth", "xai-grok-cli")
        .header("Accept", "application/json");
    if let Some(user) = user {
        request = request.header("x-userid", user);
    }
    // Errors are worded here: reqwest's own text may carry the request's details.
    let response = request.send().map_err(|error| {
        if error.is_timeout() {
            "Quota check timed out".to_owned()
        } else {
            "Could not connect to Grok".to_owned()
        }
    })?;
    match response.status().as_u16() {
        200..=299 => {}
        401 | 403 => {
            return Err("Grok sign-in is invalid; open grok once to sign in again".to_owned());
        }
        status => return Err(format!("Grok quota check failed (HTTP {status})")),
    }
    let reply = response
        .json::<Value>()
        .map_err(|_| "Grok returned no quota data".to_owned())?;
    grok_groups(&reply)
}

/// The current period's credits, else a monthly budget as spent of its limit.
pub(super) fn grok_groups(reply: &Value) -> Result<Vec<Value>, String> {
    let config = if reply["config"].is_object() {
        &reply["config"]
    } else {
        reply
    };
    let period = &config["currentPeriod"];
    let end = rfc3339(&period["end"]).or_else(|| rfc3339(&config["billingPeriodEnd"]));
    let money = |value: &Value| {
        value["val"]
            .as_f64()
            .or_else(|| value["val"].as_str()?.parse().ok())
    };
    let found = if let Some(used) = config["creditUsagePercent"].as_f64() {
        let minutes = match period["type"].as_str() {
            Some("USAGE_PERIOD_TYPE_DAILY") => DAY_MINUTES,
            Some("USAGE_PERIOD_TYPE_MONTHLY") => MONTH_MINUTES,
            _ => WEEK_MINUTES,
        };
        window(minutes, None, used, end)
    } else {
        match (money(&config["used"]), money(&config["monthlyLimit"])) {
            (Some(used), Some(limit)) if limit > 0.0 => {
                window(MONTH_MINUTES, None, used / limit * 100.0, end)
            }
            _ => None,
        }
    };
    let window = found.ok_or("Grok returned no quota data")?;
    Ok(vec![group(None, vec![window])])
}

fn rfc3339(value: &Value) -> Option<i64> {
    chrono::DateTime::parse_from_rfc3339(value.as_str()?)
        .ok()
        .map(|at| at.timestamp_millis())
}

/// A window the page can draw; a percentage past 100 is a broken report and is left out.
fn window(minutes: i64, model: Option<&str>, used: f64, resets_at: Option<i64>) -> Option<Value> {
    (used.is_finite() && (0.0..=101.0).contains(&used) && minutes > 0).then(|| {
        json!({
            "minutes": minutes,
            "model": model,
            "used_percent": used.min(100.0),
            "resets_at": resets_at,
        })
    })
}

fn group(name: Option<&str>, windows: Vec<Value>) -> Value {
    json!({ "name": name, "windows": windows })
}
