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
pub(crate) fn call_counts_value(view: &Value) -> (usize, usize) {
    let view = &view["director"];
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

pub(crate) fn call_counts(snapshot: &Snapshot) -> (usize, usize) {
    call_counts_value(&snapshot.view)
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
    if ms != dream_manager_session(host) {
        return false;
    }
    match view.and_then(|v| v["director"]["tasks"].as_array()) {
        Some(tasks) if !tasks.is_empty() => tasks
            .iter()
            .all(|task| task["role"].as_str() == Some("dream")),
        _ => true,
    }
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

pub(crate) fn is_hidden_from_office_parts(item: &Item, view: &Value) -> bool {
    is_background_dream_parts(
        &item.mode,
        item.host.as_deref(),
        item.manager_session.as_deref(),
        Some(view),
    ) || is_retired_bot_room_host(item.host.as_deref())
}

pub(crate) fn is_hidden_from_office(snapshot: &Snapshot) -> bool {
    is_background_dream(snapshot) || is_retired_bot_room_host(snapshot.item.host.as_deref())
}
