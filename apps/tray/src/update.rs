//! In-app updates of the tray itself, and a one-click upgrade of the local AgentNave service
//! installed by `uv` when it is older than the tray. One confirmed click covers both (ADR-0014,
//! revised): the new app is downloaded, the service is upgraded to its version, and only then is
//! the app installed and restarted; a failed service upgrade leaves the app as it was.

mod guard;
mod service;
pub(crate) use guard::{Blocker, blocking_message as new_work_blocked};
pub(crate) use service::*;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Mutex;
use std::thread;
use std::time::{Duration, Instant, SystemTime};

use crate::tool_dirs::ToolDirs;
use serde_json::{Map, Value, json};
use tauri::menu::MenuItem;
use tauri::{AppHandle, Manager, Wry};
use tauri_plugin_updater::{Update, UpdaterExt};

mod cleanup;
pub(crate) use cleanup::prune;
#[cfg(target_os = "macos")]
pub(crate) mod local;

pub const VERSION: &str = env!("CARGO_PKG_VERSION");
pub const INSTALL_VERSION: &str = env!("AGENTNAVE_INSTALL_VERSION");
/// Automatic checks run at start and then every four hours by default; the menu can check at any time.
pub const EVERY: Duration = Duration::from_secs(4 * 60 * 60);
/// How often the App looks whether an automatic check is due. A sleeping thread does not count
/// the hours the computer is asleep, so elapsed time is measured on the wall clock.
pub const POLL: Duration = Duration::from_secs(10 * 60);
/// An automatic check that got no answer (offline at login, say) is tried again this soon.
const RETRY: Duration = POLL;
const REPOSITORY: &str = "https://github.com/TimWongUp/agentnave.git";
/// Where the notes of releases older than those in the manifest are.
const RELEASES: &str = "https://github.com/TimWongUp/agentnave/releases";
/// How long the panel keeps saying the service was upgraded.
const UPGRADED_NOTE: Duration = Duration::from_secs(10 * 60);
/// The version an update installed, read once by its first start to say so.
const UPDATED_MARKER: &str = "updated-to";
/// How long `POST /app/update/check` waits for a check started elsewhere.
/// The waiter may return while a check is still running, including when an override adds a source.
const CHECK_WAIT: Duration = Duration::from_secs(120);
/// Bounds the update check request.
const CHECK_TIMEOUT: Duration = Duration::from_secs(30);
/// The updater sets no limit of its own, and the update dialog cannot be closed while it runs.
const DOWNLOAD_TIMEOUT: Duration = Duration::from_secs(30 * 60);
/// The dependency index used for the retry that follows a failed direct install. PyPI is slow or
/// unreachable from mainland China, where the first install is otherwise impossible.
const MIRROR_INDEX: &str = "https://pypi.tuna.tsinghua.edu.cn/simple";

/// `uv tool install` fetches from GitHub without a limit of its own.
const SERVICE_TIMEOUT: Duration = Duration::from_secs(10 * 60);
/// Long enough to read the last step before the window goes away.
const RESTART_NOTE: Duration = Duration::from_secs(1);
const EMBEDDED_WHEEL: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/agentnave.whl"));

#[derive(Clone, Default, PartialEq)]
enum Phase {
    #[default]
    Idle,
    Checking,
    Latest,
    Available(String),
    Installing(String),
    Failed(String),
}

#[derive(Clone, Default)]
enum Upgrade {
    #[default]
    Idle,
    Running,
    Installing,
    Done(Instant),
    Failed(String),
}

/// The app update and the service upgrade share one lock, so every entry checks and claims
/// both at once: an app install never overlaps a service upgrade.
#[derive(Default)]
struct State {
    uninstalling: bool,
    phase: Phase,
    pending: Option<Update>,
    upgrade: Upgrade,
    /// What changed in each release between this app and the one found, newest first.
    notes: Value,
    /// Which part of an install runs or, after a failure, failed: "download", "service", "app"
    /// or "restart".
    step: Option<&'static str>,
    /// When the running step or service upgrade started.
    started: Option<Instant>,
    /// Bytes of the app update downloaded, and its size when the server tells.
    download: (u64, Option<u64>),
    /// The version the last restart updated to, and when this app started.
    updated: Option<(String, Instant)>,
    /// Unsettled work blocking the last app update attempt.
    blockers: Vec<Blocker>,
    /// Unsettled work blocking the last service-only upgrade attempt.
    upgrade_blockers: Vec<Blocker>,
}

impl State {
    fn installing(&self) -> bool {
        matches!(self.phase, Phase::Installing(_))
    }

    fn busy(&self) -> bool {
        matches!(self.phase, Phase::Checking | Phase::Installing(_))
            || matches!(self.upgrade, Upgrade::Running | Upgrade::Installing)
    }

    fn enter(&mut self, step: &'static str) {
        self.step = Some(step);
        self.started = Some(Instant::now());
    }
}

/// What a click on "更新并重启" or "全部更新" may start.
enum Claim {
    Install(Box<Update>),
    Upgrade,
    Busy,
    Nothing,
}

pub struct Updates {
    item: MenuItem<Wry>,
    state: Mutex<State>,
    checked: Mutex<Option<SystemTime>>,
    /// The last check that got an answer, found update or not.
    answered: Mutex<Option<SystemTime>>,
}

impl Updates {
    pub fn new(item: MenuItem<Wry>) -> Self {
        Self {
            item,
            state: Mutex::new(State::default()),
            checked: Mutex::new(None),
            answered: Mutex::new(None),
        }
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, State> {
        self.state
            .lock()
            .unwrap_or_else(|poison| poison.into_inner())
    }

    pub(crate) fn begin_uninstall(&self) -> Result<(), String> {
        let mut state = self.lock();
        if state.busy() {
            return Err("正在检查、安装或更新，请结束之后重试".into());
        }
        state.uninstalling = true;
        Ok(())
    }

    pub fn refresh_label(&self) {
        self.label(&self.lock().phase);
    }

    fn label(&self, phase: &Phase) {
        use crate::preferences::general::text;
        let (text, enabled) = match phase {
            Phase::Idle => (text("检查更新…", "Check for Updates…").to_owned(), true),
            Phase::Checking => (
                text("正在检查更新…", "Checking for Updates…").to_owned(),
                false,
            ),
            Phase::Latest => (
                format!("{} v{VERSION}", text("已是最新版本", "Up to date")),
                true,
            ),
            Phase::Available(version) => {
                (format!("{} v{version}…", text("更新到", "Update to")), true)
            }
            Phase::Installing(_) => (text("正在更新…", "Updating…").to_owned(), false),
            Phase::Failed(_) => (
                text("更新失败，点此重试", "Update failed, retry").to_owned(),
                true,
            ),
        };
        let _ = self.item.set_text(text);
        let _ = self.item.set_enabled(enabled);
    }

    fn set(&self, phase: Phase, pending: Option<Update>) {
        self.label(&phase);
        let mut state = self.lock();
        state.phase = phase;
        state.pending = pending;
    }

    /// Mark a check as started, unless one is already checking or installing. A running service
    /// upgrade does not conflict with a check, which installs nothing. A found update stays until
    /// the check ends, so a silent one that fails can keep it.
    fn begin(&self) -> Option<Phase> {
        let mut state = self.lock();
        if state.uninstalling || matches!(state.phase, Phase::Checking | Phase::Installing(_)) {
            return None;
        }
        let before = std::mem::replace(&mut state.phase, Phase::Checking);
        drop(state);
        self.label(&Phase::Checking);
        Some(before)
    }

    /// Decide and claim the requested target in one step; app and service requests never
    /// silently substitute each other. `outdated` is whether the installed service is older.
    fn claim(&self, upgrade: bool, outdated: bool) -> Claim {
        let mut state = self.lock();
        if state.uninstalling || state.busy() {
            return Claim::Busy;
        }
        if !upgrade && let Some(update) = state.pending.take() {
            state.phase = Phase::Installing(update.version.clone());
            state.enter("download");
            state.download = (0, None);
            state.blockers.clear();
            drop(state);
            self.label(&Phase::Installing(update.version.clone()));
            return Claim::Install(Box::new(update));
        }
        if upgrade && outdated {
            state.upgrade = Upgrade::Running;
            state.upgrade_blockers.clear();
            state.started = Some(Instant::now());
            return Claim::Upgrade;
        }
        Claim::Nothing
    }

    /// Mark the service upgrade as running, unless it already is or the app is installing.
    fn claim_upgrade(&self) -> bool {
        let mut state = self.lock();
        if state.uninstalling
            || state.installing()
            || matches!(state.upgrade, Upgrade::Running | Upgrade::Installing)
        {
            return false;
        }
        state.upgrade = Upgrade::Running;
        state.upgrade_blockers.clear();
        state.started = Some(Instant::now());
        true
    }

    fn phase(&self) -> Phase {
        self.lock().phase.clone()
    }
}

/// The manifest every release publishes.
const MANIFEST: &str =
    "https://github.com/TimWongUp/agentnave/releases/latest/download/latest.json";

/// An explicit manifest to use before the mirrors. Advanced overrides only; the default path
/// needs no configuration.
fn update_override() -> Option<tauri::Url> {
    let value = std::env::var("AGENTNAVE_UPDATE_ENDPOINT").ok()?;
    let trimmed = value.trim();
    if trimmed.is_empty() {
        return None;
    }
    tauri::Url::parse(trimmed).ok()
}

/// Manifests to try: an explicit override, then GitHub, then each mirror.
/// The mirror prefix is kept so the installer URL read from that manifest can be rewritten too.
fn update_endpoints() -> Vec<(Option<&'static str>, tauri::Url)> {
    let mut endpoints = Vec::new();
    if let Some(override_url) = update_override() {
        endpoints.push((None, override_url));
    }
    // GitHub first: it is the only source we control, and a mirror answering "no update" must not
    // be able to hide a release. Mirrors only cover machines where GitHub does not answer.
    if let Ok(direct) = tauri::Url::parse(MANIFEST) {
        endpoints.push((None, direct));
    }
    for mirror in crate::proxy::GITHUB_MIRRORS {
        if let Ok(url) = tauri::Url::parse(&format!("{mirror}{MANIFEST}")) {
            endpoints.push((Some(mirror), url));
        }
    }
    endpoints
}

/// Rewrite an installer URL through the mirror that served its manifest.
fn proxied(prefix: &str, url: &tauri::Url) -> Option<tauri::Url> {
    tauri::Url::parse(&format!("{prefix}{url}")).ok()
}

async fn check_across_endpoints(
    app: &AppHandle,
) -> Result<Option<tauri_plugin_updater::Update>, String> {
    let mut last_error: Option<String> = None;
    for (prefix, endpoint) in update_endpoints() {
        let mut builder = app.updater_builder().timeout(CHECK_TIMEOUT);
        if let Some(proxy) = updater_proxy(app) {
            builder = builder.proxy(proxy);
        }
        let Ok(builder) = builder.endpoints(vec![endpoint]) else {
            continue;
        };
        let built = builder.build();
        match built {
            Ok(updater) => match updater.check().await {
                Ok(Some(mut update)) => {
                    // The manifest travels through the mirror, but the installer it names is still
                    // a GitHub URL, so route that through the same prefix.
                    if let Some(prefix) = prefix
                        && let Some(url) = proxied(prefix, &update.download_url)
                    {
                        update.download_url = url;
                    }
                    return Ok(Some(update));
                }
                Ok(None) => return Ok(None),
                // Keep the first failure: it is usually the source the user configured, and the
                // later ones only say "this mirror is unreachable too".
                Err(error) => last_error = last_error.or(Some(error.to_string())),
            },
            Err(error) => last_error = last_error.or(Some(error.to_string())),
        }
    }
    Err(last_error.unwrap_or_else(|| "没有可用的更新源".into()))
}

async fn finish_check(app: AppHandle, manual: bool, before: Phase) {
    // A panic in the network task must not strand the state in Checking.
    let network = app.clone();
    let found =
        match tauri::async_runtime::spawn(async move { check_across_endpoints(&network).await })
            .await
        {
            Ok(result) => result,
            Err(error) => Err(format!("检查更新异常：{error}")),
        };
    let updates = app.state::<Updates>();
    // A failed silent check still counts as an attempt, so the automatic check waits `RETRY`
    // before trying again instead of every round.
    let now = SystemTime::now();
    *updates.checked.lock().unwrap() = Some(now);
    if found.is_ok() {
        *updates.answered.lock().unwrap() = Some(now);
    }
    match found {
        Ok(Some(update)) => {
            let current = app.package_info().version.to_string();
            let notes = release_notes(update.body.as_deref(), &current, &update.version);
            updates.set(Phase::Available(update.version.clone()), Some(update));
            let mut state = updates.lock();
            state.notes = notes;
            state.step = None;
        }
        Ok(None) => {
            updates.set(Phase::Latest, None);
            updates.lock().step = None;
        }
        Err(error) if manual => {
            updates.set(Phase::Failed(brief(&error.to_string())), None);
            updates.lock().step = None;
        }
        Err(_) => {
            let found = updates.lock().pending.take();
            let phase = if found.is_some() || matches!(before, Phase::Failed(_) | Phase::Latest) {
                before
            } else {
                Phase::Idle
            };
            updates.set(phase, found);
        }
    }
}

/// Look for a newer release. Automatic checks stay silent when offline or before any release
/// carries an update manifest; a check from the menu reports the failure.
pub fn check(app: &AppHandle, manual: bool) {
    if crate::DOGFOOD.is_some() {
        return;
    }
    let Some(before) = app.state::<Updates>().begin() else {
        return;
    };
    tauri::async_runtime::spawn(finish_check(app.clone(), manual, before));
}

/// The check the App runs by itself at start and then at the interval the setting names,
/// skipped while the setting is off. The loop calls this every `POLL` and keeps going, so a
/// changed setting applies with the next round.
pub fn auto_check(app: &AppHandle) {
    if crate::DOGFOOD.is_some() {
        return;
    }
    let preferences = crate::preferences::read(&crate::preferences::dir()).unwrap_or_default();
    let Some(every) = automatic_check_interval(&preferences) else {
        return;
    };
    let updates = app.state::<Updates>();
    let checked = *updates.checked.lock().unwrap();
    let answered = *updates.answered.lock().unwrap();
    if check_due(checked, answered, every, SystemTime::now()) {
        check(app, false);
    }
}

/// Whether an automatic check should run now: `every` after the last check that got an answer,
/// and `RETRY` after one that did not. A clock set back counts as due.
fn check_due(
    checked: Option<SystemTime>,
    answered: Option<SystemTime>,
    every: Duration,
    now: SystemTime,
) -> bool {
    let over = |at: Option<SystemTime>, limit: Duration| {
        at.is_none_or(|at| {
            now.duration_since(at)
                .map_or(true, |passed| passed >= limit)
        })
    };
    over(answered, every) && over(checked, RETRY)
}

/// How often the automatic check runs, or `None` while the App setting is off. No file, no
/// section or a value this build cannot read defaults to every four hours.
fn automatic_check_interval(preferences: &Map<String, Value>) -> Option<Duration> {
    let updates = preferences.get("updates");
    if updates.and_then(|updates| updates.get("auto_check")) == Some(&Value::Bool(false)) {
        return None;
    }
    let hours = updates
        .and_then(|updates| updates.get("check_hours"))
        .and_then(Value::as_u64)
        .filter(|hours| matches!(hours, 4 | 12 | 24));
    Some(hours.map_or(EVERY, |hours| Duration::from_secs(hours * 60 * 60)))
}

/// `POST /app/update/check`: check now and answer with the result. The service version is
/// read again by every status. `manual=false` (`?quiet=1`, the settings page opening) fails
/// silently like the automatic checks.
pub fn check_now(app: &AppHandle, manual: bool) -> Value {
    if crate::DOGFOOD.is_some() {
        return status(app);
    }
    match app.state::<Updates>().begin() {
        Some(before) => tauri::async_runtime::block_on(finish_check(app.clone(), manual, before)),
        None => {
            let started = Instant::now();
            while app.state::<Updates>().phase() == Phase::Checking
                && started.elapsed() < CHECK_WAIT
            {
                thread::sleep(Duration::from_millis(200));
            }
        }
    }
    status(app)
}

/// Install the cached app update, or only upgrade the service with `?service=1`.
/// The receipt distinguishes a new start (including a fast failure) from an old status.
pub fn apply(app: &AppHandle, service_only: bool) -> Value {
    if crate::DOGFOOD.is_some() {
        let mut value = status(app);
        value["started"] = json!(false);
        return value;
    }
    let outdated = service_for_app(app).is_object();
    let started = match app.state::<Updates>().claim(service_only, outdated) {
        Claim::Install(update) => {
            install(app, *update);
            true
        }
        Claim::Upgrade => {
            let app = app.clone();
            thread::spawn(move || finish_upgrade(&app));
            true
        }
        Claim::Busy | Claim::Nothing => false,
    };
    let mut value = status(app);
    value["started"] = json!(started);
    value
}

/// At start: note the version an update installed and align the service with the App.
pub fn resume(app: &AppHandle) {
    let data_root = app.state::<crate::Tray>().reader.root().to_path_buf();
    let active_svc = app
        .path()
        .app_data_dir()
        .ok()
        .and_then(|data| active_version(&data));
    guard::reconcile_on_startup(&data_root, INSTALL_VERSION, active_svc.as_deref());
    let Some(dir) = marker_dir(app) else {
        return;
    };
    if let Some(version) = take_updated(&dir) {
        app.state::<Updates>().lock().updated = Some((version, Instant::now()));
    }
    if service_for_app(app).is_object() {
        upgrade_service(app);
    }
}

/// After the first host detection: a machine without any service installs the one bundled
/// with this build, so a new user does not have to find the install button first.
pub fn install_missing(app: &AppHandle) {
    let Some(dirs) = service_dirs(app) else {
        return;
    };
    let installed = app
        .path()
        .app_data_dir()
        .ok()
        .and_then(|data| active_version(&data))
        .or_else(|| installed_version(&dirs.tools.join("agentnave")));
    if installed.is_none() {
        install_service_now(app);
    }
}

fn marker_dir(app: &AppHandle) -> Option<PathBuf> {
    app.path().app_data_dir().ok()
}

fn write_updated(dir: &Path, version: &str) -> std::io::Result<()> {
    fs::create_dir_all(dir)?;
    fs::write(dir.join(UPDATED_MARKER), version)
}

/// The version the last update installed, once.
fn take_updated(dir: &Path) -> Option<String> {
    let path = dir.join(UPDATED_MARKER);
    let version = fs::read_to_string(&path).ok()?;
    let _ = fs::remove_file(path);
    Some(version.trim().to_owned()).filter(|version| !version.is_empty())
}

fn brief(text: &str) -> String {
    text.chars().take(200).collect()
}

/// Download the new app, upgrade the service to its version, then install and restart. A failed
/// download or service upgrade changes nothing; the service upgrade is skipped when it is not
/// uv-installed or already new enough. A failure keeps the update, so a retry needs no new check.
fn install(app: &AppHandle, mut update: Update) {
    if crate::DOGFOOD.is_some() {
        return;
    }
    let app = app.clone();
    update.timeout = Some(DOWNLOAD_TIMEOUT);
    tauri::async_runtime::spawn(async move {
        let updates = app.state::<Updates>();
        let data_root = app.state::<crate::Tray>().reader.root().to_path_buf();
        let version = update.version.clone();
        let (guard_state, was_upgraded) =
            match guard::enter_preflight(&data_root, &version, INSTALL_VERSION) {
                Ok(entry) => entry,
                Err(error) => {
                    updates.set(Phase::Failed(error), Some(update));
                    return;
                }
            };
        let pre_app = app.clone();
        let pre_root = data_root.clone();
        let blockers = tauri::async_runtime::spawn_blocking(move || {
            guard::preflight(&pre_app, &pre_root, guard_state.started_ms)
        })
        .await
        .unwrap_or_default();
        if !blockers.is_empty() {
            if !was_upgraded {
                guard::clear(&data_root);
            }
            let summary = guard::blockers_summary(&blockers);
            {
                let mut state = updates.lock();
                state.blockers = blockers;
                state.step = None;
            }
            updates.set(Phase::Failed(summary), Some(update));
            return;
        }
        let mut service_replaced = was_upgraded;
        let last_touch = Mutex::new(Instant::now());
        let outcome: Result<(), (String, Vec<Blocker>, bool)> = async {
            let touch_root = data_root.clone();
            let bytes = update
                .download(
                    |chunk, total| {
                        let mut state = updates.lock();
                        state.download = (state.download.0 + chunk as u64, total);
                        drop(state);
                        let mut last = last_touch.lock().unwrap_or_else(|p| p.into_inner());
                        if last.elapsed() >= Duration::from_secs(15) {
                            *last = Instant::now();
                            guard::touch(&touch_root);
                        }
                    },
                    || {},
                )
                .await
                .map_err(|error| {
                    (
                        format!(
                            "下载失败，App 和本机服务都没有改动：{}",
                            brief(&error.to_string())
                        ),
                        Vec::new(),
                        false,
                    )
                })?;
            guard::touch(&data_root);
            updates.lock().enter("service");
            let recheck_app = app.clone();
            let recheck_root = data_root.clone();
            let late_blockers = tauri::async_runtime::spawn_blocking(move || {
                guard::preflight(&recheck_app, &recheck_root, guard_state.started_ms)
            })
            .await
            .unwrap_or_default();
            if !late_blockers.is_empty() {
                return Err((guard::blockers_summary(&late_blockers), late_blockers, true));
            }
            let service = app.clone();
            let target = version.clone();
            let archive = bytes.clone();
            tauri::async_runtime::spawn_blocking(move || {
                upgrade_service_to(&service, &target, Some(&archive))
            })
            .await
            .map_err(|error| (error.to_string(), Vec::new(), false))?
            .map_err(|error| {
                (
                    format!("本机服务升级失败，App 未更新：{error}"),
                    Vec::new(),
                    false,
                )
            })?;
            service_replaced = true;
            let _ = guard::mark_service_upgraded(&data_root, &version, INSTALL_VERSION);
            updates.lock().enter("app");
            update.install(bytes).map_err(|error| {
                (
                    format!(
                        "安装 App 失败（本机服务已升级到新版，已暂停新工作），可直接重试：{}",
                        brief(&error.to_string())
                    ),
                    Vec::new(),
                    true,
                )
            })
        }
        .await;
        match outcome {
            Ok(()) => {
                if let Some(dir) = marker_dir(&app) {
                    let _ = write_updated(&dir, &version);
                }
                updates.lock().enter("restart");
                thread::sleep(RESTART_NOTE);
                relaunch(&app);
            }
            Err((error, blockers, keep_pending)) => {
                if !service_replaced {
                    guard::clear(&data_root);
                }
                updates.lock().blockers = blockers;
                updates.set(Phase::Failed(error), keep_pending.then_some(update));
            }
        }
    });
}

/// Start the updated app once this process is gone. Tauri's restart opens the new instance while
/// this one still runs, and the Dock gives that second instance its own tile instead of the one
/// kept in the Dock; a detached shell waits for this process to exit, then opens the app.
#[cfg(target_os = "macos")]
fn relaunch(app: &AppHandle) {
    use std::os::unix::process::CommandExt;
    use std::process::Stdio;

    let env = app.env();
    let found = tauri::process::current_binary(&env)
        .ok()
        .and_then(|binary| {
            let contents = binary.parent()?.parent()?;
            let bundle = (contents.file_name()? == "Contents")
                .then(|| contents.parent().map(Path::to_path_buf))??;
            Some((binary, bundle))
        });
    let Some((binary, bundle)) = found else {
        app.restart();
    };
    // Should LaunchServices refuse the bundle, start its executable directly, as Tauri does.
    let mut command = Command::new("/bin/sh");
    command
        .arg("-c")
        .arg(
            r#"pid=$1 bin=$2; shift 2; while kill -0 "$pid" 2>/dev/null; do sleep 0.1; done; /usr/bin/open "$@" && exit; shift 2; exec "$bin" "$@""#,
        )
        .arg("relaunch")
        .arg(std::process::id().to_string())
        .arg(&binary)
        .arg(&bundle)
        .arg("--args")
        .args(env.args_os.iter().skip(1))
        .current_dir(crate::temp_dir::usable())
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .process_group(0);
    crate::temp_dir::strip_child_env(&mut command);
    let spawned = command.spawn();
    match spawned {
        Ok(_) => app.exit(0),
        Err(error) => {
            eprintln!("无法在退出后重新打开 App，改用直接重启：{error}");
            app.restart();
        }
    }
}

#[cfg(not(target_os = "macos"))]
fn relaunch(app: &AppHandle) {
    app.restart();
}

/// Bring a uv-installed service up to `version` before the app that needs it is installed.
fn upgrade_service_to(
    app: &AppHandle,
    version: &str,
    archive: Option<&[u8]>,
) -> Result<(), String> {
    let dirs = service_dirs(app).ok_or("宿主目录检测尚未完成，请稍后重试")?;
    let current = app
        .path()
        .app_data_dir()
        .ok()
        .and_then(|data| active_version(&data))
        .or_else(|| installed_version(&dirs.tools.join("agentnave")));
    let Some(installed) = current else {
        return Ok(());
    };
    if parse(&installed) >= parse(version) {
        return Ok(());
    }
    let uv = find_uv().ok_or("未找到 uv，请先安装 uv 或在终端运行升级命令")?;
    // The same versioned layout as a manual upgrade, or hosts would keep the old active version.
    let target = version_dirs(app, &dirs, version).ok_or("无法定位应用数据目录")?;
    install_service_version(&uv, &target, version, archive)?;
    cleanup::register(&target.tools.join("agentnave"));
    write_active(app, version, &target)?;
    app.state::<crate::Tray>().reader.refresh_hosts();
    Ok(())
}

/// Each release's notes from the update manifest, newer than `current` up to `target`, newest
/// first. The manifest carries `[{"version", "notes"}]` as JSON text; an older one only links to
/// its release page, which is kept as `link`.
fn release_notes(body: Option<&str>, current: &str, target: &str) -> Value {
    let body = body.unwrap_or_default().trim();
    let Ok(Value::Array(entries)) = serde_json::from_str::<Value>(body) else {
        let link = body.starts_with("https://").then_some(body);
        return json!({"items": [], "link": link});
    };
    // The manifest carries the last few releases only; an app older than all of them gets a link
    // for the ones in between.
    let gap = entries.iter().all(|entry| {
        entry["version"]
            .as_str()
            .is_none_or(|version| parse(version) > parse(current))
    });
    let mut items: Vec<Value> = entries
        .into_iter()
        .filter(|entry| {
            entry["version"].as_str().is_some_and(|version| {
                parse(version) > parse(current) && parse(version) <= parse(target)
            }) && entry["notes"].is_string()
        })
        .collect();
    items.sort_by(|a, b| {
        parse(b["version"].as_str().unwrap_or_default())
            .cmp(&parse(a["version"].as_str().unwrap_or_default()))
    });
    json!({"items": items, "link": gap.then_some(RELEASES)})
}

/// What the panel and settings show about versions: the app update, any outdated local
/// service, and when the last check succeeded.
pub fn status(app: &AppHandle) -> Value {
    let updates = app.try_state::<Updates>();
    let (
        phase,
        upgrade,
        notes,
        step,
        download,
        started,
        retry,
        updated,
        blockers,
        upgrade_blockers,
    ) = updates
        .as_ref()
        .map(|updates| {
            let state = updates.lock();
            (
                state.phase.clone(),
                state.upgrade.clone(),
                state.notes.clone(),
                state.step,
                state.download,
                state.started,
                state.pending.as_ref().map(|update| update.version.clone()),
                state
                    .updated
                    .as_ref()
                    .filter(|(_, at)| at.elapsed() < UPGRADED_NOTE)
                    .map(|(version, _)| version.clone()),
                state.blockers.clone(),
                state.upgrade_blockers.clone(),
            )
        })
        .unwrap_or_default();
    let answered = updates
        .as_ref()
        .and_then(|updates| *updates.answered.lock().unwrap());
    let checked = updates.and_then(|updates| *updates.checked.lock().unwrap());
    let running = matches!(phase, Phase::Installing(_))
        || matches!(upgrade, Upgrade::Running | Upgrade::Installing);
    let update = match phase {
        Phase::Idle => Value::Null,
        Phase::Checking => json!({"state": "checking", "version": null, "error": null}),
        Phase::Latest => json!({"state": "none", "version": null, "error": null}),
        Phase::Available(version) => {
            json!({"state": "available", "version": version, "error": null, "notes": notes})
        }
        Phase::Installing(version) => {
            json!({
                "state": "installing", "version": version, "error": null, "step": step,
                "downloaded": download.0, "total": download.1,
            })
        }
        // A version and a step say the install failed there and can be retried as it is.
        Phase::Failed(error) => {
            let mut obj =
                json!({"state": "failed", "version": retry, "error": error, "step": step});
            if !blockers.is_empty() {
                obj["blockers"] = json!(blockers);
            }
            obj
        }
    };
    let guard_status = app
        .try_state::<crate::Tray>()
        .and_then(|tray| guard::read_active(tray.reader.root()))
        .map(|g| g.to_status_value())
        .unwrap_or(Value::Null);
    with_build_status(
        json!({
            "update": update,
            "service": service_state(service_for_app(app), upgrade, &upgrade_blockers),
            "guard": guard_status,
            "last_checked": checked.map(rfc3339),
            // False when the last check, silent ones included, got no answer from any source.
            "check_answered": checked.is_none() || checked == answered,
            "elapsed": started.filter(|_| running).map(|at| at.elapsed().as_secs()),
            "updated": updated,
        }),
        crate::DOGFOOD,
    )
}

fn with_build_status(mut status: Value, dogfood: Option<&str>) -> Value {
    status["version"] = json!(VERSION);
    status["install_version"] = json!(INSTALL_VERSION);
    status["dogfood"] = json!(dogfood);
    if dogfood.is_some() {
        status["update"] = Value::Null;
    }
    status
}

/// The outdated note combined with what a one-click upgrade is doing or did.
fn service_state(mut service: Value, upgrade: Upgrade, blockers: &[Blocker]) -> Value {
    match upgrade {
        Upgrade::Installing => service = json!({"state": "installing", "error": null}),
        Upgrade::Running => {
            let version = service.get("version").cloned().unwrap_or(Value::Null);
            service = json!({"state": "upgrading", "version": version, "error": null});
        }
        Upgrade::Failed(error) => {
            service = json!({"state": "failed", "error": error});
            if !blockers.is_empty() {
                service["blockers"] = json!(blockers);
            }
        }
        Upgrade::Done(at) if service.is_null() && at.elapsed() < UPGRADED_NOTE => {
            service = json!({"state": "done", "version": INSTALL_VERSION, "error": null});
        }
        _ => {}
    }
    service
}

/// UTC `YYYY-MM-DDTHH:MM:SSZ`.
pub(crate) fn rfc3339(at: SystemTime) -> String {
    let seconds = at
        .duration_since(SystemTime::UNIX_EPOCH)
        .map_or(0, |elapsed| elapsed.as_secs());
    // The shared formatter, without its microseconds.
    let iso = crate::time_format::iso(seconds as i64 * 1_000_000);
    format!("{}Z", &iso[..19])
}

/// Install this release's service with uv.
/// Whether this build's service still has to be installed over what is active.
///
/// Re-read under the claim: another path may have installed the same or a newer version while
/// this one was still deciding, and reinstalling a running version would touch live files.
fn should_install(current: Option<&str>, target: &str) -> bool {
    current.is_none_or(|version| parse(version) < parse(target))
}

pub fn upgrade_service(app: &AppHandle) {
    if crate::DOGFOOD.is_none() && app.state::<Updates>().claim_upgrade() {
        finish_upgrade(app);
    }
}

fn finish_upgrade(app: &AppHandle) {
    let mut blocked = Vec::new();
    let outcome = (|| -> Result<(), String> {
        let dirs = service_dirs(app).ok_or("宿主目录检测尚未完成，请刷新检测后重试")?;
        let current = app
            .path()
            .app_data_dir()
            .ok()
            .and_then(|data| active_version(&data))
            .or_else(|| installed_version(&dirs.tools.join("agentnave")));
        if !should_install(current.as_deref(), INSTALL_VERSION) {
            return Ok(());
        }
        let data_root = app.state::<crate::Tray>().reader.root().to_path_buf();
        let replacing = current.is_some();
        let mut was_upgraded = false;
        if replacing {
            let (guard_state, prev_upgraded) =
                guard::enter_preflight(&data_root, INSTALL_VERSION, INSTALL_VERSION)?;
            was_upgraded = prev_upgraded;
            let blockers = guard::preflight(app, &data_root, guard_state.started_ms);
            if !blockers.is_empty() {
                if !was_upgraded {
                    guard::clear(&data_root);
                }
                let summary = guard::blockers_summary(&blockers);
                blocked = blockers;
                return Err(summary);
            }
        }
        let result = (|| -> Result<(), String> {
            let uv = find_uv().ok_or("未找到 uv，请先安装 uv 后重试")?;
            let target = version_dirs(app, &dirs, INSTALL_VERSION).ok_or("无法定位应用数据目录")?;
            install_service_version(&uv, &target, INSTALL_VERSION, None)?;
            cleanup::register(&target.tools.join("agentnave"));
            write_active(app, INSTALL_VERSION, &target)?;
            app.state::<crate::Tray>().reader.refresh_hosts();
            Ok(())
        })();
        if replacing && !was_upgraded {
            guard::clear(&data_root);
        }
        result
    })();
    let updates = app.state::<Updates>();
    let mut state = updates.lock();
    state.upgrade_blockers = blocked;
    state.upgrade = match outcome {
        Ok(()) => Upgrade::Done(Instant::now()),
        Err(error) => Upgrade::Failed(error),
    };
}

fn updater_proxy(app: &AppHandle) -> Option<tauri::Url> {
    crate::proxy::resolve(service_dirs(app).as_ref().map(|dirs| &dirs.network))
}

#[cfg(test)]
fn proxy_url(env: &std::collections::BTreeMap<String, String>) -> Option<tauri::Url> {
    crate::proxy::env_proxy_url(env)
}

pub fn service_command() -> String {
    format!("uv tool install --force --python 3.12 \"git+{REPOSITORY}@v{VERSION}\"")
}

/// Claim before spawning, so POST returns immediately and progress is visible on the next GET.
pub fn install_service_now(app: &AppHandle) -> Value {
    if crate::DOGFOOD.is_some() {
        return json!({"ok": false, "message": "请通过本机安装脚本切换试跑服务"});
    }
    let updates = app.state::<Updates>();
    {
        let mut state = updates.lock();
        // An update check installs nothing, so only another install or upgrade stops this one.
        if state.uninstalling
            || state.installing()
            || matches!(state.upgrade, Upgrade::Running | Upgrade::Installing)
        {
            return json!({"ok": false, "message": "已有更新或安装正在进行"});
        }
        state.upgrade = Upgrade::Installing;
        state.started = Some(Instant::now());
    }
    let app = app.clone();
    thread::spawn(move || finish_upgrade(&app));
    json!({"ok": true, "message": "正在安装本机服务"})
}

fn run(uv: &Path, args: &[&str], dirs: &ToolDirs) -> Result<(), String> {
    let mut command = Command::new(uv);
    command.current_dir(crate::temp_dir::usable());
    crate::temp_dir::strip_child_env(&mut command);
    command
        .args(args)
        .envs(&dirs.network)
        .env("HOME", &dirs.home)
        .env("UV_TOOL_DIR", &dirs.tools)
        .env("UV_TOOL_BIN_DIR", &dirs.bin)
        .stdin(std::process::Stdio::null());
    // Apps started from the Finder get a bare PATH; uv needs git to fetch the release.
    #[cfg(not(windows))]
    if let Some(dir) = uv.parent() {
        let path = std::env::var_os("PATH").unwrap_or_default();
        let mut dirs = vec![
            dir.to_path_buf(),
            PathBuf::from("/opt/homebrew/bin"),
            PathBuf::from("/usr/local/bin"),
        ];
        dirs.extend(std::env::split_paths(&path));
        if let Ok(joined) = std::env::join_paths(dirs) {
            command.env("PATH", joined);
        }
    }
    crate::process::hide_window(&mut command);
    let output = output_within(command, SERVICE_TIMEOUT)?;
    if output.status.success() {
        return Ok(());
    }
    let stderr = String::from_utf8_lossy(&output.stderr);
    let reason = stderr
        .lines()
        .rev()
        .map(str::trim)
        .find(|line| !line.is_empty())
        .unwrap_or("uv 返回失败");
    Err(reason.chars().take(200).collect())
}

/// `Command::output` bounded by `limit`, stopping the process tree before returning.
fn output_within(command: Command, limit: Duration) -> Result<std::process::Output, String> {
    crate::process::output(command, limit).map_err(|error| match error {
        crate::process::OutputError::Timeout => format!(
            "超过 {} 分钟没有完成，请检查网络后重试",
            limit.as_secs() / 60
        ),
        crate::process::OutputError::Reader => "uv 进程读取失败".to_owned(),
        crate::process::OutputError::Io(error) => error.to_string(),
    })
}

pub(crate) fn parse(version: &str) -> Vec<u64> {
    version
        .split_once('+')
        .map_or(version, |(base, _)| base)
        .split('.')
        .map(|part| part.parse().unwrap_or(0))
        .collect()
}

/// Put the service upgrade command on the clipboard.
pub fn copy_service_command(app: &AppHandle) {
    let Some(command) = service_for_app(app)["command"].as_str().map(str::to_owned) else {
        return;
    };
    #[cfg(target_os = "macos")]
    let program = "pbcopy";
    #[cfg(windows)]
    let program = "clip";
    #[cfg(any(target_os = "macos", windows))]
    {
        let mut cmd = std::process::Command::new(program);
        cmd.current_dir(crate::temp_dir::usable())
            .stdin(std::process::Stdio::piped())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
        crate::temp_dir::apply_to_command(&mut cmd);
        crate::process::hide_window(&mut cmd);
        if let Ok(mut child) = cmd.spawn() {
            use std::io::Write;
            if let Some(mut stdin) = child.stdin.take() {
                let _ = stdin.write_all(command.as_bytes());
            }
            let _ = child.wait();
        }
    }
    #[cfg(not(any(target_os = "macos", windows)))]
    let _ = command;
}

#[cfg(test)]
mod tests;
