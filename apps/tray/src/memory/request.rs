use crate::hosts::Hosts;
use crate::preferences::general::text;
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
    if method == "POST" && !super::enabled(data_root) {
        return Response::error(
            409,
            text(
                "通用记忆扩展未开启，请先在「设置 → 扩展」开启",
                "The General memory extension is disabled; enable it in Settings -> Extensions first",
            ),
        );
    }
    match (method, path) {
        ("GET", "/app/memory") => get_state(data_root, host_state),
        ("GET", "/app/memory/l0") => get_l0(data_root, host_state),
        ("GET", "/app/memory/pages") => get_pages(data_root, host_state),
        (
            "POST",
            "/app/memory/pages/create"
            | "/app/memory/pages/describe"
            | "/app/memory/pages/disable"
            | "/app/memory/pages/delete",
        ) => with_payload(action, body, |payload| {
            edit_page(data_root, host_state, path, &payload)
        }),
        ("POST", "/app/memory/open") => with_payload(action, body, |_| {
            if crate::PREVIEW {
                return Response::error(403, text("预览版只读", "Preview builds are read-only"));
            }
            let (home, _) = home_and_connected(host_state);
            let root = super::effective_root(data_root, &home);
            if !root.is_absolute() || !crate::bots::store::plain_dir(&root) {
                return Response::error(
                    400,
                    text("记忆目录不可用", "Memory directory is unavailable"),
                );
            }
            match crate::dream::launch_target(&root.to_string_lossy()) {
                Ok(()) => Response::json(&json!({"ok": true})),
                Err(error) => Response::error(500, &error),
            }
        }),
        ("POST", "/app/memory/relocate") => with_payload(action, body, |payload| {
            relocate_root(data_root, host_state, &payload)
        }),
        ("POST", "/app/memory/delete-line") => with_payload(action, body, |payload| {
            delete_line(data_root, host_state, &payload)
        }),
        (_, "/app/memory" | "/app/memory/l0" | "/app/memory/pages") => {
            Response::error(405, text("此路由只接受 GET", "This route only accepts GET"))
        }
        (
            _,
            "/app/memory/pages/create"
            | "/app/memory/pages/describe"
            | "/app/memory/pages/disable"
            | "/app/memory/pages/delete",
        ) => Response::error(
            405,
            text("此路由只接受 POST", "This route only accepts POST"),
        ),
        (_, "/app/memory/relocate" | "/app/memory/open" | "/app/memory/delete-line") => {
            Response::error(
                405,
                text("此路由只接受 POST", "This route only accepts POST"),
            )
        }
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
    let conflict_copies = super::pages::conflict_copies(&root);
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
        "conflict_copies": conflict_copies,
        "error": settings_state["error"],
        "memory_error": settings_state["memory_error"],
    }))
}

/// The memory root and the L0 block computed for it now, for the read-only general-memory page.
fn get_l0(data_root: &Path, host_state: &Mutex<Option<Hosts>>) -> Response {
    let (home, language) = {
        let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
        match guard.as_ref() {
            Some(hosts) => (hosts.context.home.clone(), hosts.rules_language()),
            None => (
                dirs::home_dir().unwrap_or_default(),
                super::rules_language(data_root),
            ),
        }
    };
    let root = super::effective_root(data_root, &home);
    Response::json(&json!({
        "text": super::l0::generate_in(language, &root),
        "root": root,
    }))
}

/// The page list of the current memory root, for the general-memory page.
fn get_pages(data_root: &Path, host_state: &Mutex<Option<Hosts>>) -> Response {
    let (home, _) = home_and_connected(host_state);
    let root = super::effective_root(data_root, &home);
    Response::json(&json!({ "pages": super::pages::list(&root) }))
}

/// Add a page, edit a page's description, turn a page off or on, or move a page to the trash,
/// then refresh the memory blocks so every Agent sees the new index at once.
fn edit_page(
    data_root: &Path,
    host_state: &Mutex<Option<Hosts>>,
    path: &str,
    payload: &Value,
) -> Response {
    if crate::PREVIEW {
        return Response::error(
            403,
            text(
                "预览版只读：请在正式版里保存改动",
                "Preview builds are read-only; save changes in the release app",
            ),
        );
    }
    let settings_state = crate::settings::state(data_root);
    if let Some(error) = settings_state["error"].as_str() {
        return Response::error(409, error);
    }
    let name = payload["name"].as_str().unwrap_or_default();
    let description = payload["description"].as_str().unwrap_or_default();
    let (home, _) = home_and_connected(host_state);
    let outcome = {
        let _lock = super::sync_lock();
        let root = super::effective_root(data_root, &home);
        match path {
            "/app/memory/pages/create" => super::pages::create(&root, name, description),
            "/app/memory/pages/describe" => {
                super::pages::describe(&root, name, description).map(|()| name.to_owned())
            }
            "/app/memory/pages/disable" => match payload["disabled"].as_bool() {
                Some(disabled) => {
                    super::pages::set_disabled(&root, name, disabled).map(|()| name.to_owned())
                }
                None => Err(text("缺少 disabled 开关值", "Missing disabled boolean value").into()),
            },
            _ => super::pages::delete(&root, name).map(|()| name.to_owned()),
        }
    };
    let name = match outcome {
        Ok(name) => name,
        Err(error) => return Response::error(400, &error),
    };
    let mut failures = super::clean::sync(data_root, &home, &[]);
    let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    if let Some(hosts) = guard.as_ref().filter(|hosts| !hosts.is_uninstalling()) {
        failures.extend(hosts.sync_memory_rules());
    }
    Response::json(&json!({ "ok": true, "name": name, "failures": failures }))
}

fn delete_line(data_root: &Path, host_state: &Mutex<Option<Hosts>>, payload: &Value) -> Response {
    if crate::PREVIEW {
        return Response::error(
            403,
            text(
                "预览版只读：请在正式版里保存改动",
                "Preview builds are read-only; save changes in the release app",
            ),
        );
    }
    let settings_state = crate::settings::state(data_root);
    if let Some(error) = settings_state["error"].as_str() {
        return Response::error(409, error);
    }
    let Some(page) = payload.get("page").and_then(Value::as_str) else {
        return Response::error(400, text("缺少 page 参数", "Missing page parameter"));
    };
    let Some(line) = payload.get("line").and_then(Value::as_str) else {
        return Response::error(400, text("缺少 line 参数", "Missing line parameter"));
    };
    let (home, _) = home_and_connected(host_state);
    let outcome = {
        let _lock = super::sync_lock();
        let root = super::effective_root(data_root, &home);
        super::pages::delete_stated_line(&root, page, line)
    };
    if let Err((status, error)) = outcome {
        return Response::error(status, &error);
    }
    super::sync_history_now(data_root, &home);
    let mut failures = super::clean::sync(data_root, &home, &[]);
    let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    if let Some(hosts) = guard.as_ref().filter(|hosts| !hosts.is_uninstalling()) {
        failures.extend(hosts.sync_memory_rules());
    }
    Response::json(&json!({ "ok": true, "page": page, "failures": failures }))
}

fn relocate_root(data_root: &Path, host_state: &Mutex<Option<Hosts>>, payload: &Value) -> Response {
    if crate::PREVIEW {
        return Response::error(
            403,
            text(
                "预览版只读：请在正式版里保存改动",
                "Preview builds are read-only; save changes in the release app",
            ),
        );
    }
    let Some(target) = payload["target"].as_str() else {
        return Response::error(
            400,
            text("缺少 target 目录路径", "Missing target directory path"),
        );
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
