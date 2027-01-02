use super::history::{self, Baseline};
use crate::bots::store::plain_entry;
use crate::preferences::general::text;
use serde_json::json;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs;
use std::io::{Read, Write};
use std::path::{Component, Path, PathBuf};

#[derive(Debug)]
pub(crate) struct RelocateOutcome {
    pub old_root: PathBuf,
    pub new_root: PathBuf,
    pub copied_files: usize,
}

fn sha256_and_len(path: &Path) -> Result<(u64, [u8; 32]), String> {
    let mut file = fs::File::open(path).map_err(|error| {
        text(
            &format!("无法读取 {}：{error}", path.display()),
            &format!("Failed to read {}: {error}", path.display()),
        )
        .to_owned()
    })?;
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 65536];
    let mut total = 0u64;
    loop {
        let read = file.read(&mut buf).map_err(|error| {
            text(
                &format!("读取 {} 失败：{error}", path.display()),
                &format!("Failed to read {}: {error}", path.display()),
            )
            .to_owned()
        })?;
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
        let entries = fs::read_dir(&dir).map_err(|error| {
            text(
                &format!("无法读取目录 {}：{error}", dir.display()),
                &format!("Failed to read directory {}: {error}", dir.display()),
            )
            .to_owned()
        })?;
        for entry in entries {
            let entry = entry.map_err(|error| {
                format!(
                    "{}{error}",
                    text("读取目录项失败：", "Failed to read directory entry: ")
                )
            })?;
            // `DirEntry::metadata` does not follow links; junctions are refused like symlinks.
            let kind = entry.metadata().map_err(|error| {
                format!(
                    "{}{error}",
                    text("检查文件类型失败：", "Failed to inspect file type: ")
                )
            })?;
            let name = entry.file_name().to_string_lossy().into_owned();
            let rel = if prefix.is_empty() {
                name
            } else {
                format!("{prefix}/{name}")
            };
            if !plain_entry(&kind) {
                return Err(text(
                    &format!("目录包含符号链接 {rel}，无法安全迁移"),
                    &format!("Directory contains symlink {rel} and cannot be safely relocated"),
                )
                .to_owned());
            }
            if kind.is_dir() {
                dirs.push(rel.clone());
                stack.push((entry.path(), rel));
            } else if kind.is_file() {
                files.push(rel);
            } else {
                return Err(format!(
                    "{}{rel}",
                    text(
                        "目录包含不支持的文件类型：",
                        "Directory contains unsupported file type: ",
                    )
                ));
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

#[derive(Default)]
struct Copied {
    files: BTreeMap<PathBuf, CopiedFile>,
    dirs: Vec<PathBuf>,
}

struct CopiedFile {
    digest: (u64, [u8; 32]),
    created: Option<std::time::SystemTime>,
}

impl Copied {
    fn cleanup_copied(&self, target: &Path) {
        let safe = |path: &Path| {
            path.ancestors()
                .skip(1)
                .take_while(|p| *p != target)
                .all(crate::bots::store::plain_dir)
        };
        if !crate::bots::store::plain_dir(target) {
            return;
        }
        for (path, file) in &self.files {
            if safe(path)
                && crate::bots::store::plain_file(path)
                && sha256_and_len(path).as_ref() == Ok(&file.digest)
                && fs::symlink_metadata(path)
                    .is_ok_and(|meta| plain_entry(&meta) && meta.created().ok() == file.created)
            {
                let _ = fs::remove_file(path);
            }
        }
        for path in self.dirs.iter().rev() {
            if safe(path) && crate::bots::store::plain_dir(path) {
                let _ = fs::remove_dir(path);
            }
        }
    }

    fn copy_file(&mut self, src: &Path, dst: &Path) -> std::io::Result<()> {
        let mut source = fs::File::open(src)?;
        let mut options = fs::OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        let mut dest = options.open(dst)?;
        // Track precisely the bytes we wrote, including a short write before an I/O failure.
        let mut hash = Sha256::new();
        let mut len = 0u64;
        let result = (|| {
            let mut buf = [0u8; 65536];
            loop {
                let n = source.read(&mut buf)?;
                if n == 0 {
                    return dest.sync_all();
                }
                let mut remaining = &buf[..n];
                while !remaining.is_empty() {
                    let n = dest.write(remaining)?;
                    if n == 0 {
                        return Err(std::io::ErrorKind::WriteZero.into());
                    }
                    hash.update(&remaining[..n]);
                    len += n as u64;
                    remaining = &remaining[n..];
                }
            }
        })();
        self.files.insert(
            dst.to_owned(),
            CopiedFile {
                digest: (len, hash.finalize().into()),
                created: dest.metadata()?.created().ok(),
            },
        );
        result
    }
}

/// Copy every plain folder and file under `source` into the existing folder `target`, then check
/// that the copy holds exactly the same tree and bytes (SHA-256). Links and special files are
/// refused before anything is copied. Returns the number of files.
pub(crate) fn copy_verified(source: &Path, target: &Path) -> Result<usize, String> {
    let mut copied = Copied::default();
    copy_into(source, target, &mut copied).inspect_err(|_| copied.cleanup_copied(target))
}

fn copy_into(source: &Path, target: &Path, copied: &mut Copied) -> Result<usize, String> {
    let (dirs, files) = collect_tree(source)?;
    for rel_dir in &dirs {
        let path = rel_to_path(target, rel_dir);
        fs::create_dir(&path).map_err(|error| {
            text(
                &format!("无法创建目录 {rel_dir}：{error}"),
                &format!("Failed to create directory {rel_dir}: {error}"),
            )
            .to_owned()
        })?;
        copied.dirs.push(path);
    }
    for rel_file in &files {
        let src = rel_to_path(source, rel_file);
        let dst = rel_to_path(target, rel_file);
        copied.copy_file(&src, &dst).map_err(|error| {
            text(
                &format!("复制 {rel_file} 失败：{error}"),
                &format!("Failed to copy {rel_file}: {error}"),
            )
            .to_owned()
        })?;
    }
    let (actual_dirs, actual_files) = collect_tree(target)?;
    if dirs != actual_dirs {
        return Err(text(
            "迁移核对失败：目录结构不一致",
            "Relocation verification failed: directory structure mismatch",
        )
        .into());
    }
    if actual_files != files {
        return Err(text(
            "迁移核对失败：文件列表不一致",
            "Relocation verification failed: file list mismatch",
        )
        .into());
    }
    for rel_file in &files {
        let dst = rel_to_path(target, rel_file);
        let actual = sha256_and_len(&dst)?;
        if copied.files[&dst].digest != actual
            || sha256_and_len(&rel_to_path(source, rel_file))? != actual
        {
            return Err(text(
                &format!("迁移核对失败：{rel_file} 内容校验不一致"),
                &format!("Relocation verification failed: checksum mismatch for {rel_file}"),
            )
            .to_owned());
        }
    }
    Ok(files.len())
}

#[test]
fn rollback_only_removes_unchanged_copies_and_empty_new_directories() {
    let src = tempfile::tempdir().unwrap();
    let dst = tempfile::tempdir().unwrap();
    for name in ["empty", "other"] {
        fs::create_dir(src.path().join(name)).unwrap();
    }
    for name in ["other/changed", "own", "z"] {
        fs::write(src.path().join(name), "source").unwrap();
    }
    fs::write(dst.path().join("z"), "sync").unwrap();
    let mut copied = Copied::default();
    assert!(copy_into(src.path(), dst.path(), &mut copied).is_err());
    fs::write(dst.path().join("other/changed"), "sync").unwrap();
    fs::write(dst.path().join("other/new"), "sync").unwrap();
    copied.cleanup_copied(dst.path());
    for name in ["other/changed", "other/new", "z"] {
        assert_eq!(fs::read_to_string(dst.path().join(name)).unwrap(), "sync");
    }
    assert!(!dst.path().join("empty").exists());
    assert!(!dst.path().join("own").exists());
}

fn paths_overlap(old_root: &Path, new_root: &Path) -> bool {
    crate::bots::store::dirs_overlap(old_root, new_root)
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
        return Err(text(
            "目标目录必须为绝对路径",
            "Target directory must be an absolute path",
        )
        .into());
    }
    let target = Path::new(target_trimmed);
    if target
        .components()
        .any(|c| matches!(c, Component::ParentDir))
    {
        return Err(text(
            "目标目录不能包含父目录跳转",
            "Target directory must not contain parent directory traversal",
        )
        .into());
    }
    if crate::settings::too_broad_dir(target_trimmed, Some(home)) {
        return Err(text(
            "目标目录范围过大：不能使用根目录、主目录、主目录的上级目录、盘符根或 UNC 根",
            "Target directory is too broad: cannot use root, home, parent of home, drive root, or UNC root",
        )
        .into());
    }
    let target_meta = fs::symlink_metadata(target).map_err(|_| {
        format!(
            "{}{}",
            text("目标目录不存在：", "Target directory does not exist: "),
            target.display()
        )
    })?;
    if !plain_entry(&target_meta) || !target_meta.is_dir() {
        return Err(text(
            "目标路径必须是不经过符号链接的普通目录",
            "Target path must be a regular directory without symlinks",
        )
        .into());
    }
    if fs::read_dir(target)
        .map_err(|error| {
            format!(
                "{}{error}",
                text("无法读取目标目录：", "Failed to read target directory: ")
            )
        })?
        .next()
        .is_some()
    {
        return Err(text(
            "目标目录非空，请选择空目录",
            "Target directory is not empty; choose an empty directory",
        )
        .into());
    }

    let old_root = super::effective_root(data_root, home);
    if paths_overlap(&old_root, target) {
        return Err(text(
            "目标目录不能与当前记忆根相同或互相包含",
            "Target directory cannot be the same as or overlap with the current memory root",
        )
        .into());
    }
    crate::bots::roots::check_clear_of_specialists(data_root, home, target)?;

    let mut copied = Copied::default();
    let old_meta = match fs::symlink_metadata(&old_root) {
        Ok(meta) => Some(meta),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => None,
        Err(error) => {
            return Err(text(
                &format!("无法检查当前记忆根 {}：{error}", old_root.display()),
                &format!(
                    "Failed to inspect current memory root {}: {error}",
                    old_root.display()
                ),
            )
            .to_owned());
        }
    };
    if old_meta.is_none()
        && history::load_baseline(data_root)
            .is_some_and(|b| b.root == old_root.display().to_string() && !b.files.is_empty())
    {
        return Err(text(
            &format!(
                "当前记忆根 {} 暂时不可访问，请确认目录或磁盘已挂载后再迁移",
                old_root.display()
            ),
            &format!(
                "Current memory root {} is temporarily inaccessible; confirm the directory or drive is mounted before relocating",
                old_root.display()
            ),
        )
        .to_owned());
    }
    if let Some(ref old_meta) = old_meta {
        if !plain_entry(old_meta) || !old_meta.is_dir() {
            return Err(text(
                &format!("当前记忆根 {} 不是普通目录，无法迁移", old_root.display()),
                &format!(
                    "Current memory root {} is not a regular directory and cannot be relocated",
                    old_root.display()
                ),
            )
            .to_owned());
        }
        copy_into(&old_root, target, &mut copied).inspect_err(|_| copied.cleanup_copied(target))?;
    }

    let current_apps = super::saved_apps(data_root);
    let doc = json!({
        "version": 1,
        "memory": {
            "root": target_trimmed,
            "apps": current_apps,
        }
    });
    crate::settings::save_with_home(data_root, &doc, Some(home))
        .inspect_err(|_| copied.cleanup_copied(target))?;

    if let Some(mut baseline) = history::load_baseline(data_root)
        .filter(|b| b.root == old_root.display().to_string() && old_meta.is_some())
        .or_else(|| {
            Some(Baseline {
                root: target_trimmed.to_owned(),
                files: super::initial_contents(target)?,
                claimed_manifests: BTreeMap::new(),
            })
        })
    {
        baseline.root = target_trimmed.to_owned();
        let _ = history::save_baseline(data_root, &baseline);
    }

    Ok(RelocateOutcome {
        old_root,
        new_root: target.to_path_buf(),
        copied_files: copied.files.len(),
    })
}
