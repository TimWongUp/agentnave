use super::client::BotRuntime;
use super::skills::{self, BotSkillRef};
use super::store::{self, DEFAULT_RECALL_LIMIT, StoreError};
use super::trim;
use crate::response::{self, Response};
use crate::tool_dirs::ToolDirs;
use serde_json::{Map, Value, json};
use sha2::Digest;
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
    request_with(&ctx, method, path, action, body)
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
        (_, "/app/bots") => Response::error(405, "此路由只接受 GET"),
        ("GET", "/app/bots/memory") => get_memory(ctx, query),
        ("GET", "/app/bots/library") => match crate::library::snapshot(ctx.root) {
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
        ("GET", "/app/bots/library/scan-mcps") => get_library_scan_mcps(ctx),
        ("POST", "/app/bots/library/mcps/test") => {
            response::post(method, action, body, |payload| {
                post_library_mcp_test(ctx, &payload)
            })
        }
        ("POST", "/app/bots/library/mcps/import") => {
            response::post(method, action, body, |payload| {
                post_library_mcp_import(ctx, &payload)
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
                post_library_proposal_confirm(ctx, &payload)
            })
        }
        ("POST", "/app/bots/library/proposals/reject") => {
            response::post(method, action, body, |payload| {
                post_library_proposal_reject(ctx, &payload)
            })
        }
        (_, "/app/bots/memory") => Response::error(405, "此路由只接受 GET"),
        ("GET", "/app/bots/memory/recall") => get_recall(ctx, query),
        (_, "/app/bots/memory/recall") => Response::error(405, "此路由只接受 GET"),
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
        ) => Response::error(410, super::RETIRED),
        _ => Response::not_found(),
    }
}

fn post_library_skill_scan(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let root = match payload.get("root").and_then(Value::as_str) {
        Some(value) => PathBuf::from(value),
        None => match ctx
            .picker
            .and_then(|picker| picker.pick_root().ok())
            .flatten()
        {
            Some(value) => value,
            None => return Response::json(&json!({"cancelled": true, "skills": []})),
        },
    };
    if !root.is_absolute() || !root.is_dir() {
        return Response::error(400, "技能目录必须是绝对路径且为目录");
    }
    let library = crate::library::read_library(ctx.root).unwrap_or(crate::library::LibraryFile {
        version: 1,
        skills: Vec::new(),
        mcps: Vec::new(),
        bot_mcps: Default::default(),
    });
    let mut found = Vec::new();
    scan_skill_dir(&root, 0, &mut found, &library);
    Response::json(&json!({"cancelled": false, "root": root, "skills": found}))
}

fn scan_skill_dir(
    root: &Path,
    depth: usize,
    found: &mut Vec<Value>,
    library: &crate::library::LibraryFile,
) {
    if depth > 4 || found.len() >= 256 {
        return;
    }
    let Ok(entries) = std::fs::read_dir(root) else {
        return;
    };
    for entry in entries.flatten() {
        if found.len() >= 256 {
            break;
        }
        let path = entry.path();
        let name = entry.file_name().to_string_lossy().to_string();
        if name == ".git" || name == "node_modules" || name.starts_with('.') {
            continue;
        }
        let Ok(meta) = std::fs::symlink_metadata(&path) else {
            continue;
        };
        if meta.file_type().is_symlink() {
            continue;
        }
        if meta.is_dir() {
            scan_skill_dir(&path, depth + 1, found, library);
            continue;
        }
        if name != "SKILL.md" || !meta.is_file() {
            continue;
        }
        let Ok(text) = std::fs::read_to_string(&path) else {
            continue;
        };
        let text = text.chars().take(8193).collect::<String>();
        let (skill_name, description) = parse_skill_frontmatter(&text);
        let skill_name = skill_name.unwrap_or_else(|| {
            path.parent()
                .and_then(Path::file_name)
                .map(|v| v.to_string_lossy().to_string())
                .unwrap_or_default()
        });
        let root_text = root.display().to_string();
        let path_text = path.display().to_string();
        let suggested_id = skill_name
            .chars()
            .map(|ch| {
                if ch.is_ascii_alphanumeric() {
                    ch.to_ascii_lowercase()
                } else {
                    '-'
                }
            })
            .collect::<String>()
            .trim_matches('-')
            .chars()
            .take(64)
            .collect::<String>();
        let already = library
            .skills
            .iter()
            .any(|skill| skill.root == root_text && skill.path == path_text);
        found.push(json!({"suggested_id": suggested_id, "name": skill_name, "description": description.unwrap_or_default(), "root": root_text, "path": path_text, "already_in_library": already}));
    }
}

fn parse_skill_frontmatter(text: &str) -> (Option<String>, Option<String>) {
    let Some(rest) = text.strip_prefix("---") else {
        return (None, None);
    };
    let Some(end) = rest.find("\n---") else {
        return (None, None);
    };
    let mut name = None;
    let mut description = None;
    for line in rest[..end].lines().skip(1) {
        let Some((key, value)) = line.split_once(':') else {
            continue;
        };
        let value = value.trim().trim_matches(['\'', '"']);
        match key.trim() {
            "name" => name = Some(value.to_string()),
            "description" => description = Some(value.to_string()),
            _ => {}
        }
    }
    (name, description)
}

fn post_library_skill_delete(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let Some(id) = payload.get("id").and_then(Value::as_str) else {
        return Response::error(400, "缺少技能 ID");
    };
    let mut library = match crate::library::read_library(ctx.root) {
        Ok(value) => value,
        Err(error) => return Response::error(409, &error),
    };
    let old = library.skills.len();
    library.skills.retain(|skill| skill.id != id);
    if old == library.skills.len() {
        return Response::error(404, "找不到技能");
    }
    match crate::library::save_library(ctx.root, &library) {
        Ok(()) => Response::json(&json!({"ok": true, "library": library})),
        Err(error) => Response::error(409, &error),
    }
}

fn post_library_mcp_delete(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let Some(id) = payload.get("id").and_then(Value::as_str) else {
        return Response::error(400, "缺少 MCP ID");
    };
    let mut library = match crate::library::read_library(ctx.root) {
        Ok(value) => value,
        Err(error) => return Response::error(409, &error),
    };
    let old = library.mcps.len();
    library.mcps.retain(|mcp| mcp.id != id);
    if old == library.mcps.len() {
        return Response::error(404, "找不到 MCP");
    }
    for ids in library.bot_mcps.values_mut() {
        ids.retain(|value| value != id);
    }
    if let Err(error) = crate::library::save_library(ctx.root, &library) {
        return Response::error(409, &error);
    }
    if !crate::PREVIEW
        && let Ok(mut keys) = crate::library::read_keys(ctx.root)
    {
        keys.mcps.remove(id);
        let _ = crate::library::save_keys(ctx.root, &keys);
    }
    Response::json(&json!({"ok": true, "library": library}))
}

fn post_library_bot_mcps(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let Some(bot_id) = payload.get("bot_id").and_then(Value::as_str) else {
        return Response::error(400, "缺少 Bot ID");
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
        return Response::error(400, "Bot MCP 绑定无效");
    }
    if store::find_bot(ctx.root, bot_id).is_err() {
        return Response::error(404, "找不到 Bot");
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
        return Response::error(400, "Bot MCP 绑定包含未知或重复 ID");
    }
    library.bot_mcps.insert(bot_id.to_owned(), values);
    match crate::library::save_library(ctx.root, &library) {
        Ok(()) => Response::json(&json!({"ok": true, "library": library})),
        Err(error) => Response::error(409, &error),
    }
}

fn get_library_scan_mcps(_ctx: &RequestContext<'_>) -> Response {
    Response::json(&json!({"hosts": []}))
}
fn post_library_mcp_import(_ctx: &RequestContext<'_>, _payload: &Value) -> Response {
    Response::error(501, "MCP 配置导入尚未实现")
}
fn post_library_mcp_test(_ctx: &RequestContext<'_>, _payload: &Value) -> Response {
    Response::error(501, "MCP 测试尚未实现")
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
            Err(_) => return Response::error(400, "技能库条目格式错误"),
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
    let mcp: crate::library::LibraryMcp =
        match serde_json::from_value(payload.get("mcp").unwrap_or(payload).clone()) {
            Ok(value) => value,
            Err(_) => return Response::error(400, "MCP 库条目格式错误"),
        };
    let mut library = match crate::library::read_library(ctx.root) {
        Ok(value) => value,
        Err(error) => return Response::error(409, &error),
    };
    if let Some(existing) = library.mcps.iter_mut().find(|item| item.id == mcp.id) {
        *existing = mcp.clone();
    } else {
        library.mcps.push(mcp.clone());
    }
    if let Err(error) = crate::library::save_library(ctx.root, &library) {
        return Response::error(409, &error);
    }
    if !crate::PREVIEW {
        let mut keys = match crate::library::read_keys(ctx.root) {
            Ok(value) => value,
            Err(error) => return Response::error(409, &error),
        };
        let target = keys.mcps.entry(mcp.id.clone()).or_default();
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
        if let Err(error) = crate::library::save_keys(ctx.root, &keys) {
            return Response::error(409, &error);
        }
    }
    let masked = crate::library::read_keys(ctx.root)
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
    let Some(id) = payload
        .get("id")
        .and_then(Value::as_str)
        .filter(|value| crate::data_files::valid_id(value))
    else {
        return Response::error(400, "缺少有效提议 ID");
    };
    let path = ctx
        .root
        .join("library-proposals")
        .join(format!("{id}.json"));
    let proposal: crate::library::LibraryProposal =
        match serde_json::from_slice(&std::fs::read(&path).unwrap_or_default()) {
            Ok(value) => value,
            Err(_) => return Response::error(404, "提议不存在或格式错误"),
        };
    if let Err(error) = crate::library::validate_proposal(&proposal) {
        return Response::error(400, &error);
    }
    let current_sha = std::fs::read(ctx.root.join("library.json"))
        .map(|bytes| format!("{:x}", sha2::Sha256::digest(bytes)))
        .unwrap_or_default();
    if current_sha != proposal.base_sha256 {
        return Response::error(409, "库配置已变化，请拒绝此提议并让主助手重新生成");
    }
    let mut library = match crate::library::read_library(ctx.root) {
        Ok(value) => value,
        Err(error) => return Response::error(409, &error),
    };
    library.skills.extend(proposal.skills.clone());
    library.mcps.extend(proposal.mcps.clone());
    if let Err(error) = crate::library::save_library(ctx.root, &library) {
        return Response::error(409, &error);
    }
    if !proposal.bot_assignments.is_empty() {
        let mut bots_file = match store::read_bots(ctx.root) {
            Ok(value) => value,
            Err(error) => return store_error(error),
        };
        for assignment in &proposal.bot_assignments {
            let Some(bot) = bots_file
                .bots
                .iter_mut()
                .find(|bot| bot.id == assignment.bot)
            else {
                return Response::error(404, "提议包含不存在的 Bot");
            };
            for skill_id in &assignment.remove_skills {
                bot.skills.retain(|skill| skill.path != *skill_id);
            }
            for skill_id in &assignment.add_skills {
                let Some(skill) = library.skills.iter().find(|skill| skill.id == *skill_id) else {
                    return Response::error(400, "提议包含不存在的技能");
                };
                bot.skills.push(crate::bots::BotSkillRef {
                    root: skill.root.clone(),
                    path: skill.path.clone(),
                });
            }
            bot.skills
                .sort_by(|a, b| a.path.cmp(&b.path).then(a.root.cmp(&b.root)));
            bot.skills
                .dedup_by(|a, b| a.root == b.root && a.path == b.path);
            if let Err(error) = crate::bots::skills::validate_skills(&bot.id, &bot.skills) {
                return Response::error(400, &error);
            }
            let current = library.bot_mcps.entry(bot.id.clone()).or_default();
            for id in &assignment.remove_mcps {
                current.retain(|value| value != id);
            }
            for id in &assignment.add_mcps {
                if !library.mcps.iter().any(|mcp| mcp.id == *id) {
                    return Response::error(400, "提议包含不存在的 MCP");
                }
                if !current.contains(id) {
                    current.push(id.clone());
                }
            }
        }
        if let Err(error) = store::save_bots_doc(ctx.root, &bots_file) {
            return store_error(error);
        }
        if let Err(error) = crate::library::save_library(ctx.root, &library) {
            return Response::error(409, &error);
        }
    }
    if let Some(secret_values) = payload.get("secret_values") {
        let mut keys = match crate::library::read_keys(ctx.root) {
            Ok(value) => value,
            Err(error) => return Response::error(409, &error),
        };
        if let Some(values) = secret_values.as_object() {
            for (mcp_id, entries) in values {
                let Some(mcp) = library.mcps.iter().find(|mcp| mcp.id == *mcp_id) else {
                    return Response::error(400, "提议包含未知 MCP 密钥");
                };
                let target = keys.mcps.entry(mcp.id.clone()).or_default();
                if let Some(entries) = entries.as_object() {
                    for (key, value) in entries {
                        if !mcp.secret_env_keys.contains(key) {
                            return Response::error(400, "提议包含未声明的密钥");
                        }
                        if let Some(value) = value.as_str().filter(|value| !value.is_empty()) {
                            target.insert(key.clone(), value.to_owned());
                        }
                    }
                }
            }
        }
        if let Err(error) = crate::library::save_keys(ctx.root, &keys) {
            return Response::error(409, &error);
        }
    }
    if std::fs::remove_file(&path).is_err() {
        return Response::error(409, "无法删除已应用的提议");
    }
    Response::json(&json!({"ok": true, "library": library}))
}

fn post_library_proposal_reject(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let Some(id) = payload
        .get("id")
        .and_then(Value::as_str)
        .filter(|value| crate::data_files::valid_id(value))
    else {
        return Response::error(400, "缺少有效提议 ID");
    };
    let path = ctx
        .root
        .join("library-proposals")
        .join(format!("{id}.json"));
    match std::fs::remove_file(path) {
        Ok(()) => Response::json(&json!({"ok": true})),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            Response::error(404, "提议不存在")
        }
        Err(_) => Response::error(409, "无法拒绝提议"),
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

fn post_switch_root(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let target = match req_nonblank(payload, "target") {
        Ok(target) => target,
        Err(reply) => return reply,
    };
    let quiescence = store::UpgradeQuiescence {
        runtime: ctx.runtime,
        app_data: ctx.app_data.as_deref(),
        tool_dirs: ctx.tool_dirs.as_ref(),
        wait_budget: crate::update::guard::PREFLIGHT_WAIT,
    };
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
    if bot_cfg.seat().is_none() {
        return Response::error(400, "该员工还没有固定工位，请先编辑员工并选好 CLI 和模型");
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
        return Response::error(500, "无法打开技能库文件夹选择器");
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
        return Response::error(500, "无法打开技能文件选择器");
    };
    let root = match req_nonblank(payload, "root") {
        Ok(root) => root,
        Err(reply) => return reply,
    };
    let multiple = match payload.get("multiple") {
        None | Some(Value::Null) => true,
        Some(Value::Bool(v)) => *v,
        Some(_) => return Response::error(400, "multiple 必须为布尔值"),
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
        return Response::error(400, &rejected.join("；"));
    }
    Response::json(&json!({
        "skills": accepted,
        "rejected": rejected,
    }))
}

fn post_skill_relink(ctx: &RequestContext<'_>, payload: &Value) -> Response {
    let Some(picker) = ctx.picker else {
        return Response::error(500, "无法打开文件选择器");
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
        _ => Response::error(400, "mode 仅支持 root 或 file"),
    }
}
