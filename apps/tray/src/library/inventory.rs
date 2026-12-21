//! The machine's list of the skills and MCP servers the CLIs have, and where each specialist's
//! CLI keeps its own, for agents to read through `specialist_library list` (ADR-0163). Only a
//! list: which version a specialist should get, and whether it goes into the library or into a
//! CLI's own settings, is the agent's call after reading the files themselves. No command,
//! argument, URL, header or value of a server is written, only its environment variable names.

use super::{RESERVED_MCP_IDS, command_self_invokes, valid_env_key};
use crate::bots;
use crate::data::Reader;
use crate::hosts::DefaultHostServers;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

pub(crate) const FILE: &str = "library-inventory.json";
const REFRESH: Duration = Duration::from_secs(30 * 60);
/// A page opened again soon after does not scan again.
const MIN_GAP: Duration = Duration::from_secs(60);
/// Before the host rows are probed, the first list waits this long between tries.
const NOT_READY: Duration = Duration::from_secs(15);
const MAX_SKILLS_PER_FOLDER: usize = 512;
const MAX_DESCRIPTION_CHARS: usize = 100;
/// A folder past these is told apart by its location instead of its contents.
const MAX_FINGERPRINT_FILES: usize = 2000;
const MAX_FINGERPRINT_BYTES: u64 = 32 * 1024 * 1024;
const MAX_FINGERPRINT_DEPTH: usize = 8;

/// One CLI as one of its accounts runs it.
pub(crate) struct Place {
    pub provider: String,
    /// None for the CLI's default account.
    pub account: Option<String>,
    pub found: DefaultHostServers,
}

impl Place {
    fn label(&self) -> String {
        match &self.account {
            Some(account) => format!("{}@{account}", self.provider),
            None => self.provider.clone(),
        }
    }
}

/// One specialist seat: its CLI and account (None: the default one).
pub(crate) struct Seat {
    pub provider: String,
    pub account: Option<String>,
}

impl Seat {
    fn label(&self) -> String {
        match &self.account {
            Some(account) => format!("{}@{account}", self.provider),
            None => self.provider.clone(),
        }
    }
}

/// The label of the user-wide skills folder Codex and others read.
const SHARED: &str = "~/.agents";

pub(crate) struct Specialist {
    pub id: String,
    pub name: String,
    /// Its own seat first, then its fallbacks.
    pub seats: Vec<Seat>,
}

static NUDGE: (Mutex<bool>, Condvar) = (Mutex::new(false), Condvar::new());

/// Asks the background list to refresh soon (a settings page was opened or saved).
pub(crate) fn nudge() {
    let (wanted, signal) = &NUDGE;
    *wanted.lock().unwrap_or_else(|p| p.into_inner()) = true;
    signal.notify_one();
}

/// Keeps the list current: once the host rows are probed, then every half hour or when nudged.
pub(crate) fn start(reader: Arc<Reader>) {
    std::thread::spawn(move || {
        let mut last: Option<Instant> = None;
        loop {
            // A nudge inside the gap is kept and served once the gap is over.
            if let Some(at) = last {
                std::thread::sleep(MIN_GAP.saturating_sub(at.elapsed()));
            }
            while refresh(&reader).is_none() {
                std::thread::sleep(NOT_READY);
            }
            last = Some(Instant::now());
            let (wanted, signal) = &NUDGE;
            let mut guard = wanted.lock().unwrap_or_else(|p| p.into_inner());
            if !*guard {
                guard = signal
                    .wait_timeout(guard, REFRESH)
                    .unwrap_or_else(|p| p.into_inner())
                    .0;
            }
            *guard = false;
        }
    });
}

/// Writes the list; None while the host rows are not probed yet.
fn refresh(reader: &Reader) -> Option<()> {
    // Uninstall removes the data root; writing now would leave the file behind.
    if reader.uninstalling() {
        return Some(());
    }
    let root = reader.root();
    let home = dirs::home_dir().unwrap_or_default();
    let mut failures = Vec::new();
    let accounts = crate::accounts::read(root).unwrap_or_else(|error| {
        failures.push(format!("accounts: {error}"));
        Vec::new()
    });
    // Copied under the rows' lock, read without it: the CLIs' configs can be large.
    let roots = reader.with_hosts(crate::hosts::Hosts::roots)?;
    let places = {
        let hosts = &roots;
        let mut places: Vec<Place> = hosts
            .places(None)
            .into_iter()
            .map(|found| Place {
                provider: found.host_id.clone(),
                account: None,
                found,
            })
            .collect();
        for account in &accounts {
            for found in hosts.places(Some((&account.provider, &account.dir))) {
                places.push(Place {
                    provider: found.host_id.clone(),
                    account: Some(account.id.clone()),
                    found,
                });
            }
        }
        places
    };
    let specialists = match bots::store::read_bots(root) {
        Ok(file) => file
            .bots
            .iter()
            .filter_map(|bot| {
                let mut seats = vec![Seat {
                    provider: bot.provider?.as_str().to_owned(),
                    account: bot.account.clone(),
                }];
                seats.extend(bot.fallbacks.iter().filter_map(|fallback| {
                    Some(Seat {
                        provider: fallback["provider"].as_str()?.to_owned(),
                        account: fallback["account"].as_str().map(str::to_owned),
                    })
                }));
                Some(Specialist {
                    id: bot.id.clone(),
                    name: bot.name.clone().unwrap_or_else(|| bot.id.clone()),
                    seats,
                })
            })
            .collect(),
        Err(error) => {
            failures.push(format!("bots.json: {}", error.message));
            Vec::new()
        }
    };
    let mut document = build(&home, &places, &specialists);
    document["failures"] = json!(failures);
    // Compact: agents read it, and indenting it doubles its size.
    let bytes = serde_json::to_vec(&document).unwrap_or_default();
    // An uninstall may have started while the CLIs were read.
    if reader.uninstalling() {
        return Some(());
    }
    if let Err(error) = crate::data_files::write_atomic_bytes(root, FILE, &bytes) {
        eprintln!("无法写入本机技能与 MCP 清单：{error}");
    }
    Some(())
}

/// The list itself, without its failures.
pub(crate) fn build(home: &Path, places: &[Place], specialists: &[Specialist]) -> Value {
    // Each CLI account's folders once; everything below names them by label.
    let mut where_ = serde_json::Map::new();
    where_.insert(
        SHARED.into(),
        json!({"skills_dir": home.join(".agents").join("skills").display().to_string()}),
    );
    for place in places {
        where_.insert(
            place.label(),
            json!({
                "skills_dir": place.found.skills.display().to_string(),
                "mcp_config": place.found.config.display().to_string(),
            }),
        );
    }
    let specialists: Vec<Value> = specialists
        .iter()
        .map(|s| {
            let seats: Vec<String> = s.seats.iter().map(Seat::label).collect();
            json!({"id": s.id, "name": s.name, "seats": seats})
        })
        .collect();
    json!({
        "version": 1,
        "generated_at": chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true),
        "places": where_,
        "specialists": specialists,
        "skills": skills(home, places),
        "mcps": mcps(places),
    })
}

fn short_hash(hasher: Sha256) -> String {
    hasher.finalize()[..6]
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

/// The skill folder's contents (links followed, hidden entries left out), or its location when
/// it is too big to read.
fn fingerprint(real: &Path) -> String {
    fn walk(
        dir: &Path,
        rel: &str,
        depth: usize,
        files: &mut Vec<(String, PathBuf)>,
        bytes: &mut u64,
    ) -> bool {
        if depth > MAX_FINGERPRINT_DEPTH {
            return false;
        }
        let Ok(entries) = fs::read_dir(dir) else {
            return false;
        };
        let mut entries: Vec<_> = entries.flatten().collect();
        entries.sort_by_key(|e| e.file_name());
        for entry in entries {
            let name = entry.file_name().to_string_lossy().into_owned();
            if name.starts_with('.') {
                continue;
            }
            let path = entry.path();
            let child = if rel.is_empty() {
                name
            } else {
                format!("{rel}/{name}")
            };
            let Ok(meta) = fs::metadata(&path) else {
                continue;
            };
            if meta.is_dir() {
                if !walk(&path, &child, depth + 1, files, bytes) {
                    return false;
                }
            } else if meta.is_file() {
                *bytes += meta.len();
                files.push((child, path));
                if files.len() > MAX_FINGERPRINT_FILES || *bytes > MAX_FINGERPRINT_BYTES {
                    return false;
                }
            }
        }
        true
    }
    let mut files = Vec::new();
    let mut bytes = 0;
    let mut hasher = Sha256::new();
    if walk(real, "", 0, &mut files, &mut bytes) {
        for (rel, path) in files {
            let Ok(content) = fs::read(&path) else {
                continue;
            };
            hasher.update(rel.as_bytes());
            hasher.update([0]);
            hasher.update((content.len() as u64).to_le_bytes());
            hasher.update(&content);
        }
        short_hash(hasher)
    } else {
        hasher.update(b"location\0");
        hasher.update(real.display().to_string().as_bytes());
        format!("at-{}", short_hash(hasher))
    }
}

fn skills(home: &Path, places: &[Place]) -> Vec<Value> {
    // The shared folder Codex and others read, then each CLI's own; one folder linked into
    // several is read once and named for each.
    let mut folders: Vec<(PathBuf, Vec<String>)> = Vec::new();
    let shared = std::iter::once((home.join(".agents").join("skills"), SHARED.to_owned()));
    for (dir, label) in shared.chain(places.iter().map(|p| (p.found.skills.clone(), p.label()))) {
        let Ok(real) = fs::canonicalize(&dir) else {
            continue;
        };
        if !real.is_dir() {
            continue;
        }
        match folders.iter_mut().find(|(d, _)| *d == real) {
            Some((_, labels)) => labels.push(label),
            None => folders.push((real, vec![label])),
        }
    }
    struct Version {
        fingerprint: String,
        folder: String,
        labels: Vec<String>,
    }
    // Name, its description (the first one met), its versions.
    let mut names: BTreeMap<String, (String, String, Vec<Version>)> = BTreeMap::new();
    let mut prints: BTreeMap<PathBuf, String> = BTreeMap::new();
    for (dir, labels) in &folders {
        let Ok(entries) = fs::read_dir(dir) else {
            continue;
        };
        let mut entries: Vec<_> = entries.flatten().collect();
        entries.sort_by_key(|e| e.file_name());
        for entry in entries.into_iter().take(MAX_SKILLS_PER_FOLDER) {
            let entry_name = entry.file_name().to_string_lossy().into_owned();
            if entry_name.starts_with('.') {
                continue;
            }
            let Ok(real) = fs::canonicalize(entry.path()) else {
                continue;
            };
            // AgentNave's own Skills, which the App installs into every CLI itself.
            if !real.is_dir()
                || real.join(".agentnave-app").exists()
                || !real.join(bots::skills::SKILL_FILENAME).is_file()
            {
                continue;
            }
            let text = super::scan::read_bounded_utf8(&real.join(bots::skills::SKILL_FILENAME))
                .unwrap_or_default();
            let (name, description) = super::scan::parse_skill_frontmatter(&text);
            let name = name.unwrap_or_else(|| entry_name.clone());
            let print = prints
                .entry(real.clone())
                .or_insert_with(|| fingerprint(&real))
                .clone();
            let (_, first, versions) = names
                .entry(name.to_lowercase())
                .or_insert_with(|| (name.clone(), String::new(), Vec::new()));
            if first.is_empty() {
                *first = description
                    .unwrap_or_default()
                    .chars()
                    .take(MAX_DESCRIPTION_CHARS)
                    .collect();
            }
            // One version is one content in one folder name: its path in a place is that
            // place's skills folder joined with the name.
            let index = match versions
                .iter()
                .position(|v| v.fingerprint == print && v.folder == entry_name)
            {
                Some(index) => index,
                None => {
                    versions.push(Version {
                        fingerprint: print,
                        folder: entry_name.clone(),
                        labels: Vec::new(),
                    });
                    versions.len() - 1
                }
            };
            versions[index].labels.extend(labels.iter().cloned());
        }
    }
    names
        .into_values()
        .map(|(name, description, mut versions)| {
            versions.sort_by_key(|v| std::cmp::Reverse(v.labels.len()));
            json!({
                "name": name,
                "description": description,
                "versions": versions
                    .into_iter()
                    .map(|v| json!({"fingerprint": v.fingerprint, "folder": v.folder, "in": v.labels}))
                    .collect::<Vec<_>>(),
            })
        })
        .collect()
}

/// The program a command starts, by its file name: `codegraph` on PATH and
/// `/Users/x/.local/bin/codegraph` are one program, which CLIs spell either way.
fn program_key(command: &str) -> String {
    let base = command.rsplit(['/', '\\']).next().unwrap_or(command);
    let lower = base.to_ascii_lowercase();
    [".exe", ".cmd", ".bat"]
        .iter()
        .find_map(|ext| lower.strip_suffix(ext).map(str::to_owned))
        .unwrap_or(lower)
}

/// Servers a CLI's own app puts in its config itself each start (Codex's `node_repl` and
/// Computer Use): not the user's.
fn app_owned(host_id: &str, command: &str) -> bool {
    let lower = command.replace('\\', "/").to_ascii_lowercase();
    host_id.starts_with("codex")
        && (lower.contains("/cua_node/")
            || lower.contains("/openai/codex/runtimes/")
            || lower.contains("codex computer use.app"))
}

/// A server's arguments: a list, or Hermes's YAML block that comes with its own `args:` line.
fn args_of(entry: &Value) -> Vec<String> {
    match entry.get("args") {
        Some(Value::Array(items)) => items
            .iter()
            .map(|item| item.as_str().unwrap_or_default().to_owned())
            .collect(),
        Some(Value::Object(map)) => {
            let raw = map.get("$yaml").and_then(Value::as_str).unwrap_or_default();
            yaml_list(raw).unwrap_or_else(|| vec![opaque(raw)])
        }
        _ => Vec::new(),
    }
}

// YAML a config kept unparsed (`{"$yaml": "url: https://…"}`) is read only where its meaning is
// certain: plain or simply quoted scalars, one-line flow lists and `- item` lists. Anything else
// is fingerprinted as its whole text, which may keep one server apart across CLIs but never
// makes two servers one.

/// A field's text: a string as is, unparsed YAML as read above.
fn field(entry: &Value, key: &str) -> Option<String> {
    let text = match entry.get(key)? {
        Value::String(text) => text.trim().to_owned(),
        Value::Object(map) => {
            let raw = map.get("$yaml")?.as_str()?;
            yaml_scalar(raw).unwrap_or_else(|| opaque(raw))
        }
        _ => return None,
    };
    (!text.is_empty()).then_some(text)
}

fn opaque(raw: &str) -> String {
    format!("\0yaml\0{}", raw.trim())
}

/// The value after `key:` and the lines below it.
fn yaml_value(raw: &str) -> Option<(&str, Vec<&str>)> {
    let mut lines = raw.lines().skip_while(|line| line.trim().is_empty());
    let (_, value) = lines.next()?.split_once(':')?;
    let rest = lines
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .collect();
    Some((value, rest))
}

fn yaml_scalar(raw: &str) -> Option<String> {
    let (value, rest) = yaml_value(raw)?;
    let value = value.trim();
    // `url: >-` / `url: |` with the text on the lines below: no comments inside.
    if let Some(indicator) = value.chars().next().filter(|c| matches!(c, '|' | '>')) {
        if !matches!(&value[1..], "" | "-" | "+") || rest.is_empty() {
            return None;
        }
        return Some(rest.join(if indicator == '|' { "\n" } else { " " }));
    }
    let rest: Vec<&str> = rest
        .into_iter()
        .filter(|line| !line.starts_with('#'))
        .collect();
    let value = without_comment(value);
    if !value.is_empty() {
        return rest.is_empty().then(|| plain(value)).flatten();
    }
    // `url:` with the value alone on the next line.
    match rest.as_slice() {
        [line] => plain(without_comment(line)),
        _ => None,
    }
}

fn yaml_list(raw: &str) -> Option<Vec<String>> {
    let (value, rest) = yaml_value(raw)?;
    let rest: Vec<&str> = rest
        .into_iter()
        .filter(|line| !line.starts_with('#'))
        .collect();
    let value = without_comment(value);
    if let Some(list) = value.strip_prefix('[') {
        // One line, nothing quoted: a comma can only separate items.
        let list = list.strip_suffix(']')?;
        if !rest.is_empty() || list.contains(['"', '\'', '[', '{']) {
            return None;
        }
        return list
            .split(',')
            .map(str::trim)
            .filter(|item| !item.is_empty())
            .map(plain)
            .collect();
    }
    if !value.is_empty() {
        return None;
    }
    rest.iter()
        .map(|line| {
            let item = line.strip_prefix('-')?;
            item.starts_with(' ')
                .then(|| plain(without_comment(item)))
                .flatten()
        })
        .collect()
}

/// A scalar whose meaning is certain: plain, or quoted without escapes.
fn plain(text: &str) -> Option<String> {
    let text = text.trim();
    for quote in ['"', '\''] {
        if let Some(inner) = text.strip_prefix(quote) {
            let inner = inner.strip_suffix(quote)?;
            return (!inner.contains([quote, '\\'])).then(|| inner.to_owned());
        }
    }
    let special = text.starts_with(['[', '{', '&', '*', '!', '|', '>', '%', '@', '`']);
    (!text.is_empty() && !special).then(|| text.to_owned())
}

/// Text before a ` #` comment that is not inside quotes.
fn without_comment(text: &str) -> &str {
    let mut quote = None;
    let mut previous = ' ';
    for (at, char) in text.char_indices() {
        match quote {
            Some(open) if char == open => quote = None,
            Some(_) => {}
            None if char == '"' || char == '\'' => quote = Some(char),
            None if char == '#' && previous.is_whitespace() => return text[..at].trim(),
            None => {}
        }
        previous = char;
    }
    text.trim()
}

/// Only the transports agents can act on are named; anything else a config says is "remote".
fn remote_transport(entry: &Value) -> String {
    let named = field(entry, "type").or_else(|| field(entry, "transport"));
    match named.map(|name| name.to_ascii_lowercase()).as_deref() {
        None => "http".to_owned(),
        Some(
            name @ ("http" | "sse" | "streamable-http" | "streamable_http" | "streamablehttp"),
        ) => name.to_owned(),
        Some(_) => "remote".to_owned(),
    }
}

fn mcps(places: &[Place]) -> Vec<Value> {
    struct Version {
        fingerprint: String,
        transport: String,
        env_keys: BTreeSet<String>,
        labels: Vec<String>,
    }
    let mut names: BTreeMap<String, (String, Vec<Version>)> = BTreeMap::new();
    for place in places {
        for (raw_name, entry) in &place.found.servers {
            let name = raw_name.trim();
            if name.is_empty() || RESERVED_MCP_IDS.contains(&name.to_ascii_lowercase().as_str()) {
                continue;
            }
            let url = ["url", "serverUrl", "httpUrl"]
                .iter()
                .find_map(|key| field(entry, key));
            let command = field(entry, "command");
            let args = args_of(entry);
            let mut hasher = Sha256::new();
            // Env is left out: CLIs tell a server who they are by it (`CHATCUT_MCP_CLIENT=claude`),
            // which doesn't make it another server.
            let transport = if let Some(url) = url {
                hasher.update(b"url\0");
                hasher.update(url.as_bytes());
                remote_transport(entry)
            } else if let Some(command) = command {
                if command_self_invokes(&command, &args) || app_owned(&place.provider, &command) {
                    continue;
                }
                hasher.update(b"stdio\0");
                hasher.update(program_key(&command).as_bytes());
                for arg in &args {
                    hasher.update([0]);
                    hasher.update(arg.as_bytes());
                }
                "stdio".to_owned()
            } else {
                // Neither a URL nor a command: told apart by the rest of the entry, still not by env.
                hasher.update(b"unknown\0");
                let mut rest = entry.clone();
                if let Some(map) = rest.as_object_mut() {
                    map.remove("env");
                }
                hasher.update(rest.to_string().as_bytes());
                "unknown".to_owned()
            };
            let print = short_hash(hasher);
            let env_keys = entry
                .get("env")
                .and_then(Value::as_object)
                .into_iter()
                .flat_map(|env| env.keys())
                .filter(|key| valid_env_key(key))
                .cloned();
            let (_, versions) = names
                .entry(name.to_lowercase())
                .or_insert_with(|| (name.to_owned(), Vec::new()));
            let index = match versions.iter().position(|v| v.fingerprint == print) {
                Some(index) => index,
                None => {
                    versions.push(Version {
                        fingerprint: print,
                        transport,
                        env_keys: BTreeSet::new(),
                        labels: Vec::new(),
                    });
                    versions.len() - 1
                }
            };
            versions[index].env_keys.extend(env_keys);
            versions[index].labels.push(place.label());
        }
    }
    names
        .into_values()
        .map(|(name, mut versions)| {
            versions.sort_by_key(|v| std::cmp::Reverse(v.labels.len()));
            json!({
                "name": name,
                "versions": versions
                    .into_iter()
                    .map(|v| json!({
                        "fingerprint": v.fingerprint,
                        "transport": v.transport,
                        "env_keys": v.env_keys,
                        "in": v.labels,
                    }))
                    .collect::<Vec<_>>(),
            })
        })
        .collect()
}
