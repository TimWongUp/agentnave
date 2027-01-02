//! Background idle-triggered memory organization from the tray (ADR-0152 §5, ADR-0153):
//! reuses the tray's periodic poll loop and state to trigger incremental memory organization
//! when sessions are idle, or on manual request from the memory page's advanced section.
//! The service checks and does the work over the private STDIO channel (`bot_memory_action`
//! `dream_plan` / `dream_run`); the tray only triggers, waits and shows what came back. Off
//! until the user turns it on; a preview build never runs it.

mod catalog;
mod run;
pub(crate) mod store;
#[cfg(test)]
mod tests;

use crate::bots::BotRuntime;
use crate::data::Reader;
use crate::data::snapshot::Overview;
use crate::preferences::general::text;
use crate::response::{self, Response};
use chrono::{DateTime, Local, NaiveDate, Utc};
use run::{Backend, Job, Trigger};
use serde_json::{Value, json};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant, SystemTime};
use store::{Schedule, Target};
use tauri::{AppHandle, Manager};

/// Let the tray settle before the first idle check.
const FIRST_DELAY: Duration = Duration::from_secs(60);
/// Low-frequency throttle between automatic background checks (30 minutes).
const AUTO_CHECK_INTERVAL: Duration = Duration::from_secs(30 * 60);
/// Cooldown after a failed/rejected automatic check so failing targets are not repeatedly spawned.
const FAILURE_COOLDOWN: Duration = Duration::from_secs(60 * 60);
/// Sessions active within this window are skipped during automatic background organization (2 hours).
pub(crate) const AUTO_IDLE_MINUTES: u32 = 120;
/// Minimum interval after a completed general run before another automatic check may run (6 hours).
pub(crate) const AUTO_MIN_INTERVAL_SECS: i64 = 6 * 60 * 60;
/// Fallback interval after which a single idle session triggers automatic organization (24 hours).
pub(crate) const AUTO_FALLBACK_INTERVAL_SECS: i64 = 24 * 60 * 60;
/// Minimum ready idle sessions required between `AUTO_MIN_INTERVAL_SECS` and `AUTO_FALLBACK_INTERVAL_SECS`.
pub(crate) const AUTO_BATCH_MIN_SESSIONS: u32 = 3;
/// Maximum calendar days automatic organization looks back (never before `schedule.since`).
pub(crate) const AUTO_MAX_LOOKBACK_DAYS: u32 = 7;
/// Future timestamp tolerance when comparing persisted completion timestamps against wall clock.
const CLOCK_SKEW_TOLERANCE_SECS: i64 = 60;
/// While the service may still be finishing an item the tray stopped waiting for, ask it this
/// often whether it can restart, and give up protecting after `SAFE_WAIT_MAX` so nothing hangs.
const SAFE_POLL: Duration = Duration::from_secs(30);
const SAFE_WAIT_MAX: Duration = Duration::from_secs(60 * 60);
const SAFE_CALL_TIMEOUT: Duration = Duration::from_secs(60);
const ACTION_CALL_TIMEOUT: Duration = Duration::from_secs(60);

/// Bumped when dream settings change or a manual run succeeds so a failure cooldown clears right away.
static SETTINGS_GEN: AtomicU64 = AtomicU64::new(0);

/// Clear automatic failure cooldown after a manual run settles without errors or failed items.
fn reset_failure_cooldown_if_ok(settled: &Value) {
    if !store::has_problem(settled) {
        SETTINGS_GEN.fetch_add(1, Ordering::Relaxed);
    }
}

/// What dreaming covers now: general memory and each specialist's methods have a switch of their
/// own (ADR-0181). With neither, nothing runs at all.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Kinds {
    pub general: bool,
    pub specialists: bool,
}

impl Kinds {
    pub(crate) fn of(root: &Path) -> Self {
        let extensions = crate::settings::extensions(root);
        Self {
            general: extensions["memory_dream"] == true,
            specialists: extensions["specialists"] == true,
        }
    }

    pub(crate) fn any(self) -> bool {
        self.general || self.specialists
    }

    /// Whether `path`, a write on the dream routes, belongs to an extension that is on.
    pub(crate) fn allows(self, path: &str) -> bool {
        match path {
            "/app/memory/dream/adopt" | "/app/memory/dream/dismiss" | "/app/memory/dream/open" => {
                self.general
            }
            _ => self.any(),
        }
    }
}

/// How a long private call ended without a result.
#[derive(Debug, PartialEq, Eq)]
pub(crate) enum CallFailure {
    /// The service answered with an error, or was never reached: nothing ran.
    Rejected(String),
    /// Timed out or lost the connection after sending: the service may still be working.
    Unknown(String),
}

struct Service {
    app: AppHandle,
    root: PathBuf,
    app_data: Option<PathBuf>,
    tool_dirs: Option<crate::tool_dirs::ToolDirs>,
}

impl Service {
    fn new(app: &AppHandle, reader: &Reader) -> Self {
        Self {
            app: app.clone(),
            root: reader.root().to_path_buf(),
            app_data: app.path().app_data_dir().ok(),
            tool_dirs: reader.tool_dirs(),
        }
    }
}

impl Backend for Service {
    fn call(&self, arguments: Value, timeout: Duration) -> Result<Value, CallFailure> {
        self.app.state::<BotRuntime>().call_tool_waiting(
            &self.root,
            self.app_data.as_deref(),
            self.tool_dirs.as_ref(),
            "bot_memory_action",
            arguments,
            timeout,
        )
    }

    fn blocked(&self) -> Option<String> {
        crate::update::new_work_blocked(&self.app, &self.root)
    }

    fn target_missing(&self, target: &Target) -> Option<String> {
        target_missing(&self.root, target)
    }

    fn wait_until_safe(&self) {
        let deadline = std::time::Instant::now() + SAFE_WAIT_MAX;
        while std::time::Instant::now() < deadline {
            match self.app.state::<BotRuntime>().call_tool_waiting(
                &self.root,
                self.app_data.as_deref(),
                self.tool_dirs.as_ref(),
                "list_invocations",
                json!({}),
                SAFE_CALL_TIMEOUT,
            ) {
                Ok(listed) if listed["restart_safe"] != true => thread::sleep(SAFE_POLL),
                // Safe now, or the channel is gone (quitting, or the service exited) and with
                // it the work there was to protect.
                _ => return,
            }
        }
    }

    fn now(&self) -> String {
        crate::update::rfc3339(SystemTime::now())
    }
}

/// The configured local seats a dream may run on: the text seats, minus read-only ones.
/// Dreaming writes, and the service refuses a read-only seat for it.
fn seats(root: &Path) -> Vec<Value> {
    let table = crate::seats::read(root).ok();
    crate::bots::store::collect_text_seats(root)
        .into_iter()
        .filter(|item| {
            item["id"]
                .as_str()
                .is_some_and(|id| seat_access(table.as_ref(), id) == Some("write"))
        })
        .collect()
}

/// A seat's access in the seat table; review slots, which are not in it, are read-only.
fn seat_access<'a>(table: Option<&'a Value>, id: &str) -> Option<&'a str> {
    table
        .and_then(|doc| doc["seats"].as_array())
        .and_then(|seats| seats.iter().find(|seat| seat["id"] == id))
        .and_then(|seat| seat["access"].as_str())
}

/// See `store::forget_seat`.
pub(crate) fn forget_seat(root: &Path) -> Result<(), String> {
    store::forget_seat(root)
}

fn seat_listed(root: &Path, seat: &str) -> bool {
    seats(root).iter().any(|item| item["id"] == seat)
}

fn seat_gone() -> String {
    text(
        "原先选的工位已不可用，请在记忆页重新选择客户端和模型",
        "The previously selected seat is no longer available; choose a CLI and model on the Memory page",
    )
    .to_owned()
}

/// Why the saved pick cannot run, from local files only: a run never probes a CLI.
fn target_missing(root: &Path, target: &Target) -> Option<String> {
    match target {
        Target::Seat(seat) => (!seat_listed(root, seat)).then(seat_gone),
        Target::Direct {
            provider, account, ..
        } => {
            let accounts = crate::accounts::read(root);
            catalog::account_problem(
                provider,
                account.as_deref(),
                accounts.as_deref().map_err(String::as_str),
            )
        }
    }
}

/// A pick the page saves: a legacy seat only as the schedule already had it, and a direct pick
/// only when this machine has it (an unchanged direct pick may still be saved while turning off
/// or keeping auto-organize off, so broken picks stay turn-off-able without probing any CLI).
fn save_problem(root: &Path, previous: Option<&Target>, next: &Schedule) -> Option<String> {
    save_problem_with(root, previous, next, || {
        crate::detect::detected(false, crate::members::codex_source)
    })
}

fn save_problem_with(
    root: &Path,
    previous: Option<&Target>,
    next: &Schedule,
    detect: impl FnOnce() -> Value,
) -> Option<String> {
    let target = next.target.as_ref()?;
    match target {
        Target::Seat(seat) if previous.and_then(Target::seat) != Some(seat.as_str()) => Some(
            text(
                "不能再选工位，请直选客户端和模型",
                "Seats can no longer be selected; choose a CLI and model directly",
            )
            .into(),
        ),
        Target::Seat(seat) => (next.enabled && !seat_listed(root, seat)).then(seat_gone),
        Target::Direct { .. } if previous == Some(target) && !next.enabled => None,
        Target::Direct {
            provider,
            model,
            effort,
            ..
        } => target_missing(root, target).or_else(|| {
            let detected = detect();
            let members = crate::members::read(root).ok().flatten();
            catalog::model_problem(
                provider,
                model,
                effort.as_deref(),
                &detected,
                members.as_ref(),
            )
        }),
    }
}

/// Cross-day lookback for automatic runs: 0 on the day auto-organize was enabled (never rescan
/// sessions from before `since`), growing up to `AUTO_MAX_LOOKBACK_DAYS` (7 days) over time.
pub(crate) fn auto_lookback_days(today: NaiveDate, schedule: &Schedule) -> u32 {
    let Some(since) = schedule.since else {
        return 0;
    };
    let elapsed = today.signed_duration_since(since.date()).num_days();
    if elapsed <= 0 {
        0
    } else {
        u32::try_from(elapsed)
            .unwrap_or(AUTO_MAX_LOOKBACK_DAYS)
            .min(AUTO_MAX_LOOKBACK_DAYS)
    }
}

/// Gate automatic background organization by elapsed time since the last completed general run:
/// - `< 6h`: `None` (skip this poll without calling the service)
/// - `6h..24h`: `Some(3)` (require at least 3 idle sessions with new user turns)
/// - `>= 24h`, never completed, or corrupt/future timestamp beyond skew tolerance: `Some(1)`
pub(crate) fn auto_min_sessions(
    last_completed_at: Option<&str>,
    now_utc: DateTime<Utc>,
) -> Option<u32> {
    let Some(raw) = last_completed_at else {
        return Some(1);
    };
    let Ok(parsed) = DateTime::parse_from_rfc3339(raw) else {
        return Some(1);
    };
    let last_utc = parsed.with_timezone(&Utc);
    let elapsed = now_utc.signed_duration_since(last_utc).num_seconds();
    if elapsed < -CLOCK_SKEW_TOLERANCE_SECS {
        return Some(1);
    }
    if elapsed < AUTO_MIN_INTERVAL_SECS {
        return None;
    }
    if elapsed < AUTO_FALLBACK_INTERVAL_SECS {
        return Some(AUTO_BATCH_MIN_SESSIONS);
    }
    Some(1)
}

/// Mark any leftover `running` dream record from a previous tray process as interrupted.
pub(crate) fn settle_interrupted(root: &Path) {
    if crate::PREVIEW {
        return;
    }
    store::settle_interrupted(root);
}

/// Low-frequency idle-triggered auto-organization poller driven by the tray's existing poll loop.
pub(crate) struct AutoPoller {
    next_allowed: Arc<Mutex<Instant>>,
    seen_gen: u64,
}

impl AutoPoller {
    pub(crate) fn new() -> Self {
        Self {
            next_allowed: Arc::new(Mutex::new(Instant::now() + FIRST_DELAY)),
            seen_gen: SETTINGS_GEN.load(Ordering::Relaxed),
        }
    }

    fn sync_gen(&mut self, now: Instant) {
        let current_gen = SETTINGS_GEN.load(Ordering::Relaxed);
        if current_gen != self.seen_gen {
            self.seen_gen = current_gen;
            *self.next_allowed.lock().unwrap_or_else(|p| p.into_inner()) = now;
        }
    }

    pub(crate) fn poll(&mut self, app: &AppHandle, reader: &Reader, overview: &Overview) {
        if crate::PREVIEW || reader.uninstalling() {
            return;
        }
        let now = Instant::now();
        self.sync_gen(now);
        {
            let allowed = *self.next_allowed.lock().unwrap_or_else(|p| p.into_inner());
            if now < allowed {
                return;
            }
        }
        // Skip while AgentNave has active tasks/reviews or cannot confirm idle state.
        if overview.running > 0 || overview.review > 0 || overview.running_uncertain() {
            return;
        }
        let root = reader.root();
        let Ok(schedule) = store::read_schedule(root) else {
            return;
        };
        let kinds = Kinds::of(root);
        if !kinds.any() {
            return;
        }
        if !schedule.enabled {
            return;
        }
        let Some(target) = schedule.target.clone() else {
            return;
        };
        if target_missing(root, &target).is_some()
            || crate::update::new_work_blocked(app, root).is_some()
        {
            *self.next_allowed.lock().unwrap_or_else(|p| p.into_inner()) = now + FAILURE_COOLDOWN;
            return;
        }
        let last_completed = store::auto_gate_timestamp(root, kinds.general);
        let Some(min_sessions) = auto_min_sessions(last_completed.as_deref(), Utc::now()) else {
            *self.next_allowed.lock().unwrap_or_else(|p| p.into_inner()) =
                now + AUTO_CHECK_INTERVAL;
            return;
        };
        let Some(hold) = app.state::<BotRuntime>().hold_dream() else {
            return;
        };
        *self.next_allowed.lock().unwrap_or_else(|p| p.into_inner()) = now + AUTO_CHECK_INTERVAL;
        let day = Local::now().naive_local().date();
        let lookback_days = auto_lookback_days(day, &schedule);
        let since = schedule
            .since
            .map(|t| t.format("%Y-%m-%dT%H:%M:%S").to_string());
        let service = Service::new(app, reader);
        let next_allowed = Arc::clone(&self.next_allowed);
        thread::spawn(move || {
            let _hold = hold;
            let job = Job {
                root: &service.root,
                day,
                target: &target,
                prefilter: false,
                trigger: Trigger::Auto,
                idle_minutes: AUTO_IDLE_MINUTES,
                lookback_days,
                min_sessions,
                since: since.as_deref(),
                repo_lessons: schedule.repo_lessons,
            };
            let settled = run::run(&job, &service);
            let cooldown = if store::has_problem(&settled) {
                FAILURE_COOLDOWN
            } else {
                AUTO_CHECK_INTERVAL
            };
            *next_allowed.lock().unwrap_or_else(|p| p.into_inner()) = Instant::now() + cooldown;
        });
    }
}

fn state(app: &AppHandle, root: &Path) -> Value {
    let (schedule, schedule_error) = match store::read_schedule(root) {
        Ok(schedule) => (schedule, None),
        Err(error) => (Schedule::default(), Some(error)),
    };
    let (last, last_effective, runs_error) = match store::read_runs(root) {
        Ok(runs) => (runs["last"].clone(), runs["last_effective"].clone(), None),
        Err(error) => (Value::Null, Value::Null, Some(error)),
    };
    let home = dirs::home_dir().unwrap_or_default();
    let memory_root = crate::memory::effective_root(root, &home);
    let kinds = Kinds::of(root);
    json!({
        "schedule": store::schedule_json(&schedule),
        "seats": seats(root),
        "running": app.state::<BotRuntime>().dreaming(),
        "last": last,
        "last_effective": last_effective,
        "runs": store::read_audit_runs(root, kinds),
        "recent_external_stated": if kinds.general {
            crate::memory::history::read_recent_external_stated(root, &memory_root)
        } else {
            Vec::new()
        },
        "names": names(root),
        "error": schedule_error.or(runs_error),
    })
}

/// Specialist display names by id, so results read by name; an unreadable `bots.json` only
/// falls back to ids.
fn names(root: &Path) -> Value {
    let Ok(file) = crate::bots::store::read_bots(root) else {
        return json!({});
    };
    file.bots
        .into_iter()
        .filter_map(|bot| {
            let name = bot.name.filter(|name| !name.trim().is_empty())?;
            Some((bot.id, Value::String(name)))
        })
        .collect::<serde_json::Map<_, _>>()
        .into()
}

fn save_settings(app: &AppHandle, root: &Path, payload: &Value) -> Response {
    let next = match store::validate(payload) {
        Ok(next) => next,
        Err(error) => return Response::error(400, &error),
    };
    let previous = store::read_schedule(root).ok().and_then(|s| s.target);
    if let Some(problem) = save_problem(root, previous.as_ref(), &next) {
        return Response::error(400, &problem);
    }
    match store::save_schedule(root, &next, Local::now().naive_local()) {
        Ok(()) => {
            SETTINGS_GEN.fetch_add(1, Ordering::Relaxed);
            Response::json(&state(app, root))
        }
        Err(error) => Response::error(500, &error),
    }
}

fn run_now(app: &AppHandle, reader: &Reader) -> Response {
    if crate::PREVIEW {
        return Response::error(
            403,
            text(
                "预览版只读：请在正式版里保存改动",
                "Preview builds are read-only; save changes in the release app",
            ),
        );
    }
    let root = reader.root().to_path_buf();
    let schedule = match store::read_schedule(&root) {
        Ok(schedule) => schedule,
        Err(error) => return Response::error(409, &error),
    };
    let Some(target) = schedule.target.clone() else {
        return Response::error(
            400,
            text(
                "先选好整理记忆用的客户端和模型",
                "Choose a CLI and model for dreaming first",
            ),
        );
    };
    if let Some(problem) = target_missing(&root, &target) {
        return Response::error(400, &problem);
    }
    let Some(hold) = app.state::<BotRuntime>().hold_dream() else {
        return Response::error(
            409,
            text("记忆整理正在进行", "Dreaming is already in progress"),
        );
    };
    let day = Local::now().naive_local().date();
    let service = Service::new(app, reader);
    thread::spawn(move || {
        let _hold = hold;
        let job = Job {
            root: &service.root,
            day,
            target: &target,
            prefilter: false,
            trigger: Trigger::Manual,
            idle_minutes: 0,
            lookback_days: 0,
            min_sessions: 0,
            since: None,
            repo_lessons: schedule.repo_lessons,
        };
        let settled = run::run(&job, &service);
        reset_failure_cooldown_if_ok(&settled);
    });
    Response::json(&state(app, &root))
}

/// Validate a relative `.md` page inside `memory_root`, refusing `..`, absolute paths,
/// hidden segments, symlinks/junctions, and missing files.
pub(crate) fn resolve_memory_page(memory_root: &Path, page: &str) -> Result<PathBuf, String> {
    checked_memory_page(memory_root, page).map_err(|err| match err {
        PageError::Missing(message) | PageError::Invalid(message) => message,
    })
}

pub(crate) enum PageError {
    Missing(String),
    Invalid(String),
}

pub(crate) fn checked_memory_page(memory_root: &Path, page: &str) -> Result<PathBuf, PageError> {
    let trimmed = page.trim();
    if trimmed.is_empty()
        || trimmed.starts_with('/')
        || trimmed.contains(['\\', ':'])
        || trimmed.chars().any(char::is_control)
        || !trimmed.ends_with(".md")
    {
        return Err(PageError::Invalid(
            text("页面路径不合法", "Invalid page path").into(),
        ));
    }
    if !crate::bots::store::plain_dir(memory_root) {
        return Err(PageError::Invalid(
            text("记忆目录不存在", "Memory directory does not exist").into(),
        ));
    }
    let parts: Vec<&str> = trimmed.split('/').collect();
    if parts.is_empty()
        || parts
            .iter()
            .any(|seg| seg.is_empty() || *seg == "." || *seg == ".." || seg.starts_with('.'))
    {
        return Err(PageError::Invalid(
            text("页面路径不合法", "Invalid page path").into(),
        ));
    }
    let mut current = memory_root.to_path_buf();
    for (idx, seg) in parts.iter().enumerate() {
        current = current.join(seg);
        let is_last = idx + 1 == parts.len();
        if is_last {
            if !crate::bots::store::plain_file(&current) {
                return Err(PageError::Missing(format!(
                    "{}{trimmed}",
                    text("未找到记忆页：", "Memory page not found: ")
                )));
            }
        } else if !crate::bots::store::plain_dir(&current) {
            return Err(PageError::Missing(format!(
                "{}{trimmed}",
                text("未找到记忆页：", "Memory page not found: ")
            )));
        }
    }
    let canon_root = std::fs::canonicalize(memory_root).map_err(|_| {
        PageError::Invalid(
            text("无法解析记忆目录", "Failed to resolve memory directory").to_owned(),
        )
    })?;
    let canon_target = std::fs::canonicalize(&current).map_err(|_| {
        PageError::Missing(format!(
            "{}{trimmed}",
            text("未找到记忆页：", "Memory page not found: ")
        ))
    })?;
    if !canon_target.starts_with(&canon_root) {
        return Err(PageError::Invalid(
            text(
                "页面路径超出记忆目录",
                "Page path is outside the memory directory",
            )
            .into(),
        ));
    }
    #[cfg(windows)]
    let canon_target = PathBuf::from(crate::bots::picker::strip_verbatim_prefix(
        &canon_target.to_string_lossy(),
    ));
    Ok(canon_target)
}

/// Whether `dir` or any ancestor contains an `.obsidian` directory.
pub(crate) fn has_obsidian_vault(dir: &Path) -> bool {
    dir.ancestors()
        .any(|ancestor| crate::bots::store::plain_dir(&ancestor.join(".obsidian")))
}

fn percent_encode_uri(text: &str) -> String {
    text.bytes()
        .map(|b| {
            if b.is_ascii_alphanumeric() || b"-_.~".contains(&b) {
                char::from(b).to_string()
            } else {
                format!("%{b:02X}")
            }
        })
        .collect()
}

/// Build an `obsidian://open?path=<encoded>` URL for an absolute path.
pub(crate) fn obsidian_open_url(path: &Path) -> String {
    let path = path.to_string_lossy();
    #[cfg(windows)]
    let path = crate::bots::picker::strip_verbatim_prefix(&path).replace('\\', "/");
    format!("obsidian://open?path={}", percent_encode_uri(&path))
}

#[cfg(windows)]
pub(crate) fn launch_target(target: &str) -> Result<(), String> {
    use windows::Win32::UI::{Shell::ShellExecuteW, WindowsAndMessaging::SW_SHOWNORMAL};
    use windows::core::{HSTRING, PCWSTR, w};
    let target = HSTRING::from(crate::bots::picker::strip_verbatim_prefix(target));
    // SAFETY: ShellExecuteW receives a live, nul-terminated path/URI, no shell command or arguments.
    let result = unsafe {
        ShellExecuteW(
            None,
            w!("open"),
            &target,
            PCWSTR::null(),
            PCWSTR::null(),
            SW_SHOWNORMAL,
        )
    };
    if result.0 as isize <= 32 {
        return Err(text("无法打开目标", "Failed to open target").into());
    }
    Ok(())
}

#[cfg(not(windows))]
pub(crate) fn launch_target(target: &str) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    let mut command = {
        let mut cmd = std::process::Command::new("open");
        cmd.arg(target);
        cmd
    };
    #[cfg(not(target_os = "macos"))]
    let mut command = {
        let mut cmd = std::process::Command::new("xdg-open");
        cmd.arg(target);
        cmd
    };
    command
        .current_dir(crate::temp_dir::usable())
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null());
    crate::temp_dir::apply_to_command(&mut command);
    command
        .spawn()
        .map_err(|_| text("无法打开目标页面", "Failed to open target page").to_owned())?;
    Ok(())
}

fn open_page(root: &Path, payload: &Value) -> Response {
    if crate::PREVIEW {
        return Response::error(
            403,
            text(
                "预览版只读：请在正式版里操作",
                "Preview builds are read-only; perform this action in the release app",
            ),
        );
    }
    let Some(page) = payload.get("page").and_then(Value::as_str) else {
        return Response::error(400, text("缺少 page 参数", "Missing page parameter"));
    };
    let home = dirs::home_dir().unwrap_or_default();
    let memory_root = crate::memory::effective_root(root, &home);
    let target = match resolve_memory_page(&memory_root, page) {
        Ok(target) => target,
        Err(error) => return Response::error(400, &error),
    };
    let canon_root = std::fs::canonicalize(&memory_root).unwrap_or(memory_root);
    let is_obsidian = has_obsidian_vault(&canon_root);
    let launch_arg = if is_obsidian {
        obsidian_open_url(&target)
    } else {
        target.to_string_lossy().into_owned()
    };
    match launch_target(&launch_arg) {
        Ok(()) => Response::json(&json!({"ok": true, "obsidian": is_obsidian})),
        Err(error) => Response::error(500, &error),
    }
}

fn adopt_proposal(app: &AppHandle, reader: &Reader, payload: &Value) -> Response {
    if crate::PREVIEW {
        return Response::error(
            403,
            text(
                "预览版只读：请在正式版里保存改动",
                "Preview builds are read-only; save changes in the release app",
            ),
        );
    }
    let Some(run_id) = payload
        .get("run_id")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
    else {
        return Response::error(400, text("缺少有效的 run_id", "Missing valid run_id"));
    };
    let Some(proposal_index) = payload.get("proposal_index").and_then(Value::as_u64) else {
        return Response::error(
            400,
            text("缺少有效的 proposal_index", "Missing valid proposal_index"),
        );
    };
    let root = reader.root();
    if let Some(reason) = crate::update::new_work_blocked(app, root) {
        return Response::error(409, &reason);
    }
    let app_data = app.path().app_data_dir().ok();
    let tool_dirs = reader.tool_dirs();
    let result = app.state::<BotRuntime>().call_tool_waiting(
        root,
        app_data.as_deref(),
        tool_dirs.as_ref(),
        "bot_memory_action",
        json!({
            "action": "dream_adopt",
            "lang": crate::preferences::general::current_language(),
            "run_id": run_id,
            "proposal_index": proposal_index,
        }),
        ACTION_CALL_TIMEOUT,
    );
    match result {
        Ok(res) => {
            let home = dirs::home_dir().unwrap_or_default();
            crate::memory::sync_history_now(root, &home);
            reader.sync_memory_rules();
            let mut out = state(app, root);
            out["result"] = res;
            Response::json(&out)
        }
        Err(CallFailure::Rejected(error) | CallFailure::Unknown(error)) => {
            Response::error(409, &error)
        }
    }
}

fn dismiss_proposal(app: &AppHandle, reader: &Reader, payload: &Value) -> Response {
    if crate::PREVIEW {
        return Response::error(
            403,
            text(
                "预览版只读：请在正式版里保存改动",
                "Preview builds are read-only; save changes in the release app",
            ),
        );
    }
    let Some(run_id) = payload
        .get("run_id")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
    else {
        return Response::error(400, text("缺少有效的 run_id", "Missing valid run_id"));
    };
    let Some(proposal_index) = payload.get("proposal_index").and_then(Value::as_u64) else {
        return Response::error(
            400,
            text("缺少有效的 proposal_index", "Missing valid proposal_index"),
        );
    };
    let root = reader.root();
    if let Some(reason) = crate::update::new_work_blocked(app, root) {
        return Response::error(409, &reason);
    }
    let app_data = app.path().app_data_dir().ok();
    let tool_dirs = reader.tool_dirs();
    let result = app.state::<BotRuntime>().call_tool_waiting(
        root,
        app_data.as_deref(),
        tool_dirs.as_ref(),
        "bot_memory_action",
        json!({
            "action": "dream_dismiss",
            "lang": crate::preferences::general::current_language(),
            "run_id": run_id,
            "proposal_index": proposal_index,
        }),
        ACTION_CALL_TIMEOUT,
    );
    match result {
        Ok(res) => {
            let mut out = state(app, root);
            out["result"] = res;
            Response::json(&out)
        }
        Err(CallFailure::Rejected(error) | CallFailure::Unknown(error)) => {
            Response::error(409, &error)
        }
    }
}

fn undo_run(app: &AppHandle, reader: &Reader, payload: &Value) -> Response {
    if crate::PREVIEW {
        return Response::error(
            403,
            text(
                "预览版只读：请在正式版里保存改动",
                "Preview builds are read-only; save changes in the release app",
            ),
        );
    }
    let Some(run_id) = payload
        .get("run_id")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
    else {
        return Response::error(400, text("缺少有效的 run_id", "Missing valid run_id"));
    };
    let applied_index = match payload.get("applied_index") {
        None | Some(Value::Null) => None,
        Some(val) => match val.as_u64() {
            Some(idx) => Some(idx),
            None => {
                return Response::error(
                    400,
                    text(
                        "applied_index 必须是非负整数",
                        "applied_index must be a non-negative integer",
                    ),
                );
            }
        },
    };
    let proposal_index = match payload.get("proposal_index") {
        None | Some(Value::Null) => None,
        Some(val) => match val.as_u64() {
            Some(idx) => Some(idx),
            None => {
                return Response::error(
                    400,
                    text(
                        "proposal_index 必须是非负整数",
                        "proposal_index must be a non-negative integer",
                    ),
                );
            }
        },
    };
    if applied_index.is_some() && proposal_index.is_some() {
        return Response::error(
            400,
            text(
                "applied_index 与 proposal_index 不能同时指定",
                "applied_index and proposal_index cannot both be specified",
            ),
        );
    }
    let root = reader.root();
    if let Some(reason) = crate::update::new_work_blocked(app, root) {
        return Response::error(409, &reason);
    }
    let app_data = app.path().app_data_dir().ok();
    let tool_dirs = reader.tool_dirs();
    let mut args = json!({
        "action": "dream_undo",
        "lang": crate::preferences::general::current_language(),
        "run_id": run_id,
    });
    if let Some(idx) = applied_index {
        args["applied_index"] = json!(idx);
    }
    if let Some(idx) = proposal_index {
        args["proposal_index"] = json!(idx);
    }
    let result = app.state::<BotRuntime>().call_tool_waiting(
        root,
        app_data.as_deref(),
        tool_dirs.as_ref(),
        "bot_memory_action",
        args,
        ACTION_CALL_TIMEOUT,
    );
    match result {
        Ok(res) => {
            let home = dirs::home_dir().unwrap_or_default();
            crate::memory::sync_history_now(root, &home);
            reader.sync_memory_rules();
            let mut out = state(app, root);
            out["result"] = res;
            Response::json(&out)
        }
        Err(CallFailure::Rejected(error) | CallFailure::Unknown(error)) => {
            Response::error(409, &error)
        }
    }
}

/// `GET /app/memory/dream`, `GET /app/memory/dream/runs`, `POST /app/memory/dream/settings`,
/// `POST /app/memory/dream/run`, `POST /app/memory/dream/adopt`, `POST /app/memory/dream/dismiss`,
/// `POST /app/memory/dream/undo`, and `POST /app/memory/dream/open`.
pub(crate) fn request(
    app: &AppHandle,
    reader: &Reader,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    let root = reader.root();
    if method == "POST" && !Kinds::of(root).allows(path) {
        return Response::error(
            409,
            text(
                "对应的扩展未开启，请先在「设置 → 扩展」开启",
                "The required extension is disabled; enable it in Settings -> Extensions first",
            ),
        );
    }
    match path {
        "/app/memory/dream" if method == "GET" => Response::json(&state(app, root)),
        "/app/memory/dream" => {
            Response::error(405, text("此路由只接受 GET", "This route only accepts GET"))
        }
        "/app/memory/dream/runs" if method == "GET" => {
            Response::json(&json!({"runs": store::read_audit_runs(root, Kinds::of(root))}))
        }
        "/app/memory/dream/runs" => {
            Response::error(405, text("此路由只接受 GET", "This route only accepts GET"))
        }
        "/app/memory/dream/settings" => response::post(method, action, body, |payload| {
            if crate::PREVIEW {
                return Response::error(
                    403,
                    text(
                        "预览版只读：请在正式版里保存改动",
                        "Preview builds are read-only; save changes in the release app",
                    ),
                );
            }
            save_settings(app, root, &payload)
        }),
        "/app/memory/dream/run" => response::action(method, action, || run_now(app, reader)),
        "/app/memory/dream/adopt" => response::post(method, action, body, |payload| {
            adopt_proposal(app, reader, &payload)
        }),
        "/app/memory/dream/dismiss" => response::post(method, action, body, |payload| {
            dismiss_proposal(app, reader, &payload)
        }),
        "/app/memory/dream/undo" => response::post(method, action, body, |payload| {
            undo_run(app, reader, &payload)
        }),
        "/app/memory/dream/open" => {
            response::post(method, action, body, |payload| open_page(root, &payload))
        }
        _ => Response::not_found(),
    }
}
