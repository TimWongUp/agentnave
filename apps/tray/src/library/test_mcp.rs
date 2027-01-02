//! Manual local stdio MCP connection tester (`POST /app/bots/library/mcps/test`).

use super::{LibraryMcp, command_self_invokes, read_keys, read_library, valid_mcp};
use crate::preferences::general::text;
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Write};
use std::path::Path;
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

const TEST_TIMEOUT: Duration = Duration::from_secs(10);
const TOOL_WARNING_THRESHOLD: usize = 30;

struct TestTarget {
    command: String,
    args: Vec<String>,
    env: BTreeMap<String, String>,
    secrets: Vec<String>,
    cwd: Option<String>,
}

fn redact_secrets(text: &str, secrets: &[String]) -> String {
    let mut out = text.to_owned();
    for secret in secrets {
        if !secret.is_empty() {
            out = out.replace(secret.as_str(), "[REDACTED]");
        }
    }
    out
}

fn resolve_target(root: &Path, payload: &Value) -> Result<TestTarget, (u16, String)> {
    let library = read_library(root).map_err(|e| (409, e))?;
    let keys = read_keys(root).map_err(|e| (409, e))?;

    if let Some(mcp_val) = payload.get("mcp") {
        let mcp: LibraryMcp = serde_json::from_value(mcp_val.clone()).map_err(|_| {
            (
                400,
                text("MCP 配置格式错误", "Invalid MCP configuration").to_owned(),
            )
        })?;
        valid_mcp(&mcp).map_err(|e| (400, e))?;
        let in_library = library.mcps.iter().any(|item| item.id == mcp.id);
        let mut merged_env = mcp.env.clone();
        let mut secrets = Vec::new();
        if !crate::PREVIEW {
            if in_library && let Some(stored) = keys.mcps.get(&mcp.id) {
                for key in &mcp.secret_env_keys {
                    if let Some(val) = stored.get(key) {
                        merged_env.insert(key.clone(), val.clone());
                        secrets.push(val.clone());
                    }
                }
            }
            if let Some(inline_secrets) = payload.get("secret_values").and_then(Value::as_object) {
                for key in &mcp.secret_env_keys {
                    if let Some(val) = inline_secrets
                        .get(key)
                        .and_then(Value::as_str)
                        .filter(|s| !s.is_empty() && !s.contains('\0'))
                    {
                        merged_env.insert(key.clone(), val.to_owned());
                        secrets.push(val.to_owned());
                    }
                }
            }
        }
        return Ok(TestTarget {
            command: mcp.command,
            args: mcp.args,
            env: merged_env,
            secrets,
            cwd: mcp.cwd,
        });
    }

    let id = payload
        .get("id")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| {
            (
                400,
                text(
                    "缺少要测试的 MCP ID",
                    "Specify the ID of the MCP server to test",
                )
                .to_owned(),
            )
        })?;
    let mcp = library.mcps.iter().find(|m| m.id == id).ok_or_else(|| {
        (
            404,
            text("找不到指定的 MCP", "MCP server not found").to_owned(),
        )
    })?;
    if command_self_invokes(&mcp.command, &mcp.args) {
        return Err((
            400,
            text(
                "禁止测试指向 AgentNave 自身的命令",
                "Cannot test a command that invokes AgentNave itself",
            )
            .to_owned(),
        ));
    }
    let mut merged_env = mcp.env.clone();
    let mut secrets = Vec::new();
    if !crate::PREVIEW
        && let Some(stored) = keys.mcps.get(&mcp.id)
    {
        for key in &mcp.secret_env_keys {
            if let Some(val) = stored.get(key) {
                merged_env.insert(key.clone(), val.clone());
                secrets.push(val.clone());
            }
        }
    }
    Ok(TestTarget {
        command: mcp.command.clone(),
        args: mcp.args.clone(),
        env: merged_env,
        secrets,
        cwd: mcp.cwd.clone(),
    })
}

fn recv_jsonrpc_response(
    rx: &mpsc::Receiver<Result<String, String>>,
    expected_id: u64,
    deadline: Instant,
    secrets: &[String],
) -> Result<Value, String> {
    loop {
        let now = Instant::now();
        if now >= deadline {
            return Err(text(
                "连接超时（10 秒内未收到 MCP 响应）",
                "Connection timed out (no MCP response within 10 seconds)",
            )
            .to_owned());
        }
        let remain = deadline.saturating_duration_since(now);
        match rx.recv_timeout(remain) {
            Ok(Ok(line)) => {
                let trimmed = line.trim();
                if trimmed.is_empty() {
                    continue;
                }
                let Ok(msg) = serde_json::from_str::<Value>(trimmed) else {
                    continue;
                };
                if msg.get("id").and_then(Value::as_u64) == Some(expected_id) {
                    if let Some(err) = msg.get("error") {
                        let raw_detail = err
                            .get("message")
                            .and_then(Value::as_str)
                            .unwrap_or(text("MCP 返回错误", "MCP server returned an error"));
                        let safe_detail = redact_secrets(raw_detail, secrets);
                        return Err(format!(
                            "{}{safe_detail}",
                            text("MCP 返回错误：", "MCP server returned an error: ")
                        ));
                    }
                    return Ok(msg);
                }
            }
            Ok(Err(err)) => return Err(err),
            Err(mpsc::RecvTimeoutError::Timeout) => {
                return Err(text(
                    "连接超时（10 秒内未收到 MCP 响应）",
                    "Connection timed out (no MCP response within 10 seconds)",
                )
                .to_owned());
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                return Err(text(
                    "MCP 进程在完成握手前已退出",
                    "The MCP process exited before the handshake finished",
                )
                .to_owned());
            }
        }
    }
}

pub(crate) fn test_stdio_mcp(root: &Path, payload: &Value) -> Result<Value, (u16, String)> {
    let target = resolve_target(root, payload)?;
    let mut cmd = Command::new(&target.command);
    cmd.args(&target.args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    for (k, v) in &target.env {
        cmd.env(k, v);
    }
    if let Some(cwd) = &target.cwd {
        cmd.current_dir(cwd);
    }

    // Spawn inside a managed process tree (Unix process group / Windows suspended-create
    // kill-on-close Job Object per AGENTS.md) so wrappers & grandchildren are always reaped.
    let (mut child, mut tree) = match crate::process::spawn_process_tree(&mut cmd) {
        Ok(pair) => pair,
        Err(err) => {
            return Ok(json!({
                "ok": false,
                "tool_count": 0,
                "tools": [],
                "warning": null,
                "error": format!("{}{}", text("无法启动 MCP 进程：", "Cannot start the MCP process: "), err.kind()),
            }));
        }
    };

    let Some(mut stdin) = child.stdin.take() else {
        tree.terminate();
        crate::process::stop(&mut child, true);
        return Ok(json!({
            "ok": false,
            "tool_count": 0,
            "tools": [],
            "warning": null,
            "error": text("无法打开子进程标准输入", "Cannot open the child process's standard input"),
        }));
    };
    let Some(stdout) = child.stdout.take() else {
        drop(stdin);
        tree.terminate();
        crate::process::stop(&mut child, true);
        return Ok(json!({
            "ok": false,
            "tool_count": 0,
            "tools": [],
            "warning": null,
            "error": text("无法打开子进程标准输出", "Cannot open the child process's standard output"),
        }));
    };

    let (tx, rx) = mpsc::channel::<Result<String, String>>();
    // Intentionally detached after cleanup: if any escaped grandchild still holds stdout, we must
    // never block the tray request thread waiting on `join()`.
    let _reader_handle = thread::spawn(move || {
        let mut reader = BufReader::new(stdout);
        let mut line = String::new();
        loop {
            line.clear();
            match reader.read_line(&mut line) {
                Ok(0) => break,
                Ok(_) => {
                    if tx.send(Ok(line.clone())).is_err() {
                        break;
                    }
                }
                Err(_) => {
                    let _ = tx.send(Err(
                        text("读取 MCP 输出失败", "Failed to read MCP output").to_owned()
                    ));
                    break;
                }
            }
        }
    });

    let deadline = Instant::now() + TEST_TIMEOUT;
    let outcome = (|| -> Result<Vec<String>, String> {
        let init_req = json!({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": { "name": "agentnave-test", "version": env!("CARGO_PKG_VERSION") }
            }
        });
        writeln!(stdin, "{init_req}")
            .map_err(|_| "Failed to write the initialize request".to_owned())?;
        stdin
            .flush()
            .map_err(|_| "Failed to flush the initialize request".to_owned())?;
        let _ = recv_jsonrpc_response(&rx, 1, deadline, &target.secrets)?;

        let initialized = json!({
            "jsonrpc": "2.0",
            "method": "notifications/initialized"
        });
        writeln!(stdin, "{initialized}")
            .map_err(|_| "Failed to write the initialized notification".to_owned())?;
        let list_req = json!({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {}
        });
        writeln!(stdin, "{list_req}")
            .map_err(|_| "Failed to write the tools/list request".to_owned())?;
        stdin
            .flush()
            .map_err(|_| "Failed to flush the tools/list request".to_owned())?;
        let list_resp = recv_jsonrpc_response(&rx, 2, deadline, &target.secrets)?;

        let tools = list_resp
            .get("result")
            .and_then(|r| r.get("tools"))
            .and_then(Value::as_array)
            .map(|items| {
                items
                    .iter()
                    .filter_map(|item| {
                        item.get("name")
                            .and_then(Value::as_str)
                            .map(|name| redact_secrets(name, &target.secrets))
                    })
                    .collect::<Vec<_>>()
            })
            .unwrap_or_default();
        Ok(tools)
    })();

    drop(stdin);
    drop(rx);
    tree.terminate();
    crate::process::stop(&mut child, true);

    match outcome {
        Ok(tools) => {
            let tool_count = tools.len();
            let warning = if tool_count > TOOL_WARNING_THRESHOLD {
                Some(text(
                    "该 MCP 暴露了较多工具，同时勾选多个可能会占用较多上下文",
                    "This MCP server exposes many tools. Enabling several servers may use a large share of the context window",
                ))
            } else {
                None
            };
            Ok(json!({
                "ok": true,
                "tool_count": tool_count,
                "tools": tools,
                "warning": warning,
                "error": null,
            }))
        }
        Err(error) => Ok(json!({
            "ok": false,
            "tool_count": 0,
            "tools": [],
            "warning": null,
            "error": redact_secrets(&error, &target.secrets),
        })),
    }
}
