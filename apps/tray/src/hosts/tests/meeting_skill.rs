use super::*;

#[test]
fn switches_main_skill_and_removes_both_on_disconnect() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "pi");
    executable_file(&hosts.context.search[0].join("pi"), "#!/bin/sh\nexit 99\n");
    hosts.action("connect", &json!({"id":"pi"})).unwrap();
    let manager = h.skill.as_ref().unwrap();
    let meeting = h.optional("agentnave-meeting").unwrap();
    let fleet = h.optional(skill::FLEET.0).unwrap();
    let fleet_state = || skill::state(&fleet, &hosts.context.home, skill::FLEET.1);
    assert_eq!(fleet_state()["state"], "app");
    // Upgrading an existing manager adds the shortcut without reconnecting.
    skill::remove(
        &fleet,
        &hosts.context.app,
        "pi",
        &hosts.context.home,
        skill::FLEET.1,
    )
    .unwrap();
    assert!(hosts.ensure_skill(&h, false).unwrap());
    assert_eq!(fleet_state()["state"], "app");
    save(&fleet.join(".agentnave-app"), "0.1.0");
    let manifest = fleet.join(".agentnave-app-manifest.json");
    let mut value: Value = serde_json::from_slice(&fs::read(&manifest).unwrap()).unwrap();
    value["version"] = json!("0.1.0");
    save(&manifest, &value.to_string());
    assert_eq!(fleet_state()["state"], "app");
    assert!(hosts.ensure_skill(&h, false).unwrap());
    assert_eq!(fleet_state()["version"], VERSION);
    assert_eq!(
        skill::state(manager, &hosts.context.home, skill::MANAGER)["state"],
        "app"
    );
    crate::members::save_orchestration(
        &hosts.context.data,
        &json!({"version":1,"preset":"meetings","effective_apps":{"pi":"meetings"}}),
    )
    .unwrap();
    hosts.ensure_skill(&h, true).unwrap();
    assert_eq!(
        skill::state(&meeting, &hosts.context.home, skill::MEETING)["state"],
        "app"
    );
    assert_eq!(
        skill::state(manager, &hosts.context.home, skill::MANAGER)["state"],
        "missing"
    );
    assert_eq!(hosts.state(&h)["skill"]["state"], "app");
    assert!(!fleet.exists());
    // A damaged orchestration file switches nothing: the meeting Skill stays.
    let file = hosts.context.data.join("orchestration.json");
    let saved = std::fs::read(&file).unwrap();
    std::fs::write(&file, b"{").unwrap();
    hosts.ensure_skill(&h, true).unwrap();
    assert_eq!(
        skill::state(&meeting, &hosts.context.home, skill::MEETING)["state"],
        "app"
    );
    assert_eq!(
        skill::state(manager, &hosts.context.home, skill::MANAGER)["state"],
        "missing"
    );
    assert_eq!(hosts.state(&h)["skill"]["state"], "app");
    // With no App copy left, nothing is installed on a guess either.
    skill::remove(
        &meeting,
        &hosts.context.app,
        "pi",
        &hosts.context.home,
        skill::MEETING,
    )
    .unwrap();
    hosts.ensure_skill(&h, true).unwrap();
    assert!(!manager.exists() && !meeting.exists());
    assert!(!fleet.exists());
    std::fs::write(&file, saved).unwrap();
    hosts.ensure_skill(&h, true).unwrap();
    crate::members::save_orchestration(
        &hosts.context.data,
        &json!({"version":1,"preset":"off","effective_apps":{"pi":"off"}}),
    )
    .unwrap();
    hosts.ensure_skill(&h, true).unwrap();
    assert_eq!(
        skill::state(manager, &hosts.context.home, skill::MANAGER)["state"],
        "app"
    );
    assert_eq!(
        skill::state(&meeting, &hosts.context.home, skill::MEETING)["state"],
        "missing"
    );
    skill::install(
        &meeting,
        &hosts.context.app,
        "pi",
        &hosts.context.home,
        skill::MEETING,
    )
    .unwrap();
    assert_eq!(fleet_state()["state"], "app");
    hosts.action("remove", &json!({"id":"pi"})).unwrap();
    assert!(!fleet.exists());
    assert!(!manager.exists() && !meeting.exists());
}

#[test]
fn disconnected_row_cannot_switch_a_shared_meeting_directory_to_manager_and_fleet() {
    let (temp, mut hosts) = fixture();
    let shared = temp.path().canonicalize().unwrap().join("buddy");
    for key in ["CODEBUDDY_CONFIG_DIR", "WORKBUDDY_CONFIG_DIR"] {
        hosts
            .context
            .env
            .insert(key.into(), shared.display().to_string());
    }
    let connected = host(&hosts, "codebuddy");
    let other = host(&hosts, "workbuddy");
    assert_eq!(connected.skill, other.skill);
    executable_file(
        &hosts.context.search[0].join(connected.binary),
        "#!/bin/sh\nexit 99\n",
    );
    crate::members::save_orchestration(
        &hosts.context.data,
        &json!({"version":1,"preset":"meetings","effective_apps":{"codebuddy":"meetings"}}),
    )
    .unwrap();
    hosts.action("connect", &json!({"id":"codebuddy"})).unwrap();
    assert!(!hosts.has_managed_entry(&other).unwrap());
    let fleet = other.optional(skill::FLEET.0).unwrap();
    let own = fleet.join("SKILL.md");
    save(&own, "user-owned");
    hosts.ensure_skill(&other, false).unwrap();
    assert_eq!(fs::read_to_string(own).unwrap(), "user-owned");
    assert!(other.optional("agentnave-meeting").unwrap().is_dir());
    assert!(!other.skill.unwrap().exists());
}

#[test]
fn shared_directory_prefers_manager_for_a_connected_non_meeting_row() {
    let (temp, mut hosts) = fixture();
    let shared = temp.path().canonicalize().unwrap().join("buddy");
    for key in ["CODEBUDDY_CONFIG_DIR", "WORKBUDDY_CONFIG_DIR"] {
        hosts
            .context
            .env
            .insert(key.into(), shared.display().to_string());
    }
    for id in ["codebuddy", "workbuddy"] {
        let h = host(&hosts, id);
        executable_file(
            &hosts.context.search[0].join(h.binary),
            "#!/bin/sh\nexit 99\n",
        );
        hosts.action("connect", &json!({"id":id})).unwrap();
    }
    let h = host(&hosts, "codebuddy");
    crate::members::save_orchestration(&hosts.context.data, &json!({"version":1,"preset":"meetings","effective_apps":{"codebuddy":"meetings","workbuddy":"split"}})).unwrap();
    hosts.ensure_skill(&h, true).unwrap();
    assert_eq!(
        skill::state(
            h.skill.as_ref().unwrap(),
            &hosts.context.home,
            skill::MANAGER
        )["state"],
        "app"
    );
    assert!(!h.optional("agentnave-meeting").unwrap().exists());
    let fleet = h.optional(skill::FLEET.0).unwrap();
    assert!(fleet.join("SKILL.md").is_file());
    hosts.action("remove", &json!({"id":"codebuddy"})).unwrap();
    assert!(fleet.join("SKILL.md").is_file());
}
