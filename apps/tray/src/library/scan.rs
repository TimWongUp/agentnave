//! Skill folder scanning and default-CLI MCP scanning/importing (ADR-0162).

use super::{
    LibraryFile, LibraryMcp, command_self_invokes, is_secret_env_key, read_keys, read_library,
    root_key, save_keys, save_library, slug_id, valid_env_key, valid_id,
};
use crate::bots::{self, BotSkillRef};
use crate::private_keys::mask_key;
use serde_json::{Map, Value, json};
use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::fs;
use std::io::Read;
use std::path::Path;

const MAX_SCAN_DEPTH: usize = 4;
const MAX_SCAN_SKILLS: usize = 256;
const MAX_FRONTMATTER_BYTES: u64 = 8192;

pub(crate) fn parse_skill_frontmatter(text: &str) -> (Option<String>, Option<String>) {
    let trimmed = text.trim_start_matches('\u{feff}');
    let Some(rest) = trimmed
        .strip_prefix("---\r\n")
        .or_else(|| trimmed.strip_prefix("---\n"))
    else {
        return (None, None);
    };
    let mut name = None;
    let mut description = None;
    for line in rest.lines() {
        let bare = line.trim_end_matches('\r');
        if bare == "---" || bare == "..." {
            break;
        }
        if bare.starts_with([' ', '\t']) {
            continue;
        }
        let Some((key, raw_val)) = bare.split_once(':') else {
            continue;
        };
        let value = raw_val
            .trim()
            .trim_matches(['\'', '"'])
            .replace(['\r', '\n'], " ");
        if value.is_empty() {
            continue;
        }
        match key.trim() {
            "name" if name.is_none() => name = Some(value.chars().take(120).collect()),
            "description" if description.is_none() => {
                description = Some(value.chars().take(500).collect())
            }
            _ => {}
        }
    }
    (name, description)
}

fn read_bounded_utf8(path: &Path) -> Option<String> {
    let file = fs::File::open(path).ok()?;
    let mut buf = Vec::new();
    file.take(MAX_FRONTMATTER_BYTES)
        .read_to_end(&mut buf)
        .ok()?;
    Some(String::from_utf8_lossy(&buf).into_owned())
}

pub(crate) fn scan_skill_folder(base_root: &Path, library: &LibraryFile) -> Vec<Value> {
    let base_root_str = bots::skills::clean_root_string(&bots::picker::strip_verbatim_prefix(
        &base_root.display().to_string(),
    ));
    let base_key = root_key(&base_root_str);
    let existing_paths: HashSet<(String, String)> = library
        .skills
        .iter()
        .map(|skill| (root_key(&skill.root), skill.path.clone()))
        .collect();
    let mut used_ids: HashSet<String> = library.skills.iter().map(|s| s.id.clone()).collect();
    let mut found = Vec::new();
    walk_skill_dir(
        base_root,
        base_root,
        &base_root_str,
        &base_key,
        0,
        &existing_paths,
        &mut used_ids,
        &mut found,
    );
    found
}

#[allow(clippy::too_many_arguments)]
fn walk_skill_dir(
    base_root: &Path,
    dir: &Path,
    base_root_str: &str,
    base_key: &str,
    depth: usize,
    existing_paths: &HashSet<(String, String)>,
    used_ids: &mut HashSet<String>,
    found: &mut Vec<Value>,
) {
    if depth > MAX_SCAN_DEPTH || found.len() >= MAX_SCAN_SKILLS {
        return;
    }
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    let mut items: Vec<_> = entries.flatten().collect();
    items.sort_by_key(|e| e.file_name());
    for entry in items {
        if found.len() >= MAX_SCAN_SKILLS {
            break;
        }
        let path = entry.path();
        let file_name = entry.file_name().to_string_lossy().into_owned();
        if file_name == ".git" || file_name == "node_modules" || file_name.starts_with('.') {
            continue;
        }
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if meta.file_type().is_symlink() {
            continue;
        }
        if meta.is_dir() {
            walk_skill_dir(
                base_root,
                &path,
                base_root_str,
                base_key,
                depth + 1,
                existing_paths,
                used_ids,
                found,
            );
            continue;
        }
        if file_name != bots::skills::SKILL_FILENAME || !meta.is_file() {
            continue;
        }
        let Ok(rel) = path.strip_prefix(base_root) else {
            continue;
        };
        let rel_parts: Vec<String> = rel
            .components()
            .filter_map(|c| match c {
                std::path::Component::Normal(part) => Some(part.to_string_lossy().into_owned()),
                _ => None,
            })
            .collect();
        if rel_parts.is_empty() {
            continue;
        }
        let rel_path = rel_parts.join("/");
        let skill_ref = BotSkillRef {
            root: base_root_str.to_owned(),
            path: rel_path.clone(),
        };
        let status = bots::skills::inspect_skill(&skill_ref);
        if !status.ok {
            continue;
        }
        let text = read_bounded_utf8(&path).unwrap_or_default();
        let (fm_name, fm_desc) = parse_skill_frontmatter(&text);
        let dir_fallback = path
            .parent()
            .and_then(Path::file_name)
            .map(|n| n.to_string_lossy().into_owned())
            .filter(|s| !s.trim().is_empty())
            .unwrap_or_else(|| "skill".to_owned());
        let name = fm_name.unwrap_or_else(|| dir_fallback.clone());
        let seed = slug_id(&dir_fallback).unwrap_or_else(|| {
            slug_id(&name).unwrap_or_else(|| format!("skill-{}", found.len() + 1))
        });
        let suggested_id = next_free_id(&seed, used_ids);
        used_ids.insert(suggested_id.clone());
        let already = existing_paths.contains(&(base_key.to_owned(), rel_path.clone()));
        found.push(json!({
            "suggested_id": suggested_id,
            "name": name,
            "description": fm_desc.unwrap_or_default(),
            "root": base_root_str,
            "path": rel_path,
            "already_in_library": already,
        }));
    }
}

fn next_free_id(base: &str, taken: &HashSet<String>) -> String {
    if !taken.contains(base) && !super::RESERVED_MCP_IDS.contains(&base) {
        return base.to_owned();
    }
    let prefix: String = base.chars().take(58).collect();
    for n in 2..=9999 {
        let candidate = format!("{prefix}-{n}");
        if !taken.contains(&candidate) && !super::RESERVED_MCP_IDS.contains(&candidate.as_str()) {
            return candidate;
        }
    }
    format!("{prefix}-x")
}

struct ParsedHostMcp {
    command: String,
    args: Vec<String>,
    env: BTreeMap<String, String>,
    secrets: BTreeMap<String, String>,
    cwd: Option<String>,
}

enum ClassifyResult {
    Stdio(ParsedHostMcp),
    Skipped(&'static str),
    Ignore,
}

fn classify_host_server(raw_name: &str, entry: &Value) -> ClassifyResult {
    let lower_name = raw_name.trim().to_ascii_lowercase();
    if super::RESERVED_MCP_IDS.contains(&lower_name.as_str()) {
        return ClassifyResult::Ignore;
    }
    let Some(obj) = entry.as_object() else {
        return ClassifyResult::Skipped("配置条目不是对象");
    };
    let transport = obj
        .get("type")
        .or_else(|| obj.get("transport"))
        .and_then(Value::as_str)
        .map(str::to_ascii_lowercase);
    let has_remote_url = obj
        .get("url")
        .or_else(|| obj.get("serverUrl"))
        .or_else(|| obj.get("httpUrl"))
        .and_then(Value::as_str)
        .is_some_and(|u| !u.trim().is_empty());
    if has_remote_url
        || matches!(
            transport.as_deref(),
            Some("http" | "sse" | "streamable-http")
        )
    {
        return ClassifyResult::Skipped("首版仅支持本机 stdio MCP");
    }
    let Some(command) = obj
        .get("command")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty() && !s.contains(['\0', '\r', '\n']))
        .map(str::to_owned)
    else {
        return ClassifyResult::Skipped("缺少有效的本机 command");
    };
    let args: Vec<String> = match obj.get("args") {
        None | Some(Value::Null) => Vec::new(),
        Some(Value::Array(items)) => {
            let mut parsed = Vec::with_capacity(items.len());
            for item in items {
                let Some(s) = item.as_str() else {
                    return ClassifyResult::Skipped("args 包含非字符串项");
                };
                if s.contains('\0') {
                    return ClassifyResult::Skipped("args 包含非法字符");
                }
                parsed.push(s.to_owned());
            }
            parsed
        }
        Some(Value::Object(map)) if map.len() == 1 && map.contains_key("$yaml") => {
            let Some(raw_yaml) = map.get("$yaml").and_then(Value::as_str) else {
                return ClassifyResult::Skipped("args 格式无效");
            };
            let mut parsed = Vec::new();
            for line in raw_yaml.lines() {
                let trimmed = line.trim();
                if trimmed.is_empty() || trimmed.starts_with('#') {
                    continue;
                }
                let Some(rest) = trimmed.strip_prefix("- ") else {
                    return ClassifyResult::Skipped("args 格式无效");
                };
                let val = rest.trim().trim_matches(['"', '\'']);
                if val.contains('\0') {
                    return ClassifyResult::Skipped("args 包含非法字符");
                }
                parsed.push(val.to_owned());
            }
            parsed
        }
        Some(_) => return ClassifyResult::Skipped("args 格式无效"),
    };
    if command_self_invokes(&command, &args) {
        return ClassifyResult::Ignore;
    }
    let mut env = BTreeMap::new();
    let mut secrets = BTreeMap::new();
    if let Some(raw_env) = obj.get("env").and_then(Value::as_object) {
        for (k, v) in raw_env {
            if !valid_env_key(k) {
                continue;
            }
            let Some(val) = v.as_str() else {
                continue;
            };
            if val.contains('\0') {
                continue;
            }
            if is_secret_env_key(k) {
                if !val.is_empty() {
                    secrets.insert(k.clone(), val.to_owned());
                }
            } else {
                env.insert(k.clone(), val.to_owned());
            }
        }
    }
    let cwd = obj
        .get("cwd")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| {
            !s.is_empty()
                && super::valid_absolute(s)
                && !s.split(['/', '\\']).any(|part| matches!(part, "." | ".."))
        })
        .map(str::to_owned);
    ClassifyResult::Stdio(ParsedHostMcp {
        command,
        args,
        env,
        secrets,
        cwd,
    })
}

pub(crate) fn native_mcp_names(home: &Path, data_root: &Path) -> Vec<String> {
    let mut names = BTreeSet::new();
    for host in crate::hosts::read_default_host_mcps(home, data_root) {
        for (raw_name, _) in host.servers {
            let trimmed = raw_name.trim();
            if !trimmed.is_empty()
                && !super::RESERVED_MCP_IDS.contains(&trimmed.to_ascii_lowercase().as_str())
            {
                names.insert(trimmed.to_ascii_lowercase());
            }
        }
    }
    names.into_iter().collect()
}

pub(crate) fn scan_host_mcps(home: &Path, data_root: &Path, library: &LibraryFile) -> Value {
    let existing_ids: HashSet<String> = library.mcps.iter().map(|m| m.id.clone()).collect();
    let mut used_ids = existing_ids.clone();
    let mut hosts_out = Vec::new();
    for host in crate::hosts::read_default_host_mcps(home, data_root) {
        let mut importable = Vec::new();
        let mut skipped = Vec::new();
        for (raw_name, entry) in host.servers {
            match classify_host_server(&raw_name, &entry) {
                ClassifyResult::Ignore => {}
                ClassifyResult::Skipped(reason) => {
                    skipped.push(json!({ "raw_name": raw_name, "reason": reason }));
                }
                ClassifyResult::Stdio(parsed) => {
                    let base_slug = slug_id(&raw_name).unwrap_or_else(|| "mcp".to_owned());
                    let already_in_library = existing_ids.contains(&base_slug)
                        || library
                            .mcps
                            .iter()
                            .any(|m| m.command == parsed.command && m.args == parsed.args);
                    let suggested_id = if existing_ids.contains(&base_slug) {
                        base_slug.clone()
                    } else {
                        let id = next_free_id(&base_slug, &used_ids);
                        used_ids.insert(id.clone());
                        id
                    };
                    let secret_env_keys: Vec<String> = parsed.secrets.keys().cloned().collect();
                    let masked_secrets: Map<String, Value> = parsed
                        .secrets
                        .iter()
                        .map(|(k, v)| (k.clone(), Value::String(mask_key(v))))
                        .collect();
                    importable.push(json!({
                        "raw_name": raw_name,
                        "suggested_id": suggested_id,
                        "name": raw_name,
                        "command": parsed.command,
                        "args": parsed.args,
                        "env": parsed.env,
                        "secret_env_keys": secret_env_keys,
                        "masked_secrets": masked_secrets,
                        "cwd": parsed.cwd,
                        "already_in_library": already_in_library,
                    }));
                }
            }
        }
        if !importable.is_empty() || !skipped.is_empty() {
            hosts_out.push(json!({
                "host_id": host.host_id,
                "label": host.label,
                "importable": importable,
                "skipped": skipped,
            }));
        }
    }
    json!({ "hosts": hosts_out })
}

pub(crate) fn import_host_mcps(
    home: &Path,
    data_root: &Path,
    payload: &Value,
) -> Result<Value, (u16, String)> {
    let items = payload
        .get("items")
        .and_then(Value::as_array)
        .filter(|arr| !arr.is_empty())
        .ok_or_else(|| (400, "请选择至少一个要导入的 MCP".to_owned()))?;
    let scanned = crate::hosts::read_default_host_mcps(home, data_root);
    let mut library = read_library(data_root).map_err(|e| (409, e))?;
    let mut keys = read_keys(data_root).map_err(|e| (409, e))?;
    let mut imported_ids = Vec::new();
    let mut keys_changed = false;

    for item in items {
        let source_host = item
            .get("source_host")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| (400, "缺少 source_host".to_owned()))?;
        let raw_name = item
            .get("raw_name")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| (400, "缺少 raw_name".to_owned()))?;
        let id = item
            .get("id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| valid_id(s))
            .ok_or_else(|| (400, format!("无效的 MCP ID：{raw_name}")))?
            .to_owned();
        let name = item
            .get("name")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or(raw_name)
            .chars()
            .take(120)
            .collect::<String>();
        let description = item
            .get("description")
            .and_then(Value::as_str)
            .unwrap_or("")
            .chars()
            .take(500)
            .collect::<String>();

        let host_entry = scanned
            .iter()
            .find(|h| h.host_id == source_host)
            .and_then(|h| h.servers.iter().find(|(n, _)| n == raw_name))
            .ok_or_else(|| {
                (
                    404,
                    format!("在 {source_host} 配置中找不到 MCP：{raw_name}"),
                )
            })?;

        let parsed = match classify_host_server(&host_entry.0, &host_entry.1) {
            ClassifyResult::Stdio(p) => p,
            ClassifyResult::Skipped(reason) => return Err((400, format!("{raw_name}：{reason}"))),
            ClassifyResult::Ignore => return Err((400, format!("不允许导入 {raw_name}"))),
        };

        let secret_env_keys: Vec<String> = parsed.secrets.keys().cloned().collect();
        let mcp = LibraryMcp {
            id: id.clone(),
            name,
            description,
            command: parsed.command,
            args: parsed.args,
            env: parsed.env,
            secret_env_keys,
            cwd: parsed.cwd,
            source_host: Some(source_host.to_owned()),
        };
        if let Some(existing) = library.mcps.iter_mut().find(|m| m.id == mcp.id) {
            *existing = mcp;
        } else {
            library.mcps.push(mcp);
        }
        if !parsed.secrets.is_empty() && !crate::PREVIEW {
            let entry_keys = keys.mcps.entry(id.clone()).or_default();
            for (k, v) in parsed.secrets {
                entry_keys.insert(k, v);
            }
            keys_changed = true;
        }
        imported_ids.push(id);
    }

    super::validate_library(&library).map_err(|e| (400, e))?;
    if keys_changed {
        super::validate_keys(&keys).map_err(|e| (400, e))?;
    }
    save_library(data_root, &library).map_err(|e| (409, e))?;
    if keys_changed && !crate::PREVIEW {
        save_keys(data_root, &keys).map_err(|e| (409, e))?;
    }
    Ok(json!({
        "ok": true,
        "imported": imported_ids,
        "library": library,
    }))
}
