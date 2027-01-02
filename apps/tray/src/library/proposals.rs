//! Atomic Agent proposal confirmation & rejection (`library-proposals/<id>.json`).

use super::{
    LibraryProposal, ProposalNewBot, read_keys, read_library, read_library_sha, read_regular_bytes,
    root_key, save_keys, save_library, sha256_hex, valid_id, validate_keys, validate_library,
    validate_proposal,
};
use crate::bots::{self, BotSkillRef, store::UpgradeQuiescence};
use crate::preferences::general::text;
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use std::sync::MutexGuard;

fn safe_proposal_path(root: &Path, id: &str) -> Result<PathBuf, (u16, String)> {
    if !valid_id(id) {
        return Err((
            400,
            text("缺少有效提议 ID", "A valid proposal ID is required").to_owned(),
        ));
    }
    let dir = root.join("library-proposals");
    let dir_meta = fs::symlink_metadata(&dir)
        .map_err(|_| (404, text("提议不存在", "Proposal not found").to_owned()))?;
    if !dir_meta.is_dir() || dir_meta.file_type().is_symlink() {
        return Err((
            409,
            text(
                "提议目录不是普通目录",
                "The proposal directory is not a regular directory",
            )
            .to_owned(),
        ));
    }
    let path = dir.join(format!("{id}.json"));
    let meta = fs::symlink_metadata(&path)
        .map_err(|_| (404, text("提议不存在", "Proposal not found").to_owned()))?;
    if !meta.is_file() || meta.file_type().is_symlink() {
        return Err((
            409,
            text(
                "提议文件不是普通文件",
                "The proposal file is not a regular file",
            )
            .to_owned(),
        ));
    }
    Ok(path)
}

fn snapshot_checked(path: &Path, label: &str) -> Result<Option<Vec<u8>>, (u16, String)> {
    match fs::symlink_metadata(path) {
        Err(err) if err.kind() == ErrorKind::NotFound => Ok(None),
        Err(_) => Err((409, format!("{}{label}", text("无法读取 ", "Cannot read ")))),
        Ok(meta) if !meta.is_file() || meta.file_type().is_symlink() => Err((
            409,
            text(
                &format!("{label} 必须是普通文件"),
                &format!("{label} must be a regular file"),
            )
            .to_owned(),
        )),
        Ok(_) => fs::read(path)
            .map(Some)
            .map_err(|_| (409, format!("{}{label}", text("无法读取 ", "Cannot read ")))),
    }
}

fn restore_snapshot(path: &Path, previous: Option<&[u8]>) {
    match previous {
        Some(bytes) => {
            let Some(parent) = path.parent() else {
                return;
            };
            if let Ok(meta) = fs::symlink_metadata(path)
                && (!meta.is_file() || meta.file_type().is_symlink())
            {
                return;
            }
            if let Ok(mut tmp) = tempfile::NamedTempFile::new_in(parent) {
                use std::io::Write;
                if tmp.write_all(bytes).is_ok() && tmp.as_file().sync_all().is_ok() {
                    let _ = tmp.persist(path);
                }
            }
        }
        None => {
            if fs::symlink_metadata(path).is_ok_and(|m| m.is_file() && !m.file_type().is_symlink())
            {
                let _ = fs::remove_file(path);
            }
        }
    }
}

/// Pre-verified recovery plan for one new specialist's home directory, built under
/// `bots::store::writing()` before any file is written. Every entry is proven recoverable:
/// any escaping symlink, non-directory home, non-regular PERSONA.md, or unreadable existing
/// PERSONA.md aborts confirmation during preflight before touching disk.
#[derive(Debug, PartialEq, Eq)]
enum PlannedHome {
    /// Directory did not exist before; remove only if this confirmation actually entered
    /// `prepare_home` after confirming the directory did not exist.
    NewDir(PathBuf),
    /// Plain directory existed before; restore or remove only a plain PERSONA.md if mutated.
    ExistingDir {
        dir: PathBuf,
        previous_persona: Option<Vec<u8>>,
    },
}

/// Batch preflight recovery plan for all `new_bots`, built before any write begins.
struct NewBotPlan {
    home: PathBuf,
    bots_root: PathBuf,
    homes: Vec<PlannedHome>,
}

/// The specialists whose directories this confirmation actually touched; rollback reverts only
/// `..attempted` so failed pre-write checks or unattempted bots never touch unrelated files.
struct CreatedBots {
    bots_path: PathBuf,
    previous: Option<Vec<u8>>,
    plan: NewBotPlan,
    attempted: usize,
}

impl CreatedBots {
    fn undo(&self) {
        restore_snapshot(&self.bots_path, self.previous.as_deref());
        for home in &self.plan.homes[..self.attempted] {
            match home {
                PlannedHome::NewDir(dir)
                    if bots::store::check_no_escaping_symlinks(
                        dir,
                        &self.plan.home,
                        &self.plan.bots_root,
                    )
                    .is_ok()
                        && bots::store::plain_dir(dir) =>
                {
                    let _ = fs::remove_dir_all(dir);
                }
                PlannedHome::ExistingDir {
                    dir,
                    previous_persona,
                } if bots::store::check_no_escaping_symlinks(
                    dir,
                    &self.plan.home,
                    &self.plan.bots_root,
                )
                .is_ok()
                    && bots::store::plain_dir(dir) =>
                {
                    let persona = dir.join(bots::PERSONA_FILENAME);
                    if let Some(bytes) = previous_persona
                        && fs::symlink_metadata(&persona)
                            .is_ok_and(|m| m.is_file() && !m.file_type().is_symlink())
                        && fs::read(&persona).ok().as_deref() == Some(bytes.as_slice())
                    {
                        continue;
                    }
                    restore_snapshot(&persona, previous_persona.as_deref());
                }
                _ => {}
            }
        }
    }
}

fn plan_one_home(
    home: &Path,
    bots_root: &Path,
    bot: &ProposalNewBot,
) -> Result<PlannedHome, (u16, String)> {
    let dir = bots::store::bot_home(bots_root, &bot.id);
    bots::store::check_no_escaping_symlinks(&dir, home, bots_root)
        .map_err(|err| (400, format!("{}{}{err}", bot.name, text("：", ": "))))?;
    match fs::symlink_metadata(&dir) {
        Err(err) if err.kind() == ErrorKind::NotFound => Ok(PlannedHome::NewDir(dir)),
        Err(err) => Err((
            409,
            text(
                &format!("{}：无法检查员工目录：{err}", bot.name),
                &format!(
                    "{}: cannot inspect the Specialist directory: {err}",
                    bot.name
                ),
            )
            .to_owned(),
        )),
        Ok(meta) if meta.is_dir() && !meta.file_type().is_symlink() => {
            let persona = dir.join(bots::PERSONA_FILENAME);
            match fs::symlink_metadata(&persona) {
                Err(err) if err.kind() == ErrorKind::NotFound => Ok(PlannedHome::ExistingDir {
                    dir,
                    previous_persona: None,
                }),
                Err(err) => Err((
                    409,
                    text(
                        &format!("{}：无法检查旧人设文件：{err}", bot.name),
                        &format!(
                            "{}: cannot inspect the previous persona file: {err}",
                            bot.name
                        ),
                    )
                    .to_owned(),
                )),
                Ok(pm) if !pm.is_file() || pm.file_type().is_symlink() => Err((
                    400,
                    text(
                        &format!("{}：人设文件不能是符号链接或目录", bot.name),
                        &format!(
                            "{}: the persona file cannot be a symlink or directory",
                            bot.name
                        ),
                    )
                    .to_owned(),
                )),
                Ok(_) => {
                    let bytes = fs::read(&persona).map_err(|err| {
                        (
                            409,
                            text(
                                &format!(
                                    "{}：无法读取旧人设文件，已拒绝本次确认：{err}",
                                    bot.name
                                ),
                                &format!(
                                    "{}: approval blocked because the previous persona file could not be read: {err}",
                                    bot.name
                                ),
                            ).to_owned(),
                        )
                    })?;
                    Ok(PlannedHome::ExistingDir {
                        dir,
                        previous_persona: Some(bytes),
                    })
                }
            }
        }
        Ok(_) => Err((
            400,
            text(
                &format!("{}：Bot 目录不能是符号链接或非目录", bot.name),
                &format!(
                    "{}: the Specialist directory must be a regular directory, not a symlink",
                    bot.name
                ),
            )
            .to_owned(),
        )),
    }
}

/// Preflights every new specialist's home directory under `bots::store::writing()` before any
/// write starts. Never follows symlinks and rejects any target whose prior state cannot be
/// safely captured for rollback (such as an unreadable existing `PERSONA.md`).
fn plan_new_bot_homes(
    home: &Path,
    bots_root: &Path,
    new_bots: &[ProposalNewBot],
) -> Result<NewBotPlan, (u16, String)> {
    let mut homes = Vec::with_capacity(new_bots.len());
    for bot in new_bots {
        homes.push(plan_one_home(home, bots_root, bot)?);
    }
    Ok(NewBotPlan {
        home: home.to_path_buf(),
        bots_root: bots_root.to_path_buf(),
        homes,
    })
}

/// Saves each new specialist the way the settings page does, re-checking each target against its
/// preflight plan before mutating it and rolling back only directories actually entered.
#[allow(clippy::too_many_arguments)]
fn create_bots_with<FHook>(
    root: &Path,
    home: &Path,
    new_bots: &[ProposalNewBot],
    plan: NewBotPlan,
    skills: &BTreeMap<String, Vec<BotSkillRef>>,
    quiescence: Option<&UpgradeQuiescence<'_>>,
    bots_guard: &MutexGuard<'static, ()>,
    mut before_bot: FHook,
) -> Result<CreatedBots, (u16, String)>
where
    FHook: FnMut(usize),
{
    let bots_path = root.join("bots.json");
    let previous = snapshot_checked(&bots_path, "bots.json")?;
    let mut created = CreatedBots {
        previous,
        bots_path,
        plan,
        attempted: 0,
    };
    for (idx, bot) in new_bots.iter().enumerate() {
        before_bot(idx);
        let current = match plan_one_home(&created.plan.home, &created.plan.bots_root, bot) {
            Ok(state) => state,
            Err(err) => {
                created.undo();
                return Err(err);
            }
        };
        if current != created.plan.homes[idx] {
            created.undo();
            return Err((
                409,
                text(
                    &format!(
                        "{}：员工目录在确认期间发生变化，已撤回本次确认",
                        bot.name
                    ),
                    &format!(
                        "{}: the Specialist directory changed during approval. Approval was rolled back",
                        bot.name
                    ),
                ).to_owned(),
            ));
        }
        let mut touched_home = false;
        let saved = bots::store::save_bot_locked(
            root,
            home,
            &json!({
                "id": bot.id,
                "name": bot.name,
                "description": bot.description,
                "persona_text": bot.persona,
                "provider": bot.provider,
                "account": bot.account,
                "model": bot.model,
                "effort": bot.effort,
                "fast": bot.fast,
                "fallbacks": bot.fallbacks,
                "skills": skills.get(&bot.id).cloned().unwrap_or_default(),
            }),
            quiescence,
            bots_guard,
            Some(&mut touched_home),
        );
        if touched_home {
            created.attempted = idx + 1;
        }
        if let Err(err) = saved {
            created.undo();
            return Err((
                err.status,
                format!("{}{}{}", bot.name, text("：", ": "), err.message),
            ));
        }
    }
    Ok(created)
}

pub(crate) fn confirm_proposal(
    root: &Path,
    home: &Path,
    payload: &Value,
    quiescence: Option<&UpgradeQuiescence<'_>>,
) -> Result<Value, (u16, String)> {
    confirm_proposal_with(root, home, payload, quiescence, save_keys, save_library)
}

pub(super) fn confirm_proposal_with<FKeys, FLib>(
    root: &Path,
    home: &Path,
    payload: &Value,
    quiescence: Option<&UpgradeQuiescence<'_>>,
    write_keys: FKeys,
    write_lib: FLib,
) -> Result<Value, (u16, String)>
where
    FKeys: FnOnce(&Path, &super::LibraryKeysFile) -> Result<(), String>,
    FLib: FnOnce(&Path, &super::LibraryFile) -> Result<(), String>,
{
    confirm_proposal_tx(
        root,
        home,
        payload,
        quiescence,
        write_keys,
        write_lib,
        |p| fs::remove_file(p),
    )
}

pub(super) fn confirm_proposal_tx<FKeys, FLib, FRemove>(
    root: &Path,
    home: &Path,
    payload: &Value,
    quiescence: Option<&UpgradeQuiescence<'_>>,
    write_keys: FKeys,
    write_lib: FLib,
    remove_proposal: FRemove,
) -> Result<Value, (u16, String)>
where
    FKeys: FnOnce(&Path, &super::LibraryKeysFile) -> Result<(), String>,
    FLib: FnOnce(&Path, &super::LibraryFile) -> Result<(), String>,
    FRemove: FnOnce(&Path) -> std::io::Result<()>,
{
    confirm_proposal_tx_hooked(
        root,
        home,
        payload,
        quiescence,
        write_keys,
        write_lib,
        remove_proposal,
        |_| {},
    )
}

#[allow(clippy::too_many_arguments)]
pub(super) fn confirm_proposal_tx_hooked<FKeys, FLib, FRemove, FHook>(
    root: &Path,
    home: &Path,
    payload: &Value,
    quiescence: Option<&UpgradeQuiescence<'_>>,
    write_keys: FKeys,
    write_lib: FLib,
    remove_proposal: FRemove,
    before_bot: FHook,
) -> Result<Value, (u16, String)>
where
    FKeys: FnOnce(&Path, &super::LibraryKeysFile) -> Result<(), String>,
    FLib: FnOnce(&Path, &super::LibraryFile) -> Result<(), String>,
    FRemove: FnOnce(&Path) -> std::io::Result<()>,
    FHook: FnMut(usize),
{
    let Some(id) = payload.get("id").and_then(Value::as_str) else {
        return Err((
            400,
            text("缺少有效提议 ID", "A valid proposal ID is required").to_owned(),
        ));
    };
    let Some(expected_proposal_sha) = payload
        .get("proposal_sha256")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
    else {
        return Err((
            400,
            text(
                "缺少提议校验摘要，请刷新后重新核对",
                "Missing proposal digest. Refresh and review the proposal again",
            )
            .to_owned(),
        ));
    };
    let bots_guard = bots::store::writing();
    let path = safe_proposal_path(root, id)?;
    let raw_proposal = read_regular_bytes(&path).map_err(|_| {
        (
            400,
            text("提议文件无法读取", "Cannot read the proposal file").to_owned(),
        )
    })?;
    if sha256_hex(&raw_proposal) != expected_proposal_sha {
        return Err((
            409,
            text(
                "提议内容已变化，请刷新后重新核对",
                "The proposal changed. Refresh and review it again",
            )
            .to_owned(),
        ));
    }
    let proposal: LibraryProposal = serde_json::from_slice(&raw_proposal).map_err(|_| {
        (
            400,
            text("提议文件格式错误", "Invalid proposal file format").to_owned(),
        )
    })?;
    if proposal.id != id {
        return Err((
            400,
            text(
                "提议 ID 与文件名不一致",
                "The proposal ID does not match the filename",
            )
            .to_owned(),
        ));
    }
    validate_proposal(&proposal).map_err(|e| (400, e))?;

    let current_sha = read_library_sha(root).map_err(|e| (409, e))?;
    if current_sha != proposal.base_sha256 {
        return Err((409, text(
            "库配置已变化，请拒绝此提议并让主管重新生成",
            "The library settings changed. Reject this proposal and ask the Supervisor to generate a new one",
        ).to_owned()));
    }

    // The skills of the specialists this proposal creates; saved with them, not onto `bots.json`.
    let mut new_skills: BTreeMap<String, Vec<BotSkillRef>> = proposal
        .new_bots
        .iter()
        .map(|bot| (bot.id.clone(), Vec::new()))
        .collect();
    let touches_bot_skills = proposal.bot_assignments.iter().any(|a| {
        !new_skills.contains_key(&a.bot)
            && (!a.add_skills.is_empty() || !a.remove_skills.is_empty())
    });
    if (touches_bot_skills || !proposal.new_bots.is_empty())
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
    let mut new_mcp_ids = std::collections::HashSet::new();
    for mcp in &proposal.mcps {
        if let Some(existing) = library.mcps.iter_mut().find(|m| m.id == mcp.id) {
            *existing = mcp.clone();
        } else {
            new_mcp_ids.insert(mcp.id.clone());
            library.mcps.push(mcp.clone());
        }
    }

    let mut bots_file_opt = if !proposal.bot_assignments.is_empty() || !proposal.new_bots.is_empty()
    {
        Some(bots::store::read_bots(root).map_err(|e| (e.status, e.message))?)
    } else {
        None
    };

    if !proposal.new_bots.is_empty()
        && let Some(file) = &bots_file_opt
    {
        // Moving an older file's folders over cannot be undone if a later write fails.
        if file.version < bots::roots::BOTS_VERSION && !file.bots.is_empty() {
            return Err((
                409,
                text(
                    "员工文件还是旧版格式，请先在「专业员工」页保存一次任意员工，再同意此提议",
                    "The Specialist file uses an older format. Save any Specialist on the Specialists page before approving this proposal",
                )
                    .to_owned(),
            ));
        }
        if let Some(bot) = proposal
            .new_bots
            .iter()
            .find(|bot| file.bots.iter().any(|b| b.id == bot.id))
        {
            return Err((
                409,
                text(
                    &format!("标识 `{}` 已被其他员工使用", bot.id),
                    &format!("ID `{}` is already in use by another Specialist", bot.id),
                )
                .to_owned(),
            ));
        }
    }

    for assignment in &proposal.bot_assignments {
        let bots_file = bots_file_opt
            .as_mut()
            .expect("bots_file loaded when assignments non-empty");
        let is_new = new_skills.contains_key(&assignment.bot);
        if !is_new && bots_file.version < 2 && !assignment.add_skills.is_empty() {
            return Err((
                400,
                text(
                    "当前 bots.json 为旧版格式（v1），请先在「专业员工」页保存一次员工以升级格式",
                    "bots.json uses the old v1 format. Save a Specialist on the Specialists page to upgrade it",
                )
                    .to_owned(),
            ));
        }
        let Some(bot_skills) = new_skills.get_mut(&assignment.bot).or_else(|| {
            bots_file
                .bots
                .iter_mut()
                .find(|b| b.id == assignment.bot && b.id != bots::STEWARD_BOT_ID)
                .map(|b| &mut b.skills)
        }) else {
            return Err((
                404,
                format!(
                    "{}{}",
                    text(
                        "提议包含不存在的员工：",
                        "Proposal refers to an unknown Specialist: "
                    ),
                    assignment.bot
                ),
            ));
        };
        for skill_id in &assignment.remove_skills {
            if let Some(target_skill) = library.skills.iter().find(|s| s.id == *skill_id) {
                let target_key = root_key(&target_skill.root);
                bot_skills.retain(|existing| {
                    !(root_key(&existing.root) == target_key && existing.path == target_skill.path)
                });
            }
        }
        for skill_id in &assignment.add_skills {
            let Some(skill) = library.skills.iter().find(|s| s.id == *skill_id) else {
                return Err((
                    400,
                    format!(
                        "{}{skill_id}",
                        text(
                            "提议包含不存在的技能：",
                            "Proposal refers to an unknown Skill: "
                        )
                    ),
                ));
            };
            let target_key = root_key(&skill.root);
            let already = bot_skills
                .iter()
                .any(|s| root_key(&s.root) == target_key && s.path == skill.path);
            if !already {
                bot_skills.push(BotSkillRef {
                    root: skill.root.clone(),
                    path: skill.path.clone(),
                });
            }
        }
        if is_new || touches_bot_skills {
            bots::skills::validate_skills(&assignment.bot, bot_skills).map_err(|e| (400, e))?;
        }

        let current = library.bot_mcps.entry(assignment.bot.clone()).or_default();
        for mcp_id in &assignment.remove_mcps {
            current.retain(|v| v != mcp_id);
        }
        for mcp_id in &assignment.add_mcps {
            if !library.mcps.iter().any(|m| m.id == *mcp_id) {
                return Err((
                    400,
                    format!(
                        "{}{mcp_id}",
                        text(
                            "提议包含不存在的 MCP：",
                            "Proposal refers to an unknown MCP server: "
                        )
                    ),
                ));
            }
            if !current.contains(mcp_id) {
                current.push(mcp_id.clone());
            }
        }
        if current.is_empty() {
            library.bot_mcps.remove(&assignment.bot);
        }
    }

    let mut keys_to_save = None;
    let secret_values = payload.get("secret_values").and_then(Value::as_object);
    let has_secret_values = secret_values.is_some_and(|v| !v.is_empty());
    if !crate::PREVIEW && (has_secret_values || !new_mcp_ids.is_empty()) {
        let mut keys = read_keys(root).map_err(|e| (409, e))?;
        let mut keys_dirty = false;
        for mcp_id in &new_mcp_ids {
            if keys.mcps.remove(mcp_id).is_some() {
                keys_dirty = true;
            }
        }
        if let Some(secret_values) = secret_values
            && !secret_values.is_empty()
        {
            for (mcp_id, entries) in secret_values {
                let Some(mcp) = library.mcps.iter().find(|m| m.id == *mcp_id) else {
                    return Err((
                        400,
                        text(
                            "提议包含未知 MCP 密钥",
                            "The proposal contains an unknown MCP secret",
                        )
                        .to_owned(),
                    ));
                };
                let Some(entries_obj) = entries.as_object() else {
                    return Err((
                        400,
                        text("密钥格式错误", "Invalid secret format").to_owned(),
                    ));
                };
                let target = keys.mcps.entry(mcp.id.clone()).or_default();
                for (k, v) in entries_obj {
                    if !mcp.secret_env_keys.contains(k) {
                        return Err((
                            400,
                            text(
                                "提议包含未声明的密钥键",
                                "The proposal contains an undeclared secret key",
                            )
                            .to_owned(),
                        ));
                    }
                    if let Some(secret) = v.as_str().filter(|s| !s.is_empty()) {
                        target.insert(k.clone(), secret.to_owned());
                    }
                }
                if target.is_empty() {
                    keys.mcps.remove(&mcp.id);
                }
            }
            keys_dirty = true;
        }
        if keys_dirty {
            validate_keys(&keys).map_err(|e| (400, e))?;
            keys_to_save = Some(keys);
        }
    }

    // Validate ALL target documents in memory BEFORE writing any file to disk.
    validate_library(&library).map_err(|e| (400, e))?;
    if touches_bot_skills && let Some(bots_file) = bots_file_opt.as_ref() {
        let encoded = serde_json::to_string(bots_file).map_err(|_| {
            (
                500,
                text("无法编码 bots.json", "Cannot encode bots.json").to_owned(),
            )
        })?;
        bots::validate(&encoded).map_err(|e| (400, e))?;
    }

    let seat_picks: Vec<(&str, &str)> = proposal
        .new_bots
        .iter()
        .flat_map(|bot| {
            std::iter::once((bot.provider.as_str(), bot.model.as_str())).chain(
                bot.fallbacks
                    .iter()
                    .filter_map(|fb| Some((fb["provider"].as_str()?, fb["model"].as_str()?))),
            )
        })
        .collect();

    let keys_path = root.join("library-keys.json");
    let bots_path = root.join("bots.json");
    let library_path = root.join("library.json");
    let prev_keys = if keys_to_save.is_some() {
        snapshot_checked(&keys_path, "library-keys.json")?
    } else {
        None
    };
    let prev_bots = if touches_bot_skills || !proposal.new_bots.is_empty() {
        snapshot_checked(&bots_path, "bots.json")?
    } else {
        None
    };
    let prev_library = snapshot_checked(&library_path, "library.json")?;

    let new_bot_plan = if proposal.new_bots.is_empty() {
        None
    } else {
        let bots_root = bots_file_opt
            .as_ref()
            .expect("bots_file loaded when new_bots non-empty")
            .bots_root(home);
        Some(plan_new_bot_homes(home, &bots_root, &proposal.new_bots)?)
    };

    let members_tx = crate::members::begin_seat_models(root, &seat_picks)?;
    let members_document = members_tx.as_ref().and_then(|tx| tx.document.clone());

    let mut wrote_keys = false;
    let mut wrote_bots = false;
    let mut created: Option<CreatedBots> = None;

    let rollback =
        |wrote_library: bool, created: Option<&CreatedBots>, wrote_bots: bool, wrote_keys: bool| {
            if wrote_library {
                restore_snapshot(&library_path, prev_library.as_deref());
            }
            if let Some(created) = created {
                created.undo();
            }
            if wrote_bots {
                restore_snapshot(&bots_path, prev_bots.as_deref());
            }
            if wrote_keys {
                restore_snapshot(&keys_path, prev_keys.as_deref());
            }
            if let Some(tx) = &members_tx {
                tx.rollback();
            }
        };

    if let Some(keys) = keys_to_save {
        if let Err(err) = write_keys(root, &keys) {
            rollback(false, None, false, false);
            return Err((409, err));
        }
        wrote_keys = true;
    }
    if touches_bot_skills && let Some(bots_file) = bots_file_opt {
        if let Err(err) = bots::store::save_bots_doc(root, &bots_file) {
            rollback(false, None, false, wrote_keys);
            return Err((err.status, err.message));
        }
        wrote_bots = true;
    }
    // After the edits of other specialists: creating one reads the file again.
    if let Some(plan) = new_bot_plan {
        match create_bots_with(
            root,
            home,
            &proposal.new_bots,
            plan,
            &new_skills,
            quiescence,
            &bots_guard,
            before_bot,
        ) {
            Ok(done) => created = Some(done),
            Err(err) => {
                rollback(false, None, wrote_bots, wrote_keys);
                return Err(err);
            }
        }
    }
    // Commit library.json last (its SHA-256 is the proposal commit anchor).
    if let Err(err) = write_lib(root, &library) {
        rollback(false, created.as_ref(), wrote_bots, wrote_keys);
        return Err((409, err));
    }
    if remove_proposal(&path).is_err() {
        rollback(true, created.as_ref(), wrote_bots, wrote_keys);
        return Err((
            409,
            text(
                "无法删除提议文件，已撤回本次确认的全部改动",
                "Cannot delete the proposal file. All changes from this approval were rolled back",
            )
            .to_owned(),
        ));
    }

    let mut result = json!({ "ok": true, "library": library });
    if let Some(doc) = members_document {
        result["members_document"] = doc;
    }
    Ok(result)
}

pub(crate) fn reject_proposal(root: &Path, payload: &Value) -> Result<Value, (u16, String)> {
    let Some(id) = payload.get("id").and_then(Value::as_str) else {
        return Err((
            400,
            text("缺少有效提议 ID", "A valid proposal ID is required").to_owned(),
        ));
    };
    let path = safe_proposal_path(root, id)?;
    fs::remove_file(&path).map_err(|_| {
        (
            409,
            text("无法拒绝提议", "Cannot reject the proposal").to_owned(),
        )
    })?;
    Ok(json!({ "ok": true }))
}
