//! Tool-call limits for AgentNave's wait windows and reply time.
use super::{Host, Value, json, split};
use crate::preferences::general::text;

const AGY_BASE_TIMEOUT_SECONDS: u64 = 360;
const AGY_LONG_WAIT_TIMEOUT_SECONDS: u64 = 1620;

pub(super) fn ensure(entry: &mut Value, host: &Host) -> Result<(), String> {
    if host.boss == "antigravity" {
        let bg_managed = !split::is_t3_antigravity_row(host.id) && !cfg!(windows);
        let bg_opted_out = entry
            .get("tools")
            .and_then(|tools| tools.get("wait"))
            .and_then(|wait| wait.get("background"))
            .is_some_and(|value| value != "always");
        if bg_managed && !bg_opted_out {
            return raise_agy_default(
                entry,
                "timeoutSeconds",
                AGY_BASE_TIMEOUT_SECONDS,
                AGY_LONG_WAIT_TIMEOUT_SECONDS,
            );
        }
        return raise(entry, "timeoutSeconds", AGY_BASE_TIMEOUT_SECONDS, true);
    }
    let (key, minimum) = match host.boss {
        "codex" => ("tool_timeout_sec", 360),
        "claude" => ("timeout", 1_620_000),
        "pi" | "hermes" => ("timeout", 360),
        "deepseek" => ("toolCallTimeoutMs", 360_000),
        "zcode" => ("timeoutMs", 360_000),
        "opencode" => ("timeout", 360_000),
        "grok" => ("tool_timeout_sec", 360),
        // CodeBuddy reads a host-process variable (default one hour), not a server field.
        // WorkBuddy's limit is unverified. Neither belongs in the child service's env.
        _ => return Ok(()),
    };
    // Grok's native default is 6000 s; do not shorten it by adding an override.
    if host.boss != "grok" || entry.get(key).is_some() {
        raise(entry, key, minimum, host.boss == "claude")?;
    }
    if host.boss == "grok"
        && let Some(overrides) = entry.get_mut("tool_timeouts")
    {
        if !overrides.is_object() {
            return Err(text(
                "配置文件里的超时设置 tool_timeouts 必须为对象，请修复后再试",
                "tool_timeouts must be an object. Fix the configuration file and try again",
            )
            .into());
        }
        for tool in ["wait", "start_agent", "run_round"] {
            if overrides.get(tool).is_some() {
                raise(overrides, tool, 360, false)?;
            }
        }
    }
    Ok(())
}

fn invalid_timeout(key: &str) -> String {
    text(
        &format!("配置文件里的超时设置 {key} 必须为数字，请修复后再试"),
        &format!(
            "The timeout setting {key} must be a number. Fix the configuration file and try again"
        ),
    )
    .to_owned()
}

/// Upgrade missing, too-short, or legacy tray-default (`<= legacy_default`) `timeoutSeconds`
/// to `target`, while preserving `-1` (unlimited), any longer value, and explicit user choices
/// strictly above `legacy_default` (e.g. a user-configured short timeout like `600`).
fn raise_agy_default(
    entry: &mut Value,
    key: &str,
    legacy_default: u64,
    target: u64,
) -> Result<(), String> {
    if let Some(current) = entry.get(key) {
        let value = current.as_f64().ok_or_else(|| invalid_timeout(key))?;
        if value == -1.0 || value > legacy_default as f64 {
            return Ok(());
        }
    }
    entry[key] = json!(target);
    Ok(())
}

fn raise(entry: &mut Value, key: &str, minimum: u64, unlimited: bool) -> Result<(), String> {
    if let Some(current) = entry.get(key) {
        let value = current.as_f64().ok_or_else(|| invalid_timeout(key))?;
        if (unlimited && value == -1.0) || value >= minimum as f64 {
            return Ok(());
        }
    }
    entry[key] = json!(minimum);
    Ok(())
}
