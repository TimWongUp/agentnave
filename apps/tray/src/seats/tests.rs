use super::*;

fn custom(id: &str, role: &str, difficulty: &str) -> Value {
    json!({"id": id, "kind": "custom", "role": role, "description": role,
        "provider": "codex", "model": "gpt-6.1-sol", "access": "write", "difficulty": difficulty})
}

fn group(kind: &str, difficulty: &str) -> Value {
    let entry = roles::catalog()
        .as_array()
        .unwrap()
        .iter()
        .find(|role| role["group"] == kind)
        .unwrap();
    json!({"id": format!("{}-{difficulty}", entry["seat_prefix"].as_str().unwrap()),
        "kind": kind, "role": entry["name_zh"], "description": entry["scope_zh"],
        "provider": "claude", "model": "sonnet", "access": entry["access"],
        "difficulty": difficulty})
}

/// A card of an older specialty group, now only a preset.
fn legacy(kind: &str, difficulty: &str, role: &str) -> Value {
    let entry = roles::presets()
        .iter()
        .find(|preset| preset["group"] == kind)
        .unwrap();
    json!({"id": format!("{}-{difficulty}", entry["seat_prefix"].as_str().unwrap()),
        "kind": kind, "role": role, "description": entry["scope_zh"],
        "provider": "codex", "model": "o3", "access": entry["access"],
        "difficulty": difficulty})
}

fn image() -> Value {
    json!({"id": IMAGE_ID, "kind": "image", "role": "生图", "description": "生成图片。",
        "provider": "codex", "model": "gpt-6.1-terra", "access": "write"})
}

fn table(seats: Vec<Value>) -> Value {
    json!({"version": 1, "seats": seats})
}

fn fixture(folder: &str) -> Value {
    let path = samples()
        .parent()
        .unwrap()
        .join(folder)
        .join("invalid-legacy-kind.json");
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}

#[test]
fn startup_converts_only_specialty_cards_and_keeps_candidates() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let t3 = crate::t3_seats::FILE;
    let mut old = fixture("seats");
    let mut hard = old["seats"][0].clone();
    hard["difficulty"] = json!("hard");
    hard["id"] = json!("worker-writing-hard");
    hard["model"] = json!("o4-mini");
    old["seats"].as_array_mut().unwrap().push(hard);
    old["seats"][0]["fallbacks"] = json!([{"provider":"claude","model":"sonnet"}]);
    old["seats"]
        .as_array_mut()
        .unwrap()
        .extend([group("worker", "easy"), image()]);
    old["enabled_roles"] = json!(["worker_writing", "worker", "explorer_web"]);
    let mut remote = fixture("t3-seats");
    write_atomic(root, FILE, &old).unwrap();
    write_atomic(root, t3, &remote).unwrap();
    prepare_as(root, true);
    let preview = read_as(root, true).unwrap();
    assert_eq!(preview["seats"][0]["kind"], "custom");
    assert_eq!(preview, read_as(root, true).unwrap());
    assert_eq!(
        crate::t3_seats::read_as(root, true).unwrap().unwrap()["seats"][0]["kind"],
        "custom"
    );
    assert_eq!(read_json_file(root, FILE), old);
    assert_eq!(read_json_file(root, t3), remote);
    // A table that cannot be read now leaves the other one to convert.
    fs::remove_file(root.join(t3)).unwrap();
    fs::create_dir(root.join(t3)).unwrap();
    prepare_as(root, false);
    let migrated = read(root).unwrap();
    let id = migrated["seats"][0]["id"].as_str().unwrap();
    assert!(id.starts_with("s-"));
    old["seats"][0]["id"] = json!(id);
    old["seats"][0]["kind"] = json!("custom");
    let hard_id = migrated["seats"][1]["id"].as_str().unwrap();
    assert!(hard_id.starts_with("s-") && hard_id != id);
    old["seats"][1]["id"] = json!(hard_id);
    old["seats"][1]["kind"] = json!("custom");
    old["enabled_roles"] = json!(["worker"]);
    assert_eq!(migrated, old);
    fs::remove_dir(root.join(t3)).unwrap();
    write_atomic(root, t3, &remote).unwrap();
    prepare_as(root, false);
    remote["seats"][0]["kind"] = json!("custom");
    assert_eq!(crate::t3_seats::read(root).unwrap(), Some(remote.clone()));
    prepare_as(root, false);
    assert_eq!(read_json_file(root, FILE), old);
    assert_eq!(read_json_file(root, t3), remote);
}

#[test]
fn a_specialty_card_named_like_a_custom_card_takes_a_free_name() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let t3 = crate::t3_seats::FILE;
    let writing = legacy("worker_writing", "easy", "写作");
    let hard = legacy("worker_writing", "hard", "写作");
    // Another old group under the same name, read-only, and a custom card already named so.
    let web = legacy("explorer_web", "easy", "写作");
    let mut own = custom("s-own", "写作", "easy");
    own["access"] = json!("read");
    let long = "长".repeat(roles::ROLE_MAX_CHARS);
    let frontend = legacy("worker_frontend", "easy", &long);
    let old = table(vec![
        own.clone(),
        writing.clone(),
        hard.clone(),
        web,
        custom("s-long", &long, "easy"),
        frontend,
    ]);
    write_atomic(root, FILE, &old).unwrap();
    let mut remote = fixture("t3-seats");
    let mut mine = remote["seats"][0].clone();
    mine["id"] = json!("t3-mine");
    mine["kind"] = json!("custom");
    mine["access"] = json!("read");
    remote["seats"].as_array_mut().unwrap().push(mine);
    write_atomic(root, t3, &remote).unwrap();
    // The preview reads what the start-up would write.
    let names = |document: &Value| -> Vec<String> {
        document["seats"]
            .as_array()
            .unwrap()
            .iter()
            .map(|seat| seat["role"].as_str().unwrap().to_owned())
            .collect()
    };
    let cut: String = long.chars().take(roles::ROLE_MAX_CHARS - 4).collect();
    let wanted = vec![
        "写作".to_owned(),
        "写作（专项）".into(),
        "写作（专项）".into(),
        "写作（专项2）".into(),
        long.clone(),
        format!("{cut}（专项）"),
    ];
    assert_eq!(names(&read_as(root, true).unwrap()), wanted);
    prepare_as(root, false);
    let migrated = read(root).unwrap();
    assert_eq!(names(&migrated), wanted);
    assert!(
        migrated["seats"]
            .as_array()
            .unwrap()
            .iter()
            .all(|seat| seat["kind"] == "custom")
    );
    assert_eq!(migrated["seats"][1]["description"], writing["description"]);
    assert_eq!(migrated["seats"][1]["access"], "write");
    let converted = crate::t3_seats::read(root).unwrap().unwrap();
    assert_eq!(names(&converted), ["写作（专项）", "写作"]);
    assert!(exists(root));
}

#[test]
fn an_older_table_naming_a_retired_cli_still_converts() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let mut old = fixture("seats");
    let mut retired = custom("s-retired", "退役", "easy");
    retired["provider"] = json!("devin");
    old["seats"].as_array_mut().unwrap().push(retired);
    write_atomic(root, FILE, &old).unwrap();
    prepare_as(root, false);
    let file = read_json_file(root, FILE);
    assert_eq!(file["seats"][0]["kind"], "custom");
    assert_eq!(file["seats"][1]["provider"], "devin");
    let seats = read(root).unwrap()["seats"].clone();
    assert_eq!(seats.as_array().unwrap().len(), 1);
    assert_eq!(seats[0]["kind"], "custom");
}

#[test]
fn a_table_that_cannot_convert_leaves_the_other_and_the_first_run() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let t3 = crate::t3_seats::FILE;
    older_app(root);
    let mut broken = fixture("t3-seats");
    broken["unknown"] = json!(true);
    write_atomic(root, t3, &broken).unwrap();
    prepare_as(root, false);
    assert_eq!(read_json_file(root, t3), broken);
    assert_eq!(read_json_file(root, FILE), new_user());
    assert_eq!(
        read_json_file(root, "orchestration.json")["preset"],
        "split"
    );
    // And the other way round: a seat table that stays invalid leaves T3's to convert.
    let mut old = fixture("seats");
    old["unknown"] = json!(true);
    write_atomic(root, FILE, &old).unwrap();
    write_atomic(root, t3, &fixture("t3-seats")).unwrap();
    prepare_as(root, false);
    assert_eq!(read_json_file(root, FILE), old);
    assert_eq!(
        crate::t3_seats::read(root).unwrap().unwrap()["seats"][0]["kind"],
        "custom"
    );
}

fn samples() -> std::path::PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../tests/fixtures/app-files/seats")
}

#[test]
fn the_shared_samples_are_read_and_refused_as_the_service_does() {
    let mut checked = 0;
    for sample in fs::read_dir(samples()).unwrap() {
        let sample = sample.unwrap().path();
        let stem = sample.file_stem().unwrap().to_string_lossy().into_owned();
        let document: Value = serde_json::from_slice(&fs::read(&sample).unwrap()).unwrap();
        let result = validate(&document);
        assert_eq!(
            result.is_ok(),
            stem.starts_with("valid-"),
            "{stem}: {result:?}"
        );
        // A valid sample also reads back from disk as it is.
        if stem.starts_with("valid-") {
            let dir = tempfile::tempdir().unwrap();
            fs::copy(&sample, dir.path().join(FILE)).unwrap();
            assert_eq!(read(dir.path()).unwrap(), document, "{stem}");
        }
        checked += 1;
    }
    assert!(checked >= 12);
}

#[test]
fn each_kind_of_card_keeps_to_its_own_ids() {
    let ok = |seats: Vec<Value>| validate(&table(seats)).is_ok();
    // Group cards take their prefix and difficulty, medium included; nothing else.
    assert!(ok(vec![
        group("explorer", "easy"),
        group("explorer", "medium")
    ]));
    assert!(ok(vec![group("worker", "hard")]));
    for id in ["worker-hard", "s-1a2b3c", "explorer-easy-2"] {
        let mut seat = group("explorer", "easy");
        seat["id"] = json!(id);
        assert!(!ok(vec![seat]), "{id}");
    }
    // A group seat is read or write as its group is.
    let mut writes = group("explorer", "easy");
    writes["access"] = json!("write");
    assert!(!ok(vec![writes]));
    // A card of the user's own takes any id but those of groups, the image seat, auto and review
    // roles; one card is one role with one seat per difficulty.
    assert!(ok(vec![
        custom("s-1", "迁移", "easy"),
        custom("s-2", "迁移", "hard")
    ]));
    assert!(ok(vec![custom("worker", "迁移", "easy")]));
    for id in [
        "auto",
        IMAGE_ID,
        "explorer-medium",
        "worker-hard",
        "review-main",
        "adversarial-verifier",
    ] {
        assert!(!ok(vec![custom(id, "迁移", "easy")]), "{id}");
    }
    assert!(!ok(vec![
        custom("s-1", "迁移", "easy"),
        custom("s-2", "迁移", "easy")
    ]));
    assert!(!ok(vec![
        custom("s-1", "迁移", "easy"),
        custom("s-1", "别的", "hard")
    ]));
    // Image cards are writable and without a difficulty; the first keeps `image-generator`, added
    // ones take random ids, never a group's, `auto` or a review role's, and each has its own name.
    assert!(ok(vec![image()]));
    let mut null_level = image();
    null_level["difficulty"] = Value::Null;
    assert!(ok(vec![null_level]));
    let mut other = image();
    other["id"] = json!("s-image");
    other["role"] = json!("二次元");
    assert!(ok(vec![image(), other.clone()]));
    assert!(ok(vec![other.clone()]), "no image-generator is needed");
    let mut same_name = other.clone();
    same_name["role"] = json!("生图");
    assert!(!ok(vec![image(), same_name]));
    let mut same_id = other.clone();
    same_id["id"] = json!(IMAGE_ID);
    assert!(!ok(vec![image(), same_id]));
    for id in ["auto", "worker-hard", "explorer-easy", "review-main"] {
        let mut taken = other.clone();
        taken["id"] = json!(id);
        assert!(!ok(vec![taken]), "{id}");
    }
    let mut read_only = image();
    read_only["access"] = json!("read");
    assert!(!ok(vec![read_only]));
    // Seat fields are those of the older catalog, nothing more.
    let mut extra = custom("s-1", "迁移", "easy");
    extra["tags"] = json!(["x"]);
    assert!(!ok(vec![extra]));
    let mut fallbacks = custom("s-1", "迁移", "easy");
    fallbacks["fallbacks"] = json!([{"provider": "grok", "model": "a"}]);
    assert!(ok(vec![fallbacks.clone()]));
    fallbacks["fallbacks"] = json!([{"provider": "codex", "model": "gpt-6.1-sol"}]);
    assert!(!ok(vec![fallbacks]));
    let many = |count: usize| {
        table(
            (0..count)
                .map(|i| custom(&format!("s-{i}"), &format!("专业{i}"), "easy"))
                .collect(),
        )
    };
    assert!(validate(&many(255)).is_ok() && validate(&many(256)).is_err());
}

#[test]
fn the_switches_at_the_top_take_only_what_the_service_reads() {
    let with = |key: &str, value: Value| {
        let mut file = table(vec![]);
        file[key] = value;
        validate(&file)
    };
    for picker in ["boss", "decision"] {
        assert!(with("picker", json!(picker)).is_ok());
    }
    for bad in [json!("auto"), json!("Boss"), json!(null), json!(1)] {
        assert!(with("picker", bad.clone()).is_err(), "{bad}");
    }
    assert!(with("random_candidates", json!(true)).is_ok());
    assert!(with("random_candidates", json!("true")).is_err());
    assert!(with("enabled_roles", json!([])).is_ok());
    assert!(with("enabled_roles", json!(["worker", "worker"])).is_err());
    assert!(with("enabled_roles", json!(["designer"])).is_err());
    // What older files and orchestration.json held is not part of this one.
    for key in ["decision_provider", "apps", "image_generation", "worker"] {
        assert!(with(key, json!({})).is_err(), "{key}");
    }
    assert!(with("version", json!(2)).is_err());
    assert!(validate(&json!([])).is_err());
}

#[test]
fn a_new_user_starts_with_the_boss_picking_and_the_default_groups() {
    let dir = tempfile::tempdir().unwrap();
    assert!(!exists(dir.path()));
    let fresh = read(dir.path()).unwrap();
    assert_eq!(fresh, new_user());
    assert!(validate(&fresh).is_ok());
    assert_eq!(fresh["picker"], "boss");
    assert_eq!(fresh["random_candidates"], false);
    assert_eq!(fresh["enabled_roles"], json!(["explorer", "worker"]));
    // Reading never writes.
    assert!(!exists(dir.path()));
    assert!(!decision_picks(dir.path()));
    // A damaged file is reported, not replaced; it counts as the boss picking.
    fs::write(dir.path().join(FILE), "{broken").unwrap();
    assert!(read(dir.path()).is_err());
    assert!(!decision_picks(dir.path()));
    assert!(exists(dir.path()));
}

#[test]
fn a_saved_table_reads_back_trimmed_and_without_retired_clis() {
    let dir = tempfile::tempdir().unwrap();
    let mut file = table(vec![custom("s-1", "\u{3000} 写代码\u{a0}", "easy")]);
    file["picker"] = json!("decision");
    normalize(&mut file);
    assert_eq!(file["seats"][0]["role"], "写代码");
    save(dir.path(), &file).unwrap();
    assert_eq!(read(dir.path()).unwrap(), file);
    assert!(decision_picks(dir.path()));
    // A seat whose only pick was retired is dropped; one with a fallback promotes it.
    let mut retired = custom("s-2", "退场", "hard");
    retired["provider"] = json!("devin");
    let mut promoted = custom("s-3", "回落", "hard");
    promoted["provider"] = json!("devin");
    promoted["fallbacks"] = json!([{"provider": "claude", "model": "opus"}]);
    fs::write(
        dir.path().join(FILE),
        table(vec![retired, promoted]).to_string(),
    )
    .unwrap();
    let read = read(dir.path()).unwrap();
    assert_eq!(read["seats"].as_array().unwrap().len(), 1);
    assert_eq!(read["seats"][0]["id"], "s-3");
    assert_eq!(read["seats"][0]["provider"], "claude");
    // Saving refuses what validate refuses and writes nothing.
    let other = tempfile::tempdir().unwrap();
    assert!(save(other.path(), &table(vec![custom("auto", "x", "easy")])).is_err());
    assert!(!exists(other.path()));
}

#[test]
fn a_turned_off_group_keeps_its_seats_but_offers_none() {
    let mut file = table(vec![
        group("explorer", "easy"),
        group("worker", "hard"),
        custom("s-1", "迁移", "easy"),
        image(),
    ]);
    file["enabled_roles"] = json!(["explorer"]);
    assert!(validate(&file).is_ok());
    let ids: Vec<&str> = offered(&file)
        .iter()
        .map(|seat| seat["id"].as_str().unwrap())
        .collect();
    assert_eq!(ids, ["explorer-easy", "s-1", IMAGE_ID]);
}

#[test]
fn the_rules_see_this_tables_groups_image_and_picker_instead_of_orchestrations() {
    let orchestration = json!({"version": 1, "preset": "split", "custom": "x",
        "enabled_roles": ["worker_writing"],
        "worker_writing": {"easy": {"provider": "codex", "model": "o3"}},
        "image_generation": {"provider": "grok", "model": "g"},
        "meeting": {"count": 3}});
    let mut file = table(vec![
        group("explorer", "easy"),
        group("explorer", "medium"),
        custom("s-1", "迁移", "easy"),
        image(),
    ]);
    file["enabled_roles"] = json!(["explorer", "worker"]);
    file["picker"] = json!("decision");
    let view = rules_view(&orchestration, &file);
    assert_eq!(view["enabled_roles"], json!(["explorer", "worker"]));
    assert_eq!(view["picker"], "decision");
    assert!(view.get("worker_writing").is_none());
    assert_eq!(view["explorer"]["medium"]["id"], "explorer-medium");
    assert_eq!(view["image_generation"][0]["id"], IMAGE_ID);
    // Every image card is there, in file order.
    let mut second = image();
    second["id"] = json!("s-2");
    second["role"] = json!("二次元");
    file["seats"].as_array_mut().unwrap().push(second);
    let ids: Vec<_> = rules_view(&orchestration, &file)["image_generation"]
        .as_array()
        .unwrap()
        .iter()
        .map(|seat| seat["id"].clone())
        .collect();
    assert_eq!(ids, [json!(IMAGE_ID), json!("s-2")]);
    // Custom cards never reach the rules; the rest of orchestration.json is as it was.
    assert!(!view.to_string().contains("s-1"));
    for key in ["preset", "custom", "meeting", "version"] {
        assert_eq!(view[key], orchestration[key], "{key}");
    }
    // A new user's table: no image line, the default groups, the boss picking.
    let fresh = rules_view(&orchestration, &new_user());
    assert!(fresh.get("image_generation").is_none());
    assert_eq!(fresh["picker"], "boss");
    assert_eq!(fresh["enabled_roles"], json!(["explorer", "worker"]));
}

/// An older App's data folder: its decision catalog with a model, orchestration.json with the
/// decision mode, both modes' switches and its own seats, and a dream run on a seat.
fn older_app(root: &Path) -> (Vec<u8>, Value) {
    let decision = json!({"version": 1, "decision_provider": "openrouter",
        "decision_model": "a/b", "random_candidates": true,
        "seats": [custom("s-old", "旧", "easy")]})
    .to_string()
    .into_bytes();
    fs::write(root.join(crate::decision_model::LEGACY_FILE), &decision).unwrap();
    let orchestration = json!({"version": 1, "preset": "decision", "custom": "own text",
        "apps": {"claude": "decision", "codex": "meetings"},
        "effective_apps": {"claude": "decision", "codex": "meetings"},
        "decision_options": {"parallel_writes": true},
        "split_options": {"meetings": true},
        "meetings_options": {"meetings": true},
        "lead_only": true,
        "enabled_roles": ["worker_writing"],
        "worker": {"hard": {"provider": "codex", "model": "o3"}},
        "image_generation": {"provider": "codex", "model": "o3"},
        "meeting": {"count": 4},
        "host_cli": {"claude": "skip"}});
    fs::write(root.join("orchestration.json"), orchestration.to_string()).unwrap();
    fs::write(
        root.join("dream-schedule.json"),
        json!({"version": 1, "enabled": true, "time": "03:30", "prefilter": true,
            "seat": "worker-hard", "since": "2026-12-01T00:00:00"})
        .to_string(),
    )
    .unwrap();
    (decision, orchestration)
}

fn read_json_file(root: &Path, name: &str) -> Value {
    serde_json::from_slice(&fs::read(root.join(name)).unwrap()).unwrap()
}

#[test]
fn the_first_run_starts_the_seats_over_and_keeps_what_the_adr_keeps() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let (decision, orchestration) = older_app(root);
    prepare_as(root, false);
    // The table is a new user's, whatever the older catalog held.
    assert_eq!(read_json_file(root, FILE), new_user());
    // The decision model is copied, without the seats or the switch.
    assert_eq!(
        read_json_file(root, crate::decision_model::FILE),
        json!({"version": 1, "decision_provider": "openrouter", "decision_model": "a/b"})
    );
    // The older file is left exactly as it was.
    assert_eq!(
        fs::read(root.join(crate::decision_model::LEGACY_FILE)).unwrap(),
        decision
    );
    // The decision mode is split work; both modes' switches start over; the seat fields, the other
    // modes and settings stay for the older App.
    let mut wanted = orchestration.clone();
    wanted["preset"] = json!("split");
    wanted["apps"]["claude"] = json!("split");
    wanted["effective_apps"]["claude"] = json!("split");
    wanted.as_object_mut().unwrap().remove("decision_options");
    wanted.as_object_mut().unwrap().remove("split_options");
    assert_eq!(read_json_file(root, "orchestration.json"), wanted);
    // The dream forgets its seat, and with it auto-organize; its time and filter stay.
    let dream = read_json_file(root, "dream-schedule.json");
    assert!(dream.get("seat").is_none());
    assert_eq!(dream["enabled"], false);
    assert_eq!(dream["since"], Value::Null);
    assert_eq!(dream["time"], "03:30");
    assert_eq!(dream["prefilter"], true);
    // What it wrote is what the readers take.
    assert_eq!(
        crate::members::read_orchestration_as(root, false).unwrap()["preset"],
        "split"
    );
    assert!(
        crate::dream::store::read_schedule_as(root, false)
            .unwrap()
            .target
            .is_none()
    );
}

#[test]
fn the_first_run_happens_once() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    older_app(root);
    prepare_as(root, false);
    // An older App run since writes its own settings again; this version leaves them now.
    let again = json!({"version": 1, "preset": "split", "split_options": {"meetings": true}});
    fs::write(root.join("orchestration.json"), again.to_string()).unwrap();
    fs::remove_file(root.join(crate::decision_model::FILE)).unwrap();
    let mut chosen = new_user();
    chosen["picker"] = json!("decision");
    save(root, &chosen).unwrap();
    prepare_as(root, false);
    assert_eq!(read_json_file(root, "orchestration.json"), again);
    assert!(!root.join(crate::decision_model::FILE).exists());
    assert_eq!(read_json_file(root, FILE), chosen);
}

#[test]
fn a_saved_decision_model_is_kept_and_none_is_made_up() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    older_app(root);
    let own = json!({"version": 1, "decision_provider": "openai", "decision_model": "gpt-6-luna"});
    crate::decision_model::save(root, &own).unwrap();
    prepare_as(root, false);
    assert_eq!(read_json_file(root, crate::decision_model::FILE), own);
    // Without an older catalog (or one naming no model) no decision model is written.
    for legacy in [None, Some(json!({"version": 1, "seats": []}))] {
        let dir = tempfile::tempdir().unwrap();
        if let Some(legacy) = &legacy {
            fs::write(
                dir.path().join(crate::decision_model::LEGACY_FILE),
                legacy.to_string(),
            )
            .unwrap();
        }
        prepare_as(dir.path(), false);
        assert!(exists(dir.path()));
        assert!(!dir.path().join(crate::decision_model::FILE).exists());
        assert!(!dir.path().join("orchestration.json").exists());
        assert!(!dir.path().join("dream-schedule.json").exists());
    }
}

#[test]
fn a_damaged_older_file_is_left_alone_and_the_run_still_completes() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    fs::write(root.join("orchestration.json"), "{broken").unwrap();
    fs::write(root.join("dream-schedule.json"), "{broken").unwrap();
    fs::write(root.join(crate::decision_model::LEGACY_FILE), "{broken").unwrap();
    prepare_as(root, false);
    assert!(exists(root));
    assert_eq!(
        fs::read_to_string(root.join("orchestration.json")).unwrap(),
        "{broken"
    );
    assert_eq!(
        fs::read_to_string(root.join("dream-schedule.json")).unwrap(),
        "{broken"
    );
    assert!(!root.join(crate::decision_model::FILE).exists());
}

#[test]
fn a_file_that_cannot_be_read_now_leaves_the_run_for_the_next_start() {
    for name in [
        "orchestration.json",
        "dream-schedule.json",
        crate::decision_model::LEGACY_FILE,
    ] {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        // A directory in the file's place reads as an error that is neither missing nor damaged.
        fs::create_dir(root.join(name)).unwrap();
        prepare_as(root, false);
        assert!(!exists(root), "{name}");
        fs::remove_dir(root.join(name)).unwrap();
        prepare_as(root, false);
        assert!(exists(root), "{name}");
    }
}

#[test]
fn a_preview_build_reads_the_first_run_without_writing_it() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let (decision, orchestration) = older_app(root);
    let listing = || {
        let mut names: Vec<_> = fs::read_dir(root)
            .unwrap()
            .map(|entry| entry.unwrap().file_name())
            .collect();
        names.sort();
        names
    };
    let before = listing();
    prepare_as(root, true);
    assert!(!exists(root));
    assert_eq!(listing(), before);
    // Every reader sees what the first run would write.
    assert_eq!(read(root).unwrap(), new_user());
    assert_eq!(
        crate::decision_model::read_as(root, true).unwrap(),
        Some(json!({"version": 1, "decision_provider": "openrouter", "decision_model": "a/b"}))
    );
    let shown = crate::members::read_orchestration_as(root, true).unwrap();
    assert_eq!(shown["preset"], "split");
    assert_eq!(shown["apps"]["claude"], "split");
    assert!(shown.get("split_options").is_none() && shown.get("decision_options").is_none());
    assert!(
        crate::dream::store::read_schedule_as(root, true)
            .unwrap()
            .target
            .is_none()
    );
    // Nothing on disk changed.
    assert_eq!(listing(), before);
    assert_eq!(
        fs::read(root.join(crate::decision_model::LEGACY_FILE)).unwrap(),
        decision
    );
    assert_eq!(read_json_file(root, "orchestration.json"), orchestration);
    // The installed App reads the file as it is: the decision mode is split work there too, but
    // the switches it saved stay until its own first run.
    let installed = crate::members::read_orchestration_as(root, false).unwrap();
    assert_eq!(installed["preset"], "split");
    assert_eq!(installed["split_options"], json!({"meetings": true}));
    assert!(installed.get("decision_options").is_none());
    assert!(
        crate::decision_model::read_as(root, false)
            .unwrap()
            .is_none()
    );
}

#[test]
fn candidate_weights_take_one_to_ten_on_task_seats_and_leave_one_out() {
    let mut seat = custom("custom-0", "排查", "easy");
    seat["weight"] = json!(3);
    seat["fallbacks"] = json!([
        {"provider": "claude", "model": "opus", "weight": 10},
        {"provider": "claude", "model": "sonnet", "weight": 1},
    ]);
    let mut document = table(vec![seat]);
    assert!(validate(&document).is_ok());
    normalize(&mut document);
    // 1 is the default and is left out; 2–10 stay as the page sent them.
    assert_eq!(document["seats"][0]["weight"], 3);
    assert_eq!(document["seats"][0]["fallbacks"][0]["weight"], 10);
    assert!(document["seats"][0]["fallbacks"][1].get("weight").is_none());
    let dir = tempfile::tempdir().unwrap();
    save(dir.path(), &document).unwrap();
    assert_eq!(read(dir.path()).unwrap(), document);

    // A table nobody weighted saves byte for byte as before.
    let plain = table(vec![custom("custom-0", "排查", "easy"), image()]);
    let mut normalized = plain.clone();
    normalize(&mut normalized);
    assert_eq!(
        serde_json::to_vec(&normalized).unwrap(),
        serde_json::to_vec(&plain).unwrap()
    );

    for bad in [
        json!(0),
        json!(11),
        json!(-1),
        json!(2.0),
        json!(true),
        json!("3"),
    ] {
        let mut seat = custom("custom-0", "排查", "easy");
        seat["weight"] = bad.clone();
        assert!(validate(&table(vec![seat])).is_err(), "{bad}");
    }
    // An image seat keeps its order: a weight of 1 is fine, any other is refused.
    let mut drawn = image();
    drawn["weight"] = json!(1);
    assert!(validate(&table(vec![drawn.clone()])).is_ok());
    drawn["fallbacks"] = json!([{"provider": "claude", "model": "opus", "weight": 2}]);
    assert!(validate(&table(vec![drawn])).is_err());
}

#[test]
fn seats_validation_errors_are_english_without_cjk_in_en_mode() {
    crate::preferences::general::with_test_language("en", || {
        let mut bad_seat = custom("custom-0", "Debug", "easy");
        bad_seat["provider"] = json!("unknown-cli");
        let errors = [
            validate(&json!({"version": 2, "seats": []})).unwrap_err(),
            validate(&json!({"version": 1, "picker": "other", "seats": []})).unwrap_err(),
            validate(&table(vec![bad_seat])).unwrap_err(),
        ];
        for err in errors {
            assert!(
                !err.chars().any(|c| ('\u{3400}'..='\u{9fff}').contains(&c)),
                "unexpected CJK in English error: {err}"
            );
            assert!(
                !err.chars().any(|c| "：（）「」、。！？".contains(c)),
                "unexpected Chinese punctuation in English error: {err}"
            );
        }
    });
}
