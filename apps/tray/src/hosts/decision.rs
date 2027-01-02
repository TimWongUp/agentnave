//! The routes of the seat table and the decision model (ADR-0155): seats.json with
//! decision-model.json, the decision sources' keys and their model catalogs. A preview build
//! refuses the writes in the entry like every other; reading writes nothing, so it stays open there.
use super::Hosts;
use super::request::{rule_files, sync_orchestration};
use crate::response::{Response, with_payload};
use crate::{decision_model, seats};
use serde_json::{Value, json};
use std::path::Path;
use std::sync::Mutex;

/// `path` may carry a query, which only the model catalog reads.
pub(crate) fn decision_request(
    root: &Path,
    host_state: &Mutex<Option<Hosts>>,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    let (route, query) = path.split_once('?').unwrap_or((path, ""));
    match (method, route) {
        ("GET", "/app/seats") => return state(root, crate::PREVIEW),
        ("GET", "/app/decision-models") => return models(root, query),
        (_, "/app/decision-models") => return Response::error(405, "This route only accepts GET"),
        _ => {}
    }
    if method != "POST" {
        return Response::error(405, "This route only accepts GET or POST");
    }
    match route {
        "/app/seats" => with_payload(action, body, |payload| save(root, host_state, &payload)),
        "/app/decision-key" => {
            with_payload(action, body, |payload| save_key(root, host_state, &payload))
        }
        _ => Response::not_found(),
    }
}

/// The seat table (a new user's while there is none) and why it cannot be edited; the decision
/// model (null while none is set up) and why it cannot be edited; which sources have a key (the
/// `key_set` of the one in use), the masked text of each saved key, and the sources the page can
/// offer; a key itself is never part of the answer. The preview never opens the installed App's
/// key file, so there every source shows as having none.
pub(super) fn state(root: &Path, preview: bool) -> Response {
    let (table, error) = match seats::read_as(root, preview) {
        Ok(table) => (table, Value::Null),
        Err(error) => (Value::Null, json!(error)),
    };
    let (model, model_error) = match decision_model::read(root) {
        Ok(model) => (model.unwrap_or(Value::Null), Value::Null),
        Err(error) => (Value::Null, json!(error)),
    };
    let (keys, key_error, key_previews) = if preview {
        (decision_model::no_keys(), Value::Null, json!({}))
    } else {
        let (keys, key_error) = match decision_model::keys_state(root) {
            Ok(keys) => (keys, Value::Null),
            Err(error) => (decision_model::no_keys(), json!(error)),
        };
        (keys, key_error, decision_model::key_previews(root))
    };
    let current = model["decision_provider"].as_str().unwrap_or("gemini");
    let model_needed =
        model.is_null() && model_error.is_null() && decision_model::legacy_names_one(root);
    Response::json(&json!({"document": table, "error": error,
        "model": model, "model_error": model_error, "model_needed": model_needed,
        "key_set": keys[current] == true, "keys": keys, "key_error": key_error,
        "key_previews": key_previews, "providers": decision_model::providers()}))
}

/// Each connected host's agn-score follows a saved decision model or key at once.
fn sync_score_skills(host_state: &Mutex<Option<Hosts>>) -> Vec<Value> {
    let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    guard
        .as_ref()
        .map(Hosts::sync_score_skills)
        .unwrap_or_default()
}

fn save_key(root: &Path, host_state: &Mutex<Option<Hosts>>, payload: &Value) -> Response {
    let saved = decision_model::save_key(root, payload)
        .and_then(|provider| decision_model::keys_state(root).map(|keys| (provider, keys)));
    match saved {
        Ok((provider, keys)) => Response::json(&json!({"provider": provider,
            "key_set": keys[provider] == true, "keys": keys,
            "key_previews": decision_model::key_previews(root),
            "failures": sync_score_skills(host_state)})),
        Err(error) => Response::error(400, &error),
    }
}

/// `?provider=<id>[&base_url=<url>][&refresh=1]`: the models the source lists now.
fn models(root: &Path, query: &str) -> Response {
    let Ok(url) = reqwest::Url::parse(&format!("http://local/?{query}")) else {
        return Response::error(400, "Invalid query parameters");
    };
    let param = |name: &str| {
        url.query_pairs()
            .find(|(key, _)| key == name)
            .map(|(_, value)| value.into_owned())
    };
    let provider = param("provider").unwrap_or_default();
    let refresh = param("refresh").is_some_and(|value| value == "1");
    match decision_model::fetch_models(root, &provider, param("base_url").as_deref(), refresh) {
        Ok(models) => Response::json(&json!({"provider": provider, "models": models})),
        Err((status, error)) => Response::error(status, &error),
    }
}

/// `{"seats"?: seats.json, "model"?: decision-model.json}`: either or both, each checked before
/// either is written. The rules files follow the table at once, as they name its groups and the
/// sentence of whoever picks the seats.
fn save(root: &Path, host_state: &Mutex<Option<Hosts>>, payload: &Value) -> Response {
    let Some(fields) = payload.as_object() else {
        return Response::error(400, "The request must be an object");
    };
    if let Some(key) = fields
        .keys()
        .find(|key| !matches!(key.as_str(), "seats" | "model"))
    {
        return Response::error(400, &format!("Unknown field: {key}"));
    }
    let mut table = fields.get("seats").cloned();
    let mut model = fields.get("model").cloned();
    if let Some(table) = table.as_mut() {
        seats::normalize(table);
        if let Err(error) = seats::validate(table) {
            return Response::error(400, &error);
        }
    }
    if let Some(model) = model.as_mut() {
        decision_model::normalize(model);
        if let Err(error) = decision_model::validate(model) {
            return Response::error(400, &error);
        }
    }
    // The model first: a table that picks by the decision model must not find it missing.
    if let Some(model) = &model
        && let Err(error) = decision_model::save(root, model)
    {
        return Response::error(500, &error);
    }
    // A saved table syncs every Skill with the rules below; a model alone syncs agn-score.
    let Some(table) = table else {
        let failures = if model.is_some() {
            sync_score_skills(host_state)
        } else {
            Vec::new()
        };
        return Response::json(&json!({"saved": true, "failures": failures}));
    };
    let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    if let Err(error) = seats::save(root, &table) {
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
