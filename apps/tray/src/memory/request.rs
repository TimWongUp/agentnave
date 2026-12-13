use crate::hosts::Hosts;
use crate::response::{Response, with_payload};
use serde_json::{Value, json};
use std::path::Path;
use std::sync::Mutex;

pub(crate) fn request(
    data_root: &Path,
    host_state: &Mutex<Option<Hosts>>,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    match (method, path) {
        ("GET", "/app/memory") => get_state(data_root, host_state),
        ("GET", "/app/memory/l0") => get_l0(data_root, host_state),
        ("POST", "/app/memory/relocate") => with_payload(action, body, |payload| {
            relocate_root(data_root, host_state, &payload)
        }),
        (_, "/app/memory" | "/app/memory/l0") => Response::error(405, "此路由只接受 GET"),
        (_, "/app/memory/relocate") => Response::error(405, "此路由只接受 POST"),
        _ => Response::not_found(),
    }
}

fn home_and_connected(
    host_state: &Mutex<Option<Hosts>>,
) -> (std::path::PathBuf, Vec<crate::rules::App>) {
    let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    match guard.as_ref() {
        Some(hosts) => (hosts.context.home.clone(), hosts.connected_rule_apps()),
        None => (dirs::home_dir().unwrap_or_default(), Vec::new()),
    }
}

fn get_state(data_root: &Path, host_state: &Mutex<Option<Hosts>>) -> Response {
    let settings_state = crate::settings::state(data_root);
    let (home, connected) = home_and_connected(host_state);
    let root = super::effective_root(data_root, &home);
    let configured_root = settings_state["settings"]["memory"]["root"].clone();
    let saved_apps = settings_state["settings"]["memory"]["apps"].clone();
    let bosses = crate::rules::memory_bosses(&connected, &home, &saved_apps);
    let computed = crate::rules::memory_switches(&connected, &home, &saved_apps);
    let mut merged = saved_apps.as_object().cloned().unwrap_or_default();
    if let Some(obj) = computed.as_object() {
        for (k, v) in obj {
            merged.insert(k.clone(), v.clone());
        }
    }
    let legacy_clean_permissions = super::clean::legacy_permission_warnings(data_root, &home);
    let bots = crate::bots::store::read_bots(data_root);
    Response::json(&json!({
        "root": root,
        "configured_root": configured_root,
        "bots_root": crate::bots::roots::current_root(data_root, &home),
        "bots_version": bots.as_ref().map(|file| file.version).ok(),
        "bots_error": bots.err().map(|err| err.message),
        "bots_migration": crate::bots::roots::blocking_message(data_root),
        "apps": Value::Object(merged),
        "bosses": bosses,
        "legacy_clean_permissions": legacy_clean_permissions,
        "error": settings_state["error"],
        "memory_error": settings_state["memory_error"],
    }))
}

/// The memory root and the L0 block computed for it now, for the read-only general-memory page.
fn get_l0(data_root: &Path, host_state: &Mutex<Option<Hosts>>) -> Response {
    let (home, _) = home_and_connected(host_state);
    let root = super::effective_root(data_root, &home);
    Response::json(&json!({
        "text": super::l0::generate(&root),
        "root": root,
    }))
}

fn relocate_root(data_root: &Path, host_state: &Mutex<Option<Hosts>>, payload: &Value) -> Response {
    if crate::PREVIEW {
        return Response::error(403, "预览版只读：请在正式版里保存改动");
    }
    let Some(target) = payload["target"].as_str() else {
        return Response::error(400, "缺少 target 目录路径");
    };
    let settings_state = crate::settings::state(data_root);
    if let Some(error) = settings_state["error"].as_str() {
        return Response::error(409, error);
    }

    let home = {
        let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
        guard
            .as_ref()
            .map(|hosts| hosts.context.home.clone())
            .unwrap_or_else(|| dirs::home_dir().unwrap_or_default())
    };

    let outcome = {
        // Root changes take the Bot store lock first (see `bots::store::writing`).
        let _roots = crate::bots::store::writing();
        let _lock = super::sync_lock();
        match super::relocate::relocate(data_root, &home, target) {
            Ok(outcome) => outcome,
            Err(error) => return Response::error(400, &error),
        }
    };

    let mut failures =
        super::clean::sync(data_root, &home, std::slice::from_ref(&outcome.old_root));
    let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    if let Some(hosts) = guard.as_ref() {
        let saved_apps = super::sync_apps_settings(data_root, hosts);
        failures.extend(hosts.sync_memory_rules_with(&saved_apps));
        failures.extend(hosts.sync_memory_permissions(
            &[],
            std::slice::from_ref(&outcome.old_root),
            &saved_apps,
        ));
    }

    Response::json(&json!({
        "ok": true,
        "root": outcome.new_root,
        "old_root": outcome.old_root,
        "copied_files": outcome.copied_files,
        "failures": failures,
    }))
}
