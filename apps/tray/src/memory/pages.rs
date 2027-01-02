//! The tray's page list for general memory: add an on-demand page, edit an on-demand page's
//! `description`, turn one off or on, move one (with its subpage folder) to the system trash.
//! Resident pages are listed read-only. Renames are not offered. Callers hold `sync_lock`.

use super::l0::{self, FIXED_FILES};
use crate::bots::store::{plain_dir, plain_entry, plain_file};
use crate::preferences::general;
use serde_json::{Value, json};
use std::collections::HashSet;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};

const MAX_NAME_CHARS: usize = 64;
const MAX_DESCRIPTION_CHARS: usize = 200;

/// Every page the tray shows: resident pages first (read-only), then every on-demand page,
/// turned off or not.
pub(crate) fn list(root: &Path) -> Vec<Value> {
    let mut pages = Vec::new();
    for name in FIXED_FILES {
        let path = root.join(name);
        if !plain_file(&path) {
            continue;
        }
        let description = fs::read_to_string(&path)
            .ok()
            .and_then(|text| l0::strip_frontmatter_and_description(&text).0);
        pages.push(
            json!({"name": name, "description": description, "fixed": true, "disabled": false}),
        );
    }
    for page in l0::on_demand_pages(root) {
        pages.push(json!({
            "name": page.name,
            "description": page.description,
            "fixed": false,
            "disabled": page.disabled,
        }));
    }
    pages
}

/// Create `<name>.md` with only a `description` frontmatter. Never replaces or follows anything
/// already there, whatever its case.
pub(crate) fn create(root: &Path, name: &str, description: &str) -> Result<String, String> {
    let file = new_page_name(name)?;
    let description = clean_description(description)?;
    ensure_root(root)?;
    let taken = file.to_lowercase();
    let read_dir = fs::read_dir(root).map_err(|error| {
        general::text(
            &format!("无法读取记忆根：{error}"),
            &format!("Failed to read the memory root: {error}"),
        )
        .to_owned()
    })?;
    if read_dir
        .flatten()
        .any(|item| item.file_name().to_string_lossy().to_lowercase() == taken)
    {
        return Err(general::text(
            &format!("已有同名页面：{file}"),
            &format!("A page with this name already exists: {file}"),
        )
        .to_owned());
    }
    let text = format!("---\n{}\n---\n", description_line(&description));
    write_new_page(&root.join(&file), &text).map_err(|error| match error.kind() {
        std::io::ErrorKind::AlreadyExists => general::text(
            &format!("已有同名页面：{file}"),
            &format!("A page with this name already exists: {file}"),
        )
        .to_owned(),
        _ => general::text(
            &format!("无法创建 {file}：{error}"),
            &format!("Failed to create {file}: {error}"),
        )
        .to_owned(),
    })?;
    Ok(file)
}

/// Create `path` holding `text`, failing with `AlreadyExists` on anything already there (a
/// dangling link included), so nothing is truncated or written through a link.
pub(crate) fn write_new_page(path: &Path, text: &str) -> std::io::Result<()> {
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut handle = options.open(path)?;
    handle
        .write_all(text.as_bytes())
        .and_then(|_| handle.sync_all())
}

/// Replace the `description` of an on-demand page, keeping the rest of the file as it is.
pub(crate) fn describe(root: &Path, name: &str, description: &str) -> Result<(), String> {
    let description = clean_description(description)?;
    rewrite(root, name, |text| Ok(with_description(text, &description)))
}

/// Turn an on-demand page off (a `disabled: true` frontmatter line) or back on (that line gone).
pub(crate) fn set_disabled(root: &Path, name: &str, disabled: bool) -> Result<(), String> {
    rewrite(root, name, |text| with_disabled(text, disabled))
}

fn rewrite(
    root: &Path,
    name: &str,
    change: impl Fn(&str) -> Result<String, String>,
) -> Result<(), String> {
    let path = on_demand_page(root, name)?;
    let text = fs::read_to_string(&path).map_err(|error| {
        general::text(
            &format!("无法读取 {name}：{error}"),
            &format!("Failed to read {name}: {error}"),
        )
        .to_owned()
    })?;
    let next = change(&text).map_err(|error| {
        general::text(&format!("{name}：{error}"), &format!("{name}: {error}")).to_owned()
    })?;
    if next == text {
        return Ok(());
    }
    // The new text is written and flushed first, so the page is compared again right before the
    // rename: a page that changed meanwhile is kept and the temporary file dropped. The dream
    // service and Obsidian write without the tray's lock, so a write landing between that last
    // read and the rename can still be lost; the window is only that short.
    let staged = l0::stage_bytes(&path, next.as_bytes())?;
    if fs::read(&path).ok().as_deref() != Some(text.as_bytes()) {
        return Err(general::text(
            &format!("{name} 刚被修改，请重试"),
            &format!("{name} was just changed. Try again"),
        )
        .to_owned());
    }
    l0::persist_staged(staged, &path)
}

/// Move an on-demand page and its subpage folder (if any) to the system trash, the folder first
/// so a failure never leaves subpages behind without their page. Nothing is deleted outright.
pub(crate) fn delete(root: &Path, name: &str) -> Result<(), String> {
    delete_with(root, name, move_to_trash)
}

pub(crate) fn delete_with(
    root: &Path,
    name: &str,
    trash: impl Fn(&Path) -> Result<(), String>,
) -> Result<(), String> {
    let path = on_demand_page(root, name)?;
    let stem = &name[..name.len() - ".md".len()];
    let folder = root.join(stem);
    // Only a plain folder is moved with its page: a link or junction could point anywhere.
    let had_folder = match fs::symlink_metadata(&folder) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => false,
        Err(error) => {
            return Err(general::text(
                &format!("无法读取子页目录 {stem}/：{error}，没有删除"),
                &format!("Failed to read the subpage folder {stem}/: {error}. Nothing was deleted"),
            )
            .to_owned());
        }
        Ok(meta) if meta.is_dir() && plain_entry(&meta) => true,
        Ok(_) => {
            return Err(general::text(&format!("{stem}/ 不是普通目录（可能是符号链接或目录联接），没有删除"), &format!("{stem}/ is not a regular folder (it may be a symlink or junction). Nothing was deleted")).to_owned());
        }
    };
    if had_folder {
        trash(&folder).map_err(|error| {
            general::text(
                &format!("无法把 {name} 的子页目录移到废纸篓：{error}"),
                &format!("Failed to move the subpage folder of {name} to the trash: {error}"),
            )
            .to_owned()
        })?;
    }
    trash(&path).map_err(|error| {
        if had_folder {
            general::text(&format!("{name} 的子页目录已移到废纸篓，但页面本身没能移走：{error}"), &format!("The subpage folder of {name} is in the trash, but the page itself could not be moved: {error}")).to_owned()
        } else {
            general::text(&format!("无法把 {name} 移到废纸篓：{error}"), &format!("Failed to move {name} to the trash: {error}")).to_owned()
        }
    })
}

/// The system trash (macOS Trash, Windows Recycle Bin): never a permanent delete when that fails.
#[cfg(not(test))]
fn move_to_trash(path: &Path) -> Result<(), String> {
    #[allow(unused_mut)]
    let mut context = trash::TrashContext::default();
    // `trashItemAtURL` needs no Automation permission for Finder, unlike the crate's default.
    #[cfg(target_os = "macos")]
    trash::macos::TrashContextExtMacos::set_delete_method(
        &mut context,
        trash::macos::DeleteMethod::NsFileManager,
    );
    context.delete(path).map_err(|error| error.to_string())
}

/// Tests never touch the real trash: items go to a hidden `.test-trash/` in the memory root.
#[cfg(test)]
fn move_to_trash(path: &Path) -> Result<(), String> {
    let bin = path.parent().ok_or("no parent")?.join(".test-trash");
    fs::create_dir_all(&bin).map_err(|error| error.to_string())?;
    fs::rename(path, bin.join(path.file_name().ok_or("no name")?))
        .map_err(|error| error.to_string())
}

fn ensure_root(root: &Path) -> Result<(), String> {
    if plain_dir(root) {
        Ok(())
    } else {
        Err(general::text(
            "记忆根不存在或不是普通目录",
            "The memory root does not exist or is not a regular folder",
        )
        .to_owned())
    }
}

/// An existing on-demand page directly under `root`, named exactly as the page list shows it.
fn on_demand_page(root: &Path, name: &str) -> Result<PathBuf, String> {
    // Case-insensitive file systems resolve `Profile.md` to the resident page.
    if l0::is_fixed_name(name) {
        return Err(general::text(
            "常驻页不能在这里修改或删除",
            "Resident pages cannot be changed or deleted here",
        )
        .to_owned());
    }
    // One plain file name: no separator or drive prefix (`C:foo.md`). Naming rules for new pages
    // (length, reserved names) do not apply, so pages made in Obsidian stay editable.
    if !name.ends_with(".md")
        || name.starts_with('.')
        || name
            .chars()
            .any(|c| c.is_control() || matches!(c, '/' | '\\' | ':'))
    {
        return Err(general::text("页面名不合法", "Invalid page name").to_owned());
    }
    ensure_root(root)?;
    let path = root.join(name);
    if !plain_file(&path) {
        return Err(general::text(
            &format!("找不到页面：{name}"),
            &format!("Page not found: {name}"),
        )
        .to_owned());
    }
    Ok(path)
}

/// The file name for a new page: the given name plus `.md` (added when missing).
pub(crate) fn new_page_name(raw: &str) -> Result<String, String> {
    let trimmed = raw.trim();
    let stem = match trimmed
        .len()
        .checked_sub(3)
        .and_then(|at| trimmed.get(at..))
    {
        Some(ext) if ext.eq_ignore_ascii_case(".md") => &trimmed[..trimmed.len() - 3],
        _ => trimmed,
    }
    .trim()
    .to_ascii_lowercase();
    if stem.is_empty() {
        return Err(general::text("页面名不能为空", "The page name cannot be empty").to_owned());
    }
    if stem.len() > MAX_NAME_CHARS {
        return Err(general::text(
            &format!("页面名最多 {MAX_NAME_CHARS} 个字符"),
            &format!("The page name can have at most {MAX_NAME_CHARS} characters"),
        )
        .to_owned());
    }
    // English like the preset pages: lowercase letters, digits and inner hyphens.
    if !stem
        .bytes()
        .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
        || stem.starts_with('-')
        || stem.ends_with('-')
    {
        return Err(general::text(
            "页面名只能用英文字母、数字和连字符，eg：reading",
            "Use only English letters, digits, and hyphens in the page name, for example: reading",
        )
        .to_owned());
    }
    if is_windows_device_name(&stem) {
        return Err(general::text(
            "页面名不能用 Windows 保留名（CON、NUL、COM1 等）",
            "The page name cannot be a Windows reserved name (such as CON, NUL, or COM1)",
        )
        .to_owned());
    }
    if FIXED_FILES
        .iter()
        .any(|fixed| fixed[..fixed.len() - 3] == stem)
    {
        return Err(general::text(
            "profile、preferences 是常驻页，不能再建",
            "profile and preferences are resident pages and cannot be created again",
        )
        .to_owned());
    }
    Ok(format!("{stem}.md"))
}

/// Windows reserves these device names whatever the case or extension (`con.notes.md` too).
fn is_windows_device_name(stem: &str) -> bool {
    let head = stem
        .split('.')
        .next()
        .unwrap_or(stem)
        .trim_end()
        .to_ascii_uppercase();
    matches!(head.as_str(), "CON" | "PRN" | "AUX" | "NUL")
        || (head.len() == 4
            && (head.starts_with("COM") || head.starts_with("LPT"))
            && head.as_bytes()[3].is_ascii_digit()
            && head.as_bytes()[3] != b'0')
}

/// One line, at most 200 characters, no control or line-separator characters.
pub(crate) fn clean_description(raw: &str) -> Result<String, String> {
    let description = raw.trim();
    if description.is_empty() {
        return Err(general::text("说明不能为空", "The description cannot be empty").to_owned());
    }
    if description.chars().count() > MAX_DESCRIPTION_CHARS {
        return Err(general::text(
            &format!("说明最多 {MAX_DESCRIPTION_CHARS} 个字"),
            &format!("The description can have at most {MAX_DESCRIPTION_CHARS} characters"),
        )
        .to_owned());
    }
    if description
        .chars()
        .any(|c| c.is_control() || matches!(c, '\u{2028}' | '\u{2029}'))
    {
        return Err(general::text(
            "说明只能是一行，不能含控制字符",
            "The description must be a single line without control characters",
        )
        .to_owned());
    }
    Ok(description.to_owned())
}

/// `description: "<text>"`, a YAML double-quoted scalar, so `---`, `#` or quotes stay inside it.
fn description_line(description: &str) -> String {
    let escaped = description.replace('\\', "\\\\").replace('"', "\\\"");
    format!("description: \"{escaped}\"")
}

/// `text` with its top-level frontmatter `description` set to `description`: the old key (and its
/// indented continuation lines) is replaced in place, else the key is added, else a frontmatter
/// is put in front. Line endings and every other line are kept.
pub(crate) fn with_description(text: &str, description: &str) -> String {
    let (bom, body) = match text.strip_prefix('\u{feff}') {
        Some(rest) => ("\u{feff}", rest),
        None => ("", text),
    };
    let line = description_line(description);
    let mut lines: Vec<String> = body.split('\n').map(str::to_owned).collect();
    let Some(close) = l0::frontmatter_close(&lines) else {
        let nl = if body.contains("\r\n") { "\r\n" } else { "\n" };
        return format!("{bom}---{nl}{line}{nl}---{nl}{body}");
    };
    let cr = |l: &str| if l.ends_with('\r') { "\r" } else { "" };
    let key = (1..close)
        .find(|&i| !lines[i].starts_with([' ', '\t']) && lines[i].starts_with("description:"));
    match key {
        Some(start) => {
            let indented = |l: &str| l.starts_with([' ', '\t']) || l.trim().is_empty();
            let mut end = start + 1;
            while end < close && indented(&lines[end]) {
                end += 1;
            }
            while end > start + 1 && lines[end - 1].trim().is_empty() {
                end -= 1;
            }
            let new = format!("{line}{}", cr(&lines[start]));
            lines.splice(start..end, [new]);
        }
        None => {
            let new = format!("{line}{}", cr(&lines[0]));
            lines.insert(1, new);
        }
    }
    format!("{bom}{}", lines.join("\n"))
}

/// `text` turned off (one `disabled: true` frontmatter line) or on (every unindented `disabled:`
/// line gone). An unindented `disabled:` key already there is rewritten in place rather than given
/// a twin; one whose value runs over several lines is refused, not guessed at. A frontmatter is
/// found as [`l0::frontmatter_close`] finds it, else a new one is put in front. Line endings and
/// every other line are kept.
pub(crate) fn with_disabled(text: &str, disabled: bool) -> Result<String, String> {
    if l0::is_disabled(text) == disabled {
        return Ok(text.to_owned());
    }
    let (bom, body) = match text.strip_prefix('\u{feff}') {
        Some(rest) => ("\u{feff}", rest),
        None => ("", text),
    };
    let mut lines: Vec<&str> = body.split('\n').collect();
    let Some(close) = l0::frontmatter_close(&lines) else {
        // `is_disabled` is false here, so this only turns a page off.
        let nl = if body.contains("\r\n") { "\r\n" } else { "\n" };
        return Ok(format!(
            "{bom}---{nl}{}{nl}---{nl}{body}",
            l0::DISABLED_LINE
        ));
    };
    let keys: Vec<usize> = (1..close)
        .filter(|&i| lines[i].starts_with("disabled:"))
        .collect();
    let indented = |l: &str| l.starts_with([' ', '\t']);
    for &at in &keys {
        let next = lines[at + 1..close].iter().find(|l| !l.trim().is_empty());
        if next.is_some_and(|l| indented(l)) {
            return Err(general::text("frontmatter 里的 disabled 值占了多行，请先在编辑器里改成一行", "The disabled value in the frontmatter spans several lines. Put it on one line in an editor first").to_owned());
        }
    }
    let cr = |l: &str| if l.ends_with('\r') { "\r" } else { "" };
    let line = format!(
        "{}{}",
        l0::DISABLED_LINE,
        cr(lines[keys.first().copied().unwrap_or(0)])
    );
    let mut kept: Vec<String> = Vec::with_capacity(lines.len() + 1);
    for (i, l) in lines.drain(..).enumerate() {
        if i == close && disabled && keys.is_empty() {
            kept.push(line.clone());
        }
        match keys.first() {
            Some(&first) if disabled && i == first => kept.push(line.clone()),
            _ if keys.contains(&i) => {}
            _ => kept.push(l.to_owned()),
        }
    }
    Ok(format!("{bom}{}", kept.join("\n")))
}

fn strip_eol(segment: &str) -> &str {
    let without_lf = segment.strip_suffix('\n').unwrap_or(segment);
    without_lf.strip_suffix('\r').unwrap_or(without_lf)
}

/// Whether the page's folders and file are all there as plain entries.
fn page_exists(root: &Path, parts: &[&str]) -> bool {
    let Some((file, folders)) = parts.split_last() else {
        return false;
    };
    let mut current = root.to_path_buf();
    for folder in folders {
        current.push(folder);
        if !plain_dir(&current) {
            return false;
        }
    }
    plain_file(&current.join(file))
}

/// Delete one exact `- [stated] ` body line from `page` inside `root`, refusing invalid paths,
/// symlinks/junctions, frontmatter edits, missing or duplicate matches, and concurrent edits.
/// Preserves the file's original UTF-8 BOM and CRLF/LF line endings.
pub(crate) fn delete_stated_line(root: &Path, page: &str, line: &str) -> Result<(), (u16, String)> {
    if page.is_empty()
        || page.trim() != page
        || page.starts_with('/')
        || page.contains(['\\', ':'])
        || page.chars().any(char::is_control)
        || !page.ends_with(".md")
    {
        return Err((
            400,
            general::text("页面路径不合法", "Invalid page path").to_owned(),
        ));
    }
    let parts: Vec<&str> = page.split('/').collect();
    if parts.is_empty()
        || parts
            .iter()
            .any(|seg| seg.is_empty() || *seg == "." || *seg == ".." || seg.starts_with('.'))
    {
        return Err((
            400,
            general::text("页面路径不合法", "Invalid page path").to_owned(),
        ));
    }
    if !super::history::is_stated_line(line) {
        return Err((
            400,
            general::text(
                "只允许删除以 - [stated] 开头的单行原话",
                "Only a single line starting with - [stated] can be deleted",
            )
            .to_owned(),
        ));
    }
    let path = crate::dream::resolve_memory_page(root, page).map_err(|error| {
        // A page gone since the list was read is a conflict, judged by the files and not by the
        // wording of the error; any other refusal is a bad request.
        let gone = plain_dir(root) && !page_exists(root, &parts);
        (if gone { 409 } else { 400 }, error)
    })?;
    let meta = fs::symlink_metadata(&path).map_err(|error| {
        (
            409,
            general::text(
                &format!("无法读取 {page}：{error}"),
                &format!("Failed to read {page}: {error}"),
            )
            .to_owned(),
        )
    })?;
    if !plain_entry(&meta) || !meta.is_file() {
        return Err((
            400,
            general::text("目标不是普通文件", "The target is not a regular file").to_owned(),
        ));
    }
    if meta.len() > super::history::MAX_TRACKED_BYTES {
        return Err((
            409,
            general::text(
                &format!("{page} 文件过大，请手动打开页面删除"),
                &format!("{page} is too large. Open the page and delete the line manually"),
            )
            .to_owned(),
        ));
    }
    let raw_bytes = fs::read(&path).map_err(|error| {
        (
            500,
            general::text(
                &format!("无法读取 {page}：{error}"),
                &format!("Failed to read {page}: {error}"),
            )
            .to_owned(),
        )
    })?;
    let text = String::from_utf8(raw_bytes.clone()).map_err(|_| {
        (
            400,
            general::text(
                &format!("{page} 不是有效的 UTF-8 文本"),
                &format!("{page} is not valid UTF-8 text"),
            )
            .to_owned(),
        )
    })?;
    let (bom, body) = match text.strip_prefix('\u{feff}') {
        Some(rest) => ("\u{feff}", rest),
        None => ("", text.as_str()),
    };
    let mut segments: Vec<&str> = body.split_inclusive('\n').collect();
    let body_start = l0::frontmatter_close(&segments).map_or(0, |close| close + 1);
    let matches: Vec<usize> = (body_start..segments.len())
        .filter(|&idx| strip_eol(segments[idx]) == line)
        .collect();
    match matches.as_slice() {
        [] => {
            return Err((
                409,
                general::text(
                    "目标原话行已不存在或已被修改",
                    "The line no longer exists or has been changed",
                )
                .to_owned(),
            ));
        }
        [idx] => {
            segments.remove(*idx);
        }
        _ => return Err((
            409,
            general::text(
                "目标原话行在文件中出现多次，请手动打开页面删除",
                "The line appears more than once in the file. Open the page and delete it manually",
            )
            .to_owned(),
        )),
    }
    let next = format!("{bom}{}", segments.concat());
    let staged = l0::stage_bytes(&path, next.as_bytes()).map_err(|error| (500, error))?;
    if fs::read(&path).ok().as_deref() != Some(raw_bytes.as_slice()) {
        return Err((
            409,
            general::text(
                &format!("{page} 刚被修改，请刷新后重试"),
                &format!("{page} was just changed. Refresh and try again"),
            )
            .to_owned(),
        ));
    }
    l0::persist_staged(staged, &path).map_err(|error| (500, error))
}

fn md_stem(name: &str) -> Option<&str> {
    let split = name.len().checked_sub(3)?;
    let ext = name.get(split..)?;
    if split == 0 || !ext.eq_ignore_ascii_case(".md") {
        return None;
    }
    name.get(..split)
}

fn is_conflict_copy_name(name: &str, md_stems: &HashSet<String>) -> bool {
    let Some(stem) = md_stem(name) else {
        return false;
    };
    let lower = stem.to_ascii_lowercase();
    if lower.contains("conflicted copy")
        || lower.contains("sync-conflict")
        || lower.contains("conflict copy")
        || stem.contains("冲突副本")
    {
        return true;
    }
    if let Some((base, num)) = stem.rsplit_once(' ')
        && !base.is_empty()
        && !num.starts_with('0')
        && let Ok(n) = num.parse::<u32>()
        && (2..=99).contains(&n)
        && md_stems.contains(&base.to_ascii_lowercase())
    {
        return true;
    }
    false
}

fn scan_dir_conflicts(dir: &Path, prefix: &str, out: &mut Vec<String>) -> Vec<(PathBuf, String)> {
    let Ok(read_dir) = fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut files = Vec::new();
    let mut subdirs = Vec::new();
    let mut md_stems = HashSet::new();
    for item in read_dir.flatten() {
        let name = item.file_name().to_string_lossy().into_owned();
        if name.starts_with('.') {
            continue;
        }
        let Ok(meta) = item.metadata() else {
            continue;
        };
        if !plain_entry(&meta) {
            continue;
        }
        if meta.is_file() {
            if let Some(stem) = md_stem(&name) {
                md_stems.insert(stem.to_ascii_lowercase());
            }
            files.push(name);
        } else if meta.is_dir() {
            subdirs.push((item.path(), name));
        }
    }
    for name in files {
        if is_conflict_copy_name(&name, &md_stems) {
            let rel = if prefix.is_empty() {
                name
            } else {
                format!("{prefix}/{name}")
            };
            out.push(rel);
        }
    }
    subdirs
}

/// Detect common cloud-sync conflict copies in `root` and one level of subpage directories,
/// returning sorted relative paths (`/`-separated).
pub(crate) fn conflict_copies(root: &Path) -> Vec<String> {
    if !plain_dir(root) {
        return Vec::new();
    }
    let mut out = Vec::new();
    let subdirs = scan_dir_conflicts(root, "", &mut out);
    for (subdir, name) in subdirs {
        let _ = scan_dir_conflicts(&subdir, &name, &mut out);
    }
    out.sort();
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn root_with(pages: &[(&str, &str)]) -> tempfile::TempDir {
        let dir = tempfile::tempdir().unwrap();
        for (name, text) in pages {
            fs::write(dir.path().join(name), text).unwrap();
        }
        dir
    }

    #[test]
    fn new_page_names_add_md_and_refuse_paths_dots_controls_and_resident_names() {
        assert_eq!(new_page_name(" Reading ").unwrap(), "reading.md");
        assert_eq!(new_page_name("my-notes2").unwrap(), "my-notes2.md");
        assert_eq!(new_page_name("travel.MD").unwrap(), "travel.md");
        for reserved in ["con", "NUL", "Com1", "lpt9", "con.notes", "aux "] {
            assert!(new_page_name(reserved).is_err(), "{reserved}");
        }
        for fine in ["console", "com0", "com10", "nullable"] {
            assert!(new_page_name(fine).is_ok(), "{fine}");
        }
        for bad in [
            "读书",
            "a.b",
            "my notes",
            "-x",
            "x-",
            "café",
            "",
            ".md",
            "a/b",
            "a\\b",
            ".hidden",
            "trail.",
            "trail..md",
            "tab\there",
            "a:b",
            "Profile",
            "PREFERENCES.md",
            "<x>",
        ] {
            assert!(new_page_name(bad).is_err(), "{bad:?} should be refused");
        }
        assert!(new_page_name(&"a".repeat(MAX_NAME_CHARS)).is_ok());
        assert!(new_page_name(&"a".repeat(MAX_NAME_CHARS + 1)).is_err());
    }

    #[test]
    fn descriptions_are_one_short_line() {
        assert_eq!(clean_description("  读过的书  ").unwrap(), "读过的书");
        for bad in ["", "  ", "a\nb", "a\rb", "a\u{2028}b", "a\u{7}b"] {
            assert!(clean_description(bad).is_err(), "{bad:?} should be refused");
        }
        assert!(clean_description(&"字".repeat(MAX_DESCRIPTION_CHARS)).is_ok());
        assert!(clean_description(&"字".repeat(MAX_DESCRIPTION_CHARS + 1)).is_err());
    }

    #[test]
    fn create_refuses_any_case_insensitive_clash_and_never_follows_links() {
        let dir = root_with(&[("Travel.md", "keep\n"), ("work.md", "---\n---\n")]);
        let root = dir.path();
        assert_eq!(create(root, "reading", "读过的书").unwrap(), "reading.md");
        assert_eq!(
            fs::read_to_string(root.join("reading.md")).unwrap(),
            "---\ndescription: \"读过的书\"\n---\n"
        );
        assert!(create(root, "travel", "x").is_err());
        assert!(create(root, "Reading.md", "x").is_err());
        assert_eq!(
            fs::read_to_string(root.join("Travel.md")).unwrap(),
            "keep\n"
        );
        #[cfg(unix)]
        {
            let target = root.join("outside.txt");
            std::os::unix::fs::symlink(&target, root.join("linked.md")).unwrap();
            assert!(create(root, "linked", "x").is_err());
            assert!(!target.exists());
        }
    }

    #[test]
    fn descriptions_with_quotes_and_dashes_stay_inside_the_frontmatter() {
        let dir = root_with(&[("work.md", "---\n---\n")]);
        let root = dir.path();
        let tricky = "他说\"好\" --- 路径 C:\\x # 注释";
        create(root, "quotes", tricky).unwrap();
        let index = l0::collect_index(root);
        let found = index.iter().find(|(name, _)| name == "quotes.md").unwrap();
        assert_eq!(found.1.as_deref(), Some(tricky));
        let (_, body) = l0::strip_frontmatter_and_description(
            &fs::read_to_string(root.join("quotes.md")).unwrap(),
        );
        assert!(body.trim().is_empty());
    }

    #[test]
    fn describe_replaces_only_the_description_and_keeps_line_endings() {
        let cases = [
            (
                "---\ndescription: 旧\ntags: [a]\n---\n- 正文\n",
                "---\ndescription: \"新\"\ntags: [a]\n---\n- 正文\n",
            ),
            (
                "---\r\ndescription: >\r\n  旧的\r\n  两行\r\n\r\ntags: x\r\n---\r\n正文\r\n",
                "---\r\ndescription: \"新\"\r\n\r\ntags: x\r\n---\r\n正文\r\n",
            ),
            (
                "---\ntags: x\n---\n正文\n",
                "---\ndescription: \"新\"\ntags: x\n---\n正文\n",
            ),
            ("正文\n", "---\ndescription: \"新\"\n---\n正文\n"),
            (
                "\u{feff}---\ndescription: 旧\n---\n",
                "\u{feff}---\ndescription: \"新\"\n---\n",
            ),
        ];
        for (before, after) in cases {
            assert_eq!(with_description(before, "新"), after, "{before:?}");
        }
        let dir = root_with(&[("work.md", cases[0].0), ("profile.md", "---\n---\n")]);
        describe(dir.path(), "work.md", "新").unwrap();
        assert_eq!(
            fs::read_to_string(dir.path().join("work.md")).unwrap(),
            cases[0].1
        );
        assert!(describe(dir.path(), "profile.md", "新").is_err());
        assert!(describe(dir.path(), "../work.md", "新").is_err());
        assert!(describe(dir.path(), "missing.md", "新").is_err());
    }

    #[test]
    fn turning_a_page_off_and_on_touches_only_the_disabled_line() {
        let cases = [
            (
                "---\ndescription: 旧\ntags: [a]\n---\n- 正文\n",
                "---\ndescription: 旧\ntags: [a]\ndisabled: true\n---\n- 正文\n",
            ),
            (
                "---\r\ndescription: x\r\n---\r\n正文\r\n",
                "---\r\ndescription: x\r\ndisabled: true\r\n---\r\n正文\r\n",
            ),
            (
                "---\ndisabled: false\ndescription: x\n---\n",
                "---\ndisabled: true\ndescription: x\n---\n",
            ),
            ("正文\n", "---\ndisabled: true\n---\n正文\n"),
            ("\u{feff}---\n---\n", "\u{feff}---\ndisabled: true\n---\n"),
        ];
        for (on, off) in cases {
            assert_eq!(with_disabled(on, true).unwrap(), off, "{on:?}");
            assert_eq!(with_disabled(off, true).unwrap(), off, "{off:?}");
            assert!(l0::is_disabled(off), "{off:?}");
        }
        for (on, off) in &cases[..2] {
            assert_eq!(with_disabled(off, false).unwrap(), *on, "{off:?}");
            assert_eq!(with_disabled(on, false).unwrap(), *on, "{on:?}");
            assert!(!l0::is_disabled(on), "{on:?}");
        }
        // Only a top-level line in the frontmatter counts.
        assert!(!l0::is_disabled("---\nx:\n  disabled: true\n---\n"));
        assert!(!l0::is_disabled("---\n---\ndisabled: true\n"));
    }

    #[test]
    fn reader_and_writer_find_the_same_frontmatter_and_disabled_line() {
        // (page, turned off?) as the reader sees it.
        let cases = [
            ("---\ndisabled: true\n---\n", true),
            ("---  \r\ndisabled: true \t\r\n...\r\n", true),
            ("\u{feff}---\ndisabled: true\n---\n", true),
            // No closing line: no frontmatter at all.
            ("---\ndisabled: true\n正文\n", false),
            ("---\ndisabled: true\n  ---\n", false),
            // Indented, other case, other value, or past the frontmatter: not off.
            ("---\nx: |\n  disabled: true\n---\n", false),
            ("---\nDisabled: true\ndisabled: True\n---\n", false),
            ("---\ndisabled: yes\n---\n", false),
            ("---\n---\ndisabled: true\n", false),
            (" ---\ndisabled: true\n---\n", false),
            // An indented `---` inside a block scalar does not close the frontmatter.
            ("---\nnote: |\n  a\n  ---\ndisabled: true\n---\n", true),
        ];
        for (page, off) in cases {
            assert_eq!(l0::is_disabled(page), off, "{page:?}");
            // Whatever the reader says, the writer can flip it both ways.
            let flipped = with_disabled(page, !off).unwrap();
            assert_eq!(l0::is_disabled(&flipped), !off, "{page:?} -> {flipped:?}");
            let back = with_disabled(&flipped, off).unwrap();
            assert_eq!(l0::is_disabled(&back), off, "{flipped:?} -> {back:?}");
        }
        // The new line goes before the real closing line, never inside a block scalar.
        assert_eq!(
            with_disabled("---\nnote: |\n  a\n  ---\n  b\n---\n正文\n", true).unwrap(),
            "---\nnote: |\n  a\n  ---\n  b\ndisabled: true\n---\n正文\n"
        );
        // An unclosed `---` start gets a frontmatter of its own in front.
        assert_eq!(
            with_disabled("---\n正文\n", true).unwrap(),
            "---\ndisabled: true\n---\n---\n正文\n"
        );
    }

    #[test]
    fn turning_a_page_on_drops_every_disabled_key_and_refuses_multiline_values() {
        assert_eq!(
            with_disabled(
                "---\ndisabled: false\ndescription: x\ndisabled: true\ndisabled:\n---\n",
                false
            )
            .unwrap(),
            "---\ndescription: x\n---\n"
        );
        // Turning off rewrites the first key and drops its twins.
        assert_eq!(
            with_disabled("---\ndisabled: no\nx: 1\ndisabled: false\n---\n", true).unwrap(),
            "---\ndisabled: true\nx: 1\n---\n"
        );
        for page in [
            "---\ndisabled: true\ndisabled: |\n  多行\n---\n",
            "---\ndisabled: true\ndisabled:\n\n  - a\n---\n",
        ] {
            let error = with_disabled(page, false).unwrap_err();
            assert!(error.contains("多行"), "{error}");
        }
        let error = with_disabled("---\ndisabled: >\n  x\n---\n", true).unwrap_err();
        assert!(error.contains("多行"), "{error}");
        // The refusal reaches the tray as is and leaves the page alone.
        let text = "---\ndisabled: true\ndisabled: |\n  多行\n---\n";
        let dir = root_with(&[("odd.md", text)]);
        let error = set_disabled(dir.path(), "odd.md", false).unwrap_err();
        assert!(
            error.starts_with("odd.md：") && error.contains("多行"),
            "{error}"
        );
        assert_eq!(fs::read_to_string(dir.path().join("odd.md")).unwrap(), text);
    }

    #[test]
    fn a_page_changed_before_the_rename_is_kept_and_the_staged_copy_dropped() {
        let dir = root_with(&[("work.md", "---\n---\n- 旧\n")]);
        let root = dir.path();
        let error = rewrite(root, "work.md", |text| {
            // Another writer lands after the tray read the page.
            fs::write(root.join("work.md"), "---\n---\n- 别人写的\n").unwrap();
            Ok(format!("{text}- 新\n"))
        })
        .unwrap_err();
        assert!(error.contains("刚被修改"), "{error}");
        assert_eq!(
            fs::read_to_string(root.join("work.md")).unwrap(),
            "---\n---\n- 别人写的\n"
        );
        let left: Vec<_> = fs::read_dir(root).unwrap().flatten().collect();
        assert_eq!(left.len(), 1, "the temporary file is removed");
    }

    #[test]
    fn delete_refuses_a_subpage_path_that_is_not_a_plain_folder() {
        let dir = root_with(&[("solo.md", "x\n"), ("filed.md", "x\n")]);
        let root = dir.path();
        let trashed = std::cell::RefCell::new(Vec::new());
        let record = |path: &Path| {
            trashed.borrow_mut().push(path.to_path_buf());
            Ok(())
        };
        // No folder: only the page moves.
        delete_with(root, "solo.md", record).unwrap();
        assert_eq!(*trashed.borrow(), [root.join("solo.md")]);
        // A file where the folder would be: nothing moves.
        fs::write(root.join("filed"), "not a folder").unwrap();
        let error = delete_with(root, "filed.md", record).unwrap_err();
        assert!(error.contains("不是普通目录"), "{error}");
        #[cfg(unix)]
        {
            let outside = tempfile::tempdir().unwrap();
            fs::write(root.join("linked.md"), "x\n").unwrap();
            std::os::unix::fs::symlink(outside.path(), root.join("linked")).unwrap();
            let error = delete_with(root, "linked.md", record).unwrap_err();
            assert!(error.contains("不是普通目录"), "{error}");
        }
        assert_eq!(trashed.borrow().len(), 1);
    }

    #[test]
    fn new_pages_never_replace_or_follow_what_is_there() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        fs::write(root.join("kept.md"), "原文\n").unwrap();
        let error = write_new_page(&root.join("kept.md"), "新\n").unwrap_err();
        assert_eq!(error.kind(), std::io::ErrorKind::AlreadyExists);
        assert_eq!(fs::read_to_string(root.join("kept.md")).unwrap(), "原文\n");
        #[cfg(unix)]
        {
            let outside = tempfile::tempdir().unwrap();
            let target = outside.path().join("target.md");
            std::os::unix::fs::symlink(&target, root.join("dangling.md")).unwrap();
            assert!(write_new_page(&root.join("dangling.md"), "新\n").is_err());
            assert!(!target.exists());
        }
        write_new_page(&root.join("fresh.md"), "新\n").unwrap();
        assert_eq!(fs::read_to_string(root.join("fresh.md")).unwrap(), "新\n");
    }

    #[test]
    fn disabled_pages_stay_listed_but_leave_the_index() {
        let dir = root_with(&[
            ("profile.md", "---\ndescription: 身份\n---\n"),
            ("taste.md", "---\ndescription: 品味\n---\n- 一条\n"),
            ("work.md", "---\ndescription: 工作\n---\n"),
        ]);
        let root = dir.path();
        set_disabled(root, "taste.md", true).unwrap();
        assert_eq!(
            fs::read_to_string(root.join("taste.md")).unwrap(),
            "---\ndescription: 品味\ndisabled: true\n---\n- 一条\n"
        );
        let index: Vec<String> = l0::collect_index(root).into_iter().map(|p| p.0).collect();
        assert_eq!(index, ["work.md"]);
        assert!(!l0::generate(root).contains("taste.md"));
        let listed = list(root);
        let row = |name: &str| listed.iter().find(|p| p["name"] == name).unwrap().clone();
        assert_eq!(row("taste.md")["disabled"], true);
        assert_eq!(row("taste.md")["description"], "品味");
        assert_eq!(row("work.md")["disabled"], false);
        assert_eq!(row("profile.md")["fixed"], true);

        set_disabled(root, "taste.md", false).unwrap();
        assert_eq!(
            fs::read_to_string(root.join("taste.md")).unwrap(),
            "---\ndescription: 品味\n---\n- 一条\n"
        );
        assert_eq!(l0::collect_index(root).len(), 2);
        for name in ["profile.md", "Preferences.md", "../work.md", "missing.md"] {
            assert!(set_disabled(root, name, true).is_err(), "{name}");
        }
        assert!(!l0::is_disabled(
            &fs::read_to_string(root.join("profile.md")).unwrap()
        ));
    }

    #[test]
    fn any_on_demand_page_goes_to_the_trash_with_its_subpages() {
        let dir = root_with(&[
            ("profile.md", "---\ndescription: 身份\n---\n"),
            ("full.md", "---\ndescription: 有内容\n---\n- 一条\n"),
            ("parent.md", "---\ndescription: 有子页\n---\n"),
        ]);
        let root = dir.path();
        fs::create_dir(root.join("parent")).unwrap();
        fs::write(root.join("parent/child.md"), "子页\n").unwrap();
        let trashed = std::cell::RefCell::new(Vec::new());
        let record = |path: &Path| {
            trashed.borrow_mut().push(path.to_path_buf());
            fs::remove_file(path)
                .or_else(|_| fs::remove_dir_all(path))
                .map_err(|e| e.to_string())
        };
        delete_with(root, "full.md", record).unwrap();
        delete_with(root, "parent.md", record).unwrap();
        assert_eq!(
            *trashed.borrow(),
            [
                root.join("full.md"),
                root.join("parent"),
                root.join("parent.md")
            ]
        );
        // Nothing keeps the last on-demand page any more.
        assert!(l0::collect_index(root).is_empty());
        assert!(delete_with(root, "missing.md", record).is_err());
        assert!(delete_with(root, "profile.md", record).is_err());
        assert!(root.join("profile.md").exists());
        assert_eq!(trashed.borrow().len(), 3);
    }

    #[test]
    fn a_failed_trash_leaves_the_page_in_place() {
        let dir = root_with(&[("parent.md", "---\n---\n- 一条\n"), ("solo.md", "x\n")]);
        let root = dir.path();
        fs::create_dir(root.join("parent")).unwrap();
        let refuse = |_: &Path| Err("废纸篓不可用".to_owned());
        let error = delete_with(root, "solo.md", refuse).unwrap_err();
        assert!(error.contains("废纸篓不可用"), "{error}");
        assert!(root.join("solo.md").exists());
        // The subpage folder goes first: when it cannot, the page is not touched either.
        assert!(delete_with(root, "parent.md", refuse).is_err());
        assert!(root.join("parent.md").exists() && root.join("parent").is_dir());
        // The default (test) trash moves the page out of the index.
        delete(root, "solo.md").unwrap();
        assert!(root.join(".test-trash/solo.md").exists());
        assert!(!root.join("solo.md").exists());
    }

    #[test]
    fn resident_aliases_and_drive_prefixes_are_never_edited_or_deleted() {
        let dir = root_with(&[
            ("profile.md", "---\ndescription: 身份\n---\n"),
            ("a.md", "---\n---\n"),
            ("b.md", "---\n---\n"),
            ("con.md", "---\ndescription: 手建\n---\n"),
        ]);
        let root = dir.path();
        for name in ["Profile.md", "PREFERENCES.md", "C:a.md", "a.md/", " a.md"] {
            assert!(describe(root, name, "改").is_err(), "{name}");
            assert!(delete(root, name).is_err(), "{name}");
        }
        assert!(
            fs::read_to_string(root.join("profile.md"))
                .unwrap()
                .contains("身份")
        );
        assert!(
            l0::collect_index(root)
                .iter()
                .all(|(name, _)| !l0::is_fixed_name(name))
        );
        // A page made outside the tray stays editable even if a new page could not take its name.
        describe(root, "con.md", "改过").unwrap();
        delete(root, "con.md").unwrap();
    }
}
