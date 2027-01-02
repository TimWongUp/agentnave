//! Optimistic file replacement, not an atomic compare-and-swap with other applications.
use super::{
    CONFIG_BACKUP, backup_bytes,
    config::{Document, Format},
};
use crate::config_paths::safe_path;
use crate::preferences::general::text;
use serde_json::Value;
use std::{
    fs,
    hash::{Hash, Hasher},
    io::Write,
    path::Path,
};

fn read(path: &Path, home: &Path) -> Result<Option<Vec<u8>>, String> {
    safe_path(path, home)?;
    match fs::read(path) {
        Ok(bytes) => Ok(Some(bytes)),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(_) => Err(text(
            "write_failed:无法读取配置",
            "write_failed:Cannot read the configuration",
        )
        .into()),
    }
}
fn hash(bytes: &Option<Vec<u8>>) -> u64 {
    let mut hash = std::collections::hash_map::DefaultHasher::new();
    bytes.hash(&mut hash);
    hash.finish()
}
#[derive(Clone, Copy)]
pub(super) enum Phase {
    Prepared,
    Written,
}

pub(super) struct Target<'a> {
    pub path: &'a Path,
    pub home: &'a Path,
    pub app: &'a Path,
    pub id: &'a str,
    pub format: Format,
    pub key: &'static str,
}

pub(super) fn edit(
    target: Target<'_>,
    mutate: impl Fn(&mut Option<Value>) -> Result<(), String>,
) -> Result<bool, String> {
    edit_observed(target, mutate, |_, _| {})
}

/// The observer is a deterministic seam for concurrent-editor regressions; production uses no-op.
pub(super) fn edit_observed(
    target: Target<'_>,
    mutate: impl Fn(&mut Option<Value>) -> Result<(), String>,
    mut observe: impl FnMut(Phase, &Path),
) -> Result<bool, String> {
    let Target {
        path,
        home,
        app,
        id,
        format,
        key,
    } = target;
    safe_path(&app.join("backups"), home)?;
    for _ in 0..3 {
        let original = read(path, home)?;
        let raw = std::str::from_utf8(original.as_deref().unwrap_or_default()).map_err(|_| {
            text(
                "parse_failed:配置编码无效",
                "parse_failed:Invalid configuration encoding",
            )
        })?;
        let before = Document::parse(raw, format, key).map_err(|e| format!("parse_failed:{e}"))?;
        let mut desired = before.entry.clone();
        mutate(&mut desired)?;
        if desired == before.entry {
            return Ok(false);
        }
        let expected = before
            .render(desired.as_ref())
            .map_err(|e| format!("write_failed:{e}"))?;
        before
            .verify(&expected, desired.as_ref())
            .map_err(|e| format!("write_failed:{e}"))?;
        let parent = path.parent().ok_or(text(
            "write_failed:配置路径无父目录",
            "write_failed:The configuration path has no parent directory",
        ))?;
        safe_path(path, home)?;
        fs::create_dir_all(parent).map_err(|_| {
            text(
                "write_failed:无法创建配置目录",
                "write_failed:Cannot create the configuration directory",
            )
        })?;
        let mut tmp = tempfile::NamedTempFile::new_in(parent).map_err(|_| {
            text(
                "write_failed:无法暂存配置",
                "write_failed:Cannot stage the configuration",
            )
        })?;
        if let Ok(meta) = fs::metadata(path) {
            tmp.as_file()
                .set_permissions(meta.permissions())
                .map_err(|_| {
                    text(
                        "write_failed:无法保留文件权限",
                        "write_failed:Cannot preserve file permissions",
                    )
                })?;
        }
        tmp.write_all(expected.as_bytes())
            .and_then(|_| tmp.as_file().sync_all())
            .map_err(|_| {
                text(
                    "write_failed:无法暂存配置",
                    "write_failed:Cannot stage the configuration",
                )
            })?;
        observe(Phase::Prepared, path);
        let current = read(path, home)?;
        if hash(&current) != hash(&original) || current != original {
            continue;
        }
        if let Some(bytes) = original.as_ref() {
            backup_bytes(app, CONFIG_BACKUP, id, path, bytes, home)?;
        }
        // Recheck after making the backup, immediately before rename. Another application's
        // write between this check and rename remains an unavoidable, very short race window.
        if read(path, home)? != original {
            continue;
        }
        tmp.persist(path).map_err(|_| {
            text(
                "write_failed:无法原子替换配置",
                "write_failed:Cannot replace the configuration file atomically",
            )
        })?;
        observe(Phase::Written, path);
        let written = read(path, home)?;
        if written.as_deref() != Some(expected.as_bytes()) {
            return Err(text(
                "conflict:配置被其他进程更新，未回滚或覆盖其改动",
                "conflict:Another process updated the configuration. Its changes were neither reverted nor overwritten",
            ).into());
        }
        if before
            .verify(
                std::str::from_utf8(written.as_deref().unwrap()).unwrap_or(""),
                desired.as_ref(),
            )
            .is_err()
        {
            rollback_if_ours(path, home, expected.as_bytes(), original.as_deref())?;
            return Err(text(
                "rolled_back:写后校验失败，已恢复原文件",
                "rolled_back:Verification failed after saving. The original file was restored",
            )
            .into());
        }
        return Ok(true);
    }
    Err(text(
        "conflict:配置连续发生并发变化，请稍后重试",
        "conflict:Another process keeps changing the configuration. Try again later",
    )
    .into())
}

pub(super) fn rollback_if_ours(
    path: &Path,
    home: &Path,
    ours: &[u8],
    original: Option<&[u8]>,
) -> Result<(), String> {
    if read(path, home)?.as_deref() != Some(ours) {
        return Err(text(
            "conflict:正式文件已有新改动，未回滚",
            "conflict:The file changed again. Rollback was skipped",
        )
        .into());
    }
    // This is also optimistic: there is a short check-to-replace window, not a file-system CAS.
    if let Some(original) = original {
        safe_path(path, home)?;
        let parent = path.parent().ok_or(text(
            "write_failed:配置路径无父目录",
            "write_failed:The configuration path has no parent directory",
        ))?;
        let mut tmp = tempfile::NamedTempFile::new_in(parent).map_err(|_| {
            text(
                "write_failed:无法暂存回滚配置",
                "write_failed:Cannot stage the configuration for rollback",
            )
        })?;
        let permissions = fs::metadata(path)
            .map_err(|_| text("conflict:正式文件已变化", "conflict:The file has changed"))?
            .permissions();
        tmp.as_file()
            .set_permissions(permissions)
            .and_then(|_| tmp.write_all(original))
            .and_then(|_| tmp.as_file().sync_all())
            .map_err(|_| {
                text(
                    "write_failed:无法暂存回滚配置",
                    "write_failed:Cannot stage the configuration for rollback",
                )
            })?;
        if read(path, home)?.as_deref() != Some(ours) {
            return Err(text(
                "conflict:正式文件已有新改动，未回滚",
                "conflict:The file changed again. Rollback was skipped",
            )
            .into());
        }
        tmp.persist(path).map_err(|_| {
            text(
                "write_failed:无法恢复原配置",
                "write_failed:Cannot restore the original configuration",
            )
        })?;
        Ok(())
    } else {
        safe_path(path, home)?;
        fs::remove_file(path).map_err(|_| {
            text(
                "write_failed:无法回滚新配置",
                "write_failed:Cannot roll back the new configuration",
            )
            .into()
        })
    }
}
