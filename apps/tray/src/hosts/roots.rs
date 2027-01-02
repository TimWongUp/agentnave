//! Cached, fixed-script login-shell discovery. Output is data, never executable input.
use super::{Context, atomic};
use crate::config_paths::safe_path;
use crate::preferences::general::text;
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    fs,
    io::Read,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    time::{Duration, Instant},
};

pub(super) const VARIABLES: &[&str] = &[
    "CODEX_HOME",
    "CLAUDE_CONFIG_DIR",
    "CODEBUDDY_CONFIG_DIR",
    "WORKBUDDY_CONFIG_DIR",
    "PI_CODING_AGENT_DIR",
    "GROK_HOME",
    "HERMES_HOME",
    "OPENCODE_CONFIG_DIR",
    "DSH_HOME",
    "T3CODE_HOME",
    "UV_TOOL_DIR",
    "UV_TOOL_BIN_DIR",
    "XDG_BIN_HOME",
    "XDG_DATA_HOME",
    "XDG_CONFIG_HOME",
];
pub(super) const NETWORK_VARIABLES: &[&str] = &[
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
    "ALL_PROXY",
    "all_proxy",
    "NO_PROXY",
    "no_proxy",
    "UV_DEFAULT_INDEX",
    "UV_INDEX",
    "UV_INDEX_URL",
    "UV_EXTRA_INDEX_URL",
    "UV_PYTHON_INSTALL_MIRROR",
    "UV_PYPY_INSTALL_MIRROR",
    "PIP_INDEX_URL",
    "PIP_EXTRA_INDEX_URL",
];
pub(crate) type Shell = Result<BTreeMap<String, String>, String>;

/// Windows environment names are case-insensitive even after copying them into a map.
pub(super) fn env_value<'a>(values: &'a BTreeMap<String, String>, key: &str) -> Option<&'a String> {
    values
        .get(key)
        .or_else(|| {
            if cfg!(windows) {
                values
                    .iter()
                    .find(|(name, _)| name.eq_ignore_ascii_case(key))
                    .map(|(_, value)| value)
            } else {
                None
            }
        })
        // An empty variable sets nothing, so a login shell's value still counts.
        .filter(|value| !value.trim().is_empty())
}

pub(super) fn probe(context: &Context) -> Shell {
    // Windows has no login shell: the app's own environment is already the user's.
    if cfg!(windows) {
        return Ok(BTreeMap::new());
    }
    let shell = context
        .env
        .get("SHELL")
        .filter(|p| Path::new(p).is_absolute())
        .ok_or(text(
            "登录 shell 未知，根目录尚未确认",
            "Unknown login shell. Root directories are unconfirmed",
        ))?;
    let script = VARIABLES
        .iter()
        .chain(NETWORK_VARIABLES.iter())
        .map(|name| format!("printf '%s\\0%s\\0' '{name}' \"${{{name}-}}\"\n"))
        .collect::<String>();
    let out = tempfile::tempfile_in(crate::temp_dir::usable()).map_err(|_| {
        text(
            "无法暂存 shell 探测结果",
            "Cannot store the shell probe results temporarily",
        )
    })?;
    let env = crate::temp_dir::sanitize_env_map(&context.env);
    let mut command = Command::new(shell);
    // A non-interactive login shell reads ~/.zshenv and ~/.zprofile but not ~/.zshrc, so root
    // variables exported only in ~/.zshrc are invisible here (Dock and terminal launches differ).
    command
        .args(["-l", "-c", &script])
        .env_clear()
        .envs(&env)
        .env("HOME", &context.home)
        .current_dir(crate::temp_dir::usable())
        .stdin(Stdio::null())
        .stdout(
            out.try_clone()
                .map_err(|_| text("无法探测 shell", "Cannot probe the shell"))?,
        )
        .stderr(Stdio::null());
    #[cfg(unix)]
    std::os::unix::process::CommandExt::process_group(&mut command, 0);
    crate::process::hide_window(&mut command);
    let mut child = command
        .spawn()
        .map_err(|_| text("无法启动登录 shell", "Cannot start the login shell"))?;
    let started = Instant::now();
    match crate::process::wait(
        &mut child,
        || started.elapsed() < Duration::from_secs(3),
        Duration::from_millis(15),
    ) {
        Ok(Some(status)) if status.success() => {}
        Ok(Some(_)) => return Err(text("登录 shell 探测失败", "Login shell probe failed").into()),
        _ => {
            crate::process::stop(&mut child, true);
            return Err(text(
                "登录 shell 探测超时，根目录尚未确认",
                "The login shell probe timed out. Root directories are unconfirmed",
            )
            .into());
        }
    }
    use std::io::{Seek, SeekFrom};
    let mut out = out;
    out.seek(SeekFrom::Start(0))
        .map_err(|_| text("无法读取探测结果", "Cannot read the probe results"))?;
    let mut bytes = Vec::new();
    out.take(65537)
        .read_to_end(&mut bytes)
        .map_err(|_| text("无法读取探测结果", "Cannot read the probe results"))?;
    if bytes.len() > 65536 {
        return Err(text("登录 shell 输出过大", "Login shell output is too large").into());
    }
    let output = String::from_utf8(bytes).map_err(|_| {
        text(
            "登录 shell 输出编码无效",
            "Invalid login shell output encoding",
        )
    })?;
    let mut values = BTreeMap::new();
    let mut seen = std::collections::BTreeSet::new();
    let parts: Vec<_> = output.split('\0').collect();
    for pair in parts.as_chunks::<2>().0 {
        if VARIABLES.contains(&pair[0]) {
            seen.insert(pair[0]);
            if Path::new(pair[1]).is_absolute() && !pair[1].contains('\n') {
                values.insert(pair[0].into(), pair[1].into());
            }
        } else if NETWORK_VARIABLES.contains(&pair[0])
            && !pair[1].is_empty()
            && !pair[1].contains('\n')
        {
            values.insert(pair[0].into(), pair[1].into());
        }
    }
    if seen.len() != VARIABLES.len() {
        return Err(text(
            "登录 shell 输出不完整，根目录尚未确认",
            "Login shell output is incomplete. Root directories are unconfirmed",
        )
        .into());
    }
    Ok(values)
}

#[derive(Clone)]
pub(super) struct Root {
    pub path: PathBuf,
    pub source: &'static str,
    pub confirmed: bool,
}
pub(super) fn resolve(
    context: &Context,
    settings: &Value,
    shell: Option<&Shell>,
    id: &str,
    var: Option<&str>,
    default: PathBuf,
) -> Root {
    if let Some(path) = settings[id]["root"]
        .as_str()
        .filter(|p| Path::new(p).is_absolute())
    {
        return Root {
            path: path.into(),
            source: "user",
            confirmed: true,
        };
    }
    if let Some(path) = var
        .and_then(|v| env_value(&context.env, v))
        .filter(|p| Path::new(p).is_absolute())
    {
        return Root {
            path: path.into(),
            source: "env",
            confirmed: true,
        };
    }
    if let Some(path) = var.and_then(|v| {
        shell
            .and_then(|s| s.as_ref().ok())
            .and_then(|vars| vars.get(v))
    }) {
        return Root {
            path: path.into(),
            source: "shell",
            confirmed: true,
        };
    }
    Root {
        path: default,
        source: "default",
        confirmed: shell.is_some_and(Result::is_ok),
    }
}
pub(super) fn load(context: &Context) -> Result<Value, String> {
    let path = context.app.join("hosts.json");
    safe_path(&path, &context.home)?;
    let display = path.display();
    let value = match fs::read(&path) {
        Ok(bytes) => serde_json::from_slice::<Value>(&bytes).map_err(|_| {
            text(
                &format!(
                    "主管接入设置（{display}）格式损坏，请修复该文件（或删除恢复默认）后点「刷新检测」"
                ),
                &format!(
                    "The Supervisor connection settings file ({display}) is corrupt. Repair it or delete it to restore defaults, then click Refresh"
                ),
            ).to_owned()
        })?,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => json!({}),
        Err(_) => {
            return Err(text(
                &format!(
                    "无法读取主管接入设置（{display}），请检查文件权限后点「刷新检测」"
                ),
                &format!(
                    "Cannot read the Supervisor connection settings ({display}). Check file permissions, then click Refresh"
                ),
            ).to_owned());
        }
    };
    if !value.is_object()
        || value.as_object().unwrap().values().any(|v| {
            !v.is_object()
                || v.get("root")
                    .is_some_and(|p| !p.as_str().is_some_and(|p| Path::new(p).is_absolute()))
        })
    {
        return Err(text(
            &format!(
                "主管接入设置（{display}）内容无效，请修复该文件（或删除恢复默认）后点「刷新检测」"
            ),
            &format!(
                "The Supervisor connection settings ({display}) are invalid. Repair the file or delete it to restore defaults, then click Refresh"
            ),
        ).to_owned());
    }
    Ok(value)
}
pub(super) fn save(context: &Context, value: &Value) -> Result<(), String> {
    let path = context.app.join("hosts.json");
    safe_path(&path, &context.home)?;
    atomic(&path, &serde_json::to_vec_pretty(value).unwrap())
}
