use super::Hosts;
use crate::preferences::general::text;
use crate::response::{Response, with_payload};
use serde_json::{Value, json};
use std::path::Path;
use std::sync::Mutex;

pub(crate) fn orchestration_request(
    root: &Path,
    host_state: &Mutex<Option<Hosts>>,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    if path == "/app/orchestration" {
        if method == "GET" {
            return orchestration(root, host_state);
        }
        if method != "POST" {
            return Response::error(405, "This route only accepts GET or POST");
        }
        return with_payload(action, body, |payload| {
            save_orchestration(root, host_state, &payload)
        });
    }
    if path == "/app/orchestration/host-cli" {
        if method != "POST" {
            return Response::error(405, "This route only accepts POST");
        }
        return with_payload(action, body, |payload| {
            save_host_cli(root, host_state, &payload)
        });
    }
    if path == "/app/orchestration/language" {
        if method != "POST" {
            return Response::error(
                405,
                text("此路由只接受 POST", "This route only accepts POST"),
            );
        }
        return with_payload(action, body, |payload| {
            save_rules_language(root, host_state, &payload)
        });
    }
    if path == "/app/rules" || path == "/app/rules/open" {
        let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
        let home = guard
            .as_ref()
            .map(|hosts| hosts.context.home.clone())
            .unwrap_or_else(|| dirs::home_dir().unwrap_or_default());
        let apps = guard
            .as_ref()
            .map(crate::hosts::Hosts::rule_apps)
            .unwrap_or_default();
        drop(guard);
        return crate::rules::request(method, path, action, body, &apps, &home, || {
            rule_files(root, host_state)
        });
    }
    // The entry dispatches by the same paths; a mismatch answers 404 instead of panicking.
    Response::not_found()
}

fn orchestration(root: &Path, host_state: &Mutex<Option<Hosts>>) -> Response {
    let picker = if crate::seats::decision_picks(root) {
        "decision"
    } else {
        "boss"
    };
    let (mut document, error) = match crate::members::read_orchestration(root) {
        Ok(document) => (document, Value::Null),
        Err(error) => (json!({"version": 1, "preset": "off"}), json!(error)),
    };
    let mut effective = {
        let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
        rules_document(root, guard.as_ref(), &document)
    };
    crate::rules::migrate_custom(&mut effective, picker);
    if let Some(custom) = effective.get("custom") {
        document["custom"] = custom.clone();
    }
    let rules = rule_files(root, host_state);
    Response::json(&json!({"document": document, "error": error,
        "presets": crate::rules::presets(&effective), "roles": crate::orchestration_roles::catalog(),
        "seat_presets": crate::orchestration_roles::presets(),
        "rules_language": crate::rules::language::of(&effective),
        "files": rules["files"], "bosses": rules["bosses"]}))
}
fn rules_document(root: &Path, hosts: Option<&Hosts>, document: &Value) -> Value {
    hosts.map_or_else(
        || crate::rules::rules_document(document, root),
        |hosts| hosts.rules_document(document),
    )
}
/// The language of the hosts' rules, chosen apart from the interface language:
/// {"language": "zh" | "en"}. Saving it rewrites the blocks of the connected hosts at once; the
/// user's own text, custom rules and memory pages stay as written. Saving the language already in
/// use writes the blocks again, which retries files that could not be written.
fn save_rules_language(
    root: &Path,
    host_state: &Mutex<Option<Hosts>>,
    payload: &Value,
) -> Response {
    let language = match crate::rules::language::requested(payload) {
        Ok(language) => language,
        Err(error) => return Response::error(400, &error),
    };
    let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    let Some(hosts) = guard.as_ref() else {
        return Response::error(
            503,
            text("宿主接入尚未初始化", "Host integration is not initialized"),
        );
    };
    if let Err(error) = crate::settings::save_rules_language(root, language) {
        return Response::error(409, &error);
    }
    let mut failures = sync_orchestration(root, hosts, &[]);
    drop(guard);
    // A sync leaves the orchestration blocks as they are while either file cannot be read, so
    // those blocks are still in the old language.
    for (file, error) in [
        (
            "orchestration.json",
            crate::members::read_orchestration(root).err(),
        ),
        ("t3-seats.json", crate::t3_seats::read(root).err()),
    ] {
        if let Some(error) = error {
            failures.push(json!({"path": root.join(file), "error": error}));
        }
    }
    let rules = rule_files(root, host_state);
    Response::json(
        &json!({"saved": true, "rules_language": language, "failures": failures,
        "files": rules["files"], "bosses": rules["bosses"]}),
    )
}
/// One boss's choice for its own kind of CLI, set apart from the rest of the file so the boss page
/// can save it alone: {"keys": [row], "choice": "subagent" | "launch" | "skip"}.
fn save_host_cli(root: &Path, host_state: &Mutex<Option<Hosts>>, payload: &Value) -> Response {
    let keys: Vec<&str> = payload["keys"]
        .as_array()
        .map(|keys| keys.iter().filter_map(Value::as_str).collect())
        .unwrap_or_default();
    let Some(choice) = payload["choice"].as_str() else {
        return Response::error(400, "Missing choice");
    };
    if keys.is_empty() {
        return Response::error(400, "Missing keys");
    }
    // Saves to the file are serialized by the host state, as the whole-file save is.
    let _guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    let mut document = match crate::members::read_orchestration(root) {
        Ok(document) => document,
        Err(error) => return Response::error(409, &error),
    };
    let mut choices = document["host_cli"]
        .as_object()
        .cloned()
        .unwrap_or_default();
    for key in keys {
        if choice == crate::providers::default_host_cli(key) {
            choices.remove(key);
        } else {
            choices.insert(key.to_owned(), json!(choice));
        }
    }
    let fields = document.as_object_mut().expect("validated as an object");
    if choices.is_empty() {
        fields.remove("host_cli");
    } else {
        fields.insert("host_cli".into(), Value::Object(choices.clone()));
    }
    if let Err(error) = crate::members::normalize_orchestration(&mut document)
        .and_then(|()| crate::members::validate_orchestration(&document))
    {
        return Response::error(400, &error);
    }
    if let Err(error) = crate::members::save_orchestration(root, &document) {
        return Response::error(500, &error);
    }
    Response::json(&json!({"saved": true, "host_cli": choices}))
}

fn save_orchestration(root: &Path, host_state: &Mutex<Option<Hosts>>, payload: &Value) -> Response {
    // The modes each row runs on and each boss's own-CLI choice are kept here, never taken from the page.
    let mut document = payload.clone();
    if let Some(fields) = document.as_object_mut() {
        fields.remove("effective_apps");
        fields.remove("host_cli");
    }
    if let Err(error) = crate::members::normalize_orchestration(&mut document)
        .and_then(|()| crate::members::validate_orchestration(&document))
    {
        return Response::error(400, &error);
    }
    let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    if let Ok(saved) = crate::members::read_orchestration(root)
        && let Some(choices) = saved.get("host_cli").and_then(Value::as_object)
        && !choices.is_empty()
    {
        document["host_cli"] = Value::Object(choices.clone());
    }
    document["effective_apps"] = guard
        .as_ref()
        .map(|hosts| hosts.effective_apps(&document))
        .unwrap_or_else(|| json!({}));
    if let Err(error) = crate::members::save_orchestration(root, &document) {
        return Response::error(500, &error);
    }
    let failures = guard
        .as_ref()
        .map(|hosts| sync_orchestration(root, hosts, &[]))
        .unwrap_or_default();
    drop(guard);
    let rules = rule_files(root, host_state);
    Response::json(&json!({"saved": true, "failures": failures,
        "files": rules["files"], "bosses": rules["bosses"]}))
}
/// Bring the orchestration block and the modes the server reads per row in line with the
/// settings and the connected apps. A broken orchestration.json leaves the orchestration block
/// alone; a preview build never writes files.
pub(crate) fn sync_orchestration(
    root: &Path,
    hosts: &crate::hosts::Hosts,
    also: &[std::path::PathBuf],
) -> Vec<Value> {
    sync_orchestration_with_perms(root, hosts, also, &[])
}

pub(super) fn sync_orchestration_with_perms(
    root: &Path,
    hosts: &crate::hosts::Hosts,
    also: &[std::path::PathBuf],
    also_perm: &[(super::permissions::PermKind, std::path::PathBuf, String)],
) -> Vec<Value> {
    if crate::PREVIEW {
        return Vec::new();
    }
    let saved_apps = crate::memory::sync_apps_settings(root, hosts);
    let Ok(mut document) = crate::members::read_orchestration(root) else {
        let mut failures = hosts.sync_memory_rules_with(&saved_apps);
        failures.extend(hosts.sync_memory_permissions(also_perm, &[], &saved_apps));
        failures.extend(hosts.sync_score_skills());
        return failures;
    };
    let mut failures = Vec::new();
    let mut modes_saved = true;
    let effective = hosts.effective_apps(&document);
    if root.join("orchestration.json").is_file()
        && document.get("effective_apps") != Some(&effective)
    {
        document["effective_apps"] = effective;
        if let Err(error) = crate::members::save_orchestration(root, &document) {
            modes_saved = false;
            failures.push(json!({"path": root.join("orchestration.json"), "error": error}));
        }
    }
    let t3 = crate::t3_seats::read(root);
    let review_t3 =
        crate::review_slots::resolve(root).map(|doc| crate::review_slots::has_t3_candidates(&doc));
    let active_t3 = |doc: &Value, review| crate::t3_seats::is_active_with_review(doc, review);
    if let Ok(t3) = &t3 {
        let t3 = t3
            .as_ref()
            .filter(|doc| active_t3(doc, review_t3.as_ref().is_ok_and(|has| *has)));
        failures.extend(hosts.sync_rules(&document, t3, also));
    } else {
        failures.extend(hosts.sync_memory_rules_with(&saved_apps));
    }
    if modes_saved {
        // If the enabled catalog cannot read its review slots, the T3 entry reports config_error.
        let dispatch_t3 = t3.as_ref().map(|doc| {
            doc.as_ref()
                .filter(|doc| active_t3(doc, review_t3.unwrap_or(true)))
        });
        failures.extend(hosts.sync_dispatch(&document, dispatch_t3.map_err(|_| ())));
    }
    failures.extend(hosts.sync_main_skills());
    failures.extend(hosts.sync_memory_permissions(also_perm, &[], &saved_apps));
    failures
}
/// The global rules files with whether each carries the current orchestration block.
pub(crate) fn rule_files(root: &Path, host_state: &Mutex<Option<Hosts>>) -> Value {
    let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    let home = guard
        .as_ref()
        .map(|hosts| hosts.context.home.clone())
        .unwrap_or_else(|| dirs::home_dir().unwrap_or_default());
    let (installed, connected) = guard
        .as_ref()
        .map(|hosts| (hosts.rule_apps(), hosts.connected_rule_apps()))
        .unwrap_or_default();
    let document = rules_document(
        root,
        guard.as_ref(),
        &crate::members::read_orchestration(root).unwrap_or_else(|_| json!({"preset": "off"})),
    );
    let review_t3 = crate::review_slots::has_t3_candidates_in_root(root);
    let t3 = crate::t3_seats::read(root)
        .ok()
        .flatten()
        .filter(|doc| crate::t3_seats::is_active_with_review(doc, review_t3));
    crate::rules::list(&installed, &connected, &home, &document, t3.as_ref())
}
pub(crate) fn skill_request(method: &str) -> Response {
    if method != "GET" {
        return Response::error(405, "This route only accepts GET");
    }
    Response::json(&super::skill_catalog())
}

pub(crate) fn request(
    root: &Path,
    host_state: &Mutex<Option<Hosts>>,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    let read = path == "/app/hosts";
    let write = (cfg!(unix) && matches!(path, "/app/hosts/reload-copy" | "/app/hosts/stop-copy"))
        || matches!(
            path,
            "/app/hosts/refresh"
                | "/app/hosts/connect"
                | "/app/hosts/remove"
                | "/app/hosts/root"
                | "/app/hosts/confirm-reload"
                | "/app/hosts/dismiss-fault"
                | "/app/hosts/skill"
                | "/app/hosts/reveal-backups"
        );
    if !read && !write {
        return Response::error(404, "Unknown route");
    }
    if (read && method != "GET") || (write && method != "POST") {
        return Response::error(405, "Method not allowed for this route");
    }
    if write && action != Some("1") {
        return Response::error(403, "Missing action header");
    }
    let mut guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    let Some(hosts) = guard.as_mut() else {
        return Response::error(
            503,
            text("宿主接入尚未初始化", "Host integration is not initialized"),
        );
    };
    if hosts.uninstalling && method != "GET" {
        return Response::error(
            409,
            text(
                "卸载已开始，请完成卸载或重新打开 App",
                "Uninstall is in progress. Finish uninstalling or reopen the app",
            ),
        );
    }
    match path {
        "/app/hosts" => {
            if crate::PREVIEW {
                Response::json(&hosts.snapshot())
            } else {
                Response::json(&hosts.remember_reloads_and_snapshot())
            }
        }
        "/app/hosts/refresh" => {
            hosts.refresh();
            sync_orchestration(root, hosts, &[]);
            Response::json(&hosts.snapshot())
        }
        "/app/hosts/reveal-backups" => match hosts.reveal_backups() {
            Ok(result) => Response::json(&result),
            Err(error) => Response::error(500, &error),
        },
        _ => {
            let Ok(payload) = serde_json::from_slice::<Value>(body) else {
                return Response::error(400, "The request must be JSON");
            };
            let operation = path.rsplit('/').next().unwrap();
            // A moved host's old rules files and permission files still carry managed entries;
            // clean them after the move.
            let (before, before_perm) = if operation == "root" {
                (hosts.rule_paths(), hosts.memory_permission_targets())
            } else {
                (Vec::new(), Vec::new())
            };
            // Judged before the connection counts itself as a boss that ran here.
            let used = operation == "connect"
                && crate::members::used_before(root, hosts.cached_snapshot());
            let mut result = hosts.action(operation, &payload);
            // Connecting, removing or moving a host changes which rules files carry the block.
            if matches!(operation, "connect" | "remove" | "root") {
                sync_orchestration_with_perms(root, hosts, &before, &before_perm);
                if let Ok(result) = &mut result
                    && let Some(host) = hosts
                        .registry()
                        .iter()
                        .find(|host| result["host"]["id"] == host.id)
                {
                    result["host"] = hosts.state(host);
                }
            }
            host_action_response(root, operation, result, used)
        }
    }
}

fn host_action_response(
    root: &Path,
    operation: &str,
    result: Result<Value, String>,
    used: bool,
) -> Response {
    let mut result = match result {
        Ok(result) => result,
        Err(error) => return Response::error(400, &error),
    };
    // The connection already took effect, so a failed member update is told, not an error.
    if operation == "connect"
        && result["ok"] == true
        && let Err(error) = crate::members::confirm_host(
            root,
            result["host"]["id"].as_str().unwrap_or_default(),
            used,
        )
    {
        let message = result["message"].as_str().unwrap_or_default();
        result["message"] = json!(
            text(
                &format!("{message}；员工名单未更新：{error}"),
                &format!("{message}. Failed to update the Worker list: {error}")
            )
            .to_owned()
        );
    }
    Response::json(&result)
}
