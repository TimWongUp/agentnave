//! Reuse the App's saved/live views; the database supplies earlier rounds' full seats,
//! which the view deliberately reduces to identities once a newer round starts.

use super::Reader;
use crate::alerts::{Observation, Readings};
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::sync::Arc;

/// Hold the view as well as its projection, so unchanged inputs need no round JSON parsing.
#[derive(Default)]
pub(super) struct Cache {
    by_id: HashMap<String, (Arc<Value>, Vec<Observation>)>,
    last_scan_gen: u64,
    last_readings: Option<Readings>,
}

impl Reader {
    pub(crate) fn alert_observations(&self) -> Result<Readings, String> {
        // A failed database read must not establish an empty startup baseline.
        let (database, overview, snapshots) = match self.scan_or_cache() {
            super::ScanOutcome::Cached(cached) => {
                let cache = self.alerts.lock().unwrap_or_else(|p| p.into_inner());
                if cache.last_scan_gen == cached.gen_id
                    && let Some(readings) = &cache.last_readings
                {
                    return Ok(readings.clone());
                }
                drop(cache);
                if let Some(error) = &cached.overview.scan_error {
                    return Err(error.clone());
                }
                return self.project_alert_observations(&cached, None);
            }
            super::ScanOutcome::Fresh(database, overview, snapshots) => {
                (database, overview, snapshots)
            }
        };
        let database = database?;
        if let Some(error) = overview.scan_error {
            return Err(error);
        }
        let mut cache = self.alerts.lock().unwrap_or_else(|p| p.into_inner());
        cache.last_scan_gen = 0;
        cache.last_readings = None;
        let mut events: Readings = overview
            .unreadable
            .into_iter()
            .map(|id| (id, None))
            .collect();
        let mut seen = HashSet::new();
        for snapshot in &snapshots {
            if super::snapshot::is_hidden_from_office(snapshot) {
                continue;
            }
            let id = &snapshot.item.id;
            seen.insert(id.clone());
            if !cache
                .by_id
                .get(id)
                .is_some_and(|(view, _)| Arc::ptr_eq(view, &snapshot.view))
            {
                let rounds = if snapshot.item.mode == "show" {
                    match saved_rounds(database.as_ref(), id) {
                        Ok(rounds) => rounds,
                        Err(_) => {
                            cache.by_id.remove(id);
                            events.insert(id.clone(), None);
                            continue;
                        }
                    }
                } else {
                    Vec::new()
                };
                let observations = crate::alerts::observations(snapshot, &rounds);
                cache
                    .by_id
                    .insert(id.clone(), (snapshot.view.clone(), observations));
            }
            if let Some((_, observations)) = cache.by_id.get(id) {
                events.insert(id.clone(), Some(observations.clone()));
            }
        }
        cache.by_id.retain(|id, _| seen.contains(id));
        Ok(events)
    }

    fn project_alert_observations(
        &self,
        cached: &super::CachedScan,
        mut database: Option<rusqlite::Connection>,
    ) -> Result<Readings, String> {
        let mut cache = self.alerts.lock().unwrap_or_else(|p| p.into_inner());
        let mut events: Readings = cached
            .overview
            .unreadable
            .iter()
            .map(|id| (id.clone(), None))
            .collect();
        let mut seen = HashSet::new();
        let mut all_ok = true;
        for snapshot in &cached.visible_snapshots {
            let id = &snapshot.item.id;
            seen.insert(id.clone());
            if !cache
                .by_id
                .get(id)
                .is_some_and(|(view, _)| Arc::ptr_eq(view, &snapshot.view))
            {
                let rounds = if snapshot.item.mode == "show" {
                    if database.is_none() {
                        database = crate::db::read(&self.root)?;
                    }
                    match saved_rounds(database.as_ref(), id) {
                        Ok(rounds) => rounds,
                        Err(_) => {
                            all_ok = false;
                            cache.by_id.remove(id);
                            events.insert(id.clone(), None);
                            continue;
                        }
                    }
                } else {
                    Vec::new()
                };
                let observations = crate::alerts::observations(snapshot, &rounds);
                cache
                    .by_id
                    .insert(id.clone(), (snapshot.view.clone(), observations));
            }
            if let Some((_, observations)) = cache.by_id.get(id) {
                events.insert(id.clone(), Some(observations.clone()));
            }
        }
        cache.by_id.retain(|id, _| seen.contains(id));
        if all_ok {
            cache.last_scan_gen = cached.gen_id;
            cache.last_readings = Some(events.clone());
        } else {
            cache.last_scan_gen = 0;
            cache.last_readings = None;
        }
        Ok(events)
    }
}

fn saved_rounds(connection: Option<&rusqlite::Connection>, id: &str) -> Result<Vec<Value>, String> {
    let Some(connection) = connection else {
        return Ok(Vec::new());
    };
    let mut query = connection
        .prepare("SELECT body FROM rounds WHERE conversation_id = ?1 ORDER BY number")
        .map_err(|e| e.to_string())?;
    let rows = query
        .query_map([id], |row| row.get::<_, String>(0))
        .map_err(|e| e.to_string())?;
    rows.map(|row| {
        let body = row.map_err(|e| e.to_string())?;
        serde_json::from_str(&body).map_err(|e| e.to_string())
    })
    .collect()
}
