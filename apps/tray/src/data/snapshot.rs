use serde_json::Value;
use std::collections::HashSet;
use std::sync::Arc;

#[derive(Clone, Debug, PartialEq)]
pub struct Item {
    pub id: String,
    pub title: String,
    pub mode: String,
    pub host: Option<String>,
    pub manager_session: Option<String>,
    pub status: String,
    /// Last activity as Studio recorded it (RFC 3339); empty in older snapshots.
    pub updated: String,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Overview {
    /// Most recently changed first.
    pub items: Vec<Item>,
    pub unavailable: Vec<(String, String)>,
    /// Structured failures for consumers that need to distinguish recovery from new work.
    pub(super) unreadable: HashSet<String>,
    pub(super) scan_error: Option<String>,
    pub missing: bool,
    pub running: usize,
    pub review: usize,
    /// How many people the menu bar shows at work, in its icon and its panel alike.
    pub at_work: usize,
}

impl Overview {
    pub fn count(&self, status: &str) -> usize {
        match status {
            "running" => self.running,
            "review" => self.review,
            _ => self
                .items
                .iter()
                .filter(|item| item.status == status)
                .count(),
        }
    }

    /// Whether a zero running count may simply reflect an unreadable database or view row.
    pub fn running_uncertain(&self) -> bool {
        self.scan_error.is_some() || !self.unreadable.is_empty()
    }
}

#[derive(Clone)]
pub(crate) struct Snapshot {
    pub item: Item,
    pub view: Arc<Value>,
    pub live: bool,
    pub live_updated: Option<String>,
}

/// Count actual invocations, never conversations or merged desk identities.
pub(crate) fn call_counts(snapshot: &Snapshot) -> (usize, usize) {
    let view = &snapshot.view["director"];
    let tasks = view["tasks"].as_array().into_iter().flatten();
    let seats = view["round"]["seats"].as_array().into_iter().flatten();
    let mut running = 0;
    let mut review = 0;
    for call in tasks.chain(seats) {
        if call["review"] == "pending" || call["status"] == "review" {
            review += 1;
        } else if call["status"] == "running" {
            running += 1;
        }
    }
    (running, review)
}

/// How many people of an office are at work: each running task (one waiting on a question is
/// still running), and everyone at a meeting that is on, whether or not they have answered.
/// What has no office in the panel counts nobody.
pub(crate) fn at_work(snapshot: &Snapshot) -> usize {
    if is_hidden_from_office(snapshot) || crate::stage::chat_group(&snapshot.item).is_none() {
        return 0;
    }
    if snapshot.item.mode == "task" {
        return call_counts(snapshot).0;
    }
    if crate::stage::conversation_status(snapshot) != "running" {
        return 0;
    }
    snapshot.view["director"]["seats"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|seat| {
            seat["provider"]
                .as_str()
                .is_some_and(|name| !name.is_empty())
        })
        .count()
}

/// Deterministic `boss_key(host, "tray-dream")` matching Python's `native_sessions.boss_key`:
/// `"s-" + sha256(json.dumps([host, "tray-dream"])).hexdigest()[:32]`.
pub(crate) fn dream_manager_session(host: Option<&str>) -> String {
    use sha2::{Digest, Sha256};
    use std::fmt::Write;
    let host_json = match host {
        Some(h) => serde_json::to_string(h).unwrap_or_else(|_| "null".to_owned()),
        None => "null".to_owned(),
    };
    let payload = format!("[{host_json}, \"tray-dream\"]");
    let digest = Sha256::digest(payload.as_bytes());
    let mut out = String::with_capacity(34);
    out.push_str("s-");
    for byte in &digest[..16] {
        let _ = write!(&mut out, "{byte:02x}");
    }
    out
}

/// Structural check for tray background memory-organization (dream) records, covering both new
/// and legacy records without inspecting titles, without deleting raw rows, and without matching
/// ordinary tasks that happen to share a title.
pub(crate) fn is_background_dream_parts(
    mode: &str,
    host: Option<&str>,
    manager_session: Option<&str>,
    view: Option<&Value>,
) -> bool {
    if mode != "task" {
        return false;
    }
    let Some(ms) = manager_session else {
        return false;
    };
    // Most office rows are ordinary tasks. Reject them before hashing the host on every poll.
    if let Some(tasks) = view.and_then(|v| v["director"]["tasks"].as_array())
        && tasks
            .iter()
            .any(|task| task["role"].as_str() != Some("dream"))
    {
        return false;
    }
    ms == dream_manager_session(host)
}

pub(crate) fn is_background_dream(snapshot: &Snapshot) -> bool {
    is_background_dream_parts(
        &snapshot.item.mode,
        snapshot.item.host.as_deref(),
        snapshot.item.manager_session.as_deref(),
        Some(&snapshot.view),
    )
}

pub(crate) fn is_retired_bot_room_host(host: Option<&str>) -> bool {
    host == Some("bot-room")
}

pub(crate) fn is_hidden_from_office(snapshot: &Snapshot) -> bool {
    is_background_dream(snapshot) || is_retired_bot_room_host(snapshot.item.host.as_deref())
}
