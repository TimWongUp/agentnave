//! The accounts of the CLIs: `accounts.json` in the data root, which the App writes and the service
//! only reads. An account is one folder a CLI keeps its sign-in, settings and chats in
//! (`CLAUDE_CONFIG_DIR` for Claude). A named account (ADR-0108) is Claude's and carries AgentNave's
//! connection like any boss; a bot account (ADR-0144, `"kind": "bot"`) is a bare managed folder
//! kept for bots, which the App never syncs anything into. The default account is no row here.
//! The shared samples in `tests/fixtures/app-files/accounts` pin what a valid file is.

mod auth;
mod link;
mod remove;
mod request;
#[cfg(test)]
mod tests;

use crate::data_files::write_atomic;
use serde_json::{Map, Value, json};
use std::collections::HashSet;
use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard};

pub(crate) use auth::{CONFIG_VARIABLE, config_variable, login_args};
pub(crate) use request::{Context, request};

pub(crate) const FILE: &str = "accounts.json";
/// The one CLI that has named accounts.
pub(crate) const PROVIDER: &str = "claude";
/// The CLIs a bot account can be made for (ADR-0144 §8).
const BOT_PROVIDERS: [&str; 3] = ["claude", "codex", "antigravity"];
const FIELDS: [&str; 5] = ["id", "provider", "label", "dir", "managed"];
/// Left out on a named account.
const OPTIONAL: [&str; 1] = ["kind"];
const LABEL_MAX: usize = 40;
const ID_MAX: usize = 32;
/// Where the App makes the folders of the accounts it manages, outside the data root so that
/// moving or clearing the data root never takes a sign-in with it.
const MANAGED: &str = ".agentnave-accounts";
/// The highest number an automatic id ever took, so a deleted account's id is not given again.
const LAST_ID: &str = ".last-id";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Kind {
    Named,
    Bot,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct Account {
    pub id: String,
    pub provider: String,
    pub kind: Kind,
    pub label: String,
    pub dir: PathBuf,
    pub managed: bool,
}

impl Account {
    pub(crate) fn value(&self) -> Value {
        let mut value = json!({"id": self.id, "provider": self.provider, "label": self.label,
            "dir": self.dir.display().to_string(), "managed": self.managed});
        if self.kind == Kind::Bot {
            value["kind"] = json!("bot");
        }
        value
    }
}

/// The CLIs a bot account can be made for here. Antigravity is pointed at its folder through
/// `HOME`, which its CLI is not known to read on Windows, so Windows offers it no bot account.
pub(crate) fn bot_providers() -> Vec<&'static str> {
    BOT_PROVIDERS
        .into_iter()
        .filter(|provider| !(cfg!(windows) && *provider == "antigravity"))
        .collect()
}

/// Edits to the file wait for each other; the service never writes it.
static WRITING: Mutex<()> = Mutex::new(());

fn writing() -> MutexGuard<'static, ()> {
    WRITING.lock().unwrap_or_else(|poison| poison.into_inner())
}

/// The folder of the accounts the App manages for `provider`'s CLI.
pub(crate) fn managed_root(home: &Path, provider: &str) -> PathBuf {
    home.join(MANAGED).join(provider)
}

pub(crate) fn valid_id(id: &str) -> bool {
    let mut chars = id.chars();
    // The page's name for the default account.
    id != "default"
        && id.len() <= ID_MAX
        && chars
            .next()
            .is_some_and(|c| c.is_ascii_digit() || c.is_ascii_lowercase())
        && chars.all(|c| c.is_ascii_digit() || c.is_ascii_lowercase() || c == '-')
}

/// The name as saved: 1 to 40 characters once trimmed, none of them a control character.
pub(crate) fn clean_label(text: &str) -> Result<String, String> {
    let label = text.trim();
    let count = label.chars().count();
    if count == 0 || count > LABEL_MAX || label.chars().any(char::is_control) {
        return Err(format!("账号名称需为 1–{LABEL_MAX} 个字符"));
    }
    Ok(label.to_owned())
}

/// Absolute on any platform: the shared samples hold POSIX paths that must pass everywhere.
fn absolute(dir: &str) -> bool {
    let bytes = dir.as_bytes();
    dir.starts_with('/')
        || dir.starts_with("\\\\")
        || (bytes.len() >= 3
            && bytes[0].is_ascii_alphabetic()
            && bytes[1] == b':'
            && matches!(bytes[2], b'/' | b'\\'))
}

/// The folder as compared for duplicates: separators and `.`/`..` settled, no case on Windows.
fn normalized(dir: &str) -> String {
    let separators: &[char] = if cfg!(windows) { &['/', '\\'] } else { &['/'] };
    let mut parts: Vec<&str> = Vec::new();
    for part in dir.split(separators) {
        match part {
            "" | "." => {}
            ".." => {
                parts.pop();
            }
            part => parts.push(part),
        }
    }
    let joined = parts.join("/");
    if cfg!(windows) {
        joined.to_lowercase()
    } else {
        joined
    }
}

fn object<'a>(value: &'a Value, what: &str) -> Result<&'a Map<String, Value>, String> {
    value
        .as_object()
        .ok_or_else(|| format!("{what} 必须为对象"))
}

fn validate_row(row: &Value, what: &str) -> Result<(), String> {
    let fields = object(row, what)?;
    if let Some(key) = fields
        .keys()
        .find(|key| !FIELDS.contains(&key.as_str()) && !OPTIONAL.contains(&key.as_str()))
    {
        return Err(format!("{what} 含未知字段 {key}"));
    }
    if let Some(key) = FIELDS.iter().find(|key| !fields.contains_key(**key)) {
        return Err(format!("{what} 缺少 {key}"));
    }
    if !fields["id"].as_str().is_some_and(valid_id) {
        return Err(format!("{what} 的 id 无效"));
    }
    let bot = match fields.get("kind") {
        None => false,
        Some(kind) if kind == "bot" => true,
        Some(_) => return Err(format!("{what} 的 kind 无效")),
    };
    let provider = fields["provider"].as_str().unwrap_or_default();
    let supported = if bot {
        BOT_PROVIDERS.contains(&provider)
    } else {
        provider == PROVIDER
    };
    if !supported {
        return Err(format!("{what} 的 CLI 不受支持"));
    }
    if !fields["label"]
        .as_str()
        .is_some_and(|label| clean_label(label).is_ok())
    {
        return Err(format!("{what} 的名称无效"));
    }
    if !fields["dir"].as_str().is_some_and(absolute) {
        return Err(format!("{what} 的目录必须是绝对路径"));
    }
    if !fields["managed"].is_boolean() {
        return Err(format!("{what} 的 managed 必须为布尔值"));
    }
    if bot && fields["managed"] != true {
        return Err(format!("{what} 是 bot 账号，必须由 App 托管"));
    }
    Ok(())
}

/// accounts.json: `{"version": 1, "accounts": [{id, provider, label, dir, managed, kind?}]}`. No file
/// means no named account. Structure only: the default account's folder is known at run time.
pub fn validate(document: &Value) -> Result<(), String> {
    let top = object(document, FILE)?;
    if let Some(key) = top
        .keys()
        .find(|key| !["version", "accounts"].contains(&key.as_str()))
    {
        return Err(format!("{FILE} 含未知字段 {key}"));
    }
    if document["version"].as_u64() != Some(1) {
        return Err(format!("{FILE} 的 version 必须为 1"));
    }
    let rows = document["accounts"]
        .as_array()
        .ok_or("accounts 必须为数组")?;
    let (mut ids, mut dirs) = (HashSet::new(), HashSet::new());
    for (index, row) in rows.iter().enumerate() {
        let what = format!("accounts[{index}]");
        validate_row(row, &what)?;
        if !ids.insert(row["id"].as_str().unwrap_or_default()) {
            return Err(format!("{what} 的 id 重复"));
        }
        if !dirs.insert(normalized(row["dir"].as_str().unwrap_or_default())) {
            return Err(format!("{what} 的目录重复"));
        }
    }
    Ok(())
}

fn document(accounts: &[Account]) -> Value {
    json!({"version": 1, "accounts": accounts.iter().map(Account::value).collect::<Vec<_>>()})
}

/// The registered accounts; none while the file is absent.
pub(crate) fn read(root: &Path) -> Result<Vec<Account>, String> {
    let content = match fs::read(root.join(FILE)) {
        Ok(content) => content,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(Vec::new()),
        Err(error) => return Err(format!("无法读取 {FILE}：{error}")),
    };
    let document: Value =
        serde_json::from_slice(&content).map_err(|error| format!("{FILE} 损坏：{error}"))?;
    validate(&document).map_err(|error| format!("{FILE} 格式错误：{error}"))?;
    Ok(document["accounts"]
        .as_array()
        .into_iter()
        .flatten()
        .map(|row| Account {
            id: row["id"].as_str().unwrap_or_default().to_owned(),
            provider: row["provider"].as_str().unwrap_or_default().to_owned(),
            kind: if row["kind"] == "bot" {
                Kind::Bot
            } else {
                Kind::Named
            },
            label: row["label"].as_str().unwrap_or_default().trim().to_owned(),
            dir: PathBuf::from(row["dir"].as_str().unwrap_or_default()),
            managed: row["managed"] == true,
        })
        .collect())
}

/// The named accounts only: what boss rows, seats and terminals may run as. Bot accounts are kept
/// for bots and never synced, picked or offered.
pub(crate) fn named(root: &Path) -> Result<Vec<Account>, String> {
    let mut accounts = read(root)?;
    accounts.retain(|account| account.kind == Kind::Named);
    Ok(accounts)
}

fn save(root: &Path, accounts: &[Account]) -> Result<(), String> {
    let document = document(accounts);
    validate(&document)?;
    write_atomic(root, FILE, &document)
}

/// The accounts for the pages, or why the file cannot be used: the named ones under `accounts`,
/// which every account picker offers, and the bot accounts apart under `bots`.
pub(crate) fn state(root: &Path) -> Value {
    match read(root) {
        Ok(accounts) => {
            let (bots, named): (Vec<_>, Vec<_>) = accounts
                .iter()
                .partition(|account| account.kind == Kind::Bot);
            json!({
                "accounts": named.into_iter().map(Account::value).collect::<Vec<_>>(),
                "bots": bots.into_iter().map(Account::value).collect::<Vec<_>>(),
                "bot_providers": bot_providers(),
                "error": null,
            })
        }
        Err(error) => {
            json!({"accounts": [], "bots": [], "bot_providers": bot_providers(), "error": error})
        }
    }
}

/// A path as the file system names it, so two names for one folder compare equal. Windows paths
/// stay as written: their canonical form carries a `\\?\` prefix the CLIs do not take.
fn real(path: &Path) -> PathBuf {
    if cfg!(windows) {
        return path.to_owned();
    }
    fs::canonicalize(path).unwrap_or_else(|_| path.to_owned())
}

fn id_number(id: &str) -> Option<u64> {
    id.strip_prefix('a')?.parse().ok()
}

/// The next `a<N>`: above every number a registered account, a folder left in any CLI's managed
/// root or an earlier creation used, since ids are unique across the whole file.
fn next_id(accounts: &[Account], home: &Path) -> String {
    let roots: Vec<PathBuf> = BOT_PROVIDERS
        .iter()
        .map(|provider| managed_root(home, provider))
        .collect();
    let named = roots
        .iter()
        .flat_map(|root| fs::read_dir(root).into_iter().flatten().flatten())
        .filter_map(|entry| id_number(&entry.file_name().to_string_lossy()));
    let remembered = roots.iter().filter_map(|root| {
        fs::read_to_string(root.join(LAST_ID))
            .ok()
            .and_then(|text| text.trim().parse().ok())
    });
    let highest = accounts
        .iter()
        .filter_map(|account| id_number(&account.id))
        .chain(named)
        .chain(remembered)
        .max()
        .unwrap_or(0);
    format!("a{}", highest + 1)
}

#[cfg(unix)]
fn private(dir: &Path) {
    use std::os::unix::fs::PermissionsExt;
    let _ = fs::set_permissions(dir, fs::Permissions::from_mode(0o700));
}
#[cfg(not(unix))]
fn private(_dir: &Path) {}

fn remember_id(managed: &Path, id: &str) {
    let _ = fs::write(managed.join(LAST_ID), id.trim_start_matches('a'));
}

/// Registers a new managed named account: its id, its folder in the managed root and its name.
pub(crate) fn create(root: &Path, home: &Path, label: &str) -> Result<Account, String> {
    create_managed(root, home, PROVIDER, Kind::Named, label)
}

/// Registers a new bot account for `provider`'s CLI: only its row and an empty folder.
pub(crate) fn create_bot(
    root: &Path,
    home: &Path,
    provider: &str,
    label: &str,
) -> Result<Account, String> {
    if !bot_providers().contains(&provider) {
        return Err("这个 CLI 不能建 bot 账号".into());
    }
    create_managed(root, home, provider, Kind::Bot, label)
}

fn create_managed(
    root: &Path,
    home: &Path,
    provider: &str,
    kind: Kind,
    label: &str,
) -> Result<Account, String> {
    let label = clean_label(label)?;
    let _writing = writing();
    let mut accounts = read(root)?;
    let managed = managed_root(home, provider);
    fs::create_dir_all(&managed).map_err(|error| format!("无法创建账号目录：{error}"))?;
    let id = next_id(&accounts, home);
    let dir = managed.join(&id);
    fs::create_dir(&dir).map_err(|error| format!("无法创建账号目录：{error}"))?;
    private(&dir);
    let account = Account {
        id: id.clone(),
        provider: provider.to_owned(),
        kind,
        label,
        dir: real(&dir),
        managed: true,
    };
    accounts.push(account.clone());
    if let Err(error) = save(root, &accounts) {
        let _ = fs::remove_dir(&dir);
        return Err(error);
    }
    remember_id(&managed, &id);
    Ok(account)
}

pub(crate) fn rename(root: &Path, id: &str, label: &str) -> Result<Account, String> {
    let label = clean_label(label)?;
    let _writing = writing();
    let mut accounts = read(root)?;
    let account = accounts
        .iter_mut()
        .find(|account| account.id == id)
        .ok_or("找不到这个账号")?;
    account.label = label;
    let renamed = account.clone();
    save(root, &accounts)?;
    Ok(renamed)
}

/// Takes the account out of the file; its folder stays as it is.
pub(crate) fn unbind(root: &Path, id: &str) -> Result<Account, String> {
    let _writing = writing();
    let mut accounts = read(root)?;
    let at = accounts
        .iter()
        .position(|account| account.id == id)
        .ok_or("找不到这个账号")?;
    let account = accounts.remove(at);
    save(root, &accounts)?;
    Ok(account)
}
