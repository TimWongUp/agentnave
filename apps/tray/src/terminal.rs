//! The embedded terminal (ADR-0103): installed CLIs the user starts from the office, each in a
//! project's folder. They are the user's own processes and end with the App; a CLI that works
//! through AgentNave is the boss of the workspaces it dispatched from, which the office shows it
//! beside.
//!
//! Pages read output by long polling and send keys, size changes, stop and close as action POSTs,
//! all over the `agentnave` scheme like every other page. Every route but the list names its
//! terminal with `?session=<id>`.

mod account;
mod activity;
mod elsewhere;
mod links;
mod modes;
mod session;
mod status;
#[cfg(test)]
mod tests;
mod theme;
mod unread;
mod wakeup;

use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant, SystemTime};

use serde_json::{Value, json};
use tauri::{AppHandle, Manager};

use crate::data::boss_app::CliTitle;
use crate::providers::PROVIDERS;
use crate::response::{self, Response};
use account::{Active, Login};
pub(crate) use session::parent_session_names;
use session::{Launch, Session};

/// How long an output request waits for new output before answering empty.
const POLL: Duration = Duration::from_secs(20);
/// A terminal that wrote within this long counts as working.
const ACTIVE: Duration = Duration::from_millis(2500);
/// Minimum interval between directory scans for a terminal whose session record is not yet located.
const TITLE_LOOKUP_TTL: Duration = Duration::from_secs(5);
/// Minimum interval between full connection-file + process-table scans on `/app/terminal/state`.
const LINKS_TTL: Duration = Duration::from_secs(5);

#[derive(Clone, Default)]
pub(crate) struct Terminals {
    state: Arc<Mutex<State>>,
}

#[derive(Default)]
struct State {
    open: Vec<Running>,
    /// Sign-in terminals, kept apart so nothing that lists or wakes the open ones sees them.
    logins: Vec<Login>,
    /// The folder last picked or used, offered for the next start.
    cwd: Option<PathBuf>,
    started: u64,
    links_checked: Option<(Instant, PathBuf)>,
}

struct Running {
    id: u64,
    provider: String,
    cwd: PathBuf,
    session: Arc<Session>,
    /// Workspaces this terminal's CLI has confirmed as boss, latest last. Kept after exit until close.
    workspaces: Vec<String>,
    /// The CLI's own ID of the chat it holds, when the terminal chose it (Claude) or found it
    /// (Codex), to read the chat's title from the CLI's session record.
    native: Option<String>,
    title_located: bool,
    title_searched: Option<Instant>,
    started: SystemTime,
    pending: usize,
    /// The named account it runs as; None for the default account.
    account: Option<Active>,
    /// `(data_root, bot_id)` when this terminal was opened as a Bot tuning terminal.
    bot: Option<(PathBuf, String)>,
}

impl Running {
    fn describe(&self, root: &Path) -> Value {
        // Dresses the boss figure of a terminal that has dispatched nothing yet; never a name.
        let art_model = crate::detect::default_model(
            &self.provider,
            self.account.as_ref().map(|account| account.dir.as_path()),
            root,
        );
        let active = self.session.wrote_within(ACTIVE);
        json!({"id": self.id, "provider": self.provider, "art_model": art_model, "cwd": self.cwd.display().to_string(),
            "exit": self.session.exit(), "active": active,
            "activity": (self.session.exit().is_none()).then(|| self.boss_activity()),
            // Tells the processes apart that ran in this row.
            "started": self.started.duration_since(std::time::UNIX_EPOCH).map_or(0.0, |d| d.as_secs_f64()),
            "workspaces": self.workspaces, "project_key": crate::projects::OTHER,
            "account": self.account.as_ref().map(|account| &account.id),
            "account_label": self.account.as_ref().map(|account| account.label.clone())
                .or_else(|| crate::accounts::default_label(root, &self.provider)),
            "title": null, "title_custom": false, "display_title": null, "pending_results": self.pending})
    }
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
        ("GET", "/app/terminal/state") => Response::json(&terminals.describe()),
        ("GET", "/app/terminal/clis") => Response::json(&installed()),
        ("GET", "/app/terminal/output") => {
            terminals.output(id, number(query, "from"), param(query, "view"))
        }
        (_, "/app/terminal/pick") => response::action(method, action, || terminals.pick(app)),
        (_, "/app/terminal/start") => {
            response::post(method, action, body, |payload| terminals.start(&payload))
        }
        (_, "/app/terminal/handover") => {
            response::post(method, action, body, |payload| terminals.handover(&payload))
        }
        (_, "/app/terminal/input") => response::action(method, action, || {
            terminals.with_session(id, |session| session.write(body))
        }),
        (_, "/app/terminal/resize") => response::post(method, action, body, |payload| {
            let (cols, rows) = cells(&payload);
            terminals.with_session(id, |session| session.resize(cols, rows))
        }),
        (_, "/app/terminal/close") => response::action(method, action, || terminals.close(id)),
        (_, "/app/terminal/restart") => {
            response::action(method, action, || terminals.restart(id, &Attach::of(query)))
        }
        (_, "/app/terminal/resume") => {
            let workspace = query
                .split('&')
                .find_map(|pair| pair.strip_prefix("workspace="))
                .unwrap_or_default()
                .to_owned();
            response::action(method, action, || {
                terminals.resume(&workspace, &Attach::of(query))
            })
        }
        _ => Response::not_found(),
    }
}

pub(crate) fn start_wakeup(app: AppHandle) {
    wakeup::start(app);
}

/// Ends every CLI when the App quits.
pub(crate) fn shutdown(app: &AppHandle) {
    wakeup::shutdown();
    let terminals = app.state::<Terminals>();
    let drained: Vec<Running> = {
        let mut state = terminals.lock();
        std::mem::take(&mut state.open)
    };
    end_removed(drained);
    let logins: Vec<_> = {
        let mut state = terminals.lock();
        std::mem::take(&mut state.logins)
    };
    for login in logins {
        login.session.stop();
    }
}

fn end_removed(removed: Vec<Running>) {
    for running in removed {
        running.session.stop();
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

/// How a page asks to continue a chat: in which theme, how large a screen, and whether it has
/// confirmed the chat may be open elsewhere.
struct Attach {
    light: bool,
    confirm: bool,
    size: (u16, u16),
}

impl Attach {
    fn of(query: &str) -> Self {
        Self {
            light: number(query, "light") == Some(1),
            confirm: number(query, "confirm") == Some(1),
            size: launch_size(number(query, "cols"), number(query, "rows")),
        }
    }
}

/// What `launch` starts: the CLI, where, at what size, and the chat it continues.
struct Start<'a> {
    provider: &'a str,
    cwd: PathBuf,
    size: (u16, u16),
    /// The CLI's own ID of the chat to continue.
    resume: Option<&'a str>,
    workspaces: Vec<String>,
    light: bool,
    /// The named or clean account to run as; None for the default account.
    account: Option<Active>,
    clean: bool,
    bot: Option<(PathBuf, String)>,
}

impl Terminals {
    fn close(&self, id: Option<u64>) -> Response {
        let removed = {
            let mut state = self.lock();
            if let Some(at) = state.logins.iter().position(|login| Some(login.id) == id) {
                let login = state.logins.remove(at);
                drop(state);
                login.session.stop();
                return Response::json(&json!({"ok": true}));
            }
            let Some(at) = state.open.iter().position(|r| Some(r.id) == id) else {
                return Response::error(404, "找不到这个终端");
            };
            state.open.remove(at)
        };
        end_removed(vec![removed]);
        Response::json(&json!({"ok": true}))
    }

    pub(crate) fn update_preflight_blockers(&self) -> Vec<crate::update::Blocker> {
        let state = self.lock();
        let mut blockers = Vec::new();
        for running in &state.open {
            if running.session.exit().is_some() {
                continue;
            }
            if let Some((_, bot_id)) = &running.bot {
                blockers.push(crate::update::Blocker {
                    kind: "bot_terminal".to_owned(),
                    source: format!("terminal:{}", running.id),
                    summary: format!("Bot 调教终端（{bot_id}）仍在运行"),
                    action: "请先在终端内收尾并关闭该调教终端".to_owned(),
                });
            } else {
                blockers.push(crate::update::Blocker {
                    kind: "chat_terminal".to_owned(),
                    source: format!("terminal:{}", running.id),
                    summary: format!(
                        "内嵌聊天终端（{}，{}）仍在运行",
                        running.provider,
                        running.cwd.display()
                    ),
                    action: "请先在终端内结束当前会话并关闭该终端".to_owned(),
                });
            }
        }
        for login in &state.logins {
            if login.session.exit().is_some() {
                continue;
            }
            blockers.push(crate::update::Blocker {
                kind: "login_terminal".to_owned(),
                source: format!("login:{}", login.id),
                summary: format!("账号登录终端（{}）仍在运行", login.account),
                action: "请先完成登录或关闭登录终端后再重试更新".to_owned(),
            });
        }
        blockers
    }

    pub(crate) fn cwds(&self) -> Vec<String> {
        self.lock()
            .open
            .iter()
            .map(|running| running.cwd.display().to_string())
            .collect()
    }

    /// Read-only snapshot of open terminals for ADR-0115 Git/PR status inspection.
    pub(crate) fn git_pr_targets(&self) -> Vec<crate::git_pr::TerminalTarget> {
        self.lock()
            .open
            .iter()
            .map(Self::running_to_git_pr_target)
            .collect()
    }

    pub(crate) fn has_active_terminal_for_isolated(&self, dir_path: &Path) -> bool {
        self.lock().open.iter().any(|r| {
            r.session.exit().is_none()
                && crate::isolated::leases::is_same_or_subpath(&r.cwd, dir_path)
        })
    }

    fn running_to_git_pr_target(running: &Running) -> crate::git_pr::TerminalTarget {
        crate::git_pr::TerminalTarget {
            id: running.id,
            provider: running.provider.clone(),
            cwd: running.cwd.clone(),
            native: running.native.clone(),
            account_dir: running.account.as_ref().map(|a| a.dir.clone()),
            workspaces: running.workspaces.clone(),
            working: running.session.exit().is_none()
                && matches!(running.boss_activity(), "working" | "blocked"),
        }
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
            return Err("账号目录不存在".into());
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

    /// The id and CLI pid of every terminal whose CLI still runs.
    fn live_pids(&self) -> Vec<(u64, u32)> {
        let state = self.lock();
        state
            .open
            .iter()
            .filter(|running| running.session.exit().is_none())
            .filter_map(|running| Some((running.id, running.session.pid()?)))
            .collect()
    }

    /// What each terminal's chat is called in its CLI, read from the CLI's session record. A
    /// session record not yet found is looked for at most once every `TITLE_LOOKUP_TTL`.
    fn titles(&self) -> HashMap<u64, CliTitle> {
        self.titles_with(TITLE_LOOKUP_TTL, crate::data::boss_app::terminal_title)
    }

    fn titles_with(
        &self,
        ttl: Duration,
        mut lookup: impl FnMut(
            &str,
            Option<&str>,
            &Path,
            SystemTime,
            &HashSet<String>,
            Option<&Path>,
        ) -> (Option<String>, bool, Option<CliTitle>),
    ) -> HashMap<u64, CliTitle> {
        let (asks, mut claimed): (Vec<_>, HashMap<String, HashSet<String>>) = {
            let state = self.lock();
            let mut claimed: HashMap<String, HashSet<String>> = HashMap::new();
            for running in &state.open {
                if let Some(id) = &running.native {
                    claimed
                        .entry(running.provider.clone())
                        .or_default()
                        .insert(id.clone());
                }
            }
            let asks = state
                .open
                .iter()
                .filter(|running| {
                    running.title_located
                        || running.title_searched.is_none_or(|at| at.elapsed() >= ttl)
                })
                .map(|running| {
                    let ask = (running.provider.clone(), running.cwd.clone());
                    let home = running.account.as_ref().map(|account| account.dir.clone());
                    (
                        running.id,
                        ask,
                        running.native.clone(),
                        running.started,
                        home,
                    )
                })
                .collect();
            (asks, claimed)
        };
        let empty = HashSet::new();
        let (mut titles, mut updates) = (HashMap::new(), Vec::new());
        for (id, (provider, cwd), native, started, home) in asks {
            let checked = Instant::now();
            let exclude = claimed.get(&provider).unwrap_or(&empty);
            let (found, located, title) = lookup(
                &provider,
                native.as_deref(),
                &cwd,
                started,
                exclude,
                home.as_deref(),
            );
            if native.is_none()
                && let Some(found_id) = &found
            {
                claimed
                    .entry(provider)
                    .or_default()
                    .insert(found_id.clone());
            }
            updates.push((
                id,
                native.is_none().then_some(found).flatten(),
                located,
                checked,
            ));
            titles.extend(title.map(|title| (id, title)));
        }
        if !updates.is_empty() {
            let mut state = self.lock();
            for (id, found, located, checked) in updates {
                if let Some(running) = state.open.iter_mut().find(|running| running.id == id) {
                    running.title_searched = Some(checked);
                    if running.native.is_none() && found.is_some() {
                        running.native = found;
                    }
                    if located {
                        running.title_located = true;
                    }
                }
            }
        }
        titles
    }

    /// Updates confirmed workspaces from active relays under `root` (throttled across polls) and
    /// snapshots every open terminal.
    fn snapshot(&self, root: &Path) -> (Option<PathBuf>, Vec<(u64, PathBuf, Value)>) {
        self.snapshot_with(root, LINKS_TTL)
    }

    fn snapshot_with(
        &self,
        root: &Path,
        ttl: Duration,
    ) -> (Option<PathBuf>, Vec<(u64, PathBuf, Value)>) {
        let (fresh, pids): (bool, Vec<(u64, u32)>) = {
            let state = self.lock();
            let fresh = state
                .links_checked
                .as_ref()
                .is_some_and(|(at, path)| path == root && at.elapsed() < ttl);
            let pids = state
                .open
                .iter()
                .filter(|running| running.session.exit().is_none())
                .filter_map(|running| Some((running.id, running.session.pid()?)))
                .collect();
            (fresh, pids)
        };
        let mut links = if !fresh && !pids.is_empty() {
            links::workspaces(root, &pids)
        } else {
            HashMap::new()
        };
        let mut state = self.lock();
        if !fresh && !pids.is_empty() {
            state.links_checked = Some((Instant::now(), root.to_path_buf()));
        }
        for running in &mut state.open {
            if let Some(found) = links.remove(&running.id) {
                links::remember(&mut running.workspaces, found);
            }
        }
        let open = state
            .open
            .iter()
            .map(|running| {
                let value = running.describe(root);
                (running.id, running.cwd.clone(), value)
            })
            .collect();
        (state.cwd.clone().or_else(dirs::home_dir), open)
    }

    /// Every terminal with the workspaces its CLI is the boss of and the project of its folder.
    fn describe(&self) -> Value {
        let (cwd, mut open) = self.snapshot(&crate::data_files::data_root());
        let folders: BTreeMap<String, String> = open
            .iter()
            .map(|(id, cwd, _)| (id.to_string(), cwd.display().to_string()))
            .collect();
        let projects = crate::projects::lookup(&folders, false);
        let titles = self.titles();
        for (id, _, value) in &mut open {
            if let Some(title) = titles.get(id) {
                value["title"] = json!(title.text);
                value["title_custom"] = json!(title.custom);
                value["display_title"] = json!(title.text);
            }
            if let Some(project) = projects.get(&id.to_string()) {
                value["project_key"] = json!(project.key);
                value["project_label"] = json!(project.label);
                value["project_path"] = json!(project.path);
            }
        }
        let open: Vec<Value> = open.into_iter().map(|(_, _, value)| value).collect();
        json!({"sessions": open, "cwd": cwd.map(|cwd| cwd.display().to_string())})
    }

    fn pick(&self, app: &AppHandle) -> Response {
        // A cancelled pick names no folder, so nothing starts.
        match crate::video_packs::picker::choose(app, false) {
            Ok(cwd) => Response::json(&json!({"cwd": cwd.map(|cwd| cwd.display().to_string())})),
            Err(error) => Response::error(500, &error),
        }
    }

    fn start(&self, payload: &Value) -> Response {
        let provider = payload["provider"].as_str().unwrap_or_default();
        if !PROVIDERS.contains(&provider) {
            return Response::error(400, "未知的 CLI");
        }
        let account =
            match account::requested(payload).and_then(|id| account::resolve(provider, id)) {
                Ok(account) => account,
                Err(error) => return Response::error(400, &error),
            };
        let cwd = PathBuf::from(payload["cwd"].as_str().unwrap_or_default());
        self.launch(Start {
            provider,
            cwd,
            size: launch_size(payload["cols"].as_u64(), payload["rows"].as_u64()),
            resume: None,
            workspaces: Vec::new(),
            light: payload["light"].as_bool().unwrap_or(false),
            account,
            clean: false,
            bot: None,
        })
    }

    pub(crate) fn start_bot(
        &self,
        root: &Path,
        bot_id: &str,
        cols: Option<u64>,
        rows: Option<u64>,
        light: bool,
    ) -> Response {
        let bot = match crate::bots::store::find_bot(root, bot_id) {
            Ok(bot) => bot,
            Err(err) => return Response::error(err.status, &err.message),
        };
        let provider = bot.provider.as_str();
        if cfg!(windows) && provider == "antigravity" {
            return Response::error(400, "Windows 暂不支持 Antigravity 干净账号");
        }
        let accounts = match crate::accounts::read(root) {
            Ok(list) => list,
            Err(err) => return Response::error(409, &err),
        };
        let Some(clean_account) = accounts.into_iter().find(|account| {
            account.id == bot.account
                && account.provider == provider
                && account.kind == crate::accounts::Kind::Clean
        }) else {
            return Response::error(409, "Bot 绑定的干净账号不存在或已被移除");
        };
        if !clean_account.dir.is_dir() {
            return Response::error(409, "干净账号目录不存在");
        }
        let home = dirs::home_dir().unwrap_or_default();
        let cwd = crate::bots::store::bot_dir(&home, &bot);
        if !cwd.is_absolute() || !cwd.is_dir() {
            return Response::error(400, "Bot 目录不存在");
        }
        self.launch_in_root(
            root,
            Start {
                provider,
                cwd,
                size: launch_size(cols, rows),
                resume: None,
                workspaces: Vec::new(),
                light,
                account: Some(Active {
                    id: clean_account.id,
                    label: clean_account.label,
                    dir: clean_account.dir,
                }),
                clean: true,
                bot: Some((root.to_path_buf(), bot_id.to_owned())),
            },
            &[],
            &[],
        )
    }

    fn handover(&self, payload: &Value) -> Response {
        if crate::PREVIEW {
            return Response::error(403, "预览版不能转交工作区");
        }
        self.handover_in(
            &crate::data_files::data_root(),
            payload,
            |provider| {
                installed_path(provider).is_some_and(|path| has_terminal_ui(provider, &path))
            },
            |start, args, env| self.launch_with_extra(start, args, env),
        )
    }

    fn handover_in(
        &self,
        root: &Path,
        payload: &Value,
        available: impl FnOnce(&str) -> bool,
        launch: impl FnOnce(Start<'_>, &[String], &[(&str, &str)]) -> Response,
    ) -> Response {
        let Some(workspace) = payload["workspace"]
            .as_str()
            .filter(|id| crate::data_files::valid_id(id))
        else {
            return Response::error(400, "需要有效的工作区 ID");
        };
        let provider = payload["provider"].as_str().unwrap_or_default();
        if !matches!(provider, "claude" | "codex") {
            return Response::error(400, "这个 CLI 暂不支持自动接手");
        }
        let account = match account::requested(payload)
            .and_then(|id| account::resolve_in(root, provider, id))
        {
            Ok(account) => account,
            Err(error) => return Response::error(400, &error),
        };
        let Some((host, key, file)) = links::chat(root, workspace) else {
            return Response::error(404, "找不到这段聊天的记录");
        };
        let owner = links::owner_account(root, workspace);
        let source_account = match account::resolve_in(root, &host, owner.as_deref()) {
            Ok(account) => account,
            Err(error) => {
                return Response::error(
                    409,
                    account::chat_refusal(&error, "这段聊天的账号已被移除"),
                );
            }
        };
        let home = source_account.as_ref().map(|account| account.dir.as_path());
        let Some((id, record)) =
            crate::data::boss_app::desktop_session(&host, &key, file.as_deref(), home)
        else {
            return Response::error(409, "找不到桌面端聊天的会话记录");
        };
        let Some(cwd) = crate::data::boss_app::session_cwd_of(&host, &record, &id)
            .filter(|path| path.is_absolute() && path.is_dir())
        else {
            return Response::error(409, "会话的文件夹不存在或无法确定");
        };
        if !available(provider) {
            return Response::error(400, "这个 CLI 没有安装或没有终端界面");
        }
        let marked = crate::manage::handover(root, workspace);
        if marked["status"] != "waiting" {
            return Response::error(409, marked["message"].as_str().unwrap_or("转交失败"));
        }
        let prompt = format!("接手工作区 {workspace}");
        let args = vec![prompt];
        let reply = launch(
            Start {
                provider,
                cwd,
                size: launch_size(payload["cols"].as_u64(), payload["rows"].as_u64()),
                resume: None,
                workspaces: Vec::new(),
                light: payload["light"].as_bool().unwrap_or(false),
                account,
                clean: false,
                bot: None,
            },
            &args,
            &[],
        );
        if reply.status != 200 {
            let error: Value = serde_json::from_slice(&reply.body).unwrap_or_default();
            let detail = error["error"].as_str().unwrap_or("启动终端失败");
            return Response::error(reply.status, &format!("工作区已标为待接手，但{detail}"));
        }
        reply
    }

    /// Starts an ended terminal's CLI again in its folder, in its place: continuing the chat it
    /// was the boss of when its CLI can, else afresh as a new agent.
    fn restart(&self, id: Option<u64>, attach: &Attach) -> Response {
        let (provider, cwd, workspaces, account, bot) = {
            let state = self.lock();
            let Some(running) = state.open.iter().find(|running| Some(running.id) == id) else {
                return Response::error(404, "找不到这个终端");
            };
            if running.session.exit().is_none() {
                return Response::error(409, "终端还在运行");
            }
            (
                running.provider.clone(),
                running.cwd.clone(),
                running.workspaces.clone(),
                running.account.clone(),
                running.bot.clone(),
            )
        };
        let reply = if let Some((bot_root, bot_id)) = bot {
            self.start_bot(
                &bot_root,
                &bot_id,
                Some(u64::from(attach.size.0)),
                Some(u64::from(attach.size.1)),
                attach.light,
            )
        } else {
            let resume = workspaces
                .last()
                .filter(|_| session::resumes(&provider))
                .map(|workspace| self.continuable_chat(workspace, &provider, account.as_ref()))
                .transpose();
            let resume = match resume {
                Ok(resume) => resume,
                Err(refusal) => return refusal,
            };
            if let Some(chat) = &resume
                && let Some(refusal) = self.unless_elsewhere(&chat.key, attach)
            {
                return refusal;
            }
            // Continuing keeps the workspaces it was the boss of; a fresh start is a new agent.
            let kept = if resume.is_some() {
                workspaces
            } else {
                Vec::new()
            };
            self.launch(Start {
                provider: &provider,
                cwd,
                size: attach.size,
                resume: resume.as_ref().map(|chat| chat.id.as_str()),
                workspaces: kept,
                light: attach.light,
                account,
                clean: false,
                bot: None,
            })
        };
        if reply.status == 200 {
            let mut state = self.lock();
            let mut removed = Vec::new();
            let mut kept = Vec::with_capacity(state.open.len());
            for running in state.open.drain(..) {
                if Some(running.id) == id {
                    removed.push(running);
                } else {
                    kept.push(running);
                }
            }
            state.open = kept;
            drop(state);
            drop(removed);
        }
        reply
    }

    /// Continues the chat of a workspace that has no terminal here, in the folder it ran in. A
    /// chat already open in a terminal here is not started twice, and one open elsewhere is
    /// continued only once the page has confirmed it.
    fn resume(&self, workspace: &str, attach: &Attach) -> Response {
        {
            let state = self.lock();
            let open = state.open.iter().find(|running| {
                running.session.exit().is_none()
                    && running.workspaces.last().map(String::as_str) == Some(workspace)
            });
            if let Some(running) = open {
                return Response::json(
                    &json!({"session": running.describe(&crate::data_files::data_root())}),
                );
            }
        }
        let root = crate::data_files::data_root();
        let Some((host, _, _)) = links::chat(&root, workspace) else {
            return Response::error(404, "找不到这段聊天的记录");
        };
        // A chat goes on as the account that began it; a removed account cannot be stood in for.
        let owner = links::owner_account(&crate::data_files::data_root(), workspace);
        let account = match account::resolve(&host, owner.as_deref()) {
            Ok(account) => account,
            Err(error) => {
                let refusal = account::chat_refusal(&error, "这段聊天的账号已被移除，无法续接");
                return Response::error(409, refusal);
            }
        };
        let chat = match self.continuable_chat(workspace, &host, account.as_ref()) {
            Ok(found) => found,
            Err(refusal) => return refusal,
        };
        let Some(cwd) = crate::data::boss_app::session_cwd_of(&host, &chat.record, &chat.id) else {
            return Response::error(409, "会话记录里没有它的文件夹");
        };
        if let Some(refusal) = self.unless_elsewhere(&chat.key, attach) {
            return refusal;
        }
        let reply = self.launch(Start {
            provider: &host,
            cwd,
            size: attach.size,
            resume: Some(&chat.id),
            workspaces: vec![workspace.to_owned()],
            light: attach.light,
            account,
            clean: false,
            bot: None,
        });
        if reply.status == 200 {
            // An ended terminal of this chat gives way to the new one.
            let mut state = self.lock();
            let latest = state.started;
            let mut removed = Vec::new();
            let mut kept = Vec::with_capacity(state.open.len());
            for running in state.open.drain(..) {
                if running.id == latest
                    || running.workspaces.last().map(String::as_str) != Some(workspace)
                {
                    kept.push(running);
                } else {
                    removed.push(running);
                }
            }
            state.open = kept;
            drop(state);
            drop(removed);
        }
        reply
    }

    /// The conflict answer when the chat of boss `key` is open outside this App's terminals and
    /// the page has not confirmed continuing it anyway.
    fn unless_elsewhere(&self, key: &str, attach: &Attach) -> Option<Response> {
        if attach.confirm {
            return None;
        }
        let root = crate::data_files::data_root();
        Self::refuse_elsewhere(elsewhere::find(&root, key, &self.live_pids())?)
    }

    fn refuse_elsewhere(found: elsewhere::Elsewhere) -> Option<Response> {
        let place = found.app.as_deref().unwrap_or("别的程序");
        let state = if found.paused {
            "已暂停"
        } else {
            "运行中"
        };
        let mut reply = Response::json(&json!({
            "error": format!("这段聊天正在{place}里打开（{state}）"),
            "elsewhere": {"app": found.app, "paused": found.paused},
        }));
        reply.status = 409;
        Some(reply)
    }

    fn launch(&self, start: Start) -> Response {
        self.launch_with_extra(start, &[], &[])
    }

    fn launch_with_extra(
        &self,
        start: Start,
        extra_args: &[String],
        extra_env: &[(&str, &str)],
    ) -> Response {
        self.launch_in_root(
            &crate::data_files::data_root(),
            start,
            extra_args,
            extra_env,
        )
    }

    fn launch_in_root(
        &self,
        root: &Path,
        start: Start,
        extra_args: &[String],
        extra_env: &[(&str, &str)],
    ) -> Response {
        let Start {
            provider,
            cwd,
            size: (cols, rows),
            resume,
            workspaces,
            light,
            account,
            clean,
            bot,
        } = start;
        let Some(program) = installed_path(provider) else {
            return Response::error(400, "这个 CLI 没有安装");
        };
        if !has_terminal_ui(provider, &program) {
            return Response::error(400, "这个 CLI 没有终端界面");
        }
        if !cwd.is_absolute() || !cwd.is_dir() {
            return Response::error(400, "文件夹不存在");
        }
        let id = {
            let mut state = self.lock();
            state.started += 1;
            state.started
        };
        // Claude and Grok take the ID of a new chat up front, which is how their session record
        // is found before the chat has a workspace; it names nothing else.
        let chosen = (matches!(provider, "claude" | "grok") && resume.is_none())
            .then(session::fresh_session_id);
        let mut theme = theme::for_cli(provider, light);
        match provider {
            "antigravity" => theme.env.push(("AGY_CLI_OSC7501", "on")),
            "pi" => theme.env.push(("PI_PROGRAM_STATUS", "1")),
            _ => {}
        }
        let (launch_program, launch_args) = {
            let mut args = session::cli_args(provider, resume, chosen.as_deref());
            args.extend(extra_args.iter().cloned());
            args.extend(theme.args);
            (program, args)
        };
        let mut env: Vec<(String, String)> = theme
            .env
            .into_iter()
            .chain(extra_env.iter().copied())
            .map(|(k, v)| (k.to_owned(), v.to_owned()))
            .collect();
        let (launch_program, launch_args) = match &account {
            Some(account) if clean => {
                let (program, args, more) =
                    account::bot_launch(provider, &account.dir, launch_program, launch_args);
                env.extend(more);
                (program, args)
            }
            Some(account) => {
                let (program, args, more) =
                    account::launch_as(account, launch_program, launch_args);
                env.extend(more);
                (program, args)
            }
            None => (launch_program, launch_args),
        };
        let launch = Launch {
            program: launch_program,
            args: launch_args,
            env,
            cwd: cwd.clone(),
            cols,
            rows,
        };
        let session = match Session::spawn(&launch) {
            Ok(session) => session,
            Err(error) => return Response::error(500, &error),
        };
        let mut state = self.lock();
        if !clean {
            state.cwd = Some(cwd.clone());
        }
        state.links_checked = None;
        let running = Running {
            id,
            provider: provider.to_owned(),
            cwd,
            session,
            workspaces,
            native: resume.map(str::to_owned).or(chosen),
            title_located: false,
            title_searched: None,
            started: SystemTime::now(),
            pending: 0,
            account,
            bot,
        };
        let described = running.describe(root);
        state.open.push(running);
        Response::json(&json!({"session": described}))
    }

    fn session(&self, id: Option<u64>) -> Option<Arc<Session>> {
        let state = self.lock();
        let found = state
            .open
            .iter()
            .find(|running| Some(running.id) == id)
            .map(|running| running.session.clone());
        found.or_else(|| {
            let login = state.logins.iter().find(|login| Some(login.id) == id)?;
            Some(login.session.clone())
        })
    }

    fn with_session(
        &self,
        id: Option<u64>,
        act: impl FnOnce(&Session) -> Result<(), String>,
    ) -> Response {
        let Some(session) = self.session(id) else {
            return Response::error(404, "找不到这个终端");
        };
        match act(&session) {
            Ok(()) => Response::json(&json!({"ok": true})),
            Err(error) => Response::error(500, &error),
        }
    }

    /// Output after `from`; the bytes go as they are, with their place in the headers.
    fn output(&self, id: Option<u64>, from: Option<u64>, view: Option<&str>) -> Response {
        let Some(session) = self.session(id) else {
            return Response::error(404, "找不到这个终端");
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

/// A boss chat that can be continued: its CLI's own ID, its session record and its boss key.
struct Chat {
    id: String,
    record: PathBuf,
    key: String,
}

impl Terminals {
    /// The chat of a workspace to continue in a terminal of its own.
    fn continuable_chat(
        &self,
        workspace: &str,
        provider: &str,
        account: Option<&Active>,
    ) -> Result<Chat, Response> {
        let root = crate::data_files::data_root();
        chat_session_in(&root, workspace, provider, account)
            .map_err(|error| Response::error(409, error))
    }
}

/// The native ID and session record of a workspace's boss chat, when its CLI is `provider` and
/// can continue it. A chat of a named account is looked for in that account's folder.
fn chat_session_in(
    root: &Path,
    workspace: &str,
    provider: &str,
    account: Option<&Active>,
) -> Result<Chat, &'static str> {
    if !session::resumes(provider) {
        return Err("这个 CLI 还不能在 App 里续接");
    }
    let (host, key, file) = links::chat(root, workspace).ok_or("找不到这段聊天的记录")?;
    if host != provider {
        return Err("这段聊天不是这个 CLI 的");
    }
    let home = account.map(|account| account.dir.as_path());
    let (id, record) = crate::data::boss_app::native_session_as(&host, &key, file.as_deref(), home)
        .ok_or("找不到这段聊天的会话记录")?;
    if crate::data::boss_app::desktop_session(&host, &key, Some(&record), home).is_some() {
        return Err("桌面端聊天不能在这里续接，请转交到终端");
    }
    Ok(Chat { id, record, key })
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

/// The CLIs detection found on this machine, in the App's usual order.
/// Whether the installed CLI has an interactive terminal UI to run. DeepSeek Harness ships only
/// its ACP, headless, SDK and web profiles (and the Desktop app's own). ZCode's Desktop app bundles
/// its CLI without the TUI package, so only a separately installed `zcode` command opens one.
fn has_terminal_ui(provider: &str, program: &Path) -> bool {
    match provider {
        "deepseek" => false,
        "zcode" => !program.ends_with("Contents/Resources/glm/zcode.cjs"),
        _ => true,
    }
}

fn installed() -> Value {
    let detected = crate::detect::detected(false, crate::members::codex_source);
    let accounts = crate::accounts::named(&crate::data_files::data_root()).unwrap_or_default();
    let clis: Vec<Value> = PROVIDERS
        .iter()
        .filter(|provider| detected[**provider]["installed"] == true)
        .filter(|provider| {
            detected[**provider]["path"]
                .as_str()
                .is_some_and(|path| has_terminal_ui(provider, Path::new(path)))
        })
        .map(|provider| {
            // Only a CLI with named accounts offers a choice; the default account is no entry.
            let named: Vec<Value> = accounts
                .iter()
                .filter(|_| *provider == crate::accounts::PROVIDER)
                .map(|account| json!({"id": account.id, "label": account.label}))
                .collect();
            json!({"provider": provider, "accounts": named})
        })
        .collect();
    json!({"clis": clis})
}

/// Whether a terminal of this account still runs here: an agent, or its sign-in.
pub(crate) fn account_in_use(app: &AppHandle, id: &str) -> bool {
    let state = app.state::<Terminals>();
    let state = state.lock();
    state.open.iter().any(|running| {
        running.session.exit().is_none()
            && running
                .account
                .as_ref()
                .is_some_and(|account| account.id == id)
    }) || state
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

fn installed_path(provider: &str) -> Option<PathBuf> {
    let detected = crate::detect::detected(false, crate::members::codex_source);
    detected[provider]["installed"]
        .as_bool()
        .filter(|installed| *installed)
        .and(detected[provider]["path"].as_str())
        .map(PathBuf::from)
}
