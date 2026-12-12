//! One start-up pass that moves pre-ADR-0152 Bot homes to their fixed place.
//!
//! A Bot whose `bots.json` entry still names its own `dir` gets that folder moved to
//! `~/.agentnave-bots/<id>` when the old folder is a plain directory and the new place is free;
//! the `dir` is then dropped from the file. Anything else keeps the `dir` as it is and is logged,
//! so nothing is lost and the next start tries again. The old `_shared/` stays untouched.

use super::store::{self, StoreError};
use std::fs;
use std::path::Path;

/// What happened to one Bot's legacy `dir`.
#[derive(Debug, PartialEq, Eq)]
pub(crate) enum Outcome {
    Moved,
    /// Kept `dir`: the reason is logged.
    Kept(String),
}

/// Move every legacy Bot home and write the file back when any moved. Returns each Bot that had
/// a legacy `dir` with its outcome.
pub(crate) fn legacy_dirs(root: &Path, home: &Path) -> Result<Vec<(String, Outcome)>, StoreError> {
    let _guard = store::writing();
    let mut file = store::read_bots(root)?;
    let bots_root = store::default_bots_root_in(home);
    let mut outcomes = Vec::new();
    for bot in &mut file.bots {
        let Some(old) = bot.legacy_dir.clone() else {
            continue;
        };
        let outcome = move_home(Path::new(&old), &store::bot_home(&bots_root, &bot.id));
        if outcome == Outcome::Moved {
            bot.legacy_dir = None;
        }
        outcomes.push((bot.id.clone(), outcome));
    }
    if outcomes
        .iter()
        .any(|(_, outcome)| *outcome == Outcome::Moved)
    {
        store::save_bots_doc(root, &file)?;
    }
    Ok(outcomes)
}

fn move_home(old: &Path, new: &Path) -> Outcome {
    if !old.is_absolute() || !store::plain_dir(old) {
        return Outcome::Kept(format!("旧目录 {} 不存在或不是普通目录", old.display()));
    }
    // The pre-ADR-0152 default already was `~/.agentnave-bots/<id>`: only the `dir` goes.
    if store::dirs_same(old, new) {
        return Outcome::Moved;
    }
    if fs::symlink_metadata(new).is_ok() {
        return Outcome::Kept(format!("新位置 {} 已存在", new.display()));
    }
    if let Some(parent) = new.parent()
        && let Err(error) = crate::data_files::create_private_dir(parent)
    {
        return Outcome::Kept(format!("无法创建 {}：{error}", parent.display()));
    }
    match fs::rename(old, new) {
        Ok(()) => Outcome::Moved,
        Err(error) => Outcome::Kept(format!(
            "无法把 {} 移到 {}：{error}",
            old.display(),
            new.display()
        )),
    }
}

/// The start-up entry: logs every Bot whose legacy `dir` stays.
pub(crate) fn run(root: &Path, home: &Path) {
    match legacy_dirs(root, home) {
        Ok(outcomes) => {
            for (id, outcome) in outcomes {
                if let Outcome::Kept(reason) = outcome {
                    eprintln!("Bot `{id}` 的旧目录未迁移，保留 dir：{reason}");
                }
            }
        }
        Err(error) => eprintln!("无法迁移旧 Bot 目录：{}", error.message),
    }
}
