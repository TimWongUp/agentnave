//! Specialist skill references (`bots.json` v2, ADR-0153 Phase 3).
//!
//! Each skill entry pairs the user-selected skill library's absolute directory (`root`) with a
//! `/`-separated relative path ending in `SKILL.md` (`path`). Structural validation never touches
//! the filesystem so entries from another device or OS stay listable, preserved, and relinkable;
//! runtime inspection normalizes against the selected library root, verifies a readable regular
//! file, and rejects any symlink that escapes the library root.

use super::{absolute, is_windows_drive, trim};
use crate::preferences::general::text;
use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::fs;
use std::io::ErrorKind;
use std::path::{Component, Path, PathBuf};

pub(crate) const MAX_SKILLS: usize = 32;
pub(crate) const SKILL_FILENAME: &str = "SKILL.md";

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotSkillRef {
    pub root: String,
    pub path: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub(crate) struct SkillStatus {
    pub root: String,
    pub path: String,
    pub ok: bool,
    pub status: &'static str,
    pub resolved_path: Option<String>,
    pub reason: Option<String>,
}

/// Strip redundant trailing separators from a picked root while keeping filesystem roots
/// (`/`, `C:/`, `C:\`) intact.
pub(crate) fn clean_root_string(root: &str) -> String {
    let trimmed = trim(root);
    if trimmed == "/" {
        return "/".to_owned();
    }
    if is_windows_drive(trimmed) && trimmed.len() == 3 {
        return trimmed.to_owned();
    }
    let stripped = trimmed.trim_end_matches(['/', '\\']);
    if stripped.is_empty() {
        "/".to_owned()
    } else if stripped.len() == 2 && stripped.as_bytes()[1] == b':' {
        // Restore drive root separator (e.g. `C:\` or `C:/`).
        let sep = if trimmed.contains('\\') { '\\' } else { '/' };
        format!("{stripped}{sep}")
    } else {
        stripped.to_owned()
    }
}

fn root_dedup_key(root: &str) -> String {
    let cleaned = clean_root_string(root);
    if cfg!(any(target_os = "macos", windows)) {
        cleaned.to_lowercase()
    } else {
        cleaned
    }
}

pub(crate) fn validate_skill_root(root: &str) -> Result<(), String> {
    if root.is_empty() || trim(root) != root || root.contains(['\0', '\r', '\n']) {
        return Err(text(
            "技能库根目录须为非空绝对路径，首尾不能有空白字符",
            "Enter an absolute Skill library path without leading or trailing whitespace",
        )
        .into());
    }
    if !absolute(root) {
        return Err(text(
            "技能库根目录须为不含 `.` 或 `..` 的绝对路径",
            "Use an absolute Skill library path without `.` or `..` components",
        )
        .into());
    }
    Ok(())
}

pub(crate) fn validate_skill_path(path: &str) -> Result<(), String> {
    if path.is_empty() || trim(path) != path || path.contains(['\0', '\r', '\n']) {
        return Err(text(
            "技能路径须为非空相对路径",
            "Enter a nonempty relative Skill path",
        )
        .into());
    }
    if path.contains('\\') {
        return Err(text(
            "技能路径必须使用 `/` 分隔",
            "Use `/` to separate Skill path components",
        )
        .into());
    }
    if path.starts_with('/') || is_windows_drive(path) {
        return Err(text(
            "技能路径须相对于所选技能库根目录",
            "Use a Skill path relative to the selected library root",
        )
        .into());
    }
    let segments: Vec<&str> = path.split('/').collect();
    if segments.first().is_some_and(|first| first.contains(':')) {
        return Err(text(
            "技能路径不能包含盘符",
            "The Skill path cannot include a drive prefix",
        )
        .into());
    }
    if segments
        .iter()
        .any(|seg| seg.is_empty() || matches!(*seg, "." | ".."))
    {
        return Err(text(
            "技能路径不能包含空段、`.` 或 `..`",
            "The Skill path cannot contain empty components, `.` or `..`",
        )
        .into());
    }
    if segments.last().copied() != Some(SKILL_FILENAME) {
        return Err(text(
            "技能路径必须指向 SKILL.md 文件",
            "The Skill path must point to a SKILL.md file",
        )
        .into());
    }
    Ok(())
}

pub(crate) fn validate_skill_ref(skill: &BotSkillRef) -> Result<(), String> {
    validate_skill_root(&skill.root)?;
    validate_skill_path(&skill.path)?;
    Ok(())
}

pub(crate) fn validate_skills(bot_id: &str, skills: &[BotSkillRef]) -> Result<(), String> {
    if skills.len() > MAX_SKILLS {
        return Err(text(
            &format!("{bot_id}：最多可绑定 {MAX_SKILLS} 个技能"),
            &format!("{bot_id}: assign up to {MAX_SKILLS} Skills"),
        )
        .to_owned());
    }
    let mut seen = HashSet::new();
    for skill in skills {
        validate_skill_ref(skill).map_err(|err| format!("{bot_id}{}{err}", text("：", ": ")))?;
        let key = (root_dedup_key(&skill.root), skill.path.as_str());
        if !seen.insert(key) {
            return Err(text(
                &format!(
                    "{bot_id}：技能库 {} 中的技能 {} 重复",
                    skill.root, skill.path
                ),
                &format!("{bot_id}: duplicate Skill {} in {}", skill.path, skill.root),
            )
            .to_owned());
        }
    }
    Ok(())
}

fn is_foreign_os_root(root: &str) -> bool {
    (cfg!(unix) && is_windows_drive(root)) || (cfg!(windows) && root.starts_with('/'))
}

fn failed_status(
    skill: &BotSkillRef,
    status: &'static str,
    reason: impl Into<String>,
) -> SkillStatus {
    SkillStatus {
        root: skill.root.clone(),
        path: skill.path.clone(),
        ok: false,
        status,
        resolved_path: None,
        reason: Some(reason.into()),
    }
}

/// Inspect a skill reference against the local filesystem.
/// Never modifies the file or deletes missing references.
pub(crate) fn inspect_skill(skill: &BotSkillRef) -> SkillStatus {
    if let Err(err) = validate_skill_ref(skill) {
        return failed_status(skill, "invalid", err);
    }
    if is_foreign_os_root(&skill.root) {
        return failed_status(
            skill,
            "missing_root",
            text(
                "技能库目录来自其他系统，当前设备不可用，请重新关联",
                "This Skill library directory belongs to another system. Link it again on this device",
            ),
        );
    }
    let root_path = Path::new(&skill.root);
    let root_meta = match fs::metadata(root_path) {
        Ok(meta) if meta.is_dir() => meta,
        Ok(_) => {
            return failed_status(
                skill,
                "missing_root",
                text(
                    "技能库路径不是目录，请重新关联",
                    "The Skill library path is not a directory. Link it again",
                ),
            );
        }
        Err(_) => {
            return failed_status(
                skill,
                "missing_root",
                text(
                    "技能库目录不存在或暂不可用，请重新关联",
                    "The Skill library directory is missing or unavailable. Link it again",
                ),
            );
        }
    };
    let _ = root_meta;
    let canon_root = match fs::canonicalize(root_path) {
        Ok(path) => path,
        Err(err) => {
            return failed_status(
                skill,
                "missing_root",
                format!(
                    "{}{err}",
                    text(
                        "无法规范化技能库目录：",
                        "Cannot resolve the Skill library directory: "
                    )
                ),
            );
        }
    };

    let mut candidate = canon_root.clone();
    for seg in skill.path.split('/') {
        candidate.push(seg);
    }

    let link_meta = match fs::symlink_metadata(&candidate) {
        Ok(meta) => meta,
        Err(err) if err.kind() == ErrorKind::NotFound => {
            return failed_status(
                skill,
                "missing_file",
                text(
                    "技能库中找不到该 SKILL.md 文件，请重新关联或移除",
                    "SKILL.md was not found in the library. Relink or remove this Skill",
                ),
            );
        }
        Err(err) => {
            return failed_status(
                skill,
                "unreadable",
                format!(
                    "{}{err}",
                    text("无法访问 SKILL.md：", "Cannot access SKILL.md: ")
                ),
            );
        }
    };

    let canon_target = match fs::canonicalize(&candidate) {
        Ok(path) => path,
        Err(err) if err.kind() == ErrorKind::NotFound && link_meta.is_symlink() => {
            return failed_status(
                skill,
                "missing_file",
                text(
                    "SKILL.md 符号链接指向的目标不存在",
                    "The SKILL.md symlink points to a missing file",
                ),
            );
        }
        Err(err) => {
            return failed_status(
                skill,
                "unreadable",
                format!(
                    "{}{err}",
                    text("无法解析 SKILL.md：", "Cannot resolve SKILL.md: ")
                ),
            );
        }
    };

    if !canon_target.starts_with(&canon_root) {
        return failed_status(
            skill,
            "escaped",
            text(
                "SKILL.md 或其路径中的符号链接超出所选技能库根目录，已拒绝",
                "SKILL.md or a symlink in its path leads outside the selected Skill library",
            ),
        );
    }

    let target_meta = match fs::metadata(&canon_target) {
        Ok(meta) => meta,
        Err(err) => {
            return failed_status(
                skill,
                "unreadable",
                format!(
                    "{}{err}",
                    text(
                        "无法读取 SKILL.md 元数据：",
                        "Cannot read SKILL.md metadata: "
                    )
                ),
            );
        }
    };
    if !target_meta.is_file() {
        return failed_status(
            skill,
            "invalid",
            text("目标路径不是普通文件", "The target is not a regular file"),
        );
    }

    if let Err(err) = fs::File::open(&canon_target) {
        return failed_status(
            skill,
            "unreadable",
            format!(
                "{}{err}",
                text("SKILL.md 不可读：", "Cannot read SKILL.md: ")
            ),
        );
    }

    SkillStatus {
        root: skill.root.clone(),
        path: skill.path.clone(),
        ok: true,
        status: "ok",
        resolved_path: Some(super::picker::strip_verbatim_prefix(
            &canon_target.display().to_string(),
        )),
        reason: None,
    }
}

/// Convert a user-picked file path inside `root` into a validated `SkillStatus`.
pub(crate) fn skill_from_picked_file(root: &str, picked: &Path) -> Result<SkillStatus, String> {
    let cleaned_root = clean_root_string(root);
    validate_skill_root(&cleaned_root)?;
    let root_path = Path::new(&cleaned_root);
    let root_meta = fs::metadata(root_path).map_err(|_| {
        text(
            "所选技能库目录不存在或无法访问",
            "The selected Skill library directory is missing or inaccessible",
        )
        .to_owned()
    })?;
    if !root_meta.is_dir() {
        return Err(text(
            "所选技能库路径不是目录",
            "The selected Skill library path is not a directory",
        )
        .into());
    }
    let canon_root = fs::canonicalize(root_path).map_err(|err| {
        format!(
            "{}{err}",
            text(
                "无法规范化技能库目录：",
                "Cannot resolve the Skill library directory: "
            )
        )
    })?;

    let canon_picked = fs::canonicalize(picked).map_err(|err| {
        text(
            &format!("无法解析所选文件 {}：{err}", picked.display()),
            &format!(
                "Cannot resolve the selected file {}: {err}",
                picked.display()
            ),
        )
        .to_owned()
    })?;
    if !canon_picked.starts_with(&canon_root) {
        return Err(text(
            &format!(
                "文件 `{}` 不在所选技能库目录内（或通过链接越界）",
                picked.display()
            ),
            &format!(
                "File `{}` is outside the selected Skill library or links outside it",
                picked.display()
            ),
        )
        .to_owned());
    }

    let rel = canon_picked.strip_prefix(&canon_root).map_err(|_| {
        text(
            "无法计算技能库内相对路径",
            "Cannot determine the path relative to the Skill library",
        )
        .to_owned()
    })?;
    let mut parts: Vec<String> = Vec::new();
    for comp in rel.components() {
        match comp {
            Component::Normal(part) => {
                let s = part.to_str().ok_or_else(|| {
                    text(
                        "技能路径包含无效 UTF-8 字符",
                        "The Skill path contains invalid UTF-8",
                    )
                    .to_owned()
                })?;
                if s.contains('/') || s.contains('\\') {
                    return Err(text(
                        "技能路径包含非法分隔符",
                        "The Skill path contains an invalid separator",
                    )
                    .into());
                }
                parts.push(s.to_owned());
            }
            _ => {
                return Err(text(
                    "技能路径必须为库内普通相对路径",
                    "Use a relative path within the Skill library",
                )
                .into());
            }
        }
    }
    let rel_path = parts.join("/");
    if parts.last().map(String::as_str) != Some(SKILL_FILENAME) {
        return Err(text(
            &format!(
                "只能选择 `{SKILL_FILENAME}` 文件（已跳过 `{}`）",
                picked
                    .file_name()
                    .map(|n| n.to_string_lossy())
                    .unwrap_or_default()
            ),
            &format!(
                "Only `{SKILL_FILENAME}` files can be selected (skipped `{}`)",
                picked
                    .file_name()
                    .map(|n| n.to_string_lossy())
                    .unwrap_or_default()
            ),
        )
        .to_owned());
    }
    let skill_ref = BotSkillRef {
        root: cleaned_root,
        path: rel_path,
    };
    validate_skill_ref(&skill_ref)?;
    let status = inspect_skill(&skill_ref);
    if !status.ok {
        return Err(status.reason.unwrap_or_else(|| {
            text(
                "所选 SKILL.md 不可用",
                "The selected SKILL.md is unavailable",
            )
            .into()
        }));
    }
    Ok(status)
}

pub(crate) fn validate_picked_root(picked: &Path) -> Result<String, String> {
    let raw = picked.to_str().ok_or_else(|| {
        text(
            "技能库目录路径包含无效 UTF-8 字符",
            "The Skill library path contains invalid UTF-8",
        )
        .to_owned()
    })?;
    let cleaned = clean_root_string(&super::picker::strip_verbatim_prefix(raw));
    validate_skill_root(&cleaned)?;
    let meta = fs::metadata(Path::new(&cleaned)).map_err(|_| {
        text(
            "所选技能库目录不存在或无法访问",
            "The selected Skill library directory is missing or inaccessible",
        )
        .to_owned()
    })?;
    if !meta.is_dir() {
        return Err(text("所选路径不是目录", "The selected path is not a directory").into());
    }
    Ok(cleaned)
}

pub(crate) fn canonical_root_dir(root: &str) -> Result<PathBuf, String> {
    let cleaned = clean_root_string(root);
    validate_skill_root(&cleaned)?;
    let path = Path::new(&cleaned);
    let meta = fs::metadata(path).map_err(|_| {
        text(
            "技能库目录不存在或无法访问",
            "The Skill library directory is missing or inaccessible",
        )
        .to_owned()
    })?;
    if !meta.is_dir() {
        return Err(text(
            "技能库路径不是目录",
            "The Skill library path is not a directory",
        )
        .into());
    }
    fs::canonicalize(path).map_err(|err| {
        format!(
            "{}{err}",
            text(
                "无法规范化技能库目录：",
                "Cannot resolve the Skill library directory: "
            )
        )
    })
}
