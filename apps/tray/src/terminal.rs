//! The embedded sign-in terminal (ADR-0103, ADR-0153).
//!
//! Chat terminals were removed in ADR-0153; only the per-account sign-in terminal remains. Pages
//! read output by long polling and send keys, size changes and close as action POSTs over the
//! `agentnave` scheme, naming their terminal with `?session=<id>`.

mod account;
mod modes;
mod session;
mod status;
#[cfg(test)]
mod tests;

use std::fs;
use std::path::Path;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use serde_json::{Value, json};
use tauri::{AppHandle, Manager};

use crate::response::{self, Response};
use account::Login;
pub(crate) use session::parent_session_names;
use session::{Launch, Session};

/// How long an output request waits for new output before answering empty.
const POLL: Duration = Duration::from_secs(20);

#[derive(Clone, Default)]
pub(crate) struct Terminals {
    state: Arc<Mutex<State>>,
}

#[derive(Default)]
struct State {
    logins: Vec<Login>,
    started: u64,
}

pub(crate) fn request(
    app: &AppHandle,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    let terminals = app.state::<Terminals>();
    let (route, query) = path.split_once('?').unwrap_or((path, ""));
    let id = number(query, "session");
    match (method, route) {
        ("GET", "/app/terminal/output") => {
            terminals.output(id, number(query, "from"), param(query, "view"))
        }
        (_, "/app/terminal/input") => response::action(method, action, || {
            terminals.with_session(id, |session| session.write(body))
        }),
        (_, "/app/terminal/resize") => response::post(method, action, body, |payload| {
            let (cols, rows) = cells(&payload);
            terminals.with_session(id, |session| session.resize(cols, rows))
        }),
        (_, "/app/terminal/close") => response::action(method, action, || terminals.close(id)),
        _ => Response::not_found(),
    }
}

fn remove_legacy_path(path: &Path) {
    let Ok(meta) = fs::symlink_metadata(path) else {
        return;
    };
    if meta.file_type().is_symlink() || !meta.file_type().is_dir() {
        // Windows removes a directory symlink only as a directory, never following it.
        let _ = fs::remove_file(path).or_else(|_| fs::remove_dir(path));
    } else {
        let _ = fs::remove_dir_all(path);
    }
}

fn cleanup_legacy_artifacts_in(config_dir: &Path, data_root: &Path, preview: bool) {
    remove_legacy_path(&config_dir.join("derived-launches.json"));
    // A preview shares the installed app's data root and never writes it.
    if !preview {
        remove_legacy_path(&data_root.join("push"));
    }
}

/// Removes leftover ADR-0139 derived-session files on startup.
pub(crate) fn cleanup_legacy_artifacts() {
    cleanup_legacy_artifacts_in(
        &crate::preferences::dir(),
        &crate::data_files::data_root(),
        crate::PREVIEW,
    );
}

/// Ends every sign-in CLI when the App quits.
pub(crate) fn shutdown(app: &AppHandle) {
    let terminals = app.state::<Terminals>();
    let logins: Vec<_> = {
        let mut state = terminals.lock();
        std::mem::take(&mut state.logins)
    };
    for login in logins {
        login.session.stop();
    }
}

fn param<'a>(query: &'a str, name: &str) -> Option<&'a str> {
    query
        .split('&')
        .find_map(|pair| pair.strip_prefix(name)?.strip_prefix('='))
}

fn number(query: &str, name: &str) -> Option<u64> {
    param(query, name).and_then(|value| value.parse().ok())
}

impl Terminals {
    fn close(&self, id: Option<u64>) -> Response {
        let removed = {
            let mut state = self.lock();
            let Some(at) = state.logins.iter().position(|login| Some(login.id) == id) else {
                return Response::error(
                    404,
                    crate::preferences::general::text("找不到这个终端", "Terminal not found"),
                );
            };
            state.logins.remove(at)
        };
        removed.session.stop();
        Response::json(&json!({"ok": true}))
    }

    pub(crate) fn update_preflight_blockers(&self) -> Vec<crate::update::Blocker> {
        let state = self.lock();
        let mut blockers = Vec::new();
        for login in &state.logins {
            if login.session.exit().is_some() {
                continue;
            }
            blockers.push(crate::update::Blocker {
                kind: "login_terminal".to_owned(),
                source: format!("login:{}", login.id),
                count: Some(1),
                summary: crate::preferences::general::text(
                    &format!("账号登录终端（{}）仍在运行", login.account),
                    &format!(
                        "Account login terminal ({}) is still running",
                        login.account
                    ),
                )
                .to_owned(),
                action: crate::preferences::general::text(
                    "请先完成登录或关闭登录终端后再重试更新",
                    "Finish signing in or close the login terminal before retrying the update",
                )
                .to_owned(),
            });
        }
        blockers
    }

    fn lock(&self) -> MutexGuard<'_, State> {
        self.state
            .lock()
            .unwrap_or_else(|poison| poison.into_inner())
    }

    fn login(
        &self,
        target: &LoginTarget,
        program: &Path,
        (cols, rows): (u16, u16),
    ) -> Result<u64, String> {
        let &LoginTarget {
            account,
            provider,
            dir,
            cwd,
        } = target;
        if !cwd.is_dir() || dir.is_some_and(|dir| !dir.is_dir()) {
            return Err(crate::preferences::general::text(
                "账号目录不存在",
                "Account directory does not exist",
            )
            .into());
        }
        let (program, args, env) = account::login_launch(provider, dir, program);
        let session = Session::spawn(&Launch {
            program,
            args,
            env,
            cwd: cwd.to_path_buf(),
            cols,
            rows,
        })?;
        let mut state = self.lock();
        // One sign-in per account: an earlier terminal of it gives way.
        let (gone, kept): (Vec<_>, Vec<_>) = std::mem::take(&mut state.logins)
            .into_iter()
            .partition(|login| login.account == account);
        state.logins = kept;
        state.started += 1;
        let id = state.started;
        state.logins.push(Login {
            id,
            account: account.to_owned(),
            session,
        });
        drop(state);
        for login in gone {
            login.session.stop();
        }
        Ok(id)
    }

    fn session(&self, id: Option<u64>) -> Option<Arc<Session>> {
        let state = self.lock();
        let login = state.logins.iter().find(|login| Some(login.id) == id)?;
        Some(login.session.clone())
    }

    fn with_session(
        &self,
        id: Option<u64>,
        act: impl FnOnce(&Session) -> Result<(), String>,
    ) -> Response {
        let Some(session) = self.session(id) else {
            return Response::error(
                404,
                crate::preferences::general::text("找不到这个终端", "Terminal not found"),
            );
        };
        match act(&session) {
            Ok(()) => Response::json(&json!({"ok": true})),
            Err(error) => Response::error(500, &error),
        }
    }

    /// Output after `from`; the bytes go as they are, with their place in the headers.
    fn output(&self, id: Option<u64>, from: Option<u64>, view: Option<&str>) -> Response {
        let Some(session) = self.session(id) else {
            return Response::error(
                404,
                crate::preferences::general::text("找不到这个终端", "Terminal not found"),
            );
        };
        let chunk = session.read_view(from.unwrap_or(0), POLL, view);
        let mut reply = Response::ok("application/octet-stream", chunk.bytes);
        reply.headers = vec![
            ("X-Terminal-Start", chunk.start.to_string()),
            ("X-Terminal-End", chunk.end.to_string()),
            (
                "X-Terminal-Exit",
                chunk.exit.map(|code| code.to_string()).unwrap_or_default(),
            ),
            (
                "X-Terminal-Appearance",
                u8::from(chunk.appearance).to_string(),
            ),
        ];
        if chunk.replay {
            reply.headers.push(("X-Terminal-Replay", "1".to_owned()));
        }
        reply
    }
}

/// The size a CLI starts at: what the page measured, or 100 by 30 when it did not say, kept to
/// a screen a terminal can sensibly have.
fn launch_size(cols: Option<u64>, rows: Option<u64>) -> (u16, u16) {
    let within = |value: Option<u64>, default: u64, least: u64, most: u64| {
        u16::try_from(value.unwrap_or(default).clamp(least, most)).unwrap_or(u16::MAX)
    };
    (within(cols, 100, 20, 500), within(rows, 30, 5, 200))
}

fn cells(payload: &Value) -> (u16, u16) {
    let cells = |key: &str, default: u16| {
        payload[key]
            .as_u64()
            .and_then(|value| u16::try_from(value).ok())
            .unwrap_or(default)
    };
    (cells("cols", 80), cells("rows", 24))
}

/// Whether a sign-in terminal of this account still runs here.
pub(crate) fn account_in_use(app: &AppHandle, id: &str) -> bool {
    let state = app.state::<Terminals>();
    let state = state.lock();
    state
        .logins
        .iter()
        .any(|login| login.session.exit().is_none() && login.account == id)
}

/// The account a sign-in terminal is for: `dir` is its folder, None for the default account, and
/// `cwd` where the terminal starts.
pub(crate) struct LoginTarget<'a> {
    pub account: &'a str,
    pub provider: &'a str,
    pub dir: Option<&'a Path>,
    pub cwd: &'a Path,
}

/// Starts the CLI's sign-in for one account in a terminal of its own and returns the terminal's
/// id; the page shows it in a dialog and closes it when the sign-in is done.
pub(crate) fn open_login(
    app: &AppHandle,
    target: &LoginTarget,
    program: &Path,
    size: (Option<u64>, Option<u64>),
) -> Result<u64, String> {
    let (cols, rows) = launch_size(size.0, size.1);
    app.state::<Terminals>()
        .login(target, program, (cols, rows))
}
