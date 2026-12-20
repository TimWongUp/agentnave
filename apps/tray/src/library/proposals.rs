//! Atomic Agent proposal confirmation & rejection (`library-proposals/<id>.json`).

use super::{
    LibraryProposal, read_json, read_keys, read_library, read_library_sha, root_key, save_keys,
    save_library, validate_keys, validate_library, validate_proposal,
};
use crate::bots::{self, BotSkillRef};
use serde_json::{Value, json};
use std::fs;
use std::path::{Path, PathBuf};

fn safe_proposal_path(root: &Path, id: &str) -> Result<PathBuf, (u16, String)> {
    if !crate::data_files::valid_id(id) {
        return Err((400, "缺少有效提议 ID".to_owned()));
    }
    let dir = root.join("library-proposals");
    let dir_meta = fs::symlink_metadata(&dir).map_err(|_| (404, "提议不存在".to_owned()))?;
    if !dir_meta.is_dir() || dir_meta.file_type().is_symlink() {
        return Err((409, "提议目录不是普通目录".to_owned()));
    }
    let path = dir.join(format!("{id}.json"));
    let meta = fs::symlink_metadata(&path).map_err(|_| (404, "提议不存在".to_owned()))?;
    if !meta.is_file() || meta.file_type().is_symlink() {
        return Err((409, "提议文件不是普通文件".to_owned()));
    }
    Ok(path)
}

pub(crate) fn confirm_proposal(root: &Path, payload: &Value) -> Result<Value, (u16, String)> {
    let Some(id) = payload.get("id").and_then(Value::as_str) else {
        return Err((400, "缺少有效提议 ID".to_owned()));
    };
    let path = safe_proposal_path(root, id)?;
    let proposal: LibraryProposal =
        read_json(&path).map_err(|_| (400, "提议文件格式错误".to_owned()))?;
    validate_proposal(&proposal).map_err(|e| (400, e))?;

    let current_sha = read_library_sha(root).map_err(|e| (409, e))?;
    if current_sha != proposal.base_sha256 {
        return Err((
            409,
            "库配置已变化，请拒绝此提议并让主助手重新生成".to_owned(),
        ));
    }

    let touches_bot_skills = proposal
        .bot_assignments
        .iter()
        .any(|a| !a.add_skills.is_empty() || !a.remove_skills.is_empty());
    if touches_bot_skills
        && let Some(msg) = crate::update::guard::blocking_message(root)
            .or_else(|| bots::roots::blocking_message(root))
    {
        return Err((409, msg));
    }

    let mut library = read_library(root).map_err(|e| (409, e))?;
    for skill in &proposal.skills {
        if let Some(existing) = library.skills.iter_mut().find(|s| s.id == skill.id) {
            *existing = skill.clone();
        } else {
            library.skills.push(skill.clone());
        }
    }
    for mcp in &proposal.mcps {
        if let Some(existing) = library.mcps.iter_mut().find(|m| m.id == mcp.id) {
            *existing = mcp.clone();
        } else {
            library.mcps.push(mcp.clone());
        }
    }

    let mut bots_file_opt = if !proposal.bot_assignments.is_empty() {
        Some(bots::store::read_bots(root).map_err(|e| (e.status, e.message))?)
    } else {
        None
    };

    for assignment in &proposal.bot_assignments {
        let bots_file = bots_file_opt
            .as_mut()
            .expect("bots_file loaded when assignments non-empty");
        let Some(bot) = bots_file
            .bots
            .iter_mut()
            .find(|b| b.id == assignment.bot && b.id != bots::STEWARD_BOT_ID)
        else {
            return Err((404, format!("提议包含不存在的员工：{}", assignment.bot)));
        };
        for skill_id in &assignment.remove_skills {
            if let Some(target_skill) = library.skills.iter().find(|s| s.id == *skill_id) {
                let target_key = root_key(&target_skill.root);
                bot.skills.retain(|existing| {
                    !(root_key(&existing.root) == target_key && existing.path == target_skill.path)
                });
            }
        }
        for skill_id in &assignment.add_skills {
            let Some(skill) = library.skills.iter().find(|s| s.id == *skill_id) else {
                return Err((400, format!("提议包含不存在的技能：{skill_id}")));
            };
            let target_key = root_key(&skill.root);
            let already = bot
                .skills
                .iter()
                .any(|s| root_key(&s.root) == target_key && s.path == skill.path);
            if !already {
                bot.skills.push(BotSkillRef {
                    root: skill.root.clone(),
                    path: skill.path.clone(),
                });
            }
        }
        if touches_bot_skills {
            bots::skills::validate_skills(&bot.id, &bot.skills).map_err(|e| (400, e))?;
        }

        let current = library.bot_mcps.entry(bot.id.clone()).or_default();
        for mcp_id in &assignment.remove_mcps {
            current.retain(|v| v != mcp_id);
        }
        for mcp_id in &assignment.add_mcps {
            if !library.mcps.iter().any(|m| m.id == *mcp_id) {
                return Err((400, format!("提议包含不存在的 MCP：{mcp_id}")));
            }
            if !current.contains(mcp_id) {
                current.push(mcp_id.clone());
            }
        }
        if current.is_empty() {
            library.bot_mcps.remove(&bot.id);
        }
    }

    let mut keys_to_save = None;
    if let Some(secret_values) = payload.get("secret_values").and_then(Value::as_object)
        && !secret_values.is_empty()
        && !crate::PREVIEW
    {
        let mut keys = read_keys(root).map_err(|e| (409, e))?;
        for (mcp_id, entries) in secret_values {
            let Some(mcp) = library.mcps.iter().find(|m| m.id == *mcp_id) else {
                return Err((400, "提议包含未知 MCP 密钥".to_owned()));
            };
            let Some(entries_obj) = entries.as_object() else {
                return Err((400, "密钥格式错误".to_owned()));
            };
            let target = keys.mcps.entry(mcp.id.clone()).or_default();
            for (k, v) in entries_obj {
                if !mcp.secret_env_keys.contains(k) {
                    return Err((400, "提议包含未声明的密钥键".to_owned()));
                }
                if let Some(secret) = v.as_str().filter(|s| !s.is_empty()) {
                    target.insert(k.clone(), secret.to_owned());
                }
            }
            if target.is_empty() {
                keys.mcps.remove(&mcp.id);
            }
        }
        validate_keys(&keys).map_err(|e| (400, e))?;
        keys_to_save = Some(keys);
    }

    // Validate all mutations in memory BEFORE writing any file to disk.
    validate_library(&library).map_err(|e| (400, e))?;

    save_library(root, &library).map_err(|e| (409, e))?;
    if let Some(keys) = keys_to_save {
        save_keys(root, &keys).map_err(|e| (409, e))?;
    }
    if touches_bot_skills && let Some(bots_file) = bots_file_opt {
        bots::store::save_bots_doc(root, &bots_file).map_err(|e| (e.status, e.message))?;
    }
    fs::remove_file(&path).map_err(|_| (409, "已应用改动，但无法删除提议文件".to_owned()))?;

    Ok(json!({ "ok": true, "library": library }))
}

pub(crate) fn reject_proposal(root: &Path, payload: &Value) -> Result<Value, (u16, String)> {
    let Some(id) = payload.get("id").and_then(Value::as_str) else {
        return Err((400, "缺少有效提议 ID".to_owned()));
    };
    let path = safe_proposal_path(root, id)?;
    fs::remove_file(&path).map_err(|_| (409, "无法拒绝提议".to_owned()))?;
    Ok(json!({ "ok": true }))
}
