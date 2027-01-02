use crate::data_files::valid_id;
use crate::preferences::general::text;
use crate::response::{Response, post};
use serde_json::{Value, json};
use std::path::Path;

pub(crate) fn request(
    root: &Path,
    config: &Path,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    if path == "/app/conversations/rename" {
        return post(method, action, body, |payload| {
            let (Some(id), Some(title)) = (
                payload["id"].as_str().filter(|id| valid_id(id)),
                payload["title"].as_str(),
            ) else {
                return Response::error(
                    400,
                    text(
                        "需要有效的会话 ID 与标题",
                        "A valid conversation ID and title are required",
                    ),
                );
            };
            let result = crate::manage::rename(root, id, title);
            if result["status"] == "renamed" {
                // The mark is only a display preference; a rename that stuck stays done without it.
                let _ = crate::manage::renamed::mark(config, id);
            }
            Response::json(&result)
        });
    }
    if path == "/app/workspaces/forget" {
        return post(method, action, body, |payload| {
            let Some(group) = payload["group"].as_str().filter(|id| valid_id(id)) else {
                return Response::error(
                    400,
                    text("需要有效的工作区 ID", "A valid Workspace ID is required"),
                );
            };
            let cutoff = match payload.get("updated_before") {
                None => None,
                Some(value) => match value.as_i64().filter(|cutoff| *cutoff > 0) {
                    Some(cutoff) => Some(cutoff),
                    None => {
                        return Response::error(
                            400,
                            text(
                                "updated_before 必须是有效的毫秒时间",
                                "updated_before must be a valid timestamp in milliseconds",
                            ),
                        );
                    }
                },
            };
            Response::json(&match cutoff {
                Some(cutoff) => crate::manage::forget_before(root, group, cutoff),
                None => crate::manage::forget(root, group),
            })
        });
    }
    let op: Option<fn(&Path, &str) -> Value> = match path {
        "/app/workspaces/handoff" => Some(crate::manage::handoff),
        "/app/workspaces/cancel-handoff" => Some(crate::manage::cancel_handoff),
        "/app/workspaces/mark-taken-over" => Some(crate::manage::mark_taken_over),
        _ => None,
    };
    if let Some(op) = op {
        return post(method, action, body, |payload| {
            let Some(group) = payload["group"].as_str().filter(|id| valid_id(id)) else {
                return Response::error(
                    400,
                    text("需要有效的工作区 ID", "A valid Workspace ID is required"),
                );
            };
            Response::json(&op(root, group))
        });
    }
    if path == "/app/conversations/delete" {
        return post(method, action, body, |payload| {
            delete_conversations(root, &payload)
        });
    }
    // The entry dispatches by the same paths; a mismatch answers 404 instead of panicking.
    Response::not_found()
}

fn delete_conversations(root: &Path, payload: &Value) -> Response {
    let Some(ids) = payload
        .get("ids")
        .and_then(Value::as_array)
        .filter(|ids| !ids.is_empty() && ids.iter().all(|id| id.as_str().is_some_and(valid_id)))
    else {
        return Response::error(
            400,
            text(
                "ids 必须为非空的有效会话 ID 数组",
                "ids must be a nonempty array of valid conversation IDs",
            ),
        );
    };
    let cutoff = match payload.get("updated_before") {
        None => None,
        Some(value) => match value.as_i64().filter(|cutoff| *cutoff > 0) {
            Some(cutoff) => Some(cutoff),
            None => {
                return Response::error(
                    400,
                    text(
                        "updated_before 必须是有效的毫秒时间",
                        "updated_before must be a valid timestamp in milliseconds",
                    ),
                );
            }
        },
    };
    let results: Vec<Value> = match cutoff {
        Some(cutoff) => crate::manage::cleanup(
            root,
            &ids.iter()
                .map(|id| id.as_str().unwrap().to_owned())
                .collect::<Vec<_>>(),
            cutoff,
        ),
        None => ids
            .iter()
            .map(|id| crate::manage::delete(root, id.as_str().unwrap()))
            .collect(),
    };
    Response::json(&json!({"results": results}))
}
