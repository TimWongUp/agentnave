//! The tray's page list for general memory: add an on-demand page, edit an on-demand page's
//! `description`, delete an empty one. Resident pages are listed read-only. Renames are not
//! offered. Callers hold `sync_lock`.

use super::l0::{self, FIXED_FILES};
use crate::bots::store::{plain_dir, plain_file};
use serde_json::{Value, json};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};

const MAX_NAME_CHARS: usize = 64;
const MAX_DESCRIPTION_CHARS: usize = 200;

/// Every page the tray shows: resident pages first (read-only), then the on-demand index.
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
            json!({"name": name, "description": description, "fixed": true, "deletable": false}),
        );
    }
    for (name, description) in l0::collect_index(root) {
        let deletable = delete_problem(root, &name).is_none();
        pages.push(json!({"name": name, "description": description, "fixed": false, "deletable": deletable}));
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
    let path = on_demand_page(root, name)?;
    let text = fs::read_to_string(&path).map_err(|error| format!("无法读取 {name}：{error}"))?;
    let next = with_description(&text, &description);
    if next == text {
        return Ok(());
    }
    // The dream service and Obsidian write without our lock: never replace a newer body.
    if fs::read_to_string(&path).ok().as_deref() != Some(text.as_str()) {
        return Err(format!("{name} 刚被修改，请重试"));
    }
    l0::write_bytes_atomic(&path, next.as_bytes())
}

/// Delete an on-demand page that holds nothing but frontmatter and has no subpage folder. The
/// page is parked under a hidden name and checked again there, so a write that lands meanwhile
/// is never deleted with it.
pub(crate) fn delete(root: &Path, name: &str) -> Result<(), String> {
    if let Some(problem) = delete_problem(root, name) {
        return Err(problem);
    }
    let path = root.join(name);
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |since| since.as_nanos());
    let parked = root.join(format!(".{name}.{stamp}.deleting"));
    // `rename` replaces an existing target on Unix: never park over an earlier leftover.
    if fs::symlink_metadata(&parked).is_ok() {
        return Err(format!("无法删除 {name}：暂存名已被占用，请重试"));
    }
    fs::rename(&path, &parked).map_err(|error| format!("无法删除 {name}：{error}"))?;
    if is_empty_page(&parked) {
        return fs::remove_file(&parked).map_err(|error| format!("无法删除 {name}：{error}"));
    }
    if fs::symlink_metadata(&path).is_err() && fs::rename(&parked, &path).is_ok() {
        return Err(format!("{name} 刚写入了内容，未删除"));
    }
    Err(format!(
        "{name} 刚写入了内容，未删除；原文件暂存为 {}",
        parked.display()
    ))
}

fn delete_problem(root: &Path, name: &str) -> Option<String> {
    let path = match on_demand_page(root, name) {
        Ok(path) => path,
        Err(error) => return Some(error),
    };
    if !is_empty_page(&path) {
        return Some("页面还有内容，不能删除".into());
    }
    let stem = &name[..name.len() - ".md".len()];
    if fs::symlink_metadata(root.join(stem)).is_ok() {
        return Some("页面有子页目录，不能删除".into());
    }
    // With no on-demand page left, the next start would seed the default pages again.
    if l0::collect_index(root).len() <= 1 {
        return Some("至少保留一个按需页".into());
    }
    None
}

fn is_empty_page(path: &Path) -> bool {
    fs::read_to_string(path).is_ok_and(|text| {
        l0::strip_frontmatter_and_description(&text)
            .1
            .trim()
            .is_empty()
    })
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
    fn only_empty_on_demand_pages_without_subpages_can_be_deleted() {
        let dir = root_with(&[
            ("profile.md", "---\ndescription: 身份\n---\n"),
            ("empty.md", "---\ndescription: 空\n---\n\n"),
            ("full.md", "---\ndescription: 有内容\n---\n- 一条\n"),
            ("parent.md", "---\ndescription: 有子页\n---\n"),
        ]);
        let root = dir.path();
        fs::create_dir(root.join("parent")).unwrap();
        let listed = list(root);
        let row = |name: &str| listed.iter().find(|p| p["name"] == name).unwrap().clone();
        assert_eq!(row("profile.md")["fixed"], true);
        assert_eq!(row("profile.md")["deletable"], false);
        assert_eq!(row("empty.md")["deletable"], true);
        assert_eq!(row("full.md")["deletable"], false);
        assert_eq!(row("parent.md")["deletable"], false);

        assert!(delete(root, "profile.md").is_err());
        assert!(delete(root, "full.md").is_err());
        assert!(delete(root, "parent.md").is_err());
        delete(root, "empty.md").unwrap();
        assert!(!root.join("empty.md").exists());
        assert!(
            fs::read_dir(root)
                .unwrap()
                .flatten()
                .all(|item| !item.file_name().to_string_lossy().ends_with(".deleting"))
        );
        assert!(root.join("full.md").exists());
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

    #[test]
    fn the_last_on_demand_page_is_kept_so_defaults_are_not_seeded_again() {
        let dir = root_with(&[("profile.md", "---\n---\n"), ("only.md", "---\n---\n")]);
        assert_eq!(
            delete(dir.path(), "only.md").unwrap_err(),
            "至少保留一个按需页"
        );
        assert!(dir.path().join("only.md").exists());
    }
}
