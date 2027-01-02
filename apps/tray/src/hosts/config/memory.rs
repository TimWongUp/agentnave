use super::json::{clean_json, json_fields, json_indent, json_set, line_indent};
use super::yaml::newline;
use crate::preferences::general::text;
use serde_json::{Value, json};
use std::path::{Component, Path, PathBuf};

fn expand_home(raw: &str, home: &Path) -> PathBuf {
    if let Some(rest) = raw.strip_prefix("~/").or_else(|| raw.strip_prefix("~\\")) {
        return home.join(rest);
    }
    PathBuf::from(raw)
}

fn clean_lexical(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for component in path.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                if out.parent().is_some() {
                    out.pop();
                }
            }
            other => out.push(other),
        }
    }
    out
}

fn normalize_path(path: &Path) -> Vec<String> {
    let full = if let Ok(real) = std::fs::canonicalize(path) {
        real
    } else {
        // Resolve the deepest existing physical prefix before collapsing lexical `..` on
        // missing tail segments, so symlinks like `/home/link/../memory` follow `link` first.
        let mut existing = path.to_path_buf();
        let mut tail: Vec<std::ffi::OsString> = Vec::new();
        while !existing.exists() {
            let Some(last) = existing.components().next_back() else {
                break;
            };
            match last {
                Component::Normal(part) => tail.push(part.to_os_string()),
                Component::ParentDir => tail.push(std::ffi::OsString::from("..")),
                Component::CurDir => {}
                Component::RootDir | Component::Prefix(_) => break,
            }
            if !existing.pop() {
                break;
            }
        }
        let mut base = std::fs::canonicalize(&existing).unwrap_or(existing);
        for part in tail.into_iter().rev() {
            base.push(part);
        }
        clean_lexical(&base)
    };
    let mut out = Vec::new();
    for comp in full.components() {
        match comp {
            Component::Prefix(prefix) => {
                let raw = prefix.as_os_str().to_string_lossy();
                let stripped = crate::bots::picker::strip_verbatim_prefix(&raw);
                out.push(stripped.to_lowercase());
            }
            Component::RootDir => out.push("/".to_owned()),
            Component::Normal(part) => {
                let s = part.to_string_lossy();
                // On macOS, canonicalizing existing ancestors preserves the volume's actual
                // case sensitivity (folding on case-insensitive APFS, keeping case distinct on
                // case-sensitive APFS), so we must not blindly lowercase components.
                out.push(if cfg!(windows) {
                    s.to_lowercase()
                } else {
                    s.into_owned()
                });
            }
            Component::CurDir | Component::ParentDir => {}
        }
    }
    out
}

fn same_path(entry: &str, target: &Path, home: &Path) -> bool {
    let candidate = expand_home(entry.trim(), home);
    if !candidate.is_absolute() {
        return false;
    }
    normalize_path(&candidate) == normalize_path(target)
}

fn covered_by(target: &Path, entries: &[String], home: &Path) -> bool {
    let norm_target = normalize_path(target);
    entries.iter().any(|entry| {
        let candidate = expand_home(entry.trim(), home);
        if !candidate.is_absolute() {
            return false;
        }
        norm_target.starts_with(&normalize_path(&candidate))
    })
}

#[cfg(all(test, windows))]
#[test]
fn path_matching_folds_case_and_normalizes_windows_prefixes() {
    let (dir, alias) = (r"\\?\C:\AgentNaveTest\Memory", r"C:\AgentNaveTest\memory");
    let home = Path::new(dir);
    assert!(same_path(alias, home, home));
    assert!(covered_by(&home.join("child"), &[alias.into()], home));
    assert!(!covered_by(
        &home.with_file_name("memory2"),
        &[alias.into()],
        home
    ));
}

#[cfg(all(test, target_os = "macos"))]
#[test]
fn path_matching_respects_volume_case_sensitivity_on_macos() {
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path();
    let target = home.join("Nonexistent/Data");
    let diff_case = home.join("Nonexistent/data");
    // Unresolved paths are never blindly case-folded, protecting case-sensitive APFS volumes.
    assert!(!same_path(&diff_case.display().to_string(), &target, home));
    assert!(!covered_by(
        &target.join("child"),
        &[diff_case.display().to_string()],
        home
    ));
}

#[cfg(all(test, unix))]
#[test]
fn path_matching_resolves_symlinks_before_collapsing_parent_dir() {
    use std::os::unix::fs::symlink;

    let dir = tempfile::tempdir().unwrap();
    let home = dir.path();
    let other_sub = home.join("other/sub");
    let other_memory = home.join("other/memory");
    let target = home.join("memory");
    std::fs::create_dir_all(&other_sub).unwrap();
    std::fs::create_dir_all(&other_memory).unwrap();
    std::fs::create_dir_all(&target).unwrap();
    symlink(&other_sub, home.join("link")).unwrap();

    let aliased = home.join("link/../memory").display().to_string();
    assert!(!same_path(&aliased, &target, home));
    assert!(!covered_by(&target, std::slice::from_ref(&aliased), home));
    assert!(same_path(&aliased, &other_memory, home));

    let missing_via_link = home.join("link/../missing").display().to_string();
    assert!(!same_path(&missing_via_link, &home.join("missing"), home));
    assert!(same_path(
        &missing_via_link,
        &home.join("other/missing"),
        home
    ));
}

/// Which entries a removal may take out: only the entries AgentNave itself added to a host's
/// file, so the user's own entries for the same folder stay (ADR-0153 forbids deleting unowned
/// entries by path).
#[derive(Clone, Copy)]
pub(in crate::hosts) enum Removable<'a> {
    Only(&'a [String]),
}

/// What one edit did to the list: the entry it added, if any, and the entries it removed.
#[derive(Debug, Default, PartialEq, Eq)]
pub(in crate::hosts) struct DirsChange {
    pub added: Option<String>,
    pub removed: Vec<String>,
}

fn compute_next_dirs(
    orig: &[String],
    add_root: Option<&Path>,
    remove_roots: &[PathBuf],
    removable: Removable<'_>,
    home: &Path,
) -> (Vec<String>, DirsChange) {
    let mut change = DirsChange::default();
    let mut next = Vec::with_capacity(orig.len() + 1);
    for entry in orig {
        let Removable::Only(owned) = removable;
        let allowed = owned.contains(entry);
        if allowed && remove_roots.iter().any(|rem| same_path(entry, rem, home)) {
            change.removed.push(entry.clone());
        } else {
            next.push(entry.clone());
        }
    }
    if let Some(root) = add_root
        && !covered_by(root, &next, home)
    {
        let entry = root.display().to_string();
        change.added = Some(entry.clone());
        next.push(entry);
    }
    (next, change)
}

pub(in crate::hosts) fn update_claude_memory_dirs(
    raw: &str,
    add_root: Option<&Path>,
    remove_roots: &[PathBuf],
    removable: Removable<'_>,
    home: &Path,
) -> Result<Option<(String, DirsChange)>, String> {
    if raw.trim().is_empty() && add_root.is_none() {
        return Ok(None);
    }
    let base = if raw.trim().is_empty() { "{}" } else { raw };
    let parsed: Value = serde_json::from_str(&clean_json(base)?).map_err(|_| {
        text(
            "parse_failed:Claude settings.json 的 JSON 格式有误，请先修复该文件后重试",
            "parse_failed:Fix the invalid JSON in Claude settings.json and try again",
        )
    })?;
    let top_fields = json_fields(base).map_err(|e| format!("parse_failed:{e}"))?;
    let root_obj = parsed.as_object().ok_or(text(
        "parse_failed:Claude settings.json 顶层必须为对象",
        "parse_failed:The top level of Claude settings.json must be an object",
    ))?;

    let (perm_obj, orig_dirs) = match root_obj.get("permissions") {
        None => (None, Vec::new()),
        Some(perm_val) => {
            let perm_map = perm_val.as_object().ok_or(text(
                "parse_failed:Claude settings.json 的 permissions 必须为对象",
                "parse_failed:permissions in Claude settings.json must be an object",
            ))?;
            if let Some(perm_field) = top_fields.iter().find(|f| f.0 == "permissions") {
                json_fields(&base[perm_field.1.clone()])
                    .map_err(|e| format!("parse_failed:{e}"))?;
            }
            let dirs = match perm_map.get("additionalDirectories") {
                None => Vec::new(),
                Some(Value::Array(items)) => {
                    let mut out = Vec::with_capacity(items.len());
                    for item in items {
                        let s = item.as_str().ok_or(
                            text(
                                "parse_failed:Claude settings.json 的 permissions.additionalDirectories 每项都必须为字符串",
                                "parse_failed:Each entry in permissions.additionalDirectories in Claude settings.json must be a string",
                            ),
                        )?;
                        out.push(s.to_owned());
                    }
                    out
                }
                Some(_) => {
                    return Err(
                        text(
                            "parse_failed:Claude settings.json 的 permissions.additionalDirectories 必须为数组",
                            "parse_failed:permissions.additionalDirectories in Claude settings.json must be an array",
                        )
                            .into(),
                    );
                }
            };
            (Some(perm_map), dirs)
        }
    };

    let (next_dirs, change) =
        compute_next_dirs(&orig_dirs, add_root, remove_roots, removable, home);
    if next_dirs == orig_dirs {
        return Ok(None);
    }

    let eol = newline(base);
    let step = json_indent(base);
    let mut rendered = if next_dirs.is_empty() {
        if let Some(perm_map) = perm_obj
            && let Some(perm_field) = top_fields.iter().find(|f| f.0 == "permissions")
        {
            if perm_map.len() == 1 && perm_map.contains_key("additionalDirectories") {
                json_set(base, "permissions", None, "", step, eol)
                    .map_err(|e| format!("write_failed:{e}"))?
            } else {
                let indent = line_indent(base, perm_field.2.start).unwrap_or("");
                let changed = json_set(
                    &base[perm_field.1.clone()],
                    "additionalDirectories",
                    None,
                    indent,
                    step,
                    eol,
                )
                .map_err(|e| format!("write_failed:{e}"))?;
                let mut out = base.to_owned();
                out.replace_range(perm_field.1.clone(), &changed);
                out
            }
        } else {
            return Ok(None);
        }
    } else {
        let new_arr = Value::Array(next_dirs.into_iter().map(Value::String).collect());
        if let Some(perm_field) = top_fields.iter().find(|f| f.0 == "permissions") {
            let indent = line_indent(base, perm_field.2.start).unwrap_or("");
            let changed = json_set(
                &base[perm_field.1.clone()],
                "additionalDirectories",
                Some(&new_arr),
                indent,
                step,
                eol,
            )
            .map_err(|e| format!("write_failed:{e}"))?;
            let mut out = base.to_owned();
            out.replace_range(perm_field.1.clone(), &changed);
            out
        } else {
            json_set(
                base,
                "permissions",
                Some(&json!({ "additionalDirectories": new_arr })),
                "",
                step,
                eol,
            )
            .map_err(|e| format!("write_failed:{e}"))?
        }
    };

    if !rendered.is_empty() && !rendered.ends_with('\n') {
        rendered.push_str(eol);
    }
    let after: Value = serde_json::from_str(&clean_json(&rendered)?).map_err(|_| {
        text(
            "write_failed:Claude settings.json 写后校验失败",
            "write_failed:Failed to verify Claude settings.json after saving",
        )
    })?;
    let mut expected = parsed;
    if let Some(perms) = expected
        .get_mut("permissions")
        .and_then(Value::as_object_mut)
    {
        perms.remove("additionalDirectories");
        if perms.is_empty() {
            expected.as_object_mut().unwrap().remove("permissions");
        }
    }
    let mut actual_rest = after;
    if let Some(perms) = actual_rest
        .get_mut("permissions")
        .and_then(Value::as_object_mut)
    {
        perms.remove("additionalDirectories");
        if perms.is_empty() {
            actual_rest.as_object_mut().unwrap().remove("permissions");
        }
    }
    if actual_rest != expected {
        return Err(text(
            "write_failed:Claude settings.json 写后校验发现其他字段变化",
            "write_failed:Other fields in Claude settings.json changed during the write",
        )
        .into());
    }
    Ok(Some((rendered, change)))
}

pub(in crate::hosts) fn update_codex_memory_roots(
    raw: &str,
    add_root: Option<&Path>,
    remove_roots: &[PathBuf],
    removable: Removable<'_>,
    home: &Path,
) -> Result<Option<(String, DirsChange)>, String> {
    if raw.trim().is_empty() && add_root.is_none() {
        return Ok(None);
    }
    let mut doc: toml_edit::DocumentMut = raw.parse().map_err(|_| {
        text(
            "parse_failed:Codex config.toml 的 TOML 格式有误，请先修复该文件后重试",
            "parse_failed:Fix the invalid TOML in Codex config.toml and try again",
        )
    })?;
    let before_table: toml::Table = toml::from_str(raw).map_err(|_| {
        text(
            "parse_failed:Codex config.toml 的 TOML 格式有误，请先修复该文件后重试",
            "parse_failed:Fix the invalid TOML in Codex config.toml and try again",
        )
    })?;

    let full_access =
        doc.get("sandbox_mode").and_then(|v| v.as_str()) == Some("danger-full-access");
    let effective_add = (!full_access).then_some(add_root).flatten();

    let orig_roots = match doc.get("sandbox_workspace_write") {
        None => Vec::new(),
        Some(item) => {
            let table = item.as_table_like().ok_or(text(
                "parse_failed:Codex config.toml 的 sandbox_workspace_write 必须为表",
                "parse_failed:sandbox_workspace_write in Codex config.toml must be a table",
            ))?;
            match table.get("writable_roots") {
                None => Vec::new(),
                Some(roots_item) => {
                    let arr = roots_item
                        .as_value()
                        .and_then(|v| v.as_array())
                        .ok_or(
                            text(
                                "parse_failed:Codex config.toml 的 sandbox_workspace_write.writable_roots 必须为数组",
                                "parse_failed:sandbox_workspace_write.writable_roots in Codex config.toml must be an array",
                            ),
                        )?;
                    let mut out = Vec::with_capacity(arr.len());
                    for entry in arr {
                        let s = entry.as_str().ok_or(
                            text(
                                "parse_failed:Codex config.toml 的 writable_roots 每项都必须为字符串",
                                "parse_failed:Each entry in writable_roots in Codex config.toml must be a string",
                            ),
                        )?;
                        out.push(s.to_owned());
                    }
                    out
                }
            }
        }
    };

    let (next_roots, change) =
        compute_next_dirs(&orig_roots, effective_add, remove_roots, removable, home);
    if next_roots == orig_roots {
        return Ok(None);
    }

    if next_roots.is_empty() {
        if let Some(table) = doc
            .get_mut("sandbox_workspace_write")
            .and_then(|v| v.as_table_like_mut())
        {
            table.remove("writable_roots");
            if table.is_empty() {
                doc.remove("sandbox_workspace_write");
            }
        }
    } else {
        if doc.get("sandbox_workspace_write").is_none() {
            let mut tbl = toml_edit::Table::new();
            tbl.set_implicit(false);
            doc["sandbox_workspace_write"] = toml_edit::Item::Table(tbl);
        }
        let mut arr = toml_edit::Array::new();
        for root in &next_roots {
            arr.push(root.as_str());
        }
        doc["sandbox_workspace_write"]["writable_roots"] = toml_edit::value(arr);
    }

    let eol = newline(raw);
    let mut rendered = doc.to_string().replace("\r\n", "\n").replace('\n', eol);
    if !rendered.is_empty() && !rendered.ends_with('\n') {
        rendered.push_str(eol);
    }
    let after_table: toml::Table = toml::from_str(&rendered).map_err(|_| {
        text(
            "write_failed:Codex config.toml 写后校验失败",
            "write_failed:Failed to verify Codex config.toml after saving",
        )
    })?;
    let mut expected_rest = before_table;
    if let Some(tbl) = expected_rest
        .get_mut("sandbox_workspace_write")
        .and_then(toml::Value::as_table_mut)
    {
        tbl.remove("writable_roots");
        if tbl.is_empty() {
            expected_rest.remove("sandbox_workspace_write");
        }
    }
    let mut actual_rest = after_table;
    if let Some(tbl) = actual_rest
        .get_mut("sandbox_workspace_write")
        .and_then(toml::Value::as_table_mut)
    {
        tbl.remove("writable_roots");
        if tbl.is_empty() {
            actual_rest.remove("sandbox_workspace_write");
        }
    }
    if actual_rest != expected_rest {
        return Err(text(
            "write_failed:Codex config.toml 写后校验发现其他字段变化",
            "write_failed:Other fields in Codex config.toml changed during the write",
        )
        .into());
    }
    Ok(Some((rendered, change)))
}
