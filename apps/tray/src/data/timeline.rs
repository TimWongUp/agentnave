//! Bounded JSONL reads for an explicitly opened task. No timeline scanning in the office poll.
use super::{Reader, Response, Snapshot, orphaned, snapshot, summary, valid_id};
use crate::stage::timeline::{event, snapshot as project};
use serde_json::{Value, json};
use std::fs::{self, File, Metadata};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::io::{self, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::Arc;

const PAGE: usize = 256 * 1024;
const ROW: usize = 16 * 1024;
const LIMIT: u64 = 8 * 1024 * 1024;

fn identity(id: &str) -> bool {
    let upper = id.to_ascii_uppercase();
    valid_id(id)
        && !matches!(upper.as_str(), "CON" | "NUL" | "PRN" | "AUX")
        && !matches!(
            upper.as_bytes(),
            [b'C', b'O', b'M', b'1'..=b'9'] | [b'L', b'P', b'T', b'1'..=b'9']
        )
}

fn current(reader: &Reader, cid: &str, tid: &str) -> Option<Value> {
    let conn = crate::db::read(reader.root()).ok()??;
    // Verify membership and read the latest saved projection in the same SQLite snapshot.
    let (body, host, manager): (String, Option<String>, Option<String>) = conn
        .query_row(
            "SELECT v.body, c.host, c.manager_session FROM views v
         JOIN conversations c ON c.id = v.conversation_id JOIN tasks t ON t.conversation_id = c.id
         WHERE c.kind = 'task' AND c.id = ?1 AND t.id = ?2",
            [cid, tid],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .ok()?;
    let saved = Arc::new(serde_json::from_str::<Value>(&body).ok()?);
    let item = summary(&saved)?;
    if item.id != cid
        || item.mode != "task"
        || snapshot::is_retired_bot_room_host(host.as_deref())
        || snapshot::is_background_dream_parts(
            "task",
            host.as_deref(),
            manager.as_deref(),
            Some(&saved),
        )
    {
        return None;
    }
    let view = orphaned::view(reader, &conn, cid, &saved);
    let snapshot = Snapshot {
        item,
        view,
        live: false,
        live_updated: None,
    };
    if snapshot::is_hidden_from_office(&snapshot) {
        return None;
    }
    let tasks = snapshot.view["director"]["tasks"].as_array()?;
    let task = tasks.iter().find(|t| t["id"] == tid)?;
    // A lead saves its result before waiting. Only its latest turn can still receive
    // phase events, and only while the service owns the conversation lock.
    let waiting = task["swarm_role"] == "sub_boss"
        && task["status"] == "succeeded"
        && task["invocation_id"].is_string()
        && tasks
            .iter()
            .rev()
            .find(|t| t["invocation_id"] == task["invocation_id"])
            .is_some_and(|latest| latest["id"] == tid)
        && matches!(
            crate::db::probe_lock(reader.root(), cid),
            Ok(crate::db::LockProbe::BusyOrUnsafe)
        );
    let mut result = project(task);
    result["waiting_for_children"] = json!(waiting);
    Some(result)
}

/// Whether a task left a record to open: the office asks for every task it lists, so nothing is read.
pub(crate) fn recorded(root: &Path, cid: &str, tid: &str) -> bool {
    identity(cid)
        && identity(tid)
        && checked_path(root, cid, tid).is_ok_and(|(_, meta)| meta.len() > 0)
}

fn checked_path(root: &Path, cid: &str, tid: &str) -> io::Result<(PathBuf, Metadata)> {
    let base = root.join("timelines");
    let dir = base.join(cid);
    let path = dir.join(format!("{tid}.jsonl"));
    for parent in [&base, &dir] {
        let meta = fs::symlink_metadata(parent)?;
        if !meta.is_dir() || !crate::db::plain_entry(&meta) {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
    }
    let before = fs::symlink_metadata(&path)?;
    if !before.is_file() || !crate::db::plain_entry(&before) {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    Ok((path, before))
}

fn open(root: &Path, cid: &str, tid: &str) -> io::Result<(File, Metadata)> {
    let (path, _before) = checked_path(root, cid, tid)?;
    let mut options = File::options();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        options.custom_flags(0x00200000).share_mode(3);
    }
    let file = options.open(&path)?;
    let meta = file.metadata()?;
    if !meta.is_file() || !crate::db::plain_entry(&meta) || meta.len() > LIMIT {
        return Err(io::ErrorKind::InvalidData.into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if meta.nlink() != 1 || (meta.dev(), meta.ino()) != (_before.dev(), _before.ino()) {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
    }
    Ok((file, meta))
}

// The offset is a complete-line boundary. The observed length and stamp distinguish a new
// generation (including an in-place truncate/refill) from a normal append at that boundary.
#[derive(Default)]
struct Cursor {
    offset: u64,
    length: u64,
    stamp: u64,
}

impl Cursor {
    fn parse(raw: &str) -> Option<Self> {
        let mut parts = raw.split('-');
        let offset = parts.next()?.parse().ok()?;
        let length = parts.next()?.parse().ok()?;
        let stamp = u64::from_str_radix(parts.next()?, 16).ok()?;
        (parts.next().is_none() && offset <= length && length <= LIMIT).then_some(Self {
            offset,
            length,
            stamp,
        })
    }
}

fn stamp(file: &mut File, meta: &Metadata, offset: u64) -> io::Result<u64> {
    let mut h = DefaultHasher::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        (meta.dev(), meta.ino()).hash(&mut h);
    }
    meta.created().ok().hash(&mut h);
    offset.hash(&mut h);
    let start = offset.saturating_sub(512);
    file.seek(SeekFrom::Start(start))?;
    let mut tail = vec![0; (offset - start) as usize];
    file.read_exact(&mut tail)?;
    if offset != 0 && tail.last() != Some(&b'\n') {
        return Ok(0);
    }
    tail.hash(&mut h);
    Ok(h.finish())
}

fn page(root: &Path, cid: &str, tid: &str, after: Option<&Cursor>) -> io::Result<Value> {
    let (mut file, meta) = open(root, cid, tid)?;
    let length = meta.len();
    let mut reset = false;
    let mut offset = 0;
    if let Some(cursor) = after {
        if length < cursor.length
            || cursor.stamp == 0
            || stamp(&mut file, &meta, cursor.offset)? != cursor.stamp
        {
            reset = true;
        } else {
            offset = cursor.offset;
        }
    }
    file.seek(SeekFrom::Start(offset))?;
    let mut bytes = vec![0; PAGE.min((length - offset) as usize)];
    file.read_exact(&mut bytes)?;
    let mut events = Vec::new();
    let mut incomplete = false;
    let mut damaged = false;
    let mut has_more = false;
    for (index, line) in bytes.split_inclusive(|b| *b == b'\n').enumerate() {
        if index == 200 {
            has_more = true;
            break;
        }
        if !line.ends_with(b"\n") {
            has_more = offset + (line.len() as u64) < length && line.len() < PAGE;
            incomplete |= !has_more;
            break;
        }
        offset += line.len() as u64;
        if line.len() <= ROW
            && let Some(row) = event(line, cid, tid)
        {
            incomplete |= row["kind"] == "gap";
            events.push(row);
        } else {
            damaged = true;
            incomplete = true;
        }
    }
    has_more |= bytes.len() == PAGE && offset < length && bytes.last() == Some(&b'\n');
    let signature = stamp(&mut file, &meta, offset)?;
    let cursor = format!("{offset}-{length}-{signature:x}");
    Ok(
        json!({"cursor":cursor, "reset":reset, "has_more":has_more, "incomplete":incomplete, "damaged":damaged, "events":events}),
    )
}

pub(super) fn respond(reader: &Reader, rest: &str) -> Response {
    let bad = || {
        Response::error(
            400,
            crate::preferences::general::text("无效的执行过程定位", "Invalid timeline reference"),
        )
    };
    let parts: Vec<_> = rest.split('/').collect();
    let (cid, tid, after) = match parts.as_slice() {
        [cid, "timeline", tid] => (*cid, *tid, None),
        [cid, "timeline", tid, "after", raw] => {
            let Some(cursor) = Cursor::parse(raw) else {
                return bad();
            };
            (*cid, *tid, Some(cursor))
        }
        _ => return bad(),
    };
    if !identity(cid) || !identity(tid) {
        return bad();
    }
    let Some(snapshot) = current(reader, cid, tid) else {
        return Response::not_found();
    };
    // Older tasks and those of a CLI without events never had a record; that is no damage to it.
    let mut result = page(reader.root(), cid, tid, after.as_ref()).unwrap_or_else(|error| {
        let missing = error.kind() == io::ErrorKind::NotFound;
        json!({
            "cursor":"", "reset":after.is_some(), "has_more":false, "missing":missing, "incomplete":!missing, "events":[]
        })
    });
    result["v"] = json!(1);
    result["conversation_id"] = json!(cid);
    result["task_id"] = json!(tid);
    result["snapshot"] = snapshot;
    Response::json(&result)
}

#[cfg(test)]
mod tests;
