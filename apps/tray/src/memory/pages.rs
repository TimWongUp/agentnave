//! The tray's page list for general memory: add an on-demand page, edit an on-demand page's
//! `description`, turn one off or on, move one (with its subpage folder) to the system trash.
//! Resident pages are listed read-only. Renames are not offered. Callers hold `sync_lock`.

use super::l0::{self, FIXED_FILES};
use crate::bots::store::{plain_dir, plain_file};
use serde_json::{Value, json};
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
    let read_dir = fs::read_dir(root).map_err(|error| format!("无法读取记忆根：{error}"))?;
    if read_dir
        .flatten()
        .any(|item| item.file_name().to_string_lossy().to_lowercase() == taken)
    {
        return Err(format!("已有同名页面：{file}"));
    }
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let path = root.join(&file);
    let mut handle = options.open(&path).map_err(|error| match error.kind() {
        std::io::ErrorKind::AlreadyExists => format!("已有同名页面：{file}"),
        _ => format!("无法创建 {file}：{error}"),
    })?;
    let text = format!("---\n{}\n---\n", description_line(&description));
    handle
        .write_all(text.as_bytes())
        .and_then(|_| handle.sync_all())
        .map_err(|error| format!("无法写入 {file}：{error}"))?;
    Ok(file)
}

/// Replace the `description` of an on-demand page, keeping the rest of the file as it is.
pub(crate) fn describe(root: &Path, name: &str, description: &str) -> Result<(), String> {
    let description = clean_description(description)?;
    rewrite(root, name, |text| with_description(text, &description))
}

/// Turn an on-demand page off (a `disabled: true` frontmatter line) or back on (that line gone).
pub(crate) fn set_disabled(root: &Path, name: &str, disabled: bool) -> Result<(), String> {
    rewrite(root, name, |text| with_disabled(text, disabled))
}

fn rewrite(root: &Path, name: &str, change: impl Fn(&str) -> String) -> Result<(), String> {
    let path = on_demand_page(root, name)?;
    let text = fs::read_to_string(&path).map_err(|error| format!("无法读取 {name}：{error}"))?;
    let next = change(&text);
    if next == text {
        return Ok(());
    }
    // The dream service and Obsidian write without our lock: never replace a newer body.
    if fs::read_to_string(&path).ok().as_deref() != Some(text.as_str()) {
        return Err(format!("{name} 刚被修改，请重试"));
    }
    l0::write_bytes_atomic(&path, next.as_bytes())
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
    let folder = root.join(&name[..name.len() - ".md".len()]);
    let had_folder = plain_dir(&folder);
    if had_folder {
        trash(&folder).map_err(|error| format!("无法把 {name} 的子页目录移到废纸篓：{error}"))?;
    }
    trash(&path).map_err(|error| {
        if had_folder {
            format!("{name} 的子页目录已移到废纸篓，但页面本身没能移走：{error}")
        } else {
            format!("无法把 {name} 移到废纸篓：{error}")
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
        Err("记忆根不存在或不是普通目录".into())
    }
}

/// An existing on-demand page directly under `root`, named exactly as the page list shows it.
fn on_demand_page(root: &Path, name: &str) -> Result<PathBuf, String> {
    // Case-insensitive file systems resolve `Profile.md` to the resident page.
    if l0::is_fixed_name(name) {
        return Err("常驻页不能在这里修改或删除".into());
    }
    // One plain file name: no separator or drive prefix (`C:foo.md`). Naming rules for new pages
    // (length, reserved names) do not apply, so pages made in Obsidian stay editable.
    if !name.ends_with(".md")
        || name.starts_with('.')
        || name
            .chars()
            .any(|c| c.is_control() || matches!(c, '/' | '\\' | ':'))
    {
        return Err("页面名不合法".into());
    }
    ensure_root(root)?;
    let path = root.join(name);
    if !plain_file(&path) {
        return Err(format!("找不到页面：{name}"));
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
        return Err("页面名不能为空".into());
    }
    if stem.len() > MAX_NAME_CHARS {
        return Err(format!("页面名最多 {MAX_NAME_CHARS} 个字符"));
    }
    // English like the preset pages: lowercase letters, digits and inner hyphens.
    if !stem
        .bytes()
        .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
        || stem.starts_with('-')
        || stem.ends_with('-')
    {
        return Err("页面名只能用英文字母、数字和连字符，eg：reading".into());
    }
    if is_windows_device_name(&stem) {
        return Err("页面名不能用 Windows 保留名（CON、NUL、COM1 等）".into());
    }
    if FIXED_FILES
        .iter()
        .any(|fixed| fixed[..fixed.len() - 3] == stem)
    {
        return Err("profile、preferences 是常驻页，不能再建".into());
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
        return Err("说明不能为空".into());
    }
    if description.chars().count() > MAX_DESCRIPTION_CHARS {
        return Err(format!("说明最多 {MAX_DESCRIPTION_CHARS} 个字"));
    }
    if description
        .chars()
        .any(|c| c.is_control() || matches!(c, '\u{2028}' | '\u{2029}'))
    {
        return Err("说明只能是一行，不能含控制字符".into());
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
    let close = (lines[0].trim() == "---")
        .then(|| {
            lines[1..]
                .iter()
                .position(|l| matches!(l.trim(), "---" | "..."))
                .map(|at| at + 1)
        })
        .flatten();
    let Some(close) = close else {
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

/// `text` with its top-level frontmatter `disabled: true` line added (just before the closing
/// `---`, or in a new frontmatter) or removed. Line endings and every other line are kept.
pub(crate) fn with_disabled(text: &str, disabled: bool) -> String {
    let (bom, body) = match text.strip_prefix('\u{feff}') {
        Some(rest) => ("\u{feff}", rest),
        None => ("", text),
    };
    let mut lines: Vec<&str> = body.split('\n').collect();
    let close = (lines[0].trim() == "---")
        .then(|| {
            lines[1..]
                .iter()
                .position(|l| matches!(l.trim(), "---" | "..."))
                .map(|at| at + 1)
        })
        .flatten();
    let find = |hit: fn(&str) -> bool| close.and_then(|close| (1..close).find(|&i| hit(lines[i])));
    let exact = find(|l| l.trim_end() == l0::DISABLED_LINE);
    // Another top-level `disabled:` value is rewritten rather than given a twin key.
    let key = exact.or_else(|| find(|l| l.starts_with("disabled:")));
    let is_on = exact.is_some();
    let cr = |l: &str| if l.ends_with('\r') { "\r" } else { "" };
    match (disabled, close, key) {
        _ if disabled == is_on => text.to_owned(),
        (false, _, Some(at)) => {
            lines.remove(at);
            format!("{bom}{}", lines.join("\n"))
        }
        (true, Some(close), key) => {
            let line = format!("{}{}", l0::DISABLED_LINE, cr(lines[key.unwrap_or(0)]));
            let mut lines: Vec<String> = lines.into_iter().map(str::to_owned).collect();
            match key {
                Some(at) => lines[at] = line,
                None => lines.insert(close, line),
            }
            format!("{bom}{}", lines.join("\n"))
        }
        _ => {
            let nl = if body.contains("\r\n") { "\r\n" } else { "\n" };
            format!("{bom}---{nl}{}{nl}---{nl}{body}", l0::DISABLED_LINE)
        }
    }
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
            assert_eq!(with_disabled(on, true), off, "{on:?}");
            assert_eq!(with_disabled(off, true), off, "{off:?}");
            assert!(l0::is_disabled(off), "{off:?}");
        }
        for (on, off) in &cases[..2] {
            assert_eq!(with_disabled(off, false), *on, "{off:?}");
            assert_eq!(with_disabled(on, false), *on, "{on:?}");
            assert!(!l0::is_disabled(on), "{on:?}");
        }
        // Only a top-level line in the frontmatter counts.
        assert!(!l0::is_disabled("---\nx:\n  disabled: true\n---\n"));
        assert!(!l0::is_disabled("---\n---\ndisabled: true\n"));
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
