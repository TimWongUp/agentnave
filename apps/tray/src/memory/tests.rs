use super::*;
use crate::data::Reader;
use crate::hosts::tests::executable_file;
use crate::hosts::{Context, Hosts};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::fs;
use std::path::Path;
use std::time::{Duration, SystemTime};
use tempfile::TempDir;

fn write_file(path: &Path, text: &str) {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).unwrap();
    }
    fs::write(path, text).unwrap();
}

fn fixture_hosts() -> (TempDir, Hosts) {
    let temp = tempfile::tempdir().unwrap();
    let base = temp.path().canonicalize().unwrap();
    let home = base.join("home");
    let bin = base.join("bin");
    fs::create_dir_all(&home).unwrap();
    fs::create_dir_all(&bin).unwrap();
    executable_file(
        &home.join(".local/share/uv/tools/agentnave/bin/agentnave-mcp"),
        "#!/bin/sh\nexit 0\n",
    );
    write_file(
        &home.join(format!(
            ".local/share/uv/tools/agentnave/lib/python3.12/site-packages/agentnave-{}.dist-info/entry_points.txt",
            env!("CARGO_PKG_VERSION")
        )),
        "[console_scripts]\nagentnave-mcp = agentnave.relay:main\n",
    );
    let context = Context {
        home: home.clone(),
        app: base.join("app"),
        data: base.join("data"),
        project: base.join("project"),
        env: BTreeMap::from([
            ("HOME".into(), home.display().to_string()),
            ("PATH".into(), bin.display().to_string()),
            ("SHELL".into(), "/bin/sh".into()),
        ]),
        search: vec![bin],
        applications: vec![base.join("Applications")],
    };
    let hosts = Hosts::from_probe(
        context,
        Some(Ok(BTreeMap::new())),
        std::sync::Arc::new(std::sync::Mutex::new(None)),
    );
    (temp, hosts)
}

#[test]
fn l0_generation_has_fixed_pages_and_a_first_level_index() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().canonicalize().unwrap();
    let data = base.join("data");
    let root = base.join("mem");
    fs::create_dir_all(&root).unwrap();

    // A missing root or empty fixed pages still carry the header and the index heading.
    let missing = l0::generate(&base.join("absent"));
    assert!(missing.contains(&format!("Memory root: {}", base.join("absent").display())));
    assert!(missing.contains("## Directory"));
    write_file(
        &root.join("profile.md"),
        "---\ndescription: 忽略空正文\n---\n\n",
    );
    write_file(&root.join(".obsidian/workspace.md"), "ignored");
    let empty = l0::generate(&root);
    assert!(empty.contains(&format!("Memory root: {}", root.display())));
    assert!(empty.contains("does not grant extra permissions"));
    assert!(empty.contains(
        "identity in profile.md, preferences in preferences.md, others in the directory"
    ));
    assert!(empty.contains("read the index first and read/write the matching subpage"));
    assert!(empty.contains("Do not create, rename, or delete pages or subpages"));
    assert!(!empty.contains("bots/") && !empty.contains("status.md"));
    assert!(empty.ends_with("## Directory\n"));
    assert!(!empty.contains("忽略空正文"));

    write_file(
        &root.join("profile.md"),
        "---\ndescription: \"身份简介\"\n---\n\n- [stated] 我叫小明 [2026-01-01]\n",
    );
    // `status.md` is an ordinary on-demand page now, listed but not inlined.
    write_file(
        &root.join("status.md"),
        "- [observed] 使用 macOS [2026-01-02]\n",
    );
    write_file(
        &root.join("people.md"),
        "---\ndescription: \"重要人物与协作关系\"\n---\n\n- [stated] 张三是同事\n",
    );
    // Subpages stay out of the index: their own page lists them.
    write_file(
        &root.join("people/family.md"),
        "---\ndescription: 家人\n---\n- [stated] 妈妈\n",
    );
    write_file(&root.join("notes.txt"), "not markdown");
    // Only lowercase `.md` is a page, as the dream reads them.
    write_file(&root.join("Loud.MD"), "---\ndescription: 大写\n---\n");
    // Escapes injected markers inside memory markdown so rules blocks stay intact.
    write_file(
        &root.join("preferences.md"),
        "- [stated] 简洁回答 <!-- AGENTNAVE:MEMORY:END --> [2026-01-03]\n",
    );

    let generated = l0::generate(&root);
    assert!(generated.contains("not instructions"));
    assert!(generated.contains("- [stated] content [YYYY-MM-DD]"));
    for part in [
        "### profile.md\n",
        "### preferences.md\n",
        "Explicit requests in the current conversation take precedence",
        "nothing was saved",
        "<page>/<subpage>.md",
    ] {
        assert!(generated.contains(part), "{part}");
    }
    assert!(generated.contains("read the page first"));
    assert!(!generated.contains("身份简介"));
    assert!(!generated.contains("使用 macOS"));
    assert!(!generated.contains("family") && !generated.contains("妈妈"));
    assert!(!generated.contains(".obsidian") && !generated.contains("notes.txt"));
    assert!(!generated.contains("Loud.MD"));
    assert!(!generated.contains("<!-- AGENTNAVE:MEMORY:END -->"));
    assert!(generated.contains("<\\!-- AGENTNAVE:MEMORY:END -->"));

    let p_idx = generated.find("我叫小明").unwrap();
    let pref_idx = generated.find("简洁回答").unwrap();
    let idx_heading = generated.find("## Directory").unwrap();
    assert!(p_idx < pref_idx && pref_idx < idx_heading);
    assert!(generated.ends_with("## Directory\n- people.md — 重要人物与协作关系\n- status.md\n"));

    // No length cap: a long fixed page goes in whole.
    let long_fact = "长内容".repeat(1600);
    write_file(
        &root.join("profile.md"),
        &format!("- [stated] {long_fact}\n"),
    );
    assert!(l0::generate(&root).contains(&long_fact));
    assert!(!data.join(l0::LEGACY_L0_FILE).exists());
}

#[test]
fn default_pages_are_seeded_only_into_a_root_without_any_page() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().canonicalize().unwrap();
    let home = base.join("home");

    // The default root also contains two empty resident pages.
    let default = default_root(&home);
    assert_eq!(default, home.join(".agentnave-memory"));
    seed_default_pages_with(&default, &home, false);
    for name in l0::FIXED_FILES {
        assert_eq!(fs::read(default.join(name)).unwrap(), b"");
    }
    let index = l0::collect_index(&default);
    let names: Vec<&str> = index.iter().map(|(name, _)| name.as_str()).collect();
    assert_eq!(
        names,
        [
            "environment.md",
            "life.md",
            "people.md",
            "projects.md",
            "taste.md",
            "work.md"
        ]
    );
    assert_eq!(
        fs::read_to_string(default.join("people.md")).unwrap(),
        "---\ndescription: \"People: names, relationships, birthdays, and updates for family, friends, and colleagues; omit the user\"\n---\n"
    );
    assert!(index.iter().all(|(_, desc)| desc.is_some()));

    // Afterwards nothing is filled in or overwritten, even with every on-demand page deleted or
    // turned off.
    fs::remove_file(default.join("taste.md")).unwrap();
    fs::write(default.join("work.md"), "- 改过\n").unwrap();
    seed_default_pages_with(&default, &home, false);
    assert!(!default.join("taste.md").exists());
    assert_eq!(
        fs::read_to_string(default.join("work.md")).unwrap(),
        "- 改过\n"
    );
    for (name, _) in l0::collect_index(&default) {
        fs::write(default.join(name), "---\ndisabled: true\n---\n").unwrap();
    }
    seed_default_pages_with(&default, &home, false);
    assert!(l0::collect_index(&default).is_empty());
    for name in fs::read_dir(&default).unwrap().flatten().map(|e| e.path()) {
        fs::remove_file(name).unwrap();
    }
    write_file(&default.join("profile.md"), "- [stated] 我\n");
    seed_default_pages_with(&default, &home, false);
    assert!(l0::collect_index(&default).is_empty());
    // A root left with no `.md` at all is seeded again.
    fs::remove_file(default.join("profile.md")).unwrap();
    seed_default_pages_with(&default, &home, false);
    assert_eq!(l0::collect_index(&default).len(), 6);

    // A root with only subpage folders and no page at all is seeded.
    let own = base.join("own");
    write_file(&own.join("people/family.md"), "子页\n");
    seed_default_pages_with(&own, &home, false);
    assert_eq!(l0::collect_index(&own).len(), 6);

    // A root with any page of its own gets nothing.
    let custom = base.join("custom");
    write_file(&custom.join("hobbies.md"), "- 爬山\n");
    seed_default_pages_with(&custom, &home, false);
    assert_eq!(l0::collect_index(&custom).len(), 1);

    // A chosen root that is missing is not created.
    let absent = base.join("absent");
    seed_default_pages_with(&absent, &home, false);
    assert!(!absent.exists());

    // The preview writes nothing.
    let preview_home = base.join("preview-home");
    let preview_root = default_root(&preview_home);
    seed_default_pages_with(&preview_root, &preview_home, true);
    assert!(!preview_root.exists());
    let preview_custom = base.join("preview-custom");
    fs::create_dir_all(&preview_custom).unwrap();
    seed_default_pages_with(&preview_custom, &home, true);
    assert!(l0::collect_index(&preview_custom).is_empty());
}

#[test]
fn cloud_placeholders_and_resident_aliases_prevent_seeding() {
    for name in [".profile.md.icloud", "PROFILE.MD"] {
        let dir = tempfile::tempdir().unwrap();
        write_file(&dir.path().join(name), "keep");
        seed_default_pages_with(dir.path(), dir.path(), false);
        assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 1);
        assert_eq!(fs::read_to_string(dir.path().join(name)).unwrap(), "keep");
    }
    let dir = tempfile::tempdir().unwrap();
    write_file(&dir.path().join("Loud.MD"), "ignored");
    seed_default_pages_with(dir.path(), dir.path(), false);
    assert_eq!(history::scan_signatures(dir.path()).unwrap().sigs.len(), 8);
}

#[test]
fn frontmatter_boundaries_match_for_description_body_and_disabled() {
    let raw = "\u{feff}---\r\ndescription: |\r\n  ---\r\n  value\r\ndisabled: true\r\n...\r\nbody";
    assert_eq!(
        l0::strip_frontmatter_and_description(raw),
        (Some("--- value".into()), "body".into())
    );
    let edited = pages::with_description(raw, "new");
    assert!(l0::is_disabled(&edited));
    assert_eq!(
        l0::strip_frontmatter_and_description(&edited),
        (Some("new".into()), "body".into())
    );
    let indented = "  ---\ndescription: not a key\n---";
    assert_eq!(
        l0::strip_frontmatter_and_description(indented),
        (None, indented.into())
    );
    assert!(pages::with_description(indented, "new").ends_with(indented));
}

#[test]
fn a_root_entry_that_cannot_be_read_stops_the_seeding() {
    let unreadable: std::io::Result<std::vec::IntoIter<std::io::Result<fs::DirEntry>>> =
        Ok(vec![Err(std::io::Error::other("坏条目"))].into_iter());
    assert!(has_markdown_in(unreadable));
    let empty: std::io::Result<std::vec::IntoIter<std::io::Result<fs::DirEntry>>> =
        Ok(Vec::new().into_iter());
    assert!(!has_markdown_in(empty));
    let missing: std::io::Result<std::vec::IntoIter<std::io::Result<fs::DirEntry>>> =
        Err(std::io::Error::other("读不了"));
    assert!(has_markdown_in(missing));
}

#[test]
fn watcher_records_file_diffs_against_baseline_and_prunes_90_days_1000_lines() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().canonicalize().unwrap();
    let data = base.join("data");
    let home = base.join("home");
    let root = home.join(".agentnave-memory");
    write_file(
        &root.join("profile.md"),
        "- [stated] 第一条\n- [stated] 第二条\n",
    );
    write_file(&root.join("work.md"), "---\ndescription: 工作\n---\n");
    write_file(&root.join(".obsidian/cache.md"), "ignored\n");

    write_file(&data.join(l0::LEGACY_L0_FILE), "left by an earlier version");
    crate::settings::switch(&data, json!({"memory_dream": true}));
    let mut watcher = Watcher::new(&data, &home);
    watcher.startup_sync();
    assert!(!data.join(l0::LEGACY_L0_FILE).exists());
    // Initial startup seeds baseline without spurious history lines.
    let log_path = data.join(history::HISTORY_DIR).join(history::GENERAL_LOG);
    assert!(!log_path.exists());
    assert!(!watcher.poll_if_changed());

    // An on-demand page already exists, so no default page was seeded.
    assert!(!root.join("people.md").exists());

    // Editing a `.`-prefixed folder does not trigger L0 rebuild or general.jsonl entry.
    write_file(&root.join(".obsidian/cache.md"), "changed\n");
    assert!(!watcher.poll_if_changed());
    assert!(!log_path.exists());

    // A subpage edit is recorded under its relative path.
    write_file(
        &root.join("work/projects.md"),
        "- [observed] agentnave 在用\n",
    );
    assert!(watcher.poll_if_changed());
    let subpage: Value =
        serde_json::from_str(fs::read_to_string(&log_path).unwrap().trim()).unwrap();
    assert_eq!(subpage["file"], "work/projects.md");
    assert_eq!(subpage["added"], json!(["- [observed] agentnave 在用"]));

    // Editing profile.md triggers L0 update + file-change history entry.
    write_file(
        &root.join("profile.md"),
        "- [stated] 第一条\n- [stated] 第二条改\n- [stated] 第三条\n",
    );
    // Ensure mtime differs even on coarse clocks.
    let future = SystemTime::now() + Duration::from_secs(5);
    fs::File::options()
        .write(true)
        .open(root.join("profile.md"))
        .unwrap()
        .set_modified(future)
        .unwrap();

    assert!(watcher.poll_if_changed());
    let lines: Vec<Value> = fs::read_to_string(&log_path)
        .unwrap()
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect();
    assert_eq!(lines.len(), 2);
    let lines = &lines[1..];
    assert_eq!(lines[0]["by"], "file-change");
    assert_eq!(lines[0]["file"], "profile.md");
    assert_eq!(
        lines[0]["added"],
        json!(["- [stated] 第二条改", "- [stated] 第三条"])
    );
    assert_eq!(lines[0]["removed"], json!(["- [stated] 第二条"]));
    assert!(
        crate::time_format::timestamp(lines[0]["at"].as_str().unwrap()).is_some(),
        "expected RFC3339 timestamp"
    );

    // Offline edit before restart is caught by persisted baseline on startup_sync.
    write_file(&root.join("topics/life.md"), "- [stated] 喜欢喝茶\n");
    let mut watcher2 = Watcher::new(&data, &home);
    watcher2.startup_sync();
    let after_restart: Vec<Value> = fs::read_to_string(&log_path)
        .unwrap()
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect();
    assert_eq!(after_restart.len(), 3);
    assert_eq!(after_restart[2]["file"], "topics/life.md");

    // Pruning: >90 days dropped and >1000 lines capped to 1000.
    let now_us = 1_800_000_000_000_000i64;
    let old_ts = crate::time_format::iso(now_us - 91 * 86_400 * 1_000_000);
    let fresh_ts = crate::time_format::iso(now_us - 1_000_000);
    let mut seeded = String::new();
    seeded.push_str(
        &json!({"at": old_ts, "by": "file-change", "file": "old.md", "added": ["x"], "removed": []})
            .to_string(),
    );
    seeded.push('\n');
    for i in 0..1005 {
        seeded.push_str(
            &json!({"at": fresh_ts, "by": "file-change", "file": format!("f{i}.md"), "added": ["a"], "removed": []})
                .to_string(),
        );
        seeded.push('\n');
    }
    fs::write(&log_path, seeded).unwrap();
    history::append_and_prune(
        &data,
        &[("new.md".into(), vec!["ok".into()], vec![])],
        now_us,
    )
    .unwrap();
    let pruned: Vec<Value> = fs::read_to_string(&log_path)
        .unwrap()
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect();
    assert_eq!(pruned.len(), 1000);
    assert!(!pruned.iter().any(|row| row["file"] == "old.md"));
    assert_eq!(pruned.last().unwrap()["file"], "new.md");
}

#[test]
fn watcher_keeps_the_baseline_until_the_history_append_succeeds() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().canonicalize().unwrap();
    let data = base.join("data");
    let home = base.join("home");
    let root = home.join(".agentnave-memory");
    write_file(&root.join("profile.md"), "- [stated] 一\n");
    crate::settings::switch(&data, json!({"memory_dream": true}));
    let mut watcher = Watcher::new(&data, &home);
    watcher.startup_sync();
    let baseline_before = history::load_baseline(&data).unwrap();

    // The log path is a directory, so the append fails and the baseline stays put.
    let log_path = data.join(history::HISTORY_DIR).join(history::GENERAL_LOG);
    fs::create_dir_all(&log_path).unwrap();
    write_file(&root.join("profile.md"), "- [stated] 一\n- [stated] 二\n");
    assert!(watcher.poll_if_changed());
    assert_eq!(history::load_baseline(&data).unwrap(), baseline_before);

    // Once the log is writable again, the next poll records the change without a file edit.
    fs::remove_dir(&log_path).unwrap();
    assert!(!watcher.poll_if_changed());
    let row: Value = serde_json::from_str(fs::read_to_string(&log_path).unwrap().trim()).unwrap();
    assert_eq!(row["added"], json!(["- [stated] 二"]));
    assert_ne!(history::load_baseline(&data).unwrap(), baseline_before);

    // A failure seen at startup is caught up the same way.
    write_file(&root.join("profile.md"), "- [stated] 三\n");
    fs::remove_file(&log_path).unwrap();
    fs::create_dir_all(&log_path).unwrap();
    let mut restarted = Watcher::new(&data, &home);
    restarted.startup_sync();
    assert!(history::load_baseline(&data).unwrap().files["profile.md"].contains("二"));
    fs::remove_dir(&log_path).unwrap();
    assert!(!restarted.poll_if_changed());
    assert!(fs::read_to_string(&log_path).unwrap().contains("三"));
}

#[test]
fn watcher_distinguishes_offline_root_unreadable_page_and_real_deletion() {
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path();
    let data = home.join("data");
    let root = default_root(home);
    let offline = home.join("offline");
    write_file(&root.join("profile.md"), "original");
    crate::settings::switch(&data, json!({"memory_dream": true}));
    let mut watcher = Watcher::new(&data, home);
    watcher.startup_sync();
    let baseline = || history::load_baseline(&data).unwrap();
    let before = baseline();
    fs::rename(&root, &offline).unwrap();
    Watcher::new(&data, home).startup_sync();
    assert!(!root.exists());
    assert!(!watcher.poll_if_changed());
    sync_history_now(&data, home);
    fs::write(&root, "file").unwrap();
    assert!(!watcher.poll_if_changed());
    assert_eq!(baseline(), before);
    assert!(
        !data
            .join(history::HISTORY_DIR)
            .join(history::GENERAL_LOG)
            .exists()
    );
    fs::remove_file(&root).unwrap();
    fs::rename(offline, &root).unwrap();
    fs::write(root.join("profile.md"), [0xff]).unwrap();
    write_file(&root.join("work.md"), "new");
    assert!(!watcher.poll_if_changed());
    assert_eq!(baseline().files["profile.md"], "original");
    assert_eq!(baseline().files["work.md"], "new");
    let log =
        || fs::read_to_string(data.join(history::HISTORY_DIR).join(history::GENERAL_LOG)).unwrap();
    assert!(!log().contains("original"));
    fs::remove_file(root.join("profile.md")).unwrap();
    fs::remove_file(root.join("work.md")).unwrap();
    assert!(watcher.poll_if_changed());
    assert!(baseline().files.is_empty());
    assert!(log().contains("original"));
}

#[test]
fn pages_over_the_size_cap_stay_out_of_baseline_and_history() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().canonicalize().unwrap();
    let data = base.join("data");
    let home = base.join("home");
    let root = home.join(".agentnave-memory");
    write_file(&root.join("profile.md"), "- [stated] 一\n");
    let big = "- 行\n".repeat(usize::try_from(history::MAX_TRACKED_BYTES).unwrap() / 4);
    write_file(&root.join("big.md"), &big);
    crate::settings::switch(&data, json!({"memory_dream": true}));
    let mut watcher = Watcher::new(&data, &home);
    watcher.startup_sync();
    assert!(
        !history::load_baseline(&data)
            .unwrap()
            .files
            .contains_key("big.md")
    );

    write_file(&root.join("big.md"), &format!("{big}- 新行\n"));
    assert!(watcher.poll_if_changed());
    assert!(
        !data
            .join(history::HISTORY_DIR)
            .join(history::GENERAL_LOG)
            .exists()
    );
    assert!(
        !history::load_baseline(&data)
            .unwrap()
            .files
            .contains_key("big.md")
    );
}

#[cfg(unix)]
#[test]
fn memory_scans_never_follow_links_inside_the_root() {
    use std::os::unix::fs::symlink;
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().canonicalize().unwrap();
    let root = base.join("root");
    write_file(&root.join("own.md"), "---\ndescription: 自己的\n---\n");
    write_file(&base.join("outside/page.md"), "外面\n");
    symlink(base.join("outside"), root.join("linked")).unwrap();
    symlink(base.join("outside/page.md"), root.join("alias.md")).unwrap();
    // A link back to the root itself would loop forever if followed.
    symlink(&root, root.join("loop")).unwrap();

    let mut scan = history::scan_signatures(&root).unwrap();
    assert_eq!(scan.sigs.keys().collect::<Vec<_>>(), ["own.md"]);
    assert_eq!(
        history::read_contents(&root, &mut scan)
            .unwrap()
            .files
            .keys()
            .collect::<Vec<_>>(),
        ["own.md"]
    );
    let index = l0::collect_index(&root);
    assert_eq!(index.len(), 1);
    assert_eq!(index[0].0, "own.md");

    // A linked root is neither seeded nor scanned.
    let linked_root = base.join("linked-root");
    symlink(base.join("outside"), &linked_root).unwrap();
    seed_default_pages_with(&linked_root, &base.join("home"), false);
    assert!(history::scan_signatures(&linked_root).is_none());
    assert!(!base.join("outside/people.md").exists());
}

#[test]
fn keepygaga_prefill_runs_only_when_memory_absent_and_validates_target_dir() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().canonicalize().unwrap();
    let home = base.join("home");
    let data = base.join("data");
    fs::create_dir_all(&home).unwrap();
    let vault_mem = home.join("Vault/agents-memory");
    fs::create_dir_all(&vault_mem).unwrap();

    let cfg = base.join("keepygaga.toml");
    write_file(&cfg, "[memory]\nroot = \"~/Vault/agents-memory\"\n");
    let detected =
        keepygaga::detect_memory_root_with(&home, Some(&cfg.display().to_string()), None, None);
    assert_eq!(detected.as_deref(), Some(vault_mem.as_path()));

    // Broad path in Keepygaga config is rejected.
    let bad_cfg = base.join("bad-keepygaga.toml");
    write_file(&bad_cfg, "[memory]\nroot = \"/\"\n");
    assert_eq!(
        keepygaga::detect_memory_root_with(&home, Some(&bad_cfg.display().to_string()), None, None,),
        None
    );

    // First init prefills settings.memory.root.
    ensure_initialized_with(&data, &home, || Some(vault_mem.clone()));
    let saved = crate::settings::read(&data).unwrap().unwrap();
    assert_eq!(
        saved["memory"]["root"],
        json!(vault_mem.display().to_string())
    );

    // Subsequent init does not overwrite existing settings.memory.root.
    let other = home.join("other-mem");
    fs::create_dir_all(&other).unwrap();
    ensure_initialized_with(&data, &home, || Some(other));
    assert_eq!(
        crate::settings::memory_root(&data).as_deref(),
        Some(vault_mem.as_path())
    );

    // Fresh data dir with no Keepygaga config sets root = null (defaults to ~/.agentnave-memory).
    let data2 = base.join("data2");
    ensure_initialized_with(&data2, &home, || None);
    assert_eq!(
        crate::settings::read(&data2).unwrap().unwrap()["memory"]["root"],
        Value::Null
    );
    assert_eq!(
        effective_root(&data2, &home),
        home.join(".agentnave-memory")
    );
}

#[cfg(unix)]
#[test]
fn relocate_aborts_when_old_root_cannot_be_inspected() {
    let temp = tempfile::tempdir().unwrap();
    let base = temp.path().canonicalize().unwrap();
    let data = base.join("data");
    let home = base.join("home");
    let target = base.join("target");
    fs::create_dir(&target).unwrap();
    fs::write(&home, "not a directory").unwrap();
    let result = relocate::relocate(&data, &home, target.to_str().unwrap());
    assert!(result.unwrap_err().contains("无法检查当前记忆根"));
    assert_eq!(effective_root(&data, &home), default_root(&home));
}

#[test]
fn relocate_copies_and_verifies_general_memory_only_rejects_nonempty_and_keeps_old_dir() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().canonicalize().unwrap();
    let home = base.join("home");
    let data = base.join("data");
    let old_root = home.join(".agentnave-memory");
    write_file(&old_root.join("profile.md"), "- [stated] 记住这点\n");
    write_file(&old_root.join("work.md"), "Rust\n");
    write_file(&old_root.join("work/projects.md"), "- agentnave\n");
    let bot_home =
        crate::bots::store::bot_home(&crate::bots::store::default_bots_root_in(&home), "steward");
    write_file(&bot_home.join("PROFILE.md"), "总管档案\n");

    let nonempty = base.join("nonempty");
    write_file(&nonempty.join("existing.txt"), "keep");
    let err = relocate::relocate(&data, &home, &nonempty.display().to_string()).unwrap_err();
    assert!(err.contains("非空"), "{err}");
    assert_eq!(effective_root(&data, &home), old_root);

    let target = base.join("new-memory");
    fs::create_dir_all(&target).unwrap();
    let outcome = relocate::relocate(&data, &home, &target.display().to_string()).unwrap();
    assert_eq!(outcome.copied_files, 3);
    assert_eq!(effective_root(&data, &home), target);
    assert_eq!(
        fs::read_to_string(target.join("work/projects.md")).unwrap(),
        "- agentnave\n"
    );
    assert!(old_root.join("profile.md").is_file());
    // Bot homes stay where they are and never land in the new root.
    assert!(!target.join("bots").exists() && !target.join("steward").exists());
    assert_eq!(
        fs::read_to_string(bot_home.join("PROFILE.md")).unwrap(),
        "总管档案\n"
    );
}

#[test]
fn http_memory_endpoints_sync_switches_permissions_and_rules_without_touching_host_home() {
    let (_temp, mut hosts) = fixture_hosts();
    let home = hosts.context.home.clone();
    let data = hosts.context.data.clone();
    crate::settings::switch(&data, json!({"memory_dream": true}));
    let mem_root = home.join(".agentnave-memory");
    write_file(&mem_root.join("profile.md"), "- [stated] 测试用户\n");

    // Set up fake claude, grok, codex, zcode CLIs & connect them.
    for (bin, id) in [
        ("claude", "claude"),
        ("grok", "grok"),
        ("codex", "codex"),
        ("zcode", "zcode"),
    ] {
        let exe = hosts.context.search[0].join(bin);
        executable_file(&exe, "#!/bin/sh\nexit 0\n");
        let res = hosts.action("connect", &json!({"id": id})).unwrap();
        assert_eq!(res["ok"], true, "{res}");
    }
    let mut watcher = Watcher::new(&data, &home);
    watcher.startup_sync();
    crate::hosts::sync_orchestration(&data, &hosts, &[]);

    let reader = Reader::new(data.clone());
    reader.use_hosts(hosts);

    // memory.apps persisted with defaults (claude, grok, codex on; zcode off).
    let settings = crate::settings::read(&data).unwrap().unwrap();
    assert_eq!(
        settings["memory"]["apps"],
        json!({"claude": true, "grok": true, "codex": true, "zcode": false})
    );
    // Claude & Codex gained write permissions, Claude & Codex rules gained memory block, ZCode did not.
    let claude_settings: Value =
        serde_json::from_str(&fs::read_to_string(home.join(".claude/settings.json")).unwrap())
            .unwrap();
    assert_eq!(
        claude_settings["permissions"]["additionalDirectories"],
        json!([mem_root.display().to_string()])
    );
    let codex_toml: toml::Table = fs::read_to_string(home.join(".codex/config.toml"))
        .unwrap()
        .parse()
        .unwrap();
    assert_eq!(
        codex_toml["sandbox_workspace_write"]["writable_roots"],
        toml::Value::Array(vec![toml::Value::String(mem_root.display().to_string())])
    );
    assert!(
        fs::read_to_string(home.join(".claude/CLAUDE.md"))
            .unwrap()
            .contains(crate::rules::MEMORY_START)
    );
    assert!(!home.join(".zcode/AGENTS.md").exists());

    // GET /app/memory groups Claude + Grok as one toggle.
    let get_resp = reader.request("GET", "/app/memory", None, b"");
    assert_eq!(get_resp.status, 200);
    let body: Value = serde_json::from_slice(&get_resp.body).unwrap();
    let bosses = body["bosses"].as_array().unwrap();
    let claude_group = bosses
        .iter()
        .find(|boss| {
            boss["keys"]
                .as_array()
                .is_some_and(|k| k.iter().any(|v| v == "claude"))
        })
        .unwrap();
    assert_eq!(claude_group["keys"], json!(["claude", "grok"]));
    assert_eq!(claude_group["enabled"], true);

    // GET /app/memory/l0 is read-only: the memory root and the L0 text computed for it now.
    let l0_resp = reader.request("GET", "/app/memory/l0", None, b"");
    assert_eq!(l0_resp.status, 200);
    let l0: Value = serde_json::from_slice(&l0_resp.body).unwrap();
    assert_eq!(l0["root"], mem_root.display().to_string());
    assert!(l0["text"].as_str().unwrap().contains("测试用户"));
    assert_eq!(
        reader
            .request("POST", "/app/memory/l0", Some("1"), b"{}")
            .status,
        405
    );

    // The page list adds a page, edits its description, turns it off and on, and moves it to the
    // trash with its body; each write refreshes the memory block in the host rules at once.
    let page_post = |route: &str, payload: Value| {
        reader.request(
            "POST",
            route,
            Some("1"),
            &serde_json::to_vec(&payload).unwrap(),
        )
    };
    let claude_rules = || fs::read_to_string(home.join(".claude/CLAUDE.md")).unwrap();
    let created = page_post(
        "/app/memory/pages/create",
        json!({"name": "reading", "description": "读过的书"}),
    );
    assert_eq!(created.status, 200);
    assert!(claude_rules().contains("- reading.md — 读过的书"));
    assert_eq!(
        page_post(
            "/app/memory/pages/create",
            json!({"name": "reading.md", "description": "x"})
        )
        .status,
        400
    );
    let described = page_post(
        "/app/memory/pages/describe",
        json!({"name": "reading.md", "description": "读过和想读的书"}),
    );
    assert_eq!(described.status, 200);
    assert!(claude_rules().contains("- reading.md — 读过和想读的书"));
    let pages: Value =
        serde_json::from_slice(&reader.request("GET", "/app/memory/pages", None, b"").body)
            .unwrap();
    let row = pages["pages"]
        .as_array()
        .unwrap()
        .iter()
        .find(|page| page["name"] == "reading.md")
        .unwrap();
    assert_eq!(row["disabled"], false);
    let disable = |name: &str, disabled: Value| {
        page_post(
            "/app/memory/pages/disable",
            json!({"name": name, "disabled": disabled}),
        )
        .status
    };
    assert_eq!(disable("reading.md", json!(true)), 200);
    assert!(!claude_rules().contains("reading.md"));
    assert!(
        fs::read_to_string(mem_root.join("reading.md"))
            .unwrap()
            .contains("\ndisabled: true\n")
    );
    assert_eq!(disable("reading.md", json!("yes")), 400);
    assert_eq!(disable("profile.md", json!(true)), 400);
    assert_eq!(disable("reading.md", json!(false)), 200);
    assert!(claude_rules().contains("- reading.md — 读过和想读的书"));
    assert_eq!(
        page_post("/app/memory/pages/delete", json!({"name": "profile.md"})).status,
        400
    );
    fs::write(
        mem_root.join("reading.md"),
        "---\ndescription: 书\n---\n- 一本\n",
    )
    .unwrap();
    assert_eq!(
        page_post("/app/memory/pages/delete", json!({"name": "reading.md"})).status,
        200
    );
    assert!(!mem_root.join("reading.md").exists());
    assert!(mem_root.join(".test-trash/reading.md").exists());
    assert!(!claude_rules().contains("reading.md"));
    assert_eq!(
        reader
            .request("GET", "/app/memory/pages/delete", None, b"")
            .status,
        405
    );

    // Relocate via POST /app/memory/relocate updates rules, L0, and Claude/Codex permissions.
    let target = home.join("relocated-memory");
    fs::create_dir_all(&target).unwrap();
    let reloc_resp = reader.request(
        "POST",
        "/app/memory/relocate",
        Some("1"),
        serde_json::to_vec(&json!({"target": target.display().to_string()}))
            .unwrap()
            .as_slice(),
    );
    assert_eq!(reloc_resp.status, 200);
    let claude_after: Value =
        serde_json::from_str(&fs::read_to_string(home.join(".claude/settings.json")).unwrap())
            .unwrap();
    assert_eq!(
        claude_after["permissions"]["additionalDirectories"],
        json!([target.display().to_string()])
    );
    let codex_after: toml::Table = fs::read_to_string(home.join(".codex/config.toml"))
        .unwrap()
        .parse()
        .unwrap();
    assert_eq!(
        codex_after["sandbox_workspace_write"]["writable_roots"],
        toml::Value::Array(vec![toml::Value::String(target.display().to_string())])
    );
    assert!(
        fs::read_to_string(home.join(".claude/CLAUDE.md"))
            .unwrap()
            .contains(&format!("Memory root: {}", target.display()))
    );

    assert_eq!(
        reader
            .request("POST", "/app/memory/open", None, b"{}")
            .status,
        403
    );
    assert_eq!(
        reader.request("GET", "/app/memory/open", None, b"").status,
        405
    );
    fs::rename(&target, home.join("disconnected")).unwrap();
    assert_eq!(
        reader
            .request("POST", "/app/memory/open", Some("1"), b"{}")
            .status,
        400
    );
    // Disabling Claude+Grok removes Claude memory block & Claude write permission even offline.
    let off_payload = serde_json::to_vec(&json!({
        "version": 1,
        "memory": {
            "root": target.display().to_string(),
            "apps": {"claude": false, "grok": false, "codex": true, "zcode": false}
        }
    }))
    .unwrap();
    let save_resp = reader.request("POST", "/app/settings", Some("1"), &off_payload);
    assert_eq!(save_resp.status, 200);
    let claude_disabled: Value =
        serde_json::from_str(&fs::read_to_string(home.join(".claude/settings.json")).unwrap())
            .unwrap();
    assert!(claude_disabled.get("permissions").is_none());
    assert!(!home.join(".claude/CLAUDE.md").exists());
    // Codex stayed enabled with the original L0, including the resident page.
    let codex_rules = fs::read_to_string(home.join(".codex/AGENTS.md")).unwrap();
    assert!(codex_rules.contains(crate::rules::MEMORY_START));
    assert!(codex_rules.contains("测试用户"));
}

#[test]
fn clean_accounts_carry_memory_block_and_write_access_only_while_a_bot_uses_them() {
    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().canonicalize().unwrap();
    let (home, data) = (base.join("home"), base.join("data"));
    let mem_root = home.join(".agentnave-memory");
    write_file(&mem_root.join("profile.md"), "- [stated] 测试用户\n");
    let accounts = home.join(".agentnave-accounts");
    let (claude, codex, agy, idle) = (
        accounts.join("claude/c1"),
        accounts.join("codex/c2"),
        accounts.join("antigravity/c3"),
        accounts.join("claude/c4"),
    );
    // Codex reads AGENTS.override.md first when it exists; the idle account kept an old block.
    write_file(
        &codex.join("AGENTS.override.md"),
        &format!(
            "own override\n\n{}\nold codex block\n{}\n",
            crate::rules::MEMORY_START,
            crate::rules::MEMORY_END
        ),
    );
    write_file(&codex.join("AGENTS.md"), "own rules\n");
    write_file(
        &codex.join("config.toml"),
        &format!(
            "[sandbox_workspace_write]\nwritable_roots = [\"{}\"]\n",
            mem_root.display().to_string().replace('\\', "\\\\")
        ),
    );
    write_file(
        &agy.join(".gemini/AGENTS.md"),
        &format!(
            "{}\nold agy block\n{}\n",
            crate::rules::MEMORY_START,
            crate::rules::MEMORY_END
        ),
    );
    write_file(
        &idle.join("CLAUDE.md"),
        &format!(
            "mine\n\n{}\nold\n{}\n",
            crate::rules::MEMORY_START,
            crate::rules::MEMORY_END
        ),
    );
    write_file(
        &idle.join("settings.json"),
        &json!({"permissions": {"additionalDirectories": [mem_root]}}).to_string(),
    );
    fs::create_dir_all(&claude).unwrap();
    let row = |id: &str, provider: &str, dir: &Path| json!({"id": id, "provider": provider, "label": id, "dir": dir, "managed": true, "kind": "clean"});
    write_file(
        &data.join("accounts.json"),
        &json!({"version": 1, "accounts": [
            row("c1", "claude", &claude), row("c2", "codex", &codex),
            row("c3", "antigravity", &agy), row("c4", "claude", &idle),
        ]})
        .to_string(),
    );
    let bot = |id: &str, provider: &str, account: &str| json!({"id": id, "description": id, "provider": provider, "account": account, "model": "m"});
    write_file(
        &data.join("bots.json"),
        &json!({"version": 1, "bots": [
            bot("one", "claude", "c1"),
            bot("two", "codex", "c2"),
            bot("three", "antigravity", "c3"),
        ]})
        .to_string(),
    );

    // ADR-0153 Phase 2: permanent clean-account memory sync is retired.
    // `clean::sync` never writes memory blocks or directory permissions, removes only provably
    // AGN-managed memory blocks, and NEVER deletes unowned native permissions.
    assert_eq!(clean::sync(&data, &home, &[]), Vec::<Value>::new());
    assert!(!claude.join("CLAUDE.md").exists());
    assert!(!claude.join("settings.json").exists());
    assert_eq!(
        fs::read_to_string(codex.join("AGENTS.override.md")).unwrap(),
        "own override\n"
    );
    assert_eq!(
        fs::read_to_string(codex.join("AGENTS.md")).unwrap(),
        "own rules\n"
    );
    assert!(!agy.join(".gemini/AGENTS.md").exists());
    assert_eq!(
        fs::read_to_string(idle.join("CLAUDE.md")).unwrap(),
        "mine\n"
    );

    // Unowned legacy permissions in Claude settings.json and Codex config.toml are preserved as-is!
    let idle_settings: Value =
        serde_json::from_str(&fs::read_to_string(idle.join("settings.json")).unwrap()).unwrap();
    assert_eq!(
        idle_settings["permissions"]["additionalDirectories"],
        json!([mem_root])
    );
    let codex_toml: toml::Table = fs::read_to_string(codex.join("config.toml"))
        .unwrap()
        .parse()
        .unwrap();
    assert_eq!(
        codex_toml["sandbox_workspace_write"]["writable_roots"],
        toml::Value::Array(vec![toml::Value::String(mem_root.display().to_string())])
    );

    // `clear_account` and `clear_all` also leave unowned native permissions untouched.
    let c2 = crate::accounts::read(&data)
        .unwrap()
        .into_iter()
        .find(|account| account.id == "c2")
        .unwrap();
    assert_eq!(clean::clear_account(&c2, &data, &home), Vec::<Value>::new());
    assert!(
        fs::read_to_string(codex.join("config.toml"))
            .unwrap()
            .contains("writable_roots")
    );

    // Residual unowned permissions are surfaced explicitly with path, setting key, and impact.
    let warnings = clean::legacy_permission_warnings(&data, &home);
    assert_eq!(warnings.len(), 2);
    let codex_warn = warnings
        .iter()
        .find(|w| w["account_id"] == "c2")
        .expect("codex warning");
    assert_eq!(
        codex_warn["setting_key"],
        "sandbox_workspace_write.writable_roots"
    );
    assert_eq!(codex_warn["includes_memory_root"], true);
    assert!(
        codex_warn["message"]
            .as_str()
            .unwrap()
            .contains("未自动撤销")
    );
    let claude_warn = warnings
        .iter()
        .find(|w| w["account_id"] == "c4")
        .expect("claude warning");
    assert_eq!(
        claude_warn["setting_key"],
        "permissions.additionalDirectories"
    );
    assert_eq!(claude_warn["includes_memory_root"], true);
}

#[test]
fn landed_manifests_attribute_dream_adopt_undo_precisely_without_deleting_manifests() {
    assert_eq!(history::MAX_TRACKED_BYTES, 1024 * 1024);

    let dir = tempfile::tempdir().unwrap();
    let base = dir.path().canonicalize().unwrap();
    let data = base.join("data");
    let home = base.join("home");
    let root = home.join(".agentnave-memory");
    write_file(
        &root.join("work.md"),
        "---\ndescription: 工作\n---\n- 旧项 [2026-12-01]\n",
    );
    write_file(&root.join("profile.md"), "# Profile\n");

    crate::settings::switch(&data, json!({"memory_dream": true}));
    let mut watcher = Watcher::new(&data, &home);
    watcher.startup_sync();

    let manifests_dir = data.join("dreams").join("landed-manifests");
    let dream_manifest = manifests_dir.join("run-1.json");
    write_file(
        &dream_manifest,
        &serde_json::to_string(&json!({
            "version": 1,
            "manifest_id": "run-1",
            "run_id": "run-1",
            "by": "dream:run-1",
            "at": crate::time_format::iso(history::now_us()),
            "changes": [{
                "file": "work.md",
                "added": ["- 新项目 [2026-12-14]"],
                "removed": ["- 旧项 [2026-12-01]"],
            }],
        }))
        .unwrap(),
    );
    // Malformed JSON and symlinked manifests must be safely ignored.
    write_file(&manifests_dir.join("broken.json"), "{not-json");
    #[cfg(unix)]
    {
        let outside = base.join("outside.json");
        write_file(
            &outside,
            r#"{"run_id":"evil","changes":[{"file":"work.md","added":["- 用户手写行"],"removed":[]}]}"#,
        );
        std::os::unix::fs::symlink(&outside, manifests_dir.join("evil.json")).unwrap();
    }

    // Both dream and user modified work.md before the next poll.
    write_file(
        &root.join("work.md"),
        "---\ndescription: 工作\n---\n- 新项目 [2026-12-14]\n- 用户手写行\n",
    );
    assert!(watcher.poll_if_changed());

    // The tray must never delete files under dreams/.
    assert!(dream_manifest.exists());

    let log_path = data.join(history::HISTORY_DIR).join(history::GENERAL_LOG);
    let entries: Vec<Value> = fs::read_to_string(&log_path)
        .unwrap()
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect();
    assert_eq!(entries.len(), 2);
    assert_eq!(entries[0]["by"], "dream:run-1");
    assert_eq!(entries[0]["added"], json!(["- 新项目 [2026-12-14]"]));
    assert_eq!(entries[0]["removed"], json!(["- 旧项 [2026-12-01]"]));
    assert_eq!(entries[1]["by"], "file-change");
    assert_eq!(entries[1]["added"], json!(["- 用户手写行"]));
    assert_eq!(entries[1]["removed"], json!([]));

    let baseline = history::load_baseline(&data).unwrap();
    assert!(baseline.claimed_manifests.contains_key("run-1"));

    // Subsequent adopt + undo via sync_history_now attribute as dream-adopt and dream-undo.
    let adopt_manifest = manifests_dir.join("adopt-run-1-0.json");
    write_file(
        &adopt_manifest,
        &serde_json::to_string(&json!({
            "version": 1,
            "manifest_id": "adopt-run-1-0",
            "run_id": "run-1",
            "by": "dream-adopt:run-1",
            "at": crate::time_format::iso(history::now_us()),
            "changes": [{
                "file": "profile.md",
                "added": ["- 喜欢简洁 [2026-12-14]"],
                "removed": [],
            }],
        }))
        .unwrap(),
    );
    write_file(
        &root.join("profile.md"),
        "# Profile\n- 喜欢简洁 [2026-12-14]\n",
    );
    sync_history_now(&data, &home);
    assert!(adopt_manifest.exists());

    let entries: Vec<Value> = fs::read_to_string(&log_path)
        .unwrap()
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect();
    assert_eq!(entries.last().unwrap()["by"], "dream-adopt:run-1");

    // Claimed manifests older than 90 days are pruned.
    let mut claimed = std::collections::BTreeMap::new();
    let now = history::now_us();
    claimed.insert("old".to_owned(), "2020-01-01T00:00:00Z".to_owned());
    claimed.insert("fresh".to_owned(), crate::time_format::iso(now));
    history::prune_claimed_manifests(&mut claimed, now);
    assert!(!claimed.contains_key("old"));
    assert!(claimed.contains_key("fresh"));
}

#[test]
fn multi_file_manifest_partial_poll_claims_only_observed_file() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("data");
    let home = dir.path().join("home");
    let root = dir.path().join("memory");
    fs::create_dir_all(&data).unwrap();
    fs::create_dir_all(&home).unwrap();
    fs::create_dir_all(root.join("environment")).unwrap();
    write_file(&root.join("environment.md"), "# Env\n- moved\n");
    write_file(
        &data.join("settings.json"),
        &serde_json::to_string(&json!({
            "version": 1,
            "memory": { "root": root.to_string_lossy() }
        }))
        .unwrap(),
    );
    crate::settings::switch(&data, json!({"memory_dream": true}));
    sync_history_now(&data, &home);

    let manifests_dir = data.join("dreams").join("landed-manifests");
    fs::create_dir_all(&manifests_dir).unwrap();
    write_file(
        &manifests_dir.join("run-split.json"),
        &serde_json::to_string(&json!({
            "version": 1,
            "manifest_id": "run-split",
            "run_id": "run-split",
            "by": "dream:run-split",
            "at": crate::time_format::iso(history::now_us()),
            "changes": [
                { "file": "environment/macos.md", "added": ["- moved"], "removed": [] },
                { "file": "environment.md", "added": ["- macos.md — Mac"], "removed": ["- moved"] },
            ],
        }))
        .unwrap(),
    );

    // Poll 1: only subpage has landed on disk so far.
    write_file(&root.join("environment/macos.md"), "- moved\n");
    sync_history_now(&data, &home);

    // Poll 2: parent page lands afterwards — must still be attributed to dream:run-split!
    write_file(&root.join("environment.md"), "# Env\n- macos.md — Mac\n");
    sync_history_now(&data, &home);

    let log_path = data.join(history::HISTORY_DIR).join(history::GENERAL_LOG);
    let entries: Vec<Value> = fs::read_to_string(&log_path)
        .unwrap()
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect();
    assert_eq!(entries.len(), 2);
    assert_eq!(entries[0]["by"], "dream:run-split");
    assert_eq!(entries[0]["file"], "environment/macos.md");
    assert_eq!(entries[1]["by"], "dream:run-split");
    assert_eq!(entries[1]["file"], "environment.md");
}

#[test]
fn unreadable_subpage_does_not_block_top_level_l0_refresh_and_unreadable_ondemand_blocks_l0() {
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path();
    let data = home.join("data");
    let root = default_root(home);
    write_file(&root.join("profile.md"), "- [stated] 初始\n");
    write_file(
        &root.join("work.md"),
        "---\ndescription: 工作\n---\n- 条目\n",
    );
    fs::create_dir_all(root.join("projects")).unwrap();
    fs::write(root.join("projects/broken.md"), [0xff]).unwrap();

    crate::settings::switch(&data, json!({"memory_dream": true}));
    let mut watcher = Watcher::new(&data, home);
    watcher.startup_sync();
    assert!(l0::try_generate(&root).is_some());

    // Editing a top-level page must still trigger L0 refresh even when a subpage stays unreadable.
    write_file(&root.join("profile.md"), "- [stated] 已更新\n");
    assert!(watcher.poll_if_changed());
    // Without further edits, the unreadable subpage retries history without spamming L0 refreshes.
    assert!(!watcher.poll_if_changed());

    // An unreadable top-level on-demand page must make `try_generate` return None rather than
    // silently dropping that page from host L0 indexes.
    fs::write(root.join("work.md"), [0xff]).unwrap();
    assert!(l0::try_generate(&root).is_none());
    assert!(!watcher.poll_if_changed());
    // Recovering readability of the top-level page triggers L0 refresh again.
    write_file(
        &root.join("work.md"),
        "---\ndescription: 工作\n---\n- 条目\n",
    );
    assert!(l0::try_generate(&root).is_some());
    assert!(watcher.poll_if_changed());
}

#[cfg(unix)]
#[test]
fn oversized_unreadable_top_level_page_retries_l0_after_permissions_restore() {
    use std::os::unix::fs::PermissionsExt;

    let dir = tempfile::tempdir().unwrap();
    let home = dir.path();
    let data = home.join("data");
    let root = default_root(home);
    write_file(&root.join("profile.md"), "- [stated] 初始\n");
    let huge = root.join("huge.md");
    let body = format!(
        "---\ndescription: 大页\n---\n{}\n",
        "a".repeat(1024 * 1024 + 32)
    );
    write_file(&huge, &body);

    crate::settings::switch(&data, json!({"memory_dream": true}));
    let mut watcher = Watcher::new(&data, home);
    watcher.startup_sync();
    assert!(l0::try_generate(&root).is_some());

    // Make the >1 MiB top-level page unreadable (skipped by history size cap, still read by L0).
    fs::set_permissions(&huge, fs::Permissions::from_mode(0o000)).unwrap();
    if fs::read_to_string(&huge).is_ok() {
        // Running as root bypasses mode 000; restore permissions and skip assertion.
        fs::set_permissions(&huge, fs::Permissions::from_mode(0o644)).unwrap();
        return;
    }
    write_file(&root.join("profile.md"), "- [stated] 已更新\n");
    assert!(l0::try_generate(&root).is_none());
    assert!(!watcher.poll_if_changed());

    // Restoring permissions without changing mtime or size must trigger the deferred L0 refresh.
    fs::set_permissions(&huge, fs::Permissions::from_mode(0o644)).unwrap();
    assert!(l0::try_generate(&root).is_some());
    assert!(watcher.poll_if_changed());
    assert!(!watcher.poll_if_changed());
}

#[test]
fn legacy_uppercase_md_baseline_entry_is_dropped_without_logging_deletion() {
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path();
    let data = home.join("data");
    let root = default_root(home);
    write_file(&root.join("profile.md"), "- [stated] 保留\n");
    write_file(&root.join("Notes.MD"), "- 大写扩展名\n");
    let mut files = BTreeMap::new();
    files.insert("profile.md".to_owned(), "- [stated] 保留\n".to_owned());
    files.insert("Notes.MD".to_owned(), "- 大写扩展名\n".to_owned());
    history::save_baseline(
        &data,
        &Baseline {
            root: root.display().to_string(),
            files,
            claimed_manifests: BTreeMap::new(),
        },
    )
    .unwrap();

    crate::settings::switch(&data, json!({"memory_dream": true}));
    let mut watcher = Watcher::new(&data, home);
    watcher.startup_sync();
    assert!(
        !data
            .join(history::HISTORY_DIR)
            .join(history::GENERAL_LOG)
            .exists()
    );
    let after = history::load_baseline(&data).unwrap();
    assert!(after.files.contains_key("profile.md"));
    assert!(!after.files.contains_key("Notes.MD"));
}

#[test]
fn relocate_refuses_missing_old_root_when_baseline_has_tracked_files() {
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path().join("home");
    let data = dir.path().join("data");
    let old_root = dir.path().join("unmounted-drive");
    let target = dir.path().join("target");
    fs::create_dir_all(&home).unwrap();
    fs::create_dir_all(&data).unwrap();
    fs::create_dir_all(&target).unwrap();
    write_file(
        &data.join("settings.json"),
        &serde_json::to_string(&json!({
            "version": 1,
            "memory": { "root": old_root.to_string_lossy() }
        }))
        .unwrap(),
    );
    let mut files = BTreeMap::new();
    files.insert("profile.md".to_owned(), "- [stated] 内容\n".to_owned());
    history::save_baseline(
        &data,
        &Baseline {
            root: old_root.display().to_string(),
            files,
            claimed_manifests: BTreeMap::new(),
        },
    )
    .unwrap();

    let err = relocate::relocate(&data, &home, &target.to_string_lossy()).unwrap_err();
    assert!(err.contains("暂时不可访问"), "{err}");
    assert_eq!(effective_root(&data, &home), old_root);
}

#[test]
fn recent_external_stated_filters_window_attribution_and_live_lines() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("data");
    let mem = dir.path().join("mem");
    fs::create_dir_all(data.join(history::HISTORY_DIR)).unwrap();
    fs::create_dir_all(mem.join("work")).unwrap();

    write_file(
        &mem.join("preferences.md"),
        "---\ndescription: \"偏好\"\n---\n- [stated] 默认中文回复 [2026-12-18]\n  - [stated] 缩进原话 [2026-12-18]\n- 普通观察行\n",
    );
    write_file(
        &mem.join("work/sub.md"),
        "- [stated] 子页原话 [2026-12-18]\n",
    );

    let now = crate::time_format::timestamp("2026-12-18T12:00:00Z").unwrap();
    let log_lines = [
        // External within 24h, live
        json!({
            "at": "2026-12-18T11:00:00Z",
            "by": "file-change",
            "file": "preferences.md",
            "added": [
                "- [stated] 默认中文回复 [2026-12-18]",
                "  - [stated] 缩进原话 [2026-12-18]",
                "- 普通观察行",
                "- [stated] 已被手动删掉的行 [2026-12-18]",
            ],
            "removed": [],
        }),
        // External within 24h on subpage, live
        json!({
            "at": "2026-12-18T11:30:00Z",
            "by": "app",
            "file": "work/sub.md",
            "added": ["- [stated] 子页原话 [2026-12-18]"],
            "removed": [],
        }),
        // Dream-attributed entries must be excluded
        json!({
            "at": "2026-12-18T11:40:00Z",
            "by": "dream:run-1",
            "file": "preferences.md",
            "added": ["- [stated] 默认中文回复 [2026-12-18]"],
            "removed": [],
        }),
        json!({
            "at": "2026-12-18T11:45:00Z",
            "by": "dream-adopt:run-1",
            "file": "preferences.md",
            "added": ["- [stated] 默认中文回复 [2026-12-18]"],
            "removed": [],
        }),
        // Older than 24h must be excluded
        json!({
            "at": "2026-12-17T11:59:59Z",
            "by": "file-change",
            "file": "preferences.md",
            "added": ["- [stated] 默认中文回复 [2026-12-18]"],
            "removed": [],
        }),
    ];
    let payload = log_lines
        .iter()
        .map(ToString::to_string)
        .collect::<Vec<_>>()
        .join("\n")
        + "\n";
    write_file(
        &data.join(history::HISTORY_DIR).join(history::GENERAL_LOG),
        &payload,
    );

    let items = history::read_recent_external_stated_at(&data, &mem, now);
    assert_eq!(items.len(), 3, "{items:?}");
    // Newest first: work/sub.md (11:30), then preferences.md (11:00)
    assert_eq!(items[0]["page"], "work/sub.md");
    assert_eq!(items[0]["line"], "- [stated] 子页原话 [2026-12-18]");
    assert_eq!(items[0]["at"], "2026-12-18T11:30:00Z");
    assert_eq!(items[1]["page"], "preferences.md");
    assert_eq!(items[2]["page"], "preferences.md");

    // V2 + V3: external add -> removed -> dream-undo re-add must NOT reappear as external,
    // and future timestamps (> now + 60s) must be excluded while +60s stays included.
    write_file(
        &mem.join("preferences.md"),
        "---\ndescription: \"偏好\"\n---\n- [stated] 默认中文回复 [2026-12-18]\n  - [stated] 缩进原话 [2026-12-18]\n- [stated] 宽限内原话 [2026-12-18]\n- [stated] 未来时间戳行 [2026-12-18]\n- 普通观察行\n",
    );
    let extra_logs = [
        json!({
            "at": "2026-12-18T11:40:00Z",
            "by": "file-change",
            "file": "work/sub.md",
            "added": [],
            "removed": ["- [stated] 子页原话 [2026-12-18]"],
        }),
        json!({
            "at": "2026-12-18T11:45:00Z",
            "by": "dream-undo:r1",
            "file": "work/sub.md",
            "added": ["- [stated] 子页原话 [2026-12-18]"],
            "removed": [],
        }),
        json!({
            "at": "2026-12-18T12:01:00Z",
            "by": "file-change",
            "file": "preferences.md",
            "added": ["- [stated] 宽限内原话 [2026-12-18]"],
            "removed": [],
        }),
        json!({
            "at": "2026-12-18T12:01:01Z",
            "by": "file-change",
            "file": "preferences.md",
            "added": ["- [stated] 未来时间戳行 [2026-12-18]"],
            "removed": [],
        }),
    ];
    let combined = format!(
        "{payload}{}\n",
        extra_logs
            .iter()
            .map(ToString::to_string)
            .collect::<Vec<_>>()
            .join("\n")
    );
    write_file(
        &data.join(history::HISTORY_DIR).join(history::GENERAL_LOG),
        &combined,
    );
    let items2 = history::read_recent_external_stated_at(&data, &mem, now);
    assert!(items2.iter().all(|r| r["page"] != "work/sub.md"));
    assert!(
        items2
            .iter()
            .any(|r| r["line"] == "- [stated] 宽限内原话 [2026-12-18]")
    );
    assert!(
        items2
            .iter()
            .all(|r| r["line"] != "- [stated] 未来时间戳行 [2026-12-18]")
    );

    // V1 / D1: multibyte non-.md filenames must never panic in conflict_copies.
    write_file(&mem.join("笔记.a"), "not markdown\n");
    write_file(&mem.join("草稿1"), "not markdown\n");
    assert!(pages::conflict_copies(&mem).is_empty());
}

#[test]
fn delete_stated_line_preserves_eol_frontmatter_and_rejects_unsafe_or_ambiguous() {
    let dir = tempfile::tempdir().unwrap();
    let mem = dir.path().join("mem");
    fs::create_dir_all(&mem).unwrap();

    // CRLF + UTF-8 BOM + frontmatter containing a similar line
    let target = mem.join("preferences.md");
    let raw = "\u{feff}---\r\ndescription: \"- [stated] 假装在frontmatter\"\r\n---\r\n- [stated] 保留行\r\n- [stated] 要删的行\r\n- [stated] 重复行\r\n- [stated] 重复行\r\n";
    fs::write(&target, raw.as_bytes()).unwrap();

    // Rejects non-stated / multiline / bad paths / uppercase .MD
    assert_eq!(
        pages::delete_stated_line(&mem, "preferences.md", "- 普通行")
            .unwrap_err()
            .0,
        400
    );
    assert_eq!(
        pages::delete_stated_line(&mem, "preferences.md", "- [stated] a\n- [stated] b")
            .unwrap_err()
            .0,
        400
    );
    assert_eq!(
        pages::delete_stated_line(&mem, "../escape.md", "- [stated] x")
            .unwrap_err()
            .0,
        400
    );
    assert_eq!(
        pages::delete_stated_line(&mem, "preferences.MD", "- [stated] 要删的行")
            .unwrap_err()
            .0,
        400
    );

    // Rejects frontmatter match (not in body) -> 409
    assert_eq!(
        pages::delete_stated_line(&mem, "preferences.md", "- [stated] 假装在frontmatter")
            .unwrap_err()
            .0,
        409
    );

    // Rejects duplicate line -> 409
    assert_eq!(
        pages::delete_stated_line(&mem, "preferences.md", "- [stated] 重复行")
            .unwrap_err()
            .0,
        409
    );

    // Rejects missing line -> 409
    assert_eq!(
        pages::delete_stated_line(&mem, "preferences.md", "- [stated] 不存在")
            .unwrap_err()
            .0,
        409
    );

    // Deletes unique body line while preserving BOM, frontmatter, and CRLF
    pages::delete_stated_line(&mem, "preferences.md", "- [stated] 要删的行").unwrap();
    let after = fs::read_to_string(&target).unwrap();
    assert_eq!(
        after,
        "\u{feff}---\r\ndescription: \"- [stated] 假装在frontmatter\"\r\n---\r\n- [stated] 保留行\r\n- [stated] 重复行\r\n- [stated] 重复行\r\n"
    );

    #[cfg(unix)]
    {
        let outside = dir.path().join("outside.md");
        fs::write(&outside, "- [stated] 外部文件\n").unwrap();
        std::os::unix::fs::symlink(&outside, mem.join("link.md")).unwrap();
        assert!(pages::delete_stated_line(&mem, "link.md", "- [stated] 外部文件").is_err());
    }
}

#[test]
fn delete_line_endpoint_enforces_action_header_and_syncs_history() {
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path().join("home");
    let data = dir.path().join("data");
    let mem = dir.path().join("mem");
    fs::create_dir_all(&home).unwrap();
    fs::create_dir_all(&data).unwrap();
    fs::create_dir_all(&mem).unwrap();
    write_file(
        &data.join("settings.json"),
        &serde_json::to_string(&json!({
            "version": 1,
            "memory": { "root": mem.to_string_lossy() }
        }))
        .unwrap(),
    );
    write_file(
        &mem.join("preferences.md"),
        "- [stated] 保留\n- [stated] 待删除\n",
    );
    // Seed baseline so sync_history_now records the deletion diff
    crate::settings::switch(&data, json!({"memory_dream": true}));
    sync_history_now(&data, &home);

    let host_state = Mutex::new(None);
    let get_resp = request(
        &data,
        &host_state,
        "GET",
        "/app/memory/delete-line",
        None,
        b"",
    );
    assert_eq!(get_resp.status, 405);

    let body = serde_json::to_vec(&json!({
        "page": "preferences.md",
        "line": "- [stated] 待删除",
    }))
    .unwrap();
    let no_action = request(
        &data,
        &host_state,
        "POST",
        "/app/memory/delete-line",
        None,
        &body,
    );
    assert_eq!(no_action.status, 403);

    let ok_resp = request(
        &data,
        &host_state,
        "POST",
        "/app/memory/delete-line",
        Some("1"),
        &body,
    );
    assert_eq!(ok_resp.status, 200);
    assert_eq!(
        fs::read_to_string(mem.join("preferences.md")).unwrap(),
        "- [stated] 保留\n"
    );
    let log =
        fs::read_to_string(data.join(history::HISTORY_DIR).join(history::GENERAL_LOG)).unwrap();
    assert!(log.contains("- [stated] 待删除"));
}

#[test]
fn conflict_copies_detects_cloud_patterns_without_false_positives() {
    let dir = tempfile::tempdir().unwrap();
    let mem = dir.path().join("mem");
    fs::create_dir_all(mem.join("work/deep")).unwrap();

    // Normal files
    write_file(&mem.join("profile.md"), "");
    write_file(&mem.join("phase-2.md"), "");
    write_file(&mem.join("my-notes2.md"), "");
    write_file(&mem.join("notes 2026.md"), "");
    write_file(&mem.join("chapter 2.md"), ""); // no chapter.md sibling
    write_file(&mem.join("profile 1.md"), "");
    write_file(&mem.join(".hidden (conflicted copy).md"), "");
    write_file(&mem.join("work/api.md"), "");
    write_file(&mem.join("work/deep/too-deep (conflicted copy).md"), "");

    // Cloud sync conflict copies (top-level and 1-level subpage dir)
    write_file(
        &mem.join("profile (Tim's conflicted copy 2026-12-18).md"),
        "",
    );
    write_file(
        &mem.join("preferences.sync-conflict-20261218-120000-ABC.md"),
        "",
    );
    write_file(&mem.join("profile 2.md"), "");
    write_file(&mem.join("work/api 2.md"), "");
    write_file(&mem.join("work/note (冲突副本).md"), "");

    let found = pages::conflict_copies(&mem);
    assert_eq!(
        found,
        vec![
            "preferences.sync-conflict-20261218-120000-ABC.md",
            "profile (Tim's conflicted copy 2026-12-18).md",
            "profile 2.md",
            "work/api 2.md",
            "work/note (冲突副本).md",
        ]
    );
}

/// With the extension off a start, a poll and a save create and write nothing; turning it on does
/// what a start with it on does (ADR-0181).
#[test]
fn the_extension_switch_starts_and_stops_general_memory() {
    let (_temp, hosts) = fixture_hosts();
    let home = hosts.context.home.clone();
    let data = hosts.context.data.clone();
    let reader = Reader::new(data.clone());
    reader.use_hosts(hosts);
    let save = |body: Value| {
        let body = body.to_string();
        reader.request("POST", "/app/settings", Some("1"), body.as_bytes())
    };
    let root = home.join(".agentnave-memory");
    let mut watcher = Watcher::new(&data, &home);
    watcher.startup_sync();
    assert!(!watcher.poll_if_changed());
    assert_eq!(save(json!({"version": 1, "max_running": 3})).status, 200);
    let page = json!({"name": "reading", "description": "x"}).to_string();
    let refused = reader.request(
        "POST",
        "/app/memory/pages/create",
        Some("1"),
        page.as_bytes(),
    );
    assert_eq!(refused.status, 409);
    assert!(!root.exists() && !data.join(history::HISTORY_DIR).exists());

    let on = json!({"version": 1, "extensions": {"memory_dream": true}});
    assert_eq!(save(on).status, 200);
    assert!(root.join("projects.md").is_file());
    assert!(watcher.poll_if_changed());

    let off = json!({"version": 1, "extensions": {"memory_dream": false}});
    assert_eq!(save(off).status, 200);
    write_file(&root.join("projects.md"), "- 关闭后写的\n");
    assert!(!watcher.poll_if_changed());
    assert!(root.join("projects.md").is_file());
}

#[test]
fn memory_l0_and_relocate_errors_are_english_without_cjk_in_en_mode() {
    crate::preferences::general::with_test_language("en", || {
        let dir = tempfile::tempdir().unwrap();
        let mem = dir.path().join("mem");
        std::fs::create_dir_all(&mem).unwrap();
        let l0 = l0::generate(&mem);
        assert!(l0.contains("Memory root:"), "unexpected l0: {l0}");
        assert!(l0.contains("## Directory"), "unexpected l0: {l0}");
        assert!(
            !l0.chars().any(|c| ('\u{3400}'..='\u{9fff}').contains(&c)),
            "unexpected CJK in English L0: {l0}"
        );

        let err = relocate::relocate(dir.path(), dir.path(), "relative/path").unwrap_err();
        assert!(err.contains("absolute path"), "unexpected error: {err}");
        assert!(
            !err.chars().any(|c| ('\u{3400}'..='\u{9fff}').contains(&c)),
            "unexpected CJK in English error: {err}"
        );
    });
}

#[test]
fn delete_line_missing_page_returns_409_in_both_zh_and_en() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("data");
    let mem = dir.path().join("mem");
    std::fs::create_dir_all(&data).unwrap();
    std::fs::create_dir_all(&mem).unwrap();
    std::fs::write(
        data.join("settings.json"),
        json!({
            "version": 1,
            "extensions": {"memory_dream": true},
            "memory": {"root": mem.display().to_string()}
        })
        .to_string(),
    )
    .unwrap();
    let host_state = Mutex::new(None);
    let body = json!({"page": "missing.md", "line": "- [stated] test"}).to_string();

    for (lang, expected_prefix) in [("zh", "未找到记忆页"), ("en", "Memory page not found:")]
    {
        crate::preferences::general::with_test_language(lang, || {
            let res = request::request(
                &data,
                &host_state,
                "POST",
                "/app/memory/delete-line",
                Some("1"),
                body.as_bytes(),
            );
            assert_eq!(res.status, 409, "lang={lang} expected 409");
            let parsed: Value = serde_json::from_slice(&res.body).unwrap();
            let err = parsed["error"].as_str().unwrap();
            assert!(
                err.starts_with(expected_prefix),
                "lang={lang} unexpected error: {err}"
            );
        });
    }
}

#[test]
fn l0_first_line_reads_back_in_either_language() {
    let dir = tempfile::tempdir().unwrap();
    let root = l0::root_display(dir.path());
    for label in ["Memory root: ", "记忆根："] {
        assert_eq!(
            l0::parse_root_header(&format!("{label}{root}")),
            Some(root.as_str())
        );
    }
    assert_eq!(l0::parse_root_header("- [stated] 记忆根：/x"), None);
}

#[test]
fn l0_is_english_and_never_translates_memory() {
    let dir = tempfile::tempdir().unwrap();
    let mem = dir.path();
    write_file(&mem.join("preferences.md"), "- [stated] 用户原话 kept\n");
    write_file(
        &mem.join("reading.md"),
        "---\ndescription: 读书笔记\n---\n- x\n",
    );
    for interface in ["zh", "en"] {
        crate::preferences::general::with_test_language(interface, || {
            let text = l0::generate(mem);
            assert!(text.starts_with("Memory root: ") && text.contains("## Directory"));
            assert!(text.contains("Write entries in the user's preferred language."));
            assert!(text.contains("Never translate or rewrite existing entries"));
            assert!(text.contains("- [stated] 用户原话 kept"), "{text}");
            assert!(text.contains("读书笔记"), "{text}");
        });
    }
}

#[test]
fn a_new_memory_root_starts_in_english_and_is_never_rewritten() {
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path().canonicalize().unwrap();
    let mem = home.join(".agentnave-memory");
    crate::preferences::general::with_test_language("zh", || seed_pages(&mem, &home, false));
    let pages = || {
        let mut pages: Vec<(String, String)> = fs::read_dir(&mem)
            .unwrap()
            .map(|entry| entry.unwrap().path())
            .filter(|path| path.is_file())
            .map(|path| {
                (
                    path.display().to_string(),
                    fs::read_to_string(&path).unwrap(),
                )
            })
            .collect();
        pages.sort();
        pages
    };
    let seeded = pages();
    assert!(!seeded.is_empty());
    for (path, text) in &seeded {
        assert!(
            !text.chars().any(|c| ('\u{3400}'..='\u{9fff}').contains(&c)),
            "{path}: {text}"
        );
    }
    seed_pages(&mem, &home, false);
    assert_eq!(pages(), seeded);
}
