//! Skill folder scanning, discovery of the skills and MCP servers the CLIs already have, and
//! importing those servers (ADR-0162).

use super::{
    LibraryFile, LibraryMcp, command_self_invokes, is_secret_env_key, read_keys, read_library,
    root_key, save_keys, save_library, slug_id, valid_env_key, valid_id,
};
use crate::bots::{self, BotSkillRef};
use crate::hosts::DefaultHostServers;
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
    let mut lines = rest.lines().peekable();
    while let Some(line) = lines.next() {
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
        let mut value = raw_val
            .trim()
            .trim_matches(['\'', '"'])
            .replace(['\r', '\n'], " ");
        // A block scalar (`description: |` or `>`) is the indented lines under it.
        if matches!(value.as_str(), "|" | ">" | "|-" | ">-" | "|+" | ">+") {
            let mut parts = Vec::new();
            while let Some(next) = lines.peek() {
                let next = next.trim_end_matches('\r');
                if !next.is_empty() && !next.starts_with([' ', '\t']) {
                    break;
                }
                if !next.trim().is_empty() {
                    parts.push(next.trim().to_owned());
                }
                lines.next();
            }
            value = parts.join(" ");
        }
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
                // The block comes with its own `args:` line.
                if trimmed.is_empty() || trimmed.starts_with('#') || trimmed == "args:" {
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

/// Names of the MCP servers the default CLI configs already have (lowercase).
pub(crate) fn native_mcp_names(hosts: &[DefaultHostServers]) -> Vec<String> {
    let mut names = BTreeSet::new();
    for host in hosts {
        for (raw_name, _) in &host.servers {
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

/// What the CLIs have that the library doesn't, found on every read of the page (no scan step),
/// each server or skill once however many CLIs have it (after magpie's `foundServers` and
/// `foundSkills`, MIT).
pub(crate) fn discover(home: &Path, hosts: &[DefaultHostServers], library: &LibraryFile) -> Value {
    let (mcps, unsupported) = discover_mcps(hosts, library);
    json!({
        "skills": discover_skills(home, hosts, library),
        "mcps": mcps,
        "unsupported_mcps": unsupported,
    })
}

/// The program a command starts, by its file name: `codegraph` on PATH and
/// `/Users/x/.local/bin/codegraph` are one program, which CLIs spell either way.
fn program_key(command: &str) -> String {
    let base = command.rsplit(['/', '\\']).next().unwrap_or(command);
    let lower = base.to_ascii_lowercase();
    [".exe", ".cmd", ".bat"]
        .iter()
        .find_map(|ext| lower.strip_suffix(ext).map(str::to_owned))
        .unwrap_or(lower)
}

fn absolute_command(command: &str) -> bool {
    Path::new(command).is_absolute()
}

/// Servers a CLI's own app puts in its config itself each start (Codex's `node_repl` and
/// Computer Use): not the user's to bring in.
fn app_owned(host_id: &str, command: &str) -> bool {
    let lower = command.replace('\\', "/").to_ascii_lowercase();
    host_id.starts_with("codex")
        && (lower.contains("/cua_node/")
            || lower.contains("/openai/codex/runtimes/")
            || lower.contains("codex computer use.app"))
}

struct McpVariant {
    /// The program and its arguments. Env is left out: CLIs tell a server who they are by it
    /// (`CHATCUT_MCP_CLIENT=claude`), which doesn't make it another server.
    key: (String, Vec<String>),
    /// The entry it is brought in from: one spelled with a full path when any CLI has one.
    source: (String, String),
    parsed: ParsedHostMcp,
    hosts: Vec<String>,
}

fn discover_mcps(hosts: &[DefaultHostServers], library: &LibraryFile) -> (Vec<Value>, Vec<Value>) {
    let mut groups: BTreeMap<String, Vec<McpVariant>> = BTreeMap::new();
    let mut unsupported: BTreeMap<String, (String, &'static str, Vec<String>)> = BTreeMap::new();
    for host in hosts {
        for (raw_name, entry) in &host.servers {
            let name_key = raw_name.trim().to_ascii_lowercase();
            match classify_host_server(raw_name, entry) {
                ClassifyResult::Ignore => {}
                ClassifyResult::Skipped(reason) => {
                    let slot = unsupported
                        .entry(name_key)
                        .or_insert_with(|| (raw_name.trim().to_owned(), reason, Vec::new()));
                    if !slot.2.contains(&host.label) {
                        slot.2.push(host.label.clone());
                    }
                }
                ClassifyResult::Stdio(parsed) => {
                    if app_owned(&host.host_id, &parsed.command) {
                        continue;
                    }
                    let key = (program_key(&parsed.command), parsed.args.clone());
                    let variants = groups.entry(name_key).or_default();
                    match variants.iter_mut().find(|v| v.key == key) {
                        Some(variant) => {
                            if !variant.hosts.contains(&host.label) {
                                variant.hosts.push(host.label.clone());
                            }
                            if !absolute_command(&variant.parsed.command)
                                && absolute_command(&parsed.command)
                            {
                                variant.source = (host.host_id.clone(), raw_name.clone());
                                variant.parsed = parsed;
                            }
                        }
                        None => variants.push(McpVariant {
                            key,
                            source: (host.host_id.clone(), raw_name.clone()),
                            parsed,
                            hosts: vec![host.label.clone()],
                        }),
                    }
                }
            }
        }
    }
    let mut used_ids: HashSet<String> = library.mcps.iter().map(|m| m.id.clone()).collect();
    let found_names: HashSet<String> = groups.keys().cloned().collect();
    let mut found = Vec::new();
    for (name_key, mut variants) in groups {
        let in_library = library.mcps.iter().any(|m| {
            m.name.trim().eq_ignore_ascii_case(&name_key)
                || slug_id(&name_key).is_some_and(|slug| slug == m.id)
                || variants
                    .iter()
                    .any(|v| v.key.0 == program_key(&m.command) && v.key.1 == m.args)
        });
        if in_library {
            continue;
        }
        // The definition most CLIs share is the one brought in; the others are named beside it.
        variants.sort_by_key(|v| std::cmp::Reverse(v.hosts.len()));
        let primary = variants.remove(0);
        let others: Vec<String> = variants.into_iter().flat_map(|v| v.hosts).collect();
        let (source_host, raw_name) = primary.source;
        let parsed = primary.parsed;
        let suggested_id = next_free_id(
            &slug_id(&raw_name).unwrap_or_else(|| "mcp".to_owned()),
            &used_ids,
        );
        used_ids.insert(suggested_id.clone());
        let masked_secrets: Map<String, Value> = parsed
            .secrets
            .iter()
            .map(|(k, v)| (k.clone(), Value::String(mask_key(v))))
            .collect();
        found.push(json!({
            "name": raw_name.trim(),
            "raw_name": raw_name,
            "source_host": source_host,
            "suggested_id": suggested_id,
            "command": parsed.command,
            "args": parsed.args,
            "env": parsed.env,
            "secret_env_keys": parsed.secrets.keys().collect::<Vec<_>>(),
            "masked_secrets": masked_secrets,
            "hosts": primary.hosts,
            "others": others,
        }));
    }
    // A name some CLI has as a local server is offered as that one.
    let unsupported = unsupported
        .into_iter()
        .filter(|(name_key, (name, _, _))| {
            !found_names.contains(name_key)
                && !library
                    .mcps
                    .iter()
                    .any(|m| m.name.trim().eq_ignore_ascii_case(name))
        })
        .map(|(_, value)| value)
        .map(|(name, reason, hosts)| json!({"name": name, "reason": reason, "hosts": hosts}))
        .collect();
    (found, unsupported)
}

const MAX_SKILLS_PER_FOLDER: usize = 512;
const MAX_COMPARED_SKILL_BYTES: u64 = 1024 * 1024;

struct SkillVariant {
    /// The skill's folder with links followed: the same folder linked into several CLIs is one.
    real: std::path::PathBuf,
    /// Its folder and those of its copies.
    reals: Vec<std::path::PathBuf>,
    entry_name: String,
    name: String,
    description: String,
    hosts: Vec<String>,
}

fn skill_text(dir: &Path) -> Option<Vec<u8>> {
    let mut buf = Vec::new();
    fs::File::open(dir.join(bots::skills::SKILL_FILENAME))
        .ok()?
        .take(MAX_COMPARED_SKILL_BYTES)
        .read_to_end(&mut buf)
        .ok()?;
    Some(buf)
}

fn discover_skills(home: &Path, hosts: &[DefaultHostServers], library: &LibraryFile) -> Vec<Value> {
    // The user-wide shared folder first, so the CLIs that link into it join its row.
    let mut places: Vec<(std::path::PathBuf, Vec<String>)> = Vec::new();
    let mut seen_dirs: Vec<std::path::PathBuf> = Vec::new();
    let shared = home.join(".agents/skills");
    for (dir, label) in std::iter::once((shared, "~/.agents".to_owned()))
        .chain(hosts.iter().map(|h| (h.skills.clone(), h.label.clone())))
    {
        let Ok(real) = fs::canonicalize(&dir) else {
            continue;
        };
        if !real.is_dir() {
            continue;
        }
        match seen_dirs.iter().position(|d| *d == real) {
            Some(i) => places[i].1.push(label),
            None => {
                seen_dirs.push(real.clone());
                places.push((real, vec![label]));
            }
        }
    }
    let library_dirs: HashSet<std::path::PathBuf> = library
        .skills
        .iter()
        .filter_map(|skill| {
            let mut path = std::path::PathBuf::from(&skill.root);
            path.extend(skill.path.split('/'));
            fs::canonicalize(path).ok()?.parent().map(Path::to_path_buf)
        })
        .collect();
    let mut groups: BTreeMap<String, Vec<SkillVariant>> = BTreeMap::new();
    let mut texts: BTreeMap<std::path::PathBuf, Option<Vec<u8>>> = BTreeMap::new();
    for (dir, labels) in &places {
        let Ok(entries) = fs::read_dir(dir) else {
            continue;
        };
        let mut items: Vec<_> = entries.flatten().collect();
        items.sort_by_key(|e| e.file_name());
        for entry in items.into_iter().take(MAX_SKILLS_PER_FOLDER) {
            let entry_name = entry.file_name().to_string_lossy().into_owned();
            if entry_name.starts_with('.') {
                continue;
            }
            let Ok(real) = fs::canonicalize(entry.path()) else {
                continue;
            };
            // AgentNave's own Skills, which the App installs into every CLI itself.
            if !real.is_dir()
                || real.join(".agentnave-app").exists()
                || !real.join(bots::skills::SKILL_FILENAME).is_file()
            {
                continue;
            }
            let text =
                read_bounded_utf8(&real.join(bots::skills::SKILL_FILENAME)).unwrap_or_default();
            let (fm_name, fm_desc) = parse_skill_frontmatter(&text);
            let name = fm_name.unwrap_or_else(|| entry_name.clone());
            let variants = groups.entry(name.to_lowercase()).or_default();
            let index = match variants.iter().position(|v| v.reals.contains(&real)) {
                Some(i) => Some(i),
                // A copy with the very same SKILL.md (a tool that copies a skill into each CLI).
                None => {
                    let mine = skill_text(&real);
                    texts.insert(real.clone(), mine.clone());
                    variants.iter().position(|v| {
                        mine.is_some()
                            && texts
                                .entry(v.real.clone())
                                .or_insert_with(|| skill_text(&v.real))
                                .as_ref()
                                == mine.as_ref()
                    })
                }
            };
            match index {
                Some(i) => {
                    if !variants[i].reals.contains(&real) {
                        variants[i].reals.push(real);
                    }
                    for label in labels {
                        if !variants[i].hosts.contains(label) {
                            variants[i].hosts.push(label.clone());
                        }
                    }
                }
                None => variants.push(SkillVariant {
                    reals: vec![real.clone()],
                    real,
                    entry_name,
                    name,
                    description: fm_desc.unwrap_or_default(),
                    hosts: labels.clone(),
                }),
            }
        }
    }
    let mut used_ids: HashSet<String> = library.skills.iter().map(|s| s.id.clone()).collect();
    let mut found = Vec::new();
    for (name_key, mut variants) in groups {
        // Brought in already, from any of its folders or by its name.
        if library
            .skills
            .iter()
            .any(|s| s.name.to_lowercase() == name_key)
            || variants
                .iter()
                .any(|v| v.reals.iter().any(|r| library_dirs.contains(r)))
        {
            continue;
        }
        variants.sort_by_key(|v| std::cmp::Reverse(v.hosts.len()));
        let primary = variants.remove(0);
        let others: Vec<String> = variants.into_iter().flat_map(|v| v.hosts).collect();
        let (Some(parent), Some(folder)) = (primary.real.parent(), primary.real.file_name()) else {
            continue;
        };
        let root = bots::skills::clean_root_string(&bots::picker::strip_verbatim_prefix(
            &parent.display().to_string(),
        ));
        let folder = folder.to_string_lossy();
        let suggested_id = next_free_id(
            &slug_id(&primary.entry_name).unwrap_or_else(|| "skill".to_owned()),
            &used_ids,
        );
        used_ids.insert(suggested_id.clone());
        found.push(json!({
            "suggested_id": suggested_id,
            "name": primary.name,
            "description": primary.description,
            "root": root,
            "path": format!("{folder}/{}", bots::skills::SKILL_FILENAME),
            "hosts": primary.hosts,
            "others": others,
        }));
    }
    found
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
