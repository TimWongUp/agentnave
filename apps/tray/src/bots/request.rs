use super::client::BotRuntime;
use super::skills::{self, BotSkillRef};
use super::store::{self, DEFAULT_RECALL_LIMIT, StoreError};
use super::trim;
use crate::preferences::general::text;
use crate::response::{self, Response};
use crate::tool_dirs::ToolDirs;
use serde_json::{Map, Value, json};
use std::collections::HashSet;
use std::path::{Path, PathBuf};
use tauri::{AppHandle, Manager};

pub(crate) trait SkillPicker {
    fn pick_root(&self) -> Result<Option<PathBuf>, String>;
    fn pick_files(
        &self,
        initial_dir: Option<&Path>,
        multiple: bool,
    ) -> Result<Vec<PathBuf>, String>;
}

struct AppSkillPicker<'a> {
    app: &'a AppHandle,
}

impl SkillPicker for AppSkillPicker<'_> {
    fn pick_root(&self) -> Result<Option<PathBuf>, String> {
        super::picker::choose_skill_root(self.app)
    }

    fn pick_files(
        &self,
        initial_dir: Option<&Path>,
        multiple: bool,
    ) -> Result<Vec<PathBuf>, String> {
        super::picker::choose_skill_files(self.app, initial_dir, multiple)
    }
}

pub(crate) struct RequestContext<'a> {
    pub root: &'a Path,
    pub home: PathBuf,
    pub app_data: Option<PathBuf>,
    pub tool_dirs: Option<ToolDirs>,
    pub runtime: &'a BotRuntime,
    pub models_override: Option<Value>,
    pub picker: Option<&'a dyn SkillPicker>,
    pub sync_rules: &'a dyn Fn() -> Vec<Value>,
}

pub(crate) fn request(
    app: &AppHandle,
    reader: &crate::data::Reader,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    if let Some(refused) = extension_refusal(reader.root(), method) {
        return refused;
    }
    let runtime = app.state::<BotRuntime>();
    let home = store::default_bots_root()
        .parent()
        .map(Path::to_path_buf)
        .unwrap_or_default();
    let picker = AppSkillPicker { app };
    let ctx = RequestContext {
        root: reader.root(),
        home,
        app_data: app.path().app_data_dir().ok(),
        tool_dirs: reader.tool_dirs(),
        runtime: &runtime,
        models_override: None,
        picker: Some(&picker),
        sync_rules: &|| reader.sync_specialist_rules(),
    };
    let response = request_with(&ctx, method, path, action, body);
    // The specialists and library pages: the agents' list of what the CLIs have follows them,
    // asked for after a save has landed.
    crate::library::inventory::nudge();
    response
}

/// With the extension off everything specialists have stays as it is (ADR-0181).
pub(crate) fn extension_refusal(root: &Path, method: &str) -> Option<Response> {
    (method != "GET" && !crate::settings::extension_on(root, "specialists")).then(|| {
        Response::error(
            409,
            text(
                "专业员工扩展未开启，请先在「设置 → 扩展」开启",
                "Enable Specialists in Settings > Extensions first",
            ),
        )
    })
}

fn update_roster(ctx: &RequestContext<'_>, change: impl FnOnce() -> Response) -> Response {
    if crate::PREVIEW {
        return change();
    }
    let before = store::has_specialists(ctx.root);
    let mut response = change();
    // Always re-sync rules whenever the saved roster transitioned 0 <-> >=1, even if a later
    // post-save step (such as removing the local folder) returned an error.
    if before != store::has_specialists(ctx.root) {
        let failures = (ctx.sync_rules)();
        if !failures.is_empty()
            && response.status == 200
            && let Ok(mut body) = serde_json::from_slice::<Value>(&response.body)
            && let Some(obj) = body.as_object_mut()
        {
            obj.insert("failures".into(), Value::Array(failures));
            response = Response::json(&body);
        }
    }
    response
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
        (_, "/app/bots") => Response::error(405, "This route only accepts GET"),
        ("GET", "/app/bots/memory") => get_memory(ctx, query),
        ("GET", "/app/bots/library") => match crate::library::snapshot(ctx.root, &ctx.home) {
            Ok(value) => Response::json(&value),
            Err(error) => Response::error(409, &error),
        },
        ("POST", "/app/bots/library/skills/scan-folder") => {
            response::post(method, action, body, |payload| {
                post_library_skill_scan(ctx, &payload)
            })
        }
        ("POST", "/app/bots/library/skills/delete") => {
            response::post(method, action, body, |payload| {
                post_library_skill_delete(ctx, &payload)
            })
        }
        ("POST", "/app/bots/library/mcps/delete") => {
            response::post(method, action, body, |payload| {
                post_library_mcp_delete(ctx, &payload)
            })
        }
        ("POST", "/app/bots/library/bot-mcps") => response::post(method, action, body, |payload| {
            post_library_bot_mcps(ctx, &payload)
        }),
        ("POST", "/app/bots/library/mcps/test") => {
            response::post(method, action, body, |payload| {
                post_library_mcp_test(ctx, &payload)
            })
        }
        ("POST", "/app/bots/library/skills/save") => {
            response::post(method, action, body, |payload| {
                post_library_skill_save(ctx, &payload)
            })
        }
        ("POST", "/app/bots/library/mcps/save") => {
            response::post(method, action, body, |payload| {
                post_library_mcp_save(ctx, &payload)
            })
        }
        ("POST", "/app/bots/library/proposals/confirm") => {
            response::post(method, action, body, |payload| {
                update_roster(ctx, || post_library_proposal_confirm(ctx, &payload))
            })
        }
        ("POST", "/app/bots/library/proposals/reject") => {
            response::post(method, action, body, |payload| {
                post_library_proposal_reject(ctx, &payload)
            })
        }
        (_, "/app/bots/memory") => Response::error(405, "This route only accepts GET"),
        ("GET", "/app/bots/memory/recall") => get_recall(ctx, query),
        (_, "/app/bots/memory/recall") => Response::error(405, "This route only accepts GET"),
        (_, "/app/bots/save") => response::post(method, action, body, |payload| {
            update_roster(ctx, || post_save_bot(ctx, &payload))
        }),
        (_, "/app/bots/root") => response::post(method, action, body, |payload| {
            post_switch_root(ctx, &payload)
        }),
        (_, "/app/bots/delete") => response::post(method, action, body, |payload| {
            update_roster(ctx, || post_delete_bot(ctx, &payload))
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
        (_, "/app/bots/skills/pick-root") => {
            response::action(method, action, || post_skill_pick_root(ctx))
        }
        (_, "/app/bots/skills/pick-file") => response::post(method, action, body, |payload| {
            post_skill_pick_file(ctx, &payload)
        }),
        (_, "/app/bots/skills/relink") => response::post(method, action, body, |payload| {
            post_skill_relink(ctx, &payload)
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
        ) => Response::error(410, super::retired_message()),
        _ => Response::not_found(),
    }
}

fn post_library_skill_scan(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let root = match payload.get("root").and_then(Value::as_str) {
        Some(value) => PathBuf::from(value),
        None => {
            let Some(picker) = ctx.picker else {
                return Response::error(
                    500,
                    text(
                        "无法打开技能库文件夹选择器",
                        "Cannot open the Skill library folder picker",
                    ),
                );
            };
            match picker.pick_root() {
                Ok(Some(value)) => value,
                Ok(None) => return Response::json(&json!({"cancelled": true, "skills": []})),
                Err(error) => return Response::error(500, &error),
            }
        }
    };
    let root_meta = match std::fs::symlink_metadata(&root) {
        Ok(meta) => meta,
        Err(_) => {
            return Response::error(
                400,
                text(
                    "技能目录必须是绝对路径且为目录",
                    "The Skill directory must be an absolute path to a directory",
                ),
            );
        }
    };
    if !root.is_absolute() || root_meta.file_type().is_symlink() || !root_meta.is_dir() {
        return Response::error(
            400,
            text(
                "技能目录必须是普通绝对路径目录（不支持符号链接）",
                "Choose an absolute path to a regular Skill directory without symlinks",
            ),
        );
    }
    let library = crate::library::read_library(ctx.root).unwrap_or(crate::library::LibraryFile {
        version: 1,
        skills: Vec::new(),
        mcps: Vec::new(),
        bot_mcps: Default::default(),
    });
    let found = crate::library::scan::scan_skill_folder(&root, &library);
    let clean_root = crate::bots::skills::clean_root_string(
        &crate::bots::picker::strip_verbatim_prefix(&root.display().to_string()),
    );
    Response::json(&json!({"cancelled": false, "root": clean_root, "skills": found}))
}

fn post_library_skill_delete(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let Some(id) = payload.get("id").and_then(Value::as_str) else {
        return Response::error(400, text("缺少技能 ID", "Missing Skill ID"));
    };
    let mut library = match crate::library::read_library(ctx.root) {
        Ok(value) => value,
        Err(error) => return Response::error(409, &error),
    };
    let old = library.skills.len();
    library.skills.retain(|skill| skill.id != id);
    if old == library.skills.len() {
        return Response::error(404, text("找不到技能", "Skill not found"));
    }
    match crate::library::save_library(ctx.root, &library) {
        Ok(()) => Response::json(&json!({"ok": true, "library": library})),
        Err(error) => Response::error(409, &error),
    }
}

fn post_library_mcp_delete(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let Some(id) = payload.get("id").and_then(Value::as_str) else {
        return Response::error(400, text("缺少 MCP ID", "Missing MCP server ID"));
    };
    delete_library_mcp_with(
        ctx.root,
        id,
        crate::library::save_keys,
        crate::library::save_library,
    )
}

pub(super) fn delete_library_mcp_with<FKeys, FLib>(
    root: &Path,
    id: &str,
    save_keys: FKeys,
    save_lib: FLib,
) -> Response
where
    FKeys: Fn(&Path, &crate::library::LibraryKeysFile) -> Result<(), String>,
    FLib: FnOnce(&Path, &crate::library::LibraryFile) -> Result<(), String>,
{
    let mut library = match crate::library::read_library(root) {
        Ok(value) => value,
        Err(error) => return Response::error(409, &error),
    };
    let old = library.mcps.len();
    library.mcps.retain(|mcp| mcp.id != id);
    if old == library.mcps.len() {
        return Response::error(404, text("找不到 MCP", "MCP server not found"));
    }
    for ids in library.bot_mcps.values_mut() {
        ids.retain(|value| value != id);
    }
    if let Err(error) = crate::library::validate_library(&library) {
        return Response::error(400, &error);
    }
    // Mirror `post_library_mcp_save`: read and update `library-keys.json` before committing
    // `library.json`, and roll back the keys file if saving the library fails.
    let keys_update = if !crate::PREVIEW {
        let mut keys = match crate::library::read_keys(root) {
            Ok(value) => value,
            Err(error) => {
                return Response::error(
                    409,
                    &format!(
                        "{}{error}",
                        text(
                            "无法读取密钥文件，MCP 密钥未清理：",
                            "Could not clear MCP secrets because the key file could not be read: "
                        )
                    ),
                );
            }
        };
        if keys.mcps.contains_key(id) {
            let prev = keys.clone();
            keys.mcps.remove(id);
            if let Err(error) = crate::library::validate_keys(&keys) {
                return Response::error(400, &error);
            }
            Some((prev, keys))
        } else {
            None
        }
    } else {
        None
    };
    if let Some((_, keys)) = keys_update.as_ref()
        && let Err(error) = save_keys(root, keys)
    {
        return Response::error(
            409,
            &format!(
                "{}{error}",
                text(
                    "无法写入密钥文件，MCP 密钥未清理：",
                    "Could not clear MCP secrets because the key file could not be written: "
                )
            ),
        );
    }
    if let Err(error) = save_lib(root, &library) {
        if let Some((prev, _)) = keys_update.as_ref()
            && let Err(rollback_err) = save_keys(root, prev)
        {
            return Response::error(
                409,
                text(
                    &format!("{error}（且回滚密钥文件失败：{rollback_err}）"),
                    &format!("{error} (key file rollback also failed: {rollback_err})"),
                ),
            );
        }
        return Response::error(409, &error);
    }
    Response::json(&json!({"ok": true, "library": library}))
}

fn post_library_bot_mcps(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let Some(bot_id) = payload.get("bot_id").and_then(Value::as_str) else {
        return Response::error(400, text("缺少 Bot ID", "Missing Specialist ID"));
    };
    let ids = payload
        .get("mcp_ids")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    if bot_id == crate::bots::STEWARD_BOT_ID
        || ids.len() > 32
        || ids.iter().any(|id| !id.is_string())
    {
        return Response::error(
            400,
            text(
                "Bot MCP 绑定无效",
                "Invalid MCP assignment for this Specialist",
            ),
        );
    }
    if store::find_bot(ctx.root, bot_id).is_err() {
        return Response::error(404, text("找不到 Bot", "Specialist not found"));
    }
    let mut library = match crate::library::read_library(ctx.root) {
        Ok(value) => value,
        Err(error) => return Response::error(409, &error),
    };
    let valid: HashSet<String> = library.mcps.iter().map(|mcp| mcp.id.clone()).collect();
    let values: Vec<String> = ids
        .into_iter()
        .filter_map(|id| id.as_str().map(str::to_owned))
        .collect();
    if values.iter().any(|id| !valid.contains(id))
        || values.iter().collect::<HashSet<_>>().len() != values.len()
    {
        return Response::error(
            400,
            text(
                "Bot MCP 绑定包含未知或重复 ID",
                "The Specialist's MCP assignment contains unknown or duplicate IDs",
            ),
        );
    }
    if values.is_empty() {
        library.bot_mcps.remove(bot_id);
    } else {
        library.bot_mcps.insert(bot_id.to_owned(), values);
    }
    match crate::library::save_library(ctx.root, &library) {
        Ok(()) => Response::json(&json!({"ok": true, "library": library})),
        Err(error) => Response::error(409, &error),
    }
}

fn post_library_mcp_test(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    match crate::library::test_mcp::test_stdio_mcp(ctx.root, payload) {
        Ok(value) => Response::json(&value),
        Err((status, msg)) => Response::error(status, &msg),
    }
}
fn post_library_skill_save(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let values = payload
        .get("skills")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_else(|| {
            vec![
                payload
                    .get("skill")
                    .cloned()
                    .unwrap_or_else(|| payload.clone()),
            ]
        });
    let mut incoming: Vec<crate::library::LibrarySkill> = Vec::new();
    for value in values {
        match serde_json::from_value(value) {
            Ok(skill) => incoming.push(skill),
            Err(_) => {
                return Response::error(
                    400,
                    text("技能库条目格式错误", "Invalid Skill library entry"),
                );
            }
        }
    }
    let mut library = match crate::library::read_library(ctx.root) {
        Ok(value) => value,
        Err(error) => return Response::error(409, &error),
    };
    for skill in incoming {
        if let Some(existing) = library.skills.iter_mut().find(|item| item.id == skill.id) {
            *existing = skill;
        } else {
            library.skills.push(skill);
        }
    }
    match crate::library::save_library(ctx.root, &library) {
        Ok(()) => Response::json(&json!({"ok": true, "library": library})),
        Err(error) => Response::error(409, &error),
    }
}

fn post_library_mcp_save(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    save_library_mcp_with(
        ctx.root,
        payload,
        crate::library::save_keys,
        crate::library::save_library,
    )
}

pub(super) fn save_library_mcp_with<FKeys, FLib>(
    root: &Path,
    payload: &Value,
    save_keys: FKeys,
    save_lib: FLib,
) -> Response
where
    FKeys: FnOnce(&Path, &crate::library::LibraryKeysFile) -> Result<(), String>,
    FLib: FnOnce(&Path, &crate::library::LibraryFile) -> Result<(), String>,
{
    let mcp: crate::library::LibraryMcp =
        match serde_json::from_value(payload.get("mcp").unwrap_or(payload).clone()) {
            Ok(value) => value,
            Err(_) => {
                return Response::error(
                    400,
                    text("MCP 库条目格式错误", "Invalid MCP library entry"),
                );
            }
        };
    let mut library = match crate::library::read_library(root) {
        Ok(value) => value,
        Err(error) => return Response::error(409, &error),
    };
    let is_new = if let Some(existing) = library.mcps.iter_mut().find(|item| item.id == mcp.id) {
        *existing = mcp.clone();
        false
    } else {
        library.mcps.push(mcp.clone());
        true
    };
    if let Err(error) = crate::library::validate_library(&library) {
        return Response::error(400, &error);
    }

    let keys_to_save = if !crate::PREVIEW {
        let mut keys = match crate::library::read_keys(root) {
            Ok(value) => value,
            Err(error) => return Response::error(409, &error),
        };
        let target = keys.mcps.entry(mcp.id.clone()).or_default();
        if is_new {
            target.clear();
        }
        if let Some(values) = payload.get("secret_values").and_then(Value::as_object) {
            for key in &mcp.secret_env_keys {
                match values.get(key).and_then(Value::as_str) {
                    Some(value) if !value.is_empty() => {
                        target.insert(key.clone(), value.to_owned());
                    }
                    Some(_) | None => {
                        if values.contains_key(key) {
                            target.remove(key);
                        }
                    }
                }
            }
        }
        target.retain(|key, _| mcp.secret_env_keys.contains(key));
        if target.is_empty() {
            keys.mcps.remove(&mcp.id);
        }
        if let Err(error) = crate::library::validate_keys(&keys) {
            return Response::error(400, &error);
        }
        Some(keys)
    } else {
        None
    };

    let keys_path = root.join("library-keys.json");
    let prev_keys = std::fs::symlink_metadata(&keys_path)
        .ok()
        .filter(|m| m.is_file() && !m.file_type().is_symlink())
        .and_then(|_| std::fs::read(&keys_path).ok());
    if let Some(keys) = keys_to_save.as_ref()
        && let Err(error) = save_keys(root, keys)
    {
        return Response::error(409, &error);
    }
    if let Err(error) = save_lib(root, &library) {
        if keys_to_save.is_some() {
            match prev_keys {
                Some(bytes) => {
                    let _ = std::fs::write(&keys_path, bytes);
                }
                None => {
                    let _ = std::fs::remove_file(&keys_path);
                }
            }
        }
        return Response::error(409, &error);
    }
    let masked = crate::library::read_keys(root)
        .ok()
        .and_then(|keys| {
            keys.mcps.get(&mcp.id).map(|values| {
                values
                    .keys()
                    .map(|key| {
                        (
                            key.clone(),
                            crate::private_keys::mask_key(values[key].as_str()),
                        )
                    })
                    .collect::<std::collections::BTreeMap<_, _>>()
            })
        })
        .unwrap_or_default();
    Response::json(&json!({"ok": true, "library": library, "masked_secrets": masked}))
}

fn post_library_proposal_confirm(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let quiescence = upgrade_quiescence(ctx);
    match crate::library::proposals::confirm_proposal(
        ctx.root,
        &ctx.home,
        payload,
        Some(&quiescence),
    ) {
        Ok(value) => Response::json(&value),
        Err((status, msg)) => Response::error(status, &msg),
    }
}

fn post_library_proposal_reject(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    match crate::library::proposals::reject_proposal(ctx.root, payload) {
        Ok(value) => Response::json(&value),
        Err((status, msg)) => Response::error(status, &msg),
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
        .ok_or_else(|| {
            Response::error(
                400,
                text(
                    &format!("缺少有效参数 `{key}`"),
                    &format!("Missing or invalid parameter `{key}`"),
                ),
            )
        })
}

fn get_memory(ctx: &RequestContext<'_>, query: &str) -> Response {
    let Some(bot) = query_param(query, "bot") else {
        return Response::error(400, "Missing bot parameter");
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
        return Response::error(400, "Missing bot parameter");
    };
    let q = query_param(query, "query").unwrap_or_default();
    let limit = match query_param(query, "limit") {
        Some(raw) if !raw.trim().is_empty() => match raw.trim().parse::<usize>() {
            Ok(n) => n,
            Err(_) => {
                return Response::error(
                    400,
                    text("limit 必须为正整数", "limit must be a positive integer"),
                );
            }
        },
        _ => DEFAULT_RECALL_LIMIT,
    };
    match store::recall_local(ctx.root, &ctx.home, &bot, &q, limit) {
        Ok(matches) => Response::json(&json!({ "matches": matches })),
        Err(err) => store_error(err),
    }
}

fn upgrade_quiescence<'a>(ctx: &'a RequestContext<'_>) -> store::UpgradeQuiescence<'a> {
    store::UpgradeQuiescence {
        runtime: ctx.runtime,
        app_data: ctx.app_data.as_deref(),
        tool_dirs: ctx.tool_dirs.as_ref(),
        wait_budget: crate::update::guard::PREFLIGHT_WAIT,
    }
}

fn post_save_bot(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let quiescence = upgrade_quiescence(ctx);
    match store::save_bot_with(ctx.root, &ctx.home, payload, Some(&quiescence)) {
        Ok(bot) => Response::json(&json!({ "ok": true, "bot": bot })),
        Err(err) => store_error(err),
    }
}

fn post_switch_root(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let target = match req_nonblank(payload, "target") {
        Ok(target) => target,
        Err(reply) => return reply,
    };
    let quiescence = upgrade_quiescence(ctx);
    match store::switch_root(ctx.root, &ctx.home, target, Some(&quiescence)) {
        Ok(done) => Response::json(&done),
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
        Some(_) => return Response::error(400, "remove_dir must be a boolean"),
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
    if let Some(msg) = crate::update::guard::blocking_message(ctx.root)
        .or_else(|| super::roots::blocking_message(ctx.root))
    {
        return Response::error(409, &msg);
    }
    let bot = match req_nonblank(payload, "bot") {
        Ok(b) => b,
        Err(reply) => return reply,
    };
    if bot == super::STEWARD_BOT_ID {
        return Response::error(
            400,
            text(
                "总管已停用，只保留历史与资产，不能修改长期档案",
                "The steward has been retired. History and assets are preserved, but the long-term profile is read-only",
            ),
        );
    }
    if let Err(err) = store::find_bot(ctx.root, bot) {
        return store_error(err);
    }
    let Some(profile) = payload["profile"].as_str() else {
        return Response::error(400, "Parameter `profile` must be a string");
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
    if let Some(msg) = crate::update::guard::blocking_message(ctx.root)
        .or_else(|| super::roots::blocking_message(ctx.root))
    {
        return Response::error(409, &msg);
    }
    let bot = match req_nonblank(payload, "bot") {
        Ok(b) => b,
        Err(reply) => return reply,
    };
    if bot == super::STEWARD_BOT_ID {
        return Response::error(
            400,
            text(
                "总管已停用，只保留历史与资产，不能导入记忆",
                "The steward has been retired. History and assets are preserved, but memory imports are disabled",
            ),
        );
    }
    let bot_cfg = match store::find_bot(ctx.root, bot) {
        Ok(cfg) => cfg,
        Err(err) => return store_error(err),
    };
    let raw_text = match req_nonblank(payload, "raw_text") {
        Ok(text) => text,
        Err(reply) => return reply,
    };
    if bot_cfg.seat().is_none() {
        return Response::error(
            400,
            text(
                "该员工还没有固定工位，请先编辑员工并选好 CLI 和模型",
                "This Specialist has no dedicated Seat. Edit the Specialist and choose a CLI and model first",
            ),
        );
    }
    let mut args = Map::new();
    args.insert("action".into(), json!("start_import"));
    args.insert("bot".into(), json!(bot));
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

fn post_skill_pick_root(ctx: &RequestContext<'_>) -> Response {
    let Some(picker) = ctx.picker else {
        return Response::error(
            500,
            text(
                "无法打开技能库文件夹选择器",
                "Cannot open the Skill library folder picker",
            ),
        );
    };
    match picker.pick_root() {
        Ok(None) => Response::json(&json!({ "root": Value::Null })),
        Ok(Some(dir)) => match skills::validate_picked_root(&dir) {
            Ok(cleaned) => Response::json(&json!({ "root": cleaned })),
            Err(err) => Response::error(400, &err),
        },
        Err(err) => Response::error(500, &err),
    }
}

fn post_skill_pick_file(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let Some(picker) = ctx.picker else {
        return Response::error(
            500,
            text(
                "无法打开技能文件选择器",
                "Cannot open the Skill file picker",
            ),
        );
    };
    let root = match req_nonblank(payload, "root") {
        Ok(root) => root,
        Err(reply) => return reply,
    };
    let multiple = match payload.get("multiple") {
        None | Some(Value::Null) => true,
        Some(Value::Bool(v)) => *v,
        Some(_) => return Response::error(400, "multiple must be a boolean"),
    };
    let initial_dir = match skills::canonical_root_dir(root) {
        Ok(dir) => dir,
        Err(err) => return Response::error(400, &err),
    };
    let picked = match picker.pick_files(Some(&initial_dir), multiple) {
        Ok(files) => files,
        Err(err) => return Response::error(500, &err),
    };
    if picked.is_empty() {
        return Response::json(&json!({ "skills": [], "rejected": [] }));
    }
    let mut accepted = Vec::new();
    let mut rejected = Vec::new();
    for file in picked {
        match skills::skill_from_picked_file(root, &file) {
            Ok(status) => accepted.push(status),
            Err(reason) => rejected.push(reason),
        }
    }
    if accepted.is_empty() && !rejected.is_empty() {
        return Response::error(400, &rejected.join(text("；", "; ")));
    }
    Response::json(&json!({
        "skills": accepted,
        "rejected": rejected,
    }))
}

fn post_skill_relink(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let Some(picker) = ctx.picker else {
        return Response::error(
            500,
            text("无法打开文件选择器", "Cannot open the file picker"),
        );
    };
    let mode = match req_nonblank(payload, "mode") {
        Ok(mode) => mode,
        Err(reply) => return reply,
    };
    match mode {
        "root" => {
            let path = match req_nonblank(payload, "path") {
                Ok(path) => path,
                Err(reply) => return reply,
            };
            if let Err(err) = skills::validate_skill_path(path) {
                return Response::error(400, &err);
            }
            let picked = match picker.pick_root() {
                Ok(dir) => dir,
                Err(err) => return Response::error(500, &err),
            };
            let Some(dir) = picked else {
                return Response::json(&json!({ "cancelled": true, "skill": Value::Null }));
            };
            let new_root = match skills::validate_picked_root(&dir) {
                Ok(root) => root,
                Err(err) => return Response::error(400, &err),
            };
            let status = skills::inspect_skill(&BotSkillRef {
                root: new_root,
                path: path.to_owned(),
            });
            Response::json(&json!({
                "cancelled": false,
                "skill": status,
            }))
        }
        "file" => {
            let root = match req_nonblank(payload, "root") {
                Ok(root) => root,
                Err(reply) => return reply,
            };
            let initial_dir = match skills::canonical_root_dir(root) {
                Ok(dir) => dir,
                Err(err) => return Response::error(400, &err),
            };
            let picked = match picker.pick_files(Some(&initial_dir), false) {
                Ok(files) => files,
                Err(err) => return Response::error(500, &err),
            };
            let Some(file) = picked.into_iter().next() else {
                return Response::json(&json!({ "cancelled": true, "skill": Value::Null }));
            };
            match skills::skill_from_picked_file(root, &file) {
                Ok(status) => Response::json(&json!({
                    "cancelled": false,
                    "skill": status,
                })),
                Err(err) => Response::error(400, &err),
            }
        }
        _ => Response::error(400, "mode must be root or file"),
    }
}
