//! Explicit deletion and interrupted-release recovery for isolated directories.

use crate::preferences::general::text;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::{Value, json};

use super::git::{GitRunner, WORKTREES_DIR_NAME, never_checked_out, parse_worktrees, ref_exists};
use super::inspect::{
    STATUS_ARGS, check_hidden_index_flags, inspect_record, verify_managed_branch_ref,
    verify_repo_identity, verify_repo_identity_with_base, verify_worktree_container,
    verify_worktree_root,
};
use super::leases::{
    acquire_repo_lock, has_active_leases, is_link, remove_lease_dir_locked, same_dir,
};
use super::state::{foreign_link_valid, nested_repositories, remove_tree, worktree_link_valid};
use super::store::{Record, WorktreeStore, now_iso};

const REPO_LOCK_TIMEOUT: Duration = Duration::from_secs(10);

fn outcome(id: &str, status: &str, reason: &str) -> Value {
    json!({"id": id, "status": status, "reason": reason, "message": reason})
}

fn constant_time_eq(a: &str, b: &str) -> bool {
    let (a, b) = (a.as_bytes(), b.as_bytes());
    if a.len() != b.len() {
        return false;
    }
    a.iter()
        .zip(b.iter())
        .fold(0u8, |acc, (x, y)| acc | (x ^ y))
        == 0
}

fn remove_managed_branch(
    git: &GitRunner,
    record: &Record,
    main_root: &Path,
    expected_oid: &str,
) -> Result<Option<String>, String> {
    verify_managed_branch_ref(record)?;
    if !ref_exists(git, main_root, &record.branch_ref)? {
        return Ok(None);
    }
    let remaining = parse_worktrees(
        &git.run(
            main_root,
            &["worktree", "list", "--porcelain", "-z"],
            &[0],
            &[],
        )?
        .stdout,
    );
    if remaining
        .iter()
        .any(|w| w.branch_ref.as_deref() == Some(record.branch_ref.as_str()))
    {
        return Err(text(
            "受管分支仍在另一个 worktree 中检出",
            "The managed branch is still checked out in another worktree",
        )
        .to_owned());
    }
    let target = format!("{}^{{commit}}", record.branch_ref);
    let current = String::from_utf8_lossy(
        git.run(
            main_root,
            &["rev-parse", "--verify", "--end-of-options", &target],
            &[0],
            &[],
        )?
        .stdout
        .trim_ascii(),
    )
    .into_owned();
    if current != expected_oid {
        let short = &current[..current.len().min(12)];
        return Ok(Some(
            text(
                &format!(
                    "受管分支 {} 已保留：检查后分支移动到了 {short}，因此未删除。",
                    record.branch()
                ),
                &format!(
                    "Managed branch {} was kept because it moved to {short} after inspection.",
                    record.branch()
                ),
            )
            .to_owned(),
        ));
    }
    git.run(
        main_root,
        &[
            "update-ref",
            "--no-deref",
            "-d",
            &record.branch_ref,
            expected_oid,
        ],
        &[0],
        &[],
    )?;
    Ok(None)
}

/// Remove the registered git worktree of `record` after checking it still sits on the managed
/// branch at `expected_oid`; a path that is no worktree is never deleted recursively. Without
/// `force` git refuses when source files appeared after the last check (ADR-0092); ignored
/// files go either way.
pub(super) fn remove_registered_worktree(
    git: &GitRunner,
    record: &Record,
    main_root: &Path,
    expected_oid: &str,
    force: bool,
) -> Result<(), String> {
    let wt_path = PathBuf::from(&record.worktree_path);
    if !wt_path.exists() && !is_link(&wt_path) {
        git.run(main_root, &["worktree", "prune"], &[0], &[])?;
    }
    let worktrees = parse_worktrees(
        &git.run(
            main_root,
            &["worktree", "list", "--porcelain", "-z"],
            &[0],
            &[],
        )?
        .stdout,
    );
    let matches: Vec<_> = worktrees
        .iter()
        .filter(|w| {
            (w.path.exists() && wt_path.exists() && same_dir(&w.path, &wt_path))
                || fs::canonicalize(&w.path).ok() == fs::canonicalize(&wt_path).ok()
                    && fs::canonicalize(&wt_path).is_ok()
        })
        .collect();
    if let Some(entry) = matches.first() {
        if entry.branch_ref.as_deref() != Some(record.branch_ref.as_str())
            || entry.head_oid.as_deref() != Some(expected_oid)
        {
            return Err(text(
                "删除过程中 worktree 的分支或 HEAD 发生变化",
                "The worktree branch or HEAD changed during deletion",
            )
            .to_owned());
        }
        if is_link(&wt_path) || is_link(&main_root.join(WORKTREES_DIR_NAME)) {
            return Err(format!(
                "{}{}",
                text(
                    "删除前发现不安全链接：",
                    "Unsafe link found before deletion: "
                ),
                wt_path.display()
            ));
        }
        let wt_str = wt_path.to_string_lossy();
        let mut args = vec!["worktree", "remove"];
        if force {
            args.push("--force");
        }
        args.extend(["--", wt_str.as_ref()]);
        git.run_filters_from(main_root, &args, &[0], &[wt_path.as_path()])?;
    } else if wt_path.exists() || is_link(&wt_path) {
        return Err(text(
            &format!(
                "路径 {} 仍存在但未在 Git worktree 中登记，拒绝递归删除",
                wt_path.display()
            ),
            &format!(
                "Refusing to recursively delete {} because it exists but is not registered as a Git worktree",
                wt_path.display()
            ),
        ).to_owned());
    }
    Ok(())
}

fn complete_deletion_locked(
    git: &GitRunner,
    store: &WorktreeStore,
    record: &Record,
    main_root: &Path,
    common_dir: &Path,
    expected_oid: &str,
    remove_orphan: bool,
) -> Result<Option<String>, String> {
    if has_active_leases(common_dir, &record.id)? {
        return Err(text(
            "存在活跃租约，不能完成删除",
            "Cannot finish deletion while a lease is active",
        )
        .to_owned());
    }
    let wt_path = PathBuf::from(&record.worktree_path);
    verify_worktree_container(&wt_path, main_root, &record.id)?;
    if remove_orphan && (wt_path.exists() || is_link(&wt_path)) {
        remove_tree(&wt_path, &main_root.join(WORKTREES_DIR_NAME))?;
        git.run(main_root, &["worktree", "prune"], &[0], &[])?;
    } else {
        remove_registered_worktree(git, record, main_root, expected_oid, true)?;
    }
    store.update_phase(&record.id, "removing_branch", &now_iso())?;
    let note = remove_managed_branch(git, record, main_root, expected_oid)?;
    store.delete(&record.id, "deleting")?;
    remove_lease_dir_locked(common_dir, &record.id)?;
    Ok(note)
}

/// Take the worktree of a ready directory away and keep its managed branch and registry row
/// as `collapsed`; the service rebuilds it in place on resume (ADR-0115). Runs under the
/// repository lock after the caller verified the directory is clean and `snap` is current.
pub(super) fn collapse_locked(
    git: &GitRunner,
    store: &WorktreeStore,
    record: &Record,
    main_root: &Path,
    common_dir: &Path,
    expected_oid: &str,
) -> Result<(), String> {
    if has_active_leases(common_dir, &record.id)? {
        return Err(text(
            "存在活跃租约，不能收起",
            "Cannot collapse the directory while a lease is active",
        )
        .to_owned());
    }
    verify_worktree_container(&PathBuf::from(&record.worktree_path), main_root, &record.id)?;
    remove_registered_worktree(git, record, main_root, expected_oid, false)?;
    if !store.mark_collapsed(&record.id, &now_iso())? {
        return Err(text(
            "隔离目录状态已变化，登记未能改为已收起",
            "The Isolated directory changed and could not be marked as collapsed",
        )
        .to_owned());
    }
    Ok(())
}

/// Remove a verified, clean directory together with its managed branch and registry row, for
/// the automatic cleanup. The worktree goes first without force, as in a collapse, so a source
/// file written after the last check makes git refuse and the directory stays `ready`; only
/// then is the collapsed row deleted with its branch.
pub(super) fn remove_whole_locked(
    git: &GitRunner,
    store: &WorktreeStore,
    record: &Record,
    main_root: &Path,
    common_dir: &Path,
    head_oid: &str,
) -> Result<(), String> {
    collapse_locked(git, store, record, main_root, common_dir, head_oid)?;
    let attention = |detail: &str| {
        let _ = store.mark_attention(&record.id, "deleting", "delete_failed", detail, &now_iso());
        detail.to_owned()
    };
    match store.mark_deleting(
        &record.id,
        "removing_worktree",
        head_oid,
        &now_iso(),
        "collapsed",
    ) {
        Ok(true) => {}
        Ok(false) => {
            return Err(text(
                "隔离目录状态已变化，已收起但未删除分支",
                "The Isolated directory changed. It was collapsed, but the branch was kept",
            )
            .to_owned());
        }
        Err(e) => return Err(e),
    }
    complete_deletion_locked(git, store, record, main_root, common_dir, head_oid, false)
        .map(|_| ())
        .map_err(|e| attention(&e))
}

fn verify_rollback_worktree(
    git: &GitRunner,
    record: &Record,
    main_root: &Path,
    common_dir: &Path,
    wt_path: &Path,
    expected_head: &str,
) -> Result<(), String> {
    verify_worktree_container(wt_path, main_root, &record.id)?;
    if !wt_path.exists() && !is_link(wt_path) {
        git.run(main_root, &["worktree", "prune"], &[0], &[])?;
    }
    let worktrees = parse_worktrees(
        &git.run(
            main_root,
            &["worktree", "list", "--porcelain", "-z"],
            &[0],
            &[],
        )?
        .stdout,
    );
    let matches: Vec<_> = worktrees
        .iter()
        .filter(|w| w.path.exists() && wt_path.exists() && same_dir(&w.path, wt_path))
        .collect();
    if let Some(entry) = matches.first() {
        if entry.branch_ref.as_deref() != Some(record.branch_ref.as_str())
            || entry.head_oid.as_deref() != Some(expected_head)
        {
            return Err(text(
                "未完成的 worktree 分支或 HEAD 已偏离起点",
                "The unfinished worktree's branch or HEAD moved from its starting point",
            )
            .to_owned());
        }
        if wt_path.is_dir() {
            let linked = if record.worktree_git_dir.is_some() {
                worktree_link_valid(wt_path, record.worktree_git_dir.as_deref(), common_dir)
            } else {
                foreign_link_valid(wt_path)
            };
            if !linked {
                return Err(text(
                    "未完成的目录不是有效的 git worktree",
                    "The unfinished directory is not a valid Git worktree",
                )
                .to_owned());
            }
            verify_worktree_root(git, wt_path)?;
            if never_checked_out(git, wt_path)? {
                let has_other = fs::read_dir(wt_path)
                    .map_err(|e| e.to_string())?
                    .flatten()
                    .any(|e| e.file_name() != ".git");
                if has_other {
                    return Err(text(
                        "未检出的 worktree 目录里已有额外文件",
                        "The worktree directory contains extra files before checkout",
                    )
                    .to_owned());
                }
            } else {
                check_hidden_index_flags(git, wt_path)?;
                let status_raw = git.run(wt_path, STATUS_ARGS, &[0], &[])?.stdout;
                if !status_raw.is_empty() {
                    return Err(text(
                        "未完成的 worktree 包含未提交的源码改动",
                        "The unfinished worktree contains uncommitted source changes",
                    )
                    .to_owned());
                }
                let nested = nested_repositories(git, wt_path, &status_raw)?;
                if !nested.repos.is_empty() {
                    return Err(text(
                        &format!(
                            "未完成的 worktree 包含嵌套仓库（{}）",
                            nested.repos.join("、")
                        ),
                        &format!(
                            "The unfinished worktree contains nested repositories ({})",
                            nested.repos.join(", ")
                        ),
                    )
                    .to_owned());
                }
                if nested.truncated {
                    return Err(
                        text(
                            "未完成的 worktree 目录条目过多，无法确认是否包含嵌套仓库",
                            "The unfinished worktree has too many entries to check for nested repositories",
                        ).to_owned()
                    );
                }
            }
        } else if wt_path.exists() {
            return Err(text(
                &format!("路径 {} 不是目录", wt_path.display()),
                &format!("Path {} is not a directory", wt_path.display()),
            )
            .to_owned());
        }
        let wt_str = wt_path.to_string_lossy();
        git.run(
            main_root,
            &["worktree", "remove", "--force", "--", wt_str.as_ref()],
            &[0],
            &[],
        )?;
    } else if wt_path.exists() {
        return Err(text(
            &format!("路径 {} 存在未登记目录", wt_path.display()),
            &format!("An unregistered directory exists at {}", wt_path.display()),
        )
        .to_owned());
    }
    Ok(())
}

fn rollback_rebuilding_collapsed_locked(
    git: &GitRunner,
    store: &WorktreeStore,
    record: &Record,
) -> Value {
    let attempt = || -> Result<(), String> {
        verify_managed_branch_ref(record)?;
        let (main_root, common_dir) = verify_repo_identity_with_base(git, record, false)?;
        if has_active_leases(&common_dir, &record.id)? {
            return Err(text(
                "未完成重建的隔离目录仍有活跃租约",
                "The partially rebuilt Isolated directory still has active leases",
            )
            .to_owned());
        }
        let wt_path = PathBuf::from(&record.worktree_path);
        if is_link(&wt_path) {
            return Err(format!(
                "{}{}",
                text("存在不安全链接：", "Unsafe link found: "),
                wt_path.display()
            ));
        }
        let tip = if ref_exists(git, &main_root, &record.branch_ref)? {
            let target = format!("{}^{{commit}}", record.branch_ref);
            String::from_utf8_lossy(
                git.run(
                    &main_root,
                    &["rev-parse", "--verify", "--end-of-options", &target],
                    &[0],
                    &[("GIT_OPTIONAL_LOCKS", "0")],
                )?
                .stdout
                .trim_ascii(),
            )
            .into_owned()
        } else {
            String::new()
        };
        verify_rollback_worktree(git, record, &main_root, &common_dir, &wt_path, &tip)?;
        store.revert_creating_to_collapsed(&record.id, &now_iso(), "creating")?;
        remove_lease_dir_locked(&common_dir, &record.id)?;
        Ok(())
    };
    match attempt() {
        Ok(()) => json!({
            "id": record.id,
            "status": "collapsed",
            "message": text("已回滚未完成的重建，恢复为已收起状态并保留受管分支", "The incomplete rebuild was rolled back. The directory is collapsed again and the managed branch was kept"),
        }),
        Err(detail) => {
            let _ = store.mark_attention(
                &record.id,
                "creating",
                "rebuilding_rollback_failed",
                &detail,
                &now_iso(),
            );
            outcome(&record.id, "needs_attention", &detail)
        }
    }
}

fn rollback_creating_locked(git: &GitRunner, store: &WorktreeStore, record: &Record) -> Value {
    if record.is_rebuilding_collapsed() {
        return rollback_rebuilding_collapsed_locked(git, store, record);
    }
    let attempt = || -> Result<(), String> {
        verify_managed_branch_ref(record)?;
        let (main_root, common_dir) = verify_repo_identity(git, record)?;
        if has_active_leases(&common_dir, &record.id)? {
            return Err(text(
                "未完成创建的隔离目录仍有活跃租约",
                "The partially created Isolated directory still has active leases",
            )
            .to_owned());
        }
        let wt_path = PathBuf::from(&record.worktree_path);
        if is_link(&wt_path) {
            return Err(format!(
                "{}{}",
                text("存在不安全链接：", "Unsafe link found: "),
                wt_path.display()
            ));
        }
        verify_rollback_worktree(
            git,
            record,
            &main_root,
            &common_dir,
            &wt_path,
            &record.base_oid,
        )?;
        if ref_exists(git, &main_root, &record.branch_ref)? {
            let remaining = parse_worktrees(
                &git.run(
                    &main_root,
                    &["worktree", "list", "--porcelain", "-z"],
                    &[0],
                    &[],
                )?
                .stdout,
            );
            if remaining
                .iter()
                .any(|w| w.branch_ref.as_deref() == Some(record.branch_ref.as_str()))
            {
                return Err(text(
                    "受管分支仍在另一个 worktree 中检出",
                    "The managed branch is still checked out in another worktree",
                )
                .to_owned());
            }
            git.run(
                &main_root,
                &[
                    "update-ref",
                    "--no-deref",
                    "-d",
                    &record.branch_ref,
                    &record.base_oid,
                ],
                &[0],
                &[],
            )?;
        }
        store.delete(&record.id, "creating")?;
        remove_lease_dir_locked(&common_dir, &record.id)?;
        Ok(())
    };
    match attempt() {
        Ok(()) => {
            json!({"id": record.id, "status": "deleted", "message": text("已删除隔离目录", "Isolated directory deleted")})
        }
        Err(detail) => {
            let _ = store.mark_attention(
                &record.id,
                "creating",
                "rollback_failed",
                &detail,
                &now_iso(),
            );
            outcome(&record.id, "needs_attention", &detail)
        }
    }
}

pub(super) fn with_locked_record(
    root: &Path,
    isolation_id: &str,
    workspace_id: &str,
    op: impl FnOnce(&GitRunner, &WorktreeStore, &Record) -> Value,
) -> Value {
    let store = WorktreeStore::new(root);
    let initial = match store.get(isolation_id) {
        Ok(Some(rec)) if rec.workspace_id == workspace_id => rec,
        Ok(_) => {
            return outcome(
                isolation_id,
                "not_found",
                text(
                    "隔离目录已不存在",
                    "The Isolated directory no longer exists",
                ),
            );
        }
        Err(e) => return outcome(isolation_id, "blocked", &e),
    };
    let common_dir = PathBuf::from(&initial.repo_common_dir);
    if is_link(&common_dir) || !common_dir.is_dir() {
        return outcome(
            isolation_id,
            "blocked",
            &format!(
                "{}{}",
                text("Git 公共目录不可用：", "Git common directory unavailable: "),
                common_dir.display()
            ),
        );
    }
    let _lock = match acquire_repo_lock(&common_dir, REPO_LOCK_TIMEOUT) {
        Ok(lock) => lock,
        Err(e) => return outcome(isolation_id, "blocked", &e),
    };
    let record = match store.get(isolation_id) {
        Ok(Some(rec)) if rec.workspace_id == workspace_id => rec,
        Ok(_) => {
            return outcome(
                isolation_id,
                "not_found",
                text(
                    "隔离目录已不存在",
                    "The Isolated directory no longer exists",
                ),
            );
        }
        Err(e) => return outcome(isolation_id, "blocked", &e),
    };
    match has_active_leases(&common_dir, isolation_id) {
        Ok(true) => {
            return outcome(
                isolation_id,
                "in_use",
                text(
                    "隔离目录正在被任务使用，不能删除",
                    "Cannot delete the Isolated directory while a task is using it",
                ),
            );
        }
        Ok(false) => {}
        Err(e) => return outcome(isolation_id, "blocked", &e),
    }
    let git = match GitRunner::new() {
        Ok(git) => git,
        Err(e) => return outcome(isolation_id, "blocked", &e),
    };
    op(&git, &store, &record)
}

/// Inspect an isolated directory under `repo_lock`, persist its confirmation digest, and return
/// details for the confirmation dialog.
pub(crate) fn inspect(root: &Path, isolation_id: &str, workspace_id: &str) -> Value {
    inspect_with_gh(
        root,
        isolation_id,
        workspace_id,
        &crate::git_pr::gh::GhClient::system(),
    )
}

pub(crate) fn inspect_with_gh(
    root: &Path,
    isolation_id: &str,
    workspace_id: &str,
    gh: &crate::git_pr::gh::GhClient,
) -> Value {
    with_locked_record(root, isolation_id, workspace_id, |git, store, record| {
        let (repo_dirs, mut snap) = match inspect_record(git, store, record, workspace_id) {
            Ok(res) => res,
            Err(e) => return outcome(&record.id, "blocked", &e),
        };
        if let Err(e) = store.save_confirmation(&record.id, &snap.digest, &now_iso()) {
            return outcome(&record.id, "blocked", &e);
        }
        attach_merged_pr(git, gh, record, repo_dirs.as_ref(), &mut snap);
        snap.to_confirm_json("confirm", record, None)
    })
}

fn attach_merged_pr(
    git: &GitRunner,
    gh: &crate::git_pr::gh::GhClient,
    record: &Record,
    repo_dirs: Option<&(PathBuf, PathBuf)>,
    snap: &mut super::inspect::Snapshot,
) {
    if !snap.unique_commits || snap.rollback_only {
        return;
    }
    let Some((main_root, _)) = repo_dirs else {
        return;
    };
    let check_oid = if !snap.head_oid.is_empty() {
        snap.head_oid.as_str()
    } else {
        snap.branch_oid.as_str()
    };
    snap.merged_pr = crate::git_pr::inspect_merged_pr_for_isolated(
        git,
        gh,
        main_root,
        record.branch(),
        check_oid,
    )
    .map(|summary| json!(summary));
}

/// Mark a verified directory as deleting and finish the deletion; the caller holds the
/// repository lock and has checked `snap` against the user's confirmation.
fn delete_snapshot_locked(
    git: &GitRunner,
    store: &WorktreeStore,
    record: &Record,
    repo_dirs: Option<(PathBuf, PathBuf)>,
    snap: &super::inspect::Snapshot,
) -> Value {
    let Some((main_root, common_dir)) = repo_dirs else {
        return outcome(
            &record.id,
            "blocked",
            text("缺少仓库上下文", "Repository context is missing"),
        );
    };
    let delete_oid = if snap.orphan {
        record
            .delete_oid
            .as_deref()
            .filter(|s| !s.is_empty())
            .or((!snap.branch_oid.is_empty()).then_some(snap.branch_oid.as_str()))
            .unwrap_or(&record.base_oid)
            .to_owned()
    } else {
        snap.branch_oid.clone()
    };
    match store.mark_deleting(
        &record.id,
        "removing_worktree",
        &delete_oid,
        &now_iso(),
        &record.state,
    ) {
        Ok(true) => {}
        Ok(false) => {
            return outcome(
                &record.id,
                "blocked",
                text(
                    "隔离目录状态已变化，请重试",
                    "The Isolated directory has changed. Try again",
                ),
            );
        }
        Err(e) => return outcome(&record.id, "blocked", &e),
    }
    match complete_deletion_locked(
        git,
        store,
        record,
        &main_root,
        &common_dir,
        &delete_oid,
        snap.orphan,
    ) {
        Ok(note) => json!({
            "id": record.id,
            "status": "deleted",
            "reason": note,
            "message": note.unwrap_or_else(|| text("已删除隔离目录", "Isolated directory deleted").to_owned()),
        }),
        Err(detail) => {
            let _ =
                store.mark_attention(&record.id, "deleting", "delete_failed", &detail, &now_iso());
            outcome(&record.id, "needs_attention", &detail)
        }
    }
}

/// Delete an isolated directory after verifying the confirmation digest under `repo_lock`.
pub(crate) fn delete(
    root: &Path,
    isolation_id: &str,
    workspace_id: &str,
    confirmation: &str,
) -> Value {
    with_locked_record(root, isolation_id, workspace_id, |git, store, record| {
        let (repo_dirs, mut snap) = match inspect_record(git, store, record, workspace_id) {
            Ok(res) => res,
            Err(e) => return outcome(&record.id, "blocked", &e),
        };
        let issued = record.confirmation_digest.as_deref();
        let valid = issued.is_some_and(|saved| {
            constant_time_eq(confirmation, saved) && constant_time_eq(confirmation, &snap.digest)
        });
        if !valid {
            if let Err(e) = store.save_confirmation(&record.id, &snap.digest, &now_iso()) {
                return outcome(&record.id, "blocked", &e);
            }
            attach_merged_pr(
                git,
                &crate::git_pr::gh::GhClient::system(),
                record,
                repo_dirs.as_ref(),
                &mut snap,
            );
            return snap.to_confirm_json(
                "confirmation_required",
                record,
                Some(text(
                    "目录状态已变化或确认已过期，请核对最新情况后再次确认",
                    "The directory changed or confirmation expired. Review its current state and confirm again",
                )),
            );
        }
        if snap.rollback_only {
            let next_phase = if snap.collapsed_rollback {
                "rebuilding_rolling_back"
            } else {
                "rolling_back"
            };
            match store.resume_creating(&record.id, next_phase, &now_iso()) {
                Ok(true) => {
                    return match store.get(&record.id) {
                        Ok(Some(creating)) => rollback_creating_locked(git, store, &creating),
                        Ok(None) => {
                            json!({"id": record.id, "status": "deleted", "message": text("已删除隔离目录", "Isolated directory deleted")})
                        }
                        Err(e) => outcome(&record.id, "needs_attention", &e),
                    };
                }
                Ok(false) => {
                    return outcome(
                        &record.id,
                        "blocked",
                        text(
                            "隔离目录状态已变化，请重试",
                            "The Isolated directory has changed. Try again",
                        ),
                    );
                }
                Err(e) => return outcome(&record.id, "blocked", &e),
            }
        }
        delete_snapshot_locked(git, store, record, repo_dirs, &snap)
    })
}
