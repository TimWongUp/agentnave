//! Chat names of the other CLIs, read where magpie reads them: CodeBuddy and WorkBuddy write the
//! same `custom-title` and `ai-title` entries as Claude Code, Grok keeps `generated_title` in a
//! session's `summary.json`, Pi's `/name` is a `session_info` entry, and DeepSeek logs a
//! `session/title` event. ZCode keeps sessions in a shared database or a binary format,
//! so their chats have no name here; Antigravity CLI (`agy`) is read by `super::antigravity`.

use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};

use serde_json::Value;

use super::file_name;
use super::title::{self, CliTitle, cached};

/// The hosts whose chat names can be read.
pub(super) const HOSTS: [&str; 5] = ["codebuddy", "workbuddy", "grok", "pi", "deepseek"];

/// How much of a DeepSeek session is decoded when looking for its title, which it logs early.
const DECODED: u64 = 4 << 20;

/// The chat's name in its CLI, from the session record the workspace saved.
pub(super) fn title_of(
    host: &str,
    record: &Path,
    files: &mut super::SessionFiles,
) -> Option<CliTitle> {
    match host {
        "codebuddy" | "workbuddy" => title::claude(record, files),
        "grok" => grok(&record.parent()?.join("summary.json"), files),
        "pi" => title::pi(record, files),
        "deepseek" => deepseek(record, files),
        _ => None,
    }
}

/// Grok's own title for a session, else the summary it keeps of it.
pub(super) fn grok(summary: &Path, files: &mut super::SessionFiles) -> Option<CliTitle> {
    cached(summary, files, |summary, _| {
        let bytes = fs::read(summary)?;
        let title = serde_json::from_slice::<Value>(&bytes)
            .ok()
            .and_then(|summary| {
                ["generated_title", "session_summary"]
                    .iter()
                    .filter_map(|key| summary[key].as_str())
                    .map(str::trim)
                    .find(|text| !text.is_empty())
                    .map(|text| CliTitle {
                        text: text.to_owned(),
                        custom: false,
                    })
            });
        Ok(title)
    })
}

fn deepseek(record: &Path, files: &mut super::SessionFiles) -> Option<CliTitle> {
    cached(record, files, |record, _| {
        let file = fs::File::open(record)?;
        let mut text = Vec::new();
        // A record that fails midway still yields what was decoded before.
        if file_name(record).ends_with(".zstd") || file_name(record).ends_with(".zst") {
            let mut decoder =
                ruzstd::decoding::StreamingDecoder::new(file).map_err(std::io::Error::other)?;
            let _ = (&mut decoder).take(DECODED).read_to_end(&mut text);
        } else {
            file.take(DECODED).read_to_end(&mut text)?;
        }
        Ok(deepseek_entries(&text))
    })
}

/// The latest `session/title` event among DeepSeek's session lines.
fn deepseek_entries(text: &[u8]) -> Option<CliTitle> {
    let mut named = None;
    for line in text.split(|&byte| byte == b'\n') {
        if !line.windows(13).any(|window| window == b"session/title") {
            continue;
        }
        let Ok(entry) = serde_json::from_slice::<Value>(line) else {
            continue;
        };
        if entry["type"] == "session/title"
            && let Some(title) = entry["data"]["title"].as_str().map(str::trim)
            && !title.is_empty()
        {
            named = Some(title.to_owned());
        }
    }
    named.map(|text| CliTitle {
        text,
        custom: false,
    })
}

/// Where a host keeps its sessions: the variable that moves it, else the default under home.
pub(super) fn home_of(host: &str) -> Option<PathBuf> {
    let (variable, default) = match host {
        "codebuddy" => ("CODEBUDDY_CONFIG_DIR", ".codebuddy"),
        "workbuddy" => ("WORKBUDDY_CONFIG_DIR", ".workbuddy"),
        "grok" => ("GROK_HOME", ".grok"),
        "pi" => ("PI_CODING_AGENT_DIR", ".pi/agent"),
        "deepseek" => ("DSH_HOME", ".dsh"),
        _ => return None,
    };
    match std::env::var_os(variable) {
        Some(dir) if !dir.is_empty() => Some(PathBuf::from(dir)),
        _ => dirs::home_dir().map(|home| home.join(default)),
    }
}
