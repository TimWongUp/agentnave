use super::*;
use crate::preferences::general::text;
mod history;
mod launcher;
pub(crate) use history::{has_tool_history, tool_change};

#[allow(dead_code)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum ServiceUpgradeOutcome {
    NotInstalled,
    AlreadyMatched,
    AlreadyAhead(String),
    Upgraded(String),
}

impl ServiceUpgradeOutcome {
    pub(crate) fn ahead_version(&self) -> Option<&str> {
        match self {
            Self::AlreadyAhead(v) | Self::Upgraded(v) => Some(v.as_str()),
            Self::NotInstalled | Self::AlreadyMatched => None,
        }
    }
}

pub(crate) fn classify_service_state(
    installed: Option<&str>,
    target: &str,
    app_version: &str,
) -> Option<ServiceUpgradeOutcome> {
    let Some(installed) = installed else {
        return Some(ServiceUpgradeOutcome::NotInstalled);
    };
    if parse(installed) >= parse(target) {
        if parse(installed) > parse(app_version) {
            return Some(ServiceUpgradeOutcome::AlreadyAhead(installed.to_owned()));
        }
        return Some(ServiceUpgradeOutcome::AlreadyMatched);
    }
    None
}

/// Bring a uv-installed service up to `version` before the app that needs it is installed.
pub(crate) fn upgrade_service_to(
    app: &AppHandle,
    version: &str,
    archive: Option<&[u8]>,
) -> Result<ServiceUpgradeOutcome, String> {
    let dirs = service_dirs(app).ok_or_else(|| {
        text(
            "宿主目录检测尚未完成，请稍后重试",
            "Host directory detection has not finished yet; try again shortly",
        )
    })?;
    let current = app
        .path()
        .app_data_dir()
        .ok()
        .and_then(|data| active_version(&data))
        .or_else(|| installed_version(&dirs.tools.join("agentnave")));
    if let Some(outcome) = classify_service_state(current.as_deref(), version, INSTALL_VERSION) {
        return Ok(outcome);
    }
    let uv = find_uv().ok_or_else(|| {
        text(
            "未找到 uv，请先安装 uv 或在终端运行升级命令",
            "uv not found; install uv first or run the upgrade command in a terminal",
        )
    })?;
    let target = version_dirs(app, &dirs, version).ok_or_else(|| {
        text(
            "无法定位应用数据目录",
            "Could not locate app data directory",
        )
    })?;
    install_service_version(&uv, &target, version, archive)?;
    cleanup::register(&target.tools.join("agentnave"));
    write_active(app, version, &target)?;
    app.state::<crate::bots::BotRuntime>().recycle_idle_client();
    app.state::<crate::Tray>().reader.refresh_hosts();
    Ok(ServiceUpgradeOutcome::Upgraded(version.to_owned()))
}

pub fn service_command() -> String {
    format!("uv tool install --force --python 3.12 \"git+{REPOSITORY}@v{VERSION}\"")
}

pub(crate) fn run(uv: &Path, args: &[&str], dirs: &ToolDirs) -> Result<(), String> {
    let mut command = Command::new(uv);
    command.current_dir(crate::temp_dir::usable());
    crate::temp_dir::strip_child_env(&mut command);
    command
        .args(args)
        .envs(&dirs.network)
        .env("HOME", &dirs.home)
        .env("UV_TOOL_DIR", &dirs.tools)
        .env("UV_TOOL_BIN_DIR", &dirs.bin)
        .stdin(std::process::Stdio::null());
    // Apps started from the Finder get a bare PATH; uv needs git to fetch the release.
    #[cfg(not(windows))]
    if let Some(dir) = uv.parent() {
        let path = std::env::var_os("PATH").unwrap_or_default();
        let mut dirs = vec![
            dir.to_path_buf(),
            PathBuf::from("/opt/homebrew/bin"),
            PathBuf::from("/usr/local/bin"),
        ];
        dirs.extend(std::env::split_paths(&path));
        if let Ok(joined) = std::env::join_paths(dirs) {
            command.env("PATH", joined);
        }
    }
    crate::process::hide_window(&mut command);
    let output = output_within(command, SERVICE_TIMEOUT)?;
    if output.status.success() {
        return Ok(());
    }
    let stderr = String::from_utf8_lossy(&output.stderr);
    let reason = stderr
        .lines()
        .rev()
        .map(str::trim)
        .find(|line| !line.is_empty())
        .unwrap_or_else(|| text("uv 返回失败", "uv exited with an error"));
    Err(reason.chars().take(200).collect())
}

/// `Command::output` bounded by `limit`, stopping the process tree before returning.
pub(crate) fn output_within(
    command: Command,
    limit: Duration,
) -> Result<std::process::Output, String> {
    crate::process::output(command, limit).map_err(|error| match error {
        crate::process::OutputError::Timeout => {
            let mins = limit.as_secs() / 60;
            text(
                &format!("超过 {mins} 分钟没有完成，请检查网络后重试"),
                &format!("Timed out after {mins} minutes; check your network and try again"),
            )
            .to_owned()
        }
        crate::process::OutputError::Reader => {
            text("uv 进程读取失败", "Failed to read output from uv").to_owned()
        }
        crate::process::OutputError::Io(error) => error.to_string(),
    })
}

/// UTC `YYYY-MM-DDTHH:MM:SSZ`.
pub(crate) fn rfc3339(at: SystemTime) -> String {
    let seconds = at
        .duration_since(SystemTime::UNIX_EPOCH)
        .map_or(0, |elapsed| elapsed.as_secs());
    // The shared formatter, without its microseconds.
    let iso = crate::time_format::iso(seconds as i64 * 1_000_000);
    format!("{}Z", &iso[..19])
}

pub(crate) fn parse(version: &str) -> Vec<u64> {
    version
        .split_once('+')
        .map_or(version, |(base, _)| base)
        .split('.')
        .map(|part| part.parse().unwrap_or(0))
        .collect()
}

/// Put the service upgrade command on the clipboard.
pub fn copy_service_command(app: &AppHandle) {
    let Some(command) = service_for_app(app)["command"].as_str().map(str::to_owned) else {
        return;
    };
    #[cfg(target_os = "macos")]
    let program = "pbcopy";
    #[cfg(windows)]
    let program = "clip";
    #[cfg(any(target_os = "macos", windows))]
    {
        let mut cmd = std::process::Command::new(program);
        cmd.current_dir(crate::temp_dir::usable())
            .stdin(std::process::Stdio::piped())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
        crate::temp_dir::apply_to_command(&mut cmd);
        crate::process::hide_window(&mut cmd);
        if let Ok(mut child) = cmd.spawn() {
            use std::io::Write;
            if let Some(mut stdin) = child.stdin.take() {
                let _ = stdin.write_all(command.as_bytes());
            }
            let _ = child.wait();
        }
    }
    #[cfg(not(any(target_os = "macos", windows)))]
    let _ = command;
}

#[allow(dead_code)]
pub(crate) fn install_service(uv: &Path, dirs: &ToolDirs) -> Result<(), String> {
    install_service_version(uv, dirs, INSTALL_VERSION, None)
}

/// The same directories with uv's dependency index pointed at a reachable mirror.
pub(crate) fn with_mirror(dirs: &ToolDirs) -> Option<ToolDirs> {
    if [
        "UV_DEFAULT_INDEX",
        "UV_INDEX",
        "UV_INDEX_URL",
        "UV_EXTRA_INDEX_URL",
        "PIP_INDEX_URL",
        "PIP_EXTRA_INDEX_URL",
    ]
    .iter()
    .any(|key| {
        dirs.network
            .get(*key)
            .is_some_and(|value| !value.trim().is_empty())
    }) {
        return None;
    }
    let mut mirrored = dirs.clone();
    mirrored
        .network
        .insert("UV_DEFAULT_INDEX".into(), MIRROR_INDEX.into());
    Some(mirrored)
}

pub(crate) fn install_service_version(
    uv: &Path,
    dirs: &ToolDirs,
    version: &str,
    archive: Option<&[u8]>,
) -> Result<(), String> {
    let embedded = if version == INSTALL_VERSION {
        Some(
            extract_wheel(EMBEDDED_WHEEL, INSTALL_VERSION)
                .ok_or_else(|| text("内嵌 wheel 版本不匹配", "Embedded wheel version mismatch"))?,
        )
    } else {
        archive.and_then(|bytes| wheel_from_archive(bytes, version))
    };
    if let Some(wheel) = embedded {
        let stage =
            tempfile::tempdir_in(crate::temp_dir::usable()).map_err(|error| error.to_string())?;
        let file = stage
            .path()
            .join(format!("agentnave-{version}-py3-none-any.whl"));
        fs::write(&file, wheel).map_err(|error| error.to_string())?;
        let source = file
            .to_str()
            .ok_or_else(|| text("临时目录路径无效", "Invalid temporary directory path"))?;
        let online = run(
            uv,
            &["tool", "install", "--force", "--python", "3.12", source],
            dirs,
        );
        if online.is_ok() {
            return Ok(());
        }
        // The wheel is embedded but its dependency (`mcp`) is not, so an offline upgrade relies on
        // the wheels the previous install already put in uv's cache. Retry offline for any target
        // directory, not just a re-install of the same version, or a machine without a network
        // could never move to a new version.
        if run(
            uv,
            &[
                "tool",
                "install",
                "--force",
                "--offline",
                "--python",
                "3.12",
                source,
            ],
            dirs,
        )
        .is_ok()
        {
            return Ok(());
        }
        // Dependencies still missing from the cache: the direct index was unreachable, so try a
        // mirror before giving up. This is the only path that needs the network.
        let Some(mirrored) = with_mirror(dirs) else {
            let err = online.unwrap_err();
            return Err(text(
                &format!("{err}（已保留指定的软件源，请检查其网络或依赖配置）"),
                &format!("{err} (kept your configured package index; check its network or dependency settings)"),
            )
            .to_owned());
        };
        if run(
            uv,
            &["tool", "install", "--force", "--python", "3.12", source],
            &mirrored,
        )
        .is_ok()
        {
            return Ok(());
        }
        let err = online.unwrap_err();
        return Err(text(
            &format!("{err}（首次安装需要联网下载依赖：直连与镜像均失败，可设置 UV_DEFAULT_INDEX 或使用代理）"),
            &format!("{err} (first install requires network access for dependencies: both direct and mirror indexes failed; set UV_DEFAULT_INDEX or configure a proxy)"),
        )
        .to_owned());
    }
    let source = format!("git+{REPOSITORY}@v{version}");
    run(
        uv,
        &["tool", "install", "--force", "--python", "3.12", &source],
        dirs,
    )
}

pub(crate) fn extract_wheel(haystack: &[u8], version: &str) -> Option<Vec<u8>> {
    let mut prefix = Vec::with_capacity(20 + version.len());
    prefix.extend_from_slice(b"\x89ANWHEEL");
    prefix.extend_from_slice(b"\r\n\x1a\n\x00\x00\x00\x01");
    prefix.extend_from_slice(&(version.len() as u32).to_le_bytes());
    prefix.extend_from_slice(version.as_bytes());
    let pos = haystack
        .windows(prefix.len())
        .position(|window| window == prefix.as_slice())?;
    let len_start = pos + prefix.len();
    let len_bytes: [u8; 4] = haystack.get(len_start..len_start + 4)?.try_into().ok()?;
    let len = u32::from_le_bytes(len_bytes) as usize;
    let start = len_start + 4;
    let wheel = haystack.get(start..start.checked_add(len)?)?;
    wheel.starts_with(b"PK\x03\x04").then(|| wheel.to_vec())
}

pub(crate) fn wheel_from_archive(archive: &[u8], version: &str) -> Option<Vec<u8>> {
    use std::io::Read;
    let mut decompressed = Vec::new();
    if flate2::read::GzDecoder::new(archive)
        .take(64 * 1024 * 1024)
        .read_to_end(&mut decompressed)
        .is_ok()
        && let Some(wheel) = extract_wheel(&decompressed, version)
    {
        return Some(wheel);
    }
    extract_wheel(archive, version)
}

/// uv on PATH, else where its installers put it.
pub(crate) fn find_uv() -> Option<PathBuf> {
    let name = if cfg!(windows) { "uv.exe" } else { "uv" };
    let mut candidates: Vec<PathBuf> = std::env::var_os("PATH")
        .map(|path| {
            std::env::split_paths(&path)
                .map(|dir| dir.join(name))
                .collect()
        })
        .unwrap_or_default();
    if let Some(home) = dirs::home_dir() {
        candidates.push(home.join(".local").join("bin").join(name));
        candidates.push(home.join(".cargo").join("bin").join(name));
    }
    // The winget package links uv here. A desktop app started before that PATH entry existed
    // inherits a PATH without it, so the install step would claim uv is missing.
    #[cfg(windows)]
    if let Some(local) = dirs::data_local_dir() {
        candidates.push(local.join("Microsoft/WinGet/Links").join(name));
        candidates.push(local.join("Programs/uv").join(name));
    }
    candidates.push(PathBuf::from("/opt/homebrew/bin").join(name));
    candidates.push(PathBuf::from("/usr/local/bin").join(name));
    candidates.into_iter().find(|path| path.is_file())
}

/// Read exactly the cached roots used by Hosts; GET/status never probes a shell.
pub(crate) fn service_dirs(app: &AppHandle) -> Option<ToolDirs> {
    app.state::<crate::Tray>().reader.tool_dirs()
}

pub(crate) fn service_for_app(app: &AppHandle) -> Value {
    // A versioned install is the truth once one exists; the shared uv tool directory is only
    // the legacy fallback.
    if let Some(version) = app
        .path()
        .app_data_dir()
        .ok()
        .and_then(|data| active_version(&data))
    {
        return outdated_note(version);
    }
    service(&service_dirs(app).map(|dirs| dirs.tools))
}

/// The upgrade note for an installed version that is older than this app.
pub(crate) fn outdated_note(installed: String) -> Value {
    if parse(&installed) >= parse(INSTALL_VERSION) {
        return Value::Null;
    }
    let command = format!("uv tool install --force --python 3.12 \"git+{REPOSITORY}@v{VERSION}\"");
    json!({"state": "outdated", "version": installed, "error": null, "command": command})
}

/// The launcher the hosts' configs point at once a versioned install exists.
pub(crate) fn active_launcher(app_data: &Path) -> Option<PathBuf> {
    let (_, bin) = active_entry(app_data)?;
    #[cfg(unix)]
    {
        let fixed = app_data.join("service/bin/agentnave-mcp");
        if crate::detect::executable(&fixed) {
            return Some(fixed);
        }
    }
    // A copy that could not be brought up to date starts another version; point past it.
    #[cfg(windows)]
    {
        let base = app_data.join("service");
        if launcher::matches(&base, &bin) {
            return Some(base.join("bin/agentnave-mcp.exe"));
        }
    }
    Some(bin)
}

/// Keep the fixed launcher on the active version: a missing script, a failed rollback or an
/// older app that only rewrote the manifest all leave it behind. Unchanged bytes are not rewritten.
pub(crate) fn ensure_active_launcher(app_data: &Path) -> Result<(), String> {
    if let Some((_, bin)) = active_entry(app_data) {
        let written = launcher::write(&app_data.join("service"), &bin);
        // Windows may hold the file for a moment. Hosts then use the version's own launcher
        // (`active_launcher`), and the next refresh tries again.
        if cfg!(unix) {
            written?;
        }
    }
    Ok(())
}

/// The active version and its launcher, only when both the launcher and the tool environment
/// behind it are still there. A half-removed install must not read as "installed".
pub(crate) fn active_entry(app_data: &Path) -> Option<(String, PathBuf)> {
    let raw = std::fs::read_to_string(app_data.join("service").join("active.json")).ok()?;
    let value: Value = serde_json::from_str(&raw).ok()?;
    let version = value["version"].as_str()?.to_owned();
    let bin = PathBuf::from(value["bin"].as_str()?);
    let env = app_data
        .join("service")
        .join(&version)
        .join("tools")
        .join("agentnave");
    (bin.is_file() && installed_version(&env).is_some()).then_some((version, bin))
}

/// The version the active manifest records, when its entry still exists.
/// The active version's tool environment, when the versioned install is complete. Callers that
/// report a service version must read this, not the legacy shared directory.
pub(crate) fn active_tools(app_data: &Path) -> Option<PathBuf> {
    active_entry(app_data).map(|(version, _)| {
        app_data
            .join("service")
            .join(version)
            .join("tools")
            .join("agentnave")
    })
}

pub(crate) fn active_version(app_data: &Path) -> Option<String> {
    active_entry(app_data).map(|(version, _)| version)
}

/// This version's own tool and bin directories, so an upgrade never touches the files the
/// running service executes (Windows refuses to remove them; POSIX would unlink them under it).
pub(crate) fn version_dirs(app: &AppHandle, dirs: &ToolDirs, version: &str) -> Option<ToolDirs> {
    Some(slot_dirs(&app.path().app_data_dir().ok()?, dirs, version))
}

pub(super) fn slot_dirs(app_data: &Path, dirs: &ToolDirs, version: &str) -> ToolDirs {
    let root = app_data.join("service").join(version);
    ToolDirs {
        home: dirs.home.clone(),
        tools: root.join("tools"),
        bin: root.join("bin"),
        network: dirs.network.clone(),
    }
}

/// Point the hosts at this install once it is complete.
pub(crate) fn write_active(app: &AppHandle, version: &str, dirs: &ToolDirs) -> Result<(), String> {
    let app_data = app
        .path()
        .app_data_dir()
        .map_err(|error| error.to_string())?;
    activate_slot(&app_data, version, dirs)
}

pub(super) fn activate_slot(app_data: &Path, version: &str, dirs: &ToolDirs) -> Result<(), String> {
    let base = app_data.join("service");
    std::fs::create_dir_all(&base).map_err(|error| error.to_string())?;
    let name = if cfg!(windows) {
        "agentnave-mcp.exe"
    } else {
        "agentnave-mcp"
    };
    let launcher = dirs.bin.join(name);
    let value = json!({"version": version, "bin": launcher.to_string_lossy()});
    let previous = active_version(app_data);
    // The lower bound avoids calling a process started during the switch an old one.
    let switched_at = std::time::SystemTime::now();
    write_active_manifest(&base, &value)?;
    history::record(
        &base,
        version,
        previous.as_deref(),
        &dirs.tools.join("agentnave"),
        switched_at,
    );
    // POSIX already switched it with the manifest. Here an old copy still works, as its relay
    // moves to the active version, and the next host refresh retries.
    #[cfg(windows)]
    let _ = ensure_active_launcher(app_data);
    Ok(())
}

pub(crate) fn write_active_manifest(base: &Path, value: &Value) -> Result<(), String> {
    // Replace in one step: a truncated manifest would leave the hosts pointing at nothing. The
    // staging name is unique per process, and the swap is retried: on Windows a scanner holding
    // the old file for a moment rejects the replace, which must not fail a finished install.
    let staging = base.join(format!("active.{}.tmp", std::process::id()));
    std::fs::write(&staging, value.to_string()).map_err(|error| error.to_string())?;
    #[cfg(unix)]
    let previous_launcher = std::fs::read(base.join("bin/agentnave-mcp")).ok();
    #[cfg(unix)]
    if let Err(error) = value["bin"]
        .as_str()
        .ok_or_else(|| {
            text(
                "active.json 缺少启动器路径",
                "active.json is missing the launcher path",
            )
            .to_owned()
        })
        .and_then(|bin| launcher::write(base, Path::new(bin)))
    {
        let _ = std::fs::remove_file(&staging);
        return Err(error);
    }
    let target = base.join("active.json");
    let mut last = None;
    for attempt in 0..3 {
        match std::fs::rename(&staging, &target) {
            Ok(()) => return Ok(()),
            Err(error) => {
                last = Some(error);
                if attempt < 2 {
                    std::thread::sleep(std::time::Duration::from_millis(80));
                }
            }
        }
    }
    let _ = std::fs::remove_file(&staging);
    #[cfg(unix)]
    {
        let rollback = match previous_launcher {
            Some(bytes) => launcher::replace(base, &bytes),
            None => std::fs::remove_file(base.join("bin/agentnave-mcp")).map_err(|e| e.to_string()),
        };
        if let Err(error) = rollback {
            return Err(format!(
                "{}{error}",
                text(
                    "无法写入 active.json，恢复固定启动器也失败：",
                    "Failed to write active.json, and restoring the fixed launcher also failed: ",
                )
            ));
        }
    }
    Err(last.map_or_else(
        || text("无法写入 active.json", "Failed to write active.json").into(),
        |error| error.to_string(),
    ))
}

/// A note with the upgrade command when the installed service is older than this app.
pub(crate) fn service(tools: &Option<PathBuf>) -> Value {
    let Some(tools) = tools else {
        return Value::Null;
    };
    let Some(installed) = installed_version(&tools.join("agentnave")) else {
        return Value::Null;
    };
    outdated_note(installed)
}

/// The version in `agentnave-<version>.dist-info` inside a uv tool environment.
pub(crate) fn installed_version(env: &Path) -> Option<String> {
    installed_metadata(env)?
        .file_name()?
        .to_str()?
        .strip_prefix("agentnave-")?
        .strip_suffix(".dist-info")
        .map(str::to_owned)
}

/// Recognize the unified runtime by its installed console-script contract, not an old core binary.
pub(crate) fn unified_service(tools: &Path) -> bool {
    installed_metadata(&tools.join("agentnave"))
        .and_then(|path| std::fs::read_to_string(path.join("entry_points.txt")).ok())
        .is_some_and(|text| {
            text.lines()
                .any(|line| line.trim() == "agentnave-mcp = agentnave.relay:main")
        })
}

pub(crate) fn installed_metadata(env: &Path) -> Option<PathBuf> {
    let mut queue = vec![(env.to_path_buf(), 0)];
    while let Some((dir, depth)) = queue.pop() {
        let Ok(entries) = std::fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().into_owned();
            if name.starts_with("agentnave-") && name.ends_with(".dist-info") {
                return Some(entry.path());
            }
            // lib/python3.x/site-packages on POSIX, Lib/site-packages on Windows.
            if depth < 3 && entry.path().is_dir() && !name.starts_with('.') && name != "bin" {
                queue.push((entry.path(), depth + 1));
            }
        }
    }
    None
}
