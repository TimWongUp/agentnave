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
use yaml_rust2::{Yaml, YamlLoader};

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
    // Only the specialist library reads the list.
    if !crate::settings::extension_on(root, "specialists") {
        return Some(());
    }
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
        eprintln!("Failed to write local Skill and MCP inventory: {error}");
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

/// A server's arguments as a list of strings, or the unparsed YAML when it is not one.
fn args_of(entry: &Value) -> Value {
    match entry.get("args") {
        // Kept as typed: `[1]` is not `["1"]`.
        Some(Value::Array(items)) => Value::Array(items.clone()),
        Some(Value::Object(map)) => {
            let Some(raw) = map.get("$yaml").and_then(Value::as_str) else {
                return json!([]);
            };
            match yaml(raw) {
                Some(Yaml::Null) => json!([]),
                Some(Yaml::Array(items)) => items
                    .iter()
                    .map(yaml_text)
                    .collect::<Option<Vec<_>>>()
                    .map_or_else(|| unread(raw), |items| json!(items)),
                _ => unread(raw),
            }
        }
        _ => json!([]),
    }
}

fn text_of(value: &Value) -> String {
    value
        .as_str()
        .map_or_else(|| value.to_string(), str::to_owned)
}

/// A field's text, or the unparsed YAML when it is not one plain value.
fn field(entry: &Value, key: &str) -> Option<Value> {
    let text = match entry.get(key)? {
        Value::String(text) => text.trim().to_owned(),
        Value::Object(map) => {
            let raw = map.get("$yaml")?.as_str()?;
            match yaml(raw) {
                Some(Yaml::Null) => return None,
                Some(value) => match yaml_text(&value) {
                    Some(text) => text.trim().to_owned(),
                    None => return Some(unread(raw)),
                },
                None => return Some(unread(raw)),
            }
        }
        _ => return None,
    };
    (!text.is_empty()).then(|| json!(text))
}

/// YAML that could not be read stays apart by its whole text: it may keep one server apart
/// across CLIs, but never makes two servers one.
fn unread(raw: &str) -> Value {
    json!({ "$yaml": raw.trim() })
}

/// The value of the one field a YAML config kept unparsed (`url: >-` and the lines below).
fn yaml(raw: &str) -> Option<Yaml> {
    let docs = YamlLoader::load_from_str(raw).ok()?;
    let [Yaml::Hash(field)] = docs.as_slice() else {
        return None;
    };
    let mut values = field.values();
    let value = values.next()?;
    values.next().is_none().then(|| value.clone())
}

/// A string the CLI reads as that same string. Hermes reads YAML 1.1, the parser 1.2, so plain
/// text either could take for a number, a flag or nothing (`08`, `0o17`, `yes`, `~`) is not
/// read here, nor is any other scalar: those stay unread.
fn yaml_text(value: &Yaml) -> Option<String> {
    let Yaml::String(text) = value else {
        return None;
    };
    let unsigned = text.strip_prefix(['+', '-']).unwrap_or(text);
    let numeric = unsigned.starts_with(|c: char| c.is_ascii_digit())
        || unsigned.starts_with('.') && unsigned.len() > 1;
    let word = matches!(
        text.to_ascii_lowercase().as_str(),
        "y" | "n" | "yes" | "no" | "on" | "off" | "true" | "false" | "null" | "~" | "<<" | "="
    );
    (!numeric && !word).then(|| text.clone())
}

/// Only the transports agents can act on are named; anything else a config says is "remote".
fn remote_transport(entry: &Value) -> String {
    let named = field(entry, "type").or_else(|| field(entry, "transport"));
    let Some(named) = named else {
        return "http".to_owned();
    };
    match named.as_str().map(str::to_ascii_lowercase).as_deref() {
        Some(
            name @ ("http" | "sse" | "streamable-http" | "streamable_http" | "streamablehttp"),
        ) => name.to_owned(),
        _ => "remote".to_owned(),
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
            // Hashed as typed JSON, so no list of arguments can spell out another.
            // Env is left out: CLIs tell a server who they are by it (`CHATCUT_MCP_CLIENT=claude`),
            // which doesn't make it another server.
            let (transport, key) = if let Some(url) = url {
                (remote_transport(entry), json!(["url", url]))
            } else if let Some(command) = command.as_ref().and_then(Value::as_str) {
                let words: Vec<String> = args
                    .as_array()
                    .map(|items| items.iter().map(text_of).collect())
                    .unwrap_or_default();
                if command_self_invokes(command, &words) || app_owned(&place.provider, command) {
                    continue;
                }
                (
                    "stdio".to_owned(),
                    json!(["stdio", program_key(command), args]),
                )
            } else {
                // Neither a URL nor a command: told apart by the rest of the entry, still not by env.
                let mut rest = entry.clone();
                if let Some(map) = rest.as_object_mut() {
                    map.remove("env");
                }
                ("unknown".to_owned(), json!(["unknown", rest]))
            };
            let mut hasher = Sha256::new();
            hasher.update(key.to_string().as_bytes());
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
