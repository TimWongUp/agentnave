//! Where a workspace's work began: handoff directory for boss-only handoffs, else the creating
//! boss session's own working directory when readable, falling back to its earliest surviving
//! dispatch. It decides the workspace's project and never moves when later calls work elsewhere.

use super::*;

/// (time, conversation, call number, directory); the smallest is the earliest. A call without a
/// readable time sorts last so it never claims the origin from a dated one.
pub(crate) type Origin = (i64, String, usize, String);

/// A private chat's calls each have a directory and a time; a meeting has one directory and
/// the time it was created.
pub(super) fn snapshot_origin(snapshot: &Snapshot) -> Option<Origin> {
    let director = &snapshot.view["director"];
    let id = &snapshot.item.id;
    let time = |value: &str| timestamp(value).unwrap_or(i64::MAX);
    if snapshot.item.mode == "task" {
        array(director, "tasks")
            .enumerate()
            .filter_map(|(number, task)| {
                let cwd = opt_text(task, "cwd")?;
                Some((time(text(task, "time")), id.clone(), number, cwd))
            })
            .min()
    } else {
        let cwd = opt_text(director, "cwd")?;
        Some((time(text(director, "created")), id.clone(), 0, cwd))
    }
}

pub(crate) fn origin_cwds_with_fallback(
    chats: &BTreeSet<String>,
    fallback: &BTreeMap<String, Origin>,
    handoffs: &HashMap<String, Handoff>,
    boss_cwds: &HashMap<String, String>,
) -> BTreeMap<String, String> {
    let mut cwds = BTreeMap::new();
    for group in chats {
        let boss = boss_cwds
            .get(group)
            .map(String::as_str)
            .map(str::trim)
            .filter(|cwd| !cwd.is_empty());
        if let Some(cwd) = boss {
            cwds.insert(group.clone(), cwd.to_owned());
        } else if let Some(origin) = fallback.get(group) {
            cwds.insert(group.clone(), origin.3.clone());
        }
    }
    for (id, handoff) in handoffs {
        if let Some(cwd) = handoff.cwd.as_deref().filter(|cwd| !cwd.is_empty())
            && handoff.title.is_some()
            && valid_id(id)
            && !chats.contains(id)
        {
            cwds.insert(id.clone(), cwd.to_owned());
        }
    }
    cwds
}

pub(crate) fn fallback_origins(
    snapshots: &[Snapshot],
) -> (BTreeSet<String>, BTreeMap<String, Origin>) {
    let mut found: BTreeMap<String, Origin> = BTreeMap::new();
    let mut chats = BTreeSet::new();
    for snapshot in snapshots {
        let Some(group) = chat_group(&snapshot.item) else {
            continue;
        };
        chats.insert(group.clone());
        let Some(origin) = snapshot_origin(snapshot) else {
            continue;
        };
        match found.get(&group) {
            Some(known) if *known <= origin => {}
            _ => {
                found.insert(group, origin);
            }
        }
    }
    (chats, found)
}

/// The directory each workspace belongs to: handoff directory for boss-only handoffs, else
/// the boss session's own working directory when readable, falling back to the earliest surviving
/// dispatch.
pub(crate) fn origin_cwds(
    snapshots: &[Snapshot],
    handoffs: &HashMap<String, Handoff>,
    boss_cwds: &HashMap<String, String>,
) -> BTreeMap<String, String> {
    let (chats, found) = fallback_origins(snapshots);
    origin_cwds_with_fallback(&chats, &found, handoffs, boss_cwds)
}
