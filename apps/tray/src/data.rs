//! Studio snapshots (ADR-0008) and the tray-only management routes (ADR-0012).
mod uninstall;

mod assets;
pub(crate) mod body;
mod cleanup_inputs;
mod git_pr;
mod orphaned;
mod request;
pub(crate) mod timeline;
pub(crate) use git_pr::is_non_isolated_in_dir;

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};

use crate::data_files::valid_id;
use crate::response::Response;
use boss_app::{BossApps, BossRows};

#[cfg(test)]
std::thread_local! {
    pub(crate) static DB_SCAN_COUNT: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}

mod alerts;
pub(crate) mod snapshot;
use snapshot::{Item, Overview, Snapshot, call_counts_value};
pub(crate) mod boss_app;

/// Studio rewrites live files every 1.5s; older ones were left by a server that crashed.
const LIVE_FRESH: Duration = Duration::from_secs(10);
const VERSION: u64 = 1;
/// Live files of this version carry only reply tails, laid over the saved views.
const LIVE_TAILS: u64 = 2;
/// Route answers are reused while their inputs stay the same, at most this long, since the
/// stage's two-hour window moves with the clock.
const ROUTE_REUSE: Duration = Duration::from_secs(30);
include!(concat!(env!("OUT_DIR"), "/office_art.rs"));

pub const CSP: &str = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; media-src 'self' blob: http://127.0.0.1:*; base-uri 'none'; frame-src 'self'; frame-ancestors 'self'";
/// The terminal page alone also allows inline styles, which xterm.js needs (ADR-0103).
pub const TERMINAL_CSP: &str = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; media-src 'self' blob: http://127.0.0.1:*; base-uri 'none'; frame-src 'self'; frame-ancestors 'self'";

/// (mtime, size, content hash, parsed value) of one JSON file.
type Cached = (SystemTime, u64, u64, Option<Arc<Value>>);

/// Pre-extracted immutable metadata for one saved view revision, so unchanged rows skip
/// repeated JSON traversals (`summary`, `unfinished`, `call_counts`).
struct ParsedView {
    rev: i64,
    view: Arc<Value>,
    item: Item,
    unfinished: bool,
    counts: (usize, usize),
}

/// (view revision, parsed view) for orphaned recovery cache.
type CachedView = (i64, Arc<Value>);

#[cfg(unix)]
type DbIdentity = (u64, u64);
#[cfg(not(unix))]
type DbIdentity = Option<SystemTime>;

fn db_identity(meta: &fs::Metadata) -> DbIdentity {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        (meta.dev(), meta.ino())
    }
    #[cfg(not(unix))]
    {
        meta.created().ok()
    }
}

/// Persistent read-only SQLite connection used solely for O(1) `PRAGMA data_version` change
/// detection. Never opens SQLite files via `std::fs::File` (which on POSIX releases the process's
/// `fcntl` locks when closed). Cleared when uninstall starts so Windows can remove the DB file.
pub(super) struct DbProbe {
    conn: rusqlite::Connection,
    identity: DbIdentity,
    last_version: i64,
}

/// Logical fingerprint of `agentnave.db` (via `PRAGMA data_version`) and `live/` directory mtime.
#[derive(Clone, PartialEq, Eq)]
struct DbStamp {
    db_epoch: u64,
    live_dir: Option<SystemTime>,
}

impl DbStamp {
    /// Live files can be created or updated within the same filesystem mtime tick, so only
    /// trust a cached scan when `live/` does not exist or its mtime has settled past `RACY_CLEAN`.
    fn live_settled(&self) -> bool {
        self.live_dir.is_none_or(boss_app::is_settled)
    }
}

pub(super) enum ScanOutcome {
    Cached(Arc<CachedScan>),
    Fresh(
        Result<Option<rusqlite::Connection>, String>,
        Box<Overview>,
        Vec<Snapshot>,
    ),
}
/// Shared idle scan shared across `overview()`, `alert_observations()`, and `route()`.
/// Only populated when there are no active live files, no unfinished conversations needing
/// lock probes, and no scan errors.
pub(super) struct CachedScan {
    stamp: DbStamp,
    pub(super) gen_id: u64,
    pub(super) overview: Overview,
    pub(super) visible_snapshots: Vec<Snapshot>,
    handoffs: Vec<(String, crate::stage::Handoff)>,
    handoff_map: HashMap<String, crate::stage::Handoff>,
    links: Vec<crate::stage::WorkspaceLink>,
    complete: bool,
    boss_rows: BossRows,
    origin_chats: BTreeSet<String>,
    origin_fallback: BTreeMap<String, crate::stage::Origin>,
    stage_ids: Vec<String>,
}

/// What identifies a route answer: snapshots, stage top-5 IDs (for single-group routes),
/// whether the data root exists, the reuse window, office desk limit and the accounts' names, handoffs, boss apps, CLI titles and the titles the user renamed.
type RouteKey = (
    Vec<crate::stage::SourceKey>,
    Vec<String>,
    bool,
    u64,
    (usize, crate::accounts::Names),
    Vec<(String, crate::stage::Handoff)>,
    Vec<(String, &'static str)>,
    (Vec<(String, boss_app::CliTitle)>, BTreeSet<String>),
    Vec<crate::isolated::Dir>,
    (
        Vec<(String, String)>,
        Vec<(String, crate::projects::Project)>,
    ),
    Vec<crate::stage::WorkspaceLink>,
    (
        Vec<crate::projects::ManualProject>,
        crate::projects::SidebarState,
    ),
);

/// A route answer with the views it was computed from, held so their addresses stay unique.
type RouteAnswer = (RouteKey, Vec<Arc<Value>>, Response);

/// One server's publication of running tasks' and seats' reply tails and reported models.
struct Live {
    payload: Arc<Value>,
    updated_at: Option<String>,
}

/// A live view built once per input: the saved views and live payload it came from (held so
/// their addresses stay unique), the live time, and the result.
type Merged = (Arc<Value>, Arc<Value>, Option<String>, Arc<Value>);

pub struct Reader {
    uninstalling: std::sync::atomic::AtomicBool,
    root: PathBuf,
    projects_dir: PathBuf,
    hosts: Mutex<Option<crate::hosts::Hosts>>,
    boss_homes: Mutex<boss_app::Homes>,
    tools: Arc<Mutex<Option<crate::tool_dirs::ToolDirs>>>,
    /// Parsed views by conversation, keyed on the row's revision, so polling parses only
    /// views that changed.
    summaries: Mutex<HashMap<String, ParsedView>>,
    /// Display-only recovery, reused by revision only after a fresh ownership probe.
    orphaned: Mutex<HashMap<String, CachedView>>,
    /// Parsed live files, keyed the same way; several routes poll within one publication.
    live_files: Mutex<HashMap<PathBuf, Cached>>,
    /// Live views by conversation, so unchanged inputs keep one Arc for the route caches.
    merged: Mutex<HashMap<String, Merged>>,
    routes: Mutex<HashMap<String, RouteAnswer>>,
    alerts: Mutex<alerts::Cache>,
    db_probe: Mutex<Option<DbProbe>>,
    db_epoch: AtomicU64,
    cached_scan: Mutex<Option<Arc<CachedScan>>>,
    scan_gen: AtomicU64,
    boss_apps: BossApps,
}

impl Reader {
    pub(crate) fn root(&self) -> &Path {
        &self.root
    }

    pub fn new(root: PathBuf) -> Self {
        let projects_dir = if cfg!(test) {
            root.join("tray-config")
        } else {
            crate::preferences::dir()
        };
        Self {
            uninstalling: std::sync::atomic::AtomicBool::new(false),
            root,
            projects_dir,
            hosts: Mutex::new(None),
            boss_homes: Mutex::new(boss_app::Homes::here()),
            tools: Arc::default(),
            summaries: Mutex::new(HashMap::new()),
            orphaned: Mutex::new(HashMap::new()),
            live_files: Mutex::new(HashMap::new()),
            merged: Mutex::new(HashMap::new()),
            routes: Mutex::new(HashMap::new()),
            alerts: Mutex::new(alerts::Cache::default()),
            db_probe: Mutex::new(None),
            db_epoch: AtomicU64::new(1),
            cached_scan: Mutex::new(None),
            scan_gen: AtomicU64::new(1),
            boss_apps: BossApps::new(),
        }
    }

    pub(super) fn workspace_origins(
        &self,
        database: &Result<Option<rusqlite::Connection>, String>,
        snapshots: &[Snapshot],
        handoffs: &HashMap<String, crate::stage::Handoff>,
    ) -> BTreeMap<String, String> {
        let boss_cwds = match database {
            Ok(Some(connection)) => self.boss_apps.cwds(connection, || self.boss_homes()),
            _ => HashMap::new(),
        };
        crate::stage::origin_cwds(snapshots, handoffs, &boss_cwds)
    }

    /// Current read-only workspace snapshots for tray-owned usage attribution.
    pub(crate) fn usage_views(
        &self,
    ) -> (
        Vec<Snapshot>,
        std::collections::BTreeMap<String, crate::projects::Project>,
    ) {
        let database = crate::db::read(&self.root);
        let (_, snapshots) = self.scan_with(&database);
        let handoffs = database
            .as_ref()
            .ok()
            .and_then(Option::as_ref)
            .and_then(handoffs)
            .unwrap_or_default()
            .into_iter()
            .collect();
        let origins = self.workspace_origins(&database, &snapshots, &handoffs);
        let projects = crate::projects::lookup(&origins, false);
        (snapshots, projects)
    }

    /// Read-only CLI boss workspaces and isolated directories for ADR-0115 Git/PR status.
    pub(crate) fn git_pr_targets(
        &self,
        selected: Option<&str>,
        limit: usize,
    ) -> (
        boss_app::Homes,
        Vec<crate::git_pr::WorkspaceTarget>,
        Vec<crate::git_pr::IsolatedTarget>,
    ) {
        let homes = self.boss_homes();
        let database = crate::db::read(&self.root);
        let (_, mut snapshots) = self.scan_with(&database);
        snapshots.retain(|s| !snapshot::is_hidden_from_office(s));
        let (handoffs_vec, apps_vec, owner_map) = match &database {
            Ok(Some(connection)) => (
                handoffs(connection).unwrap_or_default(),
                self.boss_apps.of(connection, || homes.clone()),
                workspace_owners(connection),
            ),
            _ => (Vec::new(), Vec::new(), HashMap::new()),
        };
        let handoff_map: HashMap<_, _> = handoffs_vec.into_iter().collect();
        let app_map: HashMap<_, _> = apps_vec.into_iter().collect();
        let origins = self.workspace_origins(&database, &snapshots, &handoff_map);
        let account_dirs: HashMap<String, PathBuf> = crate::accounts::read(&self.root)
            .unwrap_or_default()
            .into_iter()
            .map(|a| (a.id, a.dir))
            .collect();

        let isolated: Vec<crate::git_pr::IsolatedTarget> = crate::isolated::read(&self.root)
            .into_iter()
            .filter(|dir| !dir.collapsed)
            .map(|dir| crate::git_pr::IsolatedTarget {
                id: dir.id,
                workspace: dir.workspace,
                path: dir.path,
                branch: dir.branch,
            })
            .collect();
        let isolated_paths: Vec<PathBuf> =
            isolated.iter().map(|d| PathBuf::from(&d.path)).collect();
        let ws_meta = collect_workspace_meta(&snapshots, &handoff_map);
        let all_running: Vec<PathBuf> = snapshots
            .iter()
            .flat_map(|snap| crate::stage::running_in(&snap.view["director"]))
            .map(PathBuf::from)
            .collect();
        let mut eligible: Vec<(bool, i64, crate::git_pr::WorkspaceTarget)> = ws_meta
            .into_iter()
            .filter_map(|(id, (at, host))| {
                let app = app_map.get(&id).copied();
                if !crate::git_pr::is_cli_boss(host.as_deref(), app) {
                    return None;
                }
                let owner = owner_map.get(&id);
                let effective_host = owner.and_then(|o| o.host.clone()).or(host);
                let account_dir = owner
                    .and_then(|o| o.account.as_deref())
                    .and_then(|acc| account_dirs.get(acc))
                    .cloned();
                let cwd = origins.get(&id).map(PathBuf::from);
                let working = cwd.as_deref().is_some_and(|dir| {
                    all_running
                        .iter()
                        .any(|c| is_non_isolated_in_dir(c, dir, &isolated_paths))
                });
                Some((
                    selected == Some(id.as_str()),
                    at,
                    crate::git_pr::WorkspaceTarget {
                        id,
                        host: effective_host,
                        owner_key: owner.map(|o| o.key.clone()),
                        owner_file: owner.and_then(|o| o.file.clone()),
                        account_dir,
                        cwd,
                        working,
                    },
                ))
            })
            .collect();
        eligible.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| b.1.cmp(&a.1)));
        let workspaces = eligible
            .into_iter()
            .take(limit)
            .map(|(_, _, target)| target)
            .collect();

        (homes, workspaces, isolated)
    }

    /// Installed CLI names from the existing prepared members view.
    pub(crate) fn usage_uncovered(&self) -> Vec<String> {
        if crate::providers::PROVIDERS
            .iter()
            .all(|name| crate::usage::COVERED_PROVIDERS.contains(name))
        {
            return Vec::new();
        }
        let response = self.members(false);
        let value: Value = serde_json::from_slice(&response.body).unwrap_or_default();
        value["detected"]
            .as_object()
            .into_iter()
            .flatten()
            .filter(|(name, entry)| {
                !crate::usage::COVERED_PROVIDERS.contains(&name.as_str())
                    && entry["installed"] == true
            })
            .map(|(name, _)| name.clone())
            .collect()
    }

    pub fn overview(&self) -> Overview {
        match self.scan_or_cache() {
            ScanOutcome::Cached(cached) => cached.overview.clone(),
            ScanOutcome::Fresh(_, overview, _) => *overview,
        }
    }

    /// Probe `agentnave.db` via a persistent read-only connection's `PRAGMA data_version` and
    /// `live/` directory mtime. Returns `None` if uninstalling, the DB is absent, or probing fails.
    fn probe_stamp(&self) -> Option<DbStamp> {
        if self.uninstalling() {
            *self.db_probe.lock().unwrap_or_else(|p| p.into_inner()) = None;
            return None;
        }
        let db_path = crate::db::path(&self.root);
        let Ok(meta) = fs::metadata(&db_path) else {
            *self.db_probe.lock().unwrap_or_else(|p| p.into_inner()) = None;
            return None;
        };
        let identity = db_identity(&meta);
        let mut probe_guard = self.db_probe.lock().unwrap_or_else(|p| p.into_inner());
        let needs_open = probe_guard
            .as_ref()
            .is_none_or(|probe| probe.identity != identity);
        if needs_open {
            *probe_guard = None;
            let conn = crate::db::read(&self.root).ok()??;
            let _ = conn.busy_timeout(Duration::from_millis(50));
            let version: i64 = conn
                .query_row("PRAGMA data_version", [], |row| row.get(0))
                .ok()?;
            *probe_guard = Some(DbProbe {
                conn,
                identity,
                last_version: version,
            });
            self.db_epoch.fetch_add(1, Ordering::Relaxed);
        } else if let Some(probe) = probe_guard.as_mut() {
            let Ok(version) = probe
                .conn
                .query_row("PRAGMA data_version", [], |row| row.get::<_, i64>(0))
            else {
                *probe_guard = None;
                return None;
            };
            if version != probe.last_version {
                probe.last_version = version;
                self.db_epoch.fetch_add(1, Ordering::Relaxed);
            }
        }
        let db_epoch = self.db_epoch.load(Ordering::Relaxed);
        let live_dir = fs::metadata(self.root.join("live"))
            .and_then(|meta| meta.modified())
            .ok();
        Some(DbStamp { db_epoch, live_dir })
    }

    /// Scan `agentnave.db` once and store a shared `CachedScan` when the database is idle
    /// (no active live files, no unfinished conversations needing lock probes, and no errors).
    /// When the scan cannot be cached, returns the already-computed fresh result so callers
    /// never scan twice.
    pub(super) fn scan_or_cache(&self) -> ScanOutcome {
        let stamp_before = self.probe_stamp();
        if let Some(ref stamp) = stamp_before
            && stamp.live_settled()
            && let Some(hit) = self
                .cached_scan
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .as_ref()
                .filter(|cached| cached.stamp == *stamp)
                .cloned()
        {
            return ScanOutcome::Cached(hit);
        }
        let database = crate::db::read(&self.root);
        let (overview, snapshots, has_live, has_unfinished) = self.scan_with_flags(&database);
        let can_cache = matches!(&database, Ok(Some(_)))
            && stamp_before.is_some()
            && !has_live
            && !has_unfinished
            && !overview.missing
            && overview.scan_error.is_none()
            && overview.unreadable.is_empty();
        if !can_cache {
            *self.cached_scan.lock().unwrap_or_else(|p| p.into_inner()) = None;
            return ScanOutcome::Fresh(database, Box::new(overview), snapshots);
        }
        let Ok(Some(connection)) = &database else {
            return ScanOutcome::Fresh(database, Box::new(overview), snapshots);
        };
        let handoffs_opt = handoffs(connection);
        let links_opt = links(connection);
        let boss_rows_opt = BossRows::load(connection);
        let complete = handoffs_opt.is_some() && links_opt.is_some();
        let (Some(handoffs), Some(links), Some(boss_rows)) =
            (handoffs_opt, links_opt, boss_rows_opt)
        else {
            *self.cached_scan.lock().unwrap_or_else(|p| p.into_inner()) = None;
            return ScanOutcome::Fresh(database, Box::new(overview), snapshots);
        };
        let handoff_map: HashMap<_, _> = handoffs.iter().cloned().collect();
        let mut visible_snapshots = snapshots;
        visible_snapshots.retain(|s| !snapshot::is_hidden_from_office(s));
        let (origin_chats, origin_fallback) = crate::stage::fallback_origins(&visible_snapshots);
        let stage_ids = crate::stage::stage_ids_of(&visible_snapshots, &handoff_map);
        drop(database);
        let stamp_after = self.probe_stamp();
        let gen_id = self.scan_gen.fetch_add(1, Ordering::Relaxed);
        let cached = Arc::new(CachedScan {
            stamp: stamp_after
                .clone()
                .unwrap_or_else(|| stamp_before.clone().unwrap()),
            gen_id,
            overview,
            visible_snapshots,
            handoffs,
            handoff_map,
            links,
            complete,
            boss_rows,
            origin_chats,
            origin_fallback,
            stage_ids,
        });
        if stamp_after.is_some() && stamp_after == stamp_before && cached.stamp.live_settled() {
            *self.cached_scan.lock().unwrap_or_else(|p| p.into_inner()) = Some(cached.clone());
        }
        ScanOutcome::Cached(cached)
    }

    #[cfg(test)]
    fn scan(&self) -> (Overview, Vec<Snapshot>) {
        let database = crate::db::read(&self.root);
        self.scan_with(&database)
    }

    pub(super) fn scan_with(
        &self,
        database: &Result<Option<rusqlite::Connection>, String>,
    ) -> (Overview, Vec<Snapshot>) {
        let (overview, snapshots, _, _) = self.scan_with_flags(database);
        (overview, snapshots)
    }

    fn scan_with_flags(
        &self,
        database: &Result<Option<rusqlite::Connection>, String>,
    ) -> (Overview, Vec<Snapshot>, bool, bool) {
        #[cfg(test)]
        DB_SCAN_COUNT.with(|c| c.set(c.get() + 1));

        let mut overview = Overview::default();
        let rows = match database {
            Ok(Some(connection)) => view_rows(connection),
            Ok(None) => {
                overview.missing = true;
                Ok(Vec::new())
            }
            Err(error) => Err(error.clone()),
        };
        let rows = rows.unwrap_or_else(|error| {
            overview.scan_error = Some(error.clone());
            overview
                .unavailable
                .push((crate::db::path(&self.root).display().to_string(), error));
            Vec::new()
        });
        let mut live = self.live();
        let has_live = !live.is_empty();
        let mut has_unfinished = false;
        let mut merged = self.merged.lock().unwrap_or_else(|p| p.into_inner());
        let mut shown = HashSet::new();
        let mut cache = self.summaries.lock().unwrap_or_else(|p| p.into_inner());
        let mut seen = HashSet::new();
        let mut snapshots = Vec::new();
        let mut items = Vec::new();
        for (id, rev, written_ms) in rows {
            if !valid_id(&id) {
                continue;
            }
            seen.insert(id.clone());
            let cached_hit = cache.get(&id).is_some_and(|entry| entry.rev == rev);
            if !cached_hit {
                let parsed = database
                    .as_ref()
                    .ok()
                    .and_then(Option::as_ref)
                    .and_then(|connection| view_body(connection, &id))
                    .and_then(|body| serde_json::from_str::<Value>(&body).ok())
                    .filter(|value| version(value) == Some(VERSION))
                    .and_then(|value| {
                        let item = summary(&value).filter(|item| item.id == id)?;
                        let unfinished = orphaned::unfinished(&value);
                        let counts = call_counts_value(&value);
                        Some(ParsedView {
                            rev,
                            view: Arc::new(value),
                            item,
                            unfinished,
                            counts,
                        })
                    });
                if let Some(entry) = parsed {
                    cache.insert(id.clone(), entry);
                } else {
                    cache.remove(&id);
                }
            }
            let saved_entry = cache.get(&id);
            let saved_view = saved_entry.map(|entry| entry.view.clone());
            let current = live.remove(&id).and_then(|live| {
                let view = live_view(&mut merged, &id, saved_view.as_ref(), &live)?;
                shown.insert(id.clone());
                Some((view, live.updated_at))
            });
            let is_live = current.is_some();
            let modified = if is_live {
                SystemTime::now()
            } else {
                UNIX_EPOCH + Duration::from_millis(u64::try_from(written_ms).unwrap_or(0))
            };
            if let Some((view, live_updated)) = current {
                if let Some(item) = summary(&view).filter(|item| item.id == id) {
                    let (running, review) = call_counts_value(&view);
                    overview.running += running;
                    overview.review += review;
                    items.push((modified, item.clone()));
                    snapshots.push(Snapshot {
                        item,
                        view,
                        live: true,
                        live_updated,
                    });
                    continue;
                }
            } else if let Some(entry) = saved_entry {
                if !entry.unfinished {
                    overview.running += entry.counts.0;
                    overview.review += entry.counts.1;
                    items.push((modified, entry.item.clone()));
                    snapshots.push(Snapshot {
                        item: entry.item.clone(),
                        view: entry.view.clone(),
                        live: false,
                        live_updated: None,
                    });
                    continue;
                }
                has_unfinished = true;
                let view = database.as_ref().ok().and_then(Option::as_ref).map_or_else(
                    || entry.view.clone(),
                    |connection| orphaned::view(self, connection, &id, &entry.view),
                );
                if let Some(item) = summary(&view).filter(|item| item.id == id) {
                    let (running, review) = call_counts_value(&view);
                    overview.running += running;
                    overview.review += review;
                    items.push((modified, item.clone()));
                    snapshots.push(Snapshot {
                        item,
                        view,
                        live: false,
                        live_updated: None,
                    });
                    continue;
                }
            }
            overview.unreadable.insert(id.clone());
            overview.unavailable.push((
                format!("{}#{id}", crate::db::path(&self.root).display()),
                "视图快照无法读取或版本不受支持".to_owned(),
            ));
        }
        merged.retain(|id, _| shown.contains(id));
        cache.retain(|id, _| seen.contains(id));
        self.orphaned
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .retain(|id, _| seen.contains(id));
        items.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| a.1.id.cmp(&b.1.id)));
        overview.items = items.into_iter().map(|(_, item)| item).collect();
        overview.unavailable.sort();
        (overview, snapshots, has_live, has_unfinished)
    }

    /// Stage and chat answers, reused while relevant snapshots and the reuse window are unchanged.
    fn route(&self, path: &str) -> Response {
        let (database, overview, mut snapshots) = match self.scan_or_cache() {
            ScanOutcome::Cached(cached) => return self.route_from_cached(path, &cached),
            ScanOutcome::Fresh(database, overview, snapshots) => (database, overview, snapshots),
        };
        snapshots.retain(|s| !snapshot::is_hidden_from_office(s));
        let window = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs()
            / ROUTE_REUSE.as_secs();
        let limit = crate::settings::office_desk_limit(&self.root);
        let accounts = crate::accounts::Names::read(&self.root);
        let (handoffs, links, apps, titles, boss_cwds) = match &database {
            Ok(Some(connection)) => {
                let h = handoffs(connection);
                let l = links(connection);
                let rows = BossRows::load_best_effort(connection);
                let (apps, titles, cwds) =
                    self.boss_apps.route_data_from(&rows, || self.boss_homes());
                (h, l, apps, titles, cwds)
            }
            _ => (None, None, Vec::new(), Vec::new(), HashMap::new()),
        };
        // Records of directories are only forgotten when every workspace was read.
        let complete = !overview.missing
            && overview.scan_error.is_none()
            && overview.unreadable.is_empty()
            && handoffs.is_some()
            && links.is_some();
        let handoffs = handoffs.unwrap_or_default();
        let links = links.unwrap_or_default();
        let handoff_map: HashMap<_, _> = handoffs.iter().cloned().collect();
        let app_map: HashMap<_, _> = apps.iter().cloned().collect();
        let title_map: HashMap<_, _> = titles.iter().cloned().collect();
        let renamed = crate::manage::renamed_titles(&self.projects_dir);
        let data_exists = self.root.is_dir();
        let mut dirs = crate::isolated::read(&self.root);
        let origins = crate::stage::origin_cwds(&snapshots, &handoff_map, &boss_cwds);
        let mut projects = crate::projects::lookup(&origins, complete);
        let (manual_projects, sidebar) = if path == "/app/chats" {
            (
                crate::projects::manual::list(&self.projects_dir),
                crate::projects::sidebar::load(&self.projects_dir),
            )
        } else {
            (Vec::new(), Default::default())
        };
        let (sources, stage_ids, key_handoffs, key_apps, key_titles, key_links, key_origins, views) =
            if let Some(group_id) = crate::stage::watched_group(path) {
                let group_id = group_id.as_str();
                dirs.retain(|dir| dir.workspace == group_id);
                let rel_links: Vec<_> = links
                    .iter()
                    .filter(|l| {
                        l.source == group_id
                            || l.target.as_deref() == Some(group_id)
                            || (l.target.is_none() && l.target_boss == group_id)
                    })
                    .cloned()
                    .collect();
                let mut watched = HashSet::from([group_id.to_owned()]);
                for l in &rel_links {
                    watched.insert(l.source.clone());
                    if let Some(target) = &l.target {
                        watched.insert(target.clone());
                    }
                }
                projects.retain(|id, _| watched.contains(id));
                let stage_ids = crate::stage::stage_ids_of(&snapshots, &handoff_map);
                let mut sources = Vec::new();
                let mut views = Vec::new();
                for s in &snapshots {
                    if crate::stage::chat_group(&s.item).is_some_and(|id| watched.contains(&id)) {
                        sources.push(crate::stage::source_key(s));
                        views.push(s.view.clone());
                    }
                }
                let h = handoffs
                    .into_iter()
                    .filter(|(id, _)| watched.contains(id))
                    .collect();
                let a = apps
                    .into_iter()
                    .filter(|(id, _)| watched.contains(id))
                    .collect();
                let t = titles
                    .into_iter()
                    .filter(|(id, _)| watched.contains(id))
                    .collect();
                let o = origins
                    .iter()
                    .filter(|(id, _)| watched.contains(*id))
                    .map(|(k, v)| (k.clone(), v.clone()))
                    .collect();
                (sources, stage_ids, h, a, t, rel_links, o, views)
            } else {
                let sources = snapshots.iter().map(crate::stage::source_key).collect();
                let views = snapshots.iter().map(|s| s.view.clone()).collect();
                let o = origins
                    .iter()
                    .map(|(k, v)| (k.clone(), v.clone()))
                    .collect();
                (
                    sources,
                    Vec::new(),
                    handoffs,
                    apps,
                    titles,
                    links.clone(),
                    o,
                    views,
                )
            };
        let key = (
            sources,
            stage_ids,
            data_exists,
            window,
            (limit, accounts.clone()),
            key_handoffs,
            key_apps,
            (key_titles, renamed.clone()),
            dirs.clone(),
            (key_origins, projects.clone().into_iter().collect()),
            key_links,
            (manual_projects.clone(), sidebar.clone()),
        );
        let mut routes = self.routes.lock().unwrap_or_else(|p| p.into_inner());
        if let Some((saved, _, response)) = routes.get(path)
            && *saved == key
        {
            return response.clone();
        }
        let response = crate::stage::respond(
            path,
            snapshots,
            data_exists,
            limit,
            &handoff_map,
            &app_map,
            &crate::stage::Places {
                dirs: &dirs,
                origins: &origins,
                projects: &projects,
                links: &links,
                manual_projects: &manual_projects,
                sidebar: &sidebar,
                titles: &title_map,
                renamed: &renamed,
                root: &self.root,
                accounts: &accounts,
            },
        );
        // Focus routes vary; keep the few most recently asked for, not every group ever opened.
        if routes.len() >= 8 && !routes.contains_key(path) {
            routes.clear();
        }
        routes.insert(path.to_owned(), (key, views, response.clone()));
        response
    }

    fn route_from_cached(&self, path: &str, cached: &CachedScan) -> Response {
        let window = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs()
            / ROUTE_REUSE.as_secs();
        let limit = crate::settings::office_desk_limit(&self.root);
        let accounts = crate::accounts::Names::read(&self.root);
        let (apps, titles, boss_cwds) = self
            .boss_apps
            .route_data_from(&cached.boss_rows, || self.boss_homes());
        let renamed = crate::manage::renamed_titles(&self.projects_dir);
        let data_exists = self.root.is_dir();
        let mut dirs = crate::isolated::read(&self.root);
        let origins = crate::stage::origin_cwds_with_fallback(
            &cached.origin_chats,
            &cached.origin_fallback,
            &cached.handoff_map,
            &boss_cwds,
        );
        let mut projects = crate::projects::lookup(&origins, cached.complete);
        let (manual_projects, sidebar) = if path == "/app/chats" {
            (
                crate::projects::manual::list(&self.projects_dir),
                crate::projects::sidebar::load(&self.projects_dir),
            )
        } else {
            (Vec::new(), Default::default())
        };
        let (sources, stage_ids, key_handoffs, key_apps, key_titles, key_links, key_origins, views) =
            if let Some(group_id) = crate::stage::watched_group(path) {
                let group_id = group_id.as_str();
                dirs.retain(|dir| dir.workspace == group_id);
                let rel_links: Vec<_> = cached
                    .links
                    .iter()
                    .filter(|l| {
                        l.source == group_id
                            || l.target.as_deref() == Some(group_id)
                            || (l.target.is_none() && l.target_boss == group_id)
                    })
                    .cloned()
                    .collect();
                let mut watched = HashSet::from([group_id.to_owned()]);
                for l in &rel_links {
                    watched.insert(l.source.clone());
                    if let Some(target) = &l.target {
                        watched.insert(target.clone());
                    }
                }
                projects.retain(|id, _| watched.contains(id));
                let mut sources = Vec::new();
                let mut views = Vec::new();
                for s in &cached.visible_snapshots {
                    if crate::stage::chat_group(&s.item).is_some_and(|id| watched.contains(&id)) {
                        sources.push(crate::stage::source_key(s));
                        views.push(s.view.clone());
                    }
                }
                let h = cached
                    .handoffs
                    .iter()
                    .filter(|(id, _)| watched.contains(id))
                    .cloned()
                    .collect();
                let a = apps
                    .iter()
                    .filter(|(id, _)| watched.contains(id))
                    .cloned()
                    .collect();
                let t = titles
                    .iter()
                    .filter(|(id, _)| watched.contains(id))
                    .cloned()
                    .collect();
                let o = origins
                    .iter()
                    .filter(|(id, _)| watched.contains(*id))
                    .map(|(k, v)| (k.clone(), v.clone()))
                    .collect();
                (
                    sources,
                    cached.stage_ids.clone(),
                    h,
                    a,
                    t,
                    rel_links,
                    o,
                    views,
                )
            } else {
                let sources = cached
                    .visible_snapshots
                    .iter()
                    .map(crate::stage::source_key)
                    .collect();
                let views = cached
                    .visible_snapshots
                    .iter()
                    .map(|s| s.view.clone())
                    .collect();
                let o = origins
                    .iter()
                    .map(|(k, v)| (k.clone(), v.clone()))
                    .collect();
                (
                    sources,
                    Vec::new(),
                    cached.handoffs.clone(),
                    apps.clone(),
                    titles.clone(),
                    cached.links.clone(),
                    o,
                    views,
                )
            };
        let key = (
            sources,
            stage_ids,
            data_exists,
            window,
            (limit, accounts.clone()),
            key_handoffs,
            key_apps,
            (key_titles, renamed.clone()),
            dirs.clone(),
            (key_origins, projects.clone().into_iter().collect()),
            key_links,
            (manual_projects.clone(), sidebar.clone()),
        );
        let mut routes = self.routes.lock().unwrap_or_else(|p| p.into_inner());
        if let Some((saved, _, response)) = routes.get(path)
            && *saved == key
        {
            return response.clone();
        }
        let app_map: HashMap<_, _> = apps.into_iter().collect();
        let title_map: HashMap<_, _> = titles.into_iter().collect();
        let response = crate::stage::respond(
            path,
            cached.visible_snapshots.clone(),
            data_exists,
            limit,
            &cached.handoff_map,
            &app_map,
            &crate::stage::Places {
                dirs: &dirs,
                origins: &origins,
                projects: &projects,
                links: &cached.links,
                manual_projects: &manual_projects,
                sidebar: &sidebar,
                titles: &title_map,
                renamed: &renamed,
                root: &self.root,
                accounts: &accounts,
            },
        );
        if routes.len() >= 8 && !routes.contains_key(path) {
            routes.clear();
        }
        routes.insert(path.to_owned(), (key, views, response.clone()));
        response
    }

    /// Running work from servers that wrote within LIVE_FRESH.
    fn live(&self) -> HashMap<String, Live> {
        let mut cache = self.live_files.lock().unwrap_or_else(|p| p.into_inner());
        let mut seen = HashSet::new();
        let mut found: Vec<(SystemTime, HashMap<String, Live>)> = Vec::new();
        let now = SystemTime::now();
        for entry in fs::read_dir(self.root.join("live"))
            .into_iter()
            .flatten()
            .flatten()
        {
            let path = entry.path();
            let Some(meta) = entry.metadata().ok() else {
                continue;
            };
            let Some(modified) = meta.modified().ok() else {
                continue;
            };
            // Small clock skew counts as fresh; far-future mtimes after a backward clock jump do not.
            if path.extension().is_none_or(|ext| ext != "json") || !live_fresh(modified, now) {
                continue;
            }
            seen.insert(path.clone());
            let Some(payload) =
                cached(&mut cache, &path, &meta, |v| version(v) == Some(LIVE_TAILS))
            else {
                continue;
            };
            let Some(Value::Object(conversations)) = payload.get("conversations") else {
                continue;
            };
            let ids: Vec<String> = conversations.keys().cloned().collect();
            // Content changes only when necessary; heartbeats refresh its mtime.
            let updated_at = Some(crate::time_format::iso(
                modified
                    .duration_since(UNIX_EPOCH)
                    .unwrap_or_default()
                    .as_micros() as i64,
            ));
            found.push((
                modified,
                ids.into_iter()
                    .map(|id| {
                        let live = Live {
                            payload: payload.clone(),
                            updated_at: updated_at.clone(),
                        };
                        (id, live)
                    })
                    .collect(),
            ));
        }
        cache.retain(|path, _| seen.contains(path));
        found.sort_by_key(|(modified, _)| *modified);
        found
            .into_iter()
            .flat_map(|(_, conversations)| conversations)
            .collect()
    }
}

fn live_fresh(modified: SystemTime, now: SystemTime) -> bool {
    now.duration_since(modified)
        .is_ok_and(|age| age <= LIVE_FRESH)
        || modified
            .duration_since(now)
            .is_ok_and(|ahead| ahead <= LIVE_FRESH)
}

/// The action header and JSON body of a write, for a route that has already checked its method.
/// A page in the interface language the user picked.
fn page(html: &[u8]) -> Response {
    let general = crate::preferences::general::current();
    Response::ok(
        "text/html; charset=utf-8",
        crate::preferences::localize(html, &general),
    )
}

fn live_view(
    merged: &mut HashMap<String, Merged>,
    id: &str,
    saved: Option<&Arc<Value>>,
    live: &Live,
) -> Option<Arc<Value>> {
    let view = live.payload.get("conversations")?.get(id)?;
    let base = saved?.clone();
    if let Some((held, payload, at, out)) = merged.get(id)
        && Arc::ptr_eq(payload, &live.payload)
        && *at == live.updated_at
        && Arc::ptr_eq(held, &base)
    {
        return Some(out.clone());
    }
    let out = Arc::new(lay_tails(&base, view, live.updated_at.as_deref()));
    let entry = (
        base,
        live.payload.clone(),
        live.updated_at.clone(),
        out.clone(),
    );
    merged.insert(id.to_owned(), entry);
    Some(out)
}

/// A parsed JSON file from the cache, read again only when its mtime or size changed and
/// parsed again only when its content did: live heartbeats refresh the mtime alone.
fn cached(
    cache: &mut HashMap<PathBuf, Cached>,
    path: &Path,
    meta: &fs::Metadata,
    accept: impl Fn(&Value) -> bool,
) -> Option<Arc<Value>> {
    let modified = meta.modified().unwrap_or(UNIX_EPOCH);
    let len = meta.len();
    if let Some((m, l, _, value)) = cache.get(path)
        && *m == modified
        && *l == len
    {
        return value.clone();
    }
    let bytes = fs::read(path).ok();
    let hash = bytes.as_deref().map_or(0, |bytes| {
        let mut hasher = DefaultHasher::new();
        bytes.hash(&mut hasher);
        hasher.finish()
    });
    if let Some((m, l, h, value)) = cache.get_mut(path)
        && bytes.is_some()
        && *l == len
        && *h == hash
    {
        *m = modified;
        return value.clone();
    }
    let value = bytes
        .and_then(|bytes| serde_json::from_slice::<Value>(&bytes).ok())
        .filter(|value| accept(value))
        .map(Arc::new);
    cache.insert(path.to_path_buf(), (modified, len, hash, value.clone()));
    value
}

/// Every saved view's conversation, revision and write time (milliseconds since the epoch).
fn view_rows(connection: &rusqlite::Connection) -> Result<Vec<(String, i64, i64)>, String> {
    let mut statement = connection
        .prepare("SELECT conversation_id, rev, written_ms FROM views")
        .map_err(|e| e.to_string())?;
    statement
        .query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))
        .and_then(Iterator::collect)
        .map_err(|e| e.to_string())
}

/// Workspaces waiting for, or led by, another boss (ADR-0033), including one handed back to
/// its creator.
/// Handed-over workspaces; None when they could not be read.
fn handoffs(connection: &rusqlite::Connection) -> Option<Vec<(String, crate::stage::Handoff)>> {
    let version: i64 = connection
        .pragma_query_value(None, "user_version", |row| row.get(0))
        .ok()?;
    let origin = if version >= 3 {
        "coalesce(origin, id)"
    } else {
        "id"
    };
    let linked = if version >= 4 {
        " OR EXISTS (SELECT 1 FROM workspace_links WHERE source_workspace = workspaces.id)"
    } else {
        ""
    };
    let rows = connection
        .prepare(&format!(
            "SELECT id, owner != {origin} OR previous_host IS NOT NULL, owner_host, pending, \
             note, released, previous_host, title, cwd \
             FROM workspaces \
             WHERE pending = 1 OR owner != {origin} OR previous_host IS NOT NULL{linked} \
             ORDER BY id",
        ))
        .and_then(|mut statement| {
            statement
                .query_map([], |row| {
                    Ok((
                        row.get(0)?,
                        crate::stage::Handoff {
                            changed: row.get(1)?,
                            host: row.get(2)?,
                            pending: row.get(3)?,
                            note: row.get(4)?,
                            released: row.get(5)?,
                            previous_host: row.get(6)?,
                            title: row.get(7)?,
                            cwd: row.get(8)?,
                        },
                    ))
                })?
                .collect()
        });
    rows.ok()
}

fn links(connection: &rusqlite::Connection) -> Option<Vec<crate::stage::WorkspaceLink>> {
    let version: i64 = connection
        .pragma_query_value(None, "user_version", |row| row.get(0))
        .ok()?;
    if version < 4 {
        return Some(Vec::new());
    }
    connection
        .prepare(
            "SELECT source_workspace, target_boss, target_workspace, target_host, claimed_at \
             FROM workspace_links ORDER BY claimed_at ASC, source_workspace ASC, target_boss ASC",
        )
        .and_then(|mut statement| {
            statement
                .query_map([], |row| {
                    Ok(crate::stage::WorkspaceLink {
                        source: row.get(0)?,
                        target_boss: row.get(1)?,
                        target: row.get(2)?,
                        target_host: row.get(3)?,
                        claimed_at: row.get(4)?,
                    })
                })?
                .collect()
        })
        .ok()
}

fn collect_workspace_meta(
    snapshots: &[Snapshot],
    handoff_map: &HashMap<String, crate::stage::Handoff>,
) -> HashMap<String, (i64, Option<String>)> {
    let mut ws_meta: HashMap<String, (i64, Option<String>)> = HashMap::new();
    for snap in snapshots {
        let Some(group) = crate::stage::chat_group(&snap.item) else {
            continue;
        };
        let at = crate::time_format::timestamp(&snap.item.updated).unwrap_or_default();
        let entry = ws_meta.entry(group).or_insert((i64::MIN, None));
        if at >= entry.0 {
            entry.0 = at;
            entry.1 = snap.item.host.clone();
        }
    }
    for (id, ho) in handoff_map {
        let at = ho
            .released
            .as_deref()
            .and_then(crate::time_format::timestamp)
            .unwrap_or(i64::MIN);
        let entry = ws_meta.entry(id.clone()).or_insert((at, ho.host.clone()));
        if ho.changed && ho.host.is_some() {
            entry.1 = ho.host.clone();
        }
    }
    ws_meta
}

struct WorkspaceOwner {
    key: String,
    host: Option<String>,
    file: Option<PathBuf>,
    account: Option<String>,
}

fn workspace_owners(connection: &rusqlite::Connection) -> HashMap<String, WorkspaceOwner> {
    let has_account: bool = connection
        .query_row(
            "SELECT EXISTS (SELECT 1 FROM pragma_table_info('workspaces') WHERE name = 'owner_account')",
            [],
            |row| row.get(0),
        )
        .unwrap_or(false);
    let sql = if has_account {
        "SELECT id, owner, owner_host, owner_file, owner_account FROM workspaces"
    } else {
        "SELECT id, owner, owner_host, owner_file, NULL FROM workspaces"
    };
    let mut out = HashMap::new();
    if let Ok(mut stmt) = connection.prepare(sql)
        && let Ok(rows) = stmt.query_map([], |row| {
            Ok((
                row.get::<_, String>(0)?,
                WorkspaceOwner {
                    key: row.get(1)?,
                    host: row.get(2)?,
                    file: row.get::<_, Option<String>>(3)?.map(PathBuf::from),
                    account: row.get(4)?,
                },
            ))
        })
    {
        for (id, owner) in rows.flatten() {
            out.insert(id, owner);
        }
    }
    if let Ok(mut stmt) = connection.prepare(
        "SELECT DISTINCT manager_session, host FROM conversations WHERE manager_session IS NOT NULL",
    ) && let Ok(rows) = stmt.query_map([], |row| {
        Ok((row.get::<_, String>(0)?, row.get::<_, Option<String>>(1)?))
    }) {
        for (id, host) in rows.flatten() {
            out.entry(id.clone()).or_insert(WorkspaceOwner {
                key: id,
                host,
                file: None,
                account: None,
            });
        }
    }
    out
}

fn view_body(connection: &rusqlite::Connection, id: &str) -> Option<String> {
    connection
        .query_row(
            "SELECT body FROM views WHERE conversation_id = ?1",
            [id],
            |row| row.get(0),
        )
        .ok()
}

fn version(value: &Value) -> Option<u64> {
    value.get("version").and_then(Value::as_u64)
}

/// What the CLI is doing now, when its reply last grew and its latest tool names; each is
/// absent from older servers.
pub(crate) fn copy_progress(target: &mut Value, source: &Value) {
    for key in ["doing", "doing_since", "output_at"] {
        if let Some(value) = source[key].as_str() {
            target[key] = json!(value);
        }
    }
    if source["tools"].is_array() {
        target["tools"] = source["tools"].clone();
    }
}

/// The saved views with running work's reply tails, reported models and elapsed time laid
/// over them. Only work the saved views still show as running takes a tail.
fn lay_tails(saved: &Value, tails: &Value, updated_at: Option<&str>) -> Value {
    fn lay(target: &mut Value, tail: &Value) {
        target["output"] = tail["output"].clone();
        body::clear_output(target);
        if let Some(model) = tail["reported_model"].as_str() {
            target["reported_model"] = json!(model);
        }
        // A reported model can rename the member while it runs; absent from older servers.
        if tail["identity"].is_object() {
            target["identity"] = tail["identity"].clone();
        }
        copy_progress(target, tail);
    }
    let now = updated_at.and_then(crate::time_format::timestamp);
    let mut view = saved.clone();
    if let Some(tasks) = view
        .pointer_mut("/director/tasks")
        .and_then(Value::as_array_mut)
    {
        for task in tasks {
            let Some(tail) = task["id"].as_str().and_then(|id| tails["tasks"].get(id)) else {
                continue;
            };
            if task["status"] != "running" {
                continue;
            }
            lay(task, tail);
            if let (Some(now), Some(start)) = (
                now,
                task["time"]
                    .as_str()
                    .and_then(crate::time_format::timestamp),
            ) {
                task["elapsed_ms"] = json!((now - start).max(0) / 1000);
            }
        }
    }
    if let Some(seats) = view
        .pointer_mut("/director/round/seats")
        .and_then(Value::as_array_mut)
    {
        for seat in seats {
            let Some(tail) = seat["seat_id"]
                .as_str()
                .and_then(|id| tails["seats"].get(id))
            else {
                continue;
            };
            if seat["status"] == "running" {
                lay(seat, tail);
            }
        }
    }
    view
}

fn summary(snapshot: &Value) -> Option<Item> {
    if snapshot.get("version").and_then(Value::as_u64) != Some(VERSION) {
        return None;
    }
    let summary = snapshot.get("summary")?;
    let text = |key: &str| summary.get(key).and_then(Value::as_str).map(str::to_owned);
    Some(Item {
        id: text("id")?,
        title: text("title").unwrap_or_default(),
        mode: text("mode").unwrap_or_default(),
        host: text("host"),
        manager_session: text("manager_session"),
        status: text("status").unwrap_or_default(),
        updated: text("updated").unwrap_or_default(),
    })
}

#[cfg(test)]
mod tests;
