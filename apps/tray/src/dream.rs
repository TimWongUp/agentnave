//! Dreaming from the tray (ADR-0152 §5, ADR-0153 phase 5): at the user's daily time, or on
//! request from the general-memory page, ask the service over the private STDIO channel for
//! the day's plan (`bot_memory_action` `dream_plan`) and run its items one at a time
//! (`dream_run`). The service checks and does the work; the tray only triggers, waits and
//! shows what came back. Off until the user turns it on; a preview build never runs it.

mod catalog;
mod run;
mod store;
#[cfg(test)]
mod tests;

use crate::bots::BotRuntime;
use crate::data::Reader;
use crate::response::{self, Response};
use chrono::{Local, NaiveDate, NaiveDateTime};
use run::{Backend, Job, Trigger};
use serde_json::{Value, json};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, SystemTime};
use store::{Schedule, Target};
use tauri::{AppHandle, Manager};

/// Let the tray settle before the first look, which is also the catch-up for a missed day.
const FIRST_DELAY: Duration = Duration::from_secs(60);
const TICK: Duration = Duration::from_secs(60);
/// While the service may still be finishing an item the tray stopped waiting for, ask it this
/// often whether it can restart, and give up protecting after `SAFE_WAIT_MAX` so nothing hangs.
const SAFE_POLL: Duration = Duration::from_secs(30);
const SAFE_WAIT_MAX: Duration = Duration::from_secs(60 * 60);
const SAFE_CALL_TIMEOUT: Duration = Duration::from_secs(60);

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

/// The configured local seats a dream may run on: the import seats, minus read-only ones.
/// Dreaming writes, and the service refuses a read-only seat for it.
fn seats(root: &Path) -> Vec<Value> {
    let decision = crate::decision_seats::read(root).ok().flatten();
    crate::bots::store::collect_import_seats(root)
        .into_iter()
        .filter(|item| {
            item["id"]
                .as_str()
                .is_some_and(|id| seat_access(decision.as_ref(), id) == Some("write"))
        })
        .collect()
}

/// A seat's access by the same first-source-wins order as the import seats: a decision seat's
/// own `access`, else the orchestration role it belongs to; review slots are read-only.
fn seat_access<'a>(decision: Option<&'a Value>, id: &str) -> Option<&'a str> {
    if let Some(seat) = decision
        .and_then(|doc| doc["seats"].as_array())
        .and_then(|seats| seats.iter().find(|seat| seat["id"] == id))
    {
        return seat["access"].as_str();
    }
    let (prefix, difficulty) = id.rsplit_once('-')?;
    if !crate::orchestration_roles::DIFFICULTIES.contains(&difficulty) {
        return None;
    }
    crate::orchestration_roles::catalog()
        .as_array()?
        .iter()
        .find(|role| role["seat_prefix"] == prefix)
        .and_then(|role| role["access"].as_str())
}

fn seat_listed(root: &Path, seat: &str) -> bool {
    seats(root).iter().any(|item| item["id"] == seat)
}

const SEAT_GONE: &str = "原先选的工位已不可用，请在记忆页重新选择客户端和模型";

/// Why the saved pick cannot run, from local files only: a run never probes a CLI.
fn target_missing(root: &Path, target: &Target) -> Option<String> {
    match target {
        Target::Seat(seat) => (!seat_listed(root, seat)).then(|| SEAT_GONE.to_owned()),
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

/// A pick the page saves: a legacy seat only as the schedule already had it, a new direct pick
/// only when this machine has it. An unchanged direct pick is kept as it is.
fn save_problem(root: &Path, previous: Option<&Target>, next: &Schedule) -> Option<String> {
    let target = next.target.as_ref()?;
    match target {
        Target::Seat(seat) if previous.and_then(Target::seat) != Some(seat.as_str()) => {
            Some("不能再选工位，请直选客户端和模型".into())
        }
        Target::Seat(seat) => (next.enabled && !seat_listed(root, seat)).then(|| SEAT_GONE.into()),
        Target::Direct { .. } if previous == Some(target) => None,
        Target::Direct {
            provider,
            model,
            effort,
            ..
        } => target_missing(root, target).or_else(|| {
            let detected = crate::detect::detected(false, crate::members::codex_source);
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

/// The scheduled day due now, if it has not run yet: today once its time has passed, else
/// yesterday. Only the latest slot is ever caught up, and never one from before the schedule
/// took effect.
pub(crate) fn due_day(
    now: NaiveDateTime,
    schedule: &Schedule,
    done: Option<NaiveDate>,
) -> Option<NaiveDate> {
    if !schedule.enabled || schedule.target.is_none() {
        return None;
    }
    let day = if now.time() >= schedule.time {
        now.date()
    } else {
        now.date().pred_opt()?
    };
    let slot = day.and_time(schedule.time);
    if schedule.since.is_some_and(|since| slot < since) || done.is_some_and(|d| d >= day) {
        return None;
    }
    Some(day)
}

/// Start the daily check. A preview build never dreams.
pub(crate) fn start(app: AppHandle, reader: Arc<Reader>) {
    if crate::PREVIEW {
        return;
    }
    store::settle_interrupted(reader.root());
    thread::spawn(move || {
        thread::sleep(FIRST_DELAY);
        // A scheduled day whose run did not get an accepted plan is not marked as run, and
        // is tried again only after the next tray start, never every minute.
        let mut tried = None;
        loop {
            tick(&app, &reader, &mut tried);
            thread::sleep(TICK);
        }
    });
}

fn tick(app: &AppHandle, reader: &Reader, tried: &mut Option<NaiveDate>) {
    if reader.uninstalling() {
        return;
    }
    let root = reader.root();
    let (Ok(schedule), Ok(runs)) = (store::read_schedule(root), store::read_runs(root)) else {
        return;
    };
    let Some(day) = due_day(
        Local::now().naive_local(),
        &schedule,
        store::auto_day(&runs),
    ) else {
        return;
    };
    if *tried == Some(day) {
        return;
    }
    let Some(target) = schedule.target.as_ref() else {
        return;
    };
    // A manual run holds the slot: look again next minute.
    let Some(_hold) = app.state::<BotRuntime>().hold_dream() else {
        return;
    };
    *tried = Some(day);
    let job = Job {
        root,
        day,
        target,
        prefilter: schedule.prefilter,
        trigger: Trigger::Auto,
        consume: Some(day),
    };
    run::run(&job, &Service::new(app, reader));
}

fn state(app: &AppHandle, root: &Path) -> Value {
    let (schedule, schedule_error) = match store::read_schedule(root) {
        Ok(schedule) => (schedule, None),
        Err(error) => (Schedule::default(), Some(error)),
    };
    let (last, runs_error) = match store::read_runs(root) {
        Ok(runs) => (runs["last"].clone(), None),
        Err(error) => (Value::Null, Some(error)),
    };
    json!({
        "schedule": store::schedule_json(&schedule),
        "seats": seats(root),
        "running": app.state::<BotRuntime>().dreaming(),
        "last": last,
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
        Ok(()) => Response::json(&state(app, root)),
        Err(error) => Response::error(500, &error),
    }
}

fn run_now(app: &AppHandle, reader: &Reader) -> Response {
    if crate::PREVIEW {
        return Response::error(403, "预览版只读：请在正式版里保存改动");
    }
    let root = reader.root().to_path_buf();
    let schedule = match store::read_schedule(&root) {
        Ok(schedule) => schedule,
        Err(error) => return Response::error(409, &error),
    };
    let Some(target) = schedule.target.clone() else {
        return Response::error(400, "先选好做梦用的客户端和模型");
    };
    if let Some(problem) = target_missing(&root, &target) {
        return Response::error(400, &problem);
    }
    let Some(hold) = app.state::<BotRuntime>().hold_dream() else {
        return Response::error(409, "做梦正在进行");
    };
    let now = Local::now().naive_local();
    let day = now.date();
    // Run after today's scheduled time, a manual run stands in for it.
    let consume = (schedule.enabled && now.time() >= schedule.time).then_some(day);
    let service = Service::new(app, reader);
    thread::spawn(move || {
        let _hold = hold;
        let job = Job {
            root: &service.root,
            day,
            target: &target,
            prefilter: schedule.prefilter,
            trigger: Trigger::Manual,
            consume,
        };
        run::run(&job, &service);
    });
    Response::json(&state(app, &root))
}

/// `GET /app/memory/dream`, `POST /app/memory/dream/settings` and `POST /app/memory/dream/run`.
pub(crate) fn request(
    app: &AppHandle,
    reader: &Reader,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    let root = reader.root();
    match path {
        "/app/memory/dream" if method == "GET" => Response::json(&state(app, root)),
        "/app/memory/dream" => Response::error(405, "此路由只接受 GET"),
        "/app/memory/dream/settings" => response::post(method, action, body, |payload| {
            if crate::PREVIEW {
                return Response::error(403, "预览版只读：请在正式版里保存改动");
            }
            save_settings(app, root, &payload)
        }),
        "/app/memory/dream/run" => response::action(method, action, || run_now(app, reader)),
        _ => Response::not_found(),
    }
}
