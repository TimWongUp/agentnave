//! Subscription quota as each CLI's own read-only query reports it, or for Grok the billing read
//! its CLI makes with the sign-in it keeps (ADR-0145). The answers go to the page that asked and
//! to the data root's `quota.json`, which the service reads to skip spent accounts (ADR-0150):
//! only each period's estimated quota is kept (see `period`), never the log.

use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, mpsc};
use std::time::{Duration, Instant};

const LIMIT: Duration = Duration::from_secs(30);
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

#[derive(Clone, Default)]
struct Entry {
    checked_at: i64,
    running: bool,
    groups: Vec<Value>,
    error: Option<String>,
}

static CACHE: Mutex<BTreeMap<String, Entry>> = Mutex::new(BTreeMap::new());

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
                    *entry = match answer {
                        Ok(groups) => Entry {
                            checked_at: now_ms(),
                            groups,
                            ..Entry::default()
                        },
                        Err(error) => Entry {
                            checked_at: now_ms(),
                            error: Some(error),
                            ..Entry::default()
                        },
                    };
                    let pending = snapshot_of(&cache);
                    drop(cache);
                    save_snapshot(pending);
                });
                if started.is_err() {
                    entry.running = false;
                    entry.checked_at = now;
                    entry.error = Some("无法开始查询".to_owned());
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
                "running": entry.running,
                "groups": entry.groups,
                "error": entry.error,
            })
        })
        .collect();
    json!({ "accounts": accounts })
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
        *entry = Entry {
            checked_at: now_ms(),
            error: Some("查询出错".to_owned()),
            ..Entry::default()
        };
        let pending = snapshot_of(&cache);
        drop(cache);
        save_snapshot(pending);
    }
}

/// Numbers each snapshot in the order the cache changed; taken under the cache lock.
static GENERATION: AtomicU64 = AtomicU64::new(0);
/// The newest generation written, held while writing so an older snapshot never lands last.
static WRITTEN: Mutex<u64> = Mutex::new(0);

/// Every account's latest answer, numbered; built under the cache lock, written after it.
fn snapshot_of(cache: &BTreeMap<String, Entry>) -> (u64, Value) {
    let answered = cache.iter().filter_map(|(name, entry)| {
        let (provider, account) = name.split_once(':')?;
        (entry.error.is_none() && entry.checked_at > 0 && !entry.groups.is_empty()).then_some((
            provider,
            account,
            entry.checked_at,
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
        "grok" => grok(target.dir.as_deref().ok_or("没有登录 Grok")?),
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
        Err("CLI 没有给出额度".to_owned())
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
        .map_err(|_| "无法启动 CLI".to_owned())?;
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
            break Err("无法向 CLI 写入请求".to_owned());
        }
        let left = deadline.saturating_duration_since(Instant::now());
        // A CLI that keeps talking past the deadline is still out of time.
        if left.is_zero() {
            break Err("查询超时".to_owned());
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
            Err(mpsc::RecvTimeoutError::Timeout) => break Err("查询超时".to_owned()),
            Err(mpsc::RecvTimeoutError::Disconnected) => break Err("CLI 没有给出额度".to_owned()),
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

pub(super) fn claude_groups(reply: &Value) -> Result<Vec<Value>, String> {
    if reply["subtype"] != "success" {
        return Err("CLI 没有给出额度".to_owned());
    }
    let usage = &reply["response"];
    if usage["rate_limits_available"] != true {
        return Err("这个账号没有订阅额度".to_owned());
    }
    let windows = usage["rate_limits"]["limits"]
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
        .collect();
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

pub(super) fn codex_groups(reply: &Value) -> Result<Vec<Value>, String> {
    let result = &reply["result"];
    if !result.is_object() {
        return Err("CLI 没有给出额度".to_owned());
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
            let windows = ["primary", "secondary"]
                .iter()
                .filter_map(|name| {
                    let item = &limit[*name];
                    let at = item["resetsAt"]
                        .as_i64()
                        .and_then(|seconds| seconds.checked_mul(1000));
                    window(
                        item["windowDurationMins"].as_i64()?,
                        None,
                        item["usedPercent"].as_f64()?,
                        at,
                    )
                })
                .collect();
            group(limit["limitName"].as_str(), windows)
        })
        .collect())
}

// Antigravity: `agy usage --json`, one group of models per row.

fn antigravity(program: &Path) -> Result<Vec<Value>, String> {
    let mut command = command(program);
    command.args(["usage", "--json"]);
    command.env("AGY_CLI_DISABLE_AUTO_UPDATE", "true");
    command.stdin(Stdio::null());
    let output = crate::process::output(command, LIMIT).map_err(|error| match error {
        crate::process::OutputError::Timeout => "查询超时".to_owned(),
        _ => "无法启动 CLI".to_owned(),
    })?;
    let reply = serde_json::from_slice::<Value>(&output.stdout)
        .map_err(|_| "CLI 没有给出额度（需要 agy 1.5.22 或更新版本）".to_owned())?;
    antigravity_groups(&reply)
}

pub(super) fn antigravity_groups(reply: &Value) -> Result<Vec<Value>, String> {
    let Some(groups) = reply["command"]["data"]["groups"].as_array() else {
        return Err("CLI 没有给出额度".to_owned());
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
        .ok_or("没有登录 Grok")?;
    if rfc3339(&entry["expires_at"]).is_some_and(|end| end - now < GROK_SKEW_MS) {
        return Err("Grok 登录已过期，打开一次 grok 就会续期".to_owned());
    }
    Ok((
        entry["key"].as_str().unwrap_or_default().to_owned(),
        entry["user_id"].as_str().map(str::to_owned),
    ))
}

fn grok(home: &Path) -> Result<Vec<Value>, String> {
    let auth = std::fs::read(home.join("auth.json")).map_err(|_| "没有登录 Grok".to_owned())?;
    let auth = serde_json::from_slice(&auth).map_err(|_| "Grok 登录文件无法读取".to_owned())?;
    let (key, user) = grok_session(&auth, now_ms())?;
    let _ = rustls::crypto::ring::default_provider().install_default();
    let client = reqwest::blocking::Client::builder()
        .timeout(LIMIT)
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .map_err(|_| "无法创建网络连接".to_owned())?;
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
            "查询超时".to_owned()
        } else {
            "无法连接 Grok".to_owned()
        }
    })?;
    match response.status().as_u16() {
        200..=299 => {}
        401 | 403 => return Err("Grok 登录已失效，打开一次 grok 重新登录".to_owned()),
        status => return Err(format!("Grok 查询失败（HTTP {status}）")),
    }
    let reply = response
        .json::<Value>()
        .map_err(|_| "Grok 没有给出额度".to_owned())?;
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
    let window = found.ok_or("Grok 没有给出额度")?;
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
