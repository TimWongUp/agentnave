use super::*;

#[test]
fn one_row_per_file_names_every_app_that_reads_it() {
    let home = tempfile::tempdir().unwrap();
    let h = home.path();
    let app = |id, label, root: &str| App {
        key: id,
        id,
        label,
        root: h.join(root),
    };
    let apps = [
        app("claude", "Claude Code", ".claude"),
        app("grok", "Grok", ".grok"),
        app("codex", "Codex", ".codex"),
        app("antigravity", "Antigravity", ".gemini/config"),
        app("pi", "Pi", ".pi/agent"),
        app("zcode", "ZCode", ".zcode"),
    ];
    for file in [
        ".claude/CLAUDE.md",
        ".codex/AGENTS.override.md",
        ".codex/AGENTS.md",
        ".gemini/AGENTS.md",
        ".pi/agent/CLAUDE.md",
    ] {
        std::fs::create_dir_all(h.join(file).parent().unwrap()).unwrap();
        std::fs::write(h.join(file), "rules").unwrap();
    }
    let listed = list(&apps, &[], h, &json!({"preset": "off"}), None);
    let rows = listed["files"].as_array().unwrap();
    let row = |file: &str| {
        rows.iter()
            .find(|row| Path::new(row["path"].as_str().unwrap()) == h.join(file))
            .cloned()
    };
    assert_eq!(
        row(".claude/CLAUDE.md").unwrap()["readers"],
        json!(["Claude Code", "Grok"])
    );
    // Codex and Pi read only the first that exists.
    assert!(row(".codex/AGENTS.override.md").is_some());
    assert!(row(".codex/AGENTS.md").is_none());
    assert_eq!(
        row(".pi/agent/CLAUDE.md").unwrap()["readers"],
        json!(["Pi"])
    );
    assert_eq!(
        row(".gemini/AGENTS.md").unwrap()["readers"],
        json!(["Antigravity"])
    );
    assert!(row(".gemini/GEMINI.md").is_none());
    // Grok already reads Claude's file; ZCode has none yet, so its usual one comes last.
    assert!(row(".grok/AGENTS.md").is_none());
    assert_eq!(
        Path::new(rows.last().unwrap()["path"].as_str().unwrap()),
        h.join(".zcode/AGENTS.md")
    );
    assert_eq!(rows.last().unwrap()["exists"], false);

    assert!(
        open(&apps, h, rows.last().unwrap()["path"].as_str().unwrap())
            .unwrap_err()
            .contains("未找到")
    );
    assert!(open(&apps, h, "/etc/hosts").is_err());
    assert!(!h.join(".zcode").exists()); // never created

    // Grok can be told not to read `~/.claude`; its own file counts under its exact name.
    std::fs::create_dir_all(h.join(".grok")).unwrap();
    std::fs::write(
        h.join(".grok/config.toml"),
        "[compat.claude]\nagents = false\n",
    )
    .unwrap();
    std::fs::write(h.join(".grok/Agents.md"), "rules").unwrap();
    let listed = list(&apps, &[], h, &json!({"preset": "off"}), None);
    let readers = |file: &str| {
        let rows = listed["files"].as_array().unwrap();
        let row = rows
            .iter()
            .find(|row| Path::new(row["path"].as_str().unwrap()) == h.join(file));
        row.map(|row| row["readers"].clone())
    };
    assert_eq!(readers(".claude/CLAUDE.md"), Some(json!(["Claude Code"])));
    assert_eq!(readers(".grok/Agents.md"), Some(json!(["Grok"])));
    assert_eq!(readers(".grok/AGENTS.md"), None);
}

#[test]
fn the_block_goes_once_into_each_connected_app_and_leaves_the_rest_untouched() {
    let home = tempfile::tempdir().unwrap();
    let base = home.path().canonicalize().unwrap();
    let h = base.as_path();
    let app = |id, label, root: &str| App {
        key: id,
        id,
        label,
        root: h.join(root),
    };
    let claude = app("claude", "Claude Code", ".claude");
    let grok = app("grok", "Grok", ".grok");
    let codex = app("codex", "Codex", ".codex");
    let installed = [
        app("claude", "Claude Code", ".claude"),
        app("grok", "Grok", ".grok"),
        app("codex", "Codex", ".codex"),
    ];
    std::fs::create_dir_all(h.join(".claude")).unwrap();
    std::fs::create_dir_all(h.join(".grok")).unwrap();
    let own = "# 我的规则\n\n- 保留\n";
    std::fs::write(h.join(".claude/CLAUDE.md"), own).unwrap();
    // A block left in a file no connected app needs any more is taken out.
    std::fs::write(
        h.join(".grok/AGENTS.md"),
        format!("grok\n\n{}\n", block("旧")),
    )
    .unwrap();
    let backups = std::cell::RefCell::new(Vec::new());
    let backup = |path: &Path, _: &[u8]| {
        backups.borrow_mut().push(path.to_owned());
        Ok(())
    };
    let connected = [claude, grok, codex];
    let split = json!({"preset": "split"});
    let text = text_of(&split, "split").unwrap();
    assert!(text.contains("只在用户要求时开会") && !text.contains("boss 可以开 AgentNave 会议室"));
    assert!(
        text.contains("须用户本人对当前任务指明") && !text.contains("由 boss 在计划确认后决定")
    );
    let meetings = json!({"preset": "split", "split_options": {"meetings": true}});
    let meetings = text_of(&meetings, "split").unwrap();
    assert!(
        meetings.contains("boss 可以开 AgentNave 会议室")
            && !meetings.contains("只在用户要求时开会")
    );
    let parallel_writes = json!({"preset": "split", "split_options": {"parallel_writes": true}});
    let parallel_writes = text_of(&parallel_writes, "split").unwrap();
    assert!(
        parallel_writes.contains("由 boss 在计划确认后决定")
            && !parallel_writes.contains("须用户本人对当前任务指明")
    );
    let lead = &catalog::catalog()["switches"]["lead_only"];
    let lead_asked = lead["when_false"].as_str().unwrap();
    let lead_always = lead["when_true"].as_str().unwrap();
    let meetings_head = catalog::section("meetings_only_head");
    let meetings_tail = catalog::section("meetings_only_tail");
    let split_meetings_asked = catalog::section("meetings_when_asked");
    assert!(text.contains(lead_asked) && !text.contains(lead_always));
    for mode in ["split", "decision"] {
        let lead = text_of(&json!({"preset": mode, "lead_only": true}), mode).unwrap();
        assert!(lead.contains(lead_always) && !lead.contains(lead_asked));
    }
    let meetings_only_doc = json!({
        "preset": "meetings",
        "lead_only": true,
        "enabled_roles": ["explorer", "worker", "worker_writing"],
        "image_generation": {"provider": "codex", "model": "chat"}
    });
    let plain_meetings = format!("{meetings_head}{split_meetings_asked}{meetings_tail}");
    let parts = &presets(&meetings_only_doc)["meetings_parts"];
    for (on, key) in [(false, "meetings_asked"), (true, "meetings_own")] {
        let doc = json!({"preset":"meetings", "meetings_options":{"meetings":on}});
        assert_eq!(
            text_of(&doc, "meetings").unwrap(),
            format!(
                "{}{}{}",
                parts["head"].as_str().unwrap(),
                parts[key].as_str().unwrap(),
                parts["tail"].as_str().unwrap()
            )
        );
    }
    let meetings_only = text_of(&meetings_only_doc, "meetings").unwrap();
    assert_eq!(meetings_only, plain_meetings);
    assert_eq!(
        presets(&meetings_only_doc)["meetings"],
        json!(plain_meetings)
    );
    assert_eq!(presets(&meetings_only_doc)["meeting"], Value::Null);
    assert!(!meetings_only.contains("explorer-easy"));
    assert!(!meetings_only.contains("worker-writing-easy"));
    assert!(!meetings_only.contains("image-generator"));
    assert!(!meetings_only.contains(lead_asked) && !meetings_only.contains(lead_always));
    for mode in ["meetings", "split", "decision"] {
        assert!(
            !text_of(&json!({"preset": mode}), mode)
                .unwrap()
                .contains("开会默认")
        );
    }
    let partial_seats = "\n- 开会默认 4 席：Codex CLI（provider=`codex`）、Antigravity CLI（provider=`antigravity`），其余由 boss 选；同一个 CLI 或模型可以占多席。用户点名的成员和人数优先，超过 6 席须用户指定。";
    let doc_partial = json!({
        "preset": "meetings",
        "custom": "用户自写规则",
        "enabled_roles": ["explorer"],
        "meeting": {
            "count": 4,
            "seats": [
                {"provider": "codex", "model": "gpt-6.1-sol", "effort": "high"},
                null,
                {"provider": "antigravity", "model": "gemini-3.8-flash"}
            ]
        }
    });
    assert_eq!(
        text_of(&doc_partial, "meetings").unwrap(),
        format!("{meetings_head}{split_meetings_asked}{partial_seats}{meetings_tail}")
    );
    assert!(text_of(&doc_partial, "split").unwrap().contains(&format!(
        "{split_meetings_asked}{partial_seats}{}\n- 通用探索",
        catalog::section("dispatch_split")
    )));
    assert!(
        text_of(&doc_partial, "decision")
            .unwrap()
            .contains(&format!(
                "{split_meetings_asked}{partial_seats}{}",
                catalog::section("dispatch_decision")
            ))
    );
    assert!(
        !text_of(&doc_partial, "custom")
            .unwrap()
            .contains("开会默认")
    );
    let all_seats = "\n- 开会默认 2 席：Codex CLI（provider=`codex`）、Codex CLI（provider=`codex`）；同一个 CLI 或模型可以占多席。用户点名的成员和人数优先，超过 6 席须用户指定。";
    let doc_all = json!({
        "meeting": {
            "count": 2,
            "seats": [
                {"provider": "codex", "model": "gpt-6.1-sol", "effort": "high"},
                {"provider": "codex", "model": "gpt-6.1-sol"}
            ]
        }
    });
    for mode in ["meetings", "split", "decision"] {
        let generated = text_of(&doc_all, mode).unwrap();
        assert!(generated.contains(all_seats) && !generated.contains("其余由 boss 选"));
    }
    let no_seats = "\n- 开会默认 5 席，成员由 boss 选；同一个 CLI 或模型可以占多席。用户点名的成员和人数优先，超过 6 席须用户指定。";
    for doc_none in [
        json!({"meeting": {"count": 5}}),
        json!({"meeting": {"count": 5, "seats": [null, null]}}),
    ] {
        for mode in ["meetings", "split", "decision"] {
            assert!(text_of(&doc_none, mode).unwrap().contains(no_seats));
        }
    }
    assert!(sync(&installed, &connected, h, &split, None, &[], &backup, false).is_empty());
    let claude_md = std::fs::read_to_string(h.join(".claude/CLAUDE.md")).unwrap();
    assert_eq!(
        claude_md,
        format!("# 我的规则\n\n- 保留\n\n{}\n", block(&text))
    );
    // Grok reads Claude's file too, so its own carries no second copy.
    assert_eq!(
        std::fs::read_to_string(h.join(".grok/AGENTS.md")).unwrap(),
        "grok\n"
    );
    assert!(
        std::fs::read_to_string(h.join(".codex/AGENTS.md"))
            .unwrap()
            .contains(START)
    );
    let listed = list(&installed, &connected, h, &split, None);
    let current: Vec<_> = listed["files"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|row| row["current"] == true)
        .map(|row| row["path"].clone())
        .collect();
    assert_eq!(
        current,
        [
            json!(h.join(".claude/CLAUDE.md")),
            json!(h.join(".codex/AGENTS.md"))
        ]
    );

    // Unchanged settings write nothing; turning it off restores every file as it was.
    backups.borrow_mut().clear();
    assert!(sync(&installed, &connected, h, &split, None, &[], &backup, false).is_empty());
    assert!(backups.borrow().is_empty());
    assert!(
        sync(
            &installed,
            &connected,
            h,
            &json!({"preset": "off"}),
            None,
            &[],
            &backup,
            false
        )
        .is_empty()
    );
    assert_eq!(
        std::fs::read_to_string(h.join(".claude/CLAUDE.md")).unwrap(),
        own
    );
    assert!(!h.join(".codex/AGENTS.md").exists());

    // Neither file exists yet: Grok would read the one created for Claude, so it gets no other.
    std::fs::remove_file(h.join(".claude/CLAUDE.md")).unwrap();
    std::fs::remove_file(h.join(".grok/AGENTS.md")).unwrap();
    assert!(sync(&installed, &connected, h, &split, None, &[], &backup, false).is_empty());
    assert!(h.join(".claude/CLAUDE.md").is_file());
    assert!(!h.join(".grok/AGENTS.md").exists());
    // A lone marker is left for the user rather than guessed at.
    let broken = format!("mine\n{START}\nold\n");
    std::fs::write(h.join(".codex/AGENTS.md"), &broken).unwrap();
    let failures = sync(&installed, &connected, h, &split, None, &[], &backup, false);
    assert_eq!(failures.len(), 1);
    assert_eq!(failures[0]["path"], json!(h.join(".codex/AGENTS.md")));
    assert_eq!(
        std::fs::read_to_string(h.join(".codex/AGENTS.md")).unwrap(),
        broken
    );

    // Adding and removing the block leaves the user's own spacing as it was.
    for own in ["我的规则\n\n\n", "我的规则\n", "我的规则\r\n"] {
        let added = splice(own, Some("x")).unwrap();
        assert_eq!(splice(&added, None).unwrap(), own);
    }
    let resaved = splice("我的规则\n", Some("x"))
        .unwrap()
        .replace('\n', "\r\n");
    assert_eq!(splice(&resaved, None).unwrap(), "我的规则\r\n");
    let alone = splice("", Some("x")).unwrap().replace('\n', "\r\n");
    assert_eq!(splice(&alone, None).unwrap(), "");
    // A file a moved host read before still loses its block.
    let moved = h.join("old-root/AGENTS.md");
    std::fs::create_dir_all(moved.parent().unwrap()).unwrap();
    std::fs::write(&moved, format!("old\n\n{}\n", block("旧"))).unwrap();
    sync(
        &installed,
        &connected,
        h,
        &json!({"preset": "off"}),
        None,
        std::slice::from_ref(&moved),
        &backup,
        false,
    );
    assert_eq!(std::fs::read_to_string(&moved).unwrap(), "old\n");

    assert!(check_custom("<!-- AGENTNAVE:END -->").is_err());
    assert_eq!(text_of(&json!({"custom": "  "}), "custom"), None);
}

#[test]
fn each_boss_gets_its_own_mode_and_apps_sharing_a_file_get_one() {
    let home = tempfile::tempdir().unwrap();
    let h = &home.path().canonicalize().unwrap();
    let app = |id, label, root: &str| App {
        key: id,
        id,
        label,
        root: h.join(root),
    };
    let apps = [
        app("claude", "Claude Code", ".claude"),
        app("codex", "Codex", ".codex"),
        app("grok", "Grok", ".grok"),
        app("zcode", "ZCode", ".zcode"),
    ];
    let backup = |_: &Path, _: &[u8]| Ok(());
    let document = json!({"version": 1, "preset": "off", "custom": "我的规则",
        "apps": {"claude": "split", "grok": "decision", "codex": "custom"}});
    assert!(sync(&apps, &apps, h, &document, None, &[], &backup, false).is_empty());

    // Grok reads Claude's file, so it runs on the first app's mode rather than a second block.
    let shared = catalog::section("shared");
    let dispatch_decision = catalog::section("dispatch_decision");
    let claude = std::fs::read_to_string(h.join(".claude/CLAUDE.md")).unwrap();
    assert!(claude.contains(shared) && !claude.contains(dispatch_decision));
    assert!(!h.join(".grok/AGENTS.md").exists());
    let codex = std::fs::read_to_string(h.join(".codex/AGENTS.md")).unwrap();
    assert!(codex.contains("我的规则") && !codex.contains(shared));
    // ZCode has no mode of its own and follows the default.
    assert!(!h.join(".zcode/AGENTS.md").exists());

    let listed = list(&apps, &apps, h, &document, None);
    assert_eq!(
        listed["bosses"]
            .as_array()
            .unwrap()
            .iter()
            .map(|boss| boss["labels"].clone())
            .collect::<Vec<_>>(),
        [
            json!(["Claude Code", "Grok"]),
            json!(["Codex"]),
            json!(["ZCode"])
        ]
    );
    for row in listed["files"].as_array().unwrap() {
        assert_eq!(row["target"], row["current"], "{row}");
    }

    let valid = crate::members::validate_orchestration;
    assert!(valid(&document).is_ok());
    assert!(valid(&json!({"version": 1, "preset": "off", "apps": {"codex": "fast"}})).is_err());
    assert!(valid(&json!({"version": 1, "preset": "off", "apps": {"codex": "custom"}})).is_err());
    let image = |seat| json!({"version": 1, "preset": "off", "image_generation": seat});
    assert!(
        valid(&image(
            json!({"provider": "codex", "model": "m", "effort": "high"})
        ))
        .is_ok()
    );
    assert!(valid(&image(json!({"easy": {"provider": "codex", "model": "m"}}))).is_err());
    assert!(valid(&image(json!({"provider": "codex", "model": " "}))).is_err());
    assert!(
        valid(&image(
            json!({"provider": "codex", "model": "m", "effort": 1})
        ))
        .is_err()
    );
    let meeting = |m| json!({"version": 1, "preset": "meetings", "meeting": m});
    let seat = json!({"provider": "codex", "model": "m", "effort": "high"});
    assert!(valid(&meeting(json!({"count": 2, "seats": [&seat, &seat]}))).is_ok());
    assert!(valid(&meeting(json!({"count": 6, "seats": [null, &seat]}))).is_ok());
    assert!(valid(&meeting(json!({"count": 3}))).is_ok());
    assert!(valid(&meeting(json!({"count": 1}))).is_err());
    assert!(valid(&meeting(json!({"count": 7}))).is_err());
    assert!(valid(&meeting(json!({"count": 2, "seats": [null, null, null]}))).is_err());
    assert!(valid(&meeting(json!({"seats": [null]}))).is_err());
    assert!(valid(&meeting(json!({"count": 3, "members": ["codex"]}))).is_err());
    assert!(
        valid(&meeting(
            json!({"count": 2, "seats": [{"provider": "unknown", "model": "m"}]})
        ))
        .is_err()
    );

    // Turning one boss off leaves the other's block alone.
    let document = json!({"preset": "off", "custom": "我的规则", "apps": {"codex": "custom"}});
    assert!(sync(&apps, &apps, h, &document, None, &[], &backup, false).is_empty());
    assert!(!h.join(".claude/CLAUDE.md").exists());
    assert!(h.join(".codex/AGENTS.md").exists());

    // Claude joining Grok's file later does not undo the mode already set on Grok.
    let document = json!({"preset": "off", "apps": {"grok": "split"}});
    assert!(sync(&apps, &apps, h, &document, None, &[], &backup, false).is_empty());
    let claude = std::fs::read_to_string(h.join(".claude/CLAUDE.md")).unwrap();
    assert!(claude.contains(shared));
}

#[test]
fn a_held_sync_keeps_the_old_block_until_the_service_catches_up() {
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path().canonicalize().unwrap();
    let h = home.as_path();
    let app = |key: &'static str, root: &str| App {
        key,
        id: key,
        label: key,
        root: h.join(root),
    };
    let apps = [app("claude", ".claude"), app("codex", ".codex")];
    let backup = |_: &Path, _: &[u8]| Ok(());
    let split = json!({"preset": "split"});
    std::fs::create_dir_all(h.join(".claude")).unwrap();
    std::fs::create_dir_all(h.join(".codex")).unwrap();
    let old = format!("{}\n", block("旧"));
    std::fs::write(h.join(".claude/CLAUDE.md"), &old).unwrap();
    std::fs::write(h.join(".codex/AGENTS.md"), &old).unwrap();

    let failures = sync(&apps, &apps, h, &split, None, &[], &backup, true);
    assert_eq!(failures.len(), 2);
    assert_eq!(
        std::fs::read_to_string(h.join(".claude/CLAUDE.md")).unwrap(),
        old
    );

    // Turning the block off does not wait: no tool argument depends on its absence.
    let off = json!({"preset": "off"});
    assert!(sync(&apps, &apps, h, &off, None, &[], &backup, true).is_empty());
    assert!(!h.join(".claude/CLAUDE.md").exists());

    // Once the service caught up the block goes in, and holding again reports nothing.
    assert!(sync(&apps, &apps, h, &split, None, &[], &backup, false).is_empty());
    assert!(sync(&apps, &apps, h, &split, None, &[], &backup, true).is_empty());
}

#[test]
fn role_switches_remove_generated_seats_without_losing_bindings_or_custom_text() {
    let mut document = json!({"preset":"split", "enabled_roles":["worker_writing"],
        "worker_writing":{"easy":{"provider":"claude","model":"haiku"}},
        "worker":{"hard":{"provider":"codex","model":"gpt"}}});
    let generated = text_of(&document, "split").unwrap();
    assert!(generated.contains("worker-writing-easy"));
    assert!(generated.contains("worker-writing-hard"));
    assert!(!generated.contains("`worker-hard`"));
    assert!(!generated.contains("worker-frontend"));
    assert!(!generated.contains("explorer-web"));
    assert!(generated.contains("同难度专项优先"));
    assert!(!generated.contains("-medium"));
    // A bound medium seat changes its group's line only; the custom text drops it with the seat.
    let line = "简单用 `worker-writing-easy`，中等用 `worker-writing-medium`，困难用 `worker-writing-hard`。";
    document["worker_writing"]["medium"] = json!({"provider":"codex","model":"gpt"});
    let with_medium = text_of(&document, "split").unwrap();
    assert!(with_medium.contains(line));
    assert_eq!(
        with_medium.replace("，中等用 `worker-writing-medium`", ""),
        generated
    );
    document["custom"] = json!(format!("{with_medium}\n用户正文"));
    document["worker_writing"]
        .as_object_mut()
        .unwrap()
        .remove("medium");
    let dropped = text_of(&document, "custom").unwrap();
    assert!(!dropped.contains("-medium") && dropped.contains("worker-writing-hard"));
    assert!(dropped.contains("用户正文"));
    document["custom"] = json!(format!(
        "{generated}\n- 本偏好不决定何时评审，用户要求或其规则要求时才评审。评审时有 agentnave-review Skill 就按它定级、选工位，不另派 Explorer；没有时派 Explorer，不交给写这段代码的 Worker，尽量换模型。\n用户自写要求：保留引用来源。"
    ));
    document["enabled_roles"] = json!([]);
    let custom = text_of(&document, "custom").unwrap();
    assert!(!custom.contains("worker-writing"));
    assert!(!custom.contains("Explorer"));
    assert!(!custom.contains("Worker"));
    assert!(custom.contains("再不行由 boss 评审"));
    assert!(custom.contains("用户自写要求：保留引用来源。"));
    assert_eq!(document["worker_writing"]["easy"]["model"], "haiku");
    document["image_generation"] = json!({"provider":"codex","model":"chat"});
    assert!(
        text_of(&document, "custom")
            .unwrap()
            .contains("image-generator")
    );
}

#[test]
fn image_rules_follow_the_optional_seat_and_clear_copied_custom_text() {
    let mut document = json!({"preset": "split"});
    assert!(
        !text_of(&document, "split")
            .unwrap()
            .contains("image-generator")
    );
    document["image_generation"] = json!({"provider": "codex", "model": "chat"});
    let generated = text_of(&document, "split").unwrap();
    assert_eq!(generated.matches("image-generator").count(), 1);
    document["custom"] = json!(generated);
    assert_eq!(
        text_of(&document, "custom")
            .unwrap()
            .matches("image-generator")
            .count(),
        1
    );
    document["image_generation"] = Value::Null;
    assert!(
        !text_of(&document, "custom")
            .unwrap()
            .contains("image-generator")
    );
    assert!(
        !presets(&document)["split"]
            .as_str()
            .unwrap()
            .contains("image-generator")
    );
    assert!(text_of(&document, "off").is_none());
}

#[test]
fn image_rule_is_hidden_from_its_own_cli_and_shared_readers() {
    let home = tempfile::tempdir().unwrap();
    let h = home.path();
    let app = |id, root: &str| App {
        key: id,
        id,
        label: id,
        root: h.join(root),
    };
    let apps = [
        app("codex", ".codex"),
        app("claude", ".claude"),
        app("grok", ".grok"),
        app("workbuddy", ".workbuddy"),
    ];
    let mut document =
        json!({"preset": "split", "image_generation": {"provider": "codex", "model": "chat"}});
    let rows = wanted(&apps, h, &document, None);
    for (path, text) in &rows {
        assert_eq!(
            text.contains("image-generator"),
            !path.starts_with(h.join(".codex"))
        );
    }
    document["image_generation"]["provider"] = json!("claude");
    let rows = wanted(&apps, h, &document, None);
    assert!(
        rows.iter()
            .find(|(p, _)| p.starts_with(h.join(".claude")))
            .is_some_and(|(_, text)| !text.contains("image-generator"))
    );
    assert!(
        rows.iter()
            .find(|(p, _)| p.starts_with(h.join(".codex")))
            .unwrap()
            .1
            .contains("image-generator")
    );
    document["image_generation"]["provider"] = json!("codebuddy");
    assert!(
        wanted(&apps, h, &document, None)
            .iter()
            .find(|(p, _)| p.starts_with(h.join(".workbuddy")))
            .is_some_and(|(_, text)| !text.contains("image-generator"))
    );
}

#[test]
fn image_rule_and_meeting_seats_distinguish_claude_accounts() {
    let valid = crate::members::validate_orchestration;
    assert!(
        valid(&json!({
            "version": 1, "preset": "meetings",
            "meeting": {"count": 2, "seats": [{"provider": "claude", "account": "a1"}, {"provider": "claude"}]}
        }))
        .is_ok()
    );
    assert!(
        valid(&json!({
            "version": 1, "preset": "meetings",
            "meeting": {"count": 2, "seats": [{"provider": "codex", "account": "a1"}]}
        }))
        .is_err()
    );

    let meeting_doc = json!({
        "preset": "meetings",
        "meeting": {"count": 2, "seats": [{"provider": "claude", "account": "a1"}, {"provider": "claude"}]}
    });
    let line = catalog::meeting_line(&meeting_doc).unwrap();
    assert!(line.contains("Claude Code（provider=`claude`、account=`a1`）"));
    assert!(line.contains("、Claude Code（provider=`claude`）"));
    let fallback_meeting_doc = json!({
        "preset": "meetings",
        "meeting": {
            "count": 2,
            "seats": [
                {
                    "provider": "claude",
                    "account": "a1",
                    "fallbacks": [{"provider": "codex"}, {"provider": "claude"}]
                },
                {"provider": "codex"}
            ]
        }
    });
    let fallback_line = catalog::meeting_line(&fallback_meeting_doc).unwrap();
    assert!(
        fallback_line.contains(
            "Claude Code（provider=`claude`、account=`a1`）（备选：Codex CLI（provider=`codex`） → Claude Code（provider=`claude`））"
        ),
        "{fallback_line}"
    );
    let legacy_doc = json!({
        "preset": "meetings",
        "meeting": {"count": 2, "seats": [{"provider": "claude"}, {"provider": "codex"}]}
    });
    assert!(
        catalog::meeting_line(&legacy_doc)
            .unwrap()
            .contains("Claude Code（provider=`claude`）、Codex CLI（provider=`codex`）")
    );

    let home = tempfile::tempdir().unwrap();
    let h = home.path();
    let apps = [
        App {
            key: "claude",
            id: "claude",
            label: "Claude",
            root: h.join(".claude"),
        },
        App {
            key: "claude@a1",
            id: "claude",
            label: "Claude（工作）",
            root: h.join(".claude-a1"),
        },
        App {
            key: "claude@a2",
            id: "claude",
            label: "Claude（个人）",
            root: h.join(".claude-a2"),
        },
    ];
    let has_image = |rows: &[(PathBuf, String)], dir: &str| {
        rows.iter()
            .find(|(p, _)| p.starts_with(h.join(dir)))
            .unwrap()
            .1
            .contains("image-generator")
    };

    // Named account a1: hidden from claude@a1, visible to default claude and claude@a2.
    let doc = json!({
        "preset": "split",
        "image_generation": {"provider": "claude", "account": "a1", "model": "chat"}
    });
    let rows = wanted(&apps, h, &doc, None);
    assert!(has_image(&rows, ".claude"));
    assert!(!has_image(&rows, ".claude-a1"));
    assert!(has_image(&rows, ".claude-a2"));

    // Default account (no account): hidden from default claude and every named claude account.
    let default_doc = json!({
        "preset": "split",
        "image_generation": {"provider": "claude", "model": "chat"}
    });
    let rows = wanted(&apps, h, &default_doc, None);
    assert!(!has_image(&rows, ".claude"));
    assert!(!has_image(&rows, ".claude-a1"));
    assert!(!has_image(&rows, ".claude-a2"));

    // Primary default + fallback a1: visible to default claude and claude@a2, hidden from claude@a1.
    let fallback_doc = json!({
        "preset": "split",
        "image_generation": {
            "provider": "claude",
            "model": "chat",
            "fallbacks": [{"provider": "claude", "account": "a1", "model": "chat"}]
        }
    });
    let rows = wanted(&apps, h, &fallback_doc, None);
    assert!(has_image(&rows, ".claude"));
    assert!(!has_image(&rows, ".claude-a1"));
    assert!(has_image(&rows, ".claude-a2"));
}

#[test]
fn custom_copies_learn_that_no_worktree_means_serial_writes() {
    let shared = catalog::section("shared");
    let parallel = catalog::section("parallel_writes_by_boss");
    let old = "前提是各单元互不依赖、各用独立 worktree，做不到就串行。\n计划确认后，互不依赖的写入步骤并行派给多个可写工位，boss 合入当前分支。";
    let migrated = roles::migrate_legacy(old);
    assert!(migrated.contains("项目规定不建 worktree（如要求直接在 main 修改）时也算做不到"));
    assert!(migrated.contains("各用独立的隔离目录，做不到就串行；项目规定不建 worktree"));
    assert!(migrated.contains("各用独立的隔离目录并行派给多个可写工位"));
    assert!(!migrated.contains("独立 worktree"));
    let user_text = "我自己写：各用独立 worktree 并行。";
    assert_eq!(roles::migrate_legacy(user_text), user_text);
    assert_eq!(roles::migrate_legacy(&migrated), migrated);
    assert_eq!(roles::migrate_legacy(shared), shared);
    assert_eq!(roles::migrate_legacy(parallel), parallel);

    let rules = catalog::catalog();
    assert_eq!(
        rules
            .as_object()
            .unwrap()
            .keys()
            .map(String::as_str)
            .collect::<Vec<_>>(),
        [
            "enabled_roles",
            "meeting_defaults",
            "order",
            "sections",
            "switches",
            "t3_only",
            "t3_order"
        ]
    );
    assert_eq!(
        rules["order"]
            .as_object()
            .unwrap()
            .keys()
            .map(String::as_str)
            .collect::<Vec<_>>(),
        ["decision", "meetings", "split"]
    );
    let lead = &rules["switches"]["lead_only"];
    assert!(lead["replaces_in"].as_array().unwrap().iter().all(|name| {
        catalog::section(name.as_str().unwrap()).contains(lead["when_false"].as_str().unwrap())
    }));
    // The shared tray display names and rule defaults must not drift.
    let page = include_str!("../../ui/provider-health.js");
    let (_, rest) = page.split_once("const PROVIDER_NAMES = {").expect("table");
    let (body, _) = rest.split_once("};").expect("end of table");
    let shown: Vec<(&str, &str)> = body
        .lines()
        .filter_map(|line| line.trim().trim_end_matches(',').split_once(':'))
        .map(|(id, name)| (id.trim(), name.trim().trim_matches('"')))
        .collect();
    assert_eq!(shown.len(), crate::providers::PROVIDERS.len());
    for (provider, name) in shown {
        assert_eq!(
            rules["meeting_defaults"]["provider_names"][provider].as_str(),
            Some(name)
        );
    }
}

#[test]
fn split_and_decision_share_body_and_switches_with_distinct_dispatch_tails() {
    let section = catalog::section;
    let lead = &catalog::catalog()["switches"]["lead_only"];
    let (asked, always) = (
        lead["when_false"].as_str().unwrap(),
        lead["when_true"].as_str().unwrap(),
    );
    let image = json!({"provider": "claude", "model": "m"});
    let image_line = section("image_generation");
    let doc = |mode: &str| {
        json!({"preset": mode, "enabled_roles": [], "image_generation": image,
        "decision_options": {"parallel_writes": true, "meetings": true}})
    };
    assert_eq!(
        text_of(&doc("split"), "split").unwrap(),
        format!(
            "{}{}{}{}{}{image_line}",
            section("shared"),
            section("parallel_writes_when_asked"),
            section("shared_checks"),
            section("meetings_when_asked"),
            section("dispatch_split"),
        )
    );
    assert_eq!(
        text_of(
            &json!({"preset": "split", "enabled_roles": [], "image_generation": image,
                "split_options": {"parallel_writes": true, "meetings": true}}),
            "split"
        )
        .unwrap(),
        format!(
            "{}{}{}{}{}{image_line}",
            section("shared"),
            section("parallel_writes_by_boss"),
            section("shared_checks"),
            section("meetings_on_tradeoffs"),
            section("dispatch_split"),
        )
    );
    assert_eq!(
        text_of(&doc("meetings"), "meetings").unwrap(),
        format!(
            "{}{}{}",
            section("meetings_only_head"),
            section("meetings_when_asked"),
            section("meetings_only_tail")
        )
    );
    for mode in ["off", "meetings", "split", "decision", "custom"] {
        assert!(PRESETS.contains(&mode));
    }
    assert!(!PRESETS.contains(&"parallel"));
    assert_eq!(text_of(&json!({"preset": "off"}), "off"), None);
    assert_eq!(text_of(&json!({"preset": "parallel"}), "parallel"), None);

    // Decision shares `shared` + the two options + meeting defaults + `dispatch_decision`; no
    // fixed group lines and no fixed image line even when an image seat is bound.
    let with = |options: Value| {
        json!({"preset": "decision", "enabled_roles": ["explorer", "worker"],
            "image_generation": image, "decision_options": options})
    };
    let decision_text = |parallel: &str, meetings: &str| {
        format!(
            "{}{}{}{}{}",
            section("shared"),
            section(parallel),
            section("shared_checks"),
            section(meetings),
            section("dispatch_decision"),
        )
    };
    let default = text_of(&with(json!({})), "decision").unwrap();
    assert_eq!(
        default,
        decision_text("parallel_writes_when_asked", "meetings_when_asked")
    );
    assert!(!default.contains("explorer-easy") && !default.contains(image_line));
    assert!(!default.contains("`seat` 用 `image-generator`"));
    assert_eq!(
        text_of(&with(json!({"parallel_writes": true})), "decision").unwrap(),
        decision_text("parallel_writes_by_boss", "meetings_when_asked")
    );
    assert_eq!(
        text_of(&with(json!({"meetings": true})), "decision").unwrap(),
        decision_text("parallel_writes_when_asked", "meetings_on_tradeoffs")
    );
    assert!(default.contains(asked) && !default.contains(always));
    let mut lead_only = with(json!({}));
    lead_only["lead_only"] = json!(true);
    let lead_only = text_of(&lead_only, "decision").unwrap();
    assert!(lead_only.contains(always) && !lead_only.contains(asked));
    let mut meeting = with(json!({}));
    meeting["meeting"] = json!({"count": 4});
    assert!(text_of(&meeting, "decision").unwrap().contains(&format!(
        "{}{}{}",
        section("meetings_when_asked"),
        "\n- 开会默认 4 席，成员由 boss 选；同一个 CLI 或模型可以占多席。用户点名的成员和人数优先，超过 6 席须用户指定。",
        section("dispatch_decision"),
    )));
    // Payload drops parallel keys and gives split and decision matching part shapes.
    let payload = presets(&json!({"preset": "split"}));
    assert!(payload.get("parallel").is_none() && payload.get("parallel_base").is_none());
    assert!(payload["role_base"].get("split").is_some());
    assert!(payload["role_base"].get("parallel").is_none());
    for (key, tail) in [
        ("split_parts", "dispatch_split"),
        ("decision_parts", "dispatch_decision"),
    ] {
        let parts = &payload[key];
        assert_eq!(parts["base"], section("shared"));
        assert_eq!(
            parts["parallel_writes_asked"],
            section("parallel_writes_when_asked")
        );
        assert_eq!(
            parts["parallel_writes_own"],
            section("parallel_writes_by_boss")
        );
        assert_eq!(parts["checks"], section("shared_checks"));
        assert_eq!(parts["meetings_asked"], section("meetings_when_asked"));
        assert_eq!(parts["meetings_own"], section("meetings_on_tradeoffs"));
        assert_eq!(parts["tail"], section(tail));
    }
}

#[test]
fn the_decision_mode_is_per_boss_and_shared_by_readers_of_one_file() {
    let home = tempfile::tempdir().unwrap();
    let h = &home.path().canonicalize().unwrap();
    let app = |id, label, root: &str| App {
        key: id,
        id,
        label,
        root: h.join(root),
    };
    // Grok reads Claude's file, so the two share one mode.
    let apps = [
        app("claude", "Claude Code", ".claude"),
        app("grok", "Grok", ".grok"),
        app("codex", "Codex", ".codex"),
    ];
    let document =
        json!({"version": 1, "preset": "off", "apps": {"grok": "decision", "codex": "split"}});
    assert_eq!(
        effective(&apps, h, &document),
        json!({"claude": "decision", "grok": "decision", "codex": "split"})
    );
    let backup = |_: &Path, _: &[u8]| Ok(());
    assert!(sync(&apps, &apps, h, &document, None, &[], &backup, false).is_empty());
    let claude = std::fs::read_to_string(h.join(".claude/CLAUDE.md")).unwrap();
    let codex = std::fs::read_to_string(h.join(".codex/AGENTS.md")).unwrap();
    assert!(claude.contains(catalog::section("dispatch_decision")));
    assert!(!codex.contains("决策模型") && codex.contains(catalog::section("dispatch_split")));
}

#[test]
fn t3_rule_follows_mode_for_claude_codex_antigravity_and_codebuddy_only_and_restores_cleanly() {
    let home = tempfile::tempdir().unwrap();
    let h = &home.path().canonicalize().unwrap();
    let app = |key: &'static str, id: &'static str, label: &'static str, root: &str| App {
        key,
        id,
        label,
        root: h.join(root),
    };
    let apps = [
        app("claude", "claude", "Claude Code", ".claude"),
        app(
            "claude@a1",
            "claude",
            "Claude（工作）",
            ".agentnave-accounts/claude/a1",
        ),
        app("codex", "codex", "Codex", ".codex"),
        app("grok", "grok", "Grok", ".grok"),
        app(
            "antigravity",
            "antigravity",
            "Antigravity",
            ".gemini/config",
        ),
        app("codebuddy", "codebuddy", "CodeBuddy", ".codebuddy"),
        app("zcode", "zcode", "ZCode", ".zcode"),
    ];
    // T3 orchestration on for the four CLIs AgentNave recognises in T3, not for Grok.
    let t3 = json!({"bosses": ["claude", "codex", "antigravity", "codebuddy"]});
    let boss_suffix = catalog::t3_suffix("split").unwrap();
    let decision_suffix = catalog::t3_suffix("decision").unwrap();
    let custom_suffix = catalog::t3_suffix("custom").unwrap();
    let non_t3_heading = catalog::section("t3_non_t3_heading");
    assert_eq!(non_t3_heading, "\n\n### 不在 T3 Code 里时这样派\n");
    assert_eq!(boss_suffix, custom_suffix);
    assert!(boss_suffix.starts_with("\n\n### 在 T3 Code 里这样派，不用上面的派法和工位\n\n"));
    assert!(boss_suffix.contains("不带任务先取 T3 工位"));
    assert!(decision_suffix.contains("由决策模型选工位"));
    assert!(boss_suffix.contains("用户点名 CLI、T3 账号或模型时"));
    assert!(decision_suffix.contains("用户点名 CLI、T3 账号或模型时"));
    assert!(catalog::t3_suffix("off").is_none());
    assert!(catalog::t3_suffix("meetings").is_none());
    let backup = |_: &Path, _: &[u8]| Ok(());

    // 1. Off mode + T3 active with no saved boss choice: nothing is selected, so NO block is written
    //    anywhere (never a heading-only block).
    let t3_default = json!({});
    let own_claude = "# 我的 Claude 规则\n";
    std::fs::create_dir_all(h.join(".claude")).unwrap();
    std::fs::write(h.join(".claude/CLAUDE.md"), own_claude).unwrap();
    let off = json!({"preset": "off"});
    assert!(wanted(&apps, h, &off, Some(&t3_default)).is_empty());
    assert!(
        sync(
            &apps,
            &apps,
            h,
            &off,
            Some(&t3_default),
            &[],
            &backup,
            false
        )
        .is_empty()
    );
    assert_eq!(
        std::fs::read_to_string(h.join(".claude/CLAUDE.md")).unwrap(),
        own_claude
    );
    assert!(!h.join(".agentnave-accounts/claude/a1/CLAUDE.md").exists());
    assert!(!h.join(".codex/AGENTS.md").exists());
    assert!(!h.join(".grok/AGENTS.md").exists());
    assert!(!h.join(".gemini/AGENTS.md").exists());
    assert!(!h.join(".codebuddy/CODEBUDDY.md").exists());
    assert!(!h.join(".zcode/AGENTS.md").exists());

    // 2. Meetings mode + T3 active: ordinary meetings block without any T3 heading or text.
    let meetings = json!({"preset": "meetings"});
    for (_, text) in wanted(&apps, h, &meetings, Some(&t3)) {
        assert!(!text.contains("### 不在 T3 Code 里时这样派"));
        assert!(!text.contains("### 在 T3 Code 里这样派"));
    }

    // 3. Grok alone (Claude not connected) is not selected, so it gets no T3 sectioning in split mode.
    let only_grok = [app("grok", "grok", "Grok", ".grok")];
    let grok_wanted = wanted(&only_grok, h, &json!({"preset": "split"}), Some(&t3));
    assert!(grok_wanted.iter().all(|(_, text)| {
        !text.contains("### 不在 T3 Code 里时这样派") && !text.contains("### 在 T3 Code 里这样派")
    }));

    // 4. Split and decision modes split dispatch into two h3 sections for Claude/Codex/Antigravity/CodeBuddy only;
    //    other hosts and T3-off stay verbatim without headings, and presets() carries
    //    non_t3_heading + mode-specific t3 suffixes.
    for (mode, dispatch_key, expected_suffix) in [
        ("split", "dispatch_split", &boss_suffix),
        ("decision", "dispatch_decision", &decision_suffix),
    ] {
        let doc = json!({"preset": mode});
        let plain = text_of(&doc, mode).unwrap();
        let payload = presets(&doc);
        assert!(!payload[mode].as_str().unwrap().contains("### "));
        assert_eq!(payload["non_t3_heading"].as_str(), Some(non_t3_heading));
        assert_eq!(payload["t3"][mode].as_str(), Some(expected_suffix.as_str()));
        let dispatch_section = catalog::section(dispatch_key);
        let expected_t3 = format!(
            "{}{expected_suffix}",
            plain.replacen(
                dispatch_section,
                &format!("{non_t3_heading}{dispatch_section}"),
                1
            )
        );
        assert!(!expected_t3.contains("\n\n\n"), "{mode} has triple newline");
        assert!(expected_t3.contains("\n\n### 不在 T3 Code 里时这样派\n\n- "));
        assert!(expected_t3.contains("\n\n### 在 T3 Code 里这样派，不用上面的派法和工位\n\n- "));
        for (_, text) in wanted(&apps, h, &doc, None) {
            assert_eq!(text, plain, "{mode} with T3 off must match plain");
        }
        let rows = wanted(&apps, h, &doc, Some(&t3));
        for (path, text) in &rows {
            let is_t3_reader = path.starts_with(h.join(".claude"))
                || path.starts_with(h.join(".agentnave-accounts/claude/a1"))
                || path.starts_with(h.join(".codex"))
                || path.starts_with(h.join(".gemini"))
                || path.starts_with(h.join(".codebuddy"));
            if is_t3_reader {
                assert_eq!(text, &expected_t3, "{mode} {path:?}");
            } else {
                assert_eq!(text, &plain, "{mode} {path:?}");
            }
        }
    }

    // Sync split + T3 active and verify rules::list reports current == target.
    let split_doc = json!({"preset": "split"});
    assert!(sync(&apps, &apps, h, &split_doc, Some(&t3), &[], &backup, false).is_empty());
    let listed = list(&apps, &apps, h, &split_doc, Some(&t3));
    for row in listed["files"].as_array().unwrap() {
        assert_eq!(row["target"], row["current"], "{row}");
    }
    let claude_split = std::fs::read_to_string(h.join(".claude/CLAUDE.md")).unwrap();
    assert!(claude_split.contains(own_claude));
    assert!(claude_split.contains("### 不在 T3 Code 里时这样派"));
    assert!(claude_split.contains(boss_suffix.as_str()));
    assert_eq!(claude_split.matches("### 在 T3 Code 里这样派").count(), 1);
    assert!(
        std::fs::read_to_string(h.join(".agentnave-accounts/claude/a1/CLAUDE.md"))
            .unwrap()
            .contains(boss_suffix.as_str())
    );
    assert!(
        std::fs::read_to_string(h.join(".codex/AGENTS.md"))
            .unwrap()
            .contains(boss_suffix.as_str())
    );
    assert!(
        std::fs::read_to_string(h.join(".gemini/AGENTS.md"))
            .unwrap()
            .contains(boss_suffix.as_str())
    );
    assert!(
        std::fs::read_to_string(h.join(".codebuddy/CODEBUDDY.md"))
            .unwrap()
            .contains(boss_suffix.as_str())
    );

    // 5. Custom mode: user body gets NO heading; blank line + T3 section appended for Claude/Codex,
    //    never stored in custom, and does not count against the 8000-character custom limit.
    let max_custom = "字".repeat(CUSTOM_LIMIT);
    assert!(check_custom(&max_custom).is_ok());
    let custom_doc = json!({"preset": "custom", "custom": max_custom, "enabled_roles": []});
    assert!(
        !text_of(&custom_doc, "custom")
            .unwrap()
            .contains("### 在 T3 Code 里这样派")
    );
    assert_eq!(
        presets(&custom_doc)["t3"]["custom"].as_str(),
        Some(custom_suffix.as_str())
    );
    let custom_rows = wanted(&apps, h, &custom_doc, Some(&t3));
    let codex_custom = custom_rows
        .iter()
        .find(|(path, _)| path == &h.join(".codex/AGENTS.md"))
        .unwrap();
    assert_eq!(codex_custom.1, format!("{max_custom}{custom_suffix}"));
    assert!(!codex_custom.1.contains("### 不在 T3 Code 里时这样派"));

    let empty_custom = json!({"preset": "custom", "custom": "   "});
    assert!(wanted(&apps, h, &empty_custom, Some(&t3)).is_empty());

    // 6. Turning T3 off removes both T3 headings while keeping the split block; switching to off
    //    restores CLAUDE.md to user's original content and removes empty files.
    assert!(sync(&apps, &apps, h, &split_doc, None, &[], &backup, false).is_empty());
    for file in [".claude/CLAUDE.md", ".codex/AGENTS.md"] {
        let content = std::fs::read_to_string(h.join(file)).unwrap();
        assert!(!content.contains("### 不在 T3 Code 里时这样派"));
        assert!(!content.contains("### 在 T3 Code 里这样派"));
    }
    assert!(sync(&apps, &apps, h, &off, None, &[], &backup, false).is_empty());
    assert_eq!(
        std::fs::read_to_string(h.join(".claude/CLAUDE.md")).unwrap(),
        own_claude
    );
    assert!(!h.join(".codex/AGENTS.md").exists());
    assert!(!h.join(".agentnave-accounts/claude/a1/CLAUDE.md").exists());
}

#[test]
fn t3_bosses_choose_who_gets_which_t3_section() {
    let home = tempfile::tempdir().unwrap();
    let h = &home.path().canonicalize().unwrap();
    let app = |id: &'static str, label: &'static str, root: &str| App {
        key: id,
        id,
        label,
        root: h.join(root),
    };
    let apps = [
        app("codex", "Codex", ".codex"),
        app("grok", "Grok", ".grok"),
        app("zcode", "ZCode", ".zcode"),
    ];
    let file = |rows: &[(PathBuf, String)], name: &str| {
        rows.iter()
            .find(|(path, _)| path == &h.join(name))
            .map(|(_, text)| text.clone())
    };
    let split = json!({"preset": "split"});
    let plain = text_of(&split, "split").unwrap();
    let with_t3 = {
        let suffix = catalog::t3_additions("split", true).unwrap();
        catalog::preset_text_for_t3(&split, "split", &suffix).unwrap()
    };
    assert_eq!(catalog::t3_additions("split", false), None);

    // Nothing saved: every CLI T3 orchestration supports that is on follows; Grok and Pi, which
    // AgentNave cannot tell apart inside T3, get no T3 rules.
    let rows = wanted(&apps, h, &split, Some(&json!({})));
    assert_eq!(file(&rows, ".codex/AGENTS.md"), Some(with_t3.clone()));
    assert_eq!(file(&rows, ".grok/AGENTS.md"), Some(plain.clone()));
    assert_eq!(file(&rows, ".zcode/AGENTS.md"), Some(plain.clone()));
    assert!(
        rows.iter()
            .all(|(_, text)| !text.contains("按 T3 自己的规则派"))
    );
    // A CLI that is off outside T3 is not selected by default.
    let codex_only = json!({"preset": "off", "apps": {"codex": "split"}});
    let rows = wanted(&apps, h, &codex_only, Some(&json!({})));
    assert!(file(&rows, ".codex/AGENTS.md").is_some());
    assert!(file(&rows, ".grok/AGENTS.md").is_none());

    // A saved choice replaces the default, however the general page is set; a saved grok from
    // before is ignored.
    let rows = wanted(&apps, h, &split, Some(&json!({"bosses": ["grok"]})));
    assert!(rows.iter().all(|(_, text)| text == &plain));
    let rows = wanted(
        &apps,
        h,
        &split,
        Some(&json!({"bosses": ["codex", "grok"]})),
    );
    assert_eq!(file(&rows, ".codex/AGENTS.md"), Some(with_t3.clone()));
    assert_eq!(file(&rows, ".grok/AGENTS.md"), Some(plain.clone()));
    let rows = wanted(&apps, h, &split, Some(&json!({"bosses": []})));
    assert!(rows.iter().all(|(_, text)| text == &plain));
    let meetings = json!({"preset": "meetings"});
    let meetings_text = text_of(&meetings, "meetings").unwrap();
    let rows = wanted(&apps, h, &meetings, Some(&json!({"bosses": ["codex"]})));
    assert!(rows.iter().all(|(_, text)| text == &meetings_text));

    // On in T3 but off outside it: only the T3 rules, with the authorization limited to T3.
    let off = json!({"preset": "off"});
    let rows = wanted(&apps, h, &off, Some(&json!({"bosses": ["codex", "grok"]})));
    assert_eq!(rows.len(), 1);
    let codex = file(&rows, ".codex/AGENTS.md").unwrap();
    assert_eq!(codex, catalog::t3_only_text(&off, &["codex"]));
    assert!(codex.contains("以上只对 T3 Code 里的 Codex CLI 适用"));
    assert!(codex.contains("\n\n### 在 T3 Code 里这样派\n\n- "));
    assert!(
        !codex.contains("不用上面的派法和工位") && !codex.contains("### 不在 T3 Code 里时这样派")
    );

    // A shared file read by Claude and Grok: only Claude's choice puts T3 sections in it, and the
    // T3-only authorization names the selected readers only.
    std::fs::create_dir_all(h.join(".claude")).unwrap();
    std::fs::write(h.join(".claude/CLAUDE.md"), "我的规则\n").unwrap();
    let shared = [
        app("claude", "Claude Code", ".claude"),
        app("grok", "Grok", ".grok"),
    ];
    let rows = wanted(&shared, h, &split, Some(&json!({})));
    assert_eq!(rows.len(), 1);
    assert_eq!(file(&rows, ".claude/CLAUDE.md"), Some(with_t3));
    let rows = wanted(&shared, h, &off, Some(&json!({"bosses": ["grok"]})));
    assert!(rows.is_empty());
    let rows = wanted(
        &shared,
        h,
        &off,
        Some(&json!({"bosses": ["claude", "grok"]})),
    );
    let claude = file(&rows, ".claude/CLAUDE.md").unwrap();
    assert!(claude.contains("以上只对 T3 Code 里的 Claude Code 适用；"));
    assert!(!claude.contains("Grok"));
}

#[cfg(unix)]
#[test]
fn rules_linked_to_another_row_of_the_app_are_written_and_listed_once() {
    use std::os::unix::fs::symlink;
    let home = tempfile::tempdir().unwrap();
    let h = &home.path().canonicalize().unwrap();
    let app = |key, label, root: &str| App {
        key,
        id: "claude",
        label,
        root: h.join(root),
    };
    for dir in [".claude", ".claude_personal", ".claude_other"] {
        std::fs::create_dir_all(h.join(dir)).unwrap();
    }
    std::fs::write(h.join(".claude/CLAUDE.md"), "# 我的规则\n").unwrap();
    std::fs::write(h.join("elsewhere.md"), "别处\n").unwrap();
    let personal = h.join(".claude_personal/CLAUDE.md");
    symlink(h.join(".claude/CLAUDE.md"), &personal).unwrap();
    symlink(h.join("elsewhere.md"), h.join(".claude_other/CLAUDE.md")).unwrap();
    let mut apps = [
        app("claude:personal", "Claude（个人）", ".claude_personal"),
        app("claude", "Claude", ".claude"),
        app("claude:other", "Claude（其他）", ".claude_other"),
    ];
    share_linked(&mut apps, h);
    let backup = |_: &Path, _: &[u8]| Ok(());
    for preset in ["split", "off"] {
        let document = json!({"version": 1, "preset": preset});
        let blocked = sync(&apps, &apps, h, &document, None, &[], &backup, false);
        // A link to a file no row reads directly is still left to the user.
        let blocked: Vec<_> = blocked.iter().map(|row| row["path"].clone()).collect();
        assert_eq!(blocked, [json!(h.join(".claude_other/CLAUDE.md"))]);
        let content = std::fs::read_to_string(h.join(".claude/CLAUDE.md")).unwrap();
        assert_eq!(
            content.matches(START).count(),
            usize::from(preset == "split")
        );
        assert!(personal.is_symlink());
        let listed = list(&apps, &apps, h, &document, None);
        let row = &listed["files"][0];
        assert_eq!(row["path"], json!(h.join(".claude/CLAUDE.md")));
        assert_eq!(row["readers"], json!(["Claude（个人）", "Claude"]));
        assert_eq!(listed["files"].as_array().unwrap().len(), 2);
    }
}

#[test]
fn every_line_a_rule_refers_to_is_in_each_switch_combination() {
    for preset in ["split", "decision"] {
        for (parallel_writes, meetings, lead_only) in
            (0..8).map(|n| (n & 1 == 1, n & 2 == 2, n & 4 == 4))
        {
            let document = json!({"preset": preset, "enabled_roles": [], "lead_only": lead_only,
                format!("{preset}_options"): {"parallel_writes": parallel_writes, "meetings": meetings}});
            let texts = [
                text_of(&document, preset).unwrap(),
                catalog::t3_only_text(&document, &["codex"]),
            ];
            for text in &texts {
                let names: Vec<&str> = text
                    .match_indices("」一条")
                    .filter_map(|(at, _)| text[..at].rsplit_once('「').map(|(_, name)| name))
                    .collect();
                for name in ["谁来做", "并行写入", "开会"] {
                    assert!(names.contains(&name), "{preset}: no reference to {name}");
                }
                for name in names {
                    assert!(
                        text.lines()
                            .any(|line| line.starts_with(&format!("- {name}："))
                                || line.starts_with(&format!("- {name}（"))),
                        "{preset} {parallel_writes} {meetings} {lead_only}: no line labelled {name}"
                    );
                }
            }
        }
    }
}

#[test]
fn rules_leave_a_meeting_seat_of_a_removed_account_to_boss() {
    let data = tempfile::tempdir().unwrap();
    std::fs::write(
        data.path().join("accounts.json"),
        json!({"version": 1, "accounts": [{"id": "a1", "provider": "claude", "label": "工作", "dir": "/tmp/a1", "managed": false}]}).to_string(),
    )
    .unwrap();
    let document = json!({"version": 1, "preset": "meetings", "meeting": {"count": 3, "seats": [
        {"provider": "claude", "account": "a1", "fallbacks": [{"provider": "claude", "account": "a2"}, {"provider": "grok"}]},
        {"provider": "claude", "account": "a2", "fallbacks": [{"provider": "codex"}]},
        {"provider": "claude", "account": "a3"}]}});
    let scoped = with_registered_meeting_accounts(&document, data.path());
    assert_eq!(
        scoped["meeting"]["seats"],
        json!([
            {"provider": "claude", "account": "a1", "fallbacks": [{"provider": "grok"}]},
            {"provider": "codex"},
            null
        ])
    );
    let line = catalog::meeting_line(&scoped).unwrap();
    assert!(
        line.contains("account=`a1`")
            && line.contains("（备选：Grok CLI（provider=`grok`））")
            && line.contains("Codex CLI（provider=`codex`）")
            && !line.contains("a2")
            && !line.contains("a3"),
        "{line}"
    );
    let payload = catalog::presets_payload(&scoped);
    let parts = payload["meeting_parts"].as_object().unwrap();
    assert!(parts["fallback_separator"].is_string());
    assert!(
        parts["seat_fallbacks"]
            .as_str()
            .is_some_and(|s| s.contains("{fallbacks}"))
    );
}
