//! Reclaim conversation-owned directories after the database commit, under the caller's lock.

use std::fs::{self, Metadata};
use std::io::{self, ErrorKind};
use std::path::Path;

pub(super) fn remove(root: &Path, id: &str) -> bool {
    let seats = remove_child(&root.join("seats"), id);
    let attachments = remove_child(&root.join("attachments"), id);
    seats.is_ok() && attachments.is_ok()
}

pub(super) fn remove_timeline(root: &Path, id: &str) -> bool {
    remove_child(&root.join("timelines"), id).is_ok()
}

fn remove_child(parent: &Path, id: &str) -> io::Result<()> {
    match fs::symlink_metadata(parent) {
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(()),
        Err(error) => return Err(error),
        Ok(meta) if !meta.is_dir() || !crate::db::plain_entry(&meta) => {
            return Err(io::Error::new(
                ErrorKind::InvalidInput,
                "unsafe conversation directory",
            ));
        }
        Ok(_) => {}
    }
    let target = parent.join(id);
    let meta = match fs::symlink_metadata(&target) {
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(()),
        Err(error) => return Err(error),
        Ok(meta) => meta,
    };
    if !crate::db::plain_entry(&meta) {
        return remove_link(&target, &meta);
    }
    make_removable(&target, meta)?;
    if fs::symlink_metadata(&target)?.is_dir() {
        fs::remove_dir_all(target)
    } else {
        fs::remove_file(target)
    }
}

fn remove_link(path: &Path, _meta: &Metadata) -> io::Result<()> {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if _meta.file_attributes() & 0x10 != 0 {
            return fs::remove_dir(path);
        }
    }
    fs::remove_file(path)
}

fn make_removable(path: &Path, meta: Metadata) -> io::Result<()> {
    let mut pending = vec![(path.to_owned(), meta)];
    while let Some((path, meta)) = pending.pop() {
        if !crate::db::plain_entry(&meta) {
            continue;
        }
        allow_removal(&path, &meta)?;
        if meta.is_dir() {
            for child in fs::read_dir(path)? {
                let child = child?.path();
                let meta = fs::symlink_metadata(&child)?;
                pending.push((child, meta));
            }
        }
    }
    Ok(())
}

#[cfg(unix)]
fn allow_removal(path: &Path, meta: &Metadata) -> io::Result<()> {
    use std::os::unix::fs::PermissionsExt;
    let mode = meta.permissions().mode();
    if meta.is_dir() && mode & 0o700 != 0o700 {
        fs::set_permissions(path, fs::Permissions::from_mode(mode | 0o700))?;
    }
    Ok(())
}

#[cfg(windows)]
#[allow(clippy::permissions_set_readonly_false)]
fn allow_removal(path: &Path, meta: &Metadata) -> io::Result<()> {
    let mut permissions = meta.permissions();
    if permissions.readonly() {
        permissions.set_readonly(false);
        fs::set_permissions(path, permissions)?;
    }
    Ok(())
}
