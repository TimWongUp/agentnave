pub(crate) mod clean;
pub(crate) mod history;
pub(crate) mod keepygaga;
pub(crate) mod l0;
mod pages;
pub(crate) mod relocate;
mod request;

#[cfg(test)]
mod tests;

pub(crate) use request::request;

use crate::preferences::general::text_for;
use history::{Baseline, FileSig};
use serde_json::{Map, Value, json};
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard};

const DEFAULT_MEMORY_DIR: &str = ".agentnave-memory";
/// The on-demand pages seeded into a memory root that holds no page at all yet (ADR-0152 §2).
fn default_pages(lang: &str) -> [(&'static str, &'static str); 6] {
    [
        (
            "taste.md",
            text_for(
                lang,
                "品味：跨项目成立的个人审美取向与偏爱的具体作品、风格及理由（特定项目部件反馈仅可作简短举例，不把项目具体部件的评审决策当成品味记）；一句话的偏好或红线写 preferences.md，对 Agent 的做事要求不记",
                "Taste: cross-project personal aesthetic preferences, favorite works, styles, and reasons (project-specific feedback may be cited briefly as an example, not stored as taste); put one-line preferences or hard rules in preferences.md and omit instructions for how agents work",
            ),
        ),
        (
            "people.md",
            text_for(
                lang,
                "人物：家人、朋友、同事的称呼、关系、生日和近况；不记用户本人",
                "People: names, relationships, birthdays, and updates for family, friends, and colleagues; omit the user",
            ),
        ),
        (
            "life.md",
            text_for(
                lang,
                "生活：住处、交通、作息、饮食、爱好、财务、物品存放；不记设备和工作",
                "Life: home, commute, routine, food, hobbies, finances, and where things are kept; omit devices and work",
            ),
        ),
        (
            "work.md",
            text_for(
                lang,
                "工作：职业、所在组织、岗位与职责；长期项目写 projects.md",
                "Work: profession, organization, role, and responsibilities; put long-term projects in projects.md",
            ),
        ),
        (
            "projects.md",
            text_for(
                lang,
                "项目：长期项目，每项一行：名称、简介、真源、阶段；不记项目细节、命令和决策，踩坑写进该仓库 docs/lessons.md",
                "Projects: long-term projects, one per line with name, summary, source of truth, and stage; omit project details, commands, and decisions (put lessons in the repo's docs/lessons.md)",
            ),
        ),
        (
            "environment.md",
            text_for(
                lang,
                "环境：在用的设备、操作系统、常用工具和平台；不记密钥、排障经验和 agent 的做事方法",
                "Environment: devices, operating systems, common tools, and platforms in use; omit secrets, troubleshooting notes, and agent workflow rules",
            ),
        ),
    ]
}
static MEMORY_SYNC: Mutex<()> = Mutex::new(());

/// Whether general memory runs (ADR-0181). Off, or not known yet, nothing here starts or writes.
pub(crate) fn enabled(data_root: &Path) -> bool {
    crate::settings::extension_on(data_root, "memory_dream")
}

pub(crate) fn sync_lock() -> MutexGuard<'static, ()> {
    MEMORY_SYNC
        .lock()
        .unwrap_or_else(|poison| poison.into_inner())
}

pub(crate) fn default_root(home: &Path) -> PathBuf {
    home.join(DEFAULT_MEMORY_DIR)
}

pub(crate) fn effective_root(data_root: &Path, home: &Path) -> PathBuf {
    crate::settings::memory_root(data_root).unwrap_or_else(|| default_root(home))
}

pub(crate) fn saved_apps(data_root: &Path) -> Value {
    crate::settings::read(data_root)
        .ok()
        .flatten()
        .and_then(|doc| doc.get("memory").and_then(|m| m.get("apps")).cloned())
        .filter(Value::is_object)
        .unwrap_or_else(|| json!({}))
}

/// Seed the default on-demand pages when `memory_root` holds no `.md` at all (resident pages
/// included): while any page is left, pages the user deleted or turned off do not come back, but
/// a root emptied of every page is seeded again on the next start or root change. Each page is
/// created only where nothing is (never truncated or written through a link). Only the default
/// root is created when missing: a chosen root that is absent (an unmounted volume, say) is left
/// alone. The descriptions are in the rules language of that moment; pages already there are never
/// rewritten when it changes.
pub(crate) fn seed_default_pages(data_root: &Path, memory_root: &Path, home: &Path) {
    seed_pages(rules_language(data_root), memory_root, home, crate::PREVIEW);
}

#[cfg(test)]
pub(crate) fn seed_default_pages_with(memory_root: &Path, home: &Path, preview: bool) {
    seed_pages(
        crate::preferences::general::current_language(),
        memory_root,
        home,
        preview,
    );
}

fn rules_language(data_root: &Path) -> &'static str {
    crate::rules::language::resolve(data_root).unwrap_or("zh")
}

pub(crate) fn seed_pages(lang: &str, memory_root: &Path, home: &Path, preview: bool) {
    if preview {
        return;
    }
    if memory_root == default_root(home)
        && let Err(error) = crate::data_files::create_private_dir(memory_root)
    {
        eprintln!(
            "Failed to create memory root {}: {error}",
            memory_root.display()
        );
        return;
    }
    if !crate::bots::store::plain_dir(memory_root) || has_markdown(memory_root) {
        return;
    }
    for (name, description) in default_pages(lang)
        .into_iter()
        .chain(l0::FIXED_FILES.map(|name| (name, "")))
    {
        let path = memory_root.join(name);
        let content = if description.is_empty() {
            String::new()
        } else {
            format!("---\ndescription: \"{description}\"\n---\n")
        };
        match pages::write_new_page(&path, &content) {
            Err(error) if error.kind() != std::io::ErrorKind::AlreadyExists => {
                eprintln!(
                    "Failed to create default memory page {}: {error}",
                    path.display()
                );
            }
            _ => {}
        }
    }
}

/// Only lowercase .md is a page. Also avoid colliding with resident aliases or cloud placeholders.
fn has_markdown(root: &Path) -> bool {
    has_markdown_in(fs::read_dir(root))
}

fn has_markdown_in(
    items: std::io::Result<impl Iterator<Item = std::io::Result<fs::DirEntry>>>,
) -> bool {
    let Ok(items) = items else {
        return true;
    };
    for item in items {
        let Ok(item) = item else {
            return true;
        };
        let name = item.file_name();
        let name = name.to_string_lossy();
        if name.ends_with(".md")
            || l0::is_fixed_name(&name)
            || name.to_ascii_lowercase().ends_with(".icloud")
        {
            return true;
        }
    }
    false
}

/// The L0 block for the current memory root, computed afresh (ADR-0152 §2).
pub(crate) fn current_l0(data_root: &Path, home: &Path, lang: &str) -> Option<String> {
    let root = effective_root(data_root, home);
    l0::try_generate_in(lang, &root)
}

/// First-time memory initialization: when `settings.memory` is absent from `settings.json` on
/// disk, inspect Keepygaga's config read-only to prefill `memory.root` (else `null` for
/// `~/.agentnave-memory`). Never runs the `keepygaga` CLI.
pub(crate) fn ensure_initialized(data_root: &Path, home: &Path) {
    ensure_initialized_with(data_root, home, || keepygaga::detect_memory_root(home));
}

pub(crate) fn ensure_initialized_with<F>(data_root: &Path, home: &Path, detect_keepygaga: F)
where
    F: FnOnce() -> Option<PathBuf>,
{
    if crate::PREVIEW {
        return;
    }
    // A root change: the Bot store lock first (see `bots::store::writing`).
    let _roots = crate::bots::store::writing();
    let _guard = sync_lock();
    match crate::settings::has_raw_memory_section(data_root) {
        Ok(true) | Err(_) => return,
        Ok(false) => {}
    }
    let prefill = detect_keepygaga().map(|path| path.display().to_string());
    let doc = json!({
        "version": 1,
        "memory": {
            "root": prefill,
            "apps": {},
        }
    });
    if let Err(error) = crate::settings::save_with_home(data_root, &doc, Some(home)) {
        eprintln!("Failed to initialize memory settings: {error}");
    }
}

/// Compute `memory_switches()` for the currently connected hosts, merge with saved host choices
/// for currently disconnected rows, and persist `settings.memory.apps` when changed.
pub(crate) fn sync_apps_settings(data_root: &Path, hosts: &crate::hosts::Hosts) -> Value {
    let saved = saved_apps(data_root);
    let connected = hosts.connected_rule_apps();
    let computed = crate::rules::memory_switches(&connected, &hosts.context.home, &saved);
    let mut merged = saved.as_object().cloned().unwrap_or_default();
    if let Some(computed_obj) = computed.as_object() {
        for (key, value) in computed_obj {
            merged.insert(key.clone(), value.clone());
        }
    }
    let next_apps = Value::Object(merged);
    // The switches' defaults, once saved, would read as earlier use of the extension.
    if crate::PREVIEW || hosts.is_uninstalling() || !enabled(data_root) {
        return next_apps;
    }
    let state = crate::settings::state(data_root);
    if !state["error"].is_null() || !state["memory_error"].is_null() {
        return next_apps;
    }
    if next_apps != saved {
        let configured_root = state["settings"]["memory"]["root"].clone();
        let doc = json!({
            "version": 1,
            "memory": {
                "root": configured_root,
                "apps": next_apps,
            }
        });
        if let Err(error) =
            crate::settings::save_with_home(data_root, &doc, Some(&hosts.context.home))
        {
            eprintln!("Failed to update memory.apps: {error}");
        }
    }
    next_apps
}

/// Reconcile the baseline, `settings.memory.apps`, host and clean-account rules, and their write
/// permissions after `POST /app/settings` updates `settings.json`. Turning the extension on (off
/// before, by `was_enabled`) does what a start with it on does.
pub(crate) fn sync_after_settings_save(
    data_root: &Path,
    home: &Path,
    old_root: &Path,
    was_enabled: bool,
    host_state: &Mutex<Option<crate::hosts::Hosts>>,
) -> Vec<Value> {
    if crate::PREVIEW {
        return Vec::new();
    }
    let on = enabled(data_root);
    let started = on && !was_enabled;
    if started {
        ensure_initialized(data_root, home);
    }
    let new_root = {
        let _guard = sync_lock();
        let new_root = effective_root(data_root, home);
        if on && (started || new_root != old_root) {
            seed_default_pages(data_root, &new_root, home);
            // A baseline of this root from before the extension was off still records what changed.
            let known = history::load_baseline(data_root)
                .is_some_and(|base| base.root == new_root.display().to_string());
            if !(started && known)
                && let Some(contents) = initial_contents(&new_root)
            {
                let _ = history::save_baseline(
                    data_root,
                    &Baseline {
                        root: new_root.display().to_string(),
                        files: contents,
                        claimed_manifests: BTreeMap::new(),
                    },
                );
            }
        }
        new_root
    };
    let remove_roots: Vec<PathBuf> = if new_root != old_root {
        vec![old_root.to_path_buf()]
    } else {
        Vec::new()
    };
    let mut failures = clean::sync(data_root, home, &remove_roots);
    let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    let Some(hosts) = guard.as_ref() else {
        return failures;
    };
    let saved_apps = sync_apps_settings(data_root, hosts);
    failures.extend(hosts.sync_memory_rules_with(&saved_apps));
    failures.extend(hosts.sync_memory_permissions(&[], &remove_roots, &saved_apps));
    failures
}

/// Normalize a `settings.memory` map for `save_apps` when `hosts` is available: ensure shared
/// rule-file groups share one boolean before writing.
pub(crate) fn normalize_incoming_settings_payload(
    payload: &mut Value,
    host_state: &Mutex<Option<crate::hosts::Hosts>>,
) {
    let Some(memory) = payload.get_mut("memory").and_then(Value::as_object_mut) else {
        return;
    };
    let guard = host_state.lock().unwrap_or_else(|p| p.into_inner());
    let Some(hosts) = guard.as_ref() else {
        return;
    };
    let incoming_apps = memory
        .get("apps")
        .filter(|v| v.is_object())
        .cloned()
        .unwrap_or_else(|| Value::Object(Map::new()));
    let connected = hosts.connected_rule_apps();
    let switches = crate::rules::memory_switches(&connected, &hosts.context.home, &incoming_apps);
    let mut merged = incoming_apps.as_object().cloned().unwrap_or_default();
    if let Some(obj) = switches.as_object() {
        for (k, v) in obj {
            merged.insert(k.clone(), v.clone());
        }
    }
    memory.insert("apps".into(), Value::Object(merged));
}

pub(crate) struct Watcher {
    data_root: PathBuf,
    home: PathBuf,
    last_root: Option<PathBuf>,
    last_sigs: BTreeMap<String, FileSig>,
    /// A history append failed; the baseline was kept so the next poll records the diff again.
    history_pending: bool,
    /// Any file or directory failed to read on the last scan; retry even if mtimes stay unchanged.
    unreadable_pending: bool,
    /// A top-level L0-relevant page was unreadable on the last scan, so L0 refresh was deferred.
    l0_blocked: bool,
}

impl Watcher {
    pub(crate) fn new(data_root: &Path, home: &Path) -> Self {
        Self {
            data_root: data_root.to_path_buf(),
            home: home.to_path_buf(),
            last_root: None,
            last_sigs: BTreeMap::new(),
            history_pending: false,
            unreadable_pending: false,
            l0_blocked: false,
        }
    }

    /// Startup pass: delete the L0 file earlier versions kept, diff against a persisted baseline
    /// if it matches the current memory root (recording offline edits to `general.jsonl`), else
    /// seed the baseline cleanly without spurious diffs.
    pub(crate) fn startup_sync(&mut self) {
        if crate::PREVIEW || !enabled(&self.data_root) {
            return;
        }
        let _guard = sync_lock();
        let legacy = self.data_root.join(l0::LEGACY_L0_FILE);
        if fs::symlink_metadata(&legacy).is_ok_and(|meta| meta.is_file())
            && let Err(error) = fs::remove_file(&legacy)
        {
            eprintln!("Failed to remove legacy {}: {error}", legacy.display());
        }
        let root = effective_root(&self.data_root, &self.home);
        // Missing on first run and missing after a successful scan are different states.
        if crate::bots::store::plain_dir(&root)
            || !history::load_baseline(&self.data_root)
                .is_some_and(|b| b.root == root.display().to_string())
        {
            seed_default_pages(&self.data_root, &root, &self.home);
        }
        if let Some(scan) = history::scan_signatures(&root) {
            self.record_history(root, scan);
        }
    }

    /// Poll memory root `.md` mtime & size. Returns `true` when the memory blocks in host and
    /// clean-account rules should be refreshed.
    pub(crate) fn poll_if_changed(&mut self) -> bool {
        if crate::PREVIEW || !enabled(&self.data_root) {
            return false;
        }
        let _guard = sync_lock();
        let root = effective_root(&self.data_root, &self.home);
        let Some(scan) = history::scan_signatures(&root) else {
            self.last_root = None;
            self.unreadable_pending = false;
            self.l0_blocked = false;
            return false;
        };
        let sigs_changed = self.last_root.as_ref() != Some(&root) || self.last_sigs != scan.sigs;
        if !sigs_changed && !self.history_pending && !self.unreadable_pending && !self.l0_blocked {
            return false;
        }
        let had_l0_blocked = self.l0_blocked;
        if !self.record_history(root, scan) {
            return false;
        }
        !self.l0_blocked && (sigs_changed || had_l0_blocked)
    }

    fn record_history(&mut self, root: PathBuf, mut scan: history::Scan) -> bool {
        let Some(saved) = record_history_locked(&self.data_root, &root, &mut scan) else {
            self.last_root = None;
            self.unreadable_pending = false;
            self.l0_blocked = false;
            return false;
        };
        self.history_pending = !saved;
        self.unreadable_pending = !scan.unreadable.is_empty();
        self.l0_blocked = scan
            .unreadable
            .iter()
            .any(|rel| !rel.contains('/') && (l0::is_fixed_name(rel) || rel.ends_with(".md")))
            || !l0::readable(&root);
        self.last_root = Some(root);
        self.last_sigs = scan.sigs;
        true
    }
}

/// Immediately diff the active memory root against the baseline under `sync_lock()`, attributing
/// landed manifests (`dream:`, `dream-adopt:`, `dream-undo:`) into `general.jsonl`.
pub(crate) fn sync_history_now(data_root: &Path, home: &Path) {
    if crate::PREVIEW || !enabled(data_root) {
        return;
    }
    let _guard = sync_lock();
    let root = effective_root(data_root, home);
    if let Some(mut scan) = history::scan_signatures(&root) {
        let _ = record_history_locked(data_root, &root, &mut scan);
    }
}

fn initial_contents(root: &Path) -> Option<BTreeMap<String, String>> {
    history::read_contents(root, &mut history::scan_signatures(root)?)
        .map(|contents| contents.files)
}

fn record_history_locked(data_root: &Path, root: &Path, scan: &mut history::Scan) -> Option<bool> {
    let history::Contents {
        files: mut contents,
        oversized,
    } = history::read_contents(root, scan)?;
    let root_str = root.display().to_string();
    let now = history::now_us();
    let mut claimed = BTreeMap::new();
    if let Some(mut base) = history::load_baseline(data_root)
        && base.root == root_str
    {
        // A page that grew past the size cap is not reported as removed. Legacy baselines from
        // older versions could also hold uppercase `.MD` keys; drop them silently rather than
        // logging a bogus deletion when tracking is unified to lowercase `.md`.
        let old_count = base.files.len();
        base.files
            .retain(|rel, _| rel.ends_with(".md") && !oversized.contains(rel));
        for (rel, text) in &base.files {
            if Path::new(rel)
                .ancestors()
                .any(|p| scan.unreadable.contains(p.to_string_lossy().as_ref()))
            {
                contents.insert(rel.clone(), text.clone());
            }
        }
        if old_count == base.files.len() && base.files == contents {
            return Some(true);
        }
        let diffs = history::diff_file_maps(&base.files, &contents);
        let manifests = history::load_unclaimed_manifests(data_root, &base.claimed_manifests);
        let now_iso = crate::time_format::iso(now);
        let (entries, newly_claimed) = history::attribute_diffs(&diffs, &manifests, &now_iso);
        if let Err(error) = history::append_entries_and_prune(data_root, &entries, now) {
            eprintln!("Failed to record memory change history: {error}");
            return Some(false);
        }
        claimed = base.claimed_manifests;
        claimed.extend(newly_claimed);
        history::prune_claimed_manifests(&mut claimed, now);
    }
    if let Err(error) = history::save_baseline(
        data_root,
        &Baseline {
            root: root_str,
            files: contents,
            claimed_manifests: claimed,
        },
    ) {
        eprintln!("Failed to update memory baseline: {error}");
        return Some(false);
    }
    Some(true)
}
