//! Read-only view of the service's `scores/` folder for the scoring page (ADR-0149 §6).
//! The service alone writes these files; nothing here creates, changes or removes one.
mod media;
#[cfg(test)]
mod tests;

use crate::{data::Reader, response::Response};
use serde_json::{Map, Value, json};
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

const DIR: &str = "scores";
const ID_PREFIX: &str = "score-";
const ID_HEX_LEN: usize = 12;
/// A progress file is a few hundred bytes; anything larger is not one.
const MAX_STATUS_BYTES: u64 = 64 * 1024;
/// Status files looked at, and tasks listed, per request.
const MAX_SCANNED_TASKS: usize = 1000;
const MAX_LISTED_TASKS: usize = 100;
/// One response carries at most this much of a result file.
const MAX_CHUNK_BYTES: u64 = 4 * 1024 * 1024;
/// Bytes read from one result file in all; the rest is reported as truncated.
const MAX_RESULT_BYTES: u64 = 32 * 1024 * 1024;
/// A longer result line is skipped like a damaged one.
const MAX_LINE_BYTES: usize = 256 * 1024;
/// The service takes ids of up to 128 characters (not bytes).
const MAX_ID_CHARS: usize = 128;
const MAX_TEXT_CHARS: usize = 4000;
const MAX_ERROR_CHARS: usize = 500;
const STATUSES: [&str; 5] = ["running", "finished", "cancelled", "interrupted", "error"];

pub(crate) fn request(
    reader: &Reader,
    method: &str,
    path: &str,
    query: Option<&str>,
    range: Option<&str>,
) -> Response {
    let root = reader.root();
    let rest = path.strip_prefix("/app/scores/");
    // A scored video, played from the one file the service recorded (ADR-0149 §6).
    if let Some((id, object)) = rest.and_then(|rest| rest.split_once("/media/")) {
        if !matches!(method, "GET" | "HEAD") {
            return Response::error(405, "此路由只接受 GET");
        }
        if !valid_id(id) {
            return Response::error(404, "找不到打分任务");
        }
        return media::serve(root, id, object, range, method == "HEAD");
    }
    if method != "GET" {
        return Response::error(405, "此路由只接受 GET");
    }
    if path == "/app/scores" {
        return Response::json(&list(root));
    }
    let Some(id) = rest.filter(|id| valid_id(id)) else {
        return Response::error(404, "找不到打分任务");
    };
    let from = query
        .and_then(|query| query.split('&').find_map(|part| part.strip_prefix("from=")))
        .and_then(|value| value.parse::<u64>().ok())
        .unwrap_or(0);
    match detail(root, id, from) {
        Some(value) => Response::json(&value),
        None => Response::error(404, "找不到打分任务"),
    }
}

/// `score-` and twelve lowercase hex digits: the only names read from `scores/`.
fn valid_id(id: &str) -> bool {
    id.strip_prefix(ID_PREFIX).is_some_and(|hex| {
        hex.len() == ID_HEX_LEN && hex.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    })
}

fn scores_dir(root: &Path) -> Option<PathBuf> {
    let dir = root.join(DIR);
    let meta = fs::symlink_metadata(&dir).ok()?;
    (meta.is_dir() && !meta.file_type().is_symlink()).then_some(dir)
}

/// A regular file opened without following a link at its last component.
pub(crate) fn open_plain(path: &Path) -> Option<File> {
    let meta = fs::symlink_metadata(path).ok()?;
    if !meta.is_file() || meta.file_type().is_symlink() {
        return None;
    }
    let mut options = fs::OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let file = options.open(path).ok()?;
    file.metadata().ok()?.is_file().then_some(file)
}

fn read_limited(file: File, limit: u64) -> Option<Vec<u8>> {
    let mut bytes = Vec::new();
    file.take(limit + 1).read_to_end(&mut bytes).ok()?;
    (bytes.len() as u64 <= limit).then_some(bytes)
}

fn process_alive(pid: u64) -> bool {
    use sysinfo::{Pid, ProcessRefreshKind, ProcessesToUpdate, System};
    let Ok(pid) = u32::try_from(pid) else {
        return false;
    };
    if pid == 0 {
        return false;
    }
    let mut system = System::new();
    let pid = Pid::from_u32(pid);
    system.refresh_processes_specifics(
        ProcessesToUpdate::Some(&[pid]),
        true,
        ProcessRefreshKind::nothing(),
    );
    system.process(pid).is_some()
}

fn count(value: &Value, key: &str) -> Option<u64> {
    value.get(key).and_then(Value::as_u64)
}

pub(crate) fn short(text: &str, max_chars: usize) -> String {
    if text.chars().count() <= max_chars {
        return text.to_owned();
    }
    let mut cut: String = text.chars().take(max_chars.saturating_sub(1)).collect();
    cut.push('…');
    cut
}

/// The fields the page shows, from one progress file; a damaged file gives `None`.
/// A task still marked running whose service process is gone reads as interrupted, as the
/// service itself would mark it on its next start.
fn project_status(id: &str, document: &Value, alive: &dyn Fn(u64) -> bool) -> Option<Value> {
    if document.get("score_id").and_then(Value::as_str) != Some(id) {
        return None;
    }
    let mut status = document.get("status")?.as_str()?;
    if !STATUSES.contains(&status) {
        return None;
    }
    // Running without a usable process id is as good as running without a process.
    if status == "running" && !count(document, "pid").is_some_and(|pid| pid > 0 && alive(pid)) {
        status = "interrupted";
    }
    let source = document.get("source")?;
    let counts = document.get("counts")?;
    let mut out = Map::new();
    out.insert("score_id".into(), json!(id));
    out.insert("status".into(), json!(status));
    out.insert(
        "source".into(),
        json!({
            "provider": source.get("provider")?.as_str()?,
            "model": source.get("model")?.as_str()?,
        }),
    );
    out.insert("total".into(), json!(count(document, "total")?));
    out.insert("completed".into(), json!(count(document, "completed")?));
    out.insert(
        "counts".into(),
        json!({
            "keep": count(counts, "keep")?,
            "drop": count(counts, "drop")?,
            "review": count(counts, "review")?,
        }),
    );
    out.insert(
        "errors".into(),
        json!(count(document, "errors").unwrap_or(0)),
    );
    for key in ["created_at", "updated_at"] {
        let text = document.get(key).and_then(Value::as_str).unwrap_or("");
        out.insert(key.into(), json!(short(text, 40)));
    }
    for key in ["elapsed_ms", "top_n"] {
        if let Some(number) = count(document, key) {
            out.insert(key.into(), json!(number));
        }
    }
    for (key, max) in [("rank_by", 64), ("error", MAX_ERROR_CHARS)] {
        if let Some(text) = document.get(key).and_then(Value::as_str) {
            out.insert(key.into(), json!(short(text, max)));
        }
    }
    Some(Value::Object(out))
}

fn read_status(dir: &Path, id: &str) -> Option<Value> {
    let file = open_plain(&dir.join(format!("{id}.json")))?;
    let document: Value = serde_json::from_slice(&read_limited(file, MAX_STATUS_BYTES)?).ok()?;
    project_status(id, &document, &process_alive)
}

fn list(root: &Path) -> Value {
    let Some(dir) = scores_dir(root) else {
        return json!({ "tasks": [] });
    };
    let mut found: Vec<(std::time::SystemTime, String)> = fs::read_dir(&dir)
        .into_iter()
        .flatten()
        .flatten()
        .filter_map(|entry| {
            let name = entry.file_name().into_string().ok()?;
            let id = name.strip_suffix(".json")?;
            let modified = entry.metadata().ok()?.modified().ok()?;
            valid_id(id).then(|| (modified, id.to_owned()))
        })
        .collect();
    // The newest files are the ones worth reading when there are more than the cap.
    found.sort_by(|a, b| b.cmp(a));
    found.truncate(MAX_SCANNED_TASKS);
    let ids: Vec<String> = found.into_iter().map(|(_, id)| id).collect();
    let mut tasks: Vec<Value> = ids.iter().filter_map(|id| read_status(&dir, id)).collect();
    tasks.sort_by(|a, b| {
        let key = |task: &Value| task["created_at"].as_str().unwrap_or("").to_owned();
        key(b).cmp(&key(a))
    });
    tasks.truncate(MAX_LISTED_TASKS);
    json!({ "tasks": tasks })
}

fn detail(root: &Path, id: &str, from: u64) -> Option<Value> {
    let dir = scores_dir(root)?;
    let task = read_status(&dir, id)?;
    let (rows, next, more, skipped, truncated) = match open_plain(&dir.join(format!("{id}.jsonl")))
    {
        Some(file) => read_rows(file, from),
        None => (Vec::new(), 0, false, 0, false),
    };
    Some(json!({
        "task": task,
        "rows": rows,
        "next": next,
        "more": more,
        "skipped": skipped,
        "truncated": truncated,
    }))
}

/// Complete lines from byte `from`: the parsed rows, where to continue, whether more is
/// readable right now, how many lines were skipped, and whether the size cap cut the file.
fn read_rows(mut file: File, from: u64) -> (Vec<Value>, u64, bool, u64, bool) {
    let length = file.metadata().map_or(0, |meta| meta.len());
    let limit = length.min(MAX_RESULT_BYTES);
    let truncated = length > MAX_RESULT_BYTES;
    if from >= limit || file.seek(SeekFrom::Start(from)).is_err() {
        return (Vec::new(), from.min(limit), false, 0, truncated);
    }
    let end = limit.min(from + MAX_CHUNK_BYTES);
    let mut buffer = Vec::new();
    // A file cut short since it was measured reads as nothing more for now.
    if file.take(end - from).read_to_end(&mut buffer).is_err() || buffer.is_empty() {
        return (Vec::new(), from, false, 0, truncated);
    }
    let (rows, used, skipped) = parse_rows(&buffer, end < limit);
    let next = from + used as u64;
    (
        rows,
        next,
        next > from && next < limit && end < limit,
        skipped,
        truncated,
    )
}

/// Rows from the complete lines of `buffer`; a trailing partial line waits for the next read,
/// unless nothing in a full chunk ends a line, which is skipped whole.
fn parse_rows(buffer: &[u8], chunk_full: bool) -> (Vec<Value>, usize, u64) {
    let mut rows = Vec::new();
    let mut skipped = 0;
    let mut used = 0;
    for line in buffer.split_inclusive(|byte| *byte == b'\n') {
        if line.last() != Some(&b'\n') {
            break;
        }
        used += line.len();
        let body = &line[..line.len() - 1];
        if body.iter().all(u8::is_ascii_whitespace) {
            continue;
        }
        match (body.len() <= MAX_LINE_BYTES).then(|| row(body)).flatten() {
            Some(value) => rows.push(value),
            None => skipped += 1,
        }
    }
    if used == 0 && chunk_full {
        return (rows, buffer.len(), 1);
    }
    (rows, used, skipped)
}

/// One result line reduced to what the page draws; a line that does not fit the shape is `None`.
fn row(line: &[u8]) -> Option<Value> {
    let document: Value = serde_json::from_slice(line).ok()?;
    let id = document
        .get("id")?
        .as_str()
        .filter(|id| id.chars().count() <= MAX_ID_CHARS)?;
    let verdict = document
        .get("verdict")?
        .as_str()
        .filter(|verdict| matches!(*verdict, "keep" | "drop" | "review"))?;
    let object = document.get("object")?;
    let object = match object.get("kind")?.as_str()? {
        "text" => {
            json!({ "kind": "text", "text": short(object.get("text")?.as_str()?, MAX_TEXT_CHARS) })
        }
        // A video row's recorded `file` stays here; the page gets kind and path only.
        kind @ ("image" | "audio" | "video" | "pdf") => {
            json!({ "kind": kind, "path": short(object.get("path")?.as_str()?, 1024) })
        }
        _ => return None,
    };
    let answers = document
        .get("answers")
        .filter(|answers| answers.is_object())
        .cloned()
        .unwrap_or_else(|| json!({}));
    let reasons: Vec<&str> = document
        .get("reasons")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .collect();
    let mut out = json!({
        "id": id,
        "object": object,
        "status": if document.get("status").and_then(Value::as_str) == Some("error") { "error" } else { "scored" },
        "answers": answers,
        "verdict": verdict,
        "reasons": reasons,
    });
    if let Some(score) = document
        .get("score")
        .and_then(Value::as_f64)
        .filter(|s| s.is_finite())
    {
        out["score"] = json!(score);
    }
    Some(out)
}
