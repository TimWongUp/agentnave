use super::*;

/// The image line's own words, to tell whether the rules carry it.
const IMAGE_LINE: &str = "Image seats: name one by its duties in `list_members`";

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
    assert!(
        text.contains("hold one only when the user asks")
            && !text.contains("the supervisor may open an AgentNave meeting room")
    );
    assert!(
        text.contains("requires the user personally to say so for the current task")
            && !text.contains("is the supervisor's decision once the plan is confirmed")
    );
    let meetings = json!({"preset": "split", "split_options": {"meetings": true}});
    let meetings = text_of(&meetings, "split").unwrap();
    assert!(
        meetings.contains("the supervisor may open an AgentNave meeting room")
            && !meetings.contains("hold one only when the user asks")
    );
    let scoring = json!({"preset":"split","extensions":{"score":true}});
    let scored = text_of(&scoring, "split").unwrap();
    assert_eq!(scored.matches("agn-score").count(), 1);
    assert!(!text.contains("agn-score"));
    assert!(
        presets(&scoring)["split_parts"]["base"]
            .as_str()
            .unwrap()
            .contains("agn-score")
    );
    let mut custom = json!({"preset":"custom","custom":scored});
    assert!(!text_of(&custom, "custom").unwrap().contains("agn-score"));
    migrate_custom(&mut custom, "boss");
    assert!(!custom["custom"].as_str().unwrap().contains("agn-score"));
    custom["extensions"] = json!({"score":true});
    migrate_custom(&mut custom, "boss");
    assert!(custom["custom"].as_str().unwrap().contains("agn-score"));
    let parallel_writes = json!({"preset": "split", "split_options": {"parallel_writes": true}});
    let parallel_writes = text_of(&parallel_writes, "split").unwrap();
    assert!(
        parallel_writes.contains("is the supervisor's decision once the plan is confirmed")
            && !parallel_writes
                .contains("requires the user personally to say so for the current task")
    );
    let lead = &catalog::catalog()["switches"]["lead_only"];
    let lead_asked = lead["when_false"].as_str().unwrap();
    let lead_always = lead["when_true"].as_str().unwrap();
    let meetings_head = catalog::section("meetings_only_head");
    let meetings_tail = catalog::section("meetings_only_tail");
    let split_meetings_asked = catalog::section("meetings_when_asked");
    assert!(text.contains(lead_asked) && !text.contains(lead_always));
    let core = &catalog::catalog()["switches"]["boss_core"];
    let (core_asked, core_always) = (
        core["when_false"].as_str().unwrap(),
        core["when_true"].as_str().unwrap(),
    );
    assert!(text.contains(core_asked) && !text.contains(core_always));
    for mode in ["split", "decision"] {
        let lead = text_of(&json!({"preset": mode, "lead_only": true}), mode).unwrap();
        assert!(lead.contains(lead_always) && !lead.contains(lead_asked));
        // 主干保守 swaps the "who does it" line in place and leaves the lead-only line alone.
        let core = text_of(&json!({"preset": mode, "boss_core": true}), mode).unwrap();
        assert!(core.contains(core_always) && !core.contains(core_asked));
        assert_eq!(
            core.replace(core_always, core_asked),
            text_of(&json!({"preset": mode}), mode).unwrap()
        );
    }
    let meetings_only_doc = json!({
        "preset": "meetings",
        "lead_only": true,
        "enabled_roles": ["explorer", "worker"],
        "image_generation": [{"provider": "codex", "model": "chat"}]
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
    assert!(!meetings_only.contains(IMAGE_LINE));
    assert!(!meetings_only.contains(lead_asked) && !meetings_only.contains(lead_always));
    for mode in ["meetings", "split", "decision"] {
        assert!(
            !text_of(&json!({"preset": mode}), mode)
                .unwrap()
                .contains("Meetings default")
        );
    }
    let partial_seats = "\n- Meetings default to 4 seats (some are set up in the app). Members and headcount follow what the user names; more than 6 seats only if the user specifies it (parameters in `agn-meeting`/`agn-manager`).";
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
        "{split_meetings_asked}{partial_seats}{}\n- General exploration",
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
            .contains("Meetings default")
    );
    let all_seats = "\n- Meetings default to the 2 seats set up in the app. Members and headcount follow what the user names; more than 6 seats only if the user specifies it (parameters in `agn-meeting`/`agn-manager`).";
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
        assert!(generated.contains(all_seats) && !generated.contains("some are set up in the app"));
    }
    let no_seats = "\n- Meetings default to 5 seats. Members and headcount follow what the user names; more than 6 seats only if the user specifies it (parameters in `agn-meeting`/`agn-manager`).";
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

    let own = "我称主管为 boss，组长为子 Boss，舰队模式为蜂群。\n";
    let legacy = splice(own, Some("旧规则：子 Boss 和普通子代理")).unwrap();
    let updated = splice(&legacy, Some(&text)).unwrap();
    assert_eq!(updated, splice(own, Some(&text)).unwrap());
    assert_eq!(splice(&updated, None).unwrap(), own);
    assert_eq!(roles::migrate_legacy(own), own);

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
        "apps": {"claude": "split", "grok": "meetings", "codex": "custom"}});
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
    let mut document = json!({"preset":"split", "enabled_roles":["explorer"],
        "explorer":{"easy":{"provider":"claude","model":"haiku"}},
        "worker":{"hard":{"provider":"codex","model":"gpt"}}});
    let generated = text_of(&document, "split").unwrap();
    assert!(generated.contains("explorer-easy/-hard"));
    assert!(!generated.contains("`worker-hard`"));
    assert!(!generated.contains("worker-frontend"));
    assert!(!generated.contains("explorer-web"));
    assert!(generated.contains("At the same difficulty, prefer custom seats"));
    assert!(!generated.contains("-medium"));
    // A bound medium seat changes its group's line only; the custom text drops it with the seat.
    let line = "`explorer-easy/-medium/-hard`";
    document["explorer"]["medium"] = json!({"provider":"codex","model":"gpt"});
    let with_medium = text_of(&document, "split").unwrap();
    assert!(with_medium.contains(line));
    assert_eq!(with_medium.replace("/-medium", ""), generated);
    document["custom"] = json!(format!("{with_medium}\n用户正文"));
    document["explorer"]
        .as_object_mut()
        .unwrap()
        .remove("medium");
    let dropped = text_of(&document, "custom").unwrap();
    assert!(!dropped.contains("-medium") && dropped.contains("explorer-easy/-hard"));
    assert!(dropped.contains("用户正文"));
    document["custom"] = json!(format!(
        "{generated}\n- 本偏好不决定何时评审，用户要求或其规则要求时才评审。评审时有 agentnave-review Skill 就按它定级、选工位，不另派 Explorer；没有时派 Explorer，不交给写这段代码的 Worker，尽量换模型。\n用户自写要求：保留引用来源。"
    ));
    document["enabled_roles"] = json!([]);
    let custom = text_of(&document, "custom").unwrap();
    assert!(!custom.contains("explorer-easy"));
    assert!(!custom.contains("Explorer"));
    assert!(
        !custom
            .replace("Workers, specialists and meeting seats", "")
            .contains("Worker")
    );
    assert!(custom.contains("never approve it yourself"));
    assert!(!custom.contains("boss 评审"));
    assert!(custom.contains("用户自写要求：保留引用来源。"));
    assert_eq!(document["explorer"]["easy"]["model"], "haiku");
    document["image_generation"] = json!([{"provider":"codex","model":"chat"}]);
    assert!(text_of(&document, "custom").unwrap().contains(IMAGE_LINE));
}

const BRIEF: &str = "- Make briefs self-contained with clear boundaries, and leave out secrets and sensitive information (see `agn-manager` for writing, splitting and collecting).";
const PREVIOUS_BRIEF: &str =
    "- 简报写清交付、范围与验收，不放密钥和敏感信息（模板、拆分与收法见 `agn-manager`）。";
const PRE_ROUTER_BRIEF: &str = "- 简报写清交付什么、完成标准、可改范围和不能碰的地方，不放密钥和个人信息；调查写明在哪些来源里找、答到什么就停；独立核查只给问题和原始证据，不写被核查的推断。";

#[test]
fn sync_replaces_the_installed_brief_once_and_preserves_surrounding_rules() {
    let home = tempfile::tempdir().unwrap();
    let h = home.path().canonicalize().unwrap();
    let apps = [App {
        key: "claude",
        id: "claude",
        label: "Claude Code",
        root: h.join(".claude"),
    }];
    std::fs::create_dir_all(&apps[0].root).unwrap();
    let path = apps[0].root.join("CLAUDE.md");
    let file = |text: &str| format!("我的开头\r\n{}\r\n我的结尾", block(text));
    for picker in ["boss", "decision"] {
        let doc = json!({"preset": "split", "picker": picker});
        let current = text_of(&doc, "split").unwrap();
        for generated in [&current, &catalog::t3_only_text(&doc, &T3_BOSSES)] {
            assert_eq!(generated.matches(BRIEF).count(), 1);
            assert!(!generated.contains("- 简报写清"));
        }
        for old in [PREVIOUS_BRIEF, PRE_ROUTER_BRIEF] {
            std::fs::write(&path, file(&current.replace(BRIEF, old))).unwrap();
            for _ in 0..2 {
                assert!(sync(&apps, &apps, &h, &doc, None, &[], &|_, _| Ok(()), false).is_empty());
                assert_eq!(std::fs::read_to_string(&path).unwrap(), file(&current));
            }
        }
    }
}

#[test]
fn custom_briefs_migrate_only_whole_generated_lines_and_collapse_copies() {
    let former_name = PREVIOUS_BRIEF.replace("agn-manager", "agentnave-manager");
    for old in [PREVIOUS_BRIEF, PRE_ROUTER_BRIEF, &former_name] {
        let own = format!("引用：{old}\n{old} 用户补充\n- 简报写清我的要求。");
        let expected = format!("{own}\r\n{BRIEF}\r\n用户结尾");
        for lines in [
            old.to_owned(),
            format!("{old}\r\n{PREVIOUS_BRIEF}\n{BRIEF}"),
        ] {
            let mut doc = json!({
                "preset": "custom", "enabled_roles": [],
                "custom": format!("{own}\r\n{lines}\r\n用户结尾"),
            });
            assert_eq!(text_of(&doc, "custom").unwrap(), expected);
            for _ in 0..2 {
                migrate_custom(&mut doc, "boss");
                assert_eq!(doc["custom"], expected);
            }
        }
        assert_eq!(roles::migrate_legacy(&own), own);
    }
}

#[test]
fn custom_rules_upgrade_the_v117_review_line_once() {
    let old = "- 本偏好不决定何时评审，用户要求或其规则要求时才评审。评审时有 agentnave-review Skill 就按它定级、选工位；没有时选择当前可见的只读工位，不可用时由 boss 自行评审。不交给实现者，尽量换模型。";
    let mut document = json!({"preset":"custom","custom":format!("{old}\n{old} 用户补充")});
    let upgraded = text_of(&document, "custom").unwrap();
    assert!(
        upgraded
            .lines()
            .next()
            .unwrap()
            .contains("never approve it yourself")
    );
    assert!(upgraded.contains(&format!("{old} 用户补充")));
    document["custom"] = json!(upgraded);
    assert_eq!(text_of(&document, "custom").unwrap(), upgraded);
}

#[test]
fn generated_review_requires_independence_and_only_migrates_exact_legacy_lines() {
    let old = "- 用户或其规则要求时才评审，按 agentnave-review Skill，不交给实现者；没有该 Skill 派只读工位并尽量换模型，再不行 boss 评审；boss 自己实现的不自评，告诉用户。不为每次实现另派复核。";
    let document = json!({});
    for text in [
        text_of(&document, "split").unwrap(),
        text_of(&document, "decision").unwrap(),
        catalog::t3_only_text(&document, &T3_BOSSES),
    ] {
        let review = text
            .lines()
            .find(|line| line.contains("agn-review"))
            .unwrap();
        assert!(review.contains("independent review with `agn-review`, never by the implementer"));
        assert!(review.contains("never approve it yourself"));
        assert!(!text.contains("boss 评审"));
        let migrated = roles::migrate_legacy(&format!("{old}\r\n引用：{old}\n{old} 自定义"));
        assert_eq!(migrated, format!("{review}\r\n引用：{old}\n{old} 自定义"));
        assert_eq!(roles::migrate_legacy(&migrated), migrated);
    }
}

#[test]
fn image_rules_follow_the_optional_seat_and_clear_copied_custom_text() {
    let mut document = json!({"preset": "split"});
    assert!(!text_of(&document, "split").unwrap().contains(IMAGE_LINE));
    document["image_generation"] = json!([{"provider": "codex", "model": "chat"}]);
    let generated = text_of(&document, "split").unwrap();
    assert_eq!(generated.matches(IMAGE_LINE).count(), 1);
    document["custom"] = json!(generated);
    assert_eq!(
        text_of(&document, "custom")
            .unwrap()
            .matches(IMAGE_LINE)
            .count(),
        1
    );
    // The line naming the one fixed image seat, copied into custom text, becomes today's.
    document["custom"] =
        json!("用户正文\n- 生成图片派 `image-generator` 工位，prompt 写清需求和产物路径。");
    let migrated = text_of(&document, "custom").unwrap();
    assert_eq!(migrated.matches(IMAGE_LINE).count(), 1, "{migrated}");
    assert!(!migrated.contains("image-generator"));
    document["image_generation"] = Value::Null;
    assert!(!text_of(&document, "custom").unwrap().contains(IMAGE_LINE));
    assert!(
        !presets(&document)["split"]
            .as_str()
            .unwrap()
            .contains(IMAGE_LINE)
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
        json!({"preset": "split", "image_generation": [{"provider": "codex", "model": "chat"}]});
    let rows = wanted(&apps, h, &document, None);
    for (path, text) in &rows {
        assert_eq!(
            text.contains(IMAGE_LINE),
            !path.starts_with(h.join(".codex"))
        );
    }
    document["image_generation"][0]["provider"] = json!("claude");
    let rows = wanted(&apps, h, &document, None);
    assert!(
        rows.iter()
            .find(|(p, _)| p.starts_with(h.join(".claude")))
            .is_some_and(|(_, text)| !text.contains(IMAGE_LINE))
    );
    assert!(
        rows.iter()
            .find(|(p, _)| p.starts_with(h.join(".codex")))
            .unwrap()
            .1
            .contains(IMAGE_LINE)
    );
    document["image_generation"][0]["provider"] = json!("codebuddy");
    assert!(
        wanted(&apps, h, &document, None)
            .iter()
            .find(|(p, _)| p.starts_with(h.join(".workbuddy")))
            .is_some_and(|(_, text)| !text.contains(IMAGE_LINE))
    );
    // Several image cards: the line is hidden only from a CLI that is every card's own.
    document["image_generation"] = json!([
        {"provider": "codex", "model": "chat"},
        {"provider": "claude", "model": "chat"},
    ]);
    let rows = wanted(&apps, h, &document, None);
    for dir in [".codex", ".claude"] {
        assert!(
            rows.iter()
                .find(|(p, _)| p.starts_with(h.join(dir)))
                .unwrap()
                .1
                .contains(IMAGE_LINE),
            "{dir}"
        );
    }
    document["image_generation"][1]["provider"] = json!("codex");
    assert!(
        wanted(&apps, h, &document, None)
            .iter()
            .find(|(p, _)| p.starts_with(h.join(".codex")))
            .is_some_and(|(_, text)| !text.contains(IMAGE_LINE))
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
            "meeting": {"count": 2, "seats": [{"provider": "grok", "account": "a1"}]}
        }))
        .is_err()
    );

    let meeting_doc = json!({
        "preset": "meetings",
        "meeting": {"count": 2, "seats": [{"provider": "claude", "account": "a1"}, {"provider": "claude"}]}
    });
    let line = catalog::meeting_line(&meeting_doc).unwrap();
    assert!(
        line.contains("Meetings default to the 2 seats set up in the app"),
        "{line}"
    );
    let fallback_meeting_doc = json!({
        "preset": "meetings",
        "meeting": {
            "count": 2,
            "seats": [
                {
                    "provider": "unknown",
                    "fallbacks": [{"provider": "codex"}, {"provider": "claude"}]
                },
                {"provider": "codex"}
            ]
        }
    });
    let fallback_line = catalog::meeting_line(&fallback_meeting_doc).unwrap();
    assert!(
        fallback_line.contains("Meetings default to the 2 seats set up in the app"),
        "{fallback_line}"
    );
    let partial_meeting_doc = json!({
        "preset": "meetings",
        "meeting": {"count": 2, "seats": [{"provider": "unknown"}, {"provider": "codex"}]}
    });
    assert!(
        catalog::meeting_line(&partial_meeting_doc)
            .unwrap()
            .contains("Meetings default to 2 seats (some are set up in the app)")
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
            .contains(IMAGE_LINE)
    };

    // Named account a1: hidden from claude@a1, visible to default claude and claude@a2.
    let doc = json!({
        "preset": "split",
        "image_generation": [{"provider": "claude", "account": "a1", "model": "chat"}]
    });
    let rows = wanted(&apps, h, &doc, None);
    assert!(has_image(&rows, ".claude"));
    assert!(!has_image(&rows, ".claude-a1"));
    assert!(has_image(&rows, ".claude-a2"));

    // Default account (no account): hidden from default claude and every named claude account.
    let default_doc = json!({
        "preset": "split",
        "image_generation": [{"provider": "claude", "model": "chat"}]
    });
    let rows = wanted(&apps, h, &default_doc, None);
    assert!(!has_image(&rows, ".claude"));
    assert!(!has_image(&rows, ".claude-a1"));
    assert!(!has_image(&rows, ".claude-a2"));

    // Primary default + fallback a1: visible to default claude and claude@a2, hidden from claude@a1.
    let fallback_doc = json!({
        "preset": "split",
        "image_generation": [{
            "provider": "claude",
            "model": "chat",
            "fallbacks": [{"provider": "claude", "account": "a1", "model": "chat"}]
        }]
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
            "specialists_off",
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
    for switch in ["lead_only", "boss_core"] {
        let switch = &rules["switches"][switch];
        assert!(
            switch["replaces_in"]
                .as_array()
                .unwrap()
                .iter()
                .all(|name| {
                    catalog::section(name.as_str().unwrap())
                        .contains(switch["when_false"].as_str().unwrap())
                })
        );
    }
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
    let image = json!([{"provider": "claude", "model": "m"}]);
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
    for mode in ["off", "meetings", "split", "custom"] {
        assert!(PRESETS.contains(&mode));
    }
    // The decision model is no mode of its own (ADR-0155): a saved `decision` reads as split work.
    assert!(!PRESETS.contains(&"decision") && !PRESETS.contains(&"parallel"));
    assert_eq!(text_of(&json!({"preset": "off"}), "off"), None);
    assert_eq!(text_of(&json!({"preset": "parallel"}), "parallel"), None);

    // With the decision model picking, split work keeps `shared`, its own two switches and the
    // meeting defaults and ends in `dispatch_decision`; no group lines, no fixed image line even
    // when an image seat is bound.
    let with = |options: Value| {
        json!({"preset": "split", "picker": "decision", "enabled_roles": ["explorer", "worker"],
            "image_generation": image, "split_options": options})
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
    let default = text_of(&with(json!({})), "split").unwrap();
    assert_eq!(
        default,
        decision_text("parallel_writes_when_asked", "meetings_when_asked")
    );
    assert!(!default.contains("explorer-easy") && !default.contains(image_line));
    assert!(!default.contains("`seat` 用 `image-generator`"));
    assert!(!default.contains(section("dispatch_split").trim()));
    assert_eq!(
        text_of(&with(json!({"parallel_writes": true})), "split").unwrap(),
        decision_text("parallel_writes_by_boss", "meetings_when_asked")
    );
    assert_eq!(
        text_of(&with(json!({"meetings": true})), "split").unwrap(),
        decision_text("parallel_writes_when_asked", "meetings_on_tradeoffs")
    );
    // The older decision switches are not read.
    let mut old_switches = with(json!({}));
    old_switches["decision_options"] = json!({"parallel_writes": true, "meetings": true});
    assert_eq!(text_of(&old_switches, "split").unwrap(), default);
    // Any picker but the decision model's is the boss's.
    let mut unknown = with(json!({}));
    unknown["picker"] = json!("auto");
    assert!(
        text_of(&unknown, "split")
            .unwrap()
            .contains(section("dispatch_split"))
    );
    assert!(default.contains(asked) && !default.contains(always));
    let mut lead_only = with(json!({}));
    lead_only["lead_only"] = json!(true);
    let lead_only = text_of(&lead_only, "split").unwrap();
    assert!(lead_only.contains(always) && !lead_only.contains(asked));
    let mut meeting = with(json!({}));
    meeting["meeting"] = json!({"count": 4});
    assert!(text_of(&meeting, "split").unwrap().contains(&format!(
        "{}{}{}",
        section("meetings_when_asked"),
        "\n- Meetings default to 4 seats. Members and headcount follow what the user names; more than 6 seats only if the user specifies it (parameters in `agn-meeting`/`agn-manager`).",
        section("dispatch_decision"),
    )));
    // The meetings mode has no picker sentence, whoever picks.
    assert_eq!(
        text_of(
            &json!({"preset": "meetings", "picker": "decision"}),
            "meetings"
        ),
        text_of(&doc("meetings"), "meetings")
    );
    // Payload drops parallel keys, names the picker and gives both pickers matching part shapes.
    let payload = presets(&json!({"preset": "split"}));
    assert_eq!(payload["picker"], "boss");
    assert!(payload.get("decision").is_none());
    assert_eq!(
        presets(&json!({"preset": "split", "picker": "decision"}))["split"],
        json!(default)
    );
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
fn a_saved_decision_mode_is_split_work_and_the_picker_holds_for_every_boss() {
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
    let mut document =
        json!({"version": 1, "preset": "off", "apps": {"grok": "decision", "codex": "split"}});
    crate::members::normalize_orchestration(&mut document).unwrap();
    assert_eq!(
        effective(&apps, h, &document),
        json!({"claude": "split", "grok": "split", "codex": "split"})
    );
    let backup = |_: &Path, _: &[u8]| Ok(());
    for (picker, tail, other) in [
        ("boss", "dispatch_split", "dispatch_decision"),
        ("decision", "dispatch_decision", "dispatch_split"),
    ] {
        document["picker"] = json!(picker);
        assert!(sync(&apps, &apps, h, &document, None, &[], &backup, false).is_empty());
        for file in [".claude/CLAUDE.md", ".codex/AGENTS.md"] {
            let text = std::fs::read_to_string(h.join(file)).unwrap();
            assert!(text.contains(catalog::section(tail)), "{picker} {file}");
            assert!(!text.contains(catalog::section(other)), "{picker} {file}");
        }
    }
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
        app("pi", "pi", "Pi", ".pi/agent"),
        app("zcode", "zcode", "ZCode", ".zcode"),
    ];
    // T3 orchestration on for the five CLIs AgentNave recognises in T3, not for Grok.
    let t3 = json!({"bosses": ["claude", "codex", "antigravity", "codebuddy", "pi"]});
    let boss_suffix = catalog::t3_suffix("split").unwrap();
    let decision_suffix = catalog::t3_suffix("decision").unwrap();
    let custom_suffix = catalog::t3_suffix("custom").unwrap();
    let non_t3_heading = catalog::section("t3_non_t3_heading");
    assert_eq!(non_t3_heading, "\n\n### Dispatching outside T3 Code\n");
    assert_eq!(boss_suffix, custom_suffix);
    assert!(
        boss_suffix.starts_with(
            "\n\n### Inside T3 Code: do not use the dispatch steps or seats above\n\n"
        )
    );
    assert!(
        boss_suffix.contains("first get the T3 seats and specialist descriptions without a task")
    );
    for suffix in [&boss_suffix, &decision_suffix] {
        assert_eq!(
            suffix.lines().find(|line| line.starts_with("- ")),
            Some(catalog::section("t3_entry").trim_start())
        );
    }
    assert!(decision_suffix.contains("the decision model picks the seat"));
    assert!(boss_suffix.contains("When the user names a CLI, T3 account or model"));
    assert!(decision_suffix.contains("When the user names a CLI, T3 account or model"));
    for suffix in [&boss_suffix, &decision_suffix] {
        assert!(suffix.contains("do not skip seat picking or do the work yourself instead"));
        assert!(suffix.contains("stop if there is none or substitution is forbidden"));
        assert!(suffix.contains("for any other reason, do not switch"));
        assert!(suffix.contains("Do not call `t3_worktree_handoff` proactively"));
    }
    let decision = text_of(&json!({"preset": "split", "picker": "decision"}), "split").unwrap();
    assert!(decision.contains("`auto`, pass `access`; a match is dispatched directly"));
    assert!(!decision.contains("seat='auto' needs access"));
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
    assert!(!h.join(".pi/agent/AGENTS.md").exists());
    assert!(!h.join(".zcode/AGENTS.md").exists());

    // 2. Meetings mode + T3 active: ordinary meetings block without any T3 heading or text.
    let meetings = json!({"preset": "meetings"});
    for (_, text) in wanted(&apps, h, &meetings, Some(&t3)) {
        assert!(!text.contains("### Dispatching outside T3 Code"));
        assert!(!text.contains("### Inside T3 Code"));
    }

    // 3. Grok alone (Claude not connected) is not selected, so it gets no T3 sectioning in split mode.
    let only_grok = [app("grok", "grok", "Grok", ".grok")];
    let grok_wanted = wanted(&only_grok, h, &json!({"preset": "split"}), Some(&t3));
    assert!(grok_wanted.iter().all(|(_, text)| {
        !text.contains("### Dispatching outside T3 Code") && !text.contains("### Inside T3 Code")
    }));

    // 4. Split and decision modes split dispatch into two h3 sections for Claude/Codex/Antigravity/CodeBuddy only;
    //    other hosts and T3-off stay verbatim without headings, and presets() carries
    //    non_t3_heading + mode-specific t3 suffixes.
    let mode = "split";
    for (picker, dispatch_key, expected_suffix) in [
        ("boss", "dispatch_split", &boss_suffix),
        ("decision", "dispatch_decision", &decision_suffix),
    ] {
        let doc = json!({"preset": mode, "picker": picker});
        let plain = text_of(&doc, mode).unwrap();
        let payload = presets(&doc);
        assert!(!payload[mode].as_str().unwrap().contains("### "));
        assert_eq!(payload["non_t3_heading"].as_str(), Some(non_t3_heading));
        let t3_key = if picker == "decision" {
            "decision"
        } else {
            mode
        };
        assert_eq!(
            payload["t3"][t3_key].as_str(),
            Some(expected_suffix.as_str())
        );
        let dispatch_section = catalog::section(dispatch_key);
        let expected_t3 = format!(
            "{}{expected_suffix}",
            plain.replacen(
                dispatch_section,
                &format!("{non_t3_heading}{dispatch_section}"),
                1
            )
        );
        assert!(
            !expected_t3.contains("\n\n\n"),
            "{picker} has triple newline"
        );
        assert!(expected_t3.contains("\n\n### Dispatching outside T3 Code\n\n- "));
        assert!(expected_t3.contains(
            "\n\n### Inside T3 Code: do not use the dispatch steps or seats above\n\n- "
        ));
        for (path, text) in wanted(&apps, h, &doc, None) {
            let expected = apply_reader_clauses(plain.clone(), path.starts_with(h.join(".codex")));
            assert_eq!(text, expected, "{picker} with T3 off must match plain");
        }
        let rows = wanted(&apps, h, &doc, Some(&t3));
        for (path, text) in &rows {
            let is_codex = path.starts_with(h.join(".codex"));
            let is_t3_reader = path.starts_with(h.join(".claude"))
                || path.starts_with(h.join(".agentnave-accounts/claude/a1"))
                || is_codex
                || path.starts_with(h.join(".gemini"))
                || path.starts_with(h.join(".codebuddy"))
                || path.starts_with(h.join(".pi/agent"));
            let base = if is_t3_reader { &expected_t3 } else { &plain };
            let expected = apply_reader_clauses(base.clone(), is_codex);
            assert_eq!(text, &expected, "{picker} {path:?}");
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
    assert!(claude_split.contains("### Dispatching outside T3 Code"));
    assert!(claude_split.contains(boss_suffix.as_str()));
    assert_eq!(
        claude_split
            .matches("### Inside T3 Code: do not use the dispatch steps or seats above")
            .count(),
        1
    );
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
    assert!(
        std::fs::read_to_string(h.join(".pi/agent/AGENTS.md"))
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
            .contains("### Inside T3 Code")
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
    assert!(!codex_custom.1.contains("### Dispatching outside T3 Code"));

    let empty_custom = json!({"preset": "custom", "custom": "   "});
    assert!(wanted(&apps, h, &empty_custom, Some(&t3)).is_empty());

    // 6. Turning T3 off removes both T3 headings while keeping the split block; switching to off
    //    restores CLAUDE.md to user's original content and removes empty files.
    assert!(sync(&apps, &apps, h, &split_doc, None, &[], &backup, false).is_empty());
    for file in [".claude/CLAUDE.md", ".codex/AGENTS.md"] {
        let content = std::fs::read_to_string(h.join(file)).unwrap();
        assert!(!content.contains("### Dispatching outside T3 Code"));
        assert!(!content.contains("### Inside T3 Code"));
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
    let codex_plain = apply_reader_clauses(plain.clone(), true);
    let with_t3 = {
        let suffix = catalog::t3_additions(&split, "split", true).unwrap();
        catalog::preset_text_for_t3(&split, "split", &suffix).unwrap()
    };
    let codex_with_t3 = apply_reader_clauses(with_t3.clone(), true);
    assert_eq!(catalog::t3_additions(&split, "split", false), None);

    // Nothing saved: every CLI T3 orchestration supports that is on follows; Grok and Pi, which
    // AgentNave cannot tell apart inside T3, get no T3 rules.
    let rows = wanted(&apps, h, &split, Some(&json!({})));
    assert_eq!(file(&rows, ".codex/AGENTS.md"), Some(codex_with_t3.clone()));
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
    assert_eq!(file(&rows, ".codex/AGENTS.md"), Some(codex_plain.clone()));
    assert_eq!(file(&rows, ".grok/AGENTS.md"), Some(plain.clone()));
    assert_eq!(file(&rows, ".zcode/AGENTS.md"), Some(plain.clone()));
    let rows = wanted(
        &apps,
        h,
        &split,
        Some(&json!({"bosses": ["codex", "grok"]})),
    );
    assert_eq!(file(&rows, ".codex/AGENTS.md"), Some(codex_with_t3.clone()));
    assert_eq!(file(&rows, ".grok/AGENTS.md"), Some(plain.clone()));
    let rows = wanted(&apps, h, &split, Some(&json!({"bosses": []})));
    assert_eq!(file(&rows, ".codex/AGENTS.md"), Some(codex_plain.clone()));
    assert_eq!(file(&rows, ".grok/AGENTS.md"), Some(plain.clone()));
    assert_eq!(file(&rows, ".zcode/AGENTS.md"), Some(plain.clone()));
    let meetings = json!({"preset": "meetings"});
    let meetings_text = text_of(&meetings, "meetings").unwrap();
    let rows = wanted(&apps, h, &meetings, Some(&json!({"bosses": ["codex"]})));
    assert!(rows.iter().all(|(_, text)| text == &meetings_text));

    // On in T3 but off outside it: only the T3 rules, with the authorization limited to T3.
    let off = json!({"preset": "off"});
    let rows = wanted(&apps, h, &off, Some(&json!({"bosses": ["codex", "grok"]})));
    assert_eq!(rows.len(), 1);
    let codex = file(&rows, ".codex/AGENTS.md").unwrap();
    assert_eq!(
        codex,
        apply_reader_clauses(catalog::t3_only_text(&off, &["codex"]), true)
    );
    assert!(codex.contains("The above applies only to Codex CLI inside T3 Code"));
    assert!(codex.contains("\n\n### Dispatching inside T3 Code\n\n- "));
    assert!(
        !codex.contains("do not use the dispatch steps or seats above")
            && !codex.contains("### Dispatching outside T3 Code")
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
    assert!(claude.contains("The above applies only to Claude Code inside T3 Code."));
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

/// The "who does it" switches, at most one of them on.
const WHO_DOES_IT: [Option<&str>; 3] = [None, Some("lead_only"), Some("boss_core")];

#[test]
fn every_line_a_rule_refers_to_is_in_each_switch_combination() {
    for preset in ["split", "decision"] {
        for (parallel_writes, meetings, who) in
            (0..12).map(|n| (n & 1 == 1, n & 2 == 2, WHO_DOES_IT[n / 4]))
        {
            let mut document = json!({"preset": preset, "enabled_roles": [],
                format!("{preset}_options"): {"parallel_writes": parallel_writes, "meetings": meetings}});
            if let Some(key) = who {
                document[key] = json!(true);
            }
            let texts = [
                text_of(&document, preset).unwrap(),
                catalog::t3_only_text(&document, &["codex"]),
            ];
            for text in &texts {
                let names: Vec<&str> = text.split('"').skip(1).step_by(2).collect();
                assert!(
                    names.contains(&"Parallel writes"),
                    "{preset}: no reference to Parallel writes"
                );
                for name in names {
                    assert!(
                        text.lines()
                            .any(|line| line.starts_with(&format!("- {name}:"))
                                || line.starts_with(&format!("- {name} ("))),
                        "{preset} {parallel_writes} {meetings} {who:?}: no line labelled {name}"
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
        json!({"version": 1, "accounts": [
            {"id": "a1", "provider": "claude", "label": "工作", "dir": "/tmp/a1", "managed": false},
            // A clean account is a meeting seat's account like a named one.
            {"id": "a3", "provider": "claude", "label": "干净", "dir": "/tmp/a3", "managed": true, "kind": "clean"}
        ]}).to_string(),
    )
    .unwrap();
    let document = json!({"version": 1, "preset": "meetings", "meeting": {"count": 4, "seats": [
        {"provider": "claude", "account": "a1", "fallbacks": [{"provider": "claude", "account": "a2"}, {"provider": "grok"}]},
        {"provider": "claude", "account": "a2", "fallbacks": [{"provider": "codex"}]},
        {"provider": "claude", "account": "a3"},
        {"provider": "claude", "account": "a2"}]}});
    let scoped = with_registered_meeting_accounts(&document, data.path());
    assert_eq!(
        scoped["meeting"]["seats"],
        json!([
            {"provider": "claude", "account": "a1", "fallbacks": [{"provider": "grok"}]},
            {"provider": "codex"},
            {"provider": "claude", "account": "a3"},
            null
        ])
    );
    let line = catalog::meeting_line(&scoped).unwrap();
    assert!(
        line.contains("Meetings default to 4 seats (some are set up in the app)"),
        "{line}"
    );
    let payload = catalog::presets_payload(&scoped);
    let parts = payload["meeting_parts"].as_object().unwrap();
    let mut keys: Vec<&str> = parts.keys().map(String::as_str).collect();
    keys.sort_unstable();
    assert_eq!(keys, ["all", "default_count", "none", "separator", "some"]);
}

// Frozen Chinese inputs retain their original budgets.
const RULE_BLOCK_BYTE_LIMIT: usize = 3600;
const ROLE_LINE_BYTE_LIMIT: usize = 170;

#[test]
fn specialist_matching_requires_both_the_switch_and_a_roster() {
    for picker in ["boss", "decision"] {
        for configured in [false, true] {
            for switch in [None, Some(false), Some(true)] {
                let mut doc =
                    json!({"preset":"split","picker":picker,"has_configured_bots":configured});
                if let Some(value) = switch {
                    doc["auto_specialists"] = json!(value);
                }
                let suffix = catalog::t3_additions(&doc, "split", true).unwrap();
                let mixed = catalog::preset_text_for_t3(&doc, "split", &suffix).unwrap();
                let text = catalog::apply_specialists(&doc, mixed);
                let enabled = configured && switch.unwrap_or(true);
                assert_eq!(
                    text.matches("never match").count(),
                    if enabled { 0 } else { 2 }
                );
                assert!(text.contains("start_bot") && text.contains("`bot`"));
                doc["auto_specialists"] = json!(false);
                let disabled = catalog::apply_specialists(&doc, text);
                assert_eq!(disabled.matches("never match").count(), 2);
                doc["auto_specialists"] = json!(true);
                assert_eq!(
                    catalog::apply_specialists(&doc, disabled).contains("never match"),
                    !configured
                );
            }
        }
    }
}

/// Every text the rules can carry leaves specialists out while the extension is off, and a custom
/// copy of such a text comes back whole once it is on (ADR-0181).
#[test]
fn the_rules_leave_specialists_out_while_the_extension_is_off() {
    for picker in ["boss", "decision"] {
        for core in [false, true] {
            let on = json!({"preset": "split", "picker": picker, "boss_core": core,
                "enabled_roles": [], "has_configured_bots": false});
            let mut off = on.clone();
            off["extensions"] = json!({"specialists": false});
            let suffix = catalog::t3_additions(&on, "split", true).unwrap();
            for text in [
                catalog::preset_text_for_t3(&on, "split", &suffix).unwrap(),
                catalog::t3_only_text(&on, &T3_BOSSES),
            ] {
                let known = catalog::apply_specialists(&on, text.clone());
                let without = catalog::apply_specialists(&off, text);
                for word in [
                    "start_bot",
                    "`bot`",
                    "match specialists",
                    "Specialists run only",
                    "so do specialists",
                ] {
                    assert!(!without.contains(word), "{word}: {without}");
                }
                // Only the line that binds whoever reads it to their own task still names them.
                assert_eq!(
                    without.to_lowercase().matches("specialist").count(),
                    1,
                    "{without}"
                );
                assert_eq!(catalog::apply_specialists(&off, without.clone()), without);
                assert_eq!(catalog::apply_specialists(&on, without), known);
            }
        }
    }
}

/// The page previews custom rules by the same steps, so it needs the clauses in either state.
#[test]
fn the_page_gets_the_specialist_clauses_whether_the_extension_is_on_or_off() {
    for on in [true, false] {
        let payload = catalog::presets_payload(
            &json!({"preset": "split", "extensions": {"specialists": on}}),
        );
        assert_eq!(payload["specialists"], on);
        assert_eq!(
            payload["specialists_off"],
            catalog::catalog()["specialists_off"]
        );
    }
}

#[test]
fn english_rule_blocks_stay_within_their_own_byte_budget() {
    const BLOCK: usize = 4700;
    const ROLE_LINE: usize = 210;
    let meetings = [
        None,
        Some(json!({"count": 3})),
        Some(json!({"count": 3, "seats": [{"provider": "codex"}]})),
        Some(
            json!({"count": 3, "seats": [{"provider": "codex"}, {"provider": "claude"}, {"provider": "grok"}]}),
        ),
    ];
    let image = json!([{"provider": "codex", "model": "chat"}]);
    // Both pickers, with the boss's group lines left to the role-line budget below.
    let preset = "split";
    for picker in ["boss", "decision"] {
        for (parallel_writes, meet_switch, score, who) in
            (0..24).map(|n| (n & 1 == 1, n & 2 == 2, n & 4 == 4, WHO_DOES_IT[n / 8]))
        {
            for meeting in &meetings {
                let mut document = json!({
                    "preset": preset,
                    "picker": picker,
                    "enabled_roles": [],
                    "image_generation": image,
                    "extensions": {"score": score},
                    "split_options": {
                        "parallel_writes": parallel_writes,
                        "meetings": meet_switch,
                    },
                });
                if let Some(meeting) = meeting {
                    document["meeting"] = meeting.clone();
                }
                if let Some(key) = who {
                    document[key] = json!(true);
                }
                let named_only = |text: &str| {
                    let mut off = document.clone();
                    off["auto_specialists"] = json!(false);
                    let size = catalog::apply_specialists(&off, text.to_owned()).len();
                    assert!(
                        size <= BLOCK,
                        "{picker} {who:?} {parallel_writes} {meet_switch} score={score}: {size}"
                    );
                };
                let plain = apply_reader_clauses(text_of(&document, preset).unwrap(), true);
                named_only(&plain);
                assert!(
                    plain.len() <= BLOCK,
                    "{picker} plain len {} > {BLOCK}",
                    plain.len()
                );
                let suffix = catalog::t3_additions(&document, preset, true).unwrap();
                let with_t3 = catalog::preset_text_for_t3(&document, preset, &suffix).unwrap();
                let with_t3 = apply_reader_clauses(with_t3, true);
                named_only(&with_t3);
                assert!(
                    with_t3.len() <= BLOCK,
                    "{picker} +t3 len {} > {BLOCK}",
                    with_t3.len()
                );
                let t3_only =
                    apply_reader_clauses(catalog::t3_only_text(&document, &T3_BOSSES), true);
                named_only(&t3_only);
                assert!(
                    t3_only.len() <= BLOCK,
                    "{picker} t3_only len {} > {BLOCK}",
                    t3_only.len()
                );
            }
        }
    }
    for medium in [false, true] {
        let sections = roles::sections(medium);
        for (group, line) in sections.as_object().unwrap() {
            let line = line.as_str().unwrap().trim_start_matches('\n');
            assert!(
                line.len() <= ROLE_LINE,
                "role {group} (medium={medium}) len {} > {ROLE_LINE}: {line}",
                line.len()
            );
        }
    }
}

#[test]
fn legacy_generated_sentences_migrate_verbatim_to_current_wording() {
    let old_split = [
        "## AgentNave 编排偏好",
        "",
        "- 仅供直接与用户对话的主会话（含派生终端会话）使用；被派发的任务、会议席位和各类子代理只完成自己的任务，不再派发或开会。与本文件其他规则冲突时，以其他规则为准。",
        "- 用户已授权在已确认的任务内主动派发，包括实现；不新增推送、合并 PR、发布、发送的授权，不追加权限参数。",
        "- 谁来做：按上下文在谁手里决定，不看任务大小。互相独立、能并行、不卡下一步的工作优先派出，不因冷启动或要写简报留给自己。只读任务（调查、调研、评审）可以同时派出；同时进行几个可写任务（含 boss 自己改文件）按「并行写入」一条，不能同时进行时先做卡着下一步的那块（都不卡时任选一块），其余等它完成后逐个进行。每一块由谁做：要改的内容 boss 自己读过、或读一两个文件就能弄清的，卡着下一步或只剩这一块时 boss 自己做，包括把刚收敛的讨论写成定稿；只有某个子代理读过时续接它（含先查后改的调查线程）；要读很多文件才能弄清的先派调查；其余派出；过程输出大、boss 之后只要结论的工作（长时间构建、全量测试、界面实测、大批量机械修改）不论上下文在谁手里都派出，验收时的定向检查除外。",
        "- boss 只负责编排：用户对某个任务这样说时，这个任务读到能写出简报为止，调查、实现和写作全部派出。",
        "- 一次派发交一个能单独验收的结果：实现连同证明它的测试和文档、必须合起来才能验证的几处改动算一个；各自能验收、boss 可以只收其一再定另一个的拆开；后一步要看前一步结论的（如先查后改、方案未定），先只做到能做决定的那一步；「开会」一条允许 boss 开会时，这一步也可以是一次会议。",
        "- 有先后依赖的步骤串行；下一步取决于上一步结论时，boss 看过结果再定，遇到实质取舍时要不要开会按「开会」一条，谁来做按「谁来做」一条。",
        "- 首次派发的简报写给刚进门的同事：开头写清要交付什么、为什么、已知和已排除的、哪些已定、哪些要它判断、完成标准和可改范围（含不能碰的地方），不放密钥和个人信息；写出已定的改法（文件、位置），不写「根据你的发现去做」；查具体东西给命令，原因未定的把原因当问题交给它查，已知的取证入口、命令和止损照写（组员比 boss 弱时写到步骤）；独立核查只给问题、原始证据和范围，不写被核查的推断和排除结论。续接只补新增的决定和本步的验收、范围变化。",
        "- 调查、调研和评审另写何时停：答到什么就回报、在哪些范围和证据来源里找；评审按工位约定的全部范围收口，单个假设查完只结束该项。",
        "- 并行写入：只读任务可自行决定并行。同时有两个及以上可写任务（含 boss 自己改文件）算并行写入，须用户本人对当前任务指明，同意 boss 的建议也算；前提是互不依赖、不改同一组文件、各用独立隔离目录，做不到或项目不许建 worktree 就串行。",
        "- 用户或其规则要求时才评审，按 agentnave-review Skill，不交给实现者，尽量换模型；没有这个 Skill 就选只读工位，再不行由 boss 评审，但 boss 自己实现的改动不由 boss 评审，这时告诉用户。不为每次实现另派复核。",
        "- `succeeded` 不等于完成：boss 核对结论与产物，隔离目录的改动核对后合入当前任务分支，最后统一验收；高风险改动针对具体出错方式补做检查。",
        "- 开会：只在用户要求时开会。",
        "- 用 AgentNave 派发，用户点名 CLI 时也一样，不在终端直接运行。按任务类型和难度选下列工位；同难度专项优先，没有或不可用时用同难度的通用工位，再不行就自己完成或报告；不跨难度、不静默换模型。",
        "- App 里保存的工位模型和推理档视同用户明确选择，宿主自带子代理也须遵从；Claude 宿主只提供系列别名时，选择工位即授权使用同系列别名。满足不了就按工位不可用处理，替代须用户授权。",
        "- 通用探索（只读）：读代码和材料，查问题、找原因、出计划；没有对应专项的只读任务都归它。简单用 `explorer-easy`，困难用 `explorer-hard`。",
        "- 生成图片派生图工位，`seat` 用 `image-generator`，prompt 写清图像需求和产物路径，由它的对话模型自行调用生图服务。",
        "",
        "### 在 T3 Code 里这样派，不用上面的派法和工位",
        "",
        "- 任何派出的任务（含只读调查和评审）先调 AgentNave `recommend_seat`：不带任务先取 T3 工位，按任务类型和难度选一个填进 `seat`，再按回执用 `delegate_task`；工位是用户指定的设置，同 CLI 也这样派，不用 `start_agent`、`start_agents`。先查后改的调查在 `access=\"read\"` 时标 `may_implement=true`（或指定非生图可写工位），确认后对同一子线程用 `t3_thread_send(mode=\"queue\")` 续接。评审把角色名填进 `seat`，只把允许同时执行的独立任务一次交出。",
        "- 选位工具没列出就先加载或稍等，仍不可用就告诉用户，不跳过选位，也不因此自己做完。",
        "- 用户点名 CLI、T3 账号或模型时，按 T3 的模型列表直接派，说明用了哪个模型；用不了就告诉用户，不换别的。",
        "- 开会仍用 AgentNave 并按会议回执收件，`list_members` 只用来选会议成员；其余等待、隔离和收件按 T3，不主动调用 `t3_worktree_handoff`（需隔离的写任务或先查后改给子任务开 `isolation:\"worktree\"`；非 git 仓库、依赖未提交改动、要求原地改，或已在目标任务 worktree 且单人写时用 `shared`）。",
        "- 用户自己写的自定义规则。",
    ]
    .join("\n");
    let migrated = roles::migrate_legacy(&old_split);
    let expected = [
        catalog::section("shared"),
        catalog::section("parallel_writes_when_asked"),
        catalog::section("shared_checks"),
        catalog::section("meetings_when_asked"),
        catalog::section("dispatch_split"),
        roles::sections(false)["explorer"].as_str().unwrap(),
        catalog::section("image_generation"),
        catalog::section("t3_head"),
        catalog::section("t3_entry"),
        catalog::section("t3_pick_boss"),
        catalog::section("t3_tail"),
        "\n- 用户自己写的自定义规则。",
    ]
    .concat();
    assert_eq!(migrated, expected);
    assert_eq!(roles::migrate_legacy(&migrated), migrated);

    let old_extras = [
        "- boss 只负责编排（已开启）：「谁来做」一条里 boss 自己做的那块也派出，boss 只拆分、写简报、验收和合入；读到能写出简报为止，调查、实现和写作全部派出。",
        "- 并行写入：只读任务可自行决定并行。同时有两个及以上可写任务（含 boss 自己改文件）算并行写入，由 boss 在计划确认后决定；前提是互不依赖、不改同一组文件、各用独立隔离目录，做不到或项目不许建 worktree 就串行。",
        "- 用 AgentNave 派发，`seat` 用 `auto` 并传 `access`，由决策模型选工位；允许同时执行的独立任务用 `start_agents` 一次交出。用户点名 CLI 时也通过 AgentNave，不在终端直接运行。明显选错或选不出时从 `list_members` 目录改选并说明，再不行就自己完成或报告；不静默换模型，没有生图工位不拿别的顶替。",
        "- 派本机任务用 `recommend_seat` 代替 `orchestrator_capabilities`，回执里的 target 直接填进 `delegate_task`；只有派到其他机器才调 `orchestrator_capabilities`。",
        "- 任何派出的任务（含只读调查和评审）先调 AgentNave `recommend_seat` 由决策模型选工位，再按回执用 `delegate_task`；工位是用户指定的设置，同 CLI 也这样派，不用 `start_agent`、`start_agents`。先查后改的调查在 `access=\"read\"` 时标 `may_implement=true`（或指定非生图可写工位），确认后对同一子线程用 `t3_thread_send(mode=\"queue\")` 续接。评审把角色名填进 `seat`，只把允许同时执行的独立任务一次交出。",
        "- 任何派出的任务（含只读调查和评审）先调 AgentNave `recommend_seat`：不带任务先取 T3 工位，按任务类型和难度选一个填进 `seat`，再按回执用 `delegate_task`；工位是用户指定的设置，同 CLI 也这样派，不用 `start_agent`、`start_agents`。",
        "- 用户点名 CLI、T3 账号或模型时按 T3 的模型列表直接派，说明用了哪个；用不了就告诉用户，不换别的。",
    ]
    .join("\n");
    let migrated_extras = roles::migrate_legacy(&old_extras);
    assert_eq!(
        migrated_extras,
        [
            catalog::catalog()["switches"]["lead_only"]["when_true"]
                .as_str()
                .unwrap(),
            catalog::section("parallel_writes_by_boss").trim_start(),
            catalog::section("dispatch_decision")
                .lines()
                .find(|line| line.contains("`seat` is `auto`"))
                .unwrap(),
            catalog::section("t3_entry").trim_start(),
            catalog::section("t3_pick_decision").trim_start(),
            catalog::section("t3_pick_boss").trim_start(),
            catalog::section("t3_tail")
                .lines()
                .find(|line| line.starts_with("- When the user names a CLI"))
                .unwrap(),
        ]
        .join("\n")
    );
    assert_eq!(roles::migrate_legacy(&migrated_extras), migrated_extras);
    assert!(!migrated_extras.contains("orchestrator_capabilities"));

    // Whole-line migration for the old t3_entry: preserves CRLF/prefix/suffix and deduplicates.
    let old_entry = "- 派本机任务用 `recommend_seat` 代替 `orchestrator_capabilities`，回执里的 target 直接填进 `delegate_task`；只有派到其他机器才调 `orchestrator_capabilities`。";
    let current_entry = catalog::section("t3_entry").trim_start();
    let custom_with_affixes =
        format!("{old_entry}\r\n{old_entry}\r\n前缀 {old_entry}\r\n{old_entry} 后缀");
    let migrated_affixes = roles::migrate_legacy(&custom_with_affixes);
    assert_eq!(
        migrated_affixes,
        format!("{current_entry}\r\n前缀 {old_entry}\r\n{old_entry} 后缀")
    );
    assert_eq!(roles::migrate_legacy(&migrated_affixes), migrated_affixes);

    // Pre-ADR-0153 Phase 3 lines migrate cleanly to the current mixed target/start_bot/blocked wording.
    let pre_phase3 = [
        "- 决策模型选位，单项 `seat` 用 `auto` 时传 `access`（`read` 或 `write`）。用户点名 CLI 也经 AgentNave 派发。明显选错或选不出时改选并说明，再不行自己做或报告；不静默换模型，没有生图工位不拿别的顶替。",
        "- 按任务类型和难度选下列工位，经 AgentNave 派发，用户点名 CLI 也一样。同难度专项优先（不可用时由服务按同难度通用工位兜底），全部不可用时自己做或报告；不跨难度、不静默换模型。",
        "- 本机未点名派发以 `recommend_seat` 回执 `target` 为准，原样填进 `delegate_task`；用户点名或派往远端时按目标机模型列表选择。",
        "- 本机由决策模型选工位，同 CLI 也按该工位派发。评审用对应槽位。",
        "- 本机不带任务先取 T3 工位，按类型和难度填 `seat`，评审用对应槽位。同 CLI 也按该工位派发。",
        "- 用户点名 CLI、T3 账号或模型时按 T3 列表直派，本机遇额度上限经 `recommend_seat` 换备选，无备选或禁止替换就停。其他原因不可用时不换。远程依次选点名、收藏、合用的模型，填 `providerInstanceId` 和 `model`。报告实际候选或阻塞。",
        "- 开会仍用 AgentNave。不主动调 `t3_worktree_handoff`。",
    ]
    .join("\n");
    let migrated_phase3 = roles::migrate_legacy(&pre_phase3);
    assert_eq!(
        migrated_phase3,
        [
            catalog::section("dispatch_decision")
                .lines()
                .find(|line| line.contains("`seat` is `auto`"))
                .unwrap(),
            catalog::section("dispatch_split")
                .lines()
                .find(|line| line.contains("At the same difficulty, prefer custom seats"))
                .unwrap(),
            catalog::section("t3_entry").trim_start(),
            catalog::section("t3_pick_decision").trim_start(),
            catalog::section("t3_pick_boss").trim_start(),
            catalog::section("t3_tail")
                .lines()
                .find(|line| line.starts_with("- When the user names a CLI"))
                .unwrap(),
            catalog::section("t3_tail")
                .lines()
                .find(|line| line.starts_with("- Meetings still use AgentNave"))
                .unwrap(),
        ]
        .join("\n")
    );
    assert_eq!(roles::migrate_legacy(&migrated_phase3), migrated_phase3);

    // Lines trimmed to keep the block within its byte budget migrate to the current wording.
    let pre_trim = [
        "- 决策模型一次匹配工位与专业员工：单项 `seat` 用 `auto` 时传 `access`（`read` 或 `write`），命中直派；点名员工走 `start_bot`（不增权、缺失或重名报）。点名与指定范围优先；失败或阻塞不回落，选错或无匹配再改选、自做或报，不静默换模型或顶替生图。",
        "- 选位工具没列出时先加载或稍等，仍不可用就报告，不跳过选位或自行完成。",
    ]
    .join("\n");
    let migrated_trim = roles::migrate_legacy(&pre_trim);
    assert_eq!(
        migrated_trim,
        [
            catalog::section("dispatch_decision")
                .lines()
                .find(|line| line.contains("`seat` is `auto`"))
                .unwrap(),
            catalog::section("t3_tail")
                .lines()
                .find(|line| line.starts_with("- If the seat-picking tool"))
                .unwrap(),
        ]
        .join("\n")
    );
    assert_eq!(roles::migrate_legacy(&migrated_trim), migrated_trim);
}

#[test]
fn legacy_deliverable_lines_are_removed_idempotently_after_moving_to_router_skill() {
    assert!(!catalog::section("shared").contains("- 一次派发"));
    for old in [
        "- 一次派发交一个能单独验收的结果（含证明它的测试和文档）；有依赖的串行，要看前一步结论的先只做到能决定的那一步，「开会」一条允许时可以开会。",
        "- 一次派发交一个能单独验收的结果（含证明它的测试和文档）；有依赖的串行，要看前一步结论的先只做到能决定的那一步，「开会」一条允许时可以开会；默认分开派，谁先完成谁先叫醒，只有结果要合在一起才能用（对比、汇总、择优）才整批派并等齐，拿不准就分开派。",
        "- 一次派发交一个能单独验收的结果（含证明它的测试和文档）；有依赖的串行，要看前一步结论的先只做到能决定的那一步，「开会」一条允许时可以开会；先回能推进的（耗时不一的执行）逐个收，先回只能等的（多路探索、对比）整批等齐，混跑或拿不准逐个收。",
    ] {
        let custom = format!("用户正文\n{old}\n用户结尾");
        let migrated = roles::migrate_legacy(&custom);
        assert_eq!(migrated, "用户正文\n用户结尾");
        assert_eq!(roles::migrate_legacy(&migrated), migrated);
    }

    // Pre-router global rules lines (including boss_core) migrate cleanly to the slimmed wording.
    let pre_router = [
        "- 派活前必须按当前宿主的规则选位。入口仍不可用时报告。",
        "- 仅供直接与用户对话的主会话。子代理和会议席位只做自己的任务，不再派发或开会。冲突时以本文件其他规则为准。",
        "- 谁来做：看上下文在谁手里，不看任务大小。独立且不卡下一步的优先派出。boss 已读过或一两个文件就能读懂、且卡住下一步或只剩这一块的自己做，刚收敛的讨论也由 boss 定稿。只有子代理读过就续接，要读很多文件就先派调查，其余派出。长时间构建、全量测试、界面实测、批量机械修改这类输出大的工作派出，定向验收除外。并发写入按「并行写入」一条。",
        "- 谁来做（主干保守）：核心设计和主干代码 boss 自己写，不看任务大小。只读调查与调研、不碰主干的独立改动、专业员工与生图的活派出；只有子代理读过就续接，要读很多文件就先派调查。长时间构建、全量测试、界面实测、批量机械修改这类输出大的工作派出，定向验收除外。并发写入按「并行写入」一条。",
        PRE_ROUTER_BRIEF,
        "- 并行写入：两个及以上可写任务（含 boss 自己改文件）同时进行，须用户本人对当前任务指明，同意 boss 的建议也算；还须互不依赖、不改同一组文件、各用独立隔离目录，做不到或项目不许建 worktree 就串行。只读任务可自行并行。",
        "- 并行写入：两个及以上可写任务（含 boss 自己改文件）同时进行，由 boss 在计划确认后决定；须互不依赖、不改同一组文件、各用独立隔离目录，做不到或项目不许建 worktree 就串行。只读任务可自行并行。",
        "- 用户点名 CLI、T3 账号或模型时按 T3 列表直派，本机遇额度上限经 `recommend_seat` 换备选，无备选或禁止替换就停。其他原因不可用时不换；点名员工不增权、冲突报。远程按点名、收藏、合用填 `providerInstanceId` 和 `model`，报候选或阻塞。",
    ]
    .join("\n");
    let migrated_pre_router = roles::migrate_legacy(&pre_router);
    assert_eq!(
        migrated_pre_router,
        [
            catalog::section("shared")
                .lines()
                .find(|line| line.starts_with("- Before dispatching"))
                .unwrap(),
            catalog::section("shared")
                .lines()
                .find(|line| line.starts_with("- For supervisors"))
                .unwrap(),
            catalog::catalog()["switches"]["boss_core"]["when_false"]
                .as_str()
                .unwrap(),
            catalog::catalog()["switches"]["boss_core"]["when_true"]
                .as_str()
                .unwrap(),
            BRIEF,
            catalog::section("parallel_writes_when_asked").trim_start(),
            catalog::section("parallel_writes_by_boss").trim_start(),
            catalog::section("t3_tail")
                .lines()
                .find(|line| line.starts_with("- When the user names a CLI"))
                .unwrap(),
        ]
        .join("\n")
    );
    assert_eq!(
        roles::migrate_legacy(&migrated_pre_router),
        migrated_pre_router
    );
}

#[test]
fn custom_copied_from_base_preset_has_one_dispatch_entry_and_one_t3_section() {
    let intro = r#"## AgentNave 编排偏好

- 仅供直接与用户对话的主会话使用；被派发的任务、会议席位和子代理只做自己的任务，不再派发或开会。与本文件其他规则冲突时以其他规则为准。"#;
    let copied_t3 = r#"

### 在 T3 Code 里：不用上面的派法和工位

- 派到本机的任务（含只读调查和评审）先调 AgentNave `recommend_seat`：不带任务先取 T3 工位，按任务类型和难度选一个填进 `seat`，再按回执用 `delegate_task`；工位是用户指定的设置，同 CLI 也这样派，不用 `start_agent`、`start_agents`。
- 选位工具没列出就先加载或稍等，仍不可用就告诉用户，不跳过选位，也不因此自己做完。
- 用户点名 CLI、T3 账号或模型时按 T3 列表直派，本机遇额度上限经 `recommend_seat` 换备选，无备选或禁止替换才停；派到其他机器不用工位，从其列表依次取点名的、收藏的、合用的并填 `providerInstanceId` 和 `model`。其他不可用不换，均说明用了哪个。
- 开会仍用 AgentNave；其余按回执，不主动调 `t3_worktree_handoff`。"#;
    let home = tempfile::tempdir().unwrap();
    let apps = [App {
        key: "codex",
        id: "codex",
        label: "Codex",
        root: home.path().join(".codex"),
    }];
    let t3 = json!({"bosses": ["codex"]});
    let entry = catalog::section("t3_entry").trim_start();
    for copied in ["", copied_t3] {
        let custom = format!("{intro}{copied}\n- 用户正文。");
        let mut document = json!({"preset": "custom", "custom": custom});
        let before = wanted(&apps, home.path(), &document, Some(&t3));
        migrate_custom(&mut document, "boss");
        let after = wanted(&apps, home.path(), &document, Some(&t3));
        assert_eq!(before, after);
        let [(_, text)] = after.as_slice() else {
            panic!("expected one rules file");
        };
        assert!(
            text.lines()
                .find(|line| line.starts_with("- "))
                .unwrap()
                .contains("look up the dispatch entry by its exact tool name"),
            "{text}"
        );
        assert_eq!(
            text.matches("look up the dispatch entry by its exact tool name")
                .count(),
            1
        );
        assert_eq!(text.matches(entry).count(), 1);
        assert_eq!(text.matches(catalog::section("t3_head").trim()).count(), 1);
        assert!(text.contains("- 用户正文。"));
    }
}

#[test]
fn t3_named_model_line_without_quota_fallback_migrates_to_current_wording() {
    let current = catalog::section("t3_tail")
        .lines()
        .find(|line| line.starts_with("- When the user names a CLI"))
        .unwrap();
    assert!(current.contains(
        "On this machine, if it hits a usage limit, get a fallback through `recommend_seat`"
    ));
    let old = "- 用户点名 CLI、T3 账号或模型时按 T3 的模型列表直接派；派到其他机器时工位不适用，不调 `recommend_seat`，从那台的模型列表依次取点名的、收藏的、按难度合用的，显式填 `providerInstanceId` 和 `model`。都说明用了哪个；点名的用不了就告诉用户，不换别的。";
    let migrated = roles::migrate_legacy(&format!("{old}\n用户正文"));
    assert_eq!(migrated, format!("{current}\n用户正文"));
    assert_eq!(roles::migrate_legacy(&migrated), migrated);
}

#[test]
fn derived_terminal_clause_in_shared_intro_migrates_to_current_intro() {
    let expected_intro = catalog::section("shared")
        .lines()
        .filter(|line| {
            line.starts_with("- Before dispatching") || line.starts_with("- For supervisors")
        })
        .collect::<Vec<_>>()
        .join("\n");
    let old_shared = "- 仅供直接与用户对话的主会话（含派生终端会话）使用；被派发的任务、会议席位和子代理只做自己的任务，不再派发或开会。与本文件其他规则冲突时以其他规则为准。";
    let old_meetings = "- 仅供直接与用户对话的主会话（含派生终端会话）使用；被派发的任务、会议席位和各类子代理只完成自己的任务，不再派发或开会。与本文件其他规则冲突时，以其他规则为准。";
    assert_eq!(roles::migrate_legacy(old_shared), expected_intro);
    assert_eq!(roles::migrate_legacy(old_meetings), expected_intro);
}

#[test]
fn codex_tool_search_shared_entry_migrates_and_deduplicates() {
    let current = catalog::section("shared")
        .lines()
        .find(|line| line.starts_with("- Before dispatching"))
        .unwrap();
    let old = "- 派活前必须按当前宿主的规则选位。Codex 用 `tool_search` 加载派发入口。入口仍不可用时报告。";
    let migrated = roles::migrate_legacy(&format!("{old}\n用户正文"));
    assert_eq!(migrated, format!("{current}\n用户正文"));
    assert_eq!(roles::migrate_legacy(&migrated), migrated);
    // An older copy beside the current entry line collapses to one line.
    assert_eq!(
        roles::migrate_legacy(&format!("{old}\n{current}\n用户正文")),
        format!("{current}\n用户正文")
    );
}

#[test]
fn memory_switches_default_to_the_keepygaga_hosts_and_follow_shared_files() {
    let home = tempfile::tempdir().unwrap();
    let h = home.path();
    let app = |key, id, root: &str| App {
        key,
        id,
        label: key,
        root: h.join(root),
    };
    let apps = [
        app("claude", "claude", ".claude"),
        app("grok", "grok", ".grok"),
        app("codex", "codex", ".codex"),
        app("antigravity", "antigravity", ".gemini/config"),
        app("hermes", "hermes", ".hermes"),
        app("zcode", "zcode", ".zcode"),
        app("codebuddy", "codebuddy", ".codebuddy"),
    ];
    assert_eq!(
        memory_switches(&apps, h, &json!({})),
        json!({
            "claude": true, "grok": true, "codex": true, "antigravity": true,
            "hermes": true, "zcode": false, "codebuddy": false,
        })
    );
    // Grok reads Claude's file, so a saved switch on either row covers both.
    let saved = json!({"grok": false, "zcode": true});
    let switches = memory_switches(&apps, h, &saved);
    assert_eq!(switches["claude"], false);
    assert_eq!(switches["grok"], false);
    assert_eq!(switches["zcode"], true);
    assert_eq!(switches["codex"], true);
}

#[test]
fn memory_block_syncs_independently_from_orchestration_and_guards_markers() {
    let home = tempfile::tempdir().unwrap();
    let h = &home.path().canonicalize().unwrap();
    let app = |id, label, root: &str| App {
        key: id,
        id,
        label,
        root: h.join(root),
    };
    let installed = [
        app("claude", "Claude", ".claude"),
        app("grok", "Grok", ".grok"),
        app("codex", "Codex", ".codex"),
        app("zcode", "ZCode", ".zcode"),
    ];
    let connected = &installed;
    let backups = std::cell::RefCell::new(Vec::<PathBuf>::new());
    let backup = |path: &Path, _: &[u8]| {
        backups.borrow_mut().push(path.to_path_buf());
        Ok(())
    };
    std::fs::create_dir_all(h.join(".claude")).unwrap();
    let own = "# 我的规则\n\n- 保留\n";
    std::fs::write(h.join(".claude/CLAUDE.md"), own).unwrap();

    // Sync both orchestration and L0 memory together.
    let doc = json!({"version": 1, "preset": "split"});
    let l0 = "记忆根：/tmp/mem\n- [stated] 测试";
    let saved = json!({"claude": true, "grok": true, "codex": true, "zcode": false});
    let failures = sync_with_memory(
        &installed,
        connected,
        h,
        &doc,
        None,
        &[],
        &backup,
        false,
        Some((&saved, MemoryL0::Ready(l0))),
    );
    assert!(failures.is_empty(), "{failures:?}");

    let claude_md = std::fs::read_to_string(h.join(".claude/CLAUDE.md")).unwrap();
    assert!(claude_md.contains(START));
    assert!(claude_md.contains(&memory_block(l0)));
    // Grok shares Claude's file so it gets no duplicate memory block.
    assert!(!h.join(".grok/AGENTS.md").exists());
    // Codex has memory enabled -> gets both blocks.
    assert!(
        std::fs::read_to_string(h.join(".codex/AGENTS.md"))
            .unwrap()
            .contains(&memory_block(l0))
    );
    // ZCode has memory disabled -> gets orchestration only, no memory block.
    let zcode_md = std::fs::read_to_string(h.join(".zcode/AGENTS.md")).unwrap();
    assert!(zcode_md.contains(START) && !zcode_md.contains(MEMORY_START));

    // Unchanged sync writes nothing (no extra backups).
    backups.borrow_mut().clear();
    assert!(
        sync_memory(
            &installed,
            connected,
            h,
            &saved,
            MemoryL0::Ready(l0),
            &[],
            &backup
        )
        .is_empty()
    );
    assert!(backups.borrow().is_empty());

    // Turning orchestration off keeps the memory block and user content intact.
    assert!(
        sync_with_memory(
            &installed,
            connected,
            h,
            &json!({"preset": "off"}),
            None,
            &[],
            &backup,
            false,
            Some((&saved, MemoryL0::Ready(l0))),
        )
        .is_empty()
    );
    assert_eq!(
        std::fs::read_to_string(h.join(".claude/CLAUDE.md")).unwrap(),
        format!("{own}\n{}\n", memory_block(l0))
    );
    assert!(!h.join(".zcode/AGENTS.md").exists());

    // Same root offline keeps enabled blocks. Switching to a different unreadable root clears
    // stale content from the old root; explicitly disabling removes blocks even offline.
    let same_root = Path::new("/tmp/mem");
    assert!(
        sync_memory(
            &installed,
            connected,
            h,
            &saved,
            MemoryL0::Unavailable(same_root),
            &[],
            &backup
        )
        .is_empty()
    );
    assert!(
        std::fs::read_to_string(h.join(".claude/CLAUDE.md"))
            .unwrap()
            .contains(&memory_block(l0))
    );
    let other_root = Path::new("/tmp/other-mem");
    assert!(
        sync_memory(
            &installed,
            connected,
            h,
            &saved,
            MemoryL0::Unavailable(other_root),
            &[],
            &backup
        )
        .is_empty()
    );
    assert_eq!(
        std::fs::read_to_string(h.join(".claude/CLAUDE.md")).unwrap(),
        own
    );
    assert!(!h.join(".codex/AGENTS.md").exists());
    // Restore block before testing offline disable.
    assert!(
        sync_memory(
            &installed,
            connected,
            h,
            &saved,
            MemoryL0::Ready(l0),
            &[],
            &backup
        )
        .is_empty()
    );
    let off = json!({"claude": false, "grok": false, "codex": false, "zcode": false});
    assert!(
        sync_memory(
            &installed,
            connected,
            h,
            &off,
            MemoryL0::Unavailable(same_root),
            &[],
            &backup
        )
        .is_empty()
    );
    assert_eq!(
        std::fs::read_to_string(h.join(".claude/CLAUDE.md")).unwrap(),
        own
    );
    assert!(!h.join(".codex/AGENTS.md").exists());

    // Round-trip splice_memory when file already holds an orchestration block.
    let with_orch = splice(own, Some("orch")).unwrap();
    let with_both = splice_memory(&with_orch, Some(l0)).unwrap();
    assert_eq!(splice_memory(&with_both, None).unwrap(), with_orch);
    let orch_removed_first = splice(&with_both, None).unwrap();
    assert_eq!(orch_removed_first, format!("{own}\n{}\n", memory_block(l0)));

    // Lone/broken memory marker is refused without touching file.
    let broken = format!("mine\n{MEMORY_START}\npartial\n");
    std::fs::write(h.join(".codex/AGENTS.md"), &broken).unwrap();
    let failures = sync_memory(
        &installed,
        connected,
        h,
        &saved,
        MemoryL0::Ready(l0),
        &[],
        &backup,
    );
    assert_eq!(failures.len(), 1);
    assert_eq!(
        std::fs::read_to_string(h.join(".codex/AGENTS.md")).unwrap(),
        broken
    );
    assert!(check_custom(MEMORY_START).is_err());
    assert!(check_custom(MEMORY_END).is_err());
}

#[test]
fn codex_lookup_clause_only_appears_in_codex_rule_files() {
    let home = tempfile::tempdir().unwrap();
    let apps = [
        App {
            key: "codex",
            id: "codex",
            label: "Codex",
            root: home.path().join(".codex"),
        },
        App {
            key: "claude",
            id: "claude",
            label: "Claude Code",
            root: home.path().join(".claude"),
        },
        App {
            key: "antigravity",
            id: "antigravity",
            label: "Antigravity CLI",
            root: home.path().join(".gemini/config"),
        },
    ];
    let document = json!({"preset": "split"});
    let files = wanted(&apps, home.path(), &document, None);
    let codex_text = &files
        .iter()
        .find(|(path, _)| path.starts_with(home.path().join(".codex")))
        .unwrap()
        .1;
    let claude_text = &files
        .iter()
        .find(|(path, _)| path.starts_with(home.path().join(".claude")))
        .unwrap()
        .1;
    let agy_text = &files
        .iter()
        .find(|(path, _)| path.starts_with(home.path().join(".gemini")))
        .unwrap()
        .1;
    assert!(
        codex_text.contains("Codex: look up the dispatch entry by its exact tool name"),
        "{codex_text}"
    );
    assert!(
        !claude_text.contains("Codex: look up the dispatch entry by its exact tool name"),
        "{claude_text}"
    );
    assert!(
        !agy_text.contains("Codex: look up the dispatch entry by its exact tool name"),
        "{agy_text}"
    );
}

#[test]
fn custom_text_and_t3_only_take_the_sentence_of_whoever_picks_the_seats() {
    let section = catalog::section;
    let first = |name: &str| {
        section(name)
            .trim_start_matches('\n')
            .lines()
            .next()
            .unwrap()
            .to_owned()
    };
    let (boss, decision) = (first("dispatch_split"), first("dispatch_decision"));
    let (t3_boss, t3_decision) = (first("t3_pick_boss"), first("t3_pick_decision"));
    // A custom text copied under either picker keeps the user's words and swaps only ours.
    for copied in [&boss, &decision] {
        let custom = format!("- 用户正文。\n{copied}\n{t3_boss}\n- 结尾。");
        let doc = |picker: &str| {
            json!({"preset": "custom", "custom": custom, "picker": picker,
            "enabled_roles": []})
        };
        let as_boss = text_of(&doc("boss"), "custom").unwrap();
        assert!(
            as_boss.contains(&boss) && !as_boss.contains(&decision),
            "{as_boss}"
        );
        assert!(as_boss.contains(&t3_boss) && !as_boss.contains(&t3_decision));
        let as_decision = text_of(&doc("decision"), "custom").unwrap();
        assert!(as_decision.contains(&decision) && !as_decision.contains(&boss));
        assert!(as_decision.contains(&t3_decision) && !as_decision.contains(&t3_boss));
        for text in [&as_boss, &as_decision] {
            assert!(text.starts_with("- 用户正文。\n") && text.ends_with("- 结尾。"));
        }
        // Saving the migration writes the same swap into the stored text.
        let mut saved = doc("decision");
        migrate_custom(&mut saved, "decision");
        assert!(saved["custom"].as_str().unwrap().contains(&decision));
        assert!(!saved["custom"].as_str().unwrap().contains(&boss));
    }
    // A custom text without either sentence is left as written.
    let own = json!({"preset": "custom", "custom": "- 只有我的话。", "picker": "decision",
        "enabled_roles": []});
    assert_eq!(text_of(&own, "custom").unwrap(), "- 只有我的话。");
    // T3 sections follow the picker in custom mode as in split work.
    for picker in ["boss", "decision"] {
        let doc = json!({"preset": "custom", "custom": "x", "picker": picker});
        let suffix = catalog::t3_additions(&doc, "custom", true).unwrap();
        let (wanted, other) = if picker == "decision" {
            (&t3_decision, &t3_boss)
        } else {
            (&t3_boss, &t3_decision)
        };
        assert!(suffix.contains(wanted.as_str()) && !suffix.contains(other.as_str()));
        // T3 orchestration alone ends in its own picker sentence too.
        let only = catalog::t3_only_text(&json!({"picker": picker}), &T3_BOSSES);
        assert!(
            only.contains(wanted.as_str()) && !only.contains(other.as_str()),
            "{only}"
        );
    }
    assert_eq!(
        catalog::t3_additions(&json!({"picker": "decision"}), "meetings", true),
        None
    );
}

#[test]
fn copied_pre_fleet_generated_lines_still_switch_picker_and_keep_one_t3_suffix() {
    let own = "我写的 boss、子 Boss 和蜂群规则，点名员工走我的流程。";
    let old = r#"- 决策模型一次匹配工位与专业员工：单项 `seat` 用 `auto` 时传 `access`，命中直派；点名员工走 `start_bot`（不增权、缺失或重名报）。点名与指定范围优先；失败或阻塞不回落，选错或无匹配再改选、自做或报，不静默换模型或顶替生图。

### 在 T3 Code 里：不用上面的派法和工位

- 本机 `recommend_seat` 只选不启，逐项互斥：`target` 传 `delegate_task`，`start_bot` 调 `start_bot`，阻塞即停报；点名与远端按目标机列表，远端不带本机员工与记忆。
- 本机不带任务先取 T3 工位与员工简介，按类型难度填 `seat`（员工传 `bot`），评审用槽位，同 CLI 也按工位派发。
- 选位工具没列出时先加载或稍等，不跳过选位或自行完成。
- 用户点名 CLI、T3 账号或模型时按 T3 列表直派，本机遇额度上限经 `recommend_seat` 换备选，无备选或禁止替换就停。其他原因不可用时不换；点名员工不增权、冲突报（远端与换候选细则见 `agentnave-manager`）。
- 开会仍用 AgentNave，员工同走它。不主动调 `t3_worktree_handoff`。"#;
    let mut doc = json!({"preset": "custom", "custom": format!("{own}\n{old}")});
    migrate_custom(&mut doc, "decision");
    let current = doc["custom"].as_str().unwrap();
    assert!(current.starts_with(own));
    assert!(current.contains(catalog::section("t3_pick_decision").trim()));
    assert!(current.contains("Specialists named by the user go through"));
    let suffix = catalog::t3_additions(&doc, "custom", true).unwrap();
    assert_eq!(append_custom_t3(current.into(), &suffix), current);
    assert_eq!(roles::migrate_legacy(current), current);
}

#[test]
fn copied_generated_lines_follow_the_renamed_skills() {
    let own = "- 我自己写的：交接用 `agentnave-handover`，编排用 `agentnave-manager`。";
    let document = json!({"meeting": {"count": 4}});
    let preset =
        catalog::preset_text(&document, "split").unwrap() + &catalog::t3_suffix("split").unwrap();
    let mut names = 0;
    for current in preset.lines().filter(|line| line.contains("`agn-")) {
        names += 1;
        for handoff in ["agentnave-handoff", "agentnave-handover"] {
            // A Codex rules file carries its lookup clause inside the entry line.
            for codex_reader in [false, true] {
                let old = current
                    .replace("`agn-handoff`", &format!("`{handoff}`"))
                    .replace("`agn-", "`agentnave-");
                let old = apply_reader_clauses(old, codex_reader);
                assert_eq!(
                    roles::migrate_legacy(&format!("{own}\n{old}\n")),
                    format!("{own}\n{current}\n")
                );
            }
        }
    }
    // The entry, who-does-it, brief, review, meeting and named-model lines.
    assert_eq!(names, 6);
}

#[test]
fn custom_copied_named_t3_section_is_not_duplicated_and_swaps_picker() {
    let base_t3 = catalog::t3_suffix_variants("split")
        .into_iter()
        .find(|s| s.contains(catalog::section("t3_pick_boss_named")))
        .expect("named T3 suffix variant");
    let custom = format!("## AgentNave 编排偏好\n\n- 自定义正文。{base_t3}");
    let suffix = catalog::t3_additions(&json!({"picker": "boss"}), "custom", true).unwrap();
    let combined = append_custom_t3(custom.clone(), &suffix);
    assert_eq!(combined, custom);
    let swapped = catalog::swap_picker(&custom, "decision");
    assert!(swapped.contains(catalog::section("t3_pick_decision_named")));
    assert!(!swapped.contains(catalog::section("t3_pick_boss_named")));
}

fn has_cjk(text: &str) -> bool {
    text.chars()
        .any(|c| matches!(c, '\u{3000}'..='\u{9fff}' | '\u{ff00}'..='\u{ffef}'))
}

fn code_spans(text: &str) -> Vec<&str> {
    let mut spans: Vec<&str> = text.split('`').skip(1).step_by(2).collect();
    spans.sort_unstable();
    spans.dedup();
    spans
}

/// Retired Chinese lines still identify the same tools, skills and fields.
#[test]
fn legacy_lines_match_the_english_catalog() {
    assert!(catalog::catalog().get("en").is_none());
    for (name, section) in catalog::catalog()["sections"].as_object().unwrap() {
        assert!(!has_cjk(section.as_str().unwrap()), "{name}");
    }
    for &(old, name, index) in roles::LEGACY_PRESET_LINES {
        let current = catalog::section(name)
            .lines()
            .filter(|line| !line.is_empty())
            .nth(index)
            .unwrap();
        assert_eq!(code_spans(old), code_spans(current), "{name}");
        assert_eq!(roles::migrate_legacy(old), current, "{name}");
    }
}

/// Every document writes wholly in English, keeps to one language, and every clause that the
/// switches look for is really in the text.
#[test]
fn english_rules_follow_every_switch_without_chinese_left() {
    for n in 0..64 {
        let bit = |i: u32| n & (1 << i) != 0;
        let document = json!({"preset": "split",
            "picker": if bit(0) { "decision" } else { "boss" },
            "boss_core": bit(1), "lead_only": bit(2) && !bit(1),
            "extensions": {"specialists": bit(3), "score": bit(4)},
            "has_configured_bots": bit(3) && bit(5),
            "image_generation": [{"provider": "codex", "model": "chat"}],
            "split_options": {"parallel_writes": bit(4), "meetings": bit(5)}});
        let suffix = catalog::t3_additions(&document, "split", true).unwrap();
        for text in [
            catalog::preset_text_for_t3(&document, "split", &suffix).unwrap(),
            catalog::t3_only_text(&document, &T3_BOSSES),
        ] {
            let text = apply_reader_clauses(catalog::apply_specialists(&document, text), true);
            assert!(!has_cjk(&text), "{n}: {text}");
            assert!(text.contains("look up the dispatch entry by its exact tool name"));
            assert_eq!(
                text.contains("the supervisor writes the core"),
                bit(1),
                "{n}"
            );
            if !bit(3) {
                assert!(
                    !text.contains("start_bot") && !text.contains("`bot`"),
                    "{n}: {text}"
                );
            }
            let mut on = document.clone();
            on["extensions"]["specialists"] = json!(true);
            let mut off = document.clone();
            off["extensions"]["specialists"] = json!(false);
            let shown = catalog::apply_specialists(&on, text);
            let hidden = catalog::apply_specialists(&off, shown.clone());
            assert_eq!(catalog::apply_specialists(&on, hidden), shown);
        }
    }
    let meetings = text_of(&json!({"preset": "meetings"}), "meetings").unwrap();
    assert!(!has_cjk(&meetings) && meetings.contains("agn-meeting"));
}

/// Custom text stays in the user's words; only our own copied lines follow the seats, and never
/// twice in two languages.
#[test]
fn custom_rules_keep_their_language_and_their_copied_lines_still_follow() {
    let zh_line = "- 生图工位按 `list_members` 职责点名，prompt 写需求和产物路径。";
    let en_line = catalog::section("image_generation").trim_start();
    for (copied, other) in [(zh_line, en_line), (en_line, zh_line)] {
        let mut document = json!({"preset": "custom",
                "custom": format!("我的规则 mine\n{copied}"),
                "image_generation": [{"provider": "codex", "model": "chat"}]});
        let text = text_of(&document, "custom").unwrap();
        assert!(
            text.contains("我的规则 mine") && text.contains(en_line),
            "{text}"
        );
        assert_eq!(
            text.matches(copied).count() + text.matches(other).count(),
            1
        );
        document["image_generation"] = json!([]);
        let text = text_of(&document, "custom").unwrap();
        assert!(!text.contains(zh_line) && !text.contains(en_line), "{text}");
    }
}

#[test]
fn copied_chinese_core_switch_follows_specialists_after_upgrade() {
    let old = "- 谁来做（主干保守）：核心设计和主干代码主管自己写；只读调查、独立改动与生图派出（细则见 `agn-manager`）。并发写入按「并行写入」一条。";
    let current = catalog::catalog()["switches"]["boss_core"]["when_true"]
        .as_str()
        .unwrap();
    for line in [
        old.to_owned(),
        old.replace("agn-manager", "agentnave-manager"),
    ] {
        let migrated = roles::migrate_legacy(&line);
        assert_eq!(migrated, current);
        let off =
            catalog::apply_specialists(&json!({"extensions":{"specialists":false}}), migrated);
        assert!(!off.contains("specialist work"));
        assert_eq!(
            catalog::apply_specialists(&json!({"extensions":{"specialists":true}}), off),
            current
        );
        let custom = format!("{line} 用户补充");
        assert_eq!(roles::migrate_legacy(&custom), custom);
    }
}

#[test]
fn copied_chinese_score_entry_handles_former_skill_names_before_switches() {
    let old = "- 派活前必须按当前宿主的规则选位。Codex 按确切工具名查派发入口，不整组列出。入口仍不可用时报告。复杂编排按需加载 `agentnave-manager`，交接用 `agentnave-handover`，批量打分用 `agentnave-score`。";
    for entry in [
        old.to_owned(),
        old.replace("Codex 按确切工具名查派发入口，不整组列出。", ""),
    ] {
        for score in [false, true] {
            let mut doc = json!({"custom":entry, "extensions":{"score":score}});
            migrate_custom(&mut doc, "boss");
            let text = doc["custom"].as_str().unwrap();
            assert!(text.contains("`agn-handoff`") && !has_cjk(text), "{text}");
            assert_eq!(text.contains("`agn-score`"), score);
            assert_eq!(roles::migrate_legacy(text), text);
        }
    }
}

#[test]
fn copied_chinese_preset_variants_upgrade_without_touching_user_text() {
    let entry = "- 派活前必须按当前宿主的规则选位。Codex 按确切工具名查派发入口，不整组列出。入口仍不可用时报告。复杂编排按需加载 `agn-manager`，交接用 `agn-handoff`，批量打分用 `agn-score`。";
    let old_role = "- 通用探索（只读，`explorer-easy/-hard`）：读代码和材料，查问题、找原因、出计划；没有对应专项的只读任务都归它。";
    let meeting = "- 开会默认 4 席，成员和人数以用户点名为准，超过 6 席须用户指定（参数见 `agn-meeting`／`agn-manager`）。";
    assert!(old_role.len() <= ROLE_LINE_BYTE_LIMIT);
    let quoted = format!("我的规则 {entry}");
    let old_picker = "- AgentNave 按方向难度派发，点名与范围优先。同难度优先自定义（list_members），通用兜底，无则自做或报；不跨难度、不静默换模型。";
    let legacy = [
        "shared",
        "parallel_writes_when_asked",
        "shared_checks",
        "meetings_on_tradeoffs",
    ]
    .into_iter()
    .flat_map(|section| {
        roles::LEGACY_PRESET_LINES
            .iter()
            .filter(move |(_, name, _)| *name == section)
            .map(move |&(line, _, index)| {
                if section == "shared" && index == 1 {
                    entry
                } else {
                    line
                }
            })
    })
    .chain([meeting, old_picker])
    .collect::<Vec<_>>()
    .join("\n");
    assert!(legacy.len() <= RULE_BLOCK_BYTE_LIMIT);
    let doc = json!({"preset":"custom", "picker":"decision", "enabled_roles":["explorer"],
        "custom":format!("{quoted}\n{legacy}\n{old_role}")});
    let text = text_of(&doc, "custom").unwrap();
    let generated = text.strip_prefix(&quoted).unwrap();
    assert!(!has_cjk(generated), "{generated}");
    assert_eq!(generated.matches("explorer-easy").count(), 1);
    assert!(generated.contains("Meetings default to 4 seats"));
    assert!(generated.contains("The decision model picks seats only"));
    assert!(generated.contains("Before dispatching"));
}

#[test]
fn an_offline_memory_root_keeps_its_block_in_either_language() {
    let home = tempfile::tempdir().unwrap();
    let h = &home.path().canonicalize().unwrap();
    let apps = [App {
        key: "claude",
        id: "claude",
        label: "Claude",
        root: h.join(".claude"),
    }];
    let file = h.join(".claude/CLAUDE.md");
    std::fs::create_dir_all(h.join(".claude")).unwrap();
    let (root, moved) = (h.join("offline"), h.join("other"));
    let backup = |_: &Path, _: &[u8]| Ok(());
    for interface in ["zh", "en"] {
        for label in ["记忆根：", "Memory root: "] {
            general::with_test_language(interface, || {
                let block = memory_block(&format!("{label}{}\n- [stated] 原话", root.display()));
                let content = format!("mine\n\n{block}\n");
                let sync = |root: &Path| {
                    std::fs::write(&file, &content).unwrap();
                    let failures = sync_memory(
                        &apps,
                        &apps,
                        h,
                        &json!({"claude": true}),
                        MemoryL0::Unavailable(root),
                        &[],
                        &backup,
                    );
                    assert!(failures.is_empty(), "{failures:?}");
                    std::fs::read_to_string(&file).unwrap()
                };
                assert_eq!(sync(&root), content, "{interface} {label}");
                assert!(!sync(&moved).contains(MEMORY_START), "{interface} {label}");
            });
        }
    }
}

#[test]
fn rules_errors_follow_the_interface_language() {
    for (interface, chinese) in [("zh", true), ("en", false)] {
        general::with_test_language(interface, || {
            for error in [
                check_custom("<!-- AGENTNAVE:END -->").unwrap_err(),
                check_custom(&"x".repeat(CUSTOM_LIMIT + 1)).unwrap_err(),
                splice(START, Some("x")).unwrap_err(),
                splice_memory(MEMORY_START, Some("x")).unwrap_err(),
            ] {
                assert_eq!(has_cjk(&error), chinese, "{error}");
            }
        });
    }
}
