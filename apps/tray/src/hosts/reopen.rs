//! User-facing guidance and the three native background-copy actions.
use super::*;

pub(super) fn instructions(host: &Host) -> Value {
    if split::is_t3_antigravity_row(host.id) {
        return json!({"app":reload_hint(host.id)});
    }
    match host.boss {
        "claude" => json!({
            "daemon":text("停止 Claude 后台服务，释放预热会话的旧连接；这会结束后台会话", "Stop the Claude daemon to release old connections held by prewarmed sessions. This ends background sessions"),
            "desktop":text("完全退出 Claude 桌面端后重开，或结束并重开其中的 Code 会话", "Quit Claude Desktop completely and reopen it, or end and reopen the Code session"),
            "cli":text("退出当前 Claude Code 会话后重开，可用 claude --continue 接回", "Exit and reopen the current Claude Code session. Use claude --continue to resume")}),
        "codex" => json!({
            "daemon":text("重启 Codex 后台服务；正在运行的后台或远程任务会中断", "Restart the Codex daemon. This interrupts running background and remote tasks"),
            "app":text("完全退出 Codex 或 ChatGPT 桌面端后重开", "Quit the Codex or ChatGPT desktop app completely and reopen it"),
            "ide":text("在编辑器命令面板运行 Developer: Reload Window，或完全退出并重开编辑器", "Run Developer: Reload Window in the editor's command palette, or quit the editor completely and reopen it"),
            "cli":text("退出当前 Codex 会话后重开，可用 codex resume 接回", "Exit and reopen the current Codex session. Use codex resume to continue")}),
        "hermes" => json!({
            "gateway":text("重启 Hermes 网关；消息平台上的对话会短暂中断并重新连接", "Restart the Hermes gateway. Chats on messaging platforms will briefly disconnect and reconnect"),
            "app":text("完全退出 Hermes 桌面端后重开", "Quit Hermes Desktop completely and reopen it"),
            "cli":text("退出当前 Hermes 会话后重开", "Exit and reopen the current Hermes session")}),
        "workbuddy" => {
            json!({"app":text("完全退出 WorkBuddy 后重开", "Quit WorkBuddy completely and reopen it"),"cli":text("完全退出 WorkBuddy 后重开", "Quit WorkBuddy completely and reopen it")})
        }
        "antigravity" => {
            json!({"app":text("完全退出 Antigravity 后重开", "Quit Antigravity completely and reopen it"),"cli":text("退出当前 agy 会话后重开", "Exit and reopen the current agy session")})
        }
        "pi" => {
            json!({"cli":text("在 Pi 会话里输入 /reload，或重开 Pi", "Enter /reload in your Pi session or reopen Pi")})
        }
        "codebuddy" => {
            json!({"cli":text("退出当前 CodeBuddy Code 会话后重开", "Exit and reopen the current CodeBuddy Code session")})
        }
        "grok" => {
            json!({"cli":text("退出当前 Grok CLI 会话后重开", "Exit and reopen the current Grok CLI session")})
        }
        "deepseek" => {
            json!({"app":text("完全退出 DeepSeek Harness 桌面端后重开", "Quit the DeepSeek Harness desktop app completely and reopen it"),"cli":text("退出当前 dsh 会话后重开", "Exit and reopen the current dsh session")})
        }
        "zcode" => {
            json!({"app":text("完全退出 ZCode 桌面端后重开", "Quit the ZCode desktop app completely and reopen it"),"cli":text("在 ZCode 新建会话或退出后重开", "Start a new session in ZCode or quit and reopen it")})
        }
        _ => json!({}),
    }
}

pub(super) fn instruction_codes(host: &Host) -> Value {
    if split::is_t3_antigravity_row(host.id) {
        return json!({"app": "host.reopen.t3_antigravity.app"});
    }
    match host.boss {
        "claude" => json!({
            "daemon": "host.reopen.claude.daemon",
            "desktop": "host.reopen.claude.desktop",
            "cli": "host.reopen.claude.cli",
        }),
        "codex" => json!({
            "daemon": "host.reopen.codex.daemon",
            "app": "host.reopen.codex.app",
            "ide": "host.reopen.codex.ide",
            "cli": "host.reopen.codex.cli",
        }),
        "hermes" => json!({
            "gateway": "host.reopen.hermes.gateway",
            "app": "host.reopen.hermes.app",
            "cli": "host.reopen.hermes.cli",
        }),
        "workbuddy" => json!({
            "app": "host.reopen.workbuddy.app",
            "cli": "host.reopen.workbuddy.cli",
        }),
        "antigravity" => json!({
            "app": "host.reopen.antigravity.app",
            "cli": "host.reopen.antigravity.cli",
        }),
        "pi" => json!({"cli": "host.reopen.pi.cli"}),
        "codebuddy" => json!({"cli": "host.reopen.codebuddy.cli"}),
        "grok" => json!({"cli": "host.reopen.grok.cli"}),
        "deepseek" => json!({
            "app": "host.reopen.deepseek.app",
            "cli": "host.reopen.deepseek.cli",
        }),
        "zcode" => json!({
            "app": "host.reopen.zcode.app",
            "cli": "host.reopen.zcode.cli",
        }),
        "opencode" => json!({"cli": "host.reopen.opencode.cli"}),
        _ => json!({}),
    }
}

/// Arguments, the result message, and the variable naming the host's configuration root.
type CopyAction = (&'static [&'static str], &'static str, &'static str);

/// The copies the host's own CLI can stop or restart.
/// The snapshot lists the same kinds, so the page never offers one the action refuses.
fn copy_action(boss: &str, kind: &str) -> Option<CopyAction> {
    match (boss, kind) {
        ("claude", "daemon") => Some((
            &["daemon", "stop", "--any"],
            text("已停止 Claude 后台服务", "Claude daemon stopped"),
            "CLAUDE_CONFIG_DIR",
        )),
        ("codex", "daemon") => Some((
            &["app-server", "daemon", "restart"],
            text("已重启 Codex 后台服务", "Codex daemon restarted"),
            "CODEX_HOME",
        )),
        ("hermes", "gateway") => Some((
            &["gateway", "restart"],
            text("已重启 Hermes 网关", "Hermes gateway restarted"),
            "HERMES_HOME",
        )),
        _ => None,
    }
}

/// The copy kinds this build can act on for one host; Windows has no copy actions.
pub(super) fn copy_actions(host: &Host) -> Value {
    let kinds: Vec<&str> = ["daemon", "gateway"]
        .into_iter()
        .filter(|kind| cfg!(unix) && copy_action(host.boss, kind).is_some())
        .collect();
    json!(kinds)
}

#[cfg(unix)]
impl Hosts {
    pub(super) fn reload_copy(&mut self, host: &Host, payload: &Value) -> Result<Value, String> {
        let kind = payload["kind"].as_str().ok_or("Missing kind")?;
        let (args, message, root_var) =
            copy_action(host.boss, kind).ok_or(text(
                "此宿主副本不支持一键重开，请按说明操作",
                "This host instance cannot be restarted automatically. Follow the instructions to restart it manually",
            ))?;
        // A root the user or shell chose (a split card included) must reach the CLI, or it acts on
        // the default service; a default root stays unset, as the host itself runs.
        let root = (host.root.source != "default").then_some((root_var, host.root.path.as_path()));
        let result = self.run_copy_action(host.binary, args, root);
        let ok = result.is_ok();
        let message = result.err().unwrap_or_else(|| message.into());
        self.processes
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .invalidate();
        // No config, reload confirmation, Skill or rules writes, including in preview builds.
        Ok(json!({"ok":ok,"message":message,"host":self.state(host)}))
    }

    pub(super) fn stop_copy(&mut self, host: &Host, payload: &Value) -> Result<Value, String> {
        let pid = payload["pid"]
            .as_u64()
            .and_then(|v| u32::try_from(v).ok())
            .filter(|&pid| pid > 1)
            .ok_or(text("缺少有效 pid", "Missing or invalid PID"))?;
        let since = payload["since"]
            .as_u64()
            .filter(|&since| since > 0)
            .ok_or(text("缺少有效启动时间", "Missing or invalid start time"))?;
        if pid == std::process::id() {
            return Err(text("不能结束应用自身", "The app cannot terminate itself").into());
        }
        // Re-observe live processes before validating ownership and start time.
        self.processes
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .invalidate();
        if !self.is_current_stoppable_cli_copy(host, pid, since) {
            return Ok(json!({
                "ok": false,
                "message": text("该终端会话已变化或不再需要处理，已刷新状态", "This terminal session changed or no longer needs attention. Status refreshed"),
                "host": self.state(host),
            }));
        }
        let result = terminate_process(pid);
        self.processes
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .invalidate();
        let ok = result.is_ok();
        let message = result
            .err()
            .unwrap_or_else(|| text("已结束该终端会话", "Terminal session ended").into());
        // No config, reload confirmation, Skill or rules writes, including in preview builds.
        Ok(json!({"ok": ok, "message": message, "host": self.state(host)}))
    }

    fn is_current_stoppable_cli_copy(&self, host: &Host, pid: u32, since: u64) -> bool {
        if !self.has_managed_entry(host).unwrap_or(false) || !self.detect(host).0 {
            return false;
        }
        let matches_cli = |copies: &Value| {
            copies.as_array().is_some_and(|copies| {
                copies.iter().any(|copy| {
                    copy["kind"] == "cli"
                        && copy["pid"].as_u64() == Some(u64::from(pid))
                        && copy["since"].as_u64() == Some(since)
                })
            })
        };
        let rows = self.registry();
        let doc = host.read().ok();
        let entry = doc.as_ref().and_then(|d| d.entry.as_ref());
        if let Some(token) = self.reload_token(host) {
            let reload = self.reload_state_in(&rows, host, entry, &token);
            if matches!(reload["state"].as_str(), Some("required"))
                && matches_cli(&reload["copies"])
            {
                return true;
            }
        }
        matches_cli(&self.fault_state_in(&rows, host, entry)["copies"])
    }

    fn run_copy_action(
        &self,
        binary: &str,
        args: &[&str],
        root: Option<(&str, &Path)>,
    ) -> Result<(), String> {
        use crate::process::OutputError;
        let path = self.context.find(binary).ok_or(text(
            "未找到此宿主的 CLI",
            "Cannot find the CLI for this host",
        ))?;
        let mut command = std::process::Command::new(&path);
        crate::temp_dir::strip_child_env(&mut command);
        crate::process::hide_window(&mut command);
        command
            .args(args)
            .envs(crate::temp_dir::sanitize_env_map(&self.context.env))
            .current_dir(&self.context.home)
            .stdin(std::process::Stdio::null());
        // An app started by the Finder has a bare PATH; `#!/usr/bin/env node` CLIs need theirs.
        if let Some(search) = crate::detect::search_path(&path) {
            command.env("PATH", search);
        }
        if let Some((name, root)) = root {
            command.env(name, root);
        }
        let output = crate::process::output(command, std::time::Duration::from_secs(30)).map_err(
            |error| match error {
                OutputError::Timeout => text(
                    "操作超时，请在宿主中检查后台服务状态",
                    "Operation timed out. Check the background service status in the host",
                )
                .to_owned(),
                OutputError::Io(error) => format!(
                    "{}{error}",
                    text("无法运行宿主命令：", "Cannot run the host command: ")
                ),
                OutputError::Reader => text(
                    "无法读取宿主命令结果",
                    "Cannot read the host command output",
                )
                .to_owned(),
            },
        )?;
        if !output.status.success() {
            return Err(text(
                "宿主未能完成操作，请在宿主中检查后台服务状态",
                "The host could not complete the operation. Check its background service status",
            )
            .into());
        }
        Ok(())
    }
}

#[cfg(unix)]
fn terminate_process(pid: u32) -> Result<(), String> {
    let raw = libc::pid_t::try_from(pid)
        .map_err(|_| text("pid 超出范围", "PID out of range").to_owned())?;
    if unsafe { libc::kill(raw, libc::SIGTERM) } != 0 {
        let error = std::io::Error::last_os_error();
        if error.raw_os_error() == Some(libc::ESRCH) {
            return Err(text(
                "该终端会话已退出，已刷新状态",
                "This terminal session has ended. Status refreshed",
            )
            .into());
        }
        return Err(format!(
            "{}{error}",
            text("无法结束该终端会话：", "Cannot end the terminal session: ")
        ));
    }
    // Claude Code closes its MCP servers and flushes the transcript first, which takes about a
    // second; wait up to three before reporting the session still running.
    for _ in 0..120 {
        if unsafe { libc::kill(raw, 0) } != 0
            && std::io::Error::last_os_error().raw_os_error() == Some(libc::ESRCH)
        {
            return Ok(());
        }
        std::thread::sleep(std::time::Duration::from_millis(25));
    }
    if unsafe { libc::kill(raw, 0) } != 0
        && std::io::Error::last_os_error().raw_os_error() == Some(libc::ESRCH)
    {
        return Ok(());
    }
    Err(text(
        "已请求结束，但会话仍在运行，稍后会自动刷新",
        "The session is still running after the stop request. Status will refresh automatically",
    )
    .into())
}
