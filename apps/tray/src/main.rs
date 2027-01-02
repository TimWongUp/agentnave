//! AgentNave tray: view and clean up this machine's saved Studio conversations.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod accounts;
mod acp_profiles;
mod alerts;
mod avatars;
mod badge;
pub mod bots;
mod characters;
mod config_paths;
mod data;
mod data_files;
mod db;
mod decision_model;
mod detect;
mod dream;
mod endpoint;
mod git_pr;
mod hosts;
mod isolated;
mod library;
mod manage;
mod members;
mod memory;
mod model_aliases;
mod navigation;
mod orchestration_roles;
mod power;
mod preferences;
mod private_keys;
mod process;
mod projects;
mod provider_health;
mod providers;
mod proxy;
mod response;
mod retired_providers;
mod review_settings;
mod review_slots;
mod rules;
mod scores;
mod seat_picks;
mod seats;
mod settings;
mod stage;
mod storage;
mod t3_models;
mod t3_seats;
mod temp_dir;
mod terminal;
mod time_format;
mod tool_dirs;
mod uninstall;
mod update;
mod usage;
mod video_packs;
mod voice;
mod window;

use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use tauri::http::{Response, header};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, RunEvent};

use data::snapshot::Overview;
use data::{CSP, Reader, TERMINAL_CSP};
use update::Updates;
use window::{UPDATE_PAGE, WindowAction, WindowState};

const SCHEME: &str = "agentnave";
const TRAY: &str = "main";

/// Runs `f` on the main thread with the tray icon. The handle is an `Rc` inside, so cloning or
/// dropping it on another thread corrupts its count; it must be fetched and released in here.
fn with_tray(app: &AppHandle, f: impl FnOnce(&tauri::tray::TrayIcon) + Send + 'static) {
    let app = app.clone();
    let _ = app.clone().run_on_main_thread(move || {
        if let Some(tray) = app.tray_by_id(TRAY) {
            f(&tray);
        }
    });
}
const POLL: Duration = Duration::from_secs(2);
/// How often the memory root is scanned for changes (ADR-0152 §6); start-up, the memory switches
/// and a moved root sync at once.
const MEMORY_POLL: Duration = Duration::from_secs(60);
/// A preview build (`scripts/preview_tray.sh`) runs beside the installed app on the same data to
/// show UI changes: it never changes production data, host configs or Skills, and never updates
/// or installs. Its display preferences and voice settings, keys and cache stay separate.
pub const PREVIEW: bool = option_env!("AGENTNAVE_PREVIEW").is_some();
pub const DOGFOOD: Option<&str> = option_env!("AGENTNAVE_DOGFOOD");

/// Preview writes only its own appearance and voice data. Other exceptions move the window,
/// re-probe CLIs in memory, check the release feed, open a rules file in the user's editor, or end an old CLI session the user confirmed.
/// Header values are ASCII; the page reads this back with decodeURIComponent.
fn percent_encode(text: &str) -> String {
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

fn update_blocks_new_work(method: &str, path: &str) -> bool {
    let route = path.split_once('?').map_or(path, |(r, _)| r);
    method == "POST"
        && matches!(
            route,
            "/app/bots/library/skills/save"
                | "/app/bots/library/skills/scan-folder"
                | "/app/bots/library/skills/delete"
                | "/app/bots/library/mcps/save"
                | "/app/bots/library/mcps/delete"
                | "/app/bots/library/mcps/test"
                | "/app/bots/library/bot-mcps"
                | "/app/bots/library/proposals/confirm"
                | "/app/bots/library/proposals/reject"
                | "/app/bots/memory/import"
                | "/app/bots/memory/save-profile"
                | "/app/memory/dream/run"
                | "/app/memory/dream/adopt"
                | "/app/memory/dream/dismiss"
                | "/app/memory/dream/undo"
                | "/app/accounts/login"
        )
}

fn preview_refuses(preview: bool, method: &str, path: &str) -> bool {
    preview
        && method != "GET"
        // The scoring page's player may ask for a scored video's headers alone; nothing is written.
        && !(method == "HEAD" && path.starts_with("/app/scores/"))
        && !(method == "POST"
            && ((cfg!(unix) && matches!(path, "/app/hosts/reload-copy" | "/app/hosts/stop-copy"))
                || path.starts_with("/app/video-packs/")
                // A sign-in terminal runs the user's own CLI and writes no App data.
                || path.starts_with("/app/terminal/")
                || matches!(
                    path,
                    "/app/preferences"
                        | "/app/usage/refresh"
                        | "/app/usage/quota/refresh"
                        | "/app/git-pr/refresh"
                        | "/app/git-pr/open-url"
                        | "/app/uninstall/cancel"
                        | "/app/alerts/test"
                        | "/settings/members"
                        | "/app/voice"
                        | "/app/voice/key"
                        | "/app/voice/speak"
                        | "/app/voice/cache"
                        | "/app/voice/cache/clear"
                        | "/app/voice/summary/models"
                        | "/app/voice/chatgpt/start"
                        | "/app/voice/chatgpt/sign-out"
                        | "/app/voice/player"
                        | "/app/voice/player/command"
                        | "/app/window/drag"
                        | "/app/window/zoom"
                        | "/app/window/minimize"
                        | "/app/window/close"
                        | "/app/update/check"
                        | "/app/rules/open"
                        | "/app/storage/open"
                        | "/app/theme/system"
                        | "/app/theme/light"
                        | "/app/theme/dark"
                        | "/app/projects/pick"
                        | "/app/projects/add"
                        | "/app/projects/remove"
                        | "/app/projects/rename"
                        | "/app/projects/pin"
                        | "/app/projects/order"
                        | "/app/chats/pin"
                )))
}

pub(crate) struct Tray {
    pub(crate) reader: Arc<Reader>,
    pub(crate) windows: WindowState,
}

fn main() {
    temp_dir::sanitize_startup_env();
    #[cfg(any(target_os = "macos", windows))]
    update::local::entry();
    uninstall::entry();
    #[cfg(target_os = "macos")]
    window::disable_smart_text_substitutions();
    proxy::apply();
    let reader = Arc::new(Reader::new(data_files::data_root()));
    #[cfg(target_os = "macos")]
    video_packs::http::start(data_files::data_root());
    let builder = tauri::Builder::default()
        .manage(uninstall::Uninstall::default())
        .plugin(tauri_plugin_single_instance::init(|app, args, _| {
            if !uninstall::forwarded(app, &args, false) {
                window::restore(app);
            }
        }))
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_autostart::init(
            tauri_plugin_autostart::MacosLauncher::LaunchAgent,
            None,
        ))
        .manage(preferences::runtime::Runtime::default())
        .manage(terminal::Terminals::default())
        .manage(bots::BotRuntime::default())
        .manage(git_pr::GitPr::default());
    let app = register_protocol(builder, reader.clone())
        .manage(Tray {
            reader: reader.clone(),
            windows: WindowState::default(),
        })
        .setup(move |app| setup(app, reader))
        .build(tauri::generate_context!())
        .expect("failed to start the AgentNave tray");
    app.run(|app, event| match event {
        // Closing the last window keeps the tray running; only "退出" ends the app.
        RunEvent::ExitRequested {
            api, code: None, ..
        } => api.prevent_exit(),
        // Like any regular app, launching it shows the main window. Opening it once the event
        // loop runs keeps its first requests from stalling behind start-up.
        RunEvent::Ready => {
            terminal::cleanup_legacy_artifacts();
            let args: Vec<_> = std::env::args().collect();
            if !uninstall::forwarded(app, &args, true)
                && preferences::general::current()["open_on_start"] == true
            {
                window::open(app, TRAY, "/chat/");
            }
        }
        RunEvent::WindowEvent {
            label,
            event: tauri::WindowEvent::CloseRequested { .. },
            ..
        } if label == TRAY => uninstall::cancel(app),
        RunEvent::Exit => {
            bots::shutdown(app);
            terminal::shutdown(app);
            preferences::runtime::shutdown(app);
            window::save_placement(app, true);
            uninstall::exited(app);
        }
        // A click on the Dock icon brings the main window back where it was left.
        #[cfg(target_os = "macos")]
        RunEvent::Reopen {
            has_visible_windows: false,
            ..
        } => window::restore(app),
        _ => {}
    });
}

fn poll(
    app: AppHandle,
    reader: Arc<Reader>,
    mut shown: Overview,
    mut memory_watcher: memory::Watcher,
) {
    let mut memory_scanned = Instant::now();
    let mut dream_poller = dream::AutoPoller::new();
    loop {
        thread::sleep(POLL);
        if !reader.uninstalling() {
            window::save_placement(&app, false);
        }
        let overview = reader.overview();
        if let Err(error) = preferences::runtime::refresh_working(&app, &overview) {
            eprintln!("Failed to apply general preferences: {error}");
        }
        if !PREVIEW && !reader.uninstalling() && memory_scanned.elapsed() >= MEMORY_POLL {
            memory_scanned = Instant::now();
            if memory_watcher.poll_if_changed() {
                reader.sync_memory_rules();
            }
            dream_poller.poll(&app, &reader, &overview);
        }
        if overview == shown {
            continue;
        }
        let tooltip = headline(&overview);
        with_tray(&app, move |tray| {
            let _ = tray.set_tooltip(Some(tooltip));
        });
        shown = overview;
    }
}

fn app_name_for(lang: &str, preview: bool, dogfood: bool) -> &'static str {
    if preview {
        preferences::general::text_for(lang, "AgentNave 预览", "AgentNave Preview")
    } else if dogfood {
        preferences::general::text_for(lang, "AgentNave 试跑", "AgentNave Dogfood")
    } else {
        "AgentNave"
    }
}

pub(crate) fn app_name() -> &'static str {
    app_name_for(
        preferences::general::current_language(),
        PREVIEW,
        DOGFOOD.is_some(),
    )
}

fn tray_title_for(lang: &str, preview: bool, dogfood: bool) -> &'static str {
    if preview {
        preferences::general::text_for(lang, "预览", "Preview")
    } else if dogfood {
        preferences::general::text_for(lang, "试跑", "Dogfood")
    } else {
        ""
    }
}

fn tray_title() -> &'static str {
    tray_title_for(
        preferences::general::current_language(),
        PREVIEW,
        DOGFOOD.is_some(),
    )
}

fn headline_for(lang: &str, overview: &Overview, preview: bool, dogfood: bool) -> String {
    let app_name = app_name_for(lang, preview, dogfood);
    if overview.missing {
        return format!(
            "{app_name} · {}",
            preferences::general::text_for(lang, "尚未找到工作室数据", "Studio data not found yet")
        );
    }
    format!(
        "{app_name} · {} {}",
        preferences::general::text_for(lang, "运行中", "Running"),
        overview.at_work
    )
}

fn headline(overview: &Overview) -> String {
    headline_for(
        preferences::general::current_language(),
        overview,
        PREVIEW,
        DOGFOOD.is_some(),
    )
}

pub(crate) fn refresh_tray_chrome(app: &AppHandle, overview: &Overview) {
    let tooltip = headline(overview);
    let title = tray_title();
    with_tray(app, move |tray| {
        let _ = tray.set_tooltip(Some(tooltip));
        let _ = tray.set_title(Some(title));
    });
}

pub(crate) fn browse_address(address: &str) {
    window::browse_address(address);
}

fn register_protocol(
    builder: tauri::Builder<tauri::Wry>,
    served: Arc<Reader>,
) -> tauri::Builder<tauri::Wry> {
    builder.register_asynchronous_uri_scheme_protocol(SCHEME, move |ctx, request, responder| {
        let reader = served.clone();
        let app = ctx.app_handle().clone();
        let path = match request.uri().path() {
            // These routes read their query.
            path if matches!(
                path,
                "/app/storage/preview" | "/app/accounts/status" | "/app/decision-models"
            ) || path.starts_with("/app/terminal/")
                || path.starts_with("/app/bots/") =>
            {
                request
                    .uri()
                    .path_and_query()
                    .map_or(path, |path| path.as_str())
                    .to_owned()
            }
            path => path.to_owned(),
        };
        let label = ctx.webview_label().to_owned();
        // xterm.js lays out the terminal with <style> elements; scripts stay local everywhere.
        let csp = if path.starts_with("/terminal/") {
            TERMINAL_CSP
        } else {
            CSP
        };
        let flag = |name: &str| {
            request
                .uri()
                .query()
                .is_some_and(|query| query.split('&').any(|pair| pair == name))
        };
        let quiet = flag("quiet=1");
        let service_only = flag("service=1");
        thread::spawn(move || {
            let reply = ProtocolRequest {
                app,
                reader,
                label,
                path,
                quiet,
                service_only,
                request,
            }
            .reply();
            let mut response = Response::builder();
            if let Some(notice) = &reply.notice {
                response = response.header("X-AgentNave-Notice", percent_encode(notice));
            }
            for (name, value) in &reply.headers {
                response = response.header(*name, value);
            }
            let response = response
                .status(reply.status)
                .header(header::CONTENT_TYPE, reply.content_type)
                .header(header::CACHE_CONTROL, reply.cache_control)
                .header(header::X_CONTENT_TYPE_OPTIONS, "nosniff")
                .header(header::REFERRER_POLICY, "no-referrer")
                .header(header::CONTENT_SECURITY_POLICY, csp)
                .body(reply.body)
                .expect("static response headers are valid");
            responder.respond(response);
        });
    })
}

fn setup(app: &mut tauri::App, reader: Arc<Reader>) -> Result<(), Box<dyn std::error::Error>> {
    // A regular app: it has a Dock icon and can be kept in the Dock; the menu bar icon stays.
    #[cfg(target_os = "macos")]
    app.set_activation_policy(tauri::ActivationPolicy::Regular);
    let handle = app.handle();
    preferences::general::refresh_language();
    // Before anything writes to the data root, which tells a new install from an earlier one.
    rules::language::ensure_saved(reader.root());
    power::watch(handle.clone());
    if let Err(error) = preferences::autostart::repair(handle) {
        eprintln!("Failed to repair launch-at-login path: {error}");
    }
    // Before any Bot page or room reads a Bot home (ADR-0152); the preview never moves real data.
    let home = dirs::home_dir().unwrap_or_default();
    let mut memory_watcher = memory::Watcher::new(reader.root(), &home);
    // Before any rules or seat reads: the first run of the seat table (ADR-0155).
    seats::prepare(reader.root());
    if !PREVIEW {
        if memory::enabled(reader.root()) {
            memory::ensure_initialized(reader.root(), &home);
        }
        bots::roots::run(reader.root());
        memory_watcher.startup_sync();
        for failure in memory::clean::sync(reader.root(), &home, &[]) {
            eprintln!("Failed to sync isolated environment memory block: {failure}");
        }
    }
    let host_context = hosts::Context::live(handle.path().app_data_dir()?);
    let takeover = reader.clone();
    window::build_panel(handle)?;
    let overview = reader.overview();
    let menu = preferences::runtime::menu(handle)?;
    if let Err(error) = preferences::runtime::apply(handle) {
        eprintln!("Failed to apply general preferences: {error}");
    }
    TrayIconBuilder::with_id(TRAY)
        .icon(badge::initial(
            badge::count(&overview, preferences::general::current),
            &preferences::general::current(),
        ))
        .icon_as_template(true)
        .tooltip(headline(&overview))
        .title(tray_title())
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id().as_ref() {
            "open" => window::restore(app),
            "settings" => window::open(app, TRAY, "/settings/"),
            "update" if !PREVIEW && DOGFOOD.is_none() => window::open(app, TRAY, UPDATE_PAGE),
            "quit" => app.exit(0),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| match event {
            TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Down,
                ..
            } => window::press_icon(tray.app_handle()),
            TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                rect,
                ..
            } => {
                badge::drip(tray.app_handle(), &preferences::general::current());
                if preferences::general::current()["tray_click"] == "office" {
                    window::hide_visible_panel(tray.app_handle());
                    window::open(tray.app_handle(), TRAY, "/chat/");
                } else {
                    window::toggle_panel(tray.app_handle(), rect);
                }
            }
            _ => {}
        })
        .build(app)?;
    let handle = handle.clone();
    let checker = handle.clone();
    let resumer = handle.clone();
    let installer = handle.clone();
    thread::spawn(move || {
        let shell = takeover.probe_tools(&host_context);
        // A failed shell probe falls back to default tool dirs, where a service installed elsewhere
        // would look missing; auto-install only trusts a probe that answered.
        let probed = shell.is_ok();
        thread::spawn(move || {
            takeover.configure_hosts(host_context, shell);
            // Refreshing repairs host configs and reinstalls Skills; that stays with the installed app.
            if !PREVIEW {
                takeover.refresh_hosts();
                if probed && DOGFOOD.is_none() {
                    update::install_missing(&installer);
                }
            }
            // After the repair, which settles each boss's status; probing the CLIs takes a while.
            takeover.prepare_members();
        });
        if !PREVIEW && DOGFOOD.is_none() {
            thread::spawn(move || {
                loop {
                    update::auto_check(&checker);
                    thread::sleep(update::POLL);
                }
            });
            update::resume(&resumer);
        }
    });
    usage::start(reader.clone());
    // The preview never writes the real data root.
    if !PREVIEW {
        library::inventory::start(reader.clone());
    }
    isolated::cleanup::start(handle.clone(), reader.clone());
    dream::settle_interrupted(reader.root());
    alerts::start(handle.clone(), reader.clone());
    thread::spawn(move || poll(handle, reader, overview, memory_watcher));
    Ok(())
}

struct ProtocolRequest {
    app: AppHandle,
    reader: Arc<Reader>,
    label: String,
    path: String,
    quiet: bool,
    service_only: bool,
    request: tauri::http::Request<Vec<u8>>,
}

impl ProtocolRequest {
    fn reply(&self) -> response::Response {
        let Self {
            app,
            reader,
            label,
            path,
            quiet,
            service_only,
            ..
        } = self;
        let (quiet, service_only) = (*quiet, *service_only);
        let method = self.request.method().as_str();
        let action = self
            .request
            .headers()
            .get("X-AgentNave-Action")
            .and_then(|v| v.to_str().ok());
        match (method, path.as_str()) {
            _ if preview_refuses(PREVIEW, method, path) => response::Response::error(
                403,
                preferences::general::text(
                    "预览版只读：请在正式版里保存改动",
                    "Preview builds are read-only; save changes in the release app",
                ),
            ),
            ("GET", path) if path.starts_with("/art/video/") => reader.video_asset(
                path,
                self.request
                    .headers()
                    .get(header::RANGE)
                    .and_then(|v| v.to_str().ok()),
            ),
            _ if path == "/app/video-packs" || path.starts_with("/app/video-packs/") => {
                reader.video_packs_request(Some(app), method, path, action, self.request.body())
            }
            _ if path == "/app/uninstall" || path.starts_with("/app/uninstall/") => {
                uninstall::request(app, reader, method, path, action, self.request.body())
            }
            _ if reader.uninstalling() && method != "GET" && !path.starts_with("/app/window/") => {
                response::Response::error(
                    409,
                    preferences::general::text(
                        "卸载已开始，请完成卸载或重新打开 App",
                        "Uninstall has started; finish uninstalling or reopen the app",
                    ),
                )
            }
            _ if !PREVIEW
                && update_blocks_new_work(method, path)
                && let Some(msg) = update::new_work_blocked(app, reader.root()) =>
            {
                response::Response::error(409, &msg)
            }
            _ if path == "/app/bots" || path.starts_with("/app/bots/") => {
                bots::request(app, reader, method, path, action, self.request.body())
            }
            _ if path.starts_with("/app/terminal/") => {
                terminal::request(app, method, path, action, self.request.body())
            }
            _ if path == "/app/accounts" || path.starts_with("/app/accounts/") => {
                reader.accounts_request(Some(app), method, path, action, self.request.body())
            }
            _ if path == "/app/projects" || path.starts_with("/app/projects/") => {
                reader.projects_request(Some(app), method, path, action, self.request.body())
            }
            _ if path == "/app/usage" || path.starts_with("/app/usage/") => {
                usage::request(reader, method, path, self.request.uri().query(), action)
            }
            _ if path == "/app/scores" || path.starts_with("/app/scores/") => scores::request(
                reader,
                method,
                path,
                self.request.uri().query(),
                self.request
                    .headers()
                    .get(header::RANGE)
                    .and_then(|v| v.to_str().ok()),
            ),
            _ if path == "/app/seat-picks" || path.starts_with("/app/seat-picks/") => {
                seat_picks::request(reader, method, path)
            }
            _ if path.starts_with("/app/git-pr/") => {
                git_pr::request(app, reader, method, path, action, self.request.body())
            }
            _ if path == "/app/memory/dream" || path.starts_with("/app/memory/dream/") => {
                dream::request(app, reader, method, path, action, self.request.body())
            }
            _ if path == "/app/isolated/cleanup" || path == "/app/isolated/cleanup/run" => {
                isolated::cleanup::request(app, reader, method, path, action)
            }
            ("GET", "/app/status") => response::Response::json(&update::status(app)),
            (_, "/app/alerts/test") => alerts::test(app, method, action),
            // Whether the page's maximize button should read as maximize or restore.
            ("GET", "/app/window/state") => {
                let maximized = app
                    .get_webview_window(label)
                    .and_then(|window| window.is_maximized().ok())
                    .unwrap_or(false);
                response::Response::json(&serde_json::json!({ "maximized": maximized }))
            }
            // The top bar moves, zooms, minimizes and closes its window, as a native title
            // bar would; the main window draws no title bar of its own.
            (
                _,
                "/app/window/drag"
                | "/app/window/zoom"
                | "/app/window/minimize"
                | "/app/window/close",
            ) => response::action(method, action, || {
                match (WindowAction::of(path), app.get_webview_window(label)) {
                    (Some(step), Some(window)) => {
                        step.run(&window);
                        response::Response::json(&serde_json::json!({"ok": true}))
                    }
                    _ => response::Response::error(
                        404,
                        preferences::general::text("找不到窗口", "Window not found"),
                    ),
                }
            }),
            ("POST", "/app/window/panel") if label == window::PANEL => {
                response::action(method, action, || {
                    match serde_json::from_slice::<serde_json::Value>(self.request.body())
                        .ok()
                        .and_then(|body| body["height"].as_f64())
                    {
                        Some(height) => {
                            window::fit_panel(app, height);
                            response::Response::json(&serde_json::json!({"ok": true}))
                        }
                        None => response::Response::error(
                            400,
                            preferences::general::text("高度格式不对", "Invalid height format"),
                        ),
                    }
                })
            }
            // Native appearance (the panel's glass, window buttons) follows the page's theme.
            (_, "/app/theme/system" | "/app/theme/light" | "/app/theme/dark") => {
                response::action(method, action, || {
                    let choice = path.rsplit('/').next().unwrap_or("system");
                    match preferences::runtime::save(
                        app,
                        &serde_json::json!({"general": {"theme": choice}}),
                    ) {
                        Ok(_) => response::Response::json(&serde_json::json!({"ok": true})),
                        Err(error) => response::Response::error(400, &error),
                    }
                })
            }
            ("POST", "/app/voice/player/command")
                if let Some(refused) = voice::extension_refusal(reader.root(), path) =>
            {
                refused
            }
            (_, "/app/voice/player" | "/app/voice/player/command") => {
                voice::player::request(app, label, method, path, action, self.request.body())
            }
            (_, "/app/memory/pick") => settings::pick_dir(Some(app), method, action, true),
            (_, "/app/preferences") => {
                preferences::runtime::request(app, method, action, self.request.body())
            }
            ("GET", "/settings/members") => reader.members(false),
            (_, "/settings/members") => response::action(method, action, || reader.members(true)),
            (_, "/app/service/install") => response::action(method, action, || {
                response::Response::json(&update::install_service_now(app))
            }),
            (_, "/app/update/check") => response::action(method, action, || {
                response::Response::json(&update::check_now(app, !quiet))
            }),
            (_, "/app/update/apply") => response::action(method, action, || {
                response::Response::json(&update::apply(app, service_only))
            }),
            _ => reader.request(method, path, action, self.request.body()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preview_build_refuses_library_writes() {
        for path in [
            "/app/bots/library/skills/save",
            "/app/bots/library/mcps/save",
            "/app/bots/library/proposals/confirm",
            "/app/bots/library/proposals/reject",
        ] {
            assert!(preview_refuses(true, "POST", path));
            assert!(!preview_refuses(true, "GET", "/app/bots/library"));
        }
    }

    #[test]
    fn a_preview_build_refuses_every_write_but_moving_its_window() {
        for (method, path) in [
            ("POST", "/app/uninstall"),
            ("POST", "/app/members"),
            ("POST", "/app/members/toggle"),
            ("POST", "/app/seats"),
            ("POST", "/app/decision-key"),
            ("POST", "/app/t3-seats"),
            ("POST", "/app/review-slots"),
            ("POST", "/app/review-settings"),
            ("POST", "/app/provider-health/clear"),
            ("POST", "/app/accounts/create"),
            ("POST", "/app/accounts/link"),
            ("POST", "/app/accounts/rename"),
            ("POST", "/app/accounts/login"),
            ("POST", "/app/accounts/remove"),
            ("POST", "/app/settings"),
            ("POST", "/app/memory/pick"),
            ("POST", "/app/memory/relocate"),
            ("POST", "/app/memory/open"),
            ("POST", "/app/memory/delete-line"),
            ("POST", "/app/memory/pages/create"),
            ("POST", "/app/memory/pages/describe"),
            ("POST", "/app/memory/pages/disable"),
            ("POST", "/app/memory/pages/delete"),
            ("POST", "/app/memory/dream/settings"),
            ("POST", "/app/memory/dream/run"),
            ("POST", "/app/memory/dream/adopt"),
            ("POST", "/app/memory/dream/dismiss"),
            ("POST", "/app/memory/dream/undo"),
            ("POST", "/app/memory/dream/open"),
            ("POST", "/app/characters/gpt"),
            ("POST", "/app/service/install"),
            ("POST", "/app/update/apply"),
            ("POST", "/app/cli-updates/update"),
            ("POST", "/app/workspaces/handoff"),
            ("POST", "/app/conversations/delete"),
            ("POST", "/app/conversations/rename"),
            ("POST", "/app/workspaces/forget"),
            ("POST", "/app/storage/cleanup"),
            ("POST", "/app/conversations/c/body/entry/0"),
            ("POST", "/app/workspaces/cancel-handoff"),
            ("POST", "/app/workspaces/mark-taken-over"),
            ("POST", "/app/isolated/inspect"),
            ("POST", "/app/isolated/delete"),
            ("POST", "/app/isolated/cleanup/run"),
            ("DELETE", "/app/chats/x"),
            ("DELETE", "/settings/members"),
            ("POST", "/app/bots/save"),
            ("POST", "/app/bots/delete"),
            ("POST", "/app/bots/root"),
            ("POST", "/app/bots/rooms/save"),
            ("POST", "/app/bots/rooms/delete"),
            ("POST", "/app/bots/terminal"),
            ("POST", "/app/bots/rooms/send"),
            ("POST", "/app/bots/rooms/cancel"),
            ("POST", "/app/bots/rooms/answer-prompt"),
            ("POST", "/app/bots/memory/save-profile"),
            ("POST", "/app/bots/memory/import"),
            ("POST", "/app/bots/skills/pick-root"),
            ("POST", "/app/bots/skills/pick-file"),
            ("POST", "/app/bots/skills/relink"),
        ] {
            assert!(preview_refuses(true, method, path), "{method} {path}");
            assert!(!preview_refuses(false, method, path), "{method} {path}");
        }
        for path in [
            "/app/preferences",
            "/app/usage/refresh",
            "/app/usage/quota/refresh",
            "/app/git-pr/refresh",
            "/app/git-pr/open-url",
            "/app/alerts/test",
            "/settings/members",
            "/app/voice",
            "/app/voice/key",
            "/app/voice/speak",
            "/app/voice/cache",
            "/app/voice/cache/clear",
            "/app/voice/summary/models",
            "/app/voice/chatgpt/start",
            "/app/voice/chatgpt/sign-out",
        ] {
            assert!(!preview_refuses(true, "POST", path));
        }
        assert!(preview_refuses(true, "POST", "/app/voice/unknown"));
        assert!(!preview_refuses(
            true,
            "GET",
            "/app/conversations/c/body/entry/0"
        ));
        assert!(!preview_refuses(true, "GET", "/settings/members"));
        assert!(!preview_refuses(true, "GET", "/app/t3-seats"));
        assert!(!preview_refuses(true, "GET", "/app/review-slots"));
        assert!(!preview_refuses(true, "GET", "/app/review-settings"));
        assert!(!preview_refuses(
            true,
            "HEAD",
            "/app/scores/score-0123456789ab/media/v"
        ));
        assert!(!preview_refuses(true, "GET", "/app/seat-picks"));
        assert!(preview_refuses(true, "HEAD", "/app/usage"));
        assert!(!preview_refuses(true, "GET", "/app/accounts"));
        assert!(!preview_refuses(
            true,
            "GET",
            "/app/decision-models?provider=custom"
        ));
        assert!(!preview_refuses(true, "GET", "/app/accounts/status?id=a1"));
        assert!(!preview_refuses(true, "GET", "/app/bots"));
        assert!(!preview_refuses(
            true,
            "GET",
            "/app/bots/memory?scope=private&bot=editor"
        ));
        assert!(!preview_refuses(
            true,
            "GET",
            "/app/bots/memory/recall?bot=editor&query=rust&limit=20"
        ));
        assert!(!preview_refuses(true, "POST", "/app/window/drag"));
        assert!(!preview_refuses(true, "POST", "/app/window/minimize"));
        assert!(!preview_refuses(true, "POST", "/app/window/close"));
        assert!(!preview_refuses(true, "POST", "/app/update/check"));
        assert!(!preview_refuses(true, "POST", "/app/uninstall/cancel"));
        assert!(!preview_refuses(true, "POST", "/app/rules/open"));
        assert!(!preview_refuses(true, "POST", "/app/storage/open"));
        assert!(!preview_refuses(
            true,
            "GET",
            "/app/storage/preview?days=30"
        ));
        assert!(!preview_refuses(true, "POST", "/app/theme/dark"));
        assert!(!preview_refuses(true, "POST", "/app/terminal/input"));
        assert!(!preview_refuses(true, "POST", "/app/terminal/close"));
        assert!(!preview_refuses(true, "POST", "/app/projects/pick"));
        assert!(!preview_refuses(true, "POST", "/app/projects/add"));
        assert!(!preview_refuses(true, "POST", "/app/projects/remove"));
        assert!(!preview_refuses(true, "POST", "/app/projects/rename"));
        assert!(!preview_refuses(true, "POST", "/app/projects/pin"));
        assert!(!preview_refuses(true, "POST", "/app/projects/order"));
        assert!(!preview_refuses(true, "POST", "/app/chats/pin"));
        assert!(preview_refuses(true, "POST", "/app/projects/unknown"));
        assert!(preview_refuses(true, "POST", "/app/chats/unknown"));
        assert_eq!(
            preview_refuses(true, "POST", "/app/hosts/reload-copy"),
            !cfg!(unix)
        );
        for blocked in [
            "/app/bots/memory/import",
            "/app/bots/library/skills/save",
            "/app/bots/library/mcps/save",
            "/app/bots/library/proposals/confirm",
            "/app/bots/library/proposals/reject",
            "/app/memory/dream/run",
            "/app/memory/dream/adopt",
            "/app/memory/dream/dismiss",
            "/app/memory/dream/undo",
            "/app/accounts/login",
        ] {
            assert!(update_blocks_new_work("POST", blocked), "{blocked}");
        }
        for allowed in [
            "/app/bots/memory/dismiss-import",
            "/app/terminal/input?session=1",
            "/app/terminal/close?session=1",
            "/app/update/apply",
        ] {
            assert!(!update_blocks_new_work("POST", allowed), "{allowed}");
        }
        assert_eq!(
            preview_refuses(true, "POST", "/app/hosts/stop-copy"),
            !cfg!(unix)
        );
    }

    fn has_cjk_or_fullwidth(s: &str) -> bool {
        s.chars().any(|c| {
            matches!(
                c,
                '\u{3000}'..='\u{303F}'
                    | '\u{3400}'..='\u{4DBF}'
                    | '\u{4E00}'..='\u{9FFF}'
                    | '\u{FF00}'..='\u{FFEF}'
            )
        })
    }

    #[test]
    fn tray_names_and_headlines_are_bilingual() {
        assert_eq!(app_name_for("zh", false, false), "AgentNave");
        assert_eq!(app_name_for("en", false, false), "AgentNave");
        assert_eq!(app_name_for("zh", true, false), "AgentNave 预览");
        assert_eq!(app_name_for("en", true, false), "AgentNave Preview");
        assert_eq!(app_name_for("zh", false, true), "AgentNave 试跑");
        assert_eq!(app_name_for("en", false, true), "AgentNave Dogfood");

        assert_eq!(tray_title_for("zh", false, false), "");
        assert_eq!(tray_title_for("en", false, false), "");
        assert_eq!(tray_title_for("zh", true, false), "预览");
        assert_eq!(tray_title_for("en", true, false), "Preview");
        assert_eq!(tray_title_for("zh", false, true), "试跑");
        assert_eq!(tray_title_for("en", false, true), "Dogfood");

        let mut missing = Overview::default();
        missing.missing = true;
        let mut working = Overview::default();
        working.at_work = 3;
        assert_eq!(
            headline_for("zh", &missing, false, false),
            "AgentNave · 尚未找到工作室数据"
        );
        assert_eq!(
            headline_for("en", &missing, false, false),
            "AgentNave · Studio data not found yet"
        );
        assert_eq!(
            headline_for("zh", &working, true, false),
            "AgentNave 预览 · 运行中 3"
        );
        assert_eq!(
            headline_for("en", &working, true, false),
            "AgentNave Preview · Running 3"
        );
        assert_eq!(
            headline_for("zh", &working, false, true),
            "AgentNave 试跑 · 运行中 3"
        );
        assert_eq!(
            headline_for("en", &working, false, true),
            "AgentNave Dogfood · Running 3"
        );
        for en in [
            app_name_for("en", true, false).to_owned(),
            app_name_for("en", false, true).to_owned(),
            tray_title_for("en", true, false).to_owned(),
            tray_title_for("en", false, true).to_owned(),
            headline_for("en", &missing, true, false),
            headline_for("en", &working, false, true),
        ] {
            assert!(!has_cjk_or_fullwidth(&en), "{en}");
        }
    }
}
