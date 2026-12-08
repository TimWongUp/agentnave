//! Bot and room configuration shared with the service's Python models, plus tray runtime,
//! local storage, and private STDIO MCP client (ADR-0144).

mod client;
mod request;
pub(crate) mod store;
mod team;
#[cfg(test)]
mod tests;

use serde::{Deserialize, Serialize};
use std::collections::HashSet;

pub use client::{BotRuntime, shutdown};
pub(crate) use request::request;

pub(crate) const STEWARD_BOT_ID: &str = "steward";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Provider {
    Claude,
    Codex,
    Antigravity,
}

impl Provider {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Claude => "claude",
            Self::Codex => "codex",
            Self::Antigravity => "antigravity",
        }
    }

    pub const fn persona_filename(self) -> &'static str {
        match self {
            Self::Claude => "CLAUDE.md",
            Self::Codex | Self::Antigravity => "AGENTS.md",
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

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Access {
    #[default]
    Read,
    Write,
}

impl Access {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Read => "read",
            Self::Write => "write",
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
    pub provider: Provider,
    pub account: String,
    pub model: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub effort: Option<String>,
    pub dir: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub profile_limit_bytes: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub log_window_bytes: Option<u32>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub references: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub team: Vec<BotTeamMember>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotsFile {
    #[serde(default = "v1")]
    pub version: u8,
    #[serde(default = "default_true")]
    pub steward_enabled: bool,
    pub bots: Vec<BotConfig>,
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
    #[serde(default)]
    pub access: Access,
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
    !matches!(value, "_shared" | "all" | "everyone" | STEWARD_BOT_ID)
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

pub(crate) fn dir_key(value: &str) -> String {
    let parts = path_segments(value);
    if is_windows_drive(value) {
        let drive = value.as_bytes()[0].to_ascii_lowercase() as char;
        let lowered: Vec<String> = parts.into_iter().map(|part| part.to_lowercase()).collect();
        return format!("{drive}:/{}", lowered.join("/"));
    }
    format!("/{}", parts.join("/"))
}

pub(crate) fn dir_leaf(value: &str) -> &str {
    path_segments(value).pop().unwrap_or("")
}

pub fn validate(raw: &str) -> Result<(), String> {
    let document: BotsFile = parse(raw)?;
    if document.version != 1 {
        return Err("bots.json needs version 1".into());
    }
    let mut ids = HashSet::new();
    let mut dirs = HashSet::new();
    for bot in &document.bots {
        if !bot_id(&bot.id) || !ids.insert(&bot.id) {
            return Err("bot ids must be valid, non-reserved and unique".into());
        }
        if bot.id == STEWARD_BOT_ID && !bot.team.is_empty() {
            return Err("steward bot must not configure a manual team".into());
        }
        if !short(&bot.description, 200) {
            return Err(format!("{}: description must be 1–200 characters", bot.id));
        }
        if trim(&bot.account).is_empty() || trim(&bot.model).is_empty() {
            return Err(format!("{}: account and model must not be blank", bot.id));
        }
        if !absolute(&bot.dir) {
            return Err(format!("{}: dir must be an absolute path", bot.id));
        }
        if dir_leaf(&bot.dir).eq_ignore_ascii_case("_shared") {
            return Err(format!("{}: dir must not use reserved '_shared'", bot.id));
        }
        if !dirs.insert(dir_key(&bot.dir)) {
            return Err("each bot must use a distinct dir".into());
        }
        if [bot.profile_limit_bytes, bot.log_window_bytes]
            .into_iter()
            .flatten()
            .any(|limit| !(512..=65_536).contains(&limit))
        {
            return Err(format!("{}: memory limits must be 512–65536 bytes", bot.id));
        }
        if bot.references.len() > 32 || bot.references.iter().any(|s| trim(s).is_empty()) {
            return Err(format!("{}: expected up to 32 nonblank references", bot.id));
        }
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
