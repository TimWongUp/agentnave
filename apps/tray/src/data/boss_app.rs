//! Which app a Claude or Codex boss chats in. Each desktop app runs the same CLI as the terminal,
//! so the host stays `claude` or `codex` and only the session's own records tell them apart: a
//! Claude transcript's `entrypoint`, a Codex rollout's `originator`, and Claude Desktop's records
//! of the CLI sessions it ran. A boss shows where it chats now, so Claude's latest `entrypoint`
//! counts, not its first; the Codex `originator` values were measured here.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime};

use serde_json::Value;
use sha2::{Digest, Sha256};

pub(crate) const CLAUDE_DESKTOP: &str = "claude-desktop";
pub(crate) const CLAUDE_CLI: &str = "claude-cli";
pub(crate) const CODEX_DESKTOP: &str = "codex-desktop";
pub(crate) const CODEX_CLI: &str = "codex-cli";
pub(crate) const ANTIGRAVITY_DESKTOP: &str = "antigravity-desktop";
pub(crate) const ANTIGRAVITY_CLI: &str = "antigravity-cli";

/// How much of a transcript is searched at each end; a rollout's first line is its session_meta.
const WINDOW: u64 = 256 * 1024;
/// A Claude Desktop record larger than this is not read.
const RECORD_LIMIT: u64 = 8 << 20;
/// Retry missing transcripts periodically so sessions created slightly after workspace creation resolve.
const NEGATIVE_TTL: Duration = Duration::from_secs(15);
/// Only trust a directory or file mtime cache once its last write is older than this window, so
/// same-tick writes on coarse filesystems (and fast tests) never see stale listings.
const RACY_CLEAN: Duration = Duration::from_secs(2);

#[cfg(test)]
std::thread_local! {
    pub(crate) static SWEEP_COUNT: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
    pub(crate) static DIR_READ_COUNT: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
    pub(crate) static DESKTOP_PARSE_COUNT: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
    pub(crate) static RACY_WINDOW: std::cell::Cell<Duration> = const { std::cell::Cell::new(RACY_CLEAN) };
}

pub(super) fn is_settled(modified: SystemTime) -> bool {
    #[cfg(test)]
    let window = RACY_WINDOW.with(|w| w.get());
    #[cfg(not(test))]
    let window = RACY_CLEAN;
    SystemTime::now()
        .duration_since(modified)
        .is_ok_and(|age| age >= window)
}

fn dir_modified(dir: &Path) -> Option<SystemTime> {
    fs::metadata(dir).and_then(|meta| meta.modified()).ok()
}

mod antigravity;
mod cwd;
mod other;
mod title;
pub(crate) use title::CliTitle;

#[derive(Clone, Default, PartialEq, Eq)]
pub(crate) struct Homes {
    pub claude: Vec<PathBuf>,
    pub codex: Vec<PathBuf>,
    /// Claude Desktop's data folders, its third-party mode's included.
    pub desktop: Vec<PathBuf>,
    /// Where the other CLIs whose chat names can be read keep their sessions, by host.
    pub other: Vec<(String, PathBuf)>,
}

impl Homes {
    /// Before the hosts page has probed the login shell, only the app's own variables are known.
    pub(super) fn here() -> Self {
        if cfg!(test) {
            return Self::default();
        }
        let home = |variable: &str, fallback: &str| match std::env::var_os(variable) {
            Some(dir) if !dir.is_empty() => vec![PathBuf::from(dir)],
            _ => dirs::home_dir()
                .map(|home| home.join(fallback))
                .into_iter()
                .collect(),
        };
        let mut other: Vec<(String, PathBuf)> = other::HOSTS
            .iter()
            .filter_map(|host| Some(((*host).to_owned(), other::home_of(host)?)))
            .collect();
        if let Some(path) = antigravity::home() {
            other.push(("antigravity".to_owned(), path));
        }
        Self {
            claude: home("CLAUDE_CONFIG_DIR", ".claude"),
            codex: home("CODEX_HOME", ".codex"),
            other,
            ..Self::desktop_data()
        }
    }

    pub(crate) fn desktop_data() -> Self {
        let desktop = dirs::config_dir()
            .filter(|_| !cfg!(test))
            .map(|dir| vec![dir.join("Claude"), dir.join("Claude-3p")]);
        Self {
            desktop: desktop.unwrap_or_default(),
            ..Self::default()
        }
    }
}

type CachedDesktopFile = (u64, Option<SystemTime>, Vec<String>, Option<String>);

pub(super) type RouteData = (
    Vec<(String, &'static str)>,
    Vec<(String, CliTitle)>,
    HashMap<String, String>,
);

/// Cached per-directory listings and parsed Claude Desktop records, keyed by mtime/size so
/// periodic sweeps skip unchanged session directories and unchanged `local_*.json` files.
#[derive(Default)]
struct SweepCache {
    /// Leaf session directory -> (settled mtime, extracted `(boss_key, path)` entries).
    dirs: HashMap<PathBuf, (SystemTime, Vec<(String, PathBuf)>)>,
    /// Leaf Claude Desktop directory -> (settled mtime, `local_*.json` paths).
    desktop_dirs: HashMap<PathBuf, (SystemTime, Vec<PathBuf>)>,
    /// Claude Desktop `local_*.json` -> (len, mtime, extracted boss keys, cwd).
    desktop_files: HashMap<PathBuf, CachedDesktopFile>,
}

/// What a sweep of the session folders found, by boss key.
#[derive(Default)]
struct Found {
    homes: Option<Homes>,
    transcripts: HashMap<String, PathBuf>,
    other_transcripts: HashMap<String, PathBuf>,
    desktop: HashSet<String>,
    desktop_cwds: HashMap<String, String>,
    /// Antigravity bosses with no saved record, found by key in the CLI's or the desktop app's data.
    antigravity: HashMap<String, &'static str>,
    /// Bosses already looked for with when they missed, so gone records do not sweep on every poll
    /// while newly created transcripts still resolve once `NEGATIVE_TTL` passes.
    searched: HashMap<String, Instant>,
    cache: SweepCache,
}

type CachedCwd = (u64, Option<SystemTime>, Option<String>);

/// All database rows `BossApps` needs for one route pass, loaded once per DB change.
#[derive(Default)]
pub(super) struct BossRows {
    bosses: Vec<Boss>,
    other_title_rows: Vec<(String, String, String)>,
    missing_grok: Vec<(String, String)>,
    agy_rows: Vec<(String, String, Option<String>)>,
    cwd_bosses: Vec<Boss>,
}

impl BossRows {
    /// Strict load for cacheable scans: returns `None` if any query fails so transient SQLite
    /// errors are never cached until the next DB write.
    pub(super) fn load(connection: &rusqlite::Connection) -> Option<Self> {
        let hosts = other::HOSTS.map(|host| format!("'{host}'")).join(", ");
        let sql = format!(
            "SELECT id, owner_host, owner_file FROM workspaces \
             WHERE owner_host IN ({hosts}) AND owner_file IS NOT NULL"
        );
        let other_title_rows = connection
            .prepare(&sql)
            .and_then(|mut statement| {
                statement
                    .query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))?
                    .collect()
            })
            .ok()?;
        let missing_grok = connection
            .prepare(
                "SELECT id, owner FROM workspaces WHERE owner_host = 'grok' AND owner_file IS NULL",
            )
            .and_then(|mut statement| {
                statement
                    .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?
                    .collect()
            })
            .ok()?;
        let agy_rows = connection
            .prepare(
                "SELECT id, owner, owner_file FROM workspaces WHERE owner_host = 'antigravity'",
            )
            .and_then(|mut statement| {
                statement
                    .query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))?
                    .collect()
            })
            .ok()?;
        Some(Self {
            bosses: bosses_strict(connection)?,
            other_title_rows,
            missing_grok,
            agy_rows,
            cwd_bosses: cwd::bosses_strict(connection)?,
        })
    }

    /// Best-effort load for uncached fallback paths.
    pub(super) fn load_best_effort(connection: &rusqlite::Connection) -> Self {
        let hosts = other::HOSTS.map(|host| format!("'{host}'")).join(", ");
        let sql = format!(
            "SELECT id, owner_host, owner_file FROM workspaces \
             WHERE owner_host IN ({hosts}) AND owner_file IS NOT NULL"
        );
        let other_title_rows = connection
            .prepare(&sql)
            .and_then(|mut statement| {
                statement
                    .query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))?
                    .collect()
            })
            .unwrap_or_default();
        let missing_grok = connection
            .prepare(
                "SELECT id, owner FROM workspaces WHERE owner_host = 'grok' AND owner_file IS NULL",
            )
            .and_then(|mut statement| {
                statement
                    .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?
                    .collect()
            })
            .unwrap_or_default();
        let agy_rows = connection
            .prepare(
                "SELECT id, owner, owner_file FROM workspaces WHERE owner_host = 'antigravity'",
            )
            .and_then(|mut statement| {
                statement
                    .query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))?
                    .collect()
            })
            .unwrap_or_default();
        Self {
            bosses: bosses(connection),
            other_title_rows,
            missing_grok,
            agy_rows,
            cwd_bosses: cwd::bosses(connection),
        }
    }
}

pub(super) struct BossApps {
    /// The app a transcript names, by file and its length: transcripts only grow, so an
    /// unchanged length needs no second read and appended tails only scan new bytes.
    files: Mutex<HashMap<PathBuf, (u64, Option<&'static str>)>>,
    cwds: Mutex<HashMap<PathBuf, CachedCwd>>,
    found: Mutex<Found>,
}

struct Boss {
    workspace: String,
    key: String,
    host: String,
    file: Option<PathBuf>,
}

impl BossApps {
    pub fn new() -> Self {
        Self {
            files: Mutex::default(),
            cwds: Mutex::default(),
            found: Mutex::default(),
        }
    }

    #[cfg(test)]
    pub(crate) fn clear_searched_for_test(&self) {
        self.found
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .searched
            .clear();
    }

    /// Single-pass lookup of boss apps, CLI titles, and origin working directories from pre-loaded
    /// DB rows: resolves `homes`, locks `found`, and refreshes missing sessions once per request.
    pub(super) fn route_data_from(
        &self,
        rows: &BossRows,
        homes: impl FnOnce() -> Homes,
    ) -> RouteData {
        let homes = homes();
        let mut found = self.found.lock().unwrap_or_else(|p| p.into_inner());
        self.refresh_all(
            &mut found,
            &rows.bosses,
            &rows.missing_grok,
            &rows.cwd_bosses,
            &homes,
        );
        let apps = self.resolve_apps(&rows.bosses, &found);
        let titles = resolve_titles(rows, &found, &homes);
        let cwds = cwd::resolve_cwds(self, &rows.cwd_bosses, &found, &homes);
        (apps, titles, cwds)
    }

    /// Working directory of each workspace's original boss session, read from its session records.
    pub fn cwds(
        &self,
        connection: &rusqlite::Connection,
        homes: impl FnOnce() -> Homes,
    ) -> HashMap<String, String> {
        cwd::of(self, connection, homes)
    }

    /// Every workspace whose boss's app is known; the rest are left out. Resolve `homes`
    /// when a boss has no saved transcript, so newly probed roots can invalidate a miss.
    pub fn of(
        &self,
        connection: &rusqlite::Connection,
        homes: impl FnOnce() -> Homes,
    ) -> Vec<(String, &'static str)> {
        let bosses = bosses(connection);
        let mut found = self.found.lock().unwrap_or_else(|p| p.into_inner());
        self.refresh(&mut found, &bosses, homes);
        self.resolve_apps(&bosses, &found)
    }

    fn resolve_apps(&self, bosses: &[Boss], found: &Found) -> Vec<(String, &'static str)> {
        let mut apps: Vec<_> = bosses
            .iter()
            .filter_map(|boss| {
                if boss.host == "antigravity" {
                    // The service records an agy chat's file from desktop, CLI, or T3 Code ACP.
                    // T3 Code ACP sessions are neither Antigravity Desktop nor resumable CLI chats.
                    let app = match boss.file.as_deref() {
                        Some(file) if antigravity::is_acp_record(file) => return None,
                        Some(file) if antigravity::is_desktop_record(file) => ANTIGRAVITY_DESKTOP,
                        Some(_) => ANTIGRAVITY_CLI,
                        None => *found.antigravity.get(&boss.key)?,
                    };
                    return Some((boss.workspace.clone(), app));
                }
                let file = transcript(boss, found);
                let named = file.and_then(|file| self.named_by(&boss.host, file));
                let app = named.or_else(|| {
                    (boss.host == "claude" && found.desktop.contains(&boss.key))
                        .then_some(CLAUDE_DESKTOP)
                })?;
                Some((boss.workspace.clone(), app))
            })
            .collect();
        apps.sort_unstable();
        apps
    }

    /// The CLI's own name for each workspace's boss chat, for the workspaces whose CLI keeps one
    /// where the App can read it (Claude Code and Codex); the rest are left out.
    #[cfg(test)]
    pub fn titles(
        &self,
        connection: &rusqlite::Connection,
        homes: impl FnOnce() -> Homes,
    ) -> Vec<(String, CliTitle)> {
        let rows = BossRows::load_best_effort(connection);
        let homes = homes();
        let mut found = self.found.lock().unwrap_or_else(|p| p.into_inner());
        self.refresh_all(&mut found, &rows.bosses, &rows.missing_grok, &[], &homes);
        resolve_titles(&rows, &found, &homes)
    }

    /// Sweep again only for a boss not looked for yet, or whose transcript has since moved.
    fn refresh(&self, found: &mut Found, bosses: &[Boss], homes: impl FnOnce() -> Homes) {
        let needs_check = bosses.iter().any(|boss| {
            if boss.host == "antigravity" {
                boss.file.is_none() && !found.antigravity.contains_key(&boss.key)
            } else if boss.file.as_ref().is_some_and(|file| file.is_file()) {
                false
            } else {
                !found
                    .transcripts
                    .get(&boss.key)
                    .is_some_and(|known| known.is_file())
            }
        });
        if !needs_check {
            return;
        }
        let homes = homes();
        self.refresh_all(found, bosses, &[], &[], &homes);
    }

    /// Unified refresh across `of`, `titles`, and `cwds`: sweeps only the host groups that actually
    /// have missing sessions, and never triggers a Claude/Codex/Desktop sweep for an Antigravity miss.
    fn refresh_all(
        &self,
        found: &mut Found,
        bosses: &[Boss],
        missing_grok: &[(String, String)],
        cwd_bosses: &[Boss],
        homes: &Homes,
    ) {
        let roots_changed = found.homes.as_ref() != Some(homes);
        if roots_changed {
            found.searched.clear();
            found.transcripts.clear();
            found.desktop.clear();
            found.desktop_cwds.clear();
            found.other_transcripts.clear();
            found.cache = SweepCache::default();
            found.homes = Some(homes.clone());
        }

        let mut missing_swept = false;
        let mut missing_agy = HashSet::new();
        let mut missing_other = HashSet::new();
        let mut missing_keys = Vec::new();
        let mut record_missing = |key: &str| {
            if !missing_keys.iter().any(|k| k == key) {
                missing_keys.push(key.to_owned());
            }
        };

        for boss in bosses {
            if boss.host == "antigravity" {
                if boss.file.is_some() || found.antigravity.contains_key(&boss.key) {
                    continue;
                }
                missing_agy.insert(boss.key.clone());
                record_missing(&boss.key);
                continue;
            }
            if boss.file.as_ref().is_some_and(|file| file.is_file()) {
                continue;
            }
            if let Some(known) = found.transcripts.get(&boss.key) {
                if known.is_file() {
                    continue;
                }
                found.searched.remove(&boss.key);
            }
            missing_swept = true;
            record_missing(&boss.key);
        }

        for (_, owner) in missing_grok {
            if let Some(known) = found.transcripts.get(owner) {
                if known.is_file() {
                    continue;
                }
                found.searched.remove(owner);
            }
            missing_swept = true;
            record_missing(owner);
        }

        for boss in cwd_bosses {
            let host = boss.host.as_str();
            let is_swept = matches!(host, "claude" | "codex" | "grok");
            let is_other = matches!(host, "codebuddy" | "workbuddy" | "pi" | "deepseek");
            if !is_swept && !is_other {
                continue;
            }
            if boss.file.as_ref().is_some_and(|file| file.is_file()) {
                continue;
            }
            let known = if is_other {
                found.other_transcripts.get(&boss.key)
            } else {
                found.transcripts.get(&boss.key)
            };
            if let Some(path) = known {
                if path.is_file() {
                    continue;
                }
                found.searched.remove(&boss.key);
            }
            if is_other {
                missing_other.insert(boss.host.clone());
            } else {
                missing_swept = true;
            }
            record_missing(&boss.key);
        }

        if missing_keys.is_empty() {
            return;
        }
        let now = Instant::now();
        if !roots_changed
            && missing_keys.iter().all(|key| {
                found
                    .searched
                    .get(key)
                    .is_some_and(|at| now.duration_since(*at) < NEGATIVE_TTL)
            })
        {
            return;
        }

        if !roots_changed {
            found
                .searched
                .retain(|_, at| now.duration_since(*at) < NEGATIVE_TTL);
        }

        if !missing_agy.is_empty() {
            let cli_roots = antigravity::roots(homes);
            let desktop_roots = antigravity::desktop_roots(&cli_roots);
            for key in &missing_agy {
                let app = if antigravity::find_by_key(&cli_roots, key).is_some() {
                    ANTIGRAVITY_CLI
                } else if antigravity::find_by_key(&desktop_roots, key).is_some() {
                    ANTIGRAVITY_DESKTOP
                } else {
                    continue;
                };
                found.antigravity.insert(key.clone(), app);
            }
        }

        if missing_swept {
            sweep_cached(homes, found);
        }
        if !missing_other.is_empty() {
            cwd::sweep_other(
                homes,
                &missing_other,
                &mut found.other_transcripts,
                &mut found.cache,
            );
        }
        for key in missing_keys {
            found.searched.insert(key, now);
        }
    }

    fn named_by(&self, host: &str, file: &Path) -> Option<&'static str> {
        let len = fs::metadata(file).ok()?.len();
        let lock = || self.files.lock().unwrap_or_else(|p| p.into_inner());
        let cached = lock().get(file).copied();
        if let Some((seen, app)) = cached {
            if seen == len {
                return app;
            }
            // Codex's originator sits on line 1 and never changes as the rollout grows.
            if host != "claude" && app.is_some() && len > seen {
                lock().insert(file.to_owned(), (len, app));
                return app;
            }
            // For an active Claude transcript that already named an app, scan only appended bytes.
            if host == "claude"
                && len > seen
                && let Some(previous) = app
                && let Ok(delta) = claude_entrypoint_since(file, seen, len)
            {
                let next = Some(delta.as_deref().map_or(previous, claude_app));
                lock().insert(file.to_owned(), (len, next));
                return next;
            }
        }
        // Read without the lock; a transcript read whole that names no app is remembered too, a
        // failed read is tried again next time.
        let app = match host {
            "claude" => claude_entrypoint(file).ok()?.as_deref().map(claude_app),
            _ => codex_originator(file).ok()?.as_deref().and_then(codex_app),
        };
        lock().insert(file.to_owned(), (len, app));
        app
    }
}

fn resolve_titles(rows: &BossRows, found: &Found, homes: &Homes) -> Vec<(String, CliTitle)> {
    let mut titles: Vec<_> = rows
        .bosses
        .iter()
        .filter_map(|boss| {
            if boss.host == "antigravity" {
                return None;
            }
            let title = match boss.host.as_str() {
                "claude" => title::claude(transcript(boss, found)?),
                // Codex's index still names a chat whose rollout was archived or deleted, and
                // the saved path carries its ID.
                _ => {
                    let file = boss
                        .file
                        .as_ref()
                        .or_else(|| found.transcripts.get(&boss.key))?;
                    title::codex(&homes.codex, &rollout_id(file)?)
                }
            }?;
            Some((boss.workspace.clone(), title))
        })
        .collect();
    titles.extend(other_titles_from(rows, found, homes));
    titles.sort_unstable();
    titles
}

/// The names of the other CLIs' chats, from the session record each workspace saved (or from the
/// shared sweep / summary DB for Grok and Antigravity CLI when `owner_file` is absent).
fn other_titles_from(rows: &BossRows, found: &Found, homes: &Homes) -> Vec<(String, CliTitle)> {
    let mut titles: Vec<(String, CliTitle)> = rows
        .other_title_rows
        .iter()
        .filter_map(|(workspace, host, file)| {
            Some((workspace.clone(), other::title_of(host, Path::new(file))?))
        })
        .collect();
    for (workspace, owner) in &rows.missing_grok {
        if let Some(record) = found.transcripts.get(owner)
            && let Some(title) = other::title_of("grok", record)
        {
            titles.push((workspace.clone(), title));
        }
    }
    if !rows.agy_rows.is_empty() {
        let roots = antigravity::roots(homes);
        for (workspace, owner, file) in &rows.agy_rows {
            if let Some(title) =
                antigravity::title_for_workspace(&roots, owner, file.as_deref().map(Path::new))
            {
                titles.push((workspace.clone(), title));
            }
        }
    }
    titles
}

/// The session record a boss chat is known by: the one its workspace saved, else the one a sweep
/// of the session folders found.
fn transcript<'a>(boss: &'a Boss, found: &'a Found) -> Option<&'a PathBuf> {
    boss.file
        .as_ref()
        .filter(|file| file.is_file())
        .or_else(|| found.transcripts.get(&boss.key))
}

/// The ID a Codex rollout's file name carries.
fn rollout_id(path: &Path) -> Option<String> {
    let name = file_name(path);
    let stem = name
        .strip_suffix(".jsonl.zst")
        .or_else(|| name.strip_suffix(".jsonl"))?;
    codex_rollout_id(stem).map(str::to_owned)
}

/// The current boss of every workspace, and of older chats saved before workspaces were
/// recorded, whose group id is their boss's key.
type BossRowTuple = (String, String, String, Option<String>);

fn bosses_strict(connection: &rusqlite::Connection) -> Option<Vec<Boss>> {
    let query = |sql: &str| -> Option<Vec<BossRowTuple>> {
        connection
            .prepare(sql)
            .and_then(|mut statement| {
                statement
                    .query_map([], |row| {
                        Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?))
                    })?
                    .collect()
            })
            .ok()
    };
    let mut bosses = HashMap::new();
    let older = query(
        "SELECT manager_session, manager_session, host, NULL FROM conversations \
         WHERE manager_session IS NOT NULL AND host IN ('claude', 'codex')",
    )?;
    let recorded = query(
        "SELECT id, owner, owner_host, owner_file FROM workspaces \
         WHERE owner_host IN ('claude', 'codex', 'antigravity')",
    )?;
    let replaced: HashSet<String> = recorded.iter().map(|row| row.0.clone()).collect();
    for (workspace, key, host, file) in older
        .into_iter()
        .filter(|row| !replaced.contains(&row.0))
        .chain(recorded)
    {
        bosses.entry(workspace.clone()).or_insert(Boss {
            workspace,
            key,
            host,
            file: file.map(PathBuf::from),
        });
    }
    Some(bosses.into_values().collect())
}

fn bosses(connection: &rusqlite::Connection) -> Vec<Boss> {
    bosses_strict(connection).unwrap_or_default()
}

fn sweep(homes: &Homes) -> Found {
    let mut found = Found::default();
    sweep_cached(homes, &mut found);
    found
}

fn sweep_cached(homes: &Homes, found: &mut Found) {
    #[cfg(test)]
    SWEEP_COUNT.with(|c| c.set(c.get() + 1));

    let mut transcripts = HashMap::new();
    let cache = &mut found.cache;
    for claude in &homes.claude {
        dirs_at(&claude.join("projects"), 1, &mut |dir| {
            scan_leaf_dir(cache, dir, &mut transcripts, |path| {
                let id = file_name(path)
                    .strip_suffix(".jsonl")
                    .filter(|id| is_uuid(id))?;
                Some(boss_key("claude", id))
            });
        });
    }
    for codex in &homes.codex {
        let extract = |path: &Path| {
            let name = file_name(path);
            let stem = name
                .strip_suffix(".jsonl.zst")
                .or_else(|| name.strip_suffix(".jsonl"))?;
            Some(boss_key("codex", codex_rollout_id(stem)?))
        };
        dirs_at(&codex.join("sessions"), 3, &mut |dir| {
            scan_leaf_dir(cache, dir, &mut transcripts, extract);
        });
        scan_leaf_dir(
            cache,
            &codex.join("archived_sessions"),
            &mut transcripts,
            extract,
        );
    }
    for (host, home) in &homes.other {
        if host == "grok" {
            dirs_at(&home.join("sessions"), 1, &mut |parent| {
                scan_grok_parent(cache, parent, &mut transcripts);
            });
        }
    }
    let (desktop, desktop_cwds) = desktop_keys_cached(homes, cache);
    cache.dirs.retain(|dir, _| dir.is_dir());
    cache.desktop_dirs.retain(|dir, _| dir.is_dir());
    found.transcripts = transcripts;
    found.desktop = desktop;
    found.desktop_cwds = desktop_cwds;
}

/// Walk directories at `depth` levels below `dir`, invoking `each` on every leaf directory.
fn dirs_at(dir: &Path, depth: usize, each: &mut dyn FnMut(&Path)) {
    if depth == 0 {
        if dir.is_dir() {
            each(dir);
        }
        return;
    }
    for entry in fs::read_dir(dir).into_iter().flatten().flatten() {
        let path = entry.path();
        if depth == 1 {
            if path.is_dir() {
                each(&path);
            }
        } else {
            dirs_at(&path, depth - 1, each);
        }
    }
}

/// Scan one leaf directory of session files, reusing cached `(boss_key, path)` pairs when the
/// directory's mtime is unchanged and settled past `RACY_CLEAN`.
fn scan_leaf_dir(
    cache: &mut SweepCache,
    dir: &Path,
    transcripts: &mut HashMap<String, PathBuf>,
    extract: impl Fn(&Path) -> Option<String>,
) {
    let Some(modified) = dir_modified(dir) else {
        cache.dirs.remove(dir);
        return;
    };
    let settled = is_settled(modified);
    if settled
        && let Some((seen_mod, entries)) = cache.dirs.get(dir)
        && *seen_mod == modified
    {
        for (key, path) in entries {
            keep_newest(transcripts, key.clone(), path);
        }
        return;
    }
    #[cfg(test)]
    DIR_READ_COUNT.with(|c| c.set(c.get() + 1));

    let mut entries = Vec::new();
    for entry in fs::read_dir(dir).into_iter().flatten().flatten() {
        let path = entry.path();
        if let Some(key) = extract(&path) {
            keep_newest(transcripts, key.clone(), &path);
            entries.push((key, path));
        }
    }
    if settled {
        cache.dirs.insert(dir.to_owned(), (modified, entries));
    }
}

/// Grok keeps `<sessions>/<group>/<uuid>/summary.json`; cache per `<group>` dir when settled.
fn scan_grok_parent(
    cache: &mut SweepCache,
    parent: &Path,
    transcripts: &mut HashMap<String, PathBuf>,
) {
    let Some(modified) = dir_modified(parent) else {
        cache.dirs.remove(parent);
        return;
    };
    let settled = is_settled(modified);
    if settled
        && let Some((seen_mod, entries)) = cache.dirs.get(parent)
        && *seen_mod == modified
    {
        for (key, path) in entries {
            keep_newest(transcripts, key.clone(), path);
        }
        return;
    }
    #[cfg(test)]
    DIR_READ_COUNT.with(|c| c.set(c.get() + 1));

    let mut entries = Vec::new();
    let mut all_present = true;
    for entry in fs::read_dir(parent).into_iter().flatten().flatten() {
        let session_dir = entry.path();
        let id = file_name(&session_dir);
        if !is_uuid(id) {
            continue;
        }
        let summary = session_dir.join("summary.json");
        if summary.is_file() {
            let key = boss_key("grok", id);
            keep_newest(transcripts, key.clone(), &summary);
            entries.push((key, summary));
        } else if session_dir.is_dir() {
            all_present = false;
        }
    }
    if settled && all_present {
        cache.dirs.insert(parent.to_owned(), (modified, entries));
    }
}

/// The keys of the Claude chats Claude Desktop's own records count as its chats, and any startup
/// directory each record names. Unchanged `local_*.json` files are reused without re-parsing.
fn desktop_keys_cached(
    homes: &Homes,
    cache: &mut SweepCache,
) -> (HashSet<String>, HashMap<String, String>) {
    let mut keys = HashSet::new();
    let mut cwds = HashMap::new();
    let mut seen_files = HashSet::new();
    for data in &homes.desktop {
        for kind in ["claude-code-sessions", "local-agent-mode-sessions"] {
            dirs_at(&data.join(kind), 2, &mut |dir| {
                let paths = match dir_modified(dir) {
                    Some(modified) if is_settled(modified) => {
                        if let Some((seen_mod, cached_paths)) = cache.desktop_dirs.get(dir)
                            && *seen_mod == modified
                        {
                            cached_paths.clone()
                        } else {
                            #[cfg(test)]
                            DIR_READ_COUNT.with(|c| c.set(c.get() + 1));
                            let listed: Vec<PathBuf> = fs::read_dir(dir)
                                .into_iter()
                                .flatten()
                                .flatten()
                                .map(|entry| entry.path())
                                .filter(|path| {
                                    let name = file_name(path);
                                    name.starts_with("local_") && name.ends_with(".json")
                                })
                                .collect();
                            cache
                                .desktop_dirs
                                .insert(dir.to_owned(), (modified, listed.clone()));
                            listed
                        }
                    }
                    Some(_) => {
                        #[cfg(test)]
                        DIR_READ_COUNT.with(|c| c.set(c.get() + 1));
                        fs::read_dir(dir)
                            .into_iter()
                            .flatten()
                            .flatten()
                            .map(|entry| entry.path())
                            .filter(|path| {
                                let name = file_name(path);
                                name.starts_with("local_") && name.ends_with(".json")
                            })
                            .collect()
                    }
                    None => {
                        cache.desktop_dirs.remove(dir);
                        Vec::new()
                    }
                };
                for path in paths {
                    let Ok(meta) = fs::metadata(&path) else {
                        continue;
                    };
                    let len = meta.len();
                    if len > RECORD_LIMIT {
                        continue;
                    }
                    let modified = meta.modified().ok();
                    seen_files.insert(path.clone());
                    let settled = modified.is_some_and(is_settled);
                    let cached = settled
                        .then(|| cache.desktop_files.get(&path))
                        .flatten()
                        .filter(|(l, m, _, _)| *l == len && *m == modified)
                        .map(|(_, _, ks, cwd)| (ks.clone(), cwd.clone()));
                    let (file_keys, file_cwd) = match cached {
                        Some(hit) => hit,
                        None => {
                            #[cfg(test)]
                            DESKTOP_PARSE_COUNT.with(|c| c.set(c.get() + 1));
                            let parsed = fs::read_to_string(&path)
                                .ok()
                                .and_then(|text| serde_json::from_str::<Value>(&text).ok())
                                .map(|record| {
                                    let cwd = ["originCwd", "cwd"]
                                        .iter()
                                        .filter_map(|field| record[*field].as_str())
                                        .map(str::trim)
                                        .find(|dir| !dir.is_empty() && Path::new(dir).is_absolute())
                                        .map(str::to_owned);
                                    let ks: Vec<String> = desktop_session_ids(&record)
                                        .into_iter()
                                        .map(|id| boss_key("claude", id))
                                        .collect();
                                    (ks, cwd)
                                })
                                .unwrap_or_default();
                            if settled {
                                cache.desktop_files.insert(
                                    path.clone(),
                                    (len, modified, parsed.0.clone(), parsed.1.clone()),
                                );
                            }
                            parsed
                        }
                    };
                    for key in file_keys {
                        if let Some(cwd) = &file_cwd {
                            cwds.entry(key.clone()).or_insert_with(|| cwd.clone());
                        }
                        keys.insert(key);
                    }
                }
            });
        }
    }
    cache
        .desktop_files
        .retain(|path, _| seen_files.contains(path));
    (keys, cwds)
}

/// The CLI sessions Claude Desktop counts as one of its chats.
fn desktop_session_ids(record: &Value) -> Vec<&str> {
    let mut ids: Vec<&str> = [
        "cliSessionId",
        "unarchivedCliSessionId",
        "preClearCliSessionId",
    ]
    .iter()
    .filter_map(|key| record[key].as_str())
    .collect();
    ids.extend(
        record["priorCliSessionIds"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str),
    );
    if record["cliSessionId"].as_str().is_none()
        && let Some(id) = record["sessionId"]
            .as_str()
            .and_then(|id| id.strip_prefix("local_"))
    {
        ids.push(id);
    }
    ids
}

fn file_name(path: &Path) -> &str {
    path.file_name()
        .and_then(|name| name.to_str())
        .unwrap_or_default()
}

/// A session a chat moved between folders leaves copies; the last one written is the live one.
fn keep_newest(transcripts: &mut HashMap<String, PathBuf>, key: String, path: &Path) {
    let written = |path: &Path| fs::metadata(path).and_then(|m| m.modified()).ok();
    if transcripts
        .get(&key)
        .is_none_or(|known| written(known) < written(path))
    {
        transcripts.insert(key, path.to_owned());
    }
}

fn is_uuid(id: &str) -> bool {
    id.len() == 36
        && id.char_indices().all(|(at, c)| match at {
            8 | 13 | 18 | 23 => c == '-',
            _ => c.is_ascii_digit() || ('a'..='f').contains(&c),
        })
}

fn codex_rollout_id(stem: &str) -> Option<&str> {
    let rest = stem.strip_prefix("rollout-")?;
    let tail = rest
        .get(rest.len().checked_sub(36)?..)
        .filter(|id| is_uuid(id))?;
    if let Some(earlier) = rest[..rest.len() - 36]
        .strip_suffix('_')
        .and_then(|s| s.get(s.len().checked_sub(36)?..))
        .filter(|id| is_uuid(id))
    {
        return Some(earlier);
    }
    Some(tail)
}

/// The native ID of the boss chat with this key and its session record, to continue it in a
/// terminal (ADR-0103): from the record its workspace names, else from a sweep of the session
/// folders. Only an ID whose key matches is returned, so a file name with more than one ID cannot
/// pick another chat.
#[cfg(test)]
pub(crate) fn native_session(
    host: &str,
    key: &str,
    file: Option<&Path>,
) -> Option<(String, PathBuf)> {
    native_session_in(&Homes::here(), host, key, file)
}

pub(crate) fn native_session_in(
    homes: &Homes,
    host: &str,
    key: &str,
    file: Option<&Path>,
) -> Option<(String, PathBuf)> {
    if host == "antigravity" {
        if let Some(path) = file {
            if antigravity::is_desktop_record(path) || antigravity::is_acp_record(path) {
                return None;
            }
            if let Some(id) = antigravity::id_from_path(path)
                && boss_key("antigravity", &id) == key
            {
                return Some((id, path.to_owned()));
            }
        }
        return antigravity::find_by_key(&antigravity::roots(homes), key);
    }
    let id_of = |path: &Path| -> Option<(String, PathBuf)> {
        let name = file_name(path);
        let id = match host {
            "claude" => name.strip_suffix(".jsonl").filter(|id| is_uuid(id)),
            "codex" => name
                .strip_suffix(".jsonl.zst")
                .or_else(|| name.strip_suffix(".jsonl"))
                .and_then(codex_rollout_id),
            "grok" if matches!(name, "chat_history.jsonl" | "summary.json") => path
                .parent()
                .and_then(Path::file_name)
                .and_then(|dir| dir.to_str())
                .filter(|id| is_uuid(id)),
            _ => None,
        }?;
        (boss_key(host, id) == key).then(|| (id.to_owned(), path.to_owned()))
    };
    file.and_then(id_of).or_else(|| {
        sweep(homes)
            .transcripts
            .get(key)
            .and_then(|path| id_of(path))
    })
}

fn read_head(path: &Path, limit: u64) -> std::io::Result<Vec<u8>> {
    let file = fs::File::open(path)?;
    let mut chunk = Vec::new();
    let name = file_name(path);
    if name.ends_with(".zst") || name.ends_with(".zstd") {
        let mut decoder =
            ruzstd::decoding::StreamingDecoder::new(file).map_err(std::io::Error::other)?;
        let _ = (&mut decoder).take(limit).read_to_end(&mut chunk);
    } else {
        file.take(limit).read_to_end(&mut chunk)?;
    }
    Ok(chunk)
}

/// The folder a boss chat ran in, from the start of its session record: Claude Code and Codex
/// both write it there, and a CLI finds the chat to continue by it.
pub(crate) fn session_cwd(path: &Path) -> Option<PathBuf> {
    let chunk = read_head(path, WINDOW).ok()?;
    json_string_field(&chunk, b"\"cwd\":").map(PathBuf::from)
}

fn json_string_field(chunk: &[u8], key: &[u8]) -> Option<String> {
    let mut offset = 0;
    while let Some(pos) = chunk[offset..]
        .windows(key.len())
        .position(|window| window == key)
    {
        let mut cursor = offset + pos + key.len();
        while cursor < chunk.len() && chunk[cursor].is_ascii_whitespace() {
            cursor += 1;
        }
        if chunk.get(cursor) == Some(&b'"')
            && let Some(Ok(value)) = serde_json::Deserializer::from_slice(&chunk[cursor..])
                .into_iter::<String>()
                .next()
        {
            return Some(value);
        }
        offset += pos + key.len();
    }
    None
}

/// A boss chat's key: the service's `_boss`, which hashes `json.dumps([host, session])`.
pub(crate) fn boss_key(host: &str, session: &str) -> String {
    let digest = Sha256::digest(format!("[\"{host}\", \"{session}\"]"));
    format!("s-{}", &format!("{digest:x}")[..32])
}

fn claude_app(entrypoint: &str) -> &'static str {
    if matches!(entrypoint, "claude-desktop" | "claude-desktop-3p") {
        CLAUDE_DESKTOP
    } else {
        CLAUDE_CLI
    }
}

/// Any other originator (an editor extension, an SDK) is neither, and stays unnamed.
fn codex_app(originator: &str) -> Option<&'static str> {
    if originator.to_ascii_lowercase().contains("desktop") {
        return Some(CODEX_DESKTOP);
    }
    matches!(
        originator,
        "codex_cli_rs" | "codex-tui" | "codex_exec" | "codex-cli"
    )
    .then_some(CODEX_CLI)
}

fn value_of(chunk: &[u8], key: &[u8], latest: bool) -> Option<String> {
    let mut places = chunk.windows(key.len());
    let at = if latest {
        places.rposition(|w| w == key)
    } else {
        places.position(|w| w == key)
    }? + key.len();
    let end = chunk[at..].iter().position(|&b| b == b'"')? + at;
    String::from_utf8(chunk[at..end].to_vec()).ok()
}

/// The latest `entrypoint` a Claude Code transcript records ("cli", "claude-desktop", ...): a
/// chat resumed in the other app keeps writing the same file. Its last 256 KiB are searched
/// first, then its first; None when it names none there.
fn claude_entrypoint(path: &Path) -> std::io::Result<Option<String>> {
    use std::io::{Seek, SeekFrom};
    const KEY: &[u8] = b"\"entrypoint\":\"";
    let mut file = fs::File::open(path)?;
    let len = file.metadata()?.len();
    let mut chunk = Vec::new();
    file.seek(SeekFrom::Start(len.saturating_sub(WINDOW)))?;
    file.by_ref().take(WINDOW).read_to_end(&mut chunk)?;
    if let Some(found) = value_of(&chunk, KEY, true) {
        return Ok(Some(found));
    }
    if len <= WINDOW {
        return Ok(None);
    }
    chunk.clear();
    file.seek(SeekFrom::Start(0))?;
    file.take(WINDOW).read_to_end(&mut chunk)?;
    Ok(value_of(&chunk, KEY, true))
}

fn claude_entrypoint_since(path: &Path, seen: u64, len: u64) -> std::io::Result<Option<String>> {
    use std::io::{Seek, SeekFrom};
    const KEY: &[u8] = b"\"entrypoint\":\"";
    let start = seen.saturating_sub(64).max(len.saturating_sub(WINDOW));
    let mut file = fs::File::open(path)?;
    file.seek(SeekFrom::Start(start))?;
    let mut chunk = Vec::new();
    file.take(len.saturating_sub(start))
        .read_to_end(&mut chunk)?;
    Ok(value_of(&chunk, KEY, true))
}

/// The `originator` in a Codex rollout's first line; Codex packs archived rollouts with zstd.
fn codex_originator(path: &Path) -> std::io::Result<Option<String>> {
    let chunk = read_head(path, WINDOW)?;
    Ok(value_of(&chunk, b"\"originator\":\"", false))
}

#[cfg(test)]
mod tests;
