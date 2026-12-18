//! Read-only view of the service's `seat-picks/` folder for the scoring page's seat-pick view
//! (ADR-0150 §4–5). The service alone writes and prunes these files; nothing here creates,
//! changes or removes one.
#[cfg(test)]
mod tests;

use crate::scores::{open_plain, short};
use crate::{data::Reader, response::Response};
use serde_json::{Map, Value, json};
use std::fs;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::SystemTime;

const DIR: &str = "seat-picks";
/// Day files looked at per request, newest first; retention keeps far fewer.
const MAX_FILES: usize = 400;
/// Bytes read from one day file, and from all of them together, per request.
const MAX_FILE_BYTES: u64 = 8 * 1024 * 1024;
const MAX_TOTAL_BYTES: u64 = 32 * 1024 * 1024;
/// A longer line is skipped like a damaged one.
const MAX_LINE_BYTES: usize = 256 * 1024;
/// Records returned per request; the counters still cover every record read.
const MAX_LISTED: usize = 100;
const MAX_SEATS: usize = 32;
const MAX_CANDIDATES: usize = 32;
const MAX_ID_CHARS: usize = 128;
const MAX_NAME_CHARS: usize = 128;
const MAX_TASK_CHARS: usize = 400;
const MAX_REASON_CHARS: usize = 300;
const MAX_ERROR_CHARS: usize = 2000;

pub(crate) fn request(reader: &Reader, method: &str, path: &str) -> Response {
    if method != "GET" {
        return Response::error(405, "此路由只接受 GET");
    }
    if path != "/app/seat-picks" {
        return Response::not_found();
    }
    let mut value = cached(reader.root());
    value["decision_mode"] = json!(decision_mode(reader.root()));
    Response::json(&value)
}

/// Whether the decision model picks the seats (seats.json `picker`): the menu bar panel shows the
/// decision model's strip only then (ADR-0150 §5, ADR-0155 §7).
fn decision_mode(root: &Path) -> bool {
    crate::seats::decision_picks(root)
}

/// What the day files look like: their names, sizes and change times. Lines are only appended,
/// so an unchanged signature means an unchanged answer.
type Signature = Vec<(String, u64, Option<SystemTime>)>;

/// The last answer and what the folder looked like then: the open view asks every second, and
/// re-reading up to the byte caps each time would cost far more than looking at the folder.
static LAST: Mutex<Option<(PathBuf, Signature, Value)>> = Mutex::new(None);

fn signature(root: &Path) -> Signature {
    let Some(dir) = picks_dir(root) else {
        return Vec::new();
    };
    let mut files: Signature = fs::read_dir(&dir)
        .into_iter()
        .flatten()
        .flatten()
        .filter_map(|entry| {
            let name = entry.file_name().into_string().ok()?;
            // Not entry.metadata(): on Windows the listing's size and time can lag an append.
            let meta = fs::symlink_metadata(entry.path()).ok()?;
            day_file(&name).then(|| (name, meta.len(), meta.modified().ok()))
        })
        .collect();
    files.sort();
    files
}

fn cached(root: &Path) -> Value {
    let now = signature(root);
    let mut last = LAST
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    if let Some((at, seen, value)) = last.as_ref()
        && at == root
        && *seen == now
    {
        return value.clone();
    }
    let value = list(root);
    *last = Some((root.to_path_buf(), now, value.clone()));
    value
}

fn picks_dir(root: &Path) -> Option<PathBuf> {
    let dir = root.join(DIR);
    // A junction is a reparse point, not a symlink, on Windows; plain_dir refuses both.
    crate::bots::store::plain_dir(&dir).then_some(dir)
}

/// `YYYY-MM-DD.jsonl`, the only names the service writes and the only ones read here.
fn day_file(name: &str) -> bool {
    name.strip_suffix(".jsonl").is_some_and(|day| {
        let bytes = day.as_bytes();
        bytes.len() == 10
            && bytes.iter().enumerate().all(|(index, byte)| match index {
                4 | 7 => *byte == b'-',
                _ => byte.is_ascii_digit(),
            })
    })
}

#[derive(Default)]
struct Totals {
    picks: u64,
    rerouted: u64,
    failed: u64,
    skipped: u64,
    truncated: bool,
}

fn list(root: &Path) -> Value {
    let mut totals = Totals::default();
    let mut records = Vec::new();
    if let Some(dir) = picks_dir(root) {
        let mut names: Vec<String> = fs::read_dir(&dir)
            .into_iter()
            .flatten()
            .flatten()
            .filter_map(|entry| entry.file_name().into_string().ok())
            .filter(|name| day_file(name))
            .collect();
        // Date names sort by day; the newest days are the ones worth reading under the caps.
        names.sort_by(|a, b| b.cmp(a));
        if names.len() > MAX_FILES {
            names.truncate(MAX_FILES);
            totals.truncated = true;
        }
        let mut budget = MAX_TOTAL_BYTES;
        for name in names {
            if budget == 0 {
                totals.truncated = true;
                break;
            }
            let Some(mut file) = open_plain(&dir.join(&name)) else {
                continue;
            };
            let length = file.metadata().map_or(0, |meta| meta.len());
            let limit = budget.min(MAX_FILE_BYTES);
            let Some((bytes, read)) = newest_bytes(&mut file, length, limit) else {
                continue;
            };
            // What was read counts, kept or not, so a cut line cannot reopen the budget.
            budget = budget.saturating_sub(read.max(1));
            totals.truncated |= length > limit;
            // Within a day the newest line is the last one.
            let mut day = parse_lines(&bytes, &mut totals);
            day.reverse();
            records.extend(day);
        }
    }
    // Days are read newest first and lines newest first, so equal times keep that order.
    records.sort_by(|a: &Value, b: &Value| b["at"].as_u64().cmp(&a["at"].as_u64()));
    // A pick that asked the decision model has a `running` line and later its result under the
    // same id: the newest line of an id is the one that counts.
    let mut seen = std::collections::HashSet::new();
    records.retain(|record| seen.insert(record["id"].as_str().unwrap_or_default().to_owned()));
    for record in &mut records {
        let rerouted = rerouted(record);
        record["rerouted"] = json!(rerouted);
        if record["outcome"] == "running" {
            continue;
        }
        totals.picks += 1;
        totals.rerouted += u64::from(rerouted);
        totals.failed += u64::from(record["outcome"] == "failed");
    }
    records.truncate(MAX_LISTED);
    json!({
        "records": records,
        "counts": { "picks": totals.picks, "rerouted": totals.rerouted, "failed": totals.failed },
        "skipped": totals.skipped,
        "truncated": totals.truncated,
    })
}

/// The complete lines in the last `limit` bytes of a day file, and how many bytes were read:
/// lines are appended, so the newest records are at its end. The byte before the window is read
/// too, so a window that starts exactly on a line keeps that line and a cut one is dropped
/// rather than read as a damaged record.
fn newest_bytes(file: &mut fs::File, length: u64, limit: u64) -> Option<(Vec<u8>, u64)> {
    let start = length.saturating_sub(limit);
    let from = start.saturating_sub(1);
    file.seek(SeekFrom::Start(from)).ok()?;
    let mut bytes = Vec::new();
    file.take(length - from).read_to_end(&mut bytes).ok()?;
    let read = bytes.len() as u64;
    if start > 0 {
        let cut = bytes
            .iter()
            .position(|byte| *byte == b'\n')
            .map_or(bytes.len(), |at| at + 1);
        bytes.drain(..cut);
    }
    Some((bytes, read))
}

/// Records from the complete lines of `bytes`; a trailing partial line is still being
/// written (or was cut by a cap) and is neither shown nor counted as damaged.
fn parse_lines(bytes: &[u8], totals: &mut Totals) -> Vec<Value> {
    let mut out = Vec::new();
    for line in bytes.split_inclusive(|byte| *byte == b'\n') {
        if line.last() != Some(&b'\n') {
            break;
        }
        let body = &line[..line.len() - 1];
        if body.iter().all(u8::is_ascii_whitespace) {
            continue;
        }
        match (body.len() <= MAX_LINE_BYTES)
            .then(|| record(body))
            .flatten()
        {
            Some(value) => out.push(value),
            None => totals.skipped += 1,
        }
    }
    out
}

/// A pick was rerouted when it picked a seat and that seat had at least one `skipped` candidate
/// ordered before its `first` candidate (meaning its configured first choice was blocked).
fn rerouted(record: &Value) -> bool {
    let Some(picked) = record["picked"].as_str() else {
        return false;
    };
    record["outcome"] == "picked"
        && record["seats"]
            .as_array()
            .into_iter()
            .flatten()
            .filter(|seat| seat["id"] == picked)
            .any(|seat| {
                let Some(candidates) = seat["candidates"].as_array() else {
                    return false;
                };
                let Some(first) = candidates
                    .iter()
                    .position(|candidate| candidate["status"] == "first")
                else {
                    return false;
                };
                candidates[..first]
                    .iter()
                    .any(|candidate| candidate["status"] == "skipped")
            })
}

fn text(value: &Value, max: usize) -> Option<Value> {
    value.as_str().map(|text| json!(short(text, max)))
}

/// A string field clipped to `max`, or null when absent or not a string.
fn text_or_null(value: &Value, key: &str, max: usize) -> Value {
    value
        .get(key)
        .and_then(|v| text(v, max))
        .unwrap_or(Value::Null)
}

/// One record line reduced to what the page draws; a line that does not fit ADR-0150 §4 is `None`.
fn record(line: &[u8]) -> Option<Value> {
    let document: Value = serde_json::from_slice(line).ok()?;
    if document.get("version")?.as_u64()? != 1 {
        return None;
    }
    let id = document
        .get("id")?
        .as_str()
        .filter(|id| !id.is_empty() && id.chars().count() <= MAX_ID_CHARS)?;
    let at = document.get("at")?.as_u64()?;
    let outcome = document
        .get("outcome")?
        .as_str()
        .filter(|outcome| matches!(*outcome, "running" | "picked" | "unavailable" | "failed"))?;
    let decider = match document.get("decider") {
        None | Some(Value::Null) => Value::Null,
        Some(decider) => json!({
            "source": short(decider.get("source")?.as_str()?, MAX_NAME_CHARS),
            "model": short(decider.get("model")?.as_str()?, MAX_NAME_CHARS),
        }),
    };
    let error = match document.get("error") {
        None | Some(Value::Null) => Value::Null,
        Some(error) => json!({
            "code": text_or_null(error, "code", MAX_NAME_CHARS),
            "message": text_or_null(error, "message", MAX_ERROR_CHARS),
        }),
    };
    let seats = document
        .get("seats")?
        .as_array()?
        .iter()
        .take(MAX_SEATS)
        .map(seat)
        .collect::<Option<Vec<Value>>>()?;
    let picked = text_or_null(&document, "picked", MAX_ID_CHARS);
    // A pick that names no seat is as damaged as a missing field.
    if outcome == "picked" && picked.as_str().is_none_or(str::is_empty) {
        return None;
    }
    let mut out = Map::new();
    out.insert("id".into(), json!(id));
    out.insert("at".into(), json!(at));
    for key in ["host", "mode", "access"] {
        out.insert(key.into(), text_or_null(&document, key, 32));
    }
    out.insert(
        "task".into(),
        text_or_null(&document, "task", MAX_TASK_CHARS),
    );
    out.insert("decider".into(), decider);
    out.insert("outcome".into(), json!(outcome));
    out.insert("error".into(), error);
    out.insert("picked".into(), picked);
    out.insert("seats".into(), Value::Array(seats));
    Some(Value::Object(out))
}

fn seat(seat: &Value) -> Option<Value> {
    let candidates = seat
        .get("candidates")?
        .as_array()?
        .iter()
        .take(MAX_CANDIDATES)
        .map(candidate)
        .collect::<Option<Vec<Value>>>()?;
    let probability = seat
        .get("probability")
        .and_then(Value::as_f64)
        .filter(|p| p.is_finite())
        .map_or(Value::Null, |p| json!(p.clamp(0.0, 1.0)));
    Some(json!({
        "id": short(seat.get("id")?.as_str()?, MAX_ID_CHARS),
        "name": text_or_null(seat, "name", MAX_NAME_CHARS),
        "kind": text_or_null(seat, "kind", 32),
        "probability": probability,
        "candidates": candidates,
    }))
}

fn candidate(candidate: &Value) -> Option<Value> {
    let status = candidate
        .get("status")?
        .as_str()
        .filter(|status| matches!(*status, "skipped" | "first" | "backup"))?;
    let mut out = Map::new();
    for key in ["provider", "instance", "model", "effort", "account"] {
        out.insert(key.into(), text_or_null(candidate, key, MAX_NAME_CHARS));
    }
    out.insert("status".into(), json!(status));
    out.insert(
        "reason".into(),
        text_or_null(candidate, "reason", MAX_REASON_CHARS),
    );
    out.insert(
        "resets_at".into(),
        candidate
            .get("resets_at")
            .and_then(Value::as_u64)
            .map_or(Value::Null, |at| json!(at)),
    );
    out.insert("by".into(), text_or_null(candidate, "by", 16));
    // The configured weight of a random draw; the service writes it only when it is not 1.
    if let Some(weight) = candidate
        .get("weight")
        .and_then(Value::as_u64)
        .filter(|weight| (2..=crate::members::MAX_WEIGHT).contains(weight))
    {
        out.insert("weight".into(), json!(weight));
    }
    Some(Value::Object(out))
}
