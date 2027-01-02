//! Bot and room configuration shared with the service's Python models, plus tray runtime,
//! local storage, and private STDIO MCP client (ADR-0144).

mod client;
pub(crate) mod picker;
mod request;
pub(crate) mod roots;
#[cfg(test)]
mod roots_tests;
pub(crate) mod skills;
pub(crate) mod store;
mod team;
#[cfg(test)]
mod tests;

use crate::preferences::general::text;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashSet;
use std::path::{Path, PathBuf};

pub use client::{BotRuntime, shutdown};
pub(crate) use request::request;
pub use skills::BotSkillRef;

pub(crate) const STEWARD_BOT_ID: &str = "steward";
pub(crate) const PERSONA_FILENAME: &str = "PERSONA.md";
/// The answer to a page or caller still reaching for the tray's Bot rooms, steward or tuning
/// terminal (ADR-0153): chats live in the host; historical records remain on disk.
fn retired_message() -> &'static str {
    text(
        "托盘内的 Bot 房间、总管与调教终端已移除：请回到宿主聊天窗口交代工作，历史记录仍保留在本地",
        "Specialist rooms, the steward and the training terminal have been removed from the tray app. Assign tasks in your host chat. History is still stored locally",
    )
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Provider {
    Acp,
    Claude,
    Codex,
    Antigravity,
    Codebuddy,
    Grok,
    Opencode,
    Pi,
    Deepseek,
    Zcode,
}

impl Provider {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Acp => "acp",
            Self::Claude => "claude",
            Self::Codex => "codex",
            Self::Antigravity => "antigravity",
            Self::Codebuddy => "codebuddy",
            Self::Grok => "grok",
            Self::Opencode => "opencode",
            Self::Pi => "pi",
            Self::Deepseek => "deepseek",
            Self::Zcode => "zcode",
        }
    }

    /// The persona file an entry from before `PERSONA.md` kept for its CLI.
    pub const fn persona_filename(self) -> &'static str {
        match self {
            Self::Claude => "CLAUDE.md",
            _ => "AGENTS.md",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum RoomKind {
    Direct,
    Group,
}

impl RoomKind {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Direct => "direct",
            Self::Group => "group",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum TeamTargetKind {
    Bot,
    Seat,
}

impl TeamTargetKind {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Bot => "bot",
            Self::Seat => "seat",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotTeamMember {
    pub kind: TeamTargetKind,
    pub id: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub description: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotConfig {
    pub id: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    pub description: String,
    /// This specialist's own seat (ADR-0159), in the shape ordinary seats use; without an
    /// account it runs as the CLI's default one.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub provider: Option<Provider>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub account: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub acp_profile: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub effort: Option<String>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub fast: bool,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub fallbacks: Vec<Value>,
    /// The per-Bot memory switch earlier versions kept (ADR-0152 dropped it): read and ignored,
    /// left out on the next save.
    #[serde(default, rename = "memory", skip_serializing)]
    pub retired_memory: Option<Value>,
    /// A pre-ADR-0152 home folder (v1/v2 only). It stays the Bot's home for the tray and the
    /// service alike until the move to v3 copies it into the specialist root (ADR-0153); v3
    /// never carries it, and the old folder itself is never removed.
    #[serde(default, rename = "dir", skip_serializing_if = "Option::is_none")]
    pub legacy_dir: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub profile_limit_bytes: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub log_window_bytes: Option<u32>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub references: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub skills: Vec<BotSkillRef>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub team: Vec<BotTeamMember>,
}

impl BotConfig {
    /// This Bot's home: its legacy `dir` until the move to v3 merges it, else
    /// `<bots_root>/<id>` (ADR-0152 §1, ADR-0153).
    pub(crate) fn home(&self, bots_root: &Path) -> PathBuf {
        self.legacy_dir
            .as_deref()
            .map(Path::new)
            .filter(|dir| dir.is_absolute())
            .map_or_else(|| store::bot_home(bots_root, &self.id), Path::to_path_buf)
    }

    /// The seat only this specialist runs on; none until the user sets a CLI and model.
    pub(crate) fn seat(&self) -> Option<Value> {
        let mut seat =
            serde_json::json!({"provider": self.provider?, "model": self.model.as_ref()?});
        for (key, value) in [
            ("account", &self.account),
            ("acp_profile", &self.acp_profile),
            ("effort", &self.effort),
        ] {
            if let Some(value) = value {
                seat[key] = Value::from(value.as_str());
            }
        }
        if self.fast {
            seat["fast"] = Value::from(true);
        }
        if !self.fallbacks.is_empty() {
            seat["fallbacks"] = Value::from(self.fallbacks.clone());
        }
        Some(seat)
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotsFile {
    #[serde(default = "v1")]
    pub version: u8,
    /// The chosen specialist root, the single source of truth from v3 on (required there,
    /// refused in v1/v2, which always use `~/.agentnave-bots`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub root: Option<String>,
    #[serde(default = "default_true")]
    pub steward_enabled: bool,
    pub bots: Vec<BotConfig>,
}

impl BotsFile {
    /// The specialist root this file names: its v3 `root`, else the default under `home`.
    pub(crate) fn bots_root(&self, home: &Path) -> PathBuf {
        match (self.version, self.root.as_deref()) {
            (roots::BOTS_VERSION, Some(root)) => PathBuf::from(root),
            _ => store::default_bots_root_in(home),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotRoomConfig {
    pub id: String,
    pub kind: RoomKind,
    pub title: String,
    pub bots: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub lead_bot: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cwd: Option<String>,
    /// The room read/write setting earlier versions kept (ADR-0152 dropped it): read and ignored,
    /// left out on the next save.
    #[serde(default, rename = "access", skip_serializing)]
    pub retired_access: Option<Value>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotRoomsFile {
    #[serde(default = "v1")]
    pub version: u8,
    pub rooms: Vec<BotRoomConfig>,
}

fn v1() -> u8 {
    1
}

fn default_true() -> bool {
    true
}

pub(crate) fn is_windows_drive(value: &str) -> bool {
    matches!(value.as_bytes(), [drive, b':', b'/' | b'\\', ..] if drive.is_ascii_alphabetic())
}

pub(crate) fn path_segments(value: &str) -> Vec<&str> {
    let body = if is_windows_drive(value) {
        &value[2..]
    } else {
        value
    };
    body.split(['/', '\\'])
        .filter(|part| !part.is_empty())
        .collect()
}

pub(crate) fn absolute(value: &str) -> bool {
    !value.contains('\0')
        && (value.starts_with('/') || is_windows_drive(value))
        && !path_segments(value)
            .iter()
            .any(|part| matches!(*part, "." | ".."))
}

pub(crate) fn slug(value: &str) -> bool {
    !matches!(value, "all" | "everyone" | STEWARD_BOT_ID)
        && matches!(value.as_bytes(), [first, rest @ ..]
            if (first.is_ascii_lowercase() || first.is_ascii_digit())
                && rest.len() <= 63
                && rest.iter().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-')))
}

pub(crate) fn bot_id(value: &str) -> bool {
    value == STEWARD_BOT_ID || slug(value)
}

pub(crate) fn trim(value: &str) -> &str {
    // Python str.strip also trims these four ASCII information separators.
    value.trim_matches(|c: char| c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}'))
}

pub(crate) fn short(value: &str, max: usize) -> bool {
    (1..=max).contains(&trim(value).chars().count())
}

fn parse<T: serde::de::DeserializeOwned>(raw: &str) -> Result<T, String> {
    // Parse the JSON object before validating its shape, like Pydantic's JSON reader.
    let document: serde_json::Value = serde_json::from_str(raw).map_err(|e| e.to_string())?;
    serde_json::from_value(document).map_err(|e| e.to_string())
}

pub fn validate(raw: &str) -> Result<(), String> {
    let raw_value: serde_json::Value = serde_json::from_str(raw).map_err(|e| e.to_string())?;
    let document: BotsFile =
        serde_json::from_value(raw_value.clone()).map_err(|e| e.to_string())?;
    if !matches!(document.version, 1..=roots::BOTS_VERSION) {
        return Err("bots.json needs version 1, 2 or 3".into());
    }
    if document.version == roots::BOTS_VERSION {
        match document.root.as_deref() {
            Some(root) if absolute(root) && root.trim() == root && !root.contains(['\r', '\n']) => {
            }
            _ => return Err("bots.json v3 needs an absolute root".into()),
        }
        // Key presence, as the service checks it: `"dir": null` is refused too.
        if let Some(item) = raw_value
            .get("bots")
            .and_then(Value::as_array)
            .and_then(|items| items.iter().find(|item| item.get("dir").is_some()))
        {
            let id = item.get("id").and_then(Value::as_str).unwrap_or("?");
            return Err(format!("{id}: dir is not allowed in bots.json v3"));
        }
    } else if raw_value.get("root").is_some() {
        return Err("root is only allowed in bots.json v3".into());
    }
    if document.version == 1
        && let Some(bots_arr) = raw_value.get("bots").and_then(Value::as_array)
    {
        for item in bots_arr {
            if item.get("skills").is_some() {
                let id = item.get("id").and_then(Value::as_str).unwrap_or("?");
                return Err(format!("{id}: skills are only allowed in bots.json v2"));
            }
        }
    }
    let mut ids = HashSet::new();
    for bot in &document.bots {
        if !bot_id(&bot.id) || !ids.insert(&bot.id) {
            return Err("bot ids must be valid, non-reserved and unique".into());
        }
        if bot.id == STEWARD_BOT_ID && !bot.team.is_empty() {
            return Err("steward bot must not configure a manual team".into());
        }
        if !short(&bot.description, 200) {
            return Err(format!(
                "{}{}",
                bot.id,
                text(
                    "：简介须为 1–200 个字符",
                    ": enter a description of 1-200 characters"
                )
            ));
        }
        if document.version == 1 {
            if bot.provider.is_none() {
                return Err(format!("{}: provider is required in bots.json v1", bot.id));
            }
            if bot.account.as_deref().is_none_or(|s| trim(s).is_empty())
                || bot.model.as_deref().is_none_or(|s| trim(s).is_empty())
            {
                return Err(format!(
                    "{}{}",
                    bot.id,
                    text(
                        "：账号和模型不能为空",
                        ": the account and model cannot be blank"
                    )
                ));
            }
        } else if bot.account.as_deref().is_some_and(|s| trim(s).is_empty())
            || bot.model.as_deref().is_some_and(|s| trim(s).is_empty())
        {
            return Err(format!(
                "{}{}",
                bot.id,
                text(
                    "：已填写的账号和模型不能为空",
                    ": the account and model cannot be blank when specified"
                )
            ));
        }
        if !bot.fallbacks.is_empty() {
            let seat = bot.seat().ok_or_else(|| {
                format!(
                    "{}{}",
                    bot.id,
                    text(
                        "：使用后备工位时须选择 CLI 和模型",
                        ": choose a CLI and model to use fallback Seats"
                    )
                )
            })?;
            crate::members::validate_seat(&seat, &bot.id)?;
        }
        if [bot.profile_limit_bytes, bot.log_window_bytes]
            .into_iter()
            .flatten()
            .any(|limit| !(512..=65_536).contains(&limit))
        {
            return Err(format!(
                "{}{}",
                bot.id,
                text(
                    "：记忆容量限制须在 512–65536 字节之间",
                    ": memory limits must be between 512 and 65536 bytes"
                )
            ));
        }
        if bot.references.len() > 32 || bot.references.iter().any(|s| trim(s).is_empty()) {
            return Err(format!(
                "{}{}",
                bot.id,
                text(
                    "：最多可填写 32 条引用，每条都不能为空",
                    ": provide up to 32 nonempty references"
                )
            ));
        }
        skills::validate_skills(&bot.id, &bot.skills)?;
        if bot.team.len() > 32 {
            return Err(format!("{}: expected up to 32 team members", bot.id));
        }
        let mut team_seen = HashSet::new();
        for member in &bot.team {
            match member.kind {
                TeamTargetKind::Bot => {
                    if !slug(&member.id) {
                        return Err(format!(
                            "{}: team bot id '{}' must be a valid slug",
                            bot.id, member.id
                        ));
                    }
                    if member.id == bot.id {
                        return Err(format!("{}: bot cannot list itself in team", bot.id));
                    }
                }
                TeamTargetKind::Seat => {
                    if !crate::orchestration_roles::valid_id(&member.id) || member.id == "auto" {
                        return Err(format!(
                            "{}: team seat id '{}' must be a valid non-auto seat id",
                            bot.id, member.id
                        ));
                    }
                }
            }
            if let Some(desc) = &member.description
                && !short(desc, 200)
            {
                return Err(format!(
                    "{}: team member description must be 1–200 characters",
                    bot.id
                ));
            }
            if !team_seen.insert((member.kind, member.id.as_str())) {
                return Err(format!(
                    "{}: duplicate team member {}:{}",
                    bot.id,
                    member.kind.as_str(),
                    member.id
                ));
            }
        }
    }
    Ok(())
}

pub fn validate_rooms(raw: &str) -> Result<(), String> {
    let document: BotRoomsFile = parse(raw)?;
    if document.version != 1 {
        return Err("bot-rooms.json needs version 1".into());
    }
    let mut ids = HashSet::new();
    for room in &document.rooms {
        if !slug(&room.id) || !ids.insert(&room.id) {
            return Err("room ids must be valid, non-reserved and unique".into());
        }
        if !short(&room.title, 120) {
            return Err(format!("{}: title must be 1–120 characters", room.id));
        }
        let valid_count = match room.kind {
            RoomKind::Direct => room.bots.len() == 1,
            RoomKind::Group => (1..=16).contains(&room.bots.len()),
        };
        if !valid_count {
            return Err(format!("{}: invalid bot count for room kind", room.id));
        }
        let mut bots = HashSet::new();
        let valid_member = |id: &str| match room.kind {
            RoomKind::Direct => bot_id(id),
            RoomKind::Group => slug(id),
        };
        if room
            .bots
            .iter()
            .any(|id| !valid_member(id) || !bots.insert(id))
        {
            return Err(format!(
                "{}: room bot ids must be valid and unique",
                room.id
            ));
        }
        if let Some(lead) = &room.lead_bot
            && !lead.is_empty()
        {
            if lead == STEWARD_BOT_ID {
                return Err(format!("{}: steward cannot be lead_bot", room.id));
            }
            if !bots.contains(lead) {
                return Err(format!("{}: lead_bot must be listed in bots", room.id));
            }
        }
        if let Some(cwd) = &room.cwd
            && !cwd.is_empty()
            && !absolute(cwd)
        {
            return Err(format!("{}: cwd must be an absolute path", room.id));
        }
    }
    Ok(())
}
