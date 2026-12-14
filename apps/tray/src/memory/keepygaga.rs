use std::fs;
use std::path::{Path, PathBuf};

fn expand_tilde(raw: &str, home: &Path) -> String {
    let trimmed = raw.trim();
    if let Some(rest) = trimmed
        .strip_prefix("~/")
        .or_else(|| trimmed.strip_prefix("~\\"))
    {
        return home.join(rest).display().to_string();
    }
    trimmed.to_owned()
}

fn default_config_path(
    home: &Path,
    appdata: Option<&str>,
    xdg_config_home: Option<&str>,
) -> Option<PathBuf> {
    if cfg!(windows) {
        let appdata = appdata.map(str::trim).filter(|s| !s.is_empty())?;
        return Some(PathBuf::from(expand_tilde(appdata, home)).join("Keepygaga/config.toml"));
    }
    if cfg!(target_os = "macos") {
        return Some(home.join("Library/Application Support/Keepygaga/config.toml"));
    }
    let base = xdg_config_home
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(|s| PathBuf::from(expand_tilde(s, home)))
        .filter(|p| p.is_absolute())
        .unwrap_or_else(|| home.join(".config"));
    Some(base.join("keepygaga/config.toml"))
}

/// Inspect Keepygaga's config.toml read-only and extract `[memory].root` if valid and present on
/// disk. Never runs the `keepygaga` CLI.
pub(crate) fn detect_memory_root(home: &Path) -> Option<PathBuf> {
    let config_override = std::env::var("KEEPYGAGA_CONFIG").ok();
    let appdata = std::env::var("APPDATA").ok();
    let xdg = std::env::var("XDG_CONFIG_HOME").ok();
    detect_memory_root_with(
        home,
        config_override.as_deref(),
        appdata.as_deref(),
        xdg.as_deref(),
    )
}

pub(crate) fn detect_memory_root_with(
    home: &Path,
    config_override: Option<&str>,
    appdata: Option<&str>,
    xdg_config_home: Option<&str>,
) -> Option<PathBuf> {
    let cfg_path = match config_override.map(str::trim).filter(|s| !s.is_empty()) {
        Some(raw) => PathBuf::from(expand_tilde(raw, home)),
        None => default_config_path(home, appdata, xdg_config_home)?,
    };
    let meta = fs::symlink_metadata(&cfg_path).ok()?;
    if meta.file_type().is_symlink() || !meta.is_file() {
        return None;
    }
    let content = fs::read_to_string(&cfg_path).ok()?;
    let table: toml::Table = content.parse().ok()?;
    let raw_root = table
        .get("memory")
        .and_then(toml::Value::as_table)
        .and_then(|memory| memory.get("root"))
        .and_then(toml::Value::as_str)?;
    let expanded = expand_tilde(raw_root, home);
    if !crate::settings::valid_dir_syntax(&expanded)
        || crate::settings::too_broad_dir(&expanded, Some(home))
    {
        return None;
    }
    let candidate = PathBuf::from(&expanded);
    let dir_meta = fs::symlink_metadata(&candidate).ok()?;
    (!dir_meta.file_type().is_symlink() && dir_meta.is_dir()).then_some(candidate)
}
