//! Terminals that run a named account (ADR-0108): the account the page picked or the workspace
//! belongs to, the way its CLI is started, and the sign-in terminal that belongs to no workspace.

use std::path::{Path, PathBuf};
use std::sync::Arc;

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

/// What a shell startup file may export that would sign a named account's CLI in as someone else
/// or make it act as part of another Claude session; the account's own folder decides instead.
const SHELL_OVERRIDES: [&str; 4] = [
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SDK_HAS_HOST_AUTH_REFRESH",
    "CLAUDE_CODE_ACCOUNT_UUID",
];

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
