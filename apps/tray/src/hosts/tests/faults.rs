use super::*;

fn record(host: &str, app: &str, fault_ms: u64) -> String {
    json!({"version":1,"host":host,"host_app":app,"started_ms":fault_ms-1,"fault_ms":fault_ms,
        "reason":"service_exited"})
    .to_string()
}

fn record_with_parent(host: &str, app: &str, fault_ms: u64, parent_pid: u32) -> String {
    json!({"version":1,"host":host,"host_app":app,"started_ms":fault_ms-1,"fault_ms":fault_ms,
        "reason":"service_exited","parent_pid":parent_pid})
    .to_string()
}

fn age(path: &Path, seconds: u64) {
    fs::File::options()
        .write(true)
        .open(path)
        .unwrap()
        .set_modified(SystemTime::now() - std::time::Duration::from_secs(seconds))
        .unwrap();
}

#[test]
fn fault_records_show_per_host_until_dismissed_or_expired() {
    let (_temp, mut hosts) = fixture();
    hosts.processes = Mutex::new(processes::Probe::fixed(Some(HashMap::from([("codex", 1)]))));
    let h = host(&hosts, "codex");
    executable_file(
        &hosts.context.search[0].join(h.binary),
        "#!/bin/sh\nexit 99\n",
    );
    hosts.action("connect", &json!({"id":"codex"})).unwrap();
    let dir = hosts.context.home.join(".agentnave/connection-faults");
    assert!(hosts.state(&h)["fault"].is_null());
    save(&dir.join("a.json"), &record("codex", "codex", 1000));
    save(&dir.join("b.json"), &record("codex", "codex", 2000));
    save(&dir.join("other.json"), &record("claude", "claude", 3000));
    save(&dir.join("old.json"), &record("codex", "codex", 500));
    age(&dir.join("old.json"), 90_000);
    save(&dir.join("bad.json"), "{");
    save(
        &dir.join("not-a-fault.json"),
        &json!({"version":1,"host":"codex","host_app":"codex"}).to_string(),
    );
    // The App labels the rows it connects, so an unlabelled record is not this row's.
    save(
        &dir.join("unlabelled.json"),
        &json!({"version":1,"host":"codex","started_ms":1,"fault_ms":4000}).to_string(),
    );
    let state = hosts.state(&h);
    assert_eq!(state["fault"], json!({"count":2,"at_ms":2000}));
    let result = hosts
        .action("dismiss-fault", &json!({"id":"codex"}))
        .unwrap();
    assert_eq!(result["ok"], true);
    assert!(result["host"]["fault"].is_null());
    assert!(!dir.join("a.json").exists() && !dir.join("b.json").exists());
    assert!(dir.join("other.json").exists() && dir.join("unlabelled.json").exists());
}

#[test]
fn a_newer_healthy_connection_answers_older_faults() {
    let (_temp, mut hosts) = fixture();
    hosts.processes = Mutex::new(processes::Probe::fixed(Some(HashMap::from([("codex", 1)]))));
    let h = host(&hosts, "codex");
    executable_file(
        &hosts.context.search[0].join(h.binary),
        "#!/bin/sh\nexit 99\n",
    );
    hosts.action("connect", &json!({"id":"codex"})).unwrap();
    let root = hosts.context.home.join(".agentnave");
    let dir = root.join("connection-faults");
    save(&dir.join("before.json"), &record("codex", "codex", 1000));
    save(&dir.join("after.json"), &record("codex", "codex", 9500));
    save(
        &dir.join("unlabelled.json"),
        &json!({"version":1,"host":"codex","started_ms":1,"fault_ms":4000}).to_string(),
    );
    save(
        &dir.join("unknown-boss.json"),
        &json!({"version":1,"host":"grok","started_ms":1,"fault_ms":4000}).to_string(),
    );
    let hash = "a".repeat(64);
    // A connection that closed normally with the tools it was given, started after the first.
    save(
        &root.join("connections/closed.json"),
        &json!({"version":1,"host":"codex","host_app":"codex","started_ms":9000,
            "ended_ms":9100,"runtime_tools_hash":hash,"host_tools_hash":hash})
        .to_string(),
    );
    assert_eq!(hosts.state(&h)["fault"], json!({"count":1,"at_ms":9500}));
    // An unlabelled connection, such as a hand-written project entry's, proves nothing here.
    save(
        &root.join("connections/unlabelled.json"),
        &json!({"version":1,"host":"codex","started_ms":9800}).to_string(),
    );
    assert_eq!(hosts.state(&h)["fault"], json!({"count":1,"at_ms":9500}));
    fs::remove_file(root.join("connections/unlabelled.json")).unwrap();
    // Reading only filters; the refresh removes what is answered or can no longer be owned.
    assert!(dir.join("before.json").exists());
    hosts.refresh_probed();
    assert!(!dir.join("before.json").exists() && !dir.join("unlabelled.json").exists());
    assert!(dir.join("after.json").exists() && dir.join("unknown-boss.json").exists());
    // A connection running now answers every fault before it.
    save(
        &root.join("connections/live.json"),
        &json!({"version":1,"host":"codex","host_app":"codex","started_ms":9900}).to_string(),
    );
    assert!(hosts.state(&h)["fault"].is_null());
}

#[test]
fn a_connection_whose_relay_was_killed_still_answers_faults_unless_its_own_server_died() {
    let (_temp, mut hosts) = fixture();
    hosts.processes = Mutex::new(processes::Probe::fixed(Some(HashMap::from([("codex", 1)]))));
    let h = host(&hosts, "codex");
    executable_file(
        &hosts.context.search[0].join(h.binary),
        "#!/bin/sh\nexit 99\n",
    );
    hosts.action("connect", &json!({"id":"codex"})).unwrap();
    let root = hosts.context.home.join(".agentnave");
    let dir = root.join("connection-faults");
    save(&dir.join("before.json"), &record("codex", "codex", 1000));
    let hash = "a".repeat(64);
    let unmarked = |start: u64| {
        json!({"version":1,"host":"codex","host_app":"codex","started_ms":start,
            "runtime_tools_hash":hash,"host_tools_hash":hash})
        .to_string()
    };
    // Silent for longer than any live relay stays, with no end mark: it loaded its tools.
    let silent = root.join("connections/silent.json");
    save(&silent, &unmarked(9000));
    age(&silent, 200);
    assert!(hosts.state(&h)["fault"].is_null());
    // Its server dying under it is recorded under the same name; then it proves nothing.
    save(&dir.join("silent.json"), &record("codex", "codex", 9500));
    assert_eq!(hosts.state(&h)["fault"], json!({"count":2,"at_ms":9500}));
    fs::remove_file(dir.join("silent.json")).unwrap();
    fs::remove_file(&silent).unwrap();
    assert_eq!(hosts.state(&h)["fault"], json!({"count":1,"at_ms":1000}));
    // A recent one counts once its relay is known to have exited.
    let exited = root.join("connections/17-0123456789abcdef0123456789abcdef.json");
    save(&exited, &unmarked(9000));
    hosts.processes =
        Mutex::new(processes::Probe::fixed(None).with_receipt_processes(Some(HashMap::new())));
    assert!(hosts.state(&h)["fault"].is_null());
    hosts.refresh_probed();
    assert!(!dir.join("before.json").exists());
}

#[test]
fn exited_fault_parent_or_stopped_host_clears_ghost_fault_and_prunes_on_refresh() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "codex");
    executable_file(
        &hosts.context.search[0].join(h.binary),
        "#!/bin/sh\nexit 99\n",
    );
    hosts.action("connect", &json!({"id":"codex"})).unwrap();
    let dir = hosts.context.home.join(".agentnave/connection-faults");
    // A fault with parent_pid whose process already exited is answered even while another copy runs.
    save(
        &dir.join("exited-parent.json"),
        &record_with_parent("codex", "codex", 2000, 42),
    );
    save(
        &dir.join("live-parent.json"),
        &record_with_parent("codex", "codex", 1500, 77),
    );
    hosts.processes = Mutex::new(
        processes::Probe::fixed(Some(HashMap::from([("codex", 1)])))
            .with_receipt_processes(Some(HashMap::from([(77, 1)]))),
    );
    assert_eq!(hosts.state(&h)["fault"], json!({"count":1,"at_ms":1500}));
    hosts.refresh_probed();
    assert!(!dir.join("exited-parent.json").exists());
    assert!(dir.join("live-parent.json").exists());
    // Reusing the PID after relay start also proves the original host process exited.
    hosts.processes = Mutex::new(
        processes::Probe::fixed(Some(HashMap::from([("codex", 1)])))
            .with_receipt_processes(Some(HashMap::from([(77, 900)]))),
    );
    assert!(hosts.state(&h)["fault"].is_null());
    hosts.refresh_probed();
    assert!(!dir.join("live-parent.json").exists());
    // A legacy/Windows record without parent_pid clears once no instance of that host is running.
    save(&dir.join("legacy.json"), &record("codex", "codex", 3000));
    // A cached process snapshot older than the fault file must not clear or delete it.
    let stale_observed = SystemTime::now() - std::time::Duration::from_secs(10);
    hosts.processes = Mutex::new(processes::Probe::with_cached_snapshot(
        Some(HashMap::new()),
        stale_observed,
    ));
    assert_eq!(hosts.state(&h)["fault"], json!({"count":1,"at_ms":3000}));
    hosts.refresh_probed();
    assert!(dir.join("legacy.json").exists());
    // Once a snapshot at or after the file mtime sees no running host, it clears and prunes.
    hosts.processes = Mutex::new(processes::Probe::fixed(Some(HashMap::new())));
    assert!(hosts.state(&h)["fault"].is_null());
    hosts.refresh_probed();
    assert!(!dir.join("legacy.json").exists());
}

#[test]
fn broken_hosts_json_names_file_and_recovers_on_refresh_after_fix() {
    let (_temp, hosts) = fixture();
    executable_file(&hosts.context.search[0].join("pi"), "#!/bin/sh\nexit 99\n");
    let path = hosts.context.app.join("hosts.json");
    save(&path, "{broken");
    let mut hosts = Hosts::new(hosts.context);
    let state = hosts.state(&host(&hosts, "pi"));
    assert_eq!(state["status"], "needs_attention");
    assert!(
        state["attention"]["message"]
            .as_str()
            .unwrap()
            .contains("hosts.json")
    );
    fs::remove_file(&path).unwrap();
    hosts.refresh();
    assert_ne!(
        hosts.state(&host(&hosts, "pi"))["status"],
        "needs_attention"
    );
    assert!(hosts.state(&host(&hosts, "pi"))["attention"].is_null());
}

#[cfg(unix)]
#[test]
fn a_config_that_is_a_fifo_does_not_hang_the_probe() {
    let (_temp, hosts) = fixture();
    let config = hosts.context.home.join(".hermes/config.yaml");
    fs::create_dir_all(config.parent().unwrap()).unwrap();
    let made = std::process::Command::new("mkfifo")
        .arg(&config)
        .status()
        .unwrap();
    assert!(made.success());
    // With no writer, reading the FIFO would wait forever and the tray would never list a host.
    let (sent, got) = std::sync::mpsc::channel();
    let context = hosts.context;
    std::thread::spawn(move || {
        let hosts = Hosts::new(context);
        sent.send(hosts.state(&host(&hosts, "hermes"))["status"].clone())
            .unwrap();
    });
    let status = got
        .recv_timeout(std::time::Duration::from_secs(20))
        .expect("host probe blocked on a FIFO config");
    // Unreadable, so the row asks for attention instead of passing as configured.
    assert_eq!(status, "needs_attention");
}
