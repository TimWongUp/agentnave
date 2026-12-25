use super::*;
use std::time::Instant;

fn reset_counters() {
    config::PARSE_COUNT.with(|c| c.set(0));
    config::CLEAN_JSON_COUNT.with(|c| c.set(0));
}

fn read_counters() -> (usize, usize) {
    (
        config::PARSE_COUNT.with(|c| c.get()),
        config::CLEAN_JSON_COUNT.with(|c| c.get()),
    )
}

fn synthetic_claude_json(target_bytes: usize, launcher: &Path, row_id: &str) -> String {
    let mut projects = serde_json::Map::new();
    let mut idx = 0usize;
    let mut approx = 0usize;
    while approx < target_bytes {
        let project_key = format!("/Users/synthetic/workspace/project-{idx:04}");
        let mut history = Vec::new();
        for h in 0..8 {
            history.push(json!({
                "display": format!("Synthetic prompt #{idx}-{h}: review module layout and keep tests green without touching unrelated files"),
                "pastedContents": {},
                "timestamp": 1_760_000_000_000u64 + (idx as u64) * 100 + h as u64,
            }));
        }
        let entry = json!({
            "allowedTools": ["Read", "Edit", "Bash(git status)", "Bash(cargo test)"],
            "hasTrustDialogAccepted": true,
            "history": history,
            "lastTotalInputTokens": 12000 + idx,
            "lastTotalOutputTokens": 3400 + idx,
            "mcpServers": {},
            "enabledMcpjsonServers": [],
            "disabledMcpjsonServers": [],
        });
        approx += project_key.len() + 2100;
        projects.insert(project_key, entry);
        idx += 1;
    }
    let root = json!({
        "numStartups": 42,
        "theme": "dark",
        "mcpServers": {
            "agentnave": {
                "command": launcher,
                "args": [],
                "env": {
                    "AGENTNAVE_HOST": "claude",
                    "AGENTNAVE_HOST_APP": row_id,
                }
            },
            "other-tool": {
                "command": "/usr/local/bin/example-mcp",
                "args": ["--stdio"],
            }
        },
        "projects": projects,
    });
    serde_json::to_string_pretty(&root).unwrap()
}

fn idle_benchmark_fixture() -> (TempDir, Reader, String, usize, usize, usize) {
    let (temp, hosts) = fixture();
    // Stop project-layer ancestor walks at the test project root; on Windows, temp dirs sit under
    // the real user's home directory, which otherwise leaks real host configs into the test.
    fs::create_dir_all(hosts.context.project.join(".git")).unwrap();
    for cli in ["claude", "codex", "agy", "pi", "hermes", "dsh"] {
        executable_file(&hosts.context.search[0].join(cli), "#!/bin/sh\nexit 99\n");
    }
    let launcher = launcher_in(&hosts.context.home.join(".local/share/uv/tools"));
    let account =
        crate::accounts::create(&hosts.context.data, &hosts.context.home, "工作").unwrap();
    let acct_id = format!("claude@{}", account.id);

    let main_claude = synthetic_claude_json(450 * 1024, &launcher, "claude");
    let main_bytes = main_claude.len();
    save(&hosts.context.home.join(".claude.json"), &main_claude);

    let acct_claude = synthetic_claude_json(318 * 1024, &launcher, &acct_id);
    let acct_bytes = acct_claude.len();
    save(&account.dir.join(".claude.json"), &acct_claude);

    let toml_launcher = toml::Value::String(launcher.to_string_lossy().into_owned());
    save(
        &hosts.context.home.join(".codex/config.toml"),
        &format!(
            "[mcp_servers.agentnave]\ncommand = {toml_launcher}\nargs = []\n\n[mcp_servers.agentnave.env]\nAGENTNAVE_HOST = \"codex\"\nAGENTNAVE_HOST_APP = \"codex\"\n",
        ),
    );
    save(
        &hosts.context.home.join(".gemini/config/mcp_config.json"),
        &serde_json::to_string_pretty(&json!({
            "mcpServers": {
                "agentnave": {
                    "command": launcher,
                    "args": [],
                    "env": {
                        "AGENTNAVE_HOST": "antigravity",
                        "AGENTNAVE_HOST_APP": "antigravity",
                    }
                }
            }
        }))
        .unwrap(),
    );
    save(
        &hosts.context.home.join(".pi/agent/mcp.json"),
        &serde_json::to_string_pretty(&json!({
            "mcpServers": {
                "agentnave": {
                    "command": launcher,
                    "args": [],
                    "env": {
                        "AGENTNAVE_HOST": "pi",
                        "AGENTNAVE_HOST_APP": "pi",
                    }
                }
            }
        }))
        .unwrap(),
    );
    let yaml_launcher = serde_json::to_string(&launcher).unwrap();
    save(
        &hosts.context.home.join(".hermes/config.yaml"),
        &format!(
            "mcp_servers:\n  agentnave:\n    command: {yaml_launcher}\n    args: []\n    enabled: true\n",
        ),
    );

    let row_count = hosts.registry().len();
    let reader = Reader::new(hosts.context.data.clone());
    reader.use_hosts(hosts);
    (temp, reader, acct_id, main_bytes, acct_bytes, row_count)
}

fn host_row(response: &crate::response::Response, id: &str) -> Value {
    let body: Value = serde_json::from_slice(&response.body).unwrap();
    body["hosts"]
        .as_array()
        .unwrap()
        .iter()
        .find(|row| row["id"] == id)
        .cloned()
        .unwrap()
}

#[test]
fn single_request_parses_each_host_config_at_most_once() {
    let (_temp, reader, acct_id, _, _, row_count) = idle_benchmark_fixture();

    // Building the host registry alone parses zero config files when each host has one user layer.
    reset_counters();
    let count = reader.with_hosts(|hosts| hosts.registry().len()).unwrap();
    assert_eq!(count, row_count);
    assert_eq!(read_counters(), (0, 0));

    // One GET /app/hosts (remember_reloads + snapshot) parses each of the 6 non-empty config files
    // at most once and runs clean_json once per non-empty JSON config file (4 files: claude, claude@a1, agy, pi).
    reset_counters();
    let resp = reader.request("GET", "/app/hosts", None, &[]);
    assert_eq!(resp.status, 200);
    let (hosts_parses, hosts_cleans) = read_counters();
    assert_eq!(
        hosts_parses, 6,
        "GET /app/hosts parsed non-empty configs {hosts_parses} times (expected 6)"
    );
    assert_eq!(
        hosts_cleans, 4,
        "GET /app/hosts ran clean_json {hosts_cleans} times (expected 4)"
    );
    for id in [
        "claude",
        acct_id.as_str(),
        "codex",
        "antigravity",
        "pi",
        "hermes",
    ] {
        let row = host_row(&resp, id);
        assert_eq!(
            row["status"], "connected",
            "expected {id} to be connected, got status={} attention={}",
            row["status"], row["attention"]
        );
    }

    // One GET /app/orchestration checks only installed/eligible hosts and parses each at most once.
    reset_counters();
    let orch = reader.request("GET", "/app/orchestration", None, &[]);
    assert_eq!(orch.status, 200);
    let (orch_parses, orch_cleans) = read_counters();
    assert!(
        orch_parses <= 6,
        "GET /app/orchestration parsed non-empty configs {orch_parses} times (expected <= 6)"
    );
    assert!(
        orch_cleans <= 4,
        "GET /app/orchestration ran clean_json {orch_cleans} times (expected <= 4)"
    );
}

#[test]
fn external_and_write_updates_are_immediately_visible_on_next_refresh() {
    let (_temp, hosts) = fixture();
    fs::create_dir_all(hosts.context.project.join(".git")).unwrap();
    executable_file(
        &hosts.context.search[0].join("claude"),
        "#!/bin/sh\nexit 99\n",
    );
    let config_path = hosts.context.home.join(".claude.json");
    let reader = Reader::new(hosts.context.data.clone());
    reader.use_hosts(hosts);

    // Initially missing file -> available (no parse error).
    let r0 = reader.request("GET", "/app/hosts", None, &[]);
    assert_eq!(host_row(&r0, "claude")["status"], "available");

    // External write with an unrelated field -> immediately visible.
    save(
        &config_path,
        &serde_json::to_string_pretty(&json!({
            "externalCliFlag": true,
            "mcpServers": {
                "other-service": { "command": "/usr/local/bin/other" }
            }
        }))
        .unwrap(),
    );
    let connect = reader.request(
        "POST",
        "/app/hosts/connect",
        Some("1"),
        br#"{"id":"claude"}"#,
    );
    assert_eq!(connect.status, 200);
    let written: Value = serde_json::from_str(&fs::read_to_string(&config_path).unwrap()).unwrap();
    assert_eq!(written["externalCliFlag"], true);
    assert!(written["mcpServers"]["agentnave"].is_object());

    let r1 = reader.request("GET", "/app/hosts", None, &[]);
    assert_eq!(host_row(&r1, "claude")["status"], "connected");

    // Broken JSON written externally -> next refresh immediately surfaces parse_failed.
    fs::write(&config_path, "{broken json").unwrap();
    let r2 = reader.request("GET", "/app/hosts", None, &[]);
    let broken_row = host_row(&r2, "claude");
    assert_eq!(broken_row["status"], "needs_attention");
    assert_eq!(broken_row["attention"]["code"], "parse_failed");
}

#[test]
#[ignore]
fn bench_idle_cpu_requests() {
    let (_temp, reader, _, main_bytes, acct_bytes, _) = idle_benchmark_fixture();
    // Warm up once (e.g. process probe cache).
    let _ = reader.request("GET", "/app/hosts", None, &[]);
    let _ = reader.request("GET", "/app/orchestration", None, &[]);
    let _ = reader.request("GET", "/app/chats", None, &[]);

    let measure = |label: &str, path: &str, iters: usize| -> (f64, usize, usize) {
        let mut samples = Vec::with_capacity(iters);
        let mut total_parse = 0usize;
        let mut total_clean = 0usize;
        for _ in 0..iters {
            reset_counters();
            let start = Instant::now();
            let resp = reader.request("GET", path, None, &[]);
            let elapsed_ms = start.elapsed().as_secs_f64() * 1000.0;
            assert_eq!(resp.status, 200, "{path} returned {}", resp.status);
            let (p, c) = read_counters();
            total_parse += p;
            total_clean += c;
            samples.push(elapsed_ms);
        }
        samples.sort_by(|a, b| a.partial_cmp(b).unwrap());
        let median = samples[samples.len() / 2];
        let avg = samples.iter().sum::<f64>() / (iters as f64);
        let parse_per = total_parse / iters;
        let clean_per = total_clean / iters;
        println!(
            "{label:24} median={median:8.3}ms  avg={avg:8.3}ms  parse/req={parse_per:4}  clean_json/req={clean_per:4}"
        );
        (avg, parse_per, clean_per)
    };

    println!(
        "Fixture sizes: main .claude.json = {} KB, account .claude.json = {} KB",
        main_bytes / 1024,
        acct_bytes / 1024
    );
    let (hosts_ms, _, _) = measure("GET /app/hosts", "/app/hosts", 20);
    let (orch_ms, _, _) = measure("GET /app/orchestration", "/app/orchestration", 20);
    let (chats_ms, _, _) = measure("GET /app/chats", "/app/chats", 20);

    // Settings Apps tab visible (unfocused): 6x/min (/app/hosts + /app/orchestration) + 12x/min /app/chats (office behind).
    let cpu_apps_tab_ms_per_min = 6.0 * (hosts_ms + orch_ms) + 12.0 * chats_ms;
    println!(
        "Est CPU/min (Apps tab + office behind, unfocused): {:.1} ms/min ({:.3}% of 1 core)",
        cpu_apps_tab_ms_per_min,
        cpu_apps_tab_ms_per_min / 600.0
    );
}
