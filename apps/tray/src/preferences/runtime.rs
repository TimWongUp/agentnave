//! Native integration for App preferences; all writes pass here before touching the system.
use std::sync::Mutex;

use serde_json::{Value, json};
use tauri::menu::{Menu, MenuItem};
use tauri::{AppHandle, Manager, Wry};

use super::{autostart, general, keep_awake};
use crate::data::snapshot::Overview;
use crate::response::Response;

#[derive(Default)]
pub struct Runtime {
    writes: Mutex<()>,
    menu: Mutex<Vec<MenuItem<Wry>>>,
    awake: keep_awake::Guard,
    scale: Mutex<u64>,
}

pub fn state(app: &AppHandle) -> Value {
    let mut state = super::state(&super::dir());
    let enabled = match autostart::is_enabled(app) {
        Ok(enabled) => enabled,
        Err(error) => {
            state["error"] = json!(format!(
                "{}{error}",
                general::text(
                    "无法读取开机启动状态：",
                    "Failed to read launch-at-login state: "
                )
            ));
            false
        }
    };
    let scale = *app.state::<Runtime>().scale.lock().unwrap();
    response(state, enabled, scale, crate::PREVIEW)
}

pub(super) fn response(mut state: Value, enabled: bool, scale: u64, preview: bool) -> Value {
    let mut effective = general::effective(&state["preferences"], enabled);
    effective["scale"] = json!(if scale == 0 { 100 } else { scale });
    // Backfill only the response. Reading never rewrites the preferences file.
    if !state["preferences"]["general"].is_object() {
        state["preferences"]["general"] = json!({});
    }
    state["preferences"]["general"]["autostart"] = json!(enabled);
    state["effective"] = json!({"general": effective});
    state["autostart_available"] = json!(!preview);
    state
}

pub fn request(app: &AppHandle, method: &str, action: Option<&str>, body: &[u8]) -> Response {
    if method == "GET" {
        return Response::json(&state(app));
    }
    if method != "POST" {
        return Response::error(
            405,
            general::text(
                "此路由只接受 GET 或 POST",
                "This route only accepts GET or POST",
            ),
        );
    }
    if action != Some("1") {
        return Response::error(
            403,
            general::text("缺少操作请求头", "Missing action request header"),
        );
    }
    let payload: Value = match serde_json::from_slice(body) {
        Ok(value) => value,
        Err(_) => return Response::error(400, general::text("无效的 JSON", "Invalid JSON")),
    };
    let result = save(app, &payload);
    match result {
        Ok(document) => Response::json(&json!({"saved": true, "preferences": document})),
        Err(error) => Response::error(400, &error),
    }
}

pub fn save(app: &AppHandle, payload: &Value) -> Result<Value, String> {
    let runtime = app.state::<Runtime>();
    let _write = runtime.writes.lock().unwrap();
    super::validate_changes(payload)?;
    let requested = payload["general"]["autostart"].as_bool();
    let previous = if requested.is_some() {
        Some(autostart::is_enabled(app)?)
    } else {
        None
    };
    if let Some(enabled) = requested {
        autostart::set(app, enabled)?;
    }
    let document = match super::update(&super::dir(), payload) {
        Ok(document) => document,
        Err(error) => {
            if let Some(previous) = previous
                && let Err(rollback) = autostart::set(app, previous)
            {
                return Err(general::text(
                    &format!("{error}；恢复开机启动状态失败：{rollback}"),
                    &format!("{error}; failed to restore launch-at-login state: {rollback}"),
                )
                .to_owned());
            }
            return Err(error);
        }
    };
    general::refresh_language_from(&document);
    apply(app).map_err(|error| {
        format!(
            "{}{error}",
            general::text(
                "设置已保存，但应用失败：",
                "Settings saved, but applying failed: "
            )
        )
    })?;
    Ok(document)
}

pub(super) fn broadcast_payload(mut general: Value, locale: &str) -> Value {
    let choice = general["language"].as_str().unwrap_or("system");
    let resolved = if general::is_english_lang(general::resolved_language(choice, locale)) {
        "en"
    } else {
        "zh-CN"
    };
    general["resolved_language"] = json!(resolved);
    general
}

pub fn apply(app: &AppHandle) -> Result<(), String> {
    let mut general = general::current();
    general["autostart"] = json!(autostart::is_enabled(app)?);
    let detail = broadcast_payload(general.clone(), &general::system_locale());
    app.set_theme(match general["theme"].as_str() {
        Some("light") => Some(tauri::Theme::Light),
        Some("dark") => Some(tauri::Theme::Dark),
        _ => None,
    });
    if let Some(window) = app.get_webview_window("main") {
        zoom(&window)?;
    } else {
        *app.state::<Runtime>().scale.lock().unwrap() = general["scale"].as_u64().unwrap_or(100);
    }
    let script = format!(
        "window.dispatchEvent(new CustomEvent('agentnave:preferences', {{detail: {detail}}}));"
    );
    for window in app.webview_windows().values() {
        let _ = window.eval(&script);
    }
    let runtime = app.state::<Runtime>();
    for item in runtime.menu.lock().unwrap().iter() {
        let label = match item.id().as_ref() {
            "open" => general::text("打开 AgentNave", "Open AgentNave"),
            "settings" => general::text("设置…", "Settings…"),
            "quit" => general::text("退出 AgentNave", "Quit AgentNave"),
            _ => continue,
        };
        let _ = item.set_text(label);
    }
    if let Some(updates) = app.try_state::<crate::Updates>() {
        updates.refresh_label();
    }
    let overview = app.state::<crate::Tray>().reader.overview();
    crate::refresh_tray_chrome(app, &overview);
    refresh_working(app, &overview)
}

pub fn zoom(window: &tauri::WebviewWindow) -> Result<(), String> {
    if window.label() != "main" {
        return Ok(());
    }
    let scale = general::current()["scale"].as_u64().unwrap_or(100);
    window
        .set_zoom(scale as f64 / 100.0)
        .map_err(|error| error.to_string())?;
    *window.app_handle().state::<Runtime>().scale.lock().unwrap() = scale;
    Ok(())
}

pub fn refresh_working(app: &AppHandle, overview: &Overview) -> Result<(), String> {
    crate::badge::show(
        app,
        crate::badge::count(overview, general::current),
        general::current,
    );
    let keep = general::current()["keep_awake"] == true;
    // A transient SQLite/view read failure reports zero running calls; keep the current
    // assertion until a clean scan confirms work ended, unless the user turned keep_awake off.
    if keep && overview.count("running") == 0 && overview.running_uncertain() {
        return Ok(());
    }
    app.state::<Runtime>()
        .awake
        .set(keep && overview.count("running") > 0)
}

pub fn shutdown(app: &AppHandle) {
    app.state::<Runtime>().awake.shutdown();
}

pub fn menu(app: &AppHandle) -> tauri::Result<Menu<Wry>> {
    let open = MenuItem::with_id(
        app,
        "open",
        general::text("打开 AgentNave", "Open AgentNave"),
        true,
        None::<&str>,
    )?;
    let settings = MenuItem::with_id(
        app,
        "settings",
        general::text("设置…", "Settings…"),
        true,
        None::<&str>,
    )?;
    let check = MenuItem::with_id(
        app,
        "update",
        general::text("检查更新…", "Check for Updates…"),
        true,
        None::<&str>,
    )?;
    let quit = MenuItem::with_id(
        app,
        "quit",
        general::text("退出 AgentNave", "Quit AgentNave"),
        true,
        None::<&str>,
    )?;
    let menu = if crate::PREVIEW || crate::DOGFOOD.is_some() {
        Menu::with_items(app, &[&open, &settings, &quit])?
    } else {
        Menu::with_items(app, &[&open, &settings, &check, &quit])?
    };
    app.manage(crate::Updates::new(check));
    *app.state::<Runtime>().menu.lock().unwrap() = vec![open, settings, quit];
    Ok(menu)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn broadcast_payload_includes_resolved_html_language_for_system_and_explicit_choices() {
        let system_zh = broadcast_payload(json!({"language": "system", "theme": "dark"}), "zh-CN");
        assert_eq!(system_zh["language"], "system");
        assert_eq!(system_zh["resolved_language"], "zh-CN");
        assert_eq!(system_zh["theme"], "dark");

        let system_en = broadcast_payload(json!({"language": "system"}), "en-US");
        assert_eq!(system_en["resolved_language"], "en");

        let system_other = broadcast_payload(json!({"language": "system"}), "ja-JP");
        assert_eq!(system_other["resolved_language"], "en");

        let explicit_en = broadcast_payload(json!({"language": "en"}), "zh-CN");
        assert_eq!(explicit_en["resolved_language"], "en");

        let explicit_zh = broadcast_payload(json!({"language": "zh"}), "en-US");
        assert_eq!(explicit_zh["resolved_language"], "zh-CN");
    }
}
