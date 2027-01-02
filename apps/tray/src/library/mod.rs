//! Specialist Skill and local stdio MCP library (ADR-0162).

pub(crate) mod inventory;
pub(crate) mod proposals;
pub(crate) mod scan;
pub(crate) mod test_mcp;
#[cfg(test)]
mod tests;

use crate::bots::{self, BotSkillRef};
use crate::data_files::write_atomic;
use crate::preferences::general::text;
use crate::private_keys::{mask_key, write_private_json};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashSet};
use std::fs;
use std::path::Path;

pub(crate) const MAX_SKILLS: usize = 256;
pub(crate) const MAX_MCPS: usize = 128;
pub(crate) const MAX_ASSIGNMENTS: usize = 32;
const MAX_NEW_BOTS: usize = 8;
const MAX_PERSONA_CHARS: usize = 20_000;
pub(crate) const RESERVED_MCP_IDS: [&str; 3] = ["agentnave", "agentnave-lib", "agn"];
const ID_MAX: usize = 64;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct LibrarySkill {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub description: String,
    pub root: String,
    pub path: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct LibraryMcp {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub description: String,
    pub command: String,
    #[serde(default)]
    pub args: Vec<String>,
    #[serde(default)]
    pub env: BTreeMap<String, String>,
    #[serde(default)]
    pub secret_env_keys: Vec<String>,
    #[serde(default)]
    pub cwd: Option<String>,
    #[serde(default)]
    pub source_host: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct LibraryFile {
    pub version: u8,
    #[serde(default)]
    pub skills: Vec<LibrarySkill>,
    #[serde(default)]
    pub mcps: Vec<LibraryMcp>,
    #[serde(default)]
    pub bot_mcps: BTreeMap<String, Vec<String>>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct LibraryKeysFile {
    pub version: u8,
    #[serde(default)]
    pub mcps: BTreeMap<String, BTreeMap<String, String>>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct ProposalBotAssignment {
    pub bot: String,
    #[serde(default)]
    pub add_skills: Vec<String>,
    #[serde(default)]
    pub remove_skills: Vec<String>,
    #[serde(default)]
    pub add_mcps: Vec<String>,
    #[serde(default)]
    pub remove_mcps: Vec<String>,
}

/// A specialist the user creates by confirming the proposal (ADR-0175); its skills and MCP
/// servers come from the assignment of the same id.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct ProposalNewBot {
    pub id: String,
    pub name: String,
    pub description: String,
    #[serde(default)]
    pub persona: String,
    pub provider: String,
    #[serde(default)]
    pub account: Option<String>,
    pub model: String,
    #[serde(default)]
    pub effort: String,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub fast: bool,
    #[serde(default)]
    pub fallbacks: Vec<Value>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct LibraryProposal {
    pub version: u8,
    pub id: String,
    pub created_at: String,
    pub source_host: String,
    pub summary: String,
    pub base_sha256: String,
    #[serde(default)]
    pub skills: Vec<LibrarySkill>,
    #[serde(default)]
    pub mcps: Vec<LibraryMcp>,
    #[serde(default)]
    pub bot_assignments: Vec<ProposalBotAssignment>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub new_bots: Vec<ProposalNewBot>,
}

pub(crate) fn valid_id(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= ID_MAX
        && value.bytes().enumerate().all(|(idx, byte)| {
            byte.is_ascii_lowercase()
                || byte.is_ascii_digit()
                || (idx > 0 && matches!(byte, b'_' | b'-'))
        })
}

pub(crate) fn slug_id(raw: &str) -> Option<String> {
    let mut out = String::new();
    let mut prev_dash = false;
    for ch in raw.chars() {
        if ch.is_ascii_alphanumeric() {
            out.push(ch.to_ascii_lowercase());
            prev_dash = false;
        } else if matches!(ch, '_' | '-') && !out.is_empty() && !prev_dash {
            out.push(if ch == '_' { '_' } else { '-' });
            prev_dash = true;
        } else if !out.is_empty() && !prev_dash {
            out.push('-');
            prev_dash = true;
        }
    }
    let trimmed = out.trim_matches(['-', '_']);
    let bounded: String = trimmed.chars().take(ID_MAX).collect();
    let bounded = bounded.trim_end_matches(['-', '_']).to_owned();
    valid_id(&bounded).then_some(bounded)
}

pub(crate) fn valid_env_key(value: &str) -> bool {
    !value.is_empty() && !value.contains(['=', '\0', '\r', '\n'])
}

pub(crate) fn valid_absolute(value: &str) -> bool {
    bots::absolute(value) && !value.contains(['\r', '\n'])
}

pub(crate) fn valid_text(value: &str, max_chars: usize, nonblank: bool) -> bool {
    value.chars().count() <= max_chars && (!nonblank || !value.trim().is_empty())
}

pub(crate) fn valid_skill(skill: &LibrarySkill) -> Result<(), String> {
    if !valid_id(&skill.id)
        || !valid_text(&skill.name, 120, true)
        || !valid_text(&skill.description, 500, false)
    {
        return Err(text("技能信息无效", "Invalid Skill metadata").into());
    }
    let reference = BotSkillRef {
        root: skill.root.clone(),
        path: skill.path.clone(),
    };
    bots::skills::validate_skill_ref(&reference)
}

fn basename_lower(token: &str) -> String {
    let normalized = token.replace('\\', "/");
    let trimmed = normalized.trim_end_matches('/');
    trimmed
        .rsplit('/')
        .next()
        .unwrap_or(trimmed)
        .to_ascii_lowercase()
}

fn is_self_binary(token: &str) -> bool {
    matches!(
        basename_lower(token).as_str(),
        "agentnave" | "agentnave-mcp" | "agentnave.exe" | "agentnave-mcp.exe"
    )
}

fn is_self_module(name: &str) -> bool {
    name == "agentnave" || name.starts_with("agentnave.")
}

pub(crate) fn command_self_invokes(command: &str, args: &[String]) -> bool {
    if is_self_binary(command.trim()) {
        return true;
    }
    let tokens: Vec<&str> = command
        .split_whitespace()
        .chain(args.iter().map(String::as_str))
        .collect();
    let Some(first) = tokens.first() else {
        return false;
    };
    if is_self_binary(first) {
        return true;
    }
    for (index, token) in tokens.iter().enumerate() {
        let next = tokens.get(index + 1).copied();
        if *token == "--module" && next.is_some_and(is_self_module) {
            return true;
        }
        if let Some(mod_name) = token.strip_prefix("--module=")
            && is_self_module(mod_name)
        {
            return true;
        }
        if let Some(flags) = token.strip_prefix('-')
            && !token.starts_with("--")
            && !flags.is_empty()
            && let Some(m_pos) = flags.find('m')
            && flags[..m_pos].bytes().all(|b| b.is_ascii_alphabetic())
        {
            let inline_mod = &flags[m_pos + 1..];
            if !inline_mod.is_empty() {
                if is_self_module(inline_mod) {
                    return true;
                }
            } else if next.is_some_and(is_self_module) {
                return true;
            }
        }
        if matches!(*token, "run" | "exec")
            && tokens[index + 1..]
                .iter()
                .any(|later| is_self_binary(later))
        {
            return true;
        }
    }
    false
}

pub(crate) fn valid_mcp(mcp: &LibraryMcp) -> Result<(), String> {
    if !valid_id(&mcp.id)
        || RESERVED_MCP_IDS.contains(&mcp.id.as_str())
        || !valid_text(&mcp.name, 120, true)
        || !valid_text(&mcp.description, 500, false)
        || !valid_text(&mcp.command, 4096, true)
        || mcp.command.contains(['\0', '\r', '\n'])
        || command_self_invokes(&mcp.command, &mcp.args)
    {
        return Err(text(
            "MCP 信息无效或命令会调用 AgentNave 自身",
            "Invalid MCP metadata or a command that invokes AgentNave itself",
        )
        .into());
    }
    if mcp.args.len() > 64
        || mcp.env.len() > 64
        || mcp.secret_env_keys.len() > 64
        || mcp.args.iter().any(|arg| arg.contains('\0'))
        || mcp
            .env
            .iter()
            .any(|(key, value)| !valid_env_key(key) || value.contains('\0'))
    {
        return Err(text(
            "MCP 参数或环境变量值无效",
            "Invalid MCP argument or environment variable value",
        )
        .into());
    }
    let mut secrets = HashSet::new();
    for key in &mcp.secret_env_keys {
        if !valid_env_key(key) || !secrets.insert(key) || mcp.env.contains_key(key) {
            return Err(text(
                "MCP 密钥环境变量名无效或重复",
                "Invalid or conflicting MCP secret environment variable name",
            )
            .into());
        }
    }
    if let Some(cwd) = &mcp.cwd
        && (!valid_absolute(cwd)
            || cwd
                .split(['/', '\\'])
                .any(|part| matches!(part, "." | "..")))
    {
        return Err(text("MCP 工作目录无效", "Invalid MCP working directory").into());
    }
    if let Some(host) = &mcp.source_host
        && !valid_text(host, 64, true)
    {
        return Err(text("MCP 来源宿主无效", "Invalid MCP source host").into());
    }
    Ok(())
}

pub(crate) fn validate_library(file: &LibraryFile) -> Result<(), String> {
    if file.version != 1
        || file.skills.len() > MAX_SKILLS
        || file.mcps.len() > MAX_MCPS
        || file.bot_mcps.len() > MAX_SKILLS
    {
        return Err(text(
            "库版本或条目数量无效",
            "Invalid library version or item count",
        )
        .into());
    }
    let mut skill_ids = HashSet::new();
    let mut skill_paths = HashSet::new();
    for skill in &file.skills {
        valid_skill(skill)?;
        if !skill_ids.insert(skill.id.clone())
            || !skill_paths.insert((root_key(&skill.root), skill.path.clone()))
        {
            return Err(text(
                "技能 ID 或库内路径重复",
                "Duplicate Skill ID or path in the same library",
            )
            .into());
        }
    }
    let mut mcp_ids = HashSet::new();
    for mcp in &file.mcps {
        valid_mcp(mcp)?;
        if !mcp_ids.insert(mcp.id.clone()) {
            return Err(text("MCP ID 重复", "Duplicate MCP server ID").into());
        }
    }
    for (bot, ids) in &file.bot_mcps {
        if bot == bots::STEWARD_BOT_ID
            || !valid_id(bot)
            || ids.len() > MAX_ASSIGNMENTS
            || ids.iter().collect::<HashSet<_>>().len() != ids.len()
            || ids.iter().any(|id| !mcp_ids.contains(id))
        {
            return Err(text(
                "专业员工的 MCP 绑定无效",
                "Invalid MCP assignment for this Specialist",
            )
            .into());
        }
    }
    Ok(())
}

pub(crate) fn validate_keys(file: &LibraryKeysFile) -> Result<(), String> {
    if file.version != 1 || file.mcps.len() > MAX_MCPS {
        return Err(text("库密钥文件版本无效", "Invalid key file version").into());
    }
    for (id, values) in &file.mcps {
        if !valid_id(id)
            || RESERVED_MCP_IDS.contains(&id.as_str())
            || values
                .iter()
                .any(|(key, value)| !valid_env_key(key) || value.is_empty() || value.contains('\0'))
        {
            return Err(text("库密钥信息无效", "Invalid library key metadata").into());
        }
    }
    Ok(())
}

pub(crate) fn validate_proposal(proposal: &LibraryProposal) -> Result<(), String> {
    if proposal.version != 1
        || !valid_id(&proposal.id)
        || proposal.created_at.trim().is_empty()
        || !valid_text(&proposal.source_host, 64, true)
        || !valid_text(&proposal.summary, 300, true)
        || (!proposal.base_sha256.is_empty()
            && (proposal.base_sha256.len() != 64
                || !proposal
                    .base_sha256
                    .bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))))
    {
        return Err(text("提议信息无效", "Invalid proposal metadata").into());
    }
    if proposal.skills.is_empty()
        && proposal.mcps.is_empty()
        && proposal.bot_assignments.is_empty()
        && proposal.new_bots.is_empty()
    {
        return Err(text(
            "提议至少要包含一项改动",
            "A proposal must include at least one change",
        )
        .into());
    }
    let mut skills = HashSet::new();
    let mut skill_paths = HashSet::new();
    for skill in &proposal.skills {
        valid_skill(skill)?;
        if !skills.insert(skill.id.clone())
            || !skill_paths.insert((root_key(&skill.root), skill.path.clone()))
        {
            return Err(text(
                "提议中有重复技能",
                "The proposal contains a duplicate Skill",
            )
            .into());
        }
    }
    let mut mcps = HashSet::new();
    for mcp in &proposal.mcps {
        valid_mcp(mcp)?;
        if !mcps.insert(mcp.id.clone()) {
            return Err(text(
                "提议中有重复 MCP",
                "The proposal contains a duplicate MCP server",
            )
            .into());
        }
    }
    if proposal.skills.len() > MAX_SKILLS
        || proposal.mcps.len() > MAX_MCPS
        || proposal.bot_assignments.len() > MAX_SKILLS
        || proposal.new_bots.len() > MAX_NEW_BOTS
    {
        return Err(text(
            "提议的条目数量超过上限",
            "The proposal exceeds the item limit",
        )
        .into());
    }
    let mut bots = HashSet::new();
    let valid_list = |ids: &[String]| {
        ids.len() <= MAX_ASSIGNMENTS
            && ids.iter().all(|id| valid_id(id))
            && ids.iter().collect::<HashSet<_>>().len() == ids.len()
    };
    for assignment in &proposal.bot_assignments {
        if !valid_id(&assignment.bot)
            || assignment.bot == bots::STEWARD_BOT_ID
            || !bots.insert(assignment.bot.clone())
            || !valid_list(&assignment.add_skills)
            || !valid_list(&assignment.remove_skills)
            || !valid_list(&assignment.add_mcps)
            || !valid_list(&assignment.remove_mcps)
            || assignment.add_skills.is_empty()
                && assignment.remove_skills.is_empty()
                && assignment.add_mcps.is_empty()
                && assignment.remove_mcps.is_empty()
        {
            return Err(text(
                "专业员工的绑定无效或为空",
                "The Specialist assignment is invalid or empty",
            )
            .into());
        }
    }
    let mut new_ids = HashSet::new();
    for bot in &proposal.new_bots {
        if !bots::slug(&bot.id)
            || !new_ids.insert(&bot.id)
            || !valid_text(&bot.name, 120, true)
            || !valid_text(&bot.description, 200, true)
            || !valid_text(&bot.persona, MAX_PERSONA_CHARS, false)
        {
            return Err(text(
                "新专业员工信息无效或 ID 重复",
                "Invalid new Specialist details or duplicate ID",
            )
            .into());
        }
        let mut seat = serde_json::Map::new();
        seat.insert("provider".into(), json!(bot.provider));
        seat.insert("model".into(), json!(bot.model));
        if let Some(account) = &bot.account {
            seat.insert("account".into(), json!(account));
        }
        if !bot.effort.is_empty() {
            seat.insert("effort".into(), json!(bot.effort));
        }
        if bot.fast {
            seat.insert("fast".into(), json!(true));
        }
        if !bot.fallbacks.is_empty() {
            seat.insert("fallbacks".into(), Value::Array(bot.fallbacks.clone()));
        }
        crate::members::validate_seat(
            &Value::Object(seat),
            text("新员工固定工位", "Dedicated Seat for the new Specialist"),
        )?;
    }
    Ok(())
}

pub(crate) fn root_key(root: &str) -> String {
    let cleaned = bots::skills::clean_root_string(root);
    if cfg!(any(target_os = "macos", windows)) {
        cleaned.to_lowercase()
    } else {
        cleaned
    }
}

pub(crate) fn read_regular_bytes(path: &Path) -> Result<Vec<u8>, String> {
    let meta =
        fs::symlink_metadata(path).map_err(|_| text("文件不存在", "File not found").to_owned())?;
    if !meta.is_file() || meta.file_type().is_symlink() {
        return Err(text("文件必须是普通文件", "Expected a regular file").into());
    }
    fs::read(path).map_err(|_| text("无法读取库文件", "Cannot read the library file").to_owned())
}

pub(crate) fn sha256_hex(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

pub(crate) fn read_json<T: for<'de> Deserialize<'de>>(path: &Path) -> Result<T, String> {
    let data = read_regular_bytes(path)?;
    serde_json::from_slice(&data)
        .map_err(|_| text("库文件格式错误", "Invalid library file format").into())
}

pub(crate) fn read_library_sha(root: &Path) -> Result<String, String> {
    let path = root.join("library.json");
    match fs::symlink_metadata(&path) {
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(String::new()),
        Err(_) => Err(text("无法读取 library.json", "Cannot read library.json").into()),
        Ok(meta) => {
            if !meta.is_file() || meta.file_type().is_symlink() {
                return Err(text(
                    "library.json 必须是普通文件",
                    "library.json must be a regular file",
                )
                .into());
            }
            let bytes = fs::read(&path).map_err(|_| {
                text("无法读取 library.json", "Cannot read library.json").to_owned()
            })?;
            Ok(format!("{:x}", Sha256::digest(bytes)))
        }
    }
}

pub(crate) fn read_library(root: &Path) -> Result<LibraryFile, String> {
    let path = root.join("library.json");
    if fs::symlink_metadata(&path).is_err() {
        return Ok(LibraryFile {
            version: 1,
            skills: vec![],
            mcps: vec![],
            bot_mcps: BTreeMap::new(),
        });
    }
    let file: LibraryFile = read_json(&path)?;
    validate_library(&file)?;
    Ok(file)
}

pub(crate) fn read_keys(root: &Path) -> Result<LibraryKeysFile, String> {
    if crate::PREVIEW {
        return Ok(LibraryKeysFile {
            version: 1,
            mcps: BTreeMap::new(),
        });
    }
    let path = root.join("library-keys.json");
    if fs::symlink_metadata(&path).is_err() {
        return Ok(LibraryKeysFile {
            version: 1,
            mcps: BTreeMap::new(),
        });
    }
    let file: LibraryKeysFile = read_json(&path)?;
    validate_keys(&file)?;
    Ok(file)
}

pub(crate) fn save_library(root: &Path, file: &LibraryFile) -> Result<(), String> {
    validate_library(file)?;
    write_atomic(
        root,
        "library.json",
        &serde_json::to_value(file)
            .map_err(|_| text("无法编码库文件", "Cannot encode the library file"))?,
    )
}

pub(crate) fn save_keys(root: &Path, file: &LibraryKeysFile) -> Result<(), String> {
    if crate::PREVIEW {
        return Err(text("预览版不保存 MCP 密钥", "Preview does not save MCP secrets").into());
    }
    validate_keys(file)?;
    write_private_json(
        root,
        "library-keys.json",
        &serde_json::to_value(file)
            .map_err(|_| text("无法编码密钥文件", "Cannot encode the key file"))?,
    )
}

pub(crate) fn pending_proposals(root: &Path) -> Vec<Value> {
    let directory = root.join("library-proposals");
    let Ok(dir_meta) = fs::symlink_metadata(&directory) else {
        return Vec::new();
    };
    if !dir_meta.is_dir() || dir_meta.file_type().is_symlink() {
        return Vec::new();
    }
    let Ok(entries) = fs::read_dir(&directory) else {
        return Vec::new();
    };
    let mut parsed: Vec<(LibraryProposal, String)> = entries
        .filter_map(Result::ok)
        .filter(|entry| {
            let name = entry.file_name();
            let name = name.to_string_lossy();
            !name.starts_with('.') && name.ends_with(".json") && !name.contains(".tmp")
        })
        .filter_map(|entry| {
            let path = entry.path();
            let stem = path.file_stem()?.to_str()?;
            let bytes = read_regular_bytes(&path).ok()?;
            let proposal: LibraryProposal = serde_json::from_slice(&bytes).ok()?;
            if proposal.id != stem {
                return None;
            }
            validate_proposal(&proposal).ok()?;
            Some((proposal, sha256_hex(&bytes)))
        })
        .collect();
    parsed.sort_by(|a, b| a.0.created_at.cmp(&b.0.created_at));
    parsed
        .into_iter()
        .map(|(proposal, proposal_sha256)| {
            json!({
                "id": proposal.id,
                "proposal_sha256": proposal_sha256,
                "created_at": proposal.created_at,
                "source_host": proposal.source_host,
                "summary": proposal.summary,
                "skills": proposal.skills,
                "mcps": proposal.mcps,
                "bot_assignments": proposal.bot_assignments,
                "new_bots": proposal.new_bots,
            })
        })
        .collect()
}

pub(crate) fn snapshot(root: &Path, home: &Path) -> Result<Value, String> {
    let library = read_library(root)?;
    let keys = read_keys(root)?;
    let proposals = pending_proposals(root);
    let skill_statuses: Vec<Value> = library
        .skills
        .iter()
        .map(|skill| {
            let st = bots::skills::inspect_skill(&BotSkillRef {
                root: skill.root.clone(),
                path: skill.path.clone(),
            });
            json!({
                "id": skill.id,
                "ok": st.ok,
                "status": st.status,
                "resolved_path": st.resolved_path,
                "reason": st.reason,
            })
        })
        .collect();
    let mut configured = Map::new();
    let mut masked_keys = Map::new();
    for mcp in &library.mcps {
        let mut names = Vec::new();
        let mut masked_map = Map::new();
        if let Some(values) = keys.mcps.get(&mcp.id) {
            for (k, v) in values {
                if !v.is_empty() {
                    names.push(Value::String(k.clone()));
                    masked_map.insert(k.clone(), Value::String(mask_key(v)));
                }
            }
        }
        configured.insert(mcp.id.clone(), Value::Array(names));
        masked_keys.insert(mcp.id.clone(), Value::Object(masked_map));
    }
    let hosts = crate::hosts::read_default_host_mcps(home, root);
    let native_names = scan::native_mcp_names(&hosts);
    Ok(json!({
        "library": library,
        "skill_statuses": skill_statuses,
        "configured_secret_keys": configured,
        "masked_keys": masked_keys,
        "native_mcp_names": native_names,
        "proposals": proposals,
    }))
}
