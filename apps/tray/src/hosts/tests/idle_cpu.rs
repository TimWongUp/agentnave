use super::*;
use std::time::{Duration, Instant};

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

fn idle_benchmark_fixture() -> (TempDir, Reader, usize, usize) {
    let (temp, hosts) = fixture();
    for cli in ["claude", "codex", "agy", "pi", "hermes", "dsh"] {
        executable_file(&hosts.context.search[0].join(cli), "#!/bin/sh\nexit 99\n");
    }
    let launcher = hosts
        .context
        .home
        .join(".local/share/uv/tools/agentnave/bin/agentnave-mcp");
    let account =
        crate::accounts::create(&hosts.context.data, &hosts.context.home, "工作").unwrap();

    let main_claude = synthetic_claude_json(450 * 1024, &launcher, "claude");
    let main_bytes = main_claude.len();
    save(&hosts.context.home.join(".claude.json"), &main_claude);

    let acct_claude =
        synthetic_claude_json(318 * 1024, &launcher, &format!("claude@{}", account.id));
    let acct_bytes = acct_claude.len();
    save(&account.dir.join(".claude.json"), &acct_claude);

    save(
        &hosts.context.home.join(".codex/config.toml"),
        &format!(
            "[mcp_servers.agentnave]\ncommand = \"{}\"\nargs = []\n\n[mcp_servers.agentnave.env]\nAGENTNAVE_HOST = \"codex\"\nAGENTNAVE_HOST_APP = \"codex\"\n",
            launcher.display()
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
    save(
        &hosts.context.home.join(".hermes/config.yaml"),
        &format!(
            "mcp_servers:\n  agentnave:\n    command: \"{}\"\n    args: []\n    enabled: true\n",
            launcher.display()
        ),
    );

    let reader = Reader::new(hosts.context.data.clone());
    reader.use_hosts(hosts);
    (temp, reader, main_bytes, acct_bytes)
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
fn single_request_parses_each_config_once_and_reuses_unchanged_cache() {
    let (_temp, reader, _, _) = idle_benchmark_fixture();

    // First cold GET /app/hosts parses each existing config file at most once (6 files: 4 JSON, 1 TOML, 1 YAML).
    reset_counters();
    let resp = reader.request("GET", "/app/hosts", None, &[]);
    assert_eq!(resp.status, 200);
    let (cold_parses, cold_cleans) = read_counters();
    assert!(
        cold_parses <= 6,
        "cold GET /app/hosts parsed configs {cold_parses} times (expected <= 6)"
    );
    assert!(
        cold_cleans <= 4,
        "cold GET /app/hosts ran clean_json {cold_cleans} times (expected <= 4)"
    );
    assert_eq!(host_row(&resp, "claude")["status"], "connected");

    // Subsequent GET /app/orchestration and GET /app/hosts reuse unchanged read summaries with 0 parses.
    reset_counters();
    let orch = reader.request("GET", "/app/orchestration", None, &[]);
    assert_eq!(orch.status, 200);
    assert_eq!(read_counters(), (0, 0));

    let warm = reader.request("GET", "/app/hosts", None, &[]);
    assert_eq!(warm.status, 200);
    assert_eq!(read_counters(), (0, 0));
}

#[test]
fn read_cache_sees_same_second_same_length_inplace_overwrite() {
    let (_temp, hosts) = fixture();
    executable_file(
        &hosts.context.search[0].join("claude"),
        "#!/bin/sh\nexit 99\n",
    );
    let config_path = hosts.context.home.join(".claude.json");
    let first = serde_json::to_string_pretty(&json!({
        "mcpServers": {
            "agentnave": {
                "command": "/usr/local/bin/agentnave-mcp-aaa",
                "args": [],
            }
        }
    }))
    .unwrap();
    let second = serde_json::to_string_pretty(&json!({
        "mcpServers": {
            "agentnave": {
                "command": "/usr/local/bin/agentnave-mcp-bbb",
                "args": [],
            }
        }
    }))
    .unwrap();
    assert_eq!(first.len(), second.len());

    save(&config_path, &first);
    let reader = Reader::new(hosts.context.data.clone());
    reader.use_hosts(hosts);

    let r1 = reader.request("GET", "/app/hosts", None, &[]);
    assert_eq!(
        host_row(&r1, "claude")["command"],
        "/usr/local/bin/agentnave-mcp-aaa"
    );

    // Overwrite in place within the same millisecond with identical byte length.
    fs::write(&config_path, &second).unwrap();
    let r2 = reader.request("GET", "/app/hosts", None, &[]);
    assert_eq!(
        host_row(&r2, "claude")["command"],
        "/usr/local/bin/agentnave-mcp-bbb"
    );
}

fn set_mtime(path: &Path, time: SystemTime) {
    fs::OpenOptions::new()
        .write(true)
        .open(path)
        .unwrap()
        .set_modified(time)
        .unwrap();
}

#[test]
fn read_cache_rechecks_after_racy_window_for_same_tick_overwrite() {
    let (_temp, hosts) = fixture();
    let config_path = hosts.context.home.join(".claude.json");
    let first = serde_json::to_string_pretty(&json!({
        "mcpServers": {
            "agentnave": {
                "command": "/usr/local/bin/agentnave-mcp-aaa",
                "args": [],
            }
        }
    }))
    .unwrap();
    let second = serde_json::to_string_pretty(&json!({
        "mcpServers": {
            "agentnave": {
                "command": "/usr/local/bin/agentnave-mcp-bbb",
                "args": [],
            }
        }
    }))
    .unwrap();
    assert_eq!(first.len(), second.len());

    save(&config_path, &first);
    // Capture the file's real mtime (and on Unix its ctime is also ~now) and read inside the 2s
    // racy window, simulating a poll right after a write.
    let mtime = fs::metadata(&config_path).unwrap().modified().unwrap();
    let t_inside_window = mtime + Duration::from_millis(50);
    let r1 = hosts
        .read_cache
        .read_at(
            &hosts.context.home,
            &config_path,
            Format::Json,
            "mcpServers",
            t_inside_window,
        )
        .unwrap();
    assert_eq!(
        r1.entry.unwrap()["command"],
        "/usr/local/bin/agentnave-mcp-aaa"
    );

    // Overwrite in place with identical byte length and restore the exact same mtime,
    // simulating a second write inside the same filesystem timestamp tick (e.g. HFS+/NTFS tick).
    fs::write(&config_path, &second).unwrap();
    set_mtime(&config_path, mtime);

    // Read *after* the 2s racy window has elapsed (e.g. next 10s poll). Because the cached entry
    // was written while racy, it must re-verify bytes and observe the second write instead of
    // returning stale data forever.
    let t_after_window = SystemTime::now() + Duration::from_secs(10);
    let r2 = hosts
        .read_cache
        .read_at(
            &hosts.context.home,
            &config_path,
            Format::Json,
            "mcpServers",
            t_after_window,
        )
        .unwrap();
    assert_eq!(
        r2.entry.unwrap()["command"],
        "/usr/local/bin/agentnave-mcp-bbb"
    );

    // Once verified outside the racy window, a further unchanged poll hits metadata fast-path (0 parses).
    reset_counters();
    let r3 = hosts
        .read_cache
        .read_at(
            &hosts.context.home,
            &config_path,
            Format::Json,
            "mcpServers",
            t_after_window + Duration::from_secs(10),
        )
        .unwrap();
    assert_eq!(
        r3.entry.unwrap()["command"],
        "/usr/local/bin/agentnave-mcp-bbb"
    );
    assert_eq!(read_counters(), (0, 0));
}

#[test]
fn read_cache_sees_atomic_rename_replacement_even_outside_racy_window() {
    let (_temp, hosts) = fixture();
    executable_file(
        &hosts.context.search[0].join("claude"),
        "#!/bin/sh\nexit 99\n",
    );
    let config_path = hosts.context.home.join(".claude.json");
    // Use the exact same historical timestamp for both files so only file identity / ctime / ChangeTime differ.
    let old_time = SystemTime::now() - Duration::from_secs(600);
    let first = serde_json::to_string_pretty(&json!({
        "mcpServers": {
            "agentnave": {
                "command": "/usr/local/bin/agentnave-mcp-111",
                "args": [],
            }
        }
    }))
    .unwrap();
    let second = serde_json::to_string_pretty(&json!({
        "mcpServers": {
            "agentnave": {
                "command": "/usr/local/bin/agentnave-mcp-222",
                "args": [],
            }
        }
    }))
    .unwrap();
    assert_eq!(first.len(), second.len());

    save(&config_path, &first);
    set_mtime(&config_path, old_time);
    let reader = Reader::new(hosts.context.data.clone());
    reader.use_hosts(hosts);

    let r1 = reader.request("GET", "/app/hosts", None, &[]);
    assert_eq!(
        host_row(&r1, "claude")["command"],
        "/usr/local/bin/agentnave-mcp-111"
    );

    // Atomic replacement via a new file + rename with the exact same older mtime.
    let staged = config_path.with_extension("json.new");
    fs::write(&staged, &second).unwrap();
    set_mtime(&staged, old_time);
    fs::rename(&staged, &config_path).unwrap();

    let r2 = reader.request("GET", "/app/hosts", None, &[]);
    assert_eq!(
        host_row(&r2, "claude")["command"],
        "/usr/local/bin/agentnave-mcp-222"
    );
}

#[cfg(unix)]
#[test]
fn read_cache_sees_home_symlink_target_change_and_blocks_introduced_config_symlink() {
    use std::os::unix::fs::symlink;

    let temp = tempfile::tempdir().unwrap();
    let base = temp.path().canonicalize().unwrap();
    let home_a = base.join("home_a");
    let home_b = base.join("home_b");
    let home_link = base.join("home_link");
    let bin = base.join("bin");
    fs::create_dir_all(&home_a).unwrap();
    fs::create_dir_all(&home_b).unwrap();
    fs::create_dir_all(&bin).unwrap();
    executable_file(&bin.join("claude"), "#!/bin/sh\nexit 99\n");

    let cfg_a = serde_json::to_string_pretty(&json!({
        "mcpServers": { "agentnave": { "command": "/usr/local/bin/agentnave-mcp-aaa", "args": [] } }
    }))
    .unwrap();
    let cfg_b = serde_json::to_string_pretty(&json!({
        "mcpServers": { "agentnave": { "command": "/usr/local/bin/agentnave-mcp-bbb", "args": [] } }
    }))
    .unwrap();
    let old_time = SystemTime::now() - Duration::from_secs(600);
    save(&home_a.join(".claude.json"), &cfg_a);
    save(&home_b.join(".claude.json"), &cfg_b);
    set_mtime(&home_a.join(".claude.json"), old_time);
    set_mtime(&home_b.join(".claude.json"), old_time);

    symlink(&home_a, &home_link).unwrap();
    let context = Context {
        home: home_link.clone(),
        app: base.join("app"),
        data: base.join("data"),
        project: base.join("project"),
        env: BTreeMap::from([
            ("HOME".into(), home_link.display().to_string()),
            ("PATH".into(), bin.display().to_string()),
            ("SHELL".into(), "/bin/sh".into()),
        ]),
        search: vec![bin],
        applications: vec![base.join("Applications")],
    };
    let hosts = Hosts::from_probe(context, Some(Ok(BTreeMap::new())), Arc::default());
    let reader = Reader::new(hosts.context.data.clone());
    reader.use_hosts(hosts);

    let r1 = reader.request("GET", "/app/hosts", None, &[]);
    assert_eq!(
        host_row(&r1, "claude")["command"],
        "/usr/local/bin/agentnave-mcp-aaa"
    );

    // Retarget the home symlink to home_b; canonical path changes and cache refreshes immediately.
    fs::remove_file(&home_link).unwrap();
    symlink(&home_b, &home_link).unwrap();
    let r2 = reader.request("GET", "/app/hosts", None, &[]);
    assert_eq!(
        host_row(&r2, "claude")["command"],
        "/usr/local/bin/agentnave-mcp-bbb"
    );

    // Replace the config file itself with a symlink; safe_path must reject it instead of serving cache.
    let external = base.join("external.json");
    save(&external, &cfg_a);
    fs::remove_file(home_b.join(".claude.json")).unwrap();
    symlink(&external, home_b.join(".claude.json")).unwrap();
    let r3 = reader.request("GET", "/app/hosts", None, &[]);
    let row = host_row(&r3, "claude");
    assert_eq!(row["status"], "needs_attention");
    assert_eq!(row["attention"]["code"], "symlink_path");
}

#[test]
fn write_path_reads_disk_fresh_and_cache_holds_no_other_server_secrets() {
    let (_temp, mut hosts) = fixture();
    executable_file(
        &hosts.context.search[0].join("claude"),
        "#!/bin/sh\nexit 99\n",
    );
    let config_path = hosts.context.home.join(".claude.json");
    let secret = "sk-test-secret-must-never-stay-in-cache";
    save(
        &config_path,
        &serde_json::to_string_pretty(&json!({
            "mcpServers": {
                "other-service": {
                    "command": "/usr/local/bin/other",
                    "env": { "API_KEY": secret }
                }
            }
        }))
        .unwrap(),
    );

    // Populate read cache via snapshot.
    let _ = hosts.snapshot();
    let summary = hosts.read_host_summary(&host(&hosts, "claude")).unwrap();
    let summary_text = format!("{summary:?}");
    assert!(
        !summary_text.contains(secret),
        "read cache summary must not retain secrets from unrelated MCP servers"
    );

    // External CLI mutates the file on disk before we connect; write path must read disk directly
    // and preserve the external change without overwriting it with cached state.
    save(
        &config_path,
        &serde_json::to_string_pretty(&json!({
            "externalCliFlag": true,
            "mcpServers": {
                "other-service": {
                    "command": "/usr/local/bin/other",
                    "env": { "API_KEY": secret }
                }
            }
        }))
        .unwrap(),
    );
    let result = hosts.action("connect", &json!({"id": "claude"})).unwrap();
    assert_eq!(result["ok"], true, "{result}");

    let written: Value = serde_json::from_str(&fs::read_to_string(&config_path).unwrap()).unwrap();
    assert_eq!(written["externalCliFlag"], true);
    assert_eq!(
        written["mcpServers"]["other-service"]["env"]["API_KEY"],
        secret
    );
    assert!(written["mcpServers"]["agentnave"].is_object());
    // And subsequent read sees the newly connected state.
    assert_eq!(hosts.state(&host(&hosts, "claude"))["status"], "connected");
}

#[test]
#[ignore]
fn bench_idle_cpu_requests() {
    let (_temp, reader, main_bytes, acct_bytes) = idle_benchmark_fixture();
    // Cold request (first time parsing all 6 configs including ~450 KB + ~318 KB JSON).
    reset_counters();
    let cold_start = Instant::now();
    let cold_resp = reader.request("GET", "/app/hosts", None, &[]);
    let cold_ms = cold_start.elapsed().as_secs_f64() * 1000.0;
    assert_eq!(cold_resp.status, 200);
    let (cold_parse, cold_clean) = read_counters();
    println!(
        "Fixture sizes: main .claude.json = {} KB, account .claude.json = {} KB",
        main_bytes / 1024,
        acct_bytes / 1024
    );
    println!(
        "COLD GET /app/hosts          elapsed={cold_ms:8.3}ms  parse/req={cold_parse:4}  clean_json/req={cold_clean:4}"
    );
    // Warm up other routes.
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
            "{label:28} median={median:8.3}ms  avg={avg:8.3}ms  parse/req={parse_per:4}  clean_json/req={clean_per:4}"
        );
        (avg, parse_per, clean_per)
    };

    // Within 2s racy window (reads + SHA-256 verifies, 0 parses):
    let (racy_hosts_ms, _, _) = measure("RACY GET /app/hosts", "/app/hosts", 20);
    let (racy_orch_ms, _, _) = measure("RACY GET /app/orchestration", "/app/orchestration", 20);

    // Wait past 2s racy window to measure real steady-state idle polling (0 file reads, 0 hashes, 0 parses):
    std::thread::sleep(Duration::from_millis(2100));
    let _ = reader.request("GET", "/app/hosts", None, &[]);
    let (hosts_ms, _, _) = measure("STEADY GET /app/hosts", "/app/hosts", 20);
    let (orch_ms, _, _) = measure("STEADY GET /app/orchestration", "/app/orchestration", 20);
    let (chats_ms, _, _) = measure("STEADY GET /app/chats", "/app/chats", 20);

    let racy_cpu = 6.0 * (racy_hosts_ms + racy_orch_ms) + 12.0 * chats_ms;
    let steady_cpu = 6.0 * (hosts_ms + orch_ms) + 12.0 * chats_ms;
    println!(
        "Est CPU/min (Racy window):  {racy_cpu:.1} ms/min ({:.3}% of 1 core)",
        racy_cpu / 600.0
    );
    println!(
        "Est CPU/min (Steady idle):  {steady_cpu:.1} ms/min ({:.3}% of 1 core)",
        steady_cpu / 600.0
    );
}
