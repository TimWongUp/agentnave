//! The accounts of the CLIs: `accounts.json` in the data root, which the App writes and the service
//! only reads. An account is one folder a CLI keeps its sign-in, settings and chats in
//! (`CLAUDE_CONFIG_DIR` for Claude). A named account (ADR-0108) is Claude's and carries AgentNave's
//! connection like any boss; a clean account (ADR-0144, `"kind": "clean"`) is a bare managed
//! folder with no AgentNave connection, which the App never syncs anything into, and that spends
//! the quota of the account named by `shares` (the CLI's default account when left out). The
//! default account is no row here; `default_labels` holds the name a CLI's default account is
//! shown by, when the user gave one.
//! The shared samples in `tests/fixtures/app-files/accounts` pin what a valid file is.

pub(crate) mod auth;
mod link;
mod remove;
mod request;
#[cfg(test)]
mod tests;

use crate::data_files::write_atomic;
use crate::preferences::general::text;
use serde_json::{Map, Value, json};
use std::collections::HashSet;
use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard};

pub(crate) use auth::{AGY_FILE_TOKEN_STORAGE, config_variable, login_args};
pub(crate) use request::{Context, request};

pub(crate) const FILE: &str = "accounts.json";
/// The one CLI that has named accounts.
pub(crate) const PROVIDER: &str = "claude";
/// The CLIs a clean account can be made for (ADR-0144 §5).
const CLEAN_PROVIDERS: [&str; 3] = ["claude", "codex", "antigravity"];
const FIELDS: [&str; 5] = ["id", "provider", "label", "dir", "managed"];
/// `kind` is left out on a named account, `shares` on anything but a clean account that spends
/// the default account's quota.
const OPTIONAL: [&str; 2] = ["kind", "shares"];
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
    Clean,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct Account {
    pub id: String,
    pub provider: String,
    pub kind: Kind,
    pub label: String,
    pub dir: PathBuf,
    pub managed: bool,
    /// The registered account a clean account spends the quota of; None is the CLI's default one.
    pub shares: Option<String>,
}

impl Account {
    pub(crate) fn value(&self) -> Value {
        let mut value = json!({"id": self.id, "provider": self.provider, "label": self.label,
            "dir": self.dir.display().to_string(), "managed": self.managed});
        if self.kind == Kind::Clean {
            value["kind"] = json!("clean");
        }
        if let Some(shares) = &self.shares {
            value["shares"] = json!(shares);
        }
        value
    }
}

/// The CLIs a clean account can be made for here. Antigravity is pointed at its folder through
/// `HOME`, which its CLI is not known to read on Windows, so Windows offers it no clean account.
pub(crate) fn clean_providers() -> Vec<&'static str> {
    CLEAN_PROVIDERS
        .into_iter()
        .filter(|provider| !(cfg!(windows) && *provider == "antigravity"))
        .collect()
}

/// Edits to the file wait for each other; the service never writes it.
static WRITING: Mutex<()> = Mutex::new(());

fn writing() -> MutexGuard<'static, ()> {
    WRITING.lock().unwrap_or_else(|poison| poison.into_inner())
}

/// Whether a seat or meeting seat may name an account of `provider`'s CLI.
pub(crate) fn takes_account(provider: &str) -> bool {
    CLEAN_PROVIDERS.contains(&provider)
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
pub(crate) fn clean_label(input: &str) -> Result<String, String> {
    let label = input.trim();
    let count = label.chars().count();
    if count == 0 || count > LABEL_MAX || label.chars().any(char::is_control) {
        return Err(text(
            &format!("账号名称需为 1–{LABEL_MAX} 个字符"),
            &format!("Account name must be 1–{LABEL_MAX} characters"),
        )
        .to_owned());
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
    value.as_object().ok_or_else(|| {
        text(
            &format!("{what} 必须为对象"),
            &format!("{what} must be an object"),
        )
        .to_owned()
    })
}

fn validate_row(row: &Value, what: &str) -> Result<(), String> {
    let fields = object(row, what)?;
    if let Some(key) = fields
        .keys()
        .find(|key| !FIELDS.contains(&key.as_str()) && !OPTIONAL.contains(&key.as_str()))
    {
        return Err(text(
            &format!("{what} 含未知字段 {key}"),
            &format!("{what} contains unknown field {key}"),
        )
        .to_owned());
    }
    if let Some(key) = FIELDS.iter().find(|key| !fields.contains_key(**key)) {
        return Err(text(
            &format!("{what} 缺少 {key}"),
            &format!("{what} is missing {key}"),
        )
        .to_owned());
    }
    if !fields["id"].as_str().is_some_and(valid_id) {
        return Err(text(
            &format!("{what} 的 id 无效"),
            &format!("{what}.id is invalid"),
        )
        .to_owned());
    }
    let clean = match fields.get("kind") {
        None => false,
        Some(kind) if kind == "clean" => true,
        Some(_) => {
            return Err(text(
                &format!("{what} 的 kind 无效"),
                &format!("{what}.kind is invalid"),
            )
            .to_owned());
        }
    };
    let provider = fields["provider"].as_str().unwrap_or_default();
    let supported = if clean {
        CLEAN_PROVIDERS.contains(&provider)
    } else {
        provider == PROVIDER
    };
    if !supported {
        return Err(text(
            &format!("{what} 的 CLI 不受支持"),
            &format!("{what} uses an unsupported CLI"),
        )
        .to_owned());
    }
    if !fields["label"]
        .as_str()
        .is_some_and(|label| clean_label(label).is_ok())
    {
        return Err(text(
            &format!("{what} 的名称无效"),
            &format!("{what} has an invalid name"),
        )
        .to_owned());
    }
    if !fields["dir"].as_str().is_some_and(absolute) {
        return Err(text(
            &format!("{what} 的目录必须是绝对路径"),
            &format!("{what} directory must be an absolute path"),
        )
        .to_owned());
    }
    if !fields["managed"].is_boolean() {
        return Err(text(
            &format!("{what} 的 managed 必须为布尔值"),
            &format!("{what}.managed must be a boolean"),
        )
        .to_owned());
    }
    if clean && fields["managed"] != true {
        return Err(text(
            &format!("{what} 是干净账号，必须由 App 托管"),
            &format!("{what} is an isolated environment and must be managed by the app"),
        )
        .to_owned());
    }
    if let Some(shares) = fields.get("shares") {
        if !clean {
            return Err(text(
                &format!("{what} 不是干净账号，不能有 shares"),
                &format!("{what} is not an isolated environment and cannot set shares"),
            )
            .to_owned());
        }
        if !shares.as_str().is_some_and(valid_id) {
            return Err(text(
                &format!("{what} 的 shares 无效"),
                &format!("{what}.shares is invalid"),
            )
            .to_owned());
        }
    }
    Ok(())
}

/// accounts.json: `{"version": 1, "accounts": [{id, provider, label, dir, managed, kind?, shares?}],
/// "default_labels"?: {<cli>: <name>}}`. A clean account's `shares` names a registered account of
/// the same CLI that is not clean; `default_labels` names the default account of a CLI that takes
/// accounts. No file means no named account. Structure only: the default account's folder is known
/// at run time.
pub fn validate(document: &Value) -> Result<(), String> {
    let top = object(document, FILE)?;
    if let Some(key) = top
        .keys()
        .find(|key| !["version", "accounts", "default_labels"].contains(&key.as_str()))
    {
        return Err(text(
            &format!("{FILE} 含未知字段 {key}"),
            &format!("{FILE} contains unknown field {key}"),
        )
        .to_owned());
    }
    if let Some(labels) = top.get("default_labels") {
        for (provider, label) in object(labels, "default_labels")? {
            if !takes_account(provider) {
                return Err(text(
                    &format!("default_labels 含未知 CLI {provider}"),
                    &format!("default_labels contains unknown CLI {provider}"),
                )
                .to_owned());
            }
            if !label
                .as_str()
                .is_some_and(|label| clean_label(label).is_ok())
            {
                return Err(text(
                    &format!("default_labels.{provider} 需为 1–{LABEL_MAX} 个字符"),
                    &format!("default_labels.{provider} must be 1–{LABEL_MAX} characters"),
                )
                .to_owned());
            }
        }
    }
    if document["version"].as_u64() != Some(1) {
        return Err(text(
            &format!("{FILE} 的 version 必须为 1"),
            &format!("{FILE} version must be 1"),
        )
        .to_owned());
    }
    let rows = document["accounts"]
        .as_array()
        .ok_or_else(|| text("accounts 必须为数组", "accounts must be an array"))?;
    let (mut ids, mut dirs) = (HashSet::new(), HashSet::new());
    for (index, row) in rows.iter().enumerate() {
        let what = format!("accounts[{index}]");
        validate_row(row, &what)?;
        if !ids.insert(row["id"].as_str().unwrap_or_default()) {
            return Err(text(
                &format!("{what} 的 id 重复"),
                &format!("{what}.id is duplicated"),
            )
            .to_owned());
        }
        if !dirs.insert(normalized(row["dir"].as_str().unwrap_or_default())) {
            return Err(text(
                &format!("{what} 的目录重复"),
                &format!("{what} directory is duplicated"),
            )
            .to_owned());
        }
    }
    for (index, row) in rows.iter().enumerate() {
        let Some(shares) = row["shares"].as_str() else {
            continue;
        };
        let original = rows.iter().find(|other| other["id"] == shares);
        let what = format!("accounts[{index}]");
        match original {
            None => {
                return Err(text(
                    &format!("{what} 共用的账号 {shares} 未登记"),
                    &format!("{what} shares unregistered account {shares}"),
                )
                .to_owned());
            }
            Some(original) if original["provider"] != row["provider"] => {
                return Err(text(
                    &format!("{what} 共用的账号 {shares} 不是同一个 CLI 的"),
                    &format!("{what} shares account {shares} from a different CLI"),
                )
                .to_owned());
            }
            Some(original) if original["kind"] == "clean" => {
                return Err(text(
                    &format!("{what} 共用的账号 {shares} 本身是干净账号"),
                    &format!(
                        "{what} shares account {shares}, which is itself an isolated environment"
                    ),
                )
                .to_owned());
            }
            Some(_) => {}
        }
    }
    Ok(())
}

/// The names given to the CLIs' default accounts, by CLI.
pub(crate) type Labels = Map<String, Value>;

fn document(accounts: &[Account], labels: &Labels) -> Value {
    let mut document =
        json!({"version": 1, "accounts": accounts.iter().map(Account::value).collect::<Vec<_>>()});
    if !labels.is_empty() {
        document["default_labels"] = Value::Object(labels.clone());
    }
    document
}

fn read_file(root: &Path) -> Result<Value, String> {
    let content = match fs::read(root.join(FILE)) {
        Ok(content) => content,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(Value::Null),
        Err(error) => {
            return Err(text(
                &format!("无法读取 {FILE}：{error}"),
                &format!("Failed to read {FILE}: {error}"),
            )
            .to_owned());
        }
    };
    let document: Value = serde_json::from_slice(&content).map_err(|error| {
        text(
            &format!("{FILE} 损坏：{error}"),
            &format!("{FILE} is corrupted: {error}"),
        )
        .to_owned()
    })?;
    validate(&document).map_err(|error| {
        text(
            &format!("{FILE} 格式错误：{error}"),
            &format!("{FILE} has an invalid format: {error}"),
        )
        .to_owned()
    })?;
    Ok(document)
}

/// The names the user gave the CLIs' default accounts; none while the file is absent.
pub(crate) fn default_labels(root: &Path) -> Result<Labels, String> {
    Ok(read_file(root)?["default_labels"]
        .as_object()
        .cloned()
        .unwrap_or_default())
}

/// The name `provider`'s default account is shown by, when the user gave one.
pub(crate) fn default_label(root: &Path, provider: &str) -> Option<String> {
    default_labels(root)
        .ok()?
        .get(provider)?
        .as_str()
        .map(|label| label.trim().to_owned())
}

/// The registered accounts; none while the file is absent.
pub(crate) fn read(root: &Path) -> Result<Vec<Account>, String> {
    let document = read_file(root)?;
    Ok(document["accounts"]
        .as_array()
        .into_iter()
        .flatten()
        .map(|row| Account {
            id: row["id"].as_str().unwrap_or_default().to_owned(),
            provider: row["provider"].as_str().unwrap_or_default().to_owned(),
            kind: if row["kind"] == "clean" {
                Kind::Clean
            } else {
                Kind::Named
            },
            label: row["label"].as_str().unwrap_or_default().trim().to_owned(),
            dir: PathBuf::from(row["dir"].as_str().unwrap_or_default()),
            managed: row["managed"] == true,
            shares: row["shares"].as_str().map(str::to_owned),
        })
        .collect())
}

/// What the office calls the account a call ran on. A file that cannot be read names nobody.
#[derive(Clone, Debug, Default, PartialEq)]
pub(crate) struct Names {
    accounts: Vec<Account>,
    defaults: Labels,
}

impl Names {
    pub(crate) fn read(root: &Path) -> Self {
        Self {
            accounts: read(root).unwrap_or_default(),
            defaults: default_labels(root).unwrap_or_default(),
        }
    }

    /// `account` and `account_label` as a task saved them: an account goes by the name it has now, a
    /// forgotten one by the name it had then, and the default one is told apart only from others.
    /// None without a saved account, or where its CLI has but one.
    pub(crate) fn of(&self, provider: &str, account: &Value, label: &Value) -> Value {
        let Some(id) = account.as_str() else {
            let several = self.accounts.iter().any(|a| a.provider == provider);
            return if account.is_null() && several {
                let name = self
                    .defaults
                    .get(provider)
                    .and_then(Value::as_str)
                    .map(str::trim);
                json!({"name": name, "default": true})
            } else {
                Value::Null
            };
        };
        if id.trim().is_empty() {
            return Value::Null;
        }
        match self
            .accounts
            .iter()
            .find(|a| a.provider == provider && a.id == id)
        {
            Some(account) => {
                json!({"name": account.label, "clean": account.kind == Kind::Clean})
            }
            None => {
                let name = label
                    .as_str()
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .unwrap_or(id);
                json!({"name": name})
            }
        }
    }
}

/// The named accounts only: what boss rows and terminals may run as. Clean accounts carry no
/// connection and are never synced.
pub(crate) fn named(root: &Path) -> Result<Vec<Account>, String> {
    let mut accounts = read(root)?;
    accounts.retain(|account| account.kind == Kind::Named);
    Ok(accounts)
}

/// Writes the accounts back, keeping the default accounts' names as they are.
fn save(root: &Path, accounts: &[Account]) -> Result<(), String> {
    save_with(root, accounts, &default_labels(root)?)
}

fn save_with(root: &Path, accounts: &[Account], labels: &Labels) -> Result<(), String> {
    let document = document(accounts, labels);
    validate(&document)?;
    write_atomic(root, FILE, &document)
}

/// The accounts for the pages, or why the file cannot be used: the named ones under `accounts`
/// and the clean accounts apart under `clean`; seat and meeting pickers offer both.
pub(crate) fn state(root: &Path) -> Value {
    match read(root).and_then(|accounts| Ok((accounts, default_labels(root)?))) {
        Ok((accounts, labels)) => {
            let (clean, named): (Vec<_>, Vec<_>) = accounts
                .iter()
                .partition(|account| account.kind == Kind::Clean);
            json!({
                "accounts": named.into_iter().map(Account::value).collect::<Vec<_>>(),
                "clean": clean.into_iter().map(Account::value).collect::<Vec<_>>(),
                "default_labels": labels,
                "clean_providers": clean_providers(),
                "error": null,
            })
        }
        Err(error) => {
            json!({"accounts": [], "clean": [], "default_labels": {}, "clean_providers": clean_providers(), "error": error})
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
    let roots: Vec<PathBuf> = CLEAN_PROVIDERS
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
    create_managed(root, home, PROVIDER, Kind::Named, label, None)
}

/// Registers a new clean account for `provider`'s CLI: only its row and an empty folder. `shares`
/// names the registered account of the same CLI whose quota it spends; None is the default one.
pub(crate) fn create_clean(
    root: &Path,
    home: &Path,
    provider: &str,
    label: &str,
    shares: Option<&str>,
) -> Result<Account, String> {
    if !clean_providers().contains(&provider) {
        return Err(text(
            "这个 CLI 不能建干净账号",
            "This CLI does not support isolated environments",
        )
        .into());
    }
    create_managed(root, home, provider, Kind::Clean, label, shares)
}

/// The folder as the CLI and the service must both name it: absolute, with `..`, `~` and symbolic
/// links settled. Claude keys its keychain entry by the literal path, so the sign-in terminal and
/// every dispatch use this exact string, which `accounts.json` keeps.
fn canonical(dir: &Path) -> Result<PathBuf, String> {
    if cfg!(windows) {
        return Ok(dir.to_owned());
    }
    fs::canonicalize(dir).map_err(|error| {
        format!(
            "{}{error}",
            text(
                "无法确定账号目录的真实路径：",
                "Failed to resolve real path of account directory: ",
            )
        )
    })
}

/// Antigravity finds the system keychain through `Library` under its `HOME`; with none there it
/// keeps its sign-in in a file, which is the only way a clean account stays apart from the usual
/// one. A folder that already has one is refused.
fn keychain_free(provider: &str, dir: &Path) -> Result<(), String> {
    if provider == "antigravity" && dir.join("Library").exists() {
        return Err(text(
            "这个目录里已有 Library，Antigravity 会借它读到系统钥匙串，不能用来建干净账号",
            "This directory already contains Library, which Antigravity uses to access the system keychain; it cannot be used for an isolated environment",
        )
        .into());
    }
    Ok(())
}

/// Claude reads `CLAUDE.md` and `.claude/CLAUDE.md` in every folder above its working one as
/// project memory, so a repository under the home folder would load the default account's
/// `~/.claude/CLAUDE.md`. A clean Claude account's own settings leave it and its rules out.
fn without_home_rules(provider: &str, kind: Kind, home: &Path, dir: &Path) -> Result<(), String> {
    if provider != "claude" || kind != Kind::Clean {
        return Ok(());
    }
    let rules = real(home).join(".claude");
    let settings = serde_json::json!({
        "claudeMdExcludes": [
            rules.join("CLAUDE.md").display().to_string(),
            rules.join("rules").join("**").display().to_string(),
        ]
    });
    fs::write(
        dir.join("settings.json"),
        serde_json::to_vec_pretty(&settings).unwrap_or_default(),
    )
    .map_err(|error| {
        format!(
            "{}{error}",
            text("无法写入账号设置：", "Failed to write account settings: ")
        )
    })
}

fn create_managed(
    root: &Path,
    home: &Path,
    provider: &str,
    kind: Kind,
    label: &str,
    shares: Option<&str>,
) -> Result<Account, String> {
    let label = clean_label(label)?;
    let _writing = writing();
    let mut accounts = read(root)?;
    if let Some(shares) = shares
        && !accounts.iter().any(|account| {
            account.id == shares && account.provider == provider && account.kind == Kind::Named
        })
    {
        return Err(text(
            "共用额度的账号必须是这个 CLI 已登记的普通账号",
            "The quota-sharing account must be a registered standard account for this CLI",
        )
        .into());
    }
    let managed = managed_root(home, provider);
    fs::create_dir_all(&managed).map_err(|error| {
        format!(
            "{}{error}",
            text("无法创建账号目录：", "Failed to create account directory: ")
        )
    })?;
    let id = next_id(&accounts, home);
    let dir = managed.join(&id);
    fs::create_dir(&dir).map_err(|error| {
        format!(
            "{}{error}",
            text("无法创建账号目录：", "Failed to create account directory: ")
        )
    })?;
    private(&dir);
    let account = canonical(&dir)
        .and_then(|path| keychain_free(provider, &dir).map(|()| path))
        .and_then(|path| without_home_rules(provider, kind, home, &path).map(|()| path))
        .map(|path| Account {
            id: id.clone(),
            provider: provider.to_owned(),
            kind,
            label,
            dir: path,
            managed: true,
            shares: shares.map(str::to_owned),
        });
    // The folder is the one just made here, so it goes with whatever was written into it.
    let account = match account {
        Ok(account) => account,
        Err(error) => {
            let _ = fs::remove_dir_all(&dir);
            return Err(error);
        }
    };
    accounts.push(account.clone());
    if let Err(error) = save(root, &accounts) {
        let _ = fs::remove_dir_all(&dir);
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
        .ok_or_else(|| text("找不到这个账号", "Account not found"))?;
    account.label = label;
    let renamed = account.clone();
    save(root, &accounts)?;
    Ok(renamed)
}

/// Names `provider`'s default account; an empty name gives it back its plain name.
pub(crate) fn rename_default(root: &Path, provider: &str, label: &str) -> Result<(), String> {
    if !takes_account(provider) {
        return Err(text("这个 CLI 没有账号", "This CLI does not support accounts").into());
    }
    let _writing = writing();
    let accounts = read(root)?;
    let mut labels = default_labels(root)?;
    if label.trim().is_empty() {
        labels.remove(provider);
    } else {
        labels.insert(provider.to_owned(), json!(clean_label(label)?));
    }
    save_with(root, &accounts, &labels)
}

/// Takes the account out of the file; its folder stays as it is.
pub(crate) fn unbind(root: &Path, id: &str) -> Result<Account, String> {
    let _writing = writing();
    let mut accounts = read(root)?;
    let at = accounts
        .iter()
        .position(|account| account.id == id)
        .ok_or_else(|| text("找不到这个账号", "Account not found"))?;
    let account = accounts.remove(at);
    save(root, &accounts)?;
    Ok(account)
}
