//! CLI maintenance belongs to the App and follows the detected installation (ADR-0055).
mod codex;
mod install;
mod latest;
mod locks;
#[cfg(test)]
mod tests;

use super::same_path;
use crate::preferences::general::text;
use latest::{Channel, cached, newer};
use serde_json::{Value, json};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::{LazyLock, Mutex};
use std::time::Duration;

static UPDATING: LazyLock<locks::Updates> = LazyLock::new(locks::Updates::default);
const UPDATE_TIMEOUT: Duration = Duration::from_secs(10 * 60);

#[derive(Debug)]
struct Plan {
    program: PathBuf,
    args: Vec<String>,
    command: String,
    via: &'static str,
    channel: Channel,
    environment: locks::Environment,
}

pub(crate) fn state(codex_source: &(impl Fn() -> Option<String> + Sync)) -> Value {
    snapshot(&super::detected(false, codex_source), cached)
}

pub(crate) fn install_commands() -> Value {
    install::commands(std::env::consts::OS)
}

fn snapshot(all: &Value, query: impl Fn(&Channel) -> Option<String> + Sync) -> Value {
    let clis: serde_json::Map<String, Value> = std::thread::scope(|scope| {
        let probes: Vec<_> = crate::providers::PROVIDERS
            .into_iter()
            .filter(|provider| all[provider]["installed"] == true)
            .map(|provider| {
                let query = &query;
                (
                    provider,
                    scope.spawn(move || {
                        if provider == "codex" {
                            codex::state(&all[provider], &codex::paths(&all[provider]), query)
                        } else {
                            cli_state(provider, &all[provider], query)
                        }
                    }),
                )
            })
            .collect();
        probes
            .into_iter()
            .map(|(provider, probe)| {
                let state = probe.join().unwrap_or_else(|_| {
                    json!({
                        "version": all[provider]["version"], "latest": null,
                        "update": false, "via": null, "command": null
                    })
                });
                (provider.to_owned(), state)
            })
            .collect()
    });
    json!({"clis": clis})
}

fn cli_state(provider: &str, info: &Value, query: impl Fn(&Channel) -> Option<String>) -> Value {
    let plan = info["path"]
        .as_str()
        .and_then(|p| install::identify(provider, Path::new(p)));
    let latest = plan.as_ref().and_then(|plan| query(&plan.channel));
    let available = latest
        .as_deref()
        .zip(info["version"].as_str())
        .is_some_and(|(a, b)| newer(a, b));
    json!({"version": info["version"], "latest": latest, "update": available,
        "via": plan.as_ref().map(|p| p.via), "command": plan.as_ref().map(|p| &p.command)})
}

/// Only a Codex standalone installation can be selected; paths never come from a request.
pub(crate) fn validate_target(
    provider: &str,
    target: Option<&Value>,
) -> Result<Option<&'static str>, String> {
    match target {
        None => Ok(None),
        Some(Value::String(target)) if provider == "codex" && target == "standalone" => {
            Ok(Some("standalone"))
        }
        _ => Err(text(
            "target 仅支持 Codex 的 standalone；桌面内置 CLI 请更新所属桌面应用",
            "target only supports Codex standalone; update bundled desktop CLIs through their desktop app",
        )
        .into()),
    }
}

pub(crate) fn update(
    provider: &str,
    target: Option<&str>,
    codex_source: &(impl Fn() -> Option<String> + Sync),
) -> Result<Value, String> {
    if crate::PREVIEW {
        return Err(text("预览版不执行 CLI 更新", "Preview builds do not update CLIs").into());
    }
    let path = match (provider, target) {
        ("codex", Some("standalone")) => super::locate::standalone_codex(),
        (_, None) => super::locate::find(match provider {
            "deepseek" => "dsh",
            "antigravity" => "agy",
            other => other,
        }),
        _ => {
            return Err(text(
                "target 仅支持 Codex 的 standalone",
                "target only supports Codex standalone",
            )
            .into());
        }
    }
    .ok_or_else(|| {
        text(
            "未找到此 CLI 安装来源",
            "Could not find this CLI installation",
        )
    })?;
    update_at(
        provider,
        &path,
        crate::PREVIEW,
        &UPDATING,
        &super::CACHE,
        cached,
        UPDATE_TIMEOUT,
    )?;
    Ok(state(codex_source))
}

fn read_version(path: &Path) -> Option<String> {
    super::run(path, &["--version"])
        .ok()
        .and_then(|out| super::version_of(&out))
}

pub(super) fn read_version_for(provider: &str, path: &Path) -> Option<String> {
    let output = if provider == "codebuddy" {
        super::run_codebuddy(path, &["--version"], false)
    } else {
        super::run(path, &["--version"])
    };
    output.ok().and_then(|out| super::version_of(&out))
}

fn update_at(
    provider: &str,
    path: &Path,
    preview: bool,
    locks: &locks::Updates,
    cache: &Mutex<super::DetectionCache>,
    query: impl Fn(&Channel) -> Option<String>,
    timeout: Duration,
) -> Result<String, String> {
    let mut claim = locks.claim(preview, provider)?;
    let plan = install::identify(provider, path).ok_or_else(|| {
        text(
            "无法安全更新此 CLI；桌面内置 CLI 请更新所属桌面应用",
            "Cannot safely update this CLI; update bundled desktop CLIs through their desktop app",
        )
    })?;
    claim.environment(&plan.environment);
    // Read and verify this installation directly. A parallel global detection refresh may
    // contain another installation or an old version and must never decide update success.
    let current = read_version_for(provider, path)
        .ok_or_else(|| text("无法读取当前版本", "Failed to read current version"))?;
    let latest = query(&plan.channel)
        .ok_or_else(|| text("无法查询最新版本", "Failed to check the latest version"))?;
    if !newer(&latest, &current) {
        return Err(text("没有可用的新版", "No newer version available").into());
    }
    execute(&plan, timeout)?;
    let after = read_version_for(provider, path);
    verify(&plan.command, &current, after.as_deref(), &latest)?;
    let after = after.expect("verified version");
    if provider == "codex" {
        codex::remember(path, Some(after.clone()));
    }
    // Also protect in-flight full probes; never wait for model probes or update other paths.
    cache
        .lock()
        .unwrap_or_else(|p| p.into_inner())
        .remember(provider, path, &after);
    Ok(after)
}

fn verify(command: &str, before: &str, after: Option<&str>, latest: &str) -> Result<(), String> {
    match after {
        Some(after) if after != before || !newer(latest, after) => Ok(()),
        Some(after) => Err(text(
            &format!("{command}: 仍是旧版本 {after}（最新 {latest}）"),
            &format!("{command}: still on older version {after} (latest {latest})"),
        )
        .to_owned()),
        None => Err(text(
            &format!("{command}: 更新后无法读取版本"),
            &format!("{command}: failed to read version after update"),
        )
        .to_owned()),
    }
}

fn execute(plan: &Plan, timeout: Duration) -> Result<(), String> {
    let args: Vec<_> = plan.args.iter().map(String::as_str).collect();
    let mut command = super::probe::command(&plan.program, &args);
    command.stdin(Stdio::null()).env("NO_COLOR", "1");
    let output = crate::process::output(command, timeout).map_err(|error| {
        let detail = match error {
            crate::process::OutputError::Io(e) => e.to_string(),
            crate::process::OutputError::Timeout => text("更新超时", "Update timed out").into(),
            crate::process::OutputError::Reader => {
                text("无法读取更新输出", "Failed to read update output").into()
            }
        };
        format!("{}: {detail}", plan.command)
    })?;
    if output.status.success() {
        return Ok(());
    }
    let combined = format!(
        "{}\n{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    let tail = error_tail(&combined);
    Err(format!(
        "{}: {}",
        plan.command,
        if tail.is_empty() {
            text("更新命令失败", "Update command failed")
        } else {
            &tail
        }
    ))
}

fn npm_error_body(line: &str) -> Option<&str> {
    line.strip_prefix("npm error ")
        .or_else(|| line.strip_prefix("npm ERR! "))
}

fn is_npm_error_heading(body: &str) -> bool {
    let body = body.trim_start();
    let Some(colon) = body.find(':') else {
        return false;
    };
    let head = &body[..colon];
    let name = head
        .split_once(" [")
        .filter(|(_, code)| code.ends_with(']'))
        .map_or(head, |(name, _)| name);
    name.ends_with("Error") && name.chars().all(|c| c.is_ascii_alphabetic())
}

fn is_npm_meta_line(body: &str) -> bool {
    let body = body.trim_start();
    body.is_empty()
        || body.starts_with("code ")
        || body.starts_with("path ")
        || body.starts_with("syscall ")
        || body.starts_with("errno ")
        || body.starts_with("command ")
        || body.starts_with("A complete log")
}

fn error_tail(text: &str) -> String {
    const ERROR_LINES: usize = 3;
    // CSI (colors/cursor controls), OSC (titles/hyperlinks), and two-byte escapes.
    let mut clean = String::new();
    let mut chars = text.chars().peekable();
    while let Some(c) = chars.next() {
        if c != '\u{1b}' {
            clean.push(c);
            continue;
        }
        match chars.next() {
            Some('[') => {
                for c in chars.by_ref() {
                    if ('@'..='~').contains(&c) {
                        break;
                    }
                }
            }
            Some(']') => {
                while let Some(c) = chars.next() {
                    if c == '\u{7}' || (c == '\u{1b}' && chars.peek() == Some(&'\\')) {
                        if c == '\u{1b}' {
                            chars.next();
                        }
                        break;
                    }
                }
            }
            _ => {}
        }
    }
    let lines: Vec<_> = clean
        .lines()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .collect();
    let start = lines
        .iter()
        .rposition(|line| line.starts_with("Error:"))
        .or_else(|| {
            lines
                .iter()
                .position(|line| npm_error_body(line).is_some_and(is_npm_error_heading))
        })
        .or_else(|| {
            lines
                .iter()
                .position(|line| npm_error_body(line).is_some_and(|body| !is_npm_meta_line(body)))
        })
        .or_else(|| lines.iter().position(|line| npm_error_body(line).is_some()));
    if let Some(start) = start {
        lines[start..(start + ERROR_LINES).min(lines.len())].join("\n")
    } else {
        lines[lines.len().saturating_sub(ERROR_LINES)..].join("\n")
    }
}

pub(crate) fn request(
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
    codex_source: &(impl Fn() -> Option<String> + Sync),
) -> crate::response::Response {
    use crate::response::{Response, post};
    if path == "/app/cli-updates" || path == "/app/cli-install-commands" {
        if method != "GET" {
            return Response::error(405, text("此路由只接受 GET", "This route only accepts GET"));
        }
        return Response::json(&if path == "/app/cli-install-commands" {
            crate::detect::update::install_commands()
        } else {
            crate::detect::update::state(codex_source)
        });
    }
    post(method, action, body, |payload| {
        let Some(provider) = payload["provider"]
            .as_str()
            .filter(|p| crate::providers::PROVIDERS.contains(p))
        else {
            return Response::error(
                400,
                text("需要有效的 CLI 名称", "A valid CLI name is required"),
            );
        };
        let target = match crate::detect::update::validate_target(provider, payload.get("target")) {
            Ok(target) => target,
            Err(error) => return Response::error(400, &error),
        };
        match crate::detect::update::update(provider, target, codex_source) {
            Ok(state) => Response::json(&state),
            Err(error) => Response::error(400, &error),
        }
    })
}
