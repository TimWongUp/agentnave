use super::*;
use crate::preferences::general::text;
use crate::process::kill_group;

/// PATH for a probe: the CLI's own directory, then the inherited PATH, then the common
/// directories, so `#!/usr/bin/env node` launchers work from an app started by the Finder
/// without overriding the toolchain the inherited PATH selects.
pub(crate) fn search_path(executable: &Path) -> Option<std::ffi::OsString> {
    let inherited = std::env::var_os("PATH").unwrap_or_default();
    let mut dirs: Vec<PathBuf> = executable
        .parent()
        .map(Path::to_path_buf)
        .into_iter()
        .collect();
    for dir in std::env::split_paths(&inherited).chain(common_dirs()) {
        if !dirs.contains(&dir) {
            dirs.push(dir);
        }
    }
    std::env::join_paths(dirs).ok()
}

/// Run a listing command with empty stdin; give up after the timeout.
pub(super) fn command(executable: &Path, args: &[&str]) -> Command {
    configure(Command::new(executable), executable, args)
}

/// The same command started through the user's login shell, so a CLI that reads provider keys
/// from the environment sees the ones set in shell startup files, which an app started from the
/// Dock lacks. The values reach only the CLI; AgentNave never reads them.
pub(super) fn login_command(executable: &Path, args: &[&str]) -> Command {
    let shell = std::env::var_os("SHELL")
        .map(PathBuf::from)
        .filter(|shell| cfg!(unix) && shell.is_absolute());
    let Some((shell, script)) = shell.and_then(|shell| login_exec(&shell).map(|s| (shell, s)))
    else {
        return command(executable, args);
    };
    let mut login = Command::new(shell);
    login.args(["-l", "-c", script]).arg(executable);
    configure(login, executable, args)
}

/// How a login shell hands its arguments to `exec`: fish keeps them in `$argv`, POSIX shells put
/// the first in `$0`. Any other shell starts the CLI directly.
pub(crate) fn login_exec(shell: &Path) -> Option<&'static str> {
    match shell.file_name()?.to_str()? {
        "fish" => Some("exec $argv"),
        "sh" | "bash" | "zsh" | "dash" | "ksh" => Some(r#"exec "$0" "$@""#),
        _ => None,
    }
}

fn configure(mut command: Command, executable: &Path, args: &[&str]) -> Command {
    command
        .args(args)
        .current_dir(crate::temp_dir::usable())
        .stdout(Stdio::piped());
    crate::temp_dir::strip_child_env(&mut command);
    if let Some(path) = search_path(executable) {
        command.env("PATH", path);
    }
    crate::process::hide_window(&mut command);
    // Its own process group, so a timeout also stops descendants holding the pipes.
    #[cfg(unix)]
    std::os::unix::process::CommandExt::process_group(&mut command, 0);
    command
}

/// Send one request line to a CLI serving requests on stdin and return the first JSON line
/// `answers` accepts, then stop the CLI with its group. stdin stays open until then, since these
/// CLIs exit when it closes.
pub(super) fn ask(
    mut command: Command,
    request: &Value,
    answers: impl Fn(&Value) -> bool,
) -> Result<Value, String> {
    let mut child = command
        .stdin(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| {
            text(
                "无法启动该 CLI，请确认它已正确安装并可运行",
                "Failed to launch this CLI; check that it is properly installed and executable",
            )
            .to_owned()
        })?;
    let stdin = child.stdin.take();
    let written = stdin
        .map(|mut stdin| writeln!(stdin, "{request}").map(|()| stdin))
        .transpose();
    let (sender, receiver) = mpsc::channel();
    if let Some(stdout) = child.stdout.take() {
        thread::spawn(move || {
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                if let Ok(value) = serde_json::from_str::<Value>(&line)
                    && sender.send(value).is_err()
                {
                    break;
                }
            }
        });
    }
    let deadline = Instant::now() + TIMEOUT;
    let answer = loop {
        if written.is_err() {
            break Err(text("无法发送请求", "Failed to send request").to_owned());
        }
        match receiver.recv_timeout(deadline.saturating_duration_since(Instant::now())) {
            Ok(value) if answers(&value) => break Ok(value),
            Ok(_) => {}
            Err(mpsc::RecvTimeoutError::Timeout) => {
                let secs = TIMEOUT.as_secs();
                break Err(text(
                    &format!("等待超时（{secs} 秒内未完成），请稍后重试"),
                    &format!("Timed out after {secs}s; try again later"),
                )
                .to_owned());
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                break Err(text(
                    "CLI 没有返回结果，请稍后重试或在终端检查登录状态",
                    "The CLI returned no result; try again later or check its sign-in status in a terminal",
                )
                .to_owned());
            }
        }
    };
    kill_group(&mut child);
    let _ = child.wait();
    answer
}

/// Claude Code's own model picker, from its `initialize` control response with hooks off: every
/// entry but `default`, each with the efforts it offers (none when the model has no effort).
pub(super) fn claude_models(path: &Path) -> Result<Vec<Value>, String> {
    let request = json!({"type": "control_request", "request_id": "agentnave-models",
        "request": {"subtype": "initialize"}});
    let args = [
        "-p",
        "--settings",
        r#"{"disableAllHooks":true}"#,
        "--no-session-persistence",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
    ];
    let response = ask(command(path, &args), &request, |line| {
        line["type"] == "control_response"
    })?;
    let models = claude_picker(&response);
    if models.is_empty() {
        return Err(text("Claude 没有列出模型", "Claude did not list any models").to_owned());
    }
    Ok(models)
}

pub(super) fn claude_picker(response: &Value) -> Vec<Value> {
    let entries = response["response"]["response"]["models"].as_array();
    entries
        .into_iter()
        .flatten()
        .filter_map(|entry| {
            let id = entry["value"].as_str().filter(|id| *id != "default")?;
            let mut listed = model(id, entry["displayName"].as_str().unwrap_or(id), false);
            listed["efforts"] = match &entry["supportedEffortLevels"] {
                Value::Array(levels) => Value::Array(levels.clone()),
                _ => json!([]),
            };
            // An alias such as `opus` keeps its per-model settings under the full ID.
            if let Some(resolved) = entry["resolvedModel"].as_str().filter(|r| *r != id) {
                listed["resolved"] = json!(resolved);
            }
            if entry["supportsFastMode"] == true {
                listed["fast"] = json!(true);
            }
            Some(listed)
        })
        .collect()
}

/// Pi's available models over RPC, as `provider/model` with the thinking levels Pi offers.
pub(super) fn pi_rpc_models(path: &Path) -> Result<Vec<Value>, String> {
    let request = json!({"id": "agentnave-models", "type": "get_available_models"});
    let rpc = login_command(path, &["--mode", "rpc", "--no-session"]);
    let response = ask(rpc, &request, |line| line["id"] == "agentnave-models")?;
    let models = response["data"]["models"]
        .as_array()
        .ok_or_else(|| text("Pi 没有列出模型", "Pi did not list any models"))?;
    Ok(models
        .iter()
        .filter_map(|entry| {
            let id = format!("{}/{}", entry["provider"].as_str()?, entry["id"].as_str()?);
            let mut listed = model(&id, &id, false);
            listed["efforts"] = json!(pi_levels(entry));
            Some(listed)
        })
        .collect())
}

/// Pi's `getSupportedThinkingLevels`: only `off` without reasoning; otherwise every level the
/// model's map does not null out, `xhigh` and `max` only where the map names them.
pub(super) fn pi_levels(entry: &Value) -> Vec<&'static str> {
    if entry["reasoning"] != true {
        return vec!["off"];
    }
    let map = &entry["thinkingLevelMap"];
    ["off", "minimal", "low", "medium", "high", "xhigh", "max"]
        .into_iter()
        .filter(|level| match map.get(level) {
            Some(Value::Null) => false,
            Some(_) => true,
            None => !matches!(*level, "xhigh" | "max"),
        })
        .collect()
}

/// The efforts Grok's model cache lists for one model, `None` when the cache does not know it.
pub(super) fn grok_efforts(cache: &Value, model: &str) -> Option<Vec<String>> {
    let info = &cache["models"].get(model)?["info"];
    let efforts = info["reasoning_efforts"].as_array();
    Some(
        efforts
            .into_iter()
            .flatten()
            .filter_map(|effort| effort["value"].as_str().map(str::to_owned))
            .collect(),
    )
}

/// The `reasoning` settings CodeBuddy's cached product configuration keeps per model
/// (`~/.codebuddy/local_storage/*.info`: a JSON string of base64 gzip JSON): `supportedEfforts`
/// and its default level, `defaultEffort` or `effort`.
pub(super) fn codebuddy_reasoning() -> Map<String, Value> {
    let Some(dir) = codebuddy_dir().map(|dir| dir.join("local_storage")) else {
        return Map::new();
    };
    let entries = std::fs::read_dir(dir).into_iter().flatten().flatten();
    entries
        .filter_map(|entry| {
            let text: String =
                serde_json::from_str(&std::fs::read_to_string(entry.path()).ok()?).ok()?;
            let config = codebuddy_product_config(&text)?;
            (config["productName"].is_string()).then_some(config)
        })
        .flat_map(|config| {
            let models = config["models"].as_array().cloned().unwrap_or_default();
            models.into_iter().filter_map(|model| {
                let reasoning = model["reasoning"].clone();
                reasoning
                    .is_object()
                    .then_some((model["id"].as_str()?.to_owned(), reasoning))
            })
        })
        .collect()
}

pub(super) fn codebuddy_product_config(encoded: &str) -> Option<Value> {
    use base64::Engine;
    let compressed = base64::engine::general_purpose::STANDARD
        .decode(encoded)
        .ok()?;
    let mut text = String::new();
    flate2::read::GzDecoder::new(compressed.as_slice())
        .read_to_string(&mut text)
        .ok()?;
    serde_json::from_str(&text).ok()
}

pub(super) fn run(executable: &Path, args: &[&str]) -> Result<String, String> {
    run_command(command(executable, args))
}

const CODEBUDDY_MAX_CACHE_FILE_BYTES: u64 = 8 * 1024 * 1024;
const CODEBUDDY_MAX_TOTAL_CACHE_BYTES: u64 = 64 * 1024 * 1024;
const CODEBUDDY_MAX_TOOL_VERSIONS_BYTES: u64 = 1024 * 1024;
const CODEBUDDY_TOOLCHAIN_HOMES: [(&str, &str); 4] = [
    ("VOLTA_HOME", ".volta"),
    ("ASDF_DATA_DIR", ".asdf"),
    ("MISE_DATA_DIR", ".local/share/mise"),
    ("FNM_DIR", ".local/share/fnm"),
];

fn is_sensitive_model_field(key: &str) -> bool {
    let lower = key.to_ascii_lowercase();
    lower.contains("apikey")
        || lower.contains("api_key")
        || lower.contains("api-key")
        || lower.contains("secret")
        || lower.contains("token")
        || lower.contains("password")
        || lower.contains("authorization")
        || lower == "cookie"
}

fn blank_secret_value(value: &mut Value) {
    match value {
        Value::String(_) => *value = Value::String(String::new()),
        Value::Array(items) => {
            for item in items {
                blank_secret_value(item);
            }
        }
        Value::Object(map) => {
            for v in map.values_mut() {
                blank_secret_value(v);
            }
        }
        _ => {}
    }
}

fn redact_model_secrets(value: &mut Value) {
    match value {
        Value::Object(map) => {
            for (k, v) in map.iter_mut() {
                if is_sensitive_model_field(k) {
                    blank_secret_value(v);
                } else {
                    redact_model_secrets(v);
                }
            }
        }
        Value::Array(items) => {
            for item in items {
                redact_model_secrets(item);
            }
        }
        _ => {}
    }
}

/// Sanitize a CodeBuddy `local_storage/*.info` blob (JSON string of base64-encoded gzip JSON).
/// Only redacts per-model credential fields (`models[*]` sensitive keys) so product-level auth
/// metadata such as `authentication.attributes.tokenHeader` stays intact.
fn sanitize_codebuddy_info_entry(raw: &[u8]) -> Option<Vec<u8>> {
    use base64::Engine;
    use flate2::Compression;
    use flate2::write::GzEncoder;

    let text = std::str::from_utf8(raw).ok()?;
    let encoded: String = serde_json::from_str(text).ok()?;
    let mut config = codebuddy_product_config(&encoded)?;
    if !config["productName"].is_string() {
        return None;
    }
    if let Some(models) = config.get_mut("models") {
        redact_model_secrets(models);
    }
    let json_bytes = serde_json::to_vec(&config).ok()?;
    let mut encoder = GzEncoder::new(Vec::new(), Compression::default());
    encoder.write_all(&json_bytes).ok()?;
    let compressed = encoder.finish().ok()?;
    let reencoded = base64::engine::general_purpose::STANDARD.encode(compressed);
    serde_json::to_vec(&reencoded).ok()
}

/// Preserve toolchain manager directories and global version configs (Volta, asdf, mise, fnm)
/// before overriding `HOME` and `XDG_CONFIG_HOME` so launcher shims still find their runtimes.
pub(super) fn preserve_toolchain_homes(cmd: &mut Command, real_home: &Path, isolated: &Path) {
    for (var, rel) in CODEBUDDY_TOOLCHAIN_HOMES {
        if std::env::var_os(var).is_some_and(|v| !v.is_empty()) {
            continue;
        }
        let dir = real_home.join(rel);
        if dir.is_dir() {
            cmd.env(var, dir);
        }
    }
    if std::env::var_os("MISE_CONFIG_DIR").is_none_or(|v| v.is_empty()) {
        let xdg_config = std::env::var_os("XDG_CONFIG_HOME")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| real_home.join(".config"));
        let mise_cfg = xdg_config.join("mise");
        if mise_cfg.is_dir() {
            cmd.env("MISE_CONFIG_DIR", mise_cfg);
        }
    }
    if real_home.join(".asdf").is_dir()
        || std::env::var_os("ASDF_DATA_DIR").is_some_and(|v| !v.is_empty())
    {
        for name in [".tool-versions", ".asdfrc"] {
            let src = real_home.join(name);
            if let Ok(meta) = std::fs::metadata(&src)
                && meta.is_file()
                && meta.len() <= CODEBUDDY_MAX_TOOL_VERSIONS_BYTES
            {
                let _ = std::fs::copy(&src, isolated.join(name));
            }
        }
    }
}

/// Read only the non-sensitive region selector from `settings.json`'s `env` block, never copying
/// the file itself (which may hold API keys or unrelated hooks).
fn codebuddy_region_env(source: &Path) -> Option<String> {
    let text = std::fs::read_to_string(source.join("settings.json")).ok()?;
    let parsed: Value = serde_json::from_str(&text).ok()?;
    parsed["env"]["CODEBUDDY_INTERNET_ENVIRONMENT"]
        .as_str()
        .filter(|v| !v.is_empty())
        .map(str::to_owned)
}

/// Copy only CodeBuddy's read-only model catalog cache (secret-redacted `local_storage/*.info` and
/// `models.json`) into an isolated probe config dir so `--help` lists the active region/custom
/// models without exposing credentials (`auth/`, `CodeBuddyExtension/`, or custom model `apiKey`s)
/// or writing probe logs into the real dir.
pub(super) fn seed_codebuddy_model_cache(source: &Path, target: &Path) {
    let mut total_bytes: u64 = 0;
    let src_storage = source.join("local_storage");
    if let Ok(entries) = std::fs::read_dir(&src_storage) {
        let dst_storage = target.join("local_storage");
        if std::fs::create_dir_all(&dst_storage).is_ok() {
            for entry in entries.flatten() {
                let path = entry.path();
                if path.extension().and_then(|ext| ext.to_str()) != Some("info") {
                    continue;
                }
                let Ok(meta) = std::fs::metadata(&path) else {
                    continue;
                };
                if !meta.is_file() || meta.len() > CODEBUDDY_MAX_CACHE_FILE_BYTES {
                    continue;
                }
                if total_bytes.saturating_add(meta.len()) > CODEBUDDY_MAX_TOTAL_CACHE_BYTES {
                    break;
                }
                let Ok(raw) = std::fs::read(&path) else {
                    continue;
                };
                let Some(sanitized) = sanitize_codebuddy_info_entry(&raw) else {
                    continue;
                };
                if std::fs::write(dst_storage.join(entry.file_name()), &sanitized).is_ok() {
                    total_bytes = total_bytes.saturating_add(sanitized.len() as u64);
                }
            }
        }
    }

    let src_models = source.join("models.json");
    if let Ok(meta) = std::fs::metadata(&src_models)
        && meta.is_file()
        && meta.len() <= CODEBUDDY_MAX_CACHE_FILE_BYTES
        && let Ok(raw) = std::fs::read(&src_models)
        && let Ok(mut parsed) = serde_json::from_slice::<Value>(&raw)
    {
        redact_model_secrets(&mut parsed);
        if let Ok(encoded) = serde_json::to_vec(&parsed) {
            let _ = std::fs::write(target.join("models.json"), encoded);
        }
    }
}

/// Build a CodeBuddy probe command whose home and app-data locations point inside `isolated`.
/// CodeBuddy starts an immediate rotating OAuth refresh (`trigger=immediate`) whenever it restores
/// a real credential file, even for `--help`; when that short-lived probe exits in ~50 ms before
/// the refresh writes back, the server has already invalidated the old refresh token.
pub(super) fn codebuddy_command(
    executable: &Path,
    args: &[&str],
    isolated: &Path,
    source_config: Option<&Path>,
) -> Command {
    codebuddy_command_with_home(
        executable,
        args,
        isolated,
        source_config,
        dirs::home_dir().as_deref(),
    )
}

pub(super) fn codebuddy_command_with_home(
    executable: &Path,
    args: &[&str],
    isolated: &Path,
    source_config: Option<&Path>,
    real_home: Option<&Path>,
) -> Command {
    let config_dir = isolated.join(".codebuddy");
    let _ = std::fs::create_dir_all(&config_dir);
    let mut cmd = command(executable, args);
    if let Some(home) = real_home {
        preserve_toolchain_homes(&mut cmd, home, isolated);
    }
    if let Some(source) = source_config {
        seed_codebuddy_model_cache(source, &config_dir);
        if std::env::var_os("CODEBUDDY_INTERNET_ENVIRONMENT").is_none_or(|v| v.is_empty())
            && let Some(region) = codebuddy_region_env(source)
        {
            cmd.env("CODEBUDDY_INTERNET_ENVIRONMENT", region);
        }
    }
    cmd.env("HOME", isolated)
        .env("USERPROFILE", isolated)
        .env_remove("HOMEDRIVE")
        .env_remove("HOMEPATH")
        .env("XDG_DATA_HOME", isolated.join("xdg-data"))
        .env("XDG_CONFIG_HOME", isolated.join("xdg-config"))
        .env("APPDATA", isolated.join("appdata"))
        .env("LOCALAPPDATA", isolated.join("localappdata"))
        .env("CODEBUDDY_CONFIG_DIR", &config_dir)
        .env_remove("CODEBUDDY_DATA_ROOT")
        .env_remove("CODEBUDDY_AUTH_FILE_PATH")
        .env_remove("CODEBUDDY_AUTH_TOKEN")
        .env_remove("CODEBUDDY_API_KEY")
        .env_remove("CODEBUDDY_AUTH_SNAPSHOT_PATH")
        .env_remove("CODEBUDDY_AUTH_SESSION_FILE_DESCRIPTOR")
        .env_remove("CODEBUDDY_API_KEY_FILE_DESCRIPTOR")
        .env_remove("CODEBUDDY_AUTH_TOKEN_FILE_DESCRIPTOR");
    cmd
}

pub(super) fn run_codebuddy(
    executable: &Path,
    args: &[&str],
    copy_model_cache: bool,
) -> Result<String, String> {
    let isolated =
        tempfile::tempdir_in(crate::temp_dir::usable()).map_err(|error| error.to_string())?;
    let source = copy_model_cache.then(codebuddy_dir).flatten();
    run_command(codebuddy_command(
        executable,
        args,
        isolated.path(),
        source.as_deref(),
    ))
}

pub(super) fn run_command(mut command: Command) -> Result<String, String> {
    let mut child = command
        .stdin(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|error| error.to_string())?;
    let (sender, receiver) = mpsc::channel();
    for (stream, pipe) in [
        (
            0,
            child
                .stdout
                .take()
                .map(|p| Box::new(p) as Box<dyn Read + Send>),
        ),
        (
            1,
            child
                .stderr
                .take()
                .map(|p| Box::new(p) as Box<dyn Read + Send>),
        ),
    ] {
        let sender = sender.clone();
        thread::spawn(move || {
            let mut text = Vec::new();
            if let Some(mut pipe) = pipe {
                let _ = pipe.read_to_end(&mut text);
            }
            let _ = sender.send((stream, String::from_utf8_lossy(&text).into_owned()));
        });
    }
    let deadline = Instant::now() + TIMEOUT;
    let status = match crate::process::wait(
        &mut child,
        || Instant::now() < deadline,
        Duration::from_millis(50),
    ) {
        Ok(Some(status)) => status,
        Ok(None) => {
            crate::process::stop(&mut child, false);
            let secs = TIMEOUT.as_secs();
            return Err(text(
                &format!("等待超时（{secs} 秒内未完成），请稍后重试"),
                &format!("Timed out after {secs}s; try again later"),
            )
            .to_owned());
        }
        Err(_) => {
            return Err(text(
                "无法等待 CLI 返回结果，请稍后重试",
                "Failed while waiting for the CLI response; try again later",
            )
            .to_owned());
        }
    };
    // A descendant still holding the pipes a second after the CLI exited is stopped with its
    // group; the group outlives its reaped leader while members remain, so its ID stays reserved.
    let (mut stdout, mut stderr) = (String::new(), String::new());
    let mut received = 0;
    let mut killed = false;
    while received < 2 {
        match receiver.recv_timeout(Duration::from_secs(1)) {
            Ok((0, text)) => stdout = text,
            Ok((_, text)) => stderr = text,
            Err(_) if !killed => {
                kill_group(&mut child);
                killed = true;
                continue;
            }
            Err(_) => break,
        }
        received += 1;
    }
    if status.success() {
        return Ok(stdout);
    }
    let reason = stderr
        .lines()
        .rev()
        .map(str::trim)
        .find(|line| !line.is_empty())
        .map_or_else(
            || {
                text(
                    &format!("退出码 {status}"),
                    &format!("Exit status {status}"),
                )
                .to_owned()
            },
            |line| redact_reason(line).chars().take(200).collect(),
        );
    Err(reason)
}

/// A failure reason with credentials taken out: a value the environment holds under a
/// secret-sounding name first, then the whole line when it still spells out a credential value.
pub(super) fn redact_reason(line: &str) -> String {
    redact_reason_with(line, std::env::vars())
}

pub(super) fn redact_reason_with<I, K, V>(line: &str, env: I) -> String
where
    I: IntoIterator<Item = (K, V)>,
    K: AsRef<str>,
    V: AsRef<str>,
{
    const SECRET_NAMES: [&str; 7] = [
        "token",
        "secret",
        "password",
        "passwd",
        "key",
        "credential",
        "auth",
    ];
    let mut redacted = line.to_owned();
    for (name, value) in env {
        let (name, value) = (name.as_ref(), value.as_ref());
        let named = SECRET_NAMES
            .iter()
            .any(|word| name.to_ascii_lowercase().contains(word));
        if named && value.len() >= 8 && redacted.contains(value) {
            redacted = redacted.replace(value, "[REDACTED]");
        }
    }
    if names_credential(&redacted) {
        "[REDACTED]".to_owned()
    } else {
        redacted
    }
}

/// Whether a line assigns or embeds a credential value (leaving plain notices like
/// "Missing credential" or "No API key configured" readable).
fn names_credential(line: &str) -> bool {
    let lower = line.to_ascii_lowercase();
    assigned_secret(&lower)
        || auth_scheme_token(&lower)
        || url_has_user_info(&lower)
        || token_prefix(line, &lower)
}

fn assigned_secret(lower: &str) -> bool {
    const KEYS: [&str; 12] = [
        "authorization",
        "cookie",
        "password",
        "passwd",
        "secret",
        "credential",
        "private_key",
        "private-key",
        "api_key",
        "api-key",
        "apikey",
        "token",
    ];
    let key_like = |name: &str| {
        KEYS.iter().any(|word| name.contains(word))
            || name == "key"
            || name.ends_with("_key")
            || name.ends_with("-key")
    };
    lower.match_indices(['=', ':']).any(|(at, _)| {
        let left = lower[..at]
            .trim_end()
            .trim_end_matches(['"', '\'', '\\'])
            .rsplit(|c: char| !(c.is_ascii_alphanumeric() || matches!(c, '_' | '-')))
            .next()
            .unwrap_or_default();
        let right = lower[at + 1..]
            .trim_start()
            .trim_start_matches(['"', '\'', '\\']);
        key_like(left) && !right.is_empty() && !right.starts_with("[redacted]")
    })
}

fn auth_scheme_token(lower: &str) -> bool {
    ["bearer ", "basic "].iter().any(|scheme| {
        lower.match_indices(scheme).any(|(at, _)| {
            let before_ok = at == 0 || !lower.as_bytes()[at - 1].is_ascii_alphanumeric();
            let token = lower[at + scheme.len()..]
                .split_whitespace()
                .next()
                .unwrap_or_default();
            before_ok && token.len() >= 6 && token != "[redacted]"
        })
    })
}

/// `scheme://user:password@host` carries a credential before the first path slash.
fn url_has_user_info(line: &str) -> bool {
    line.match_indices("://").any(|(at, _)| {
        let rest = &line[at + 3..];
        rest[..rest.find('/').unwrap_or(rest.len())].contains('@')
    })
}

/// Common key/JWT prefixes (`sk-`, `ghp_`/`github_pat_`, `eyJ...`).
fn token_prefix(raw: &str, lower: &str) -> bool {
    let is_key_char = |c: char| c.is_ascii_alphanumeric() || matches!(c, '_' | '-' | '.');
    let prefixed = [("sk-", 12), ("ghp_", 20), ("github_pat_", 20)]
        .iter()
        .any(|(prefix, min)| {
            lower.match_indices(prefix).any(|(at, _)| {
                let before_ok = at == 0 || !lower.as_bytes()[at - 1].is_ascii_alphanumeric();
                before_ok
                    && lower[at + prefix.len()..]
                        .chars()
                        .take_while(|c| is_key_char(*c))
                        .take(*min)
                        .count()
                        >= *min
            })
        });
    let jwt = raw.match_indices("eyJ").any(|(at, _)| {
        let token: String = raw[at..].chars().take_while(|c| is_key_char(*c)).collect();
        token.split('.').filter(|part| part.len() >= 8).count() >= 3
    });
    prefixed || jwt
}

/// Codex's model list: the catalog its own config names, else the cache it keeps.
///
/// A gateway such as magpie rewrites `model_catalog_json` whenever its providers change, but
/// Codex refreshes `models_cache.json` on its own schedule, so the cache can keep models a
/// provider no longer offers and miss the ones it just added. The catalog wins when both exist.
pub(super) fn codex_models() -> Result<(Vec<Value>, Vec<String>), String> {
    codex_models_in(&codex_home())
}

fn codex_home() -> PathBuf {
    match std::env::var_os("CODEX_HOME") {
        Some(dir) if !dir.is_empty() => PathBuf::from(dir),
        _ => dirs::home_dir().unwrap_or_default().join(".codex"),
    }
}

pub(super) fn codex_models_in(home: &Path) -> Result<(Vec<Value>, Vec<String>), String> {
    if let Some(catalog) = codex_catalog(home)
        && let Ok(text) = std::fs::read_to_string(catalog)
    {
        return parse_codex_cache(&text);
    }
    let content = std::fs::read_to_string(home.join("models_cache.json")).map_err(|_| {
        text(
            "找不到或无法读取 Codex 缓存文件（models_cache.json）；请先打开一次 Codex，再点「刷新模型列表」",
            "Codex cache file (models_cache.json) is missing or unreadable; open Codex once, then click Refresh models",
        )
        .to_owned()
    })?;
    parse_codex_cache(&content)
}

/// The `model_catalog_json` file Codex's `config.toml` points at, resolved against its home the
/// way Codex does; a relative name is relative to `CODEX_HOME`, not the working directory.
fn codex_catalog(home: &Path) -> Option<PathBuf> {
    let text = std::fs::read_to_string(home.join("config.toml")).ok()?;
    let table: toml::Table = text.parse().ok()?;
    let named = table.get("model_catalog_json")?.as_str()?;
    // Codex expands a leading `~` to the user's home before treating the rest as relative.
    let expanded = ["~/", "~\\"]
        .iter()
        .find_map(|prefix| named.strip_prefix(prefix))
        .zip(dirs::home_dir())
        .map(|(rest, user)| user.join(rest));
    let path = Path::new(named);
    Some(match expanded {
        Some(path) => path,
        None if path.is_absolute() => path.to_path_buf(),
        None => home.join(path),
    })
}

pub(super) fn parse_codex_cache(raw: &str) -> Result<(Vec<Value>, Vec<String>), String> {
    let cache: Value = serde_json::from_str(raw).map_err(|_| {
        text(
            "Codex 缓存文件（models_cache.json）格式损坏；请先打开一次 Codex，或删除该文件后刷新",
            "Codex cache file (models_cache.json) is corrupted; open Codex once or delete the file and refresh",
        )
        .to_owned()
    })?;
    let mut entries: Vec<&Value> = cache["models"]
        .as_array()
        .ok_or_else(|| {
            text(
                "Codex 缓存文件（models_cache.json）缺少模型列表；请先打开一次 Codex 后刷新",
                "Codex cache file (models_cache.json) is missing its models list; open Codex once and refresh",
            )
        })?
        .iter()
        .filter(|entry| entry["visibility"].as_str() != Some("hide"))
        .collect();
    entries.sort_by_key(|entry| entry["priority"].as_i64().unwrap_or(i64::MAX));
    let mut levels: Vec<String> = Vec::new();
    let mut models = Vec::new();
    for entry in entries {
        let Some(id) = entry["slug"].as_str().or(entry["id"].as_str()) else {
            continue;
        };
        let label = entry["display_name"].as_str().unwrap_or(id);
        let mut own: Vec<&str> = Vec::new();
        for level in entry["supported_reasoning_levels"]
            .as_array()
            .into_iter()
            .flatten()
        {
            if let Some(effort) = level["effort"].as_str().or(level.as_str())
                && !own.contains(&effort)
            {
                own.push(effort);
                if !levels.iter().any(|known| known == effort) {
                    levels.push(effort.to_owned());
                }
            }
        }
        let mut listed = model(id, label, false);
        // Per-model efforts where the cache knows them; the provider list is the fallback.
        if entry["supported_reasoning_levels"].is_array() {
            listed["efforts"] = json!(own);
        }
        if let Some(level) = entry["default_reasoning_level"].as_str() {
            listed["effort"] = json!(level);
        }
        // The Fast tier's id; `ultrafast` and other tiers are not offered (ADR-0171).
        if entry["service_tiers"]
            .as_array()
            .is_some_and(|tiers| tiers.iter().any(|tier| tier["id"] == "priority"))
        {
            listed["fast"] = json!(true);
        }
        models.push(listed);
    }
    let rank = |effort: &String| {
        EFFORT_ORDER
            .iter()
            .position(|known| known == effort)
            .unwrap_or(EFFORT_ORDER.len())
    };
    levels.sort_by_key(rank);
    crate::model_aliases::annotate("codex", &mut models, "id");
    Ok((models, levels))
}

/// `grok models`: the entries under "Available models:", `(default)` marking the default.
pub(super) fn grok_models(text: &str) -> Vec<Value> {
    let mut models = Vec::new();
    let mut listing = false;
    for line in text.lines() {
        let line = line.trim();
        if line.starts_with("Available models:") {
            listing = true;
            continue;
        }
        if !listing {
            continue;
        }
        let Some(entry) = line
            .strip_prefix('*')
            .or_else(|| line.strip_prefix('-'))
            .map(str::trim)
        else {
            if !models.is_empty() {
                break;
            }
            continue;
        };
        let (id, default) = match entry.strip_suffix("(default)") {
            Some(id) => (id.trim(), true),
            None => (entry, false),
        };
        if !id.is_empty() {
            models.push(model(id, id, default));
        }
    }
    models
}

/// `agy models`: one `id<TAB>label` per line; progress lines carry no tab.
pub(super) fn agy_models(text: &str) -> Vec<Value> {
    text.lines()
        .filter_map(|line| line.split_once('\t'))
        .filter(|(id, _)| !id.trim().is_empty())
        .map(|(id, label)| {
            let label = label.trim();
            model(
                id.trim(),
                if label.is_empty() { id.trim() } else { label },
                false,
            )
        })
        .collect()
}

/// `pi --list-models`: a table whose provider and model columns form `provider/model`.
pub(super) fn pi_models(text: &str) -> Vec<Value> {
    let mut lines = text.lines().skip_while(|line| {
        let mut columns = line.split_whitespace();
        !(columns.next() == Some("provider") && columns.next() == Some("model"))
    });
    if lines.next().is_none() {
        return Vec::new();
    }
    lines
        .filter_map(|line| {
            let mut columns = line.split_whitespace();
            Some(format!("{}/{}", columns.next()?, columns.next()?))
        })
        .map(|id| model(&id, &id, false))
        .collect()
}

/// `codebuddy --help`: the list in "Currently supported: (…)" under `--model`.
pub(super) fn codebuddy_models(text: &str) -> Vec<Value> {
    // Help text may wrap at any space, including inside the marker.
    let text = text.split_whitespace().collect::<Vec<_>>().join(" ");
    let Some(start) = text.find("Currently supported: (") else {
        return Vec::new();
    };
    let rest = &text[start + "Currently supported: (".len()..];
    let Some(end) = rest.find(')') else {
        return Vec::new();
    };
    rest[..end]
        .split(',')
        .map(str::trim)
        .filter(|id| !id.is_empty())
        .enumerate()
        // The first supported model is the one CodeBuddy runs without `--model`.
        .map(|(index, id)| model(id, id, index == 0))
        .collect()
}
