//! Where the boss apps keep their global rules. The App lists and opens them, and keeps its
//! orchestration preset in one marked block of them; everything outside the block stays the user's.
//! One file often serves several apps (Grok also reads Claude's, dsh the shared `~/.agents`), so
//! the list is by file, each naming every app that reads it.
mod catalog;
mod request;
mod roles;
pub(crate) use request::request;

use serde_json::{Value, json};
use std::io::Write;
use std::path::{Path, PathBuf};

pub const PRESETS: [&str; 5] = ["off", "meetings", "split", "decision", "custom"];
const START: &str = "<!-- AGENTNAVE:START -->";
const END: &str = "<!-- AGENTNAVE:END -->";
const CUSTOM_LIMIT: usize = 8000;

/// The CLIs T3 orchestration can be switched on for (ADR-0121): the ones both T3 Code and
/// AgentNave support that AgentNave recognises inside T3 (`detect_t3_mode`) — claudeAgent, codex,
/// antigravity and acpRegistry's CodeBuddy. Mirrored by `T3_BOSS_IDS` in
/// `src/agentnave/t3_seats.py`.
pub const T3_BOSSES: [&str; 4] = ["claude", "codex", "antigravity", "codebuddy"];
/// Once listed, now only meeting seats and T3 child agents inside T3: still accepted in a saved
/// choice, and ignored.
pub const LEGACY_T3_BOSSES: [&str; 2] = ["grok", "pi"];

/// Each preset's rules text, for the settings page and the custom editor's starting text.
pub fn presets(document: &Value) -> Value {
    catalog::presets_payload(document)
}

/// The mode of apps sharing a file: the first set among them, or the default that rows without
/// one follow.
fn mode_of<'a>(document: &'a Value, group: &[&App]) -> &'a str {
    group
        .iter()
        .find_map(|app| document["apps"][app.key].as_str())
        .or(document["preset"].as_str())
        .unwrap_or("off")
}

/// The saved Custom text with our retired generated sentences in their current wording, as the
/// settings page shows and edits it, so what it shows is what the rules files get.
pub fn migrate_custom(document: &mut Value) {
    let migrated = document["custom"].as_str().map(roles::migrate_legacy);
    if let Some(text) = migrated {
        document["custom"] = text.into();
    }
}

/// The text a mode puts in the rules files, if any.
fn text_of(document: &Value, mode: &str) -> Option<String> {
    if let Some(text) = catalog::preset_text(document, mode) {
        return (!text.is_empty()).then_some(text);
    }
    if mode != "custom" {
        return None;
    }
    let text = document["custom"].as_str()?.trim().to_owned();
    if text.is_empty() {
        return None;
    }
    let image = catalog::section("image_generation");
    let image_line = image.trim_start_matches('\n');
    // Strip our generated line (including migrated legacy wording) if copied into custom before clearing.
    let without_image: String = roles::migrate_legacy(&text)
        .split_inclusive('\n')
        .filter(|line| line.trim_end_matches(['\r', '\n']) != image_line)
        .collect();
    let mut text = roles::apply(document, without_image);
    if document["image_generation"].is_object() {
        if text.is_empty() {
            text.push_str(image_line);
        } else {
            text.push_str(image);
        }
    }
    (!text.is_empty()).then_some(text)
}

/// Custom text goes into every boss app's rules each turn, so it stays short and cannot end the
/// block early.
pub fn check_custom(text: &str) -> Result<(), String> {
    if text.chars().count() > CUSTOM_LIMIT {
        return Err(format!("自定义编排最多 {CUSTOM_LIMIT} 字"));
    }
    if text.contains("<!-- AGENTNAVE:") {
        return Err("自定义编排不能包含 AgentNave 的标记".into());
    }
    Ok(())
}

/// One installed boss app: its id, its name and its own root folder (as the host page resolves it).
pub struct App {
    /// The boss row, which has its own mode; rows of one app share `id`.
    pub key: &'static str,
    pub id: &'static str,
    pub label: &'static str,
    pub root: PathBuf,
}

/// The global rule files an app reads, from its own documentation and code: `first` when it reads
/// only the first that exists, otherwise every one that exists.
fn candidates(app: &App, home: &Path) -> (bool, Vec<PathBuf>) {
    let root = &app.root;
    let at = |names: &[&str]| names.iter().map(|name| root.join(name)).collect::<Vec<_>>();
    match app.id {
        "claude" => (false, at(&["CLAUDE.md"])),
        "codex" => (true, at(&["AGENTS.override.md", "AGENTS.md"])),
        "codebuddy" | "workbuddy" => (false, at(&["CODEBUDDY.md"])),
        // Every one of these names counts; `~/.claude` too unless `[compat.claude] agents = false`.
        "grok" => {
            let names = [
                "Agents.md",
                "Claude.md",
                "CLAUDE.md",
                "CLAUDE.local.md",
                "AGENT.md",
                "AGENTS.md",
            ];
            let mut files = at(&names);
            let config = std::fs::read_to_string(root.join("config.toml")).unwrap_or_default();
            let config: toml::Table = config.parse().unwrap_or_default();
            let claude = config.get("compat").and_then(|compat| compat.get("claude"));
            let agents = claude.and_then(|claude| claude.get("agents"));
            if agents.and_then(toml::Value::as_bool) != Some(false) {
                files.extend(names.iter().map(|name| home.join(".claude").join(name)));
            }
            (false, files)
        }
        // agy's root is `~/.gemini/config`; the folder above it counts too.
        "antigravity" => {
            let gemini = root.parent().unwrap_or(root);
            let names = ["GEMINI.md", "AGENTS.md"];
            let mut files: Vec<PathBuf> = names.iter().map(|name| gemini.join(name)).collect();
            files.extend(at(&names));
            (false, files)
        }
        "pi" => (
            true,
            at(&[
                "AGENTS.override.md",
                "AGENTS.md",
                "AGENTS.MD",
                "CLAUDE.md",
                "CLAUDE.MD",
            ]),
        ),
        "deepseek" => {
            let shared = std::env::var_os("DSH_AGENTS_HOME")
                .filter(|dir| !dir.is_empty())
                .map_or_else(|| home.join(".agents"), PathBuf::from);
            (
                false,
                vec![root.join("AGENTS.md"), shared.join("AGENTS.md")],
            )
        }
        "zcode" => (false, at(&["AGENTS.md"])),
        "hermes" => (false, at(&["SOUL.md"])),
        _ => (false, Vec::new()),
    }
}

/// The file a name opens, under the name it has on disk: on a case-insensitive disk `Agents.md`
/// and `AGENTS.md` are one file, shown once as it is spelled.
fn on_disk(path: &Path) -> Option<PathBuf> {
    if !path.is_file() {
        return None;
    }
    let (dir, name) = (path.parent()?, path.file_name()?.to_string_lossy());
    let entries = std::fs::read_dir(dir).into_iter().flatten().flatten();
    let mut names: Vec<_> = entries.map(|entry| entry.file_name()).collect();
    names.sort_by_key(|own| own.to_string_lossy() != name);
    let own = names
        .into_iter()
        .find(|own| own.to_string_lossy().eq_ignore_ascii_case(&name));
    Some(own.map_or_else(|| path.to_owned(), |own| dir.join(own)))
}

/// The files an app actually reads, or its usual file when it has none yet.
fn reads(app: &App, home: &Path) -> Vec<PathBuf> {
    let (first, candidates) = candidates(app, home);
    let mut existing: Vec<PathBuf> = Vec::new();
    for path in candidates.iter().filter_map(|path| on_disk(path)) {
        if !existing.contains(&path) {
            existing.push(path);
        }
    }
    match (first, existing.is_empty()) {
        (_, true) => candidates
            .iter()
            .find(|p| p.ends_with("AGENTS.md"))
            .or(candidates.first())
            .into_iter()
            .cloned()
            .collect(),
        (true, false) => existing.into_iter().take(1).collect(),
        (false, false) => existing,
    }
}

/// An app whose rules are links to those of another row of the same app (a Claude account folder
/// linked to `~/.claude`) reads that row's files, so they are written and listed once.
pub fn share_linked(apps: &mut [App], home: &Path) {
    let real = |paths: &[PathBuf]| -> Vec<PathBuf> {
        let real = paths.iter().filter_map(|path| path.canonicalize().ok());
        real.collect()
    };
    for index in 0..apps.len() {
        let own = reads(&apps[index], home);
        let target = real(&own);
        if target.is_empty() || !own.iter().any(|path| path.is_symlink()) {
            continue;
        }
        let source = apps.iter().find(|app| {
            let read = reads(app, home);
            app.id == apps[index].id
                && !read.iter().any(|path| path.is_symlink())
                && real(&read) == target
        });
        if let Some(root) = source.map(|app| app.root.clone()) {
            apps[index].root = root;
        }
    }
}

/// Each file an app actually reads, or its usual file when it has none yet.
fn files(apps: &[App], home: &Path) -> Vec<(PathBuf, Vec<&'static str>)> {
    let mut out: Vec<(PathBuf, Vec<&'static str>)> = Vec::new();
    for app in apps {
        for path in reads(app, home) {
            match out.iter_mut().find(|(known, _)| *known == path) {
                Some((_, readers)) => readers.push(app.label),
                None => out.push((path, vec![app.label])),
            }
        }
    }
    // Files that exist first, then the ones not created yet.
    out.sort_by_key(|(path, _)| !path.is_file());
    out
}

/// Every file an app would read once it exists: an app that reads all it finds also reads a file
/// written for another app.
fn would_read(app: &App, home: &Path) -> Vec<PathBuf> {
    let (first, candidates) = candidates(app, home);
    if first {
        return reads(app, home);
    }
    let candidates = candidates.iter();
    candidates
        .map(|path| on_disk(path).unwrap_or_else(|| path.clone()))
        .collect()
}

/// The files that carry the block: one per connected app, so each reads it once. Apps that can
/// read fewer files choose first, and a chosen file covers every app that would read it.
fn targets(connected: &[&App], home: &Path) -> Vec<PathBuf> {
    let mut apps: Vec<_> = connected
        .iter()
        .map(|app| (reads(app, home), would_read(app, home)))
        .collect();
    apps.sort_by_key(|(_, covered)| covered.len());
    let mut chosen: Vec<PathBuf> = Vec::new();
    for (read, covered) in apps {
        if !covered.iter().any(|path| chosen.contains(path))
            && let Some(path) = read.into_iter().next()
        {
            chosen.push(path);
        }
    }
    chosen
}

/// Connected apps that read one another's files, in `connected` order. One block reaches them all,
/// so each group has one mode.
fn groups<'a>(connected: &'a [App], home: &Path) -> Vec<Vec<&'a App>> {
    let mut groups: Vec<(Vec<usize>, Vec<PathBuf>)> = Vec::new();
    for (index, app) in connected.iter().enumerate() {
        let mut merged = (vec![index], would_read(app, home));
        merged.1.extend(reads(app, home));
        groups.retain(|(members, paths)| {
            let apart = !paths.iter().any(|path| merged.1.contains(path));
            if !apart {
                merged.0.extend(members);
                merged.1.extend(paths.iter().cloned());
            }
            apart
        });
        groups.push(merged);
    }
    groups.sort_by_key(|(members, _)| members.iter().min().copied());
    groups
        .into_iter()
        .map(|(mut members, _)| {
            members.sort_unstable();
            members.into_iter().map(|index| &connected[index]).collect()
        })
        .collect()
}

/// The mode each connected row runs on once its group shares one, `off` included, for the server
/// to read by row.
pub fn effective(connected: &[App], home: &Path, document: &Value) -> Value {
    let mut modes = serde_json::Map::new();
    for group in groups(connected, home) {
        let mode = mode_of(document, &group);
        modes.extend(group.iter().map(|app| (app.key.to_owned(), json!(mode))));
    }
    Value::Object(modes)
}

/// The boss rows whose global rules carried Keepygaga's memory block (`~/.claude/CLAUDE.md`,
/// `~/.codex/AGENTS.md`, `~/.gemini/AGENTS.md`, `~/.grok/AGENTS.md`, `~/.hermes/SOUL.md`), so the
/// memory block starts on for them and off for the rest (ADR-0151). The only copy of this default:
/// the service treats a row missing from `settings.memory.apps` as off.
const MEMORY_ON_BY_DEFAULT: [&str; 5] = ["claude", "codex", "antigravity", "grok", "hermes"];

/// Each row's effective memory switch for `settings.memory.apps`. Rows that read one another's
/// rules files share one switch: the first saved among them, else on when any of them is on by
/// default.
// D3 writes these into settings.json; until then only the tests call it.
#[cfg_attr(not(test), allow(dead_code))]
pub fn memory_switches(apps: &[App], home: &Path, saved: &Value) -> Value {
    let mut switches = serde_json::Map::new();
    for group in groups(apps, home) {
        let on = group
            .iter()
            .find_map(|app| saved[app.key].as_bool())
            .unwrap_or_else(|| {
                group
                    .iter()
                    .any(|app| MEMORY_ON_BY_DEFAULT.contains(&app.key))
            });
        switches.extend(group.iter().map(|app| (app.key.to_owned(), json!(on))));
    }
    Value::Object(switches)
}

/// The CLIs T3 orchestration is on for: the choice saved in `t3-seats.json`, else every supported
/// CLI with a connected row that is not off.
pub(super) fn selects_t3(boss: &str, document: &Value, t3: &Value) -> bool {
    if !T3_BOSSES.contains(&boss) {
        return false;
    }
    if let Some(bosses) = t3["bosses"].as_array() {
        return bosses.iter().any(|id| id == boss);
    }

    // Same row-to-CLI projection as t3_seats._followed_clis.
    let follows = |rows: &serde_json::Map<String, Value>| {
        rows.iter()
            .any(|(row, mode)| crate::providers::boss_of(row) == boss && mode != "off")
    };
    if let Some(effective) = document["effective_apps"].as_object() {
        follows(effective)
    } else {
        document["apps"].get(boss).unwrap_or(&document["preset"]) != "off"
            || document["apps"].as_object().is_some_and(follows)
    }
}

/// The orchestration settings as the rules state them: any meeting choice whose account is no
/// longer registered is skipped; remaining fallbacks promote into primary, or the seat is left to boss.
pub(crate) fn with_registered_meeting_accounts(document: &Value, data: &Path) -> Value {
    let known: Vec<String> = crate::accounts::read(data)
        .unwrap_or_default()
        .into_iter()
        .map(|account| account.id)
        .collect();
    let is_registered = |choice: &Value| {
        !choice
            .get("account")
            .and_then(Value::as_str)
            .is_some_and(|account| !account.is_empty() && !known.iter().any(|id| id == account))
    };
    let mut document = document.clone();
    if let Some(seats) = document
        .pointer_mut("/meeting/seats")
        .and_then(Value::as_array_mut)
    {
        for seat in seats {
            if !crate::retired_providers::promote_seat(
                seat,
                &["provider", "account"],
                true,
                is_registered,
            ) {
                *seat = Value::Null;
            }
        }
    }
    document
}

fn app_account(app: &App) -> Option<&str> {
    (app.id == crate::accounts::PROVIDER)
        .then(|| {
            app.key
                .strip_prefix(crate::accounts::PROVIDER)
                .and_then(|rest| rest.strip_prefix('@'))
        })
        .flatten()
        .filter(|account| !account.is_empty())
}

fn is_own_image_choice(app: &App, choice: &Value) -> bool {
    let cli = if app.id == "workbuddy" {
        "codebuddy"
    } else {
        app.id
    };
    if choice.get("provider").and_then(Value::as_str) != Some(cli) {
        return false;
    }
    let choice_account = choice
        .get("account")
        .and_then(Value::as_str)
        .filter(|account| !account.is_empty());
    match choice_account {
        None => true,
        Some(account) => app_account(app) == Some(account),
    }
}

fn image_seat_is_own_for(app: &App, seat: &Value) -> bool {
    if !seat.is_object() {
        return false;
    }
    let fallbacks = seat
        .get("fallbacks")
        .and_then(Value::as_array)
        .map(Vec::as_slice)
        .unwrap_or(&[]);
    std::iter::once(seat)
        .chain(fallbacks.iter())
        .all(|choice| is_own_image_choice(app, choice))
}

/// The text each file that carries the block should hold. `t3` is the T3 Code settings while T3
/// orchestration is on: a file read by a selected CLI also carries the T3 sections.
fn wanted(
    connected: &[App],
    home: &Path,
    document: &Value,
    t3: Option<&Value>,
) -> Vec<(PathBuf, String)> {
    let mut modes = json!({});
    if t3.is_some() {
        modes["effective_apps"] = effective(connected, home, document);
    }
    let mut wanted = Vec::new();
    for group in groups(connected, home) {
        let mode = mode_of(document, &group);
        for path in targets(&group, home) {
            let mut scoped = document.clone();
            // A shared rules file cannot give one of its readers a rule it must not see.
            let own_reader = group.iter().any(|app| {
                image_seat_is_own_for(app, &document["image_generation"])
                    && would_read(app, home).contains(&path)
            });
            if own_reader {
                scoped["image_generation"] = Value::Null;
            }
            // The selected CLIs reading this file.
            let mut readers: Vec<&str> = Vec::new();
            for app in &group {
                let on = t3.is_some_and(|t3| selects_t3(app.id, &modes, t3));
                if on && would_read(app, home).contains(&path) && !readers.contains(&app.id) {
                    readers.push(app.id);
                }
            }
            let text = match catalog::t3_additions(mode, !readers.is_empty()) {
                Some(suffix) => match catalog::preset_text_for_t3(&scoped, mode, &suffix) {
                    Some(text) => (!text.is_empty()).then_some(text),
                    None => text_of(&scoped, mode).map(|text| append_custom_t3(text, &suffix)),
                },
                // On in T3 Code but off outside it: only the T3 rules.
                None if mode == "off" && !readers.is_empty() => {
                    Some(catalog::t3_only_text(&scoped, &readers))
                }
                None => text_of(&scoped, mode),
            };
            if let Some(text) = text {
                wanted.push((path, text));
            }
        }
    }
    wanted
}

fn append_custom_t3(mut text: String, suffix: &str) -> String {
    // A complete copied preset already has a T3 section after migration.
    if ["split", "decision"]
        .iter()
        .any(|mode| catalog::t3_suffix(mode).is_some_and(|known| text.contains(known.trim())))
    {
        return text;
    }
    let entry = catalog::section("t3_entry");
    if text.lines().any(|line| line == entry.trim_start()) {
        text.push_str(&suffix.replacen(entry, "", 1));
    } else {
        text.push_str(suffix);
    }
    text
}

fn block(text: &str) -> String {
    format!("{START}\n{text}\n{END}")
}

/// Whether a rules file already holds exactly this block.
fn carries(content: &str, text: &str) -> bool {
    matches!(find(content), Ok(Some((start, end))) if content[start..end] == block(text))
}

/// Where the block sits: from its start marker to the end of its end marker. A lone or repeated
/// marker is refused: taking whatever lies between them could swallow the user's own rules.
fn find(content: &str) -> Result<Option<(usize, usize)>, String> {
    let broken = || "AgentNave 标记不完整或重复，请打开文件手动修复".to_owned();
    match (content.matches(START).count(), content.matches(END).count()) {
        (0, 0) => Ok(None),
        (1, 1) => {
            let (start, end) = (content.find(START).unwrap(), content.find(END).unwrap());
            (start < end)
                .then_some(Some((start, end + END.len())))
                .ok_or_else(broken)
        }
        _ => Err(broken()),
    }
}

/// The content with the block replaced in place, added at the end, or removed with the blank
/// lines around it.
fn splice(content: &str, text: Option<&str>) -> Result<String, String> {
    Ok(match (find(content)?, text) {
        (Some((start, end)), Some(text)) => {
            format!("{}{}{}", &content[..start], block(text), &content[end..])
        }
        // Undo what adding it put around it: the newline after it and, at the end of the file, the
        // blank line before it. The user's own spacing stays.
        (Some((start, end)), None) => {
            // An editor may have saved the file with CRLF since.
            let newline = |s: &str| ["\r\n", "\n"].into_iter().find(|n| s.ends_with(n));
            let rest = &content[end..];
            let after = ["\r\n", "\n"]
                .into_iter()
                .find_map(|n| rest.strip_prefix(n))
                .unwrap_or(rest);
            let before = &content[..start];
            let before = match newline(before).map(|n| &before[..before.len() - n.len()]) {
                Some(trimmed) if after.is_empty() && newline(trimmed).is_some() => trimmed,
                _ => before,
            };
            format!("{before}{after}")
        }
        (None, Some(text)) => {
            // One blank line before it, which removing it takes away again.
            let gap = match content {
                "" => "",
                _ if content.ends_with('\n') => "\n",
                _ => "\n\n",
            };
            format!("{content}{gap}{}\n", block(text))
        }
        (None, None) => content.into(),
    })
}

/// Saves a copy of a rules file's bytes before it is rewritten.
pub type Backup<'a> = dyn Fn(&Path, &[u8]) -> Result<(), String> + 'a;

/// Write one rules file, backing up what it held. Like the host config writes this is optimistic:
/// a change by another app since reading makes it give up rather than overwrite.
fn write(path: &Path, home: &Path, text: Option<&str>, backup: &Backup) -> Result<bool, String> {
    crate::config_paths::safe_path(path, home)
        .map_err(|error| crate::config_paths::message(&error).to_owned())?;
    let original = match std::fs::read(path) {
        Ok(bytes) => Some(bytes),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => None,
        Err(_) => return Err("无法读取".into()),
    };
    let content = match &original {
        Some(bytes) => std::str::from_utf8(bytes).map_err(|_| "不是 UTF-8 文本")?,
        None if text.is_none() => return Ok(false),
        None => "",
    };
    let next = splice(content, text)?;
    if next == content && original.is_some() {
        return Ok(false);
    }
    if let Some(bytes) = &original {
        backup(path, bytes)?;
    }
    let reread = |expected: &Option<Vec<u8>>| match std::fs::read(path) {
        Ok(bytes) => Some(bytes) == *expected,
        Err(error) => error.kind() == std::io::ErrorKind::NotFound && expected.is_none(),
    };
    // Only the block was ours: a file left empty without it goes away.
    if next.is_empty() {
        if !reread(&original) {
            return Err("文件刚被其他程序改动，未写入".into());
        }
        std::fs::remove_file(path).map_err(|_| "无法删除")?;
        return Ok(true);
    }
    let parent = path.parent().ok_or("路径无父目录")?;
    std::fs::create_dir_all(parent).map_err(|_| "无法创建目录")?;
    let mut tmp = tempfile::NamedTempFile::new_in(parent).map_err(|_| "无法暂存")?;
    if let Ok(meta) = std::fs::metadata(path) {
        tmp.as_file()
            .set_permissions(meta.permissions())
            .map_err(|_| "无法保留文件权限")?;
    }
    tmp.write_all(next.as_bytes())
        .and_then(|_| tmp.as_file().sync_all())
        .map_err(|_| "无法暂存")?;
    if !reread(&original) {
        return Err("文件刚被其他程序改动，未写入".into());
    }
    // A folder swapped for a link since the first check would send the rename elsewhere.
    crate::config_paths::safe_path(path, home)
        .map_err(|error| crate::config_paths::message(&error).to_owned())?;
    tmp.persist(path).map_err(|_| "无法替换文件")?;
    Ok(true)
}

/// Every existing rules file an installed app could read, including one it stopped reading.
pub fn existing(installed: &[App], home: &Path) -> Vec<PathBuf> {
    let mut paths: Vec<PathBuf> = Vec::new();
    for app in installed {
        for path in candidates(app, home)
            .1
            .iter()
            .filter_map(|path| on_disk(path))
        {
            if !paths.contains(&path) {
                paths.push(path);
            }
        }
    }
    paths
}

/// Put each boss's mode in the block of its target files and take the block out of every other
/// rules file an installed app could read, and of `also` (files read before a host moved).
/// Returns the files that could not be written. With `hold`, a file due a new block keeps what it
/// has and is reported instead; taking a block out still goes ahead.
#[allow(clippy::too_many_arguments)]
pub fn sync(
    installed: &[App],
    connected: &[App],
    home: &Path,
    document: &Value,
    t3: Option<&Value>,
    also: &[PathBuf],
    backup: &Backup<'_>,
    hold: bool,
) -> Vec<Value> {
    let wanted = wanted(connected, home, document, t3);
    let mut paths: Vec<PathBuf> = wanted.iter().map(|(path, _)| path.clone()).collect();
    for path in existing(installed, home)
        .into_iter()
        .chain(also.iter().cloned())
    {
        if !paths.contains(&path) {
            paths.push(path);
        }
    }
    paths
        .iter()
        .filter_map(|path| {
            let text = wanted.iter().find(|(known, _)| known == path);
            if let (true, Some((_, text))) = (hold, text) {
                let content = std::fs::read_to_string(path).unwrap_or_default();
                return (!carries(&content, text))
                    .then(|| json!({"path": path, "error": "本机服务升级后才会写入"}));
            }
            write(path, home, text.map(|(_, text)| text.as_str()), backup)
                .err()
                .map(|error| json!({"path": path, "error": error}))
        })
        .collect()
}

pub fn list(
    installed: &[App],
    connected: &[App],
    home: &Path,
    document: &Value,
    t3: Option<&Value>,
) -> Value {
    let wanted = wanted(connected, home, document, t3);
    let files: Vec<Value> = files(installed, home)
        .into_iter()
        .map(|(path, readers)| {
            let content = std::fs::read_to_string(&path).unwrap_or_default();
            let text = wanted.iter().find(|(known, _)| *known == path);
            let current = text.is_some_and(|(_, text)| carries(&content, text));
            json!({"path": path, "readers": readers, "exists": path.is_file(),
                "target": text.is_some(), "current": current,
                "blocked": crate::config_paths::safe_path(&path, home).is_err()})
        })
        .collect();
    let bosses: Vec<Value> = groups(connected, home)
        .into_iter()
        .map(|group| {
            json!({"keys": group.iter().map(|app| app.key).collect::<Vec<_>>(),
                "labels": group.iter().map(|app| app.label).collect::<Vec<_>>(),
                "ids": group.iter().map(|app| app.id).collect::<Vec<_>>(),
                "mark": group[0].id})
        })
        .collect();
    json!({ "files": files, "bosses": bosses })
}

/// Open one listed, existing rules file in the system's text editor; a missing one is not created.
pub fn open(apps: &[App], home: &Path, path: &str) -> Result<Value, String> {
    let (path, _) = files(apps, home)
        .into_iter()
        .find(|(known, _)| known.as_os_str() == path)
        .ok_or("不在规则文件列表中")?;
    if !path.is_file() {
        return Err(format!("未找到 {}", path.display()));
    }
    #[cfg(target_os = "macos")]
    let mut command = {
        let mut command = std::process::Command::new("/usr/bin/open");
        command.arg("-t");
        command
    };
    #[cfg(target_os = "windows")]
    let mut command = std::process::Command::new("notepad.exe");
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    let mut command = std::process::Command::new("xdg-open");
    command
        .arg(&path)
        .current_dir(crate::temp_dir::usable())
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null());
    crate::temp_dir::apply_to_command(&mut command);
    let failed = || format!("无法打开 {}", path.display());
    // `open` returns at once and says whether it worked; the others stay until the editor closes.
    #[cfg(target_os = "macos")]
    command
        .status()
        .ok()
        .filter(std::process::ExitStatus::success)
        .ok_or_else(failed)?;
    #[cfg(not(target_os = "macos"))]
    command.spawn().map_err(|_| failed())?;
    Ok(json!({"ok": true, "message": format!("已打开 {}", path.display())}))
}

#[cfg(test)]
mod tests;
