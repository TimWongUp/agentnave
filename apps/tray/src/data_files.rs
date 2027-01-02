use serde_json::Value;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};

/// Same rule as the Studio MCP server: `AGENTNAVE_DATA_DIR`, else `~/.agentnave`.
#[cfg(not(test))]
pub fn data_root() -> PathBuf {
    match std::env::var_os("AGENTNAVE_DATA_DIR") {
        Some(dir) if !dir.is_empty() => PathBuf::from(dir),
        _ => dirs::home_dir().unwrap_or_default().join(".agentnave"),
    }
}

/// Tests share the machine with the user's running App: whatever they or a background thread
/// they started save by these paths goes to a folder of this test run.
#[cfg(test)]
pub fn data_root() -> PathBuf {
    test_home().join(".agentnave")
}

#[cfg(test)]
pub(crate) fn test_home() -> &'static Path {
    static HOME: std::sync::LazyLock<tempfile::TempDir> =
        std::sync::LazyLock::new(|| tempfile::tempdir().unwrap());
    HOME.path()
}

pub(crate) fn valid_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 64
        && id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
}

pub(crate) fn valid_uuid(id: &str) -> bool {
    let bytes = id.as_bytes();
    bytes.len() == 36
        && bytes.iter().enumerate().all(|(i, &b)| match i {
            8 | 13 | 18 | 23 => b == b'-',
            _ => b.is_ascii_digit() || (b'a'..=b'f').contains(&b),
        })
}

pub(crate) fn create_private_dir(path: &Path) -> std::io::Result<()> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(path)
    }
    #[cfg(not(unix))]
    {
        fs::create_dir_all(path)
    }
}

/// Replace `name` under `root` atomically: a unique sibling file, synced, then renamed.
pub(crate) fn write_atomic(root: &Path, name: &str, document: &Value) -> Result<(), String> {
    let mut bytes = serde_json::to_vec_pretty(document).map_err(|error| {
        crate::preferences::general::text(
            &format!("无法保存 {name}：{error}"),
            &format!("Failed to save {name}: {error}"),
        )
        .to_owned()
    })?;
    bytes.push(b'\n');
    write_atomic_bytes(root, name, &bytes)
}

/// `write_atomic` for bytes already made, such as compact JSON a program reads.
pub(crate) fn write_atomic_bytes(root: &Path, name: &str, bytes: &[u8]) -> Result<(), String> {
    let write = || -> Result<(), Box<dyn std::error::Error>> {
        create_private_dir(root)?;
        // Dropping the temporary file cleans it up on failure, leaving the old file intact.
        let mut temporary = tempfile::NamedTempFile::new_in(root)?;
        temporary.write_all(bytes)?;
        temporary.as_file().sync_all()?;
        temporary.persist(root.join(name))?;
        Ok(())
    };
    write().map_err(|error| {
        crate::preferences::general::text(
            &format!("无法保存 {name}：{error}"),
            &format!("Failed to save {name}: {error}"),
        )
        .to_owned()
    })
}

/// A file a first-run step reads: None when it is missing or damaged, which its settings page
/// reports; any other read error stops the step, so the next start tries again.
pub(crate) fn read_to_migrate(root: &Path, name: &str) -> Result<Option<Value>, String> {
    match fs::read(root.join(name)) {
        Ok(bytes) => Ok(serde_json::from_slice(&bytes).ok()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(crate::preferences::general::text(
            &format!("无法读取 {name}：{error}"),
            &format!("Failed to read {name}: {error}"),
        )
        .to_owned()),
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn test_builds_keep_away_from_the_users_own_folders() {
        let home = dirs::home_dir().unwrap();
        let config = dirs::config_dir().unwrap();
        let named = std::env::var_os("AGENTNAVE_DATA_DIR").filter(|dir| !dir.is_empty());
        for path in [super::data_root(), crate::preferences::dir()] {
            assert!(path.starts_with(std::env::temp_dir()), "{path:?}");
            // Windows keeps its temporary folder inside the profile.
            assert!(cfg!(windows) || !path.starts_with(&home), "{path:?}");
            assert!(!path.starts_with(home.join(".agentnave")), "{path:?}");
            assert!(!path.starts_with(&config), "{path:?}");
            assert_ne!(Some(path.as_os_str()), named.as_deref());
        }
    }
}
