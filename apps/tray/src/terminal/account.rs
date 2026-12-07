//! Terminals that run a named account (ADR-0108): the account the page picked or the workspace
//! belongs to, the way its CLI is started, and the sign-in terminal that belongs to no workspace.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use serde_json::Value;

use super::session::Session;

/// A named account a CLI runs as.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct Active {
    pub id: String,
    pub label: String,
    pub dir: PathBuf,
}

/// A sign-in terminal: the CLI's sign-in for one account. It is no agent of the office, so it
/// is neither listed beside the others nor given wake-ups, and nothing can be continued from it.
pub(super) struct Login {
    pub id: u64,
    pub account: String,
    pub session: Arc<Session>,
}

/// What `resolve` says of an account that is not registered (any more).
const REMOVED: &str = "这个账号已被移除";

/// The account a page asked for: none when left out or `null`; anything but a name is refused.
pub(super) fn requested(payload: &Value) -> Result<Option<&str>, String> {
    match &payload["account"] {
        Value::Null => Ok(None),
        Value::String(id) => Ok(Some(id)),
        _ => Err("账号需为账号 ID".into()),
    }
}

/// Why the account a chat began as cannot run it: `removed` when that account is gone, else what
/// is wrong with the accounts file.
pub(super) fn chat_refusal<'a>(error: &'a str, removed: &'a str) -> &'a str {
    if error == REMOVED { removed } else { error }
}

/// The account named by `id`, None for the default account.
pub(super) fn resolve(provider: &str, id: Option<&str>) -> Result<Option<Active>, String> {
    resolve_in(&crate::data_files::data_root(), provider, id)
}

pub(super) fn resolve_in(
    root: &Path,
    provider: &str,
    id: Option<&str>,
) -> Result<Option<Active>, String> {
    let Some(id) = id.filter(|id| !id.is_empty()) else {
        return Ok(None);
    };
    if provider != crate::accounts::PROVIDER {
        return Err("这个 CLI 没有账号".into());
    }
    // A clean account is no account a terminal runs as: it is missing here like a removed one.
    let accounts = crate::accounts::named(root)?;
    accounts
        .into_iter()
        .find(|account| account.id == id)
        .map(|account| {
            Some(Active {
                id: account.id,
                label: account.label,
                dir: account.dir,
            })
        })
        .ok_or_else(|| REMOVED.to_owned())
}

/// What a shell startup file may export that would sign a named account's CLI in as someone else
/// or make it act as part of another Claude session; the account's own folder decides instead.
const SHELL_OVERRIDES: [&str; 4] = [
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SDK_HAS_HOST_AUTH_REFRESH",
    "CLAUDE_CODE_ACCOUNT_UUID",
];

/// The program, arguments and extra environment that start Claude's `program` as `account`.
pub(super) fn launch_as(
    account: &Active,
    program: PathBuf,
    args: Vec<String>,
) -> (PathBuf, Vec<String>, Vec<(String, String)>) {
    launch_in(
        &[(
            crate::accounts::CONFIG_VARIABLE,
            &account.dir.display().to_string(),
        )],
        &[],
        program,
        args,
    )
}

/// The program, arguments and extra environment that start `program` with each of `set` set and
/// each of `unset` removed. On Unix they go through `/usr/bin/env`, which runs after the login
/// shell's startup files and so cannot be overwritten by them, and drops `SHELL_OVERRIDES` they
/// may have set; Windows has no login shell and sets them directly.
pub(super) fn launch_in(
    set: &[(&str, &str)],
    unset: &[&str],
    program: PathBuf,
    args: Vec<String>,
) -> (PathBuf, Vec<String>, Vec<(String, String)>) {
    if cfg!(unix) {
        let path = crate::detect::search_path(&program)
            .map(|path| vec![("PATH".to_owned(), path.to_string_lossy().into_owned())])
            .unwrap_or_default();
        let mut wrapped: Vec<String> = SHELL_OVERRIDES
            .iter()
            .chain(unset)
            .flat_map(|name| ["-u".to_owned(), (*name).to_owned()])
            .collect();
        wrapped.extend(set.iter().map(|(name, value)| format!("{name}={value}")));
        wrapped.push(program.display().to_string());
        wrapped.extend(args);
        (PathBuf::from("/usr/bin/env"), wrapped, path)
    } else {
        let env = set
            .iter()
            .map(|(name, value)| ((*name).to_owned(), (*value).to_owned()))
            .collect();
        (program, args, env)
    }
}

/// The program, arguments and extra environment that start a bot's CLI on a clean account
/// (ADR-0144 §5, §6).
pub(super) fn bot_launch(
    provider: &str,
    dir: &Path,
    program: PathBuf,
    args: Vec<String>,
) -> (PathBuf, Vec<String>, Vec<(String, String)>) {
    let dir = dir.display().to_string();
    let mut set = vec![(crate::accounts::config_variable(provider), dir.as_str())];
    let mut unset = Vec::new();
    if provider == "antigravity" {
        set.push((crate::accounts::AGY_FILE_TOKEN_STORAGE, "1"));
        unset.push("GEMINI_HOME");
    }
    launch_in(&set, &unset, program, args)
}

/// How the sign-in terminal of `provider`'s account in `dir` starts `program`; the default
/// account (no `dir`) keeps the environment as it is.
pub(super) fn login_launch(
    provider: &str,
    dir: Option<&Path>,
    program: &Path,
) -> (PathBuf, Vec<String>, Vec<(String, String)>) {
    let args = crate::accounts::login_args(provider);
    match dir {
        Some(dir) => {
            let dir = dir.display().to_string();
            let mut set = vec![(crate::accounts::config_variable(provider), dir.as_str())];
            let mut unset = Vec::new();
            // The service's rule for a clean Antigravity account: keep the sign-in in a file,
            // over whatever this process inherited, and ignore the legacy profile home.
            if provider == "antigravity" {
                set.push((crate::accounts::AGY_FILE_TOKEN_STORAGE, "1"));
                unset.push("GEMINI_HOME");
            }
            launch_in(&set, &unset, program.to_owned(), args)
        }
        None => (program.to_owned(), args, Vec::new()),
    }
}
