//! Specialist Skill and local stdio MCP library (ADR-0162).

use crate::bots::{self, BotSkillRef};
use crate::data_files::write_atomic;
use crate::private_keys::write_private_json;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::HashSet;
use std::fs;
use std::path::Path;

const MAX_SKILLS: usize = 256;
const MAX_MCPS: usize = 128;
const MAX_ASSIGNMENTS: usize = 32;
const RESERVED_MCP_IDS: [&str; 3] = ["agentnave", "agentnave-lib", "agn"];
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
    pub env: std::collections::BTreeMap<String, String>,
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
    pub bot_mcps: std::collections::BTreeMap<String, Vec<String>>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct LibraryKeysFile {
    pub version: u8,
    #[serde(default)]
    pub mcps: std::collections::BTreeMap<String, std::collections::BTreeMap<String, String>>,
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
}

fn valid_id(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= ID_MAX
        && value.bytes().enumerate().all(|(idx, byte)| {
            byte.is_ascii_lowercase()
                || byte.is_ascii_digit()
                || (idx > 0 && matches!(byte, b'_' | b'-'))
        })
}

fn valid_env_key(value: &str) -> bool {
    !value.is_empty() && !value.contains(['=', '\0', '\r', '\n'])
}

fn valid_absolute(value: &str) -> bool {
    bots::absolute(value) && !value.contains(['\r', '\n'])
}

fn valid_text(value: &str, max: usize, nonblank: bool) -> bool {
    value.chars().count() <= max && (!nonblank || !value.trim().is_empty())
}

fn valid_skill(skill: &LibrarySkill) -> Result<(), String> {
    if !valid_id(&skill.id)
        || !valid_text(&skill.name, 120, true)
        || !valid_text(&skill.description, 500, false)
    {
        return Err("invalid skill metadata".into());
    }
    let reference = BotSkillRef {
        root: skill.root.clone(),
        path: skill.path.clone(),
    };
    bots::skills::validate_skill_ref(&reference)
}

fn command_self_invokes(command: &str, args: &[String]) -> bool {
    let tokens: Vec<&str> = command
        .split_whitespace()
        .chain(args.iter().map(String::as_str))
        .collect();
    let base = Path::new(command)
        .file_name()
        .and_then(|x| x.to_str())
        .unwrap_or(command)
        .to_ascii_lowercase();
    if matches!(
        base.as_str(),
        "agentnave" | "agentnave-mcp" | "agentnave.exe" | "agentnave-mcp.exe"
    ) {
        return true;
    }
    tokens.windows(2).any(|pair| {
        (matches!(pair[0], "-m" | "--module")
            && (pair[1] == "agentnave" || pair[1].starts_with("agentnave.")))
            || (matches!(pair[0], "run" | "exec")
                && matches!(
                    pair[1],
                    "agentnave" | "agentnave-mcp" | "agentnave.exe" | "agentnave-mcp.exe"
                ))
    })
}

fn valid_mcp(mcp: &LibraryMcp) -> Result<(), String> {
    if !valid_id(&mcp.id)
        || RESERVED_MCP_IDS.contains(&mcp.id.as_str())
        || !valid_text(&mcp.name, 120, true)
        || !valid_text(&mcp.description, 500, false)
        || !valid_text(&mcp.command, 4096, true)
        || mcp.command.contains(['\0', '\r', '\n'])
        || command_self_invokes(&mcp.command, &mcp.args)
    {
        return Err("invalid MCP metadata or self-invoking command".into());
    }
    if mcp.args.iter().any(|arg| arg.contains('\0'))
        || mcp
            .env
            .iter()
            .any(|(key, value)| !valid_env_key(key) || value.contains('\0'))
    {
        return Err("invalid MCP argument or environment value".into());
    }
    let mut secrets = HashSet::new();
    for key in &mcp.secret_env_keys {
        if !valid_env_key(key) || !secrets.insert(key) || mcp.env.contains_key(key) {
            return Err("invalid or overlapping MCP secret environment key".into());
        }
    }
    if let Some(cwd) = &mcp.cwd
        && (!valid_absolute(cwd)
            || cwd
                .split(['/', '\\'])
                .any(|part| matches!(part, "." | "..")))
    {
        return Err("invalid MCP cwd".into());
    }
    if let Some(host) = &mcp.source_host
        && !valid_text(host, 64, true)
    {
        return Err("invalid MCP source host".into());
    }
    Ok(())
}

pub(crate) fn validate_library(file: &LibraryFile) -> Result<(), String> {
    if file.version != 1 || file.skills.len() > MAX_SKILLS || file.mcps.len() > MAX_MCPS {
        return Err("invalid library version or count".into());
    }
    let mut skill_ids = HashSet::new();
    let mut skill_paths = HashSet::new();
    for skill in &file.skills {
        valid_skill(skill)?;
        if !skill_ids.insert(skill.id.clone())
            || !skill_paths.insert((root_key(&skill.root), skill.path.clone()))
        {
            return Err("duplicate skill id or root/path".into());
        }
    }
    let mut mcp_ids = HashSet::new();
    for mcp in &file.mcps {
        valid_mcp(mcp)?;
        if !mcp_ids.insert(mcp.id.clone()) {
            return Err("duplicate MCP id".into());
        }
    }
    for (bot, ids) in &file.bot_mcps {
        if bot == bots::STEWARD_BOT_ID
            || !valid_id(bot)
            || ids.len() > MAX_ASSIGNMENTS
            || ids.iter().collect::<HashSet<_>>().len() != ids.len()
            || ids.iter().any(|id| !mcp_ids.contains(id))
        {
            return Err("invalid bot MCP assignment".into());
        }
    }
    Ok(())
}

pub(crate) fn validate_keys(file: &LibraryKeysFile) -> Result<(), String> {
    if file.version != 1 {
        return Err("invalid library keys version".into());
    }
    for (id, values) in &file.mcps {
        if !valid_id(id)
            || RESERVED_MCP_IDS.contains(&id.as_str())
            || values
                .iter()
                .any(|(key, value)| !valid_env_key(key) || value.is_empty() || value.contains('\0'))
        {
            return Err("invalid library key metadata".into());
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
                || !proposal.base_sha256.bytes().all(|b| b.is_ascii_hexdigit())))
    {
        return Err("invalid proposal metadata".into());
    }
    if proposal.skills.is_empty() && proposal.mcps.is_empty() && proposal.bot_assignments.is_empty()
    {
        return Err("proposal must contain a change".into());
    }
    let mut skills = HashSet::new();
    let mut skill_paths = HashSet::new();
    for skill in &proposal.skills {
        valid_skill(skill)?;
        if !skills.insert(skill.id.clone())
            || !skill_paths.insert((root_key(&skill.root), skill.path.clone()))
        {
            return Err("duplicate proposal skill".into());
        }
    }
    let mut mcps = HashSet::new();
    for mcp in &proposal.mcps {
        valid_mcp(mcp)?;
        if !mcps.insert(mcp.id.clone()) {
            return Err("duplicate proposal MCP".into());
        }
    }
    let mut bots = HashSet::new();
    for assignment in &proposal.bot_assignments {
        if !valid_id(&assignment.bot)
            || assignment.bot == bots::STEWARD_BOT_ID
            || !bots.insert(assignment.bot.clone())
            || assignment.add_skills.is_empty()
                && assignment.remove_skills.is_empty()
                && assignment.add_mcps.is_empty()
                && assignment.remove_mcps.is_empty()
        {
            return Err("invalid or empty bot assignment".into());
        }
    }
    Ok(())
}

fn root_key(root: &str) -> String {
    let mut value = root.trim_end_matches(['/', '\\']).to_owned();
    if cfg!(any(target_os = "macos", windows)) {
        value.make_ascii_lowercase();
    }
    value
}

fn read_json<T: for<'de> Deserialize<'de>>(path: &Path) -> Result<T, String> {
    let meta = fs::symlink_metadata(path).map_err(|_| "文件不存在".to_owned())?;
    if !meta.is_file() || meta.file_type().is_symlink() {
        return Err("文件必须是普通文件".into());
    }
    let data = fs::read(path).map_err(|_| "无法读取库文件".to_owned())?;
    serde_json::from_slice(&data).map_err(|_| "库文件格式错误".into())
}

pub(crate) fn read_library(root: &Path) -> Result<LibraryFile, String> {
    let path = root.join("library.json");
    if !path.exists() {
        return Ok(LibraryFile {
            version: 1,
            skills: vec![],
            mcps: vec![],
            bot_mcps: Default::default(),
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
            mcps: Default::default(),
        });
    }
    let path = root.join("library-keys.json");
    if !path.exists() {
        return Ok(LibraryKeysFile {
            version: 1,
            mcps: Default::default(),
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
        &serde_json::to_value(file).map_err(|_| "无法编码库文件")?,
    )
}

pub(crate) fn save_keys(root: &Path, file: &LibraryKeysFile) -> Result<(), String> {
    if crate::PREVIEW {
        return Err("预览版不保存 MCP 密钥".into());
    }
    validate_keys(file)?;
    write_private_json(
        root,
        "library-keys.json",
        &serde_json::to_value(file).map_err(|_| "无法编码密钥文件")?,
    )
}

pub(crate) fn pending_proposals(root: &Path) -> Vec<Value> {
    let directory = root.join("library-proposals");
    let Ok(entries) = fs::read_dir(directory) else {
        return Vec::new();
    };
    entries
        .filter_map(Result::ok)
        .filter(|entry| entry.path().extension().is_some_and(|ext| ext == "json"))
        .filter_map(|entry| {
            let proposal: LibraryProposal = read_json(&entry.path()).ok()?;
            validate_proposal(&proposal).ok()?;
            Some(json!({
                "id": proposal.id,
                "created_at": proposal.created_at,
                "source_host": proposal.source_host,
                "summary": proposal.summary,
                "skills": proposal.skills,
                "mcps": proposal.mcps,
                "bot_assignments": proposal.bot_assignments,
            }))
        })
        .collect()
}

pub(crate) fn snapshot(root: &Path) -> Result<Value, String> {
    let library = read_library(root)?;
    let keys = read_keys(root)?;
    let proposals = pending_proposals(root);
    let configured: serde_json::Map<String, Value> = library
        .mcps
        .iter()
        .map(|mcp| {
            let names = keys
                .mcps
                .get(&mcp.id)
                .map(|values| values.keys().cloned().map(Value::String).collect())
                .unwrap_or_else(Vec::new);
            (mcp.id.clone(), Value::Array(names))
        })
        .collect();
    Ok(
        json!({ "library": library, "configured_secret_keys": configured, "proposals": proposals, "skill_statuses": [], "native_mcp_names": [], "masked_keys": {} }),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    fn fixture(name: &str) -> Value {
        let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../../tests/fixtures/app-files/library")
            .join(name);
        serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
    }

    #[test]
    fn golden_library_fixtures_match_python_contract() {
        for name in ["valid-library.json", "valid-empty-library.json"] {
            let file: LibraryFile = serde_json::from_value(fixture(name)).unwrap();
            assert!(validate_library(&file).is_ok(), "{name}");
        }
        for name in [
            "invalid-duplicate-skill-path.json",
            "invalid-reserved-mcp.json",
            "invalid-self-mcp.json",
            "invalid-self-mcp-args.json",
            "invalid-secret-overlap.json",
        ] {
            let file: LibraryFile = serde_json::from_value(fixture(name)).unwrap();
            assert!(validate_library(&file).is_err(), "{name}");
        }
    }
}
