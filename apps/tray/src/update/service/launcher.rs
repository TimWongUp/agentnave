//! The path hosts trust never changes. POSIX: a script whose exec leaves the versioned relay as
//! their direct child. Windows: a copy of the active version's own launcher (ADR-0164).
#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
use std::{fs, io::Write, path::Path};

/// Whether the fixed launcher is the active version's, byte for byte.
#[cfg(windows)]
pub(super) fn matches(base: &Path, target: &Path) -> bool {
    fs::read(base.join("bin/agentnave-mcp.exe"))
        .is_ok_and(|fixed| fs::read(target).is_ok_and(|bytes| bytes == fixed))
}

/// Windows refuses to replace a launcher a host is running but lets it be renamed, so the old
/// one is moved aside and removed by a later call, once the hosts that run it have left.
#[cfg(windows)]
pub(super) fn write(base: &Path, target: &Path) -> Result<(), String> {
    const RETIRED: &str = ".retired-";
    let directory = base.join("bin");
    fs::create_dir_all(&directory).map_err(|error| error.to_string())?;
    for entry in fs::read_dir(&directory).into_iter().flatten().flatten() {
        if entry.file_name().to_string_lossy().starts_with(RETIRED) {
            let _ = fs::remove_file(entry.path());
        }
    }
    if matches(base, target) {
        return Ok(());
    }
    let bytes = fs::read(target).map_err(|error| error.to_string())?;
    let mut staging = tempfile::NamedTempFile::new_in(&directory).map_err(|e| e.to_string())?;
    staging.write_all(&bytes).map_err(|e| e.to_string())?;
    let staging = staging.into_temp_path();
    let path = directory.join("agentnave-mcp.exe");
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let retired = directory.join(format!("{RETIRED}{}-{stamp}.exe", std::process::id()));
    let moved = match fs::rename(&path, &retired) {
        Ok(()) => true,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => false,
        Err(error) => return Err(error.to_string()),
    };
    if let Err(error) = staging.persist(&path) {
        if moved {
            let _ = fs::rename(&retired, &path);
        }
        return Err(error.to_string());
    }
    let _ = fs::remove_file(retired);
    Ok(())
}

#[cfg(unix)]
pub(super) fn write(base: &Path, target: &Path) -> Result<(), String> {
    let quoted = target.to_string_lossy().replace('\'', "'\"'\"'");
    let script = format!("#!/bin/sh\nexec '{quoted}' \"$@\"\n");
    replace(base, script.as_bytes())
}

#[cfg(unix)]
pub(super) fn replace(base: &Path, script: &[u8]) -> Result<(), String> {
    let directory = base.join("bin");
    fs::create_dir_all(&directory).map_err(|error| error.to_string())?;
    let path = directory.join("agentnave-mcp");
    if fs::read(&path).is_ok_and(|bytes| bytes == script)
        && fs::metadata(&path).is_ok_and(|meta| meta.permissions().mode() & 0o777 == 0o755)
    {
        return Ok(());
    }
    let mut staging = tempfile::NamedTempFile::new_in(&directory).map_err(|e| e.to_string())?;
    staging.write_all(script).map_err(|e| e.to_string())?;
    staging
        .as_file()
        .set_permissions(fs::Permissions::from_mode(0o755))
        .map_err(|e| e.to_string())?;
    staging.persist(path).map_err(|e| e.to_string())?;
    Ok(())
}

#[cfg(test)]
mod tests;
