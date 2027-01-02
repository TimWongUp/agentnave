//! Authoritative conversation bodies and the metadata used to retrieve them.
use std::path::Path;

use rusqlite::{Connection, OptionalExtension, params};
use serde_json::{Value, json};

use crate::data_files::valid_id;
use crate::response::Response;

#[derive(Clone, Copy)]
pub(crate) enum Field {
    Text,
    Prompt,
    Output,
    Instruction,
}

impl Field {
    fn metadata(self) -> [&'static str; 3] {
        match self {
            Self::Text => ["truncated", "full_chars", "body_locator"],
            Self::Prompt => ["prompt_truncated", "prompt_chars", "prompt_locator"],
            Self::Output => ["output_truncated", "output_chars", "output_locator"],
            Self::Instruction => [
                "instruction_truncated",
                "instruction_chars",
                "instruction_locator",
            ],
        }
    }
}

/// Project the source field's metadata onto the text of a displayed message.
pub(crate) fn project(message: &mut Value, source: &Value, field: Field) {
    let keys = field.metadata();
    if source[keys[0]] == true {
        for (from, to) in keys.into_iter().zip(Field::Text.metadata()) {
            if let Some(value) = source.get(from) {
                message[to] = value.clone();
            }
        }
    }
}

pub(super) fn clear_output(target: &mut Value) {
    if let Some(fields) = target.as_object_mut() {
        for key in Field::Output.metadata() {
            fields.remove(key);
        }
    }
}

enum Locator<'a> {
    Task(&'a str, &'static str),
    Entry(i64),
    Seat(i64, &'a str, &'static str),
}

fn decimal(raw: &str) -> Option<i64> {
    raw.bytes()
        .all(|b| b.is_ascii_digit())
        .then(|| raw.parse().ok())
        .flatten()
}

fn locator<'a>(segments: &'a [&str]) -> Option<Locator<'a>> {
    match segments {
        ["task", id, field] if valid_id(id) => match *field {
            "output" => Some(Locator::Task(id, "output")),
            "prompt" => Some(Locator::Task(id, "prompt")),
            _ => None,
        },
        ["entry", position] => Some(Locator::Entry(decimal(position)?)),
        ["seat", round, seat, field] if valid_id(seat) => match *field {
            "output" => Some(Locator::Seat(decimal(round)?, seat, "output")),
            "instruction" => Some(Locator::Seat(decimal(round)?, seat, "instruction")),
            _ => None,
        },
        _ => None,
    }
}

fn read(
    conn: &Connection,
    conversation: &str,
    locator: Locator<'_>,
) -> rusqlite::Result<Option<String>> {
    let value: Option<Option<String>> = match locator {
        Locator::Task(id, field) => conn.query_row(
            "SELECT json_extract(body, ?3) FROM tasks WHERE conversation_id = ?1 AND id = ?2",
            params![conversation, id, format!("$.{field}")],
            |row| row.get(0),
        ).optional()?,
        Locator::Entry(position) => conn.query_row(
            "SELECT json_extract(body, '$.text') FROM entries WHERE conversation_id = ?1 AND position = ?2",
            params![conversation, position],
            |row| row.get(0),
        ).optional()?,
        Locator::Seat(number, id, field) => conn.query_row(
            "SELECT json_extract(seat.value, ?4)
             FROM rounds, json_each(rounds.body, '$.seats') AS seat
             WHERE rounds.conversation_id = ?1 AND rounds.number = ?2
               AND json_extract(seat.value, '$.seat_id') = ?3",
            params![conversation, number, id, format!("$.{field}")],
            |row| row.get(0),
        ).optional()?,
    };
    Ok(value.flatten())
}

pub(super) fn respond(root: &Path, path: &str) -> Response {
    let bad = || {
        Response::error(
            400,
            crate::preferences::general::text("无效的正文定位", "Invalid body reference"),
        )
    };
    let Some(parts) = path
        .split('/')
        .map(crate::usage::percent_decode)
        .collect::<Option<Vec<_>>>()
    else {
        return bad();
    };
    let parts: Vec<&str> = parts.iter().map(String::as_str).collect();
    let [conversation, "body", segments @ ..] = parts.as_slice() else {
        return Response::not_found();
    };
    let Some(loc) = locator(segments).filter(|_| valid_id(conversation)) else {
        return bad();
    };
    let connection = match crate::db::read(root) {
        Ok(Some(connection)) => connection,
        Ok(None) => return Response::not_found(),
        Err(error) => return Response::error(500, &error),
    };
    match read(&connection, conversation, loc) {
        Ok(Some(text)) => Response::json(&json!({"text": text})),
        Ok(None) => Response::not_found(),
        Err(error) => Response::error(500, &error.to_string()),
    }
}

#[cfg(test)]
mod tests;
