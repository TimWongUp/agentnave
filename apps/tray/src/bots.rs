//! Bot and room configuration shared with the service's Python models.

use serde::Deserialize;
use std::collections::HashSet;

#[derive(Debug, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Provider {
    Claude,
    Codex,
    Antigravity,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum RoomKind {
    Direct,
    Group,
}

#[derive(Debug, Default, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Access {
    #[default]
    Read,
    Write,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotConfig {
    pub id: String,
    pub name: Option<String>,
    pub description: String,
    pub provider: Provider,
    pub account: String,
    pub model: String,
    pub effort: Option<String>,
    pub dir: String,
    pub profile_limit_bytes: Option<u32>,
    pub log_window_bytes: Option<u32>,
    #[serde(default)]
    pub references: Vec<String>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotsFile {
    #[serde(default = "v1")]
    pub version: u8,
    pub bots: Vec<BotConfig>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotRoomConfig {
    pub id: String,
    pub kind: RoomKind,
    pub title: String,
    pub bots: Vec<String>,
    pub lead_bot: Option<String>,
    pub cwd: Option<String>,
    #[serde(default)]
    pub access: Access,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotRoomsFile {
    #[serde(default = "v1")]
    pub version: u8,
    pub rooms: Vec<BotRoomConfig>,
}

fn v1() -> u8 {
    1
}

fn is_windows_drive(value: &str) -> bool {
    matches!(value.as_bytes(), [drive, b':', b'/' | b'\\', ..] if drive.is_ascii_alphabetic())
}

fn path_segments(value: &str) -> Vec<&str> {
    let body = if is_windows_drive(value) {
        &value[2..]
    } else {
        value
    };
    body.split(['/', '\\'])
        .filter(|part| !part.is_empty())
        .collect()
}

fn absolute(value: &str) -> bool {
    !value.contains('\0')
        && (value.starts_with('/') || is_windows_drive(value))
        && !path_segments(value)
            .iter()
            .any(|part| matches!(*part, "." | ".."))
}

fn slug(value: &str) -> bool {
    !matches!(value, "_shared" | "all" | "everyone")
        && matches!(value.as_bytes(), [first, rest @ ..]
            if (first.is_ascii_lowercase() || first.is_ascii_digit())
                && rest.len() <= 63
                && rest.iter().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-')))
}

fn trim(value: &str) -> &str {
    // Python str.strip also trims these four ASCII information separators.
    value.trim_matches(|c: char| c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}'))
}

fn short(value: &str, max: usize) -> bool {
    (1..=max).contains(&trim(value).chars().count())
}

fn parse<T: serde::de::DeserializeOwned>(raw: &str) -> Result<T, String> {
    // Parse the JSON object before validating its shape, like Pydantic's JSON reader.
    let document: serde_json::Value = serde_json::from_str(raw).map_err(|e| e.to_string())?;
    serde_json::from_value(document).map_err(|e| e.to_string())
}

fn dir_key(value: &str) -> String {
    let parts = path_segments(value);
    if is_windows_drive(value) {
        let drive = value.as_bytes()[0].to_ascii_lowercase() as char;
        let lowered: Vec<String> = parts.into_iter().map(|part| part.to_lowercase()).collect();
        return format!("{drive}:/{}", lowered.join("/"));
    }
    format!("/{}", parts.join("/"))
}

fn dir_leaf(value: &str) -> &str {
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
        if !slug(&bot.id) || !ids.insert(&bot.id) {
            return Err("bot ids must be valid, non-reserved and unique".into());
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
        if room.bots.iter().any(|id| !slug(id) || !bots.insert(id)) {
            return Err(format!(
                "{}: room bot ids must be valid and unique",
                room.id
            ));
        }
        if let Some(lead) = &room.lead_bot
            && !lead.is_empty()
            && !bots.contains(lead)
        {
            return Err(format!("{}: lead_bot must be listed in bots", room.id));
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
