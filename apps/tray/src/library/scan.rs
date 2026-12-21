//! Skill folder scanning and the names of the MCP servers the CLIs already have (ADR-0162).

use super::{LibraryFile, root_key, slug_id};
use crate::bots::{self, BotSkillRef};
use crate::hosts::DefaultHostServers;
use serde_json::{Value, json};
use std::collections::{BTreeSet, HashSet};
use std::fs;
use std::io::Read;
use std::path::Path;

const MAX_SCAN_DEPTH: usize = 4;
const MAX_SCAN_SKILLS: usize = 256;
const MAX_FRONTMATTER_BYTES: u64 = 8192;

pub(crate) fn parse_skill_frontmatter(text: &str) -> (Option<String>, Option<String>) {
    let trimmed = text.trim_start_matches('\u{feff}');
    let Some(rest) = trimmed
        .strip_prefix("---\r\n")
        .or_else(|| trimmed.strip_prefix("---\n"))
    else {
        return (None, None);
    };
    let mut name = None;
    let mut description = None;
    let mut lines = rest.lines().peekable();
    while let Some(line) = lines.next() {
        let bare = line.trim_end_matches('\r');
        if bare == "---" || bare == "..." {
            break;
        }
        if bare.starts_with([' ', '\t']) {
            continue;
        }
        let Some((key, raw_val)) = bare.split_once(':') else {
            continue;
        };
        let mut value = raw_val
            .trim()
            .trim_matches(['\'', '"'])
            .replace(['\r', '\n'], " ");
        // A block scalar (`description: |` or `>`) is the indented lines under it.
        if matches!(value.as_str(), "|" | ">" | "|-" | ">-" | "|+" | ">+") {
            let mut parts = Vec::new();
            while let Some(next) = lines.peek() {
                let next = next.trim_end_matches('\r');
                if !next.is_empty() && !next.starts_with([' ', '\t']) {
                    break;
                }
                if !next.trim().is_empty() {
                    parts.push(next.trim().to_owned());
                }
                lines.next();
            }
            value = parts.join(" ");
        }
        if value.is_empty() {
            continue;
        }
        match key.trim() {
            "name" if name.is_none() => name = Some(value.chars().take(120).collect()),
            "description" if description.is_none() => {
                description = Some(value.chars().take(500).collect())
            }
            _ => {}
        }
    }
    (name, description)
}

pub(crate) fn read_bounded_utf8(path: &Path) -> Option<String> {
    let file = fs::File::open(path).ok()?;
    let mut buf = Vec::new();
    file.take(MAX_FRONTMATTER_BYTES)
        .read_to_end(&mut buf)
        .ok()?;
    Some(String::from_utf8_lossy(&buf).into_owned())
}

pub(crate) fn scan_skill_folder(base_root: &Path, library: &LibraryFile) -> Vec<Value> {
    let base_root_str = bots::skills::clean_root_string(&bots::picker::strip_verbatim_prefix(
        &base_root.display().to_string(),
    ));
    let base_key = root_key(&base_root_str);
    let existing_paths: HashSet<(String, String)> = library
        .skills
        .iter()
        .map(|skill| (root_key(&skill.root), skill.path.clone()))
        .collect();
    let mut used_ids: HashSet<String> = library.skills.iter().map(|s| s.id.clone()).collect();
    let mut found = Vec::new();
    walk_skill_dir(
        base_root,
        base_root,
        &base_root_str,
        &base_key,
        0,
        &existing_paths,
        &mut used_ids,
        &mut found,
    );
    found
}

#[allow(clippy::too_many_arguments)]
fn walk_skill_dir(
    base_root: &Path,
    dir: &Path,
    base_root_str: &str,
    base_key: &str,
    depth: usize,
    existing_paths: &HashSet<(String, String)>,
    used_ids: &mut HashSet<String>,
    found: &mut Vec<Value>,
) {
    if depth > MAX_SCAN_DEPTH || found.len() >= MAX_SCAN_SKILLS {
        return;
    }
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    let mut items: Vec<_> = entries.flatten().collect();
    items.sort_by_key(|e| e.file_name());
    for entry in items {
        if found.len() >= MAX_SCAN_SKILLS {
            break;
        }
        let path = entry.path();
        let file_name = entry.file_name().to_string_lossy().into_owned();
        if file_name == ".git" || file_name == "node_modules" || file_name.starts_with('.') {
            continue;
        }
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if meta.file_type().is_symlink() {
            continue;
        }
        if meta.is_dir() {
            walk_skill_dir(
                base_root,
                &path,
                base_root_str,
                base_key,
                depth + 1,
                existing_paths,
                used_ids,
                found,
            );
            continue;
        }
        if file_name != bots::skills::SKILL_FILENAME || !meta.is_file() {
            continue;
        }
        let Ok(rel) = path.strip_prefix(base_root) else {
            continue;
        };
        let rel_parts: Vec<String> = rel
            .components()
            .filter_map(|c| match c {
                std::path::Component::Normal(part) => Some(part.to_string_lossy().into_owned()),
                _ => None,
            })
            .collect();
        if rel_parts.is_empty() {
            continue;
        }
        let rel_path = rel_parts.join("/");
        let skill_ref = BotSkillRef {
            root: base_root_str.to_owned(),
            path: rel_path.clone(),
        };
        let status = bots::skills::inspect_skill(&skill_ref);
        if !status.ok {
            continue;
        }
        let text = read_bounded_utf8(&path).unwrap_or_default();
        let (fm_name, fm_desc) = parse_skill_frontmatter(&text);
        let dir_fallback = path
            .parent()
            .and_then(Path::file_name)
            .map(|n| n.to_string_lossy().into_owned())
            .filter(|s| !s.trim().is_empty())
            .unwrap_or_else(|| "skill".to_owned());
        let name = fm_name.unwrap_or_else(|| dir_fallback.clone());
        let seed = slug_id(&dir_fallback).unwrap_or_else(|| {
            slug_id(&name).unwrap_or_else(|| format!("skill-{}", found.len() + 1))
        });
        let suggested_id = next_free_id(&seed, used_ids);
        used_ids.insert(suggested_id.clone());
        let already = existing_paths.contains(&(base_key.to_owned(), rel_path.clone()));
        found.push(json!({
            "suggested_id": suggested_id,
            "name": name,
            "description": fm_desc.unwrap_or_default(),
            "root": base_root_str,
            "path": rel_path,
            "already_in_library": already,
        }));
    }
}

fn next_free_id(base: &str, taken: &HashSet<String>) -> String {
    if !taken.contains(base) && !super::RESERVED_MCP_IDS.contains(&base) {
        return base.to_owned();
    }
    let prefix: String = base.chars().take(58).collect();
    for n in 2..=9999 {
        let candidate = format!("{prefix}-{n}");
        if !taken.contains(&candidate) && !super::RESERVED_MCP_IDS.contains(&candidate.as_str()) {
            return candidate;
        }
    }
    format!("{prefix}-x")
}

/// Names of the MCP servers the default CLI configs already have (lowercase).
pub(crate) fn native_mcp_names(hosts: &[DefaultHostServers]) -> Vec<String> {
    let mut names = BTreeSet::new();
    for host in hosts {
        for (raw_name, _) in &host.servers {
            let trimmed = raw_name.trim();
            if !trimmed.is_empty()
                && !super::RESERVED_MCP_IDS.contains(&trimmed.to_ascii_lowercase().as_str())
            {
                names.insert(trimmed.to_ascii_lowercase());
            }
        }
    }
    names.into_iter().collect()
}
