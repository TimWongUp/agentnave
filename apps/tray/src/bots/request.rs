use super::client::BotRuntime;
use super::store::{self, DEFAULT_RECALL_LIMIT, StoreError};
use super::trim;
use crate::response::{self, Response};
use crate::tool_dirs::ToolDirs;
use serde_json::{Map, Value, json};
use std::path::{Path, PathBuf};
use tauri::{AppHandle, Manager};

pub(crate) struct RequestContext<'a> {
    pub root: &'a Path,
    pub home: PathBuf,
    pub app_data: Option<PathBuf>,
    pub tool_dirs: Option<ToolDirs>,
    pub runtime: &'a BotRuntime,
    pub models_override: Option<Value>,
}

pub(crate) fn request(
    app: &AppHandle,
    reader: &crate::data::Reader,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    let runtime = app.state::<BotRuntime>();
    let home = store::default_bots_root()
        .parent()
        .map(Path::to_path_buf)
        .unwrap_or_default();
    let ctx = RequestContext {
        root: reader.root(),
        home,
        app_data: app.path().app_data_dir().ok(),
        tool_dirs: reader.tool_dirs(),
        runtime: &runtime,
        models_override: None,
    };
    request_with(&ctx, method, path, action, body)
}

pub(crate) fn request_with(
    ctx: &RequestContext<'_>,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    let (route, query) = path.split_once('?').unwrap_or((path, ""));
    match (method, route) {
        ("GET", "/app/bots") => {
            let state = match &ctx.models_override {
                Some(models) => store::list_state_with(ctx.root, &ctx.home, models.clone()),
                None => store::list_state(ctx.root, &ctx.home),
            };
            Response::json(&state)
        }
        (_, "/app/bots") => Response::error(405, "此路由只接受 GET"),
        ("GET", "/app/bots/memory") => get_memory(ctx, query),
        (_, "/app/bots/memory") => Response::error(405, "此路由只接受 GET"),
        ("GET", "/app/bots/memory/recall") => get_recall(ctx, query),
        (_, "/app/bots/memory/recall") => Response::error(405, "此路由只接受 GET"),
        (_, "/app/bots/save") => {
            response::post(method, action, body, |payload| post_save_bot(ctx, &payload))
        }
        (_, "/app/bots/delete") => response::post(method, action, body, |payload| {
            post_delete_bot(ctx, &payload)
        }),
        (_, "/app/bots/memory/save-profile") => response::post(method, action, body, |payload| {
            post_memory_save_profile(ctx, &payload)
        }),
        (_, "/app/bots/memory/import") => response::post(method, action, body, |payload| {
            post_memory_import(ctx, &payload)
        }),
        (_, "/app/bots/memory/dismiss-import") => response::post(method, action, body, |payload| {
            post_memory_dismiss_import(ctx, &payload)
        }),
        (
            _,
            "/app/bots/steward/toggle"
            | "/app/bots/terminal"
            | "/app/bots/rooms/runtime"
            | "/app/bots/rooms/save"
            | "/app/bots/rooms/delete"
            | "/app/bots/rooms/send"
            | "/app/bots/rooms/cancel"
            | "/app/bots/rooms/answer-prompt",
        ) => Response::error(410, super::RETIRED),
        _ => Response::not_found(),
    }
}

fn store_error(err: StoreError) -> Response {
    Response::error(err.status, &err.message)
}

fn query_param(query: &str, name: &str) -> Option<String> {
    query.split('&').find_map(|pair| {
        let raw = pair.strip_prefix(name)?.strip_prefix('=')?;
        crate::usage::percent_decode(&raw.replace('+', " "))
    })
}

fn req_nonblank<'a>(payload: &'a Value, key: &str) -> Result<&'a str, Response> {
    payload[key]
        .as_str()
        .map(trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| Response::error(400, &format!("缺少有效参数 `{key}`")))
}

fn get_memory(ctx: &RequestContext<'_>, query: &str) -> Response {
    let Some(bot) = query_param(query, "bot") else {
        return Response::error(400, "缺少 bot 参数");
    };
    match store::read_memory_overview(ctx.root, &ctx.home, &bot) {
        Ok(mut value) => {
            if let Some(obj) = value.as_object_mut() {
                obj.insert(
                    "import_job".into(),
                    serde_json::to_value(ctx.runtime.import_job(trim(&bot))).unwrap_or(Value::Null),
                );
            }
            Response::json(&value)
        }
        Err(err) => store_error(err),
    }
}

fn get_recall(ctx: &RequestContext<'_>, query: &str) -> Response {
    let Some(bot) = query_param(query, "bot").filter(|s| !trim(s).is_empty()) else {
        return Response::error(400, "缺少 bot 参数");
    };
    let q = query_param(query, "query").unwrap_or_default();
    let limit = match query_param(query, "limit") {
        Some(raw) if !raw.trim().is_empty() => match raw.trim().parse::<usize>() {
            Ok(n) => n,
            Err(_) => return Response::error(400, "limit 必须为正整数"),
        },
        _ => DEFAULT_RECALL_LIMIT,
    };
    match store::recall_local(ctx.root, &ctx.home, &bot, &q, limit) {
        Ok(matches) => Response::json(&json!({ "matches": matches })),
        Err(err) => store_error(err),
    }
}

fn post_save_bot(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let quiescence = store::UpgradeQuiescence {
        runtime: ctx.runtime,
        app_data: ctx.app_data.as_deref(),
        tool_dirs: ctx.tool_dirs.as_ref(),
        wait_budget: crate::update::guard::PREFLIGHT_WAIT,
    };
    match store::save_bot_with(ctx.root, &ctx.home, payload, Some(&quiescence)) {
        Ok(bot) => Response::json(&json!({ "ok": true, "bot": bot })),
        Err(err) => store_error(err),
    }
}

fn post_delete_bot(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let id = match req_nonblank(payload, "id") {
        Ok(id) => id,
        Err(reply) => return reply,
    };
    let remove_dir = match payload.get("remove_dir") {
        None | Some(Value::Null) => false,
        Some(Value::Bool(v)) => *v,
        Some(_) => return Response::error(400, "remove_dir 必须为布尔值"),
    };
    match store::delete_bot(ctx.root, &ctx.home, id, remove_dir) {
        Ok(removed_dir) => Response::json(&json!({ "ok": true, "removed_dir": removed_dir })),
        Err(err) => store_error(err),
    }
}

fn call_memory_action(
    ctx: &RequestContext<'_>,
    args: Map<String, Value>,
) -> Result<Value, Response> {
    ctx.runtime
        .call_tool(
            ctx.root,
            ctx.app_data.as_deref(),
            ctx.tool_dirs.as_ref(),
            "bot_memory_action",
            Value::Object(args),
        )
        .map_err(|err| Response::error(500, &err))
}

fn post_memory_save_profile(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    if let Some(msg) = crate::update::guard::blocking_message(ctx.root) {
        return Response::error(409, &msg);
    }
    let bot = match req_nonblank(payload, "bot") {
        Ok(b) => b,
        Err(reply) => return reply,
    };
    if bot == super::STEWARD_BOT_ID {
        return Response::error(400, "总管已停用，只保留历史与资产，不能修改长期档案");
    }
    if let Err(err) = store::find_bot(ctx.root, bot) {
        return store_error(err);
    }
    let Some(profile) = payload["profile"].as_str() else {
        return Response::error(400, "参数 `profile` 必须为字符串");
    };
    let expected_sha = match req_nonblank(payload, "expected_profile_sha") {
        Ok(s) => s,
        Err(reply) => return reply,
    };
    let mut args = Map::new();
    args.insert("action".into(), json!("save_profile"));
    args.insert("bot".into(), json!(bot));
    args.insert("new_profile".into(), json!(profile));
    args.insert("expected_profile_sha".into(), json!(expected_sha));
    let res = match call_memory_action(ctx, args) {
        Ok(val) => val,
        Err(reply) => return reply,
    };
    Response::json(&json!({
        "ok": true,
        "profile_sha": res.get("profile_sha").cloned().unwrap_or(Value::Null),
    }))
}

fn post_memory_import(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    if let Some(msg) = crate::update::guard::blocking_message(ctx.root) {
        return Response::error(409, &msg);
    }
    let bot = match req_nonblank(payload, "bot") {
        Ok(b) => b,
        Err(reply) => return reply,
    };
    if bot == super::STEWARD_BOT_ID {
        return Response::error(400, "总管已停用，只保留历史与资产，不能导入记忆");
    }
    let bot_cfg = match store::find_bot(ctx.root, bot) {
        Ok(cfg) => cfg,
        Err(err) => return store_error(err),
    };
    let raw_text = match req_nonblank(payload, "raw_text") {
        Ok(text) => text,
        Err(reply) => return reply,
    };
    let seat = match payload.get("seat") {
        None | Some(Value::Null) => None,
        Some(Value::String(raw)) => {
            let trimmed = trim(raw);
            if trimmed.is_empty() {
                None
            } else if trimmed == "auto" {
                return Response::error(400, "导入记忆不支持 seat='auto'，请选择具体本地工位");
            } else {
                Some(trimmed.to_owned())
            }
        }
        Some(_) => return Response::error(400, "参数 `seat` 必须为字符串"),
    };
    if seat.is_none() && !store::has_valid_legacy_binding(ctx.root, &bot_cfg) {
        return Response::error(
            400,
            "该员工未绑定有效独立环境，请先选择执行工位后再导入记忆",
        );
    }
    let mut args = Map::new();
    args.insert("action".into(), json!("start_import"));
    args.insert("bot".into(), json!(bot));
    args.insert("raw_text".into(), json!(raw_text));
    if let Some(seat_id) = seat {
        args.insert("seat".into(), json!(seat_id));
    }
    args.insert("wait".into(), json!(false));
    args.insert(
        "manager_session_id".into(),
        json!(format!("tray-bot-memory:{bot}")),
    );
    let res = match call_memory_action(ctx, args) {
        Ok(val) => val,
        Err(reply) => return reply,
    };
    let invocation_id = res.get("invocation_id").cloned().unwrap_or(Value::Null);
    if let Some(inv_id) = invocation_id.as_str() {
        ctx.runtime.spawn_import_wait(
            ctx.root.to_path_buf(),
            ctx.app_data.clone(),
            ctx.tool_dirs.clone(),
            bot.to_owned(),
            inv_id.to_owned(),
        );
    }
    Response::json(&json!({
        "ok": true,
        "invocation_id": invocation_id,
    }))
}

fn post_memory_dismiss_import(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let bot = match req_nonblank(payload, "bot") {
        Ok(b) => b,
        Err(reply) => return reply,
    };
    ctx.runtime.clear_import_job(bot);
    Response::json(&json!({ "ok": true }))
}
