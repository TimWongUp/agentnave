use super::history::{self, Baseline};
use crate::bots::store::plain_entry;
use serde_json::json;
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::Read;
use std::path::{Component, Path, PathBuf};

#[derive(Debug)]
pub(crate) struct RelocateOutcome {
    pub old_root: PathBuf,
    pub new_root: PathBuf,
    pub copied_files: usize,
}

fn sha256_and_len(path: &Path) -> Result<(u64, [u8; 32]), String> {
    let mut file =
        fs::File::open(path).map_err(|error| format!("无法读取 {}：{error}", path.display()))?;
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 65536];
    let mut total = 0u64;
    loop {
        let read = file
            .read(&mut buf)
            .map_err(|error| format!("读取 {} 失败：{error}", path.display()))?;
        if read == 0 {
            break;
        }
        total += read as u64;
        hasher.update(&buf[..read]);
    }
    Ok((total, hasher.finalize().into()))
}

fn collect_tree(root: &Path) -> Result<(Vec<String>, Vec<String>), String> {
    let mut dirs = Vec::new();
    let mut files = Vec::new();
    let mut stack = vec![(root.to_path_buf(), String::new())];
    while let Some((dir, prefix)) = stack.pop() {
        let entries = fs::read_dir(&dir)
            .map_err(|error| format!("无法读取目录 {}：{error}", dir.display()))?;
        for entry in entries {
            let entry = entry.map_err(|error| format!("读取目录项失败：{error}"))?;
            // `DirEntry::metadata` does not follow links; junctions are refused like symlinks.
            let kind = entry
                .metadata()
                .map_err(|error| format!("检查文件类型失败：{error}"))?;
            let name = entry.file_name().to_string_lossy().into_owned();
            let rel = if prefix.is_empty() {
                name
            } else {
                format!("{prefix}/{name}")
            };
            if !plain_entry(&kind) {
                return Err(format!("记忆根包含符号链接 {rel}，无法安全迁移"));
            }
            if kind.is_dir() {
                dirs.push(rel.clone());
                stack.push((entry.path(), rel));
            } else if kind.is_file() {
                files.push(rel);
            } else {
                return Err(format!("记忆根包含不支持的文件类型：{rel}"));
            }
        }
    }
    dirs.sort();
    files.sort();
    Ok((dirs, files))
}

fn rel_to_path(root: &Path, rel: &str) -> PathBuf {
    rel.split('/')
        .fold(root.to_path_buf(), |p, part| p.join(part))
}

fn cleanup_copied(target: &Path) {
    if let Ok(entries) = fs::read_dir(target) {
        for entry in entries.flatten() {
            let path = entry.path();
            if entry.file_type().is_ok_and(|kind| kind.is_dir()) {
                let _ = fs::remove_dir_all(path);
            } else {
                let _ = fs::remove_file(path);
            }
        }
    }
}

fn paths_overlap(old_root: &Path, new_root: &Path) -> bool {
    let norm = |p: &Path| fs::canonicalize(p).unwrap_or_else(|_| p.to_path_buf());
    let a = norm(old_root);
    let b = norm(new_root);
    a == b || b.starts_with(&a) || a.starts_with(&b)
}

/// Copy the entire memory root (general memory only; Bot homes live elsewhere) to an empty target directory, verify every
/// file byte-for-byte via SHA-256, update `settings.memory.root`, and keep `old_root` intact.
pub(crate) fn relocate(
    data_root: &Path,
    home: &Path,
    target_raw: &str,
) -> Result<RelocateOutcome, String> {
    let target_trimmed = target_raw.trim();
    if !crate::settings::valid_dir_syntax(target_trimmed) {
        return Err("目标目录必须为绝对路径".into());
    }
    let target = Path::new(target_trimmed);
    if target
        .components()
        .any(|c| matches!(c, Component::ParentDir))
    {
        return Err("目标目录不能包含父目录跳转".into());
    }
    if crate::settings::too_broad_dir(target_trimmed, Some(home)) {
        return Err(
            "目标目录范围过大：不能使用根目录、主目录、主目录的上级目录、盘符根或 UNC 根".into(),
        );
    }
    let target_meta = fs::symlink_metadata(target)
        .map_err(|_| format!("目标目录不存在：{}", target.display()))?;
    if !plain_entry(&target_meta) || !target_meta.is_dir() {
        return Err("目标路径必须是不经过符号链接的普通目录".into());
    }
    if fs::read_dir(target)
        .map_err(|error| format!("无法读取目标目录：{error}"))?
        .next()
        .is_some()
    {
        return Err("目标目录非空，请选择空目录".into());
    }

    let old_root = super::effective_root(data_root, home);
    if paths_overlap(&old_root, target) {
        return Err("目标目录不能与当前记忆根相同或互相包含".into());
    }

    let mut copied_files = 0usize;
    if let Ok(old_meta) = fs::symlink_metadata(&old_root) {
        if !plain_entry(&old_meta) || !old_meta.is_dir() {
            return Err(format!(
                "当前记忆根 {} 不是普通目录，无法迁移",
                old_root.display()
            ));
        }
        let (dirs, files) = collect_tree(&old_root)?;
        let copy_result: Result<BTreeMap<String, (u64, [u8; 32])>, String> = (|| {
            for rel_dir in &dirs {
                fs::create_dir_all(rel_to_path(target, rel_dir))
                    .map_err(|error| format!("无法创建目录 {rel_dir}：{error}"))?;
            }
            let mut digests = BTreeMap::new();
            for rel_file in &files {
                let src = rel_to_path(&old_root, rel_file);
                let dst = rel_to_path(target, rel_file);
                if let Some(parent) = dst.parent() {
                    fs::create_dir_all(parent)
                        .map_err(|error| format!("无法创建父目录 {rel_file}：{error}"))?;
                }
                let src_digest = sha256_and_len(&src)?;
                fs::copy(&src, &dst).map_err(|error| format!("复制 {rel_file} 失败：{error}"))?;
                digests.insert(rel_file.clone(), src_digest);
            }
            Ok(digests)
        })();

        let expected_digests = match copy_result {
            Ok(digests) => digests,
            Err(error) => {
                cleanup_copied(target);
                return Err(error);
            }
        };

        let verify_result: Result<(), String> = (|| {
            let (actual_dirs, actual_files) = collect_tree(target)?;
            let expected_dir_set: BTreeSet<&String> = dirs.iter().collect();
            let actual_dir_set: BTreeSet<&String> = actual_dirs.iter().collect();
            if expected_dir_set != actual_dir_set {
                return Err("迁移核对失败：目录结构不一致".into());
            }
            if actual_files != files {
                return Err("迁移核对失败：文件列表不一致".into());
            }
            for rel_file in &files {
                let dst = rel_to_path(target, rel_file);
                let actual = sha256_and_len(&dst)?;
                let expected = expected_digests
                    .get(rel_file)
                    .ok_or_else(|| format!("迁移核对失败：缺少 {rel_file}"))?;
                if &actual != expected {
                    return Err(format!("迁移核对失败：{rel_file} 内容校验不一致"));
                }
            }
            Ok(())
        })();

        if let Err(error) = verify_result {
            cleanup_copied(target);
            return Err(error);
        }
        copied_files = files.len();
    }

    let current_apps = super::saved_apps(data_root);
    let doc = json!({
        "version": 1,
        "memory": {
            "root": target_trimmed,
            "apps": current_apps,
        }
    });
    crate::settings::save_with_home(data_root, &doc, Some(home))?;

    let mut baseline = history::load_baseline(data_root).unwrap_or_else(|| Baseline {
        root: target_trimmed.to_owned(),
        files: history::read_contents(target).0,
    });
    baseline.root = target_trimmed.to_owned();
    let _ = history::save_baseline(data_root, &baseline);

    Ok(RelocateOutcome {
        old_root,
        new_root: target.to_path_buf(),
        copied_files,
    })
}
