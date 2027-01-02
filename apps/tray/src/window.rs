//! Window creation, placement, visibility state and native browser handoff.

use std::path::PathBuf;
use std::process::Command;
use std::sync::Mutex;
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::{Duration, Instant};

use tauri::webview::{NewWindowResponse, PageLoadEvent};
use tauri::{
    AppHandle, LogicalPosition, Manager, Rect, Url, WebviewUrl, WebviewWindow,
    WebviewWindowBuilder, WindowEvent,
};

use crate::{PREVIEW, SCHEME, TRAY, navigation, preferences, update, voice};

pub(crate) const PANEL: &str = "panel";
pub(crate) const UPDATE_PAGE: &str = "/chat/?check-update";

/// The panel at its tallest; it is only as tall as what it shows (`fit_panel`).
const PANEL_SIZE: (f64, f64) = (540.0, 640.0);
const PANEL_MIN_HEIGHT: f64 = 120.0;
/// How tall it opens the first time, before its page has said: one office at work and the latest others.
const PANEL_FIRST_HEIGHT: f64 = 282.0;
/// Matches `--panel-radius` in panel.css, close to the system's menu bar popovers.
#[cfg(target_os = "macos")]
const PANEL_RADIUS: f64 = 16.0;
const MAIN_SIZE: (f64, f64) = (1440.0, 900.0);
const MAIN_MIN: (f64, f64) = (420.0, 480.0);
/// A click on the tray icon may first blur the open panel; this keeps that click from reopening it.
const REOPEN_GUARD: Duration = Duration::from_millis(300);
/// How long the main window must hold still before its size counts as the one it was left at.
const SETTLE: Duration = Duration::from_millis(500);

#[derive(Default)]
pub(crate) struct WindowState {
    /// When a loss of focus last hid the panel.
    panel_blurred: Mutex<Option<Instant>>,
    /// When the click now on the tray icon began (macOS).
    icon_pressed: Mutex<Option<Instant>>,
    /// The panel's height once its page has said one, and the icon it last opened under.
    panel_fit: Mutex<(Option<f64>, Option<Rect>)>,
    placements: Mutex<Placements>,
}

/// What the page's top bar asks of its window. The bar is the title bar on every platform, so it
/// moves, zooms, minimizes and closes the window the way the system's own title bar would.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum WindowAction {
    Drag,
    Zoom,
    Minimize,
    Close,
}

impl WindowAction {
    /// The action a request names, or `None` for any other path.
    pub(crate) fn of(path: &str) -> Option<Self> {
        Some(match path {
            "/app/window/drag" => Self::Drag,
            "/app/window/zoom" => Self::Zoom,
            "/app/window/minimize" => Self::Minimize,
            "/app/window/close" => Self::Close,
            _ => return None,
        })
    }

    pub(crate) fn run(self, window: &WebviewWindow) {
        let done = match self {
            Self::Drag => window.start_dragging(),
            Self::Zoom if window.is_maximized().unwrap_or(false) => window.unmaximize(),
            Self::Zoom => window.maximize(),
            Self::Minimize => window.minimize(),
            // The panel is built once and only ever hidden: Escape in its page puts it away.
            Self::Close if window.label() == PANEL => {
                hide_visible_panel(window.app_handle());
                Ok(())
            }
            Self::Close => window.close(),
        };
        let _ = done;
    }
}

pub(crate) fn url(path: &str) -> Url {
    let base = if cfg!(any(windows, target_os = "android")) {
        format!("http://{SCHEME}.localhost")
    } else {
        format!("{SCHEME}://localhost")
    };
    Url::parse(&base)
        .and_then(|base| base.join(path))
        .expect("tray routes are valid paths")
}

pub(crate) fn ours(target: &Url) -> bool {
    let base = url("/");
    target.scheme() == base.scheme() && target.host_str() == base.host_str()
}

pub(crate) fn allowed(target: &Url) -> bool {
    ours(target)
}

/// Preserve member anchors and explicit preview parameters when leaving the panel.
pub(crate) fn destination(target: &Url) -> String {
    let mut path = target.path().to_owned();
    if let Some(query) = target.query() {
        path.push('?');
        path.push_str(query);
    }
    if let Some(fragment) = target.fragment() {
        path.push('#');
        path.push_str(fragment);
    }
    path
}

/// The menu bar panel: created hidden at start, so a click shows it at once.
pub(crate) fn build_panel(app: &AppHandle) -> tauri::Result<()> {
    let glass = cfg!(target_os = "macos");
    let handle = app.clone();
    let builder = WebviewWindowBuilder::new(
        app,
        PANEL,
        WebviewUrl::CustomProtocol(url(if glass { "/panel/?glass" } else { "/panel/" })),
    )
    .title(crate::app_name())
    .inner_size(PANEL_SIZE.0, PANEL_FIRST_HEIGHT)
    .resizable(false)
    .decorations(false)
    .always_on_top(true)
    .skip_taskbar(true)
    .visible(false)
    .on_page_load(|window, payload| {
        if payload.event() == PageLoadEvent::Finished {
            set_window_hidden(&window, !window.is_visible().unwrap_or(false));
        }
    })
    .on_navigation(move |target| {
        // Panel links name workbench routes or app actions; none navigates the panel itself.
        if !ours(target) || target.path().starts_with("/panel/") {
            return ours(target);
        }
        let (app, path) = (handle.clone(), target.path().to_owned());
        let destination = destination(target);
        thread::spawn(move || match path.as_str() {
            // The panel stays open: its notice shows the progress or "已复制".
            "/app/update" | "/app/upgrade-service" if crate::DOGFOOD.is_some() => {}
            "/app/upgrade-service" if PREVIEW => {}
            "/app/update" => open(&app, TRAY, UPDATE_PAGE),
            "/app/upgrade-service" => update::upgrade_service(&app),
            "/app/copy-service-command" => update::copy_service_command(&app),
            _ => {
                if let Some(panel) = app.get_webview_window(PANEL) {
                    let _ = panel.hide();
                    set_window_hidden(&panel, true);
                }
                if path == "/app/quit" {
                    app.exit(0);
                } else {
                    open(&app, TRAY, &destination);
                }
            }
        });
        false
    });
    #[cfg(target_os = "macos")]
    let builder = builder.transparent(true).effects(
        tauri::window::EffectsBuilder::new()
            .effect(tauri::window::Effect::Popover)
            .state(tauri::window::EffectState::Active)
            .build(),
    );
    let panel = builder.build()?;
    #[cfg(target_os = "macos")]
    round_panel(&panel);
    let blurred = app.clone();
    panel.on_window_event(move |event| {
        if let WindowEvent::Focused(false) = event {
            hide_panel(&blurred);
        }
    });
    #[cfg(target_os = "macos")]
    hide_panel_on_outside_click(app);
    Ok(())
}

/// Clip the whole window, glass and page together: the glass view's own radius is lost
/// where it reaches past the window's bottom edge.
#[cfg(target_os = "macos")]
fn round_panel(panel: &WebviewWindow) {
    use objc2::msg_send;
    use objc2::runtime::AnyObject;
    let Ok(view) = panel.ns_view() else {
        return;
    };
    // SAFETY: setup runs on the main thread and the window keeps its content view alive.
    unsafe {
        let view = &*view.cast::<AnyObject>();
        let _: () = msg_send![view, setWantsLayer: true];
        let layer: *mut AnyObject = msg_send![view, layer];
        if let Some(layer) = layer.as_ref() {
            let _: () = msg_send![layer, setCornerRadius: PANEL_RADIUS];
            let _: () = msg_send![layer, setMasksToBounds: true];
        }
    }
}

/// Hide on losing focus. The time guards the reopen: a click on the tray icon may first blur the
/// panel, then toggle it, and that toggle must not show it again.
pub(crate) fn hide_panel(app: &AppHandle) {
    if hide_visible_panel(app) {
        *app.state::<crate::Tray>()
            .windows
            .panel_blurred
            .lock()
            .unwrap() = Some(Instant::now());
    }
}

/// Whether the panel was showing.
pub(crate) fn hide_visible_panel(app: &AppHandle) -> bool {
    let Some(panel) = app.get_webview_window(PANEL) else {
        return false;
    };
    let shown = panel.is_visible().unwrap_or(false);
    if shown {
        let _ = panel.hide();
        set_window_hidden(&panel, true);
    }
    shown
}

/// Recent macOS may refuse to activate the app when its menu bar icon is clicked, so the
/// panel never becomes key and never loses focus. A global monitor sees the presses sent to
/// other processes: never those in the panel, but where the system hosts menu bar icons in a
/// process of its own (seen on macOS 27.2) also those on ours. That press is the start of a
/// click whose end toggles the panel, so it is left to it. Any other press is a click
/// elsewhere, which sets no reopen guard, not even through the blur it may have caused: the
/// next click on the icon opens the panel at once.
#[cfg(target_os = "macos")]
fn hide_panel_on_outside_click(app: &AppHandle) {
    use objc2_app_kit::{NSEvent, NSEventMask, NSEventType};
    let app = app.clone();
    let handler = block2::RcBlock::new(move |event: std::ptr::NonNull<NSEvent>| {
        // SAFETY: the event lives as long as this call.
        let event = unsafe { event.as_ref() };
        // Without a window of ours, an event's place is already the one on screen.
        if event.r#type() == NSEventType::LeftMouseDown
            && icon_frame(&app).is_some_and(|icon| on_icon(event.locationInWindow(), icon))
        {
            return;
        }
        hide_visible_panel(&app);
        *app.state::<crate::Tray>()
            .windows
            .panel_blurred
            .lock()
            .unwrap() = None;
    });
    let mask =
        NSEventMask::LeftMouseDown | NSEventMask::RightMouseDown | NSEventMask::OtherMouseDown;
    // The monitor lives as long as the app.
    std::mem::forget(NSEvent::addGlobalMonitorForEventsMatchingMask_handler(
        mask, &handler,
    ));
}

/// Where the menu bar icon is, up to the top of its screen, in the screen coordinates of mouse events.
#[cfg(target_os = "macos")]
fn icon_frame(app: &AppHandle) -> Option<objc2_core_foundation::CGRect> {
    use objc2::msg_send;
    use objc2::runtime::AnyObject;
    use objc2_core_foundation::CGRect;
    app.tray_by_id(TRAY)?
        .with_inner_tray_icon(|tray| {
            let item = tray.ns_status_item()?;
            // SAFETY: tauri runs this on the main thread; the item keeps its button and the
            // button its window, neither of which is kept past this call.
            unsafe {
                let button: *mut AnyObject = msg_send![&*item, button];
                let window: *mut AnyObject = msg_send![button.as_ref()?, window];
                let window = window.as_ref()?;
                let mut icon: CGRect = msg_send![window, frame];
                let screen: *mut AnyObject = msg_send![window, screen];
                if let Some(screen) = screen.as_ref() {
                    let screen: CGRect = msg_send![screen, frame];
                    let top = screen.origin.y + screen.size.height;
                    icon.size.height = icon.size.height.max(top - icon.origin.y);
                }
                Some(icon)
            }
        })
        .ok()
        .flatten()
}

/// Whether a point lies on the icon. Its upper edge counts: that is where the pointer is at the
/// very top of the screen. Another screen may be above it.
#[cfg(target_os = "macos")]
fn on_icon(at: objc2_core_foundation::CGPoint, icon: objc2_core_foundation::CGRect) -> bool {
    (icon.origin.x..icon.origin.x + icon.size.width).contains(&at.x)
        && (icon.origin.y..=icon.origin.y + icon.size.height).contains(&at.y)
}

/// A click on the tray icon begins. On macOS the reopen guard counts from here, so that holding
/// the button changes nothing; elsewhere it counts from the click's end.
pub(crate) fn press_icon(app: &AppHandle) {
    if cfg!(target_os = "macos") {
        *app.state::<crate::Tray>()
            .windows
            .icon_pressed
            .lock()
            .unwrap() = Some(Instant::now());
    }
}

/// Whether the click that began at `pressed` is what took the focus from the panel at `blurred`,
/// just before that press was heard of or at any time since.
fn click_blurred(blurred: Instant, pressed: Instant) -> bool {
    pressed.saturating_duration_since(blurred) < REOPEN_GUARD
}

pub(crate) fn toggle_panel(app: &AppHandle, icon: Rect) {
    let (blurred, pressed) = {
        let state = app.state::<crate::Tray>();
        let blurred = *state.windows.panel_blurred.lock().unwrap();
        (blurred, state.windows.icon_pressed.lock().unwrap().take())
    };
    let Some(panel) = app.get_webview_window(PANEL) else {
        return;
    };
    if panel.is_visible().unwrap_or(false) {
        let _ = panel.hide();
        set_window_hidden(&panel, true);
        return;
    }
    let pressed = pressed.unwrap_or_else(Instant::now);
    if blurred.is_some_and(|at| click_blurred(at, pressed)) {
        return;
    }
    let height = {
        let state = app.state::<crate::Tray>();
        let mut fit = state.windows.panel_fit.lock().unwrap();
        fit.1 = Some(icon);
        fit.0.unwrap_or(PANEL_FIRST_HEIGHT)
    };
    place(&panel, icon, height);
    let _ = panel.show();
    set_window_hidden(&panel, false);
    let _ = panel.set_focus();
}

/// The height the panel takes for content of `wanted` points.
fn panel_height(wanted: f64) -> f64 {
    if wanted.is_finite() {
        wanted.ceil().clamp(PANEL_MIN_HEIGHT, PANEL_SIZE.1)
    } else {
        PANEL_SIZE.1
    }
}

/// The panel's page says how tall its content is. The edge beside the icon stays where it is:
/// the top one under a menu bar, the bottom one above a taskbar.
pub(crate) fn fit_panel(app: &AppHandle, wanted: f64) {
    let Some(panel) = app.get_webview_window(PANEL) else {
        return;
    };
    let height = panel_height(wanted);
    let icon = {
        let state = app.state::<crate::Tray>();
        let mut fit = state.windows.panel_fit.lock().unwrap();
        if fit.0 == Some(height) {
            return;
        }
        fit.0 = Some(height);
        fit.1
    };
    let _ = panel.set_size(tauri::LogicalSize::new(PANEL_SIZE.0, height));
    if let Some(icon) = icon
        && panel.is_visible().unwrap_or(false)
    {
        place(&panel, icon, height);
    }
}

fn clamp_panel_position(
    at: (f64, f64),
    icon_size: (f64, f64),
    height: f64,
    screen: Option<((f64, f64), (f64, f64))>,
) -> (f64, f64) {
    let width = PANEL_SIZE.0;
    let gap = 6.0;
    let mut x = at.0 + icon_size.0 / 2.0 - width / 2.0;
    let mut y = at.1 + icon_size.1 + gap;
    if let Some(((origin_x, origin_y), (area_width, area_height))) = screen {
        if at.1 > origin_y + area_height / 2.0 {
            y = at.1 - height - gap; // taskbar at the bottom: open upwards
        }
        x = x
            .min(origin_x + area_width - width - gap)
            .max(origin_x + gap);
        y = y
            .min(origin_y + area_height - height - gap)
            .max(origin_y + gap);
    }
    (x, y)
}

/// Center the panel under the icon (above it when the taskbar is at the bottom), on screen.
fn place(panel: &WebviewWindow, icon: Rect, height: f64) {
    // Work in logical points: the icon rect is physical at its own screen's scale, and
    // monitors with different scales cannot share one physical coordinate space.
    let screen = panel
        .available_monitors()
        .unwrap_or_default()
        .into_iter()
        .find_map(|monitor| {
            let scale = monitor.scale_factor();
            let point = icon.position.to_logical::<f64>(scale);
            let origin = monitor.position().to_logical::<f64>(scale);
            let size = monitor.size().to_logical::<f64>(scale);
            (point.x >= origin.x
                && point.x < origin.x + size.width
                && point.y >= origin.y
                && point.y < origin.y + size.height)
                .then_some((scale, origin, size))
        });
    let scale = screen.map_or_else(|| panel.scale_factor().unwrap_or(1.0), |(s, _, _)| s);
    let at = icon.position.to_logical::<f64>(scale);
    let size = icon.size.to_logical::<f64>(scale);
    let bounds = screen.map(|(_, origin, area)| ((origin.x, origin.y), (area.width, area.height)));
    let (x, y) = clamp_panel_position((at.x, at.y), (size.width, size.height), height, bounds);
    let position = LogicalPosition::new(x, y);
    // macOS positions windows in global points; elsewhere convert at the icon's scale.
    #[cfg(target_os = "macos")]
    let _ = panel.set_position(position);
    #[cfg(not(target_os = "macos"))]
    let _ = panel.set_position(position.to_physical::<f64>(scale));
}

/// What the main window's page was last told, by whoever told it.
static MAIN_HIDDEN: AtomicBool = AtomicBool::new(false);

pub(crate) fn set_window_hidden(window: &WebviewWindow, hidden: bool) {
    if window.label() == TRAY {
        MAIN_HIDDEN.store(hidden, Ordering::Relaxed);
    }
    let script = if hidden {
        "document.documentElement.dataset.windowHidden = 'true'; window.dispatchEvent(new Event('agentnave:visibility'));"
    } else {
        "delete document.documentElement.dataset.windowHidden; window.dispatchEvent(new Event('agentnave:visibility'));"
    };
    let _ = window.eval(script);
}

/// Tell the page its window is behind others (or back in front), for pages that quiet down then.
fn set_window_blurred(window: &WebviewWindow, blurred: bool) {
    let script = if blurred {
        "document.documentElement.dataset.windowBlurred = 'true'; window.dispatchEvent(new Event('agentnave:visibility'));"
    } else {
        "delete document.documentElement.dataset.windowBlurred; window.dispatchEvent(new Event('agentnave:visibility'));"
    };
    let _ = window.eval(script);
}

/// A minimized window is as good as a hidden one: the page stays paused whatever the focus
/// setting says. Only a change from what the page was last told is sent.
fn sync_minimized(window: &WebviewWindow) {
    let hidden = hidden_now(window);
    if MAIN_HIDDEN.load(Ordering::Relaxed) != hidden {
        set_window_hidden(window, hidden);
    }
}

fn hidden_now(window: &WebviewWindow) -> bool {
    window.is_minimized().unwrap_or(false) || !window.is_visible().unwrap_or(true)
}

/// Bring the main window back on the page it was left on, or open the office if there is none.
pub(crate) fn restore(app: &AppHandle) {
    match app.get_webview_window(TRAY) {
        Some(window) => {
            let _ = window.unminimize();
            let _ = window.show();
            set_window_hidden(&window, false);
            let _ = window.set_focus();
        }
        None => open(app, TRAY, "/chat/"),
    }
}

/// How the main window was last left: its unmaximized size, and whether it filled the screen.
#[derive(Clone, Copy, Debug, PartialEq)]
struct Placement {
    width: f64,
    height: f64,
    maximized: bool,
}

impl Placement {
    /// A file without `maximized` is from a version that missed the last size whenever an update
    /// ended the app, so what it holds is not trusted.
    fn parse(text: &str) -> Option<Self> {
        let saved: serde_json::Value = serde_json::from_str(text).ok()?;
        Some(Self {
            width: saved["width"].as_f64()?,
            height: saved["height"].as_f64()?,
            maximized: saved["maximized"].as_bool()?,
        })
    }

    fn text(self) -> String {
        serde_json::json!({
            "width": self.width, "height": self.height, "maximized": self.maximized,
        })
        .to_string()
    }

    /// The placement after the window changed: filling the screen keeps the size to go back to.
    fn after(last: Option<Self>, size: (f64, f64), maximized: bool) -> Self {
        match last {
            Some(last) if maximized => Self { maximized, ..last },
            _ => Self {
                width: size.0.round(),
                height: size.1.round(),
                maximized,
            },
        }
    }
}

/// Where the main window's placement is kept: this app's own config folder, so the preview build
/// keeps its own and never touches the installed app's.
fn placement_file(app: &AppHandle) -> Option<PathBuf> {
    Some(app.path().app_config_dir().ok()?.join("window-size.json"))
}

fn saved_placement(app: &AppHandle) -> Option<Placement> {
    Placement::parse(&std::fs::read_to_string(placement_file(app)?).ok()?)
}

/// The main window's placement: the last one it came to rest at, and the one it may be moving
/// through. macOS animates zooming and leaving full screen, and the frames in between look like
/// ordinary sizes, so a change counts only once nothing has followed it for `SETTLE`.
#[derive(Default)]
struct Placements {
    settled: Option<Placement>,
    moving: Option<((f64, f64), bool, Instant)>,
    written: Option<Placement>,
}

impl Placements {
    /// A window opened without a saved placement may be maximized before its size is noted, so
    /// the size it opens at is the one to go back to.
    fn opened(saved: Option<Placement>, size: (f64, f64)) -> Self {
        Self {
            settled: saved.or_else(|| Some(Placement::after(None, size, false))),
            moving: None,
            written: saved,
        }
    }

    fn note(&mut self, size: (f64, f64), maximized: bool, now: Instant) {
        // The last frame of a zoom may still say unmaximized, so the same size seen again only
        // corrects that: the frame must not settle as an ordinary size first.
        if let Some((last, full, _)) = &mut self.moving
            && *last == size
        {
            *full = maximized;
            return;
        }
        self.settle(now, SETTLE);
        self.moving = Some((size, maximized, now));
    }

    fn settle(&mut self, now: Instant, after: Duration) {
        if let Some((size, maximized, at)) = self.moving
            && now.duration_since(at) >= after
        {
            self.settled = Some(Placement::after(self.settled, size, maximized));
        }
    }
}

fn note_placement(window: &WebviewWindow) {
    let state = |check: tauri::Result<bool>| check.unwrap_or(false);
    if state(window.is_minimized()) {
        return;
    }
    let (Ok(size), Ok(scale)) = (window.inner_size(), window.scale_factor()) else {
        return;
    };
    // Windows reports a minimized window as 0×0; other systems keep its real size.
    if size.width == 0 || size.height == 0 {
        return;
    }
    let size = size.to_logical::<f64>(scale);
    let maximized = state(window.is_maximized()) || state(window.is_fullscreen());
    if let Some(tray) = window.app_handle().try_state::<crate::Tray>() {
        tray.windows.placements.lock().unwrap().note(
            (size.width, size.height),
            maximized,
            Instant::now(),
        );
    }
}

/// Writes the placement if it changed: from the poll once it has settled, and at once when the
/// window closes or the app quits. The poll matters because the Windows updater and a local
/// install end the process without an exit event.
pub(crate) fn save_placement(app: &AppHandle, ending: bool) {
    if let Some(window) = app.get_webview_window(TRAY) {
        note_placement(&window);
    }
    let (Some(path), Some(tray)) = (placement_file(app), app.try_state::<crate::Tray>()) else {
        return;
    };
    // Held while writing, so the poll thread and a closing window take turns.
    let mut placements = tray.windows.placements.lock().unwrap();
    let after = if ending { Duration::ZERO } else { SETTLE };
    placements.settle(Instant::now(), after);
    let Some(placement) = placements.settled else {
        return;
    };
    if placements.written == Some(placement) {
        return;
    }
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    if std::fs::write(path, placement.text()).is_ok() {
        placements.written = Some(placement);
    }
}

/// Show `path` in the window `label`, creating it on first use.
pub(crate) fn open(app: &AppHandle, label: &str, path: &str) {
    let target = url(path);
    if !allowed(&target) {
        return;
    }
    if let Some(window) = app.get_webview_window(label) {
        if !navigation::in_place(&window, &target) {
            let _ = window.navigate(target);
        }
        let _ = window.unminimize();
        let _ = window.show();
        set_window_hidden(&window, false);
        let _ = window.set_focus();
        return;
    }
    build_main(app, label, target);
}

fn build_main(app: &AppHandle, label: &str, target: Url) {
    // As it was last left, within the screen; else large enough to show the boss office
    // and a first row of desks, with a margin to the screen's edges.
    let saved = saved_placement(app);
    let room = if saved.is_some() { 1.0 } else { 0.95 };
    let (width, height) = saved.map_or(MAIN_SIZE, |last| (last.width, last.height));
    let maximized = saved.is_some_and(|last| last.maximized);
    let (max_width, max_height) = app
        .primary_monitor()
        .ok()
        .flatten()
        .map(|monitor| {
            let area = monitor
                .work_area()
                .size
                .to_logical::<f64>(monitor.scale_factor());
            (area.width * room, area.height * room)
        })
        .unwrap_or(MAIN_SIZE);
    let (width, height) = (
        width.min(max_width).max(MAIN_MIN.0),
        height.min(max_height).max(MAIN_MIN.1),
    );
    if let Some(tray) = app.try_state::<crate::Tray>() {
        *tray.windows.placements.lock().unwrap() = Placements::opened(saved, (width, height));
    }
    let builder = WebviewWindowBuilder::new(app, label, WebviewUrl::CustomProtocol(target))
        .title(crate::app_name())
        .inner_size(width, height)
        .min_inner_size(MAIN_MIN.0, MAIN_MIN.1)
        .maximized(maximized);
    // On macOS, Tauri moves a centred window once more after it is maximized: macOS then no longer
    // counts it as maximized and forgets its ordinary size. Without a position it is created centred.
    let builder = if cfg!(target_os = "macos") && maximized {
        builder
    } else {
        builder.center()
    };
    // The page's own top bar is the title bar: the window buttons sit in it and follow its theme.
    #[cfg(target_os = "macos")]
    let builder = builder
        .accept_first_mouse(true)
        .title_bar_style(tauri::TitleBarStyle::Overlay)
        .hidden_title(true)
        .traffic_light_position(tauri::LogicalPosition::new(18.0, 26.0));
    // Windows has no overlay title bar: drop its frame and let the same bar carry Windows' own
    // caption buttons at its right end.
    #[cfg(windows)]
    let builder = builder.decorations(false);
    let built = builder
        .on_navigation(allowed)
        // A main-document navigation clears the player; a settings iframe keeps that document.
        .on_page_load(|window, payload| {
            if window.label() == TRAY {
                match payload.event() {
                    PageLoadEvent::Started => voice::player::clear(window.app_handle()),
                    PageLoadEvent::Finished => {
                        set_window_hidden(&window, hidden_now(&window));
                    }
                }
            }
        })
        .on_new_window(move |target, _| {
            if !ours(&target) && matches!(target.scheme(), "http" | "https") {
                browse(&target);
            }
            NewWindowResponse::Deny
        })
        .build();
    if let Ok(window) = built {
        if let Err(error) = preferences::runtime::zoom(&window) {
            eprintln!("Failed to set window zoom: {error}");
        }
        let tracked = window.clone();
        window.on_window_event(move |event| match event {
            WindowEvent::Resized(_) => {
                note_placement(&tracked);
                sync_minimized(&tracked);
            }
            WindowEvent::Destroyed => voice::player::clear(tracked.app_handle()),
            WindowEvent::Focused(focused) => {
                set_window_blurred(&tracked, !focused);
                sync_minimized(&tracked);
            }
            WindowEvent::CloseRequested { api, .. } => {
                save_placement(tracked.app_handle(), true);
                // Like other Mac apps, closing only hides the window; the Dock icon brings it back
                // as it was.
                #[cfg(target_os = "macos")]
                {
                    api.prevent_close();
                    let _ = tracked.hide();
                    set_window_hidden(&tracked, true);
                }
                #[cfg(not(target_os = "macos"))]
                let _ = api;
            }
            _ => {}
        });
        let _ = window.set_focus();
    }
}

/// Disables macOS automatic smart quotes, dashes, text replacement, autocorrect, and spellcheck
/// for this process's WKWebView text inputs without writing any plist to disk.
#[cfg(target_os = "macos")]
pub(crate) fn disable_smart_text_substitutions() {
    use objc2::runtime::AnyObject;
    use objc2::{class, msg_send};
    use objc2_foundation::NSString;

    const KEYS: [&str; 10] = [
        "NSAutomaticQuoteSubstitutionEnabled",
        "NSAutomaticDashSubstitutionEnabled",
        "NSAutomaticTextReplacementEnabled",
        "NSAutomaticSpellingCorrectionEnabled",
        "NSAutomaticPeriodSubstitutionEnabled",
        "WebAutomaticQuoteSubstitutionEnabled",
        "WebAutomaticDashSubstitutionEnabled",
        "WebAutomaticTextReplacementEnabled",
        "WebAutomaticSpellingCorrectionEnabled",
        "WebContinuousSpellCheckingEnabled",
    ];

    // SAFETY: runs on startup before WKWebView creation; `NSArgumentDomain` is an in-memory
    // volatile domain with higher priority than `NSGlobalDomain`, overriding system smart quotes.
    unsafe {
        let defaults: *mut AnyObject = msg_send![class!(NSUserDefaults), standardUserDefaults];
        if defaults.is_null() {
            return;
        }
        let domain_name = NSString::from_str("NSArgumentDomain");
        let existing: *mut AnyObject = msg_send![defaults, volatileDomainForName: &*domain_name];
        let dict: *mut AnyObject = if existing.is_null() {
            msg_send![class!(NSMutableDictionary), dictionary]
        } else {
            msg_send![class!(NSMutableDictionary), dictionaryWithDictionary: existing]
        };
        let no: *mut AnyObject = msg_send![class!(NSNumber), numberWithBool: false];
        for key in KEYS {
            let ns_key = NSString::from_str(key);
            let _: () = msg_send![dict, setObject: no, forKey: &*ns_key];
        }
        let _: () = msg_send![defaults, setVolatileDomain: dict, forName: &*domain_name];
    }
}

/// Opens a sign-in page in the default browser.
pub(crate) fn browse_address(address: &str) {
    if let Ok(target) = address.parse::<Url>() {
        browse(&target);
    }
}

/// Links in replies open in the default browser.
fn browse(target: &Url) {
    #[cfg(target_os = "macos")]
    let program = "open";
    #[cfg(windows)]
    let program = "explorer";
    #[cfg(all(unix, not(target_os = "macos")))]
    let program = "xdg-open";
    let mut command = Command::new(program);
    command
        .arg(target.as_str())
        .current_dir(crate::temp_dir::usable());
    crate::temp_dir::apply_to_command(&mut command);
    let _ = command.spawn();
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_top_bar_asks_for_window_actions_by_path() {
        assert_eq!(
            WindowAction::of("/app/window/drag"),
            Some(WindowAction::Drag)
        );
        assert_eq!(
            WindowAction::of("/app/window/zoom"),
            Some(WindowAction::Zoom)
        );
        assert_eq!(
            WindowAction::of("/app/window/minimize"),
            Some(WindowAction::Minimize)
        );
        assert_eq!(
            WindowAction::of("/app/window/close"),
            Some(WindowAction::Close)
        );
        for path in [
            "/app/window/state",
            "/app/window/",
            "/app/status",
            "/window/drag",
        ] {
            assert_eq!(WindowAction::of(path), None, "{path}");
        }
    }

    #[test]
    fn a_window_comes_back_as_it_was_left() {
        let left = Placement::after(None, (1439.6, 900.0), false);
        assert_eq!(Placement::parse(&left.text()), Some(left));
        assert_eq!((left.width, left.maximized), (1440.0, false));
        // Filling the screen is kept beside the size to go back to.
        let filled = Placement::after(Some(left), (2560.0, 1400.0), true);
        assert_eq!(
            filled,
            Placement {
                maximized: true,
                ..left
            }
        );
        assert_eq!(Placement::parse(&filled.text()), Some(filled));
        let resized = Placement::after(Some(filled), (1200.0, 800.0), false);
        assert_eq!(
            (resized.width, resized.height, resized.maximized),
            (1200.0, 800.0, false)
        );
        // The earlier format missed sizes, so it does not decide how the window opens.
        assert_eq!(Placement::parse(r#"{"height":894.0,"width":756.0}"#), None);
        assert_eq!(Placement::parse("{"), None);
    }

    #[test]
    fn maximizing_a_window_just_opened_keeps_the_size_it_opened_at() {
        let start = Instant::now();
        let mut placements = Placements::opened(None, (1440.0, 900.0));
        placements.note((2560.0, 1400.0), true, start);
        placements.settle(start + SETTLE, SETTLE);
        let left = Placement {
            width: 1440.0,
            height: 900.0,
            maximized: true,
        };
        assert_eq!(placements.settled, Some(left));
        // Nothing is on disk yet; a saved placement is, and opening it again changes nothing.
        assert_eq!(placements.written, None);
        let again = Placements::opened(Some(left), (1440.0, 900.0));
        assert_eq!((again.settled, again.written), (Some(left), Some(left)));
    }

    #[test]
    fn frames_of_a_zoom_animation_are_not_the_size_to_go_back_to() {
        let start = Instant::now();
        let at = |ms| start + Duration::from_millis(ms);
        let mut placements = Placements::default();
        placements.note((1200.0, 800.0), false, at(0));
        // Maximized a second later: the frames in between look unmaximized until the last.
        placements.note((1600.0, 1000.0), false, at(1000));
        placements.note((2300.0, 1300.0), false, at(1100));
        placements.settle(at(1200), SETTLE);
        placements.note((2560.0, 1400.0), true, at(1200));
        placements.settle(at(3000), SETTLE);
        let normal = Placement {
            width: 1200.0,
            height: 800.0,
            maximized: true,
        };
        assert_eq!(placements.settled, Some(normal));
        // Seeing the same placement again does not restart the wait.
        placements.note((1000.0, 700.0), false, at(4000));
        placements.note((1000.0, 700.0), false, at(4400));
        placements.settle(at(4600), SETTLE);
        assert_eq!(placements.settled.map(|last| last.width), Some(1000.0));
        // The last frame of this zoom never said maximized; the poll finds out a while later.
        placements.note((2560.0, 1400.0), false, at(5000));
        placements.note((2560.0, 1400.0), true, at(6500));
        placements.settle(at(6500), SETTLE);
        assert_eq!(
            placements.settled,
            Some(Placement {
                width: 1000.0,
                height: 700.0,
                maximized: true,
            })
        );
        // Restored and quit at once: quitting does not wait.
        placements.note((1100.0, 700.0), false, at(8000));
        placements.settle(at(8000), Duration::ZERO);
        assert_eq!(
            placements.settled,
            Some(Placement {
                width: 1100.0,
                height: 700.0,
                maximized: false,
            })
        );
    }

    #[test]
    fn windows_stay_on_tray_routes() {
        for path in [
            "/panel/",
            "/manage/",
            "/settings/",
            "/chat/",
            "/chat/group#codex%2Fm",
        ] {
            assert!(allowed(&url(path)), "{path}");
        }
        assert_eq!(
            destination(&url("/chat/group?mock#codex%2Fm")),
            "/chat/group?mock#codex%2Fm"
        );
        assert!(!allowed(&Url::parse("https://example.com/").unwrap()));
    }

    #[test]
    fn panel_placement_clamps_both_axes_inside_short_and_offset_screens() {
        // Bottom taskbar on a short scaled display (576 logical px high): top edge stays >= origin.y + gap.
        let (x, y) = clamp_panel_position(
            (20.0, 540.0),
            (24.0, 24.0),
            PANEL_SIZE.1,
            Some(((0.0, 0.0), (1024.0, 576.0))),
        );
        assert_eq!(x, 6.0);
        assert_eq!(y, 6.0);

        // Top menu bar on a secondary display with negative Y origin.
        let (x, y) = clamp_panel_position(
            (1800.0, -1070.0),
            (24.0, 22.0),
            PANEL_SIZE.1,
            Some(((0.0, -1080.0), (1920.0, 1080.0))),
        );
        assert_eq!(x, 1920.0 - PANEL_SIZE.0 - 6.0);
        assert_eq!(y, -1042.0);
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn a_press_on_the_menu_bar_icon_is_no_click_elsewhere() {
        use objc2_core_foundation::{CGPoint, CGRect, CGSize};
        // Screen coordinates start at the bottom left; the icon ends at the top edge, 956.
        let icon = CGRect::new(CGPoint::new(1200.0, 923.0), CGSize::new(38.0, 33.0));
        let on = |x, y| on_icon(CGPoint::new(x, y), icon);
        assert!(on(1219.0, 940.0) && on(1200.0, 923.0));
        assert!(on(1219.0, 956.0), "at the very top of the screen");
        assert!(
            !on(1199.0, 940.0) && !on(1238.0, 940.0),
            "the icons beside it"
        );
        assert!(!on(1219.0, 922.0), "below it, where the panel opens");
        assert!(!on(1219.0, 1200.0), "on a screen above this one");
    }

    #[test]
    fn a_click_that_took_the_focus_does_not_reopen_the_panel_however_long_it_is_held() {
        let pressed = Instant::now();
        let ms = Duration::from_millis;
        assert!(click_blurred(pressed, pressed));
        // Heard of after the blur it caused, or before it.
        assert!(click_blurred(pressed, pressed + ms(20)));
        assert!(click_blurred(pressed + ms(900), pressed));
        // The focus was lost to something else before.
        assert!(!click_blurred(pressed, pressed + REOPEN_GUARD));
    }

    #[test]
    fn a_shorter_panel_keeps_the_edge_beside_its_icon() {
        let screen = Some(((0.0, 0.0), (1920.0, 1080.0)));
        // Under a menu bar the top edge holds, whatever the height.
        for height in [240.0, PANEL_SIZE.1] {
            let (_, y) = clamp_panel_position((900.0, 0.0), (24.0, 24.0), height, screen);
            assert_eq!(y, 30.0);
        }
        // Above a taskbar the bottom edge holds.
        for height in [240.0, PANEL_SIZE.1] {
            let (_, y) = clamp_panel_position((900.0, 1040.0), (24.0, 24.0), height, screen);
            assert_eq!(y + height, 1034.0);
        }
    }

    #[test]
    fn the_panel_is_as_tall_as_its_content_within_bounds() {
        assert_eq!(panel_height(281.4), 282.0);
        assert_eq!(panel_height(10.0), PANEL_MIN_HEIGHT);
        assert_eq!(panel_height(2000.0), PANEL_SIZE.1);
        assert_eq!(panel_height(f64::NAN), PANEL_SIZE.1);
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn disable_smart_text_substitutions_overrides_macos_defaults() {
        use objc2::runtime::AnyObject;
        use objc2::{class, msg_send};
        use objc2_foundation::NSString;

        disable_smart_text_substitutions();
        unsafe {
            let defaults: *mut AnyObject = msg_send![class!(NSUserDefaults), standardUserDefaults];
            assert!(!defaults.is_null());
            for key in [
                "NSAutomaticQuoteSubstitutionEnabled",
                "WebAutomaticQuoteSubstitutionEnabled",
                "NSAutomaticDashSubstitutionEnabled",
                "WebAutomaticSpellingCorrectionEnabled",
            ] {
                let ns_key = NSString::from_str(key);
                let enabled: bool = msg_send![defaults, boolForKey: &*ns_key];
                assert!(!enabled, "{key} should be disabled");
            }
        }
    }
}
