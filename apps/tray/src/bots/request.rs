use super::client::{AnswerPromptParams, BotRuntime, SendRoomParams};
use super::store::{self, DEFAULT_RECALL_LIMIT, StoreError};
use super::{STEWARD_BOT_ID, trim};
use crate::data::Reader;
use crate::response::{self, Response};
use crate::terminal::Terminals;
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
    pub terminals: Option<&'a Terminals>,
    pub reader: Option<&'a Reader>,
    pub models_override: Option<Value>,
}

pub(crate) fn request(
    app: &AppHandle,
    reader: &Reader,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    let runtime = app.state::<BotRuntime>();
    let terminals = app.state::<Terminals>();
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
        terminals: Some(&terminals),
        reader: Some(reader),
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
        ("GET", "/app/bots/rooms/runtime") => {
            let live_seats = match ctx.reader {
                Some(reader) => reader.live_conversation_seats(),
                None => Reader::new(ctx.root.to_path_buf()).live_conversation_seats(),
            };
            Response::json(&ctx.runtime.snapshot_rooms_with_live(&live_seats))
        }
        (_, "/app/bots/rooms/runtime") => Response::error(405, "此路由只接受 GET"),

        (_, "/app/bots/save") => {
            response::post(method, action, body, |payload| post_save_bot(ctx, &payload))
        }
        (_, "/app/bots/delete") => response::post(method, action, body, |payload| {
            post_delete_bot(ctx, &payload)
        }),
        (_, "/app/bots/steward/toggle") => response::post(method, action, body, |payload| {
            post_steward_toggle(ctx, &payload)
        }),
        (_, "/app/bots/rooms/save") => response::post(method, action, body, |payload| {
            post_save_room(ctx, &payload)
        }),
        (_, "/app/bots/rooms/delete") => response::post(method, action, body, |payload| {
            post_delete_room(ctx, &payload)
        }),
        (_, "/app/bots/terminal") => {
            response::post(method, action, body, |payload| post_terminal(ctx, &payload))
        }
        (_, "/app/bots/rooms/send") => response::post(method, action, body, |payload| {
            post_rooms_send(ctx, &payload)
        }),
        (_, "/app/bots/rooms/cancel") => response::post(method, action, body, |payload| {
            post_rooms_cancel(ctx, &payload)
        }),
        (_, "/app/bots/rooms/answer-prompt") => response::post(method, action, body, |payload| {
            post_rooms_answer_prompt(ctx, &payload)
        }),
        (_, "/app/bots/memory/save-profile") => response::post(method, action, body, |payload| {
            post_memory_save_profile(ctx, &payload)
        }),
        (_, "/app/bots/memory/resolve") => response::post(method, action, body, |payload| {
            post_memory_resolve(ctx, &payload)
        }),
        (_, "/app/bots/memory/promote") => response::post(method, action, body, |payload| {
            post_memory_promote(ctx, &payload)
        }),
        (_, "/app/bots/memory/import") => response::post(method, action, body, |payload| {
            post_memory_import(ctx, &payload)
        }),
        (_, "/app/bots/memory/dream") => response::post(method, action, body, |payload| {
            post_memory_dream(ctx, &payload)
        }),
        (_, "/app/bots/memory/apply-dream") => response::post(method, action, body, |payload| {
            post_memory_apply_dream(ctx, &payload)
        }),
        (_, "/app/bots/memory/dismiss-dream") => response::post(method, action, body, |payload| {
            post_memory_dismiss_dream(ctx, &payload)
        }),
        (_, "/app/bots/memory/dismiss-import") => response::post(method, action, body, |payload| {
            post_memory_dismiss_import(ctx, &payload)
        }),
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

fn opt_nonblank<'a>(payload: &'a Value, key: &str) -> Result<Option<&'a str>, Response> {
    match payload.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(s)) => {
            let trimmed = trim(s);
            Ok((!trimmed.is_empty()).then_some(trimmed))
        }
        Some(_) => Err(Response::error(400, &format!("参数 `{key}` 必须为字符串"))),
    }
}

fn opt_string_list(payload: &Value, key: &str) -> Result<Option<Vec<String>>, Response> {
    match payload.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::Array(arr)) => {
            let mut list = Vec::with_capacity(arr.len());
            for item in arr {
                let s = item
                    .as_str()
                    .map(trim)
                    .filter(|v| !v.is_empty())
                    .ok_or_else(|| {
                        Response::error(400, &format!("参数 `{key}` 只能包含非空字符串"))
                    })?;
                list.push(s.to_owned());
            }
            Ok(Some(list))
        }
        Some(_) => Err(Response::error(400, &format!("参数 `{key}` 必须为数组"))),
    }
}

fn get_memory(ctx: &RequestContext<'_>, query: &str) -> Response {
    let scope = query_param(query, "scope").unwrap_or_else(|| "private".to_owned());
    let bot = query_param(query, "bot");
    match store::read_memory_overview(ctx.root, &ctx.home, bot.as_deref(), &scope) {
        Ok(mut value) => {
            if let Some(obj) = value.as_object_mut() {
                obj.insert(
                    "dream_job".into(),
                    serde_json::to_value(ctx.runtime.dream_job(&scope, bot.as_deref()))
                        .unwrap_or(Value::Null),
                );
                obj.insert(
                    "import_job".into(),
                    serde_json::to_value(ctx.runtime.import_job(&scope, bot.as_deref()))
                        .unwrap_or(Value::Null),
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
    match store::save_bot(ctx.root, &ctx.home, payload) {
        Ok(bot) => {
            ctx.runtime.clear_all_idle_room_conversations();
            Response::json(&json!({ "ok": true, "bot": bot }))
        }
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

fn post_steward_toggle(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let Some(enabled) = payload["enabled"].as_bool() else {
        return Response::error(400, "enabled 必须为布尔值");
    };
    match store::set_steward_enabled(ctx.root, enabled) {
        Ok(value) => Response::json(&json!({ "ok": true, "steward_enabled": value })),
        Err(err) => store_error(err),
    }
}

fn post_save_room(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    match store::save_room(ctx.root, &ctx.home, payload) {
        Ok(room) => {
            if let Some(id) = room["id"].as_str() {
                ctx.runtime.clear_room_conversation(id);
            }
            if let Some(orig) = payload["original_id"].as_str() {
                ctx.runtime.clear_room_conversation(orig);
            }
            Response::json(&json!({ "ok": true, "room": room }))
        }
        Err(err) => store_error(err),
    }
}

fn post_delete_room(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let id = match req_nonblank(payload, "id") {
        Ok(id) => id,
        Err(reply) => return reply,
    };
    match store::delete_room(ctx.root, id) {
        Ok(()) => Response::json(&json!({ "ok": true })),
        Err(err) => store_error(err),
    }
}

fn post_terminal(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let bot_id = match req_nonblank(payload, "bot_id") {
        Ok(id) => id,
        Err(reply) => return reply,
    };
    let Some(terminals) = ctx.terminals else {
        return Response::error(500, "无法访问终端管理器");
    };
    let cols = payload["cols"].as_u64();
    let rows = payload["rows"].as_u64();
    let light = payload["light"].as_bool().unwrap_or(false);
    terminals.start_bot(ctx.root, bot_id, cols, rows, light)
}

fn post_rooms_send(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let room_id = match req_nonblank(payload, "room_id") {
        Ok(id) => id,
        Err(reply) => return reply,
    };
    let prompt = match req_nonblank(payload, "prompt") {
        Ok(text) => text,
        Err(reply) => return reply,
    };
    let room = match store::find_room(ctx.root, room_id) {
        Ok(room) => room,
        Err(err) => return store_error(err),
    };
    if room.bots.iter().any(|b| b == STEWARD_BOT_ID)
        && !store::read_bots(ctx.root)
            .map(|f| f.steward_enabled)
            .unwrap_or(true)
    {
        return Response::error(403, "总管已关闭，请先在设置 → Bot 中开启总管");
    }
    let mentions = match opt_string_list(payload, "mentions") {
        Ok(list) => list,
        Err(reply) => return reply,
    };
    let all_members = payload["all_members"].as_bool().unwrap_or(false);
    let is_winding_down = payload["is_winding_down"].as_bool().unwrap_or(false);
    let conversation_id = match opt_nonblank(payload, "conversation_id") {
        Ok(cid) => cid.map(str::to_owned),
        Err(reply) => return reply,
    };
    match ctx.runtime.send_room_message(SendRoomParams {
        root: ctx.root,
        app_data: ctx.app_data.clone(),
        tool_dirs: ctx.tool_dirs.clone(),
        room_id,
        prompt,
        mentions,
        all_members,
        is_winding_down,
        conversation_id,
    }) {
        Ok(outcome) => Response::json(&json!({
            "ok": true,
            "queued": outcome.queued,
            "queue_id": outcome.queue_id,
            "group_id": outcome.group_id,
            "round_id": outcome.round_id,
            "runtime": outcome.runtime,
        })),
        Err(err) => Response::error(500, &err),
    }
}

fn post_rooms_cancel(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let room_id = match req_nonblank(payload, "room_id") {
        Ok(id) => id,
        Err(reply) => return reply,
    };
    let queue_id = match opt_nonblank(payload, "queue_id") {
        Ok(qid) => qid,
        Err(reply) => return reply,
    };
    match ctx.runtime.cancel_room(
        ctx.root,
        ctx.app_data.as_deref(),
        ctx.tool_dirs.as_ref(),
        room_id,
        queue_id,
    ) {
        Ok(runtime) => Response::json(&json!({ "ok": true, "runtime": runtime })),
        Err(err) if queue_id.is_some() => Response::error(409, &err),
        Err(err) => Response::error(500, &err),
    }
}

fn post_rooms_answer_prompt(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let room_id = match req_nonblank(payload, "room_id") {
        Ok(id) => id,
        Err(reply) => return reply,
    };
    let invocation_id = match req_nonblank(payload, "invocation_id") {
        Ok(id) => id,
        Err(reply) => return reply,
    };
    let prompt_id = match req_nonblank(payload, "prompt_id") {
        Ok(id) => id,
        Err(reply) => return reply,
    };
    let decision = match opt_nonblank(payload, "decision") {
        Ok(d) => d,
        Err(reply) => return reply,
    };
    let reason = match opt_nonblank(payload, "reason") {
        Ok(r) => r,
        Err(reply) => return reply,
    };
    let answers = payload.get("answers").filter(|v| !v.is_null());
    match ctx.runtime.answer_room_prompt(AnswerPromptParams {
        root: ctx.root,
        app_data: ctx.app_data.as_deref(),
        tool_dirs: ctx.tool_dirs.as_ref(),
        room_id,
        invocation_id,
        prompt_id,
        decision,
        reason,
        answers,
    }) {
        Ok(runtime) => Response::json(&json!({ "ok": true, "runtime": runtime })),
        Err(err) => Response::error(500, &err),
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
    let scope = match req_nonblank(payload, "scope") {
        Ok(s) => s,
        Err(reply) => return reply,
    };
    let bot = match opt_nonblank(payload, "bot") {
        Ok(b) => b,
        Err(reply) => return reply,
    };
    let Some(profile) = payload["profile"].as_str() else {
        return Response::error(400, "参数 `profile` 必须为字符串");
    };
    let expected_sha = match opt_nonblank(payload, "expected_profile_sha") {
        Ok(s) => s,
        Err(reply) => return reply,
    };
    let (target_dir, _) = match store::resolve_memory_target(ctx.root, &ctx.home, bot, scope) {
        Ok(target) => target,
        Err(err) => return store_error(err),
    };
    let mut args = Map::new();
    args.insert("action".into(), json!("apply_dream"));
    args.insert("scope".into(), json!(scope));
    if let Some(bot_id) = bot {
        args.insert("bot".into(), json!(bot_id));
    }
    args.insert("new_profile".into(), json!(profile));
    args.insert("summary_text".into(), json!("手动更新长期档案"));
    if let Some(sha) = expected_sha {
        args.insert("expected_profile_sha".into(), json!(sha));
    }
    let res = match call_memory_action(ctx, args) {
        Ok(val) => val,
        Err(reply) => return reply,
    };
    let profile_sha = store::profile_fingerprint(&target_dir);
    let backup = res.get("backup").cloned().unwrap_or(Value::Null);
    Response::json(&json!({
        "ok": true,
        "profile_sha": profile_sha,
        "backup": backup,
    }))
}

fn post_memory_resolve(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let scope = match req_nonblank(payload, "scope") {
        Ok(s) => s,
        Err(reply) => return reply,
    };
    let bot = match opt_nonblank(payload, "bot") {
        Ok(b) => b,
        Err(reply) => return reply,
    };
    let item_id = match req_nonblank(payload, "item_id") {
        Ok(id) => id,
        Err(reply) => return reply,
    };
    let decision = match req_nonblank(payload, "decision") {
        Ok(d) => d,
        Err(reply) => return reply,
    };
    if !matches!(decision, "approve" | "reject") {
        return Response::error(400, "decision 仅支持 approve 或 reject");
    }
    if let Err(err) = store::resolve_memory_target(ctx.root, &ctx.home, bot, scope) {
        return store_error(err);
    }
    let mut args = Map::new();
    args.insert("action".into(), json!("resolve_pending"));
    args.insert("scope".into(), json!(scope));
    if let Some(bot_id) = bot {
        args.insert("bot".into(), json!(bot_id));
    }
    args.insert("item_id".into(), json!(item_id));
    args.insert("decision".into(), json!(decision));
    let res = match call_memory_action(ctx, args) {
        Ok(val) => val,
        Err(reply) => return reply,
    };
    Response::json(&json!({
        "ok": true,
        "item": res.get("item").cloned().unwrap_or(Value::Null),
    }))
}

fn post_memory_promote(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let bot = match req_nonblank(payload, "bot") {
        Ok(b) => b,
        Err(reply) => return reply,
    };
    if let Err(err) = store::find_bot(ctx.root, bot) {
        return store_error(err);
    }
    let fact_ids = match opt_string_list(payload, "fact_ids") {
        Ok(Some(list)) if !list.is_empty() => list,
        Ok(_) => return Response::error(400, "fact_ids 必须是非空数组"),
        Err(reply) => return reply,
    };
    let mut args = Map::new();
    args.insert("action".into(), json!("promote_to_shared"));
    args.insert("bot".into(), json!(bot));
    args.insert("fact_ids".into(), json!(fact_ids));
    let res = match call_memory_action(ctx, args) {
        Ok(val) => val,
        Err(reply) => return reply,
    };
    Response::json(&json!({
        "ok": true,
        "result": res.get("result").cloned().unwrap_or(Value::Null),
    }))
}

fn post_memory_import(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let bot = match req_nonblank(payload, "bot") {
        Ok(b) => b,
        Err(reply) => return reply,
    };
    if let Err(err) = store::find_bot(ctx.root, bot) {
        return store_error(err);
    }
    let scope = match req_nonblank(payload, "scope") {
        Ok(s) => s,
        Err(reply) => return reply,
    };
    if !matches!(scope, "private" | "shared") {
        return Response::error(400, "scope 仅支持 private 或 shared");
    }
    let raw_text = match req_nonblank(payload, "raw_text") {
        Ok(text) => text,
        Err(reply) => return reply,
    };
    let mut args = Map::new();
    args.insert("action".into(), json!("start_import"));
    args.insert("bot".into(), json!(bot));
    args.insert("scope".into(), json!(scope));
    args.insert("raw_text".into(), json!(raw_text));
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
            scope.to_owned(),
            inv_id.to_owned(),
        );
    }
    Response::json(&json!({
        "ok": true,
        "invocation_id": invocation_id,
    }))
}

fn post_memory_dream(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let bot = match req_nonblank(payload, "bot") {
        Ok(b) => b,
        Err(reply) => return reply,
    };
    if let Err(err) = store::find_bot(ctx.root, bot) {
        return store_error(err);
    }
    let scope = match req_nonblank(payload, "scope") {
        Ok(s) => s,
        Err(reply) => return reply,
    };
    if !matches!(scope, "private" | "shared") {
        return Response::error(400, "scope 仅支持 private 或 shared");
    }
    let mut args = Map::new();
    args.insert("action".into(), json!("start_dream"));
    args.insert("bot".into(), json!(bot));
    args.insert("scope".into(), json!(scope));
    args.insert("wait".into(), json!(false));
    args.insert(
        "manager_session_id".into(),
        json!(format!("tray-bot-memory:{bot}")),
    );
    let res = match call_memory_action(ctx, args) {
        Ok(val) => val,
        Err(reply) => return reply,
    };
    let Some(target_dir) = res["target_dir"]
        .as_str()
        .filter(|s| !trim(s).is_empty())
        .map(str::to_owned)
    else {
        return Response::error(500, "本地服务未返回整理目标目录");
    };
    let invocation_id = res.get("invocation_id").cloned().unwrap_or(Value::Null);
    let dream_id = res.get("dream_id").cloned().unwrap_or(Value::Null);
    let base_profile_sha = res.get("base_profile_sha").cloned().unwrap_or(Value::Null);
    let backup = res.get("backup").cloned().unwrap_or(Value::Null);
    if let Some(inv_id) = invocation_id.as_str() {
        ctx.runtime.spawn_dream_wait(
            ctx.root.to_path_buf(),
            ctx.app_data.clone(),
            ctx.tool_dirs.clone(),
            bot.to_owned(),
            scope.to_owned(),
            target_dir.clone(),
            inv_id.to_owned(),
            dream_id.as_str().map(str::to_owned),
            base_profile_sha.as_str().map(str::to_owned),
            backup.as_str().map(str::to_owned),
        );
    }
    Response::json(&json!({
        "ok": true,
        "invocation_id": invocation_id,
        "dream_id": dream_id,
        "base_profile_sha": base_profile_sha,
        "backup": backup,
        "target_dir": target_dir,
    }))
}

fn post_memory_apply_dream(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let scope = match req_nonblank(payload, "scope") {
        Ok(s) => s,
        Err(reply) => return reply,
    };
    let bot = match opt_nonblank(payload, "bot") {
        Ok(b) => b,
        Err(reply) => return reply,
    };
    let (target_dir, _) = match store::resolve_memory_target(ctx.root, &ctx.home, bot, scope) {
        Ok(target) => target,
        Err(err) => return store_error(err),
    };
    let Some(expected_dir) = payload["expected_dir"]
        .as_str()
        .filter(|s| !trim(s).is_empty())
    else {
        return Response::error(400, "缺少有效参数 `expected_dir`");
    };
    if !store::dirs_same(Path::new(expected_dir), &target_dir) {
        return Response::error(409, "目标记忆目录已变更，请重新整理记忆后再批准");
    }
    let expected_sha = match req_nonblank(payload, "expected_profile_sha") {
        Ok(s) => s,
        Err(reply) => return reply,
    };
    let new_profile = match payload.get("new_profile") {
        None | Some(Value::Null) => None,
        Some(Value::String(s)) if s.trim().is_empty() => {
            return Response::error(400, "new_profile 不能为空，如需清空请直接在档案框保存");
        }
        Some(Value::String(s)) => Some(s.as_str()),
        Some(_) => return Response::error(400, "new_profile 必须为字符串"),
    };
    let fact_ids = match opt_string_list(payload, "fact_ids") {
        Ok(list) => list,
        Err(reply) => return reply,
    };
    let summary_text = match opt_nonblank(payload, "summary_text") {
        Ok(s) => s,
        Err(reply) => return reply,
    };
    let dream_id = match opt_nonblank(payload, "dream_id") {
        Ok(s) => s,
        Err(reply) => return reply,
    };

    let mut args = Map::new();
    args.insert("action".into(), json!("apply_dream"));
    args.insert("scope".into(), json!(scope));
    if let Some(bot_id) = bot {
        args.insert("bot".into(), json!(bot_id));
    }
    if let Some(profile) = new_profile {
        args.insert("new_profile".into(), json!(profile));
    }
    if let Some(ids) = fact_ids {
        args.insert("fact_ids".into(), json!(ids));
    }
    if let Some(summary) = summary_text {
        args.insert("summary_text".into(), json!(summary));
    }
    args.insert("expected_profile_sha".into(), json!(expected_sha));
    args.insert("expected_dir".into(), json!(expected_dir));
    if let Some(did) = dream_id {
        args.insert("dream_id".into(), json!(did));
    }
    let res = match call_memory_action(ctx, args) {
        Ok(val) => val,
        Err(reply) => return reply,
    };
    ctx.runtime.clear_dream_job(scope, bot);
    Response::json(&json!({
        "ok": true,
        "already_applied": res["already_applied"].as_bool().unwrap_or(false),
        "profile_updated": res["profile_updated"].as_bool().unwrap_or(false),
        "forgotten": res.get("forgotten").and_then(Value::as_array).cloned().unwrap_or_default(),
        "backup": res.get("backup").cloned().unwrap_or(Value::Null),
    }))
}

fn post_memory_dismiss_dream(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let scope = match req_nonblank(payload, "scope") {
        Ok(s) => s,
        Err(reply) => return reply,
    };
    let bot = match opt_nonblank(payload, "bot") {
        Ok(b) => b,
        Err(reply) => return reply,
    };
    if !matches!(scope, "private" | "shared") {
        return Response::error(400, "scope 仅支持 private 或 shared");
    }
    ctx.runtime.clear_dream_job(scope, bot);
    Response::json(&json!({ "ok": true }))
}

fn post_memory_dismiss_import(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let scope = match req_nonblank(payload, "scope") {
        Ok(s) => s,
        Err(reply) => return reply,
    };
    let bot = match opt_nonblank(payload, "bot") {
        Ok(b) => b,
        Err(reply) => return reply,
    };
    if !matches!(scope, "private" | "shared") {
        return Response::error(400, "scope 仅支持 private 或 shared");
    }
    ctx.runtime.clear_import_job(scope, bot);
    Response::json(&json!({ "ok": true }))
}
