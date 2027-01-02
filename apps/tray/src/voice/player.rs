//! The office alone plays voice, and starts it. It publishes what it plays and listens to, so that
//! the menu bar panel can stop it.

use crate::preferences::general::text;
use crate::response::Response;
use serde_json::{Value, json};
use std::sync::Mutex;
use tauri::{AppHandle, Manager};

const OFFICE: &str = "main";
const PANEL: &str = "panel";

struct Player {
    /// What the office shows now, for a panel page that loads after it was published.
    shown: Option<Value>,
    /// The office numbers what it publishes; an older one arriving late is dropped.
    seq: u64,
}

static PLAYER: Mutex<Player> = Mutex::new(Player {
    shown: None,
    seq: 0,
});

pub fn request(
    app: &AppHandle,
    label: &str,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    match (method, path) {
        ("GET", "/app/voice/player") => {
            Response::json(&PLAYER.lock().unwrap().shown.clone().unwrap_or(Value::Null))
        }
        _ if method != "POST" => {
            Response::error(405, text("此操作只接受 POST", "This action requires POST"))
        }
        _ if action != Some("1") => {
            Response::error(403, text("缺少操作请求头", "Missing action header"))
        }
        ("POST", "/app/voice/player") if label == OFFICE => match serde_json::from_slice(body) {
            Ok(shown) => {
                published(app, shown);
                Response::json(&json!({"ok": true}))
            }
            Err(_) => Response::error(
                400,
                text("播放状态格式不对", "Invalid playback status format"),
            ),
        },
        ("POST", "/app/voice/player/command") if label == PANEL => stop(app, body),
        _ => Response::error(
            403,
            text(
                "这个窗口不能操作语音播放",
                "This window cannot control voice playback",
            ),
        ),
    }
}

/// The office page went away (another page, or its window closed): nothing plays any more.
pub fn clear(app: &AppHandle) {
    let mut player = PLAYER.lock().unwrap();
    player.shown = None;
    player.seq = 0;
    drop(player);
    tell_panel(app, &Value::Null);
}

// An office with its settings frame open still has the same top-level office URL.
fn office_showing(app: &AppHandle) -> Option<tauri::WebviewWindow> {
    app.get_webview_window(OFFICE).filter(|office| {
        office
            .url()
            .is_ok_and(|current| current.path().starts_with("/chat/"))
    })
}

fn published(app: &AppHandle, shown: Value) {
    // A page that is leaving the office may still send one; only the office page counts.
    if office_showing(app).is_none() {
        return;
    }
    let seq = shown["seq"].as_u64().unwrap_or(0);
    let mut player = PLAYER.lock().unwrap();
    if seq <= player.seq {
        return;
    }
    player.seq = seq;
    player.shown = Some(shown.clone());
    drop(player);
    tell_panel(app, &shown);
}

fn tell_panel(app: &AppHandle, shown: &Value) {
    if let Some(panel) = app.get_webview_window(PANEL) {
        let _ = panel.eval(event("agentnave:voice-player", shown));
    }
}

/// The panel's one control: end what plays and what is listened to.
fn stop(app: &AppHandle, body: &[u8]) -> Response {
    let click = serde_json::from_slice::<Value>(body).unwrap_or_default();
    if click["kind"] != "stop_all" {
        return Response::error(400, text("未知的语音操作", "Unknown voice action"));
    }
    if let Some(office) = office_showing(app) {
        let _ = office.eval(event("agentnave:voice-command", &click));
    }
    Response::json(&json!({"ok": true}))
}

fn event(name: &str, detail: &Value) -> String {
    format!("window.dispatchEvent(new CustomEvent({name:?}, {{detail: {detail}}}));")
}
