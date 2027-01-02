use super::*;
use crate::data::Reader;
use tempfile::TempDir;

mod accounts;
mod dispatch;
mod faults;
mod hermes_yaml;
mod idle_cpu;
mod meeting_skill;
mod memory_permissions;
mod reload_guidance;
mod rules_language;
mod score_skill;
mod seats;
mod t3_antigravity;
mod t3_seats;
mod timeouts;
mod tools_upgrade;
mod uninstall;
mod versioned;

#[test]
fn host_errors_and_reload_guidance_are_english_in_en_mode() {
    crate::preferences::general::with_test_language("en", || {
        let error = Document::parse("{", Format::Json, "mcpServers")
            .err()
            .unwrap();
        assert_eq!(
            error,
            "Fix the invalid JSON in the configuration file and try again"
        );
        assert_eq!(reload_hint("claude-desktop"), "Restart Claude Desktop");
        let hint = trust_hint("workbuddy");
        assert!(hint.contains("Click Trust") && hint.is_ascii(), "{hint}");
    });
}

fn fixture() -> (TempDir, Hosts) {
    let temp = tempfile::tempdir().unwrap();
    let base = temp.path().canonicalize().unwrap();
    let home = base.join("home");
    let bin = base.join("bin");
    fs::create_dir_all(&bin).unwrap();
    fs::create_dir_all(&home).unwrap();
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
    executable_file(
        &home.join(".local/share/uv/tools/agentnave/bin/agentnave-mcp"),
        "#!/bin/sh\nexit 99\n",
    );
    save(&home.join(".local/share/uv/tools/agentnave/lib/python3.12/site-packages/agentnave-0.22.0.dist-info/entry_points.txt"),
        "[console_scripts]\nagentnave-mcp = agentnave.relay:main\n");
    let mut hosts = Hosts::new(context);
    hosts.shell = Some(Ok(BTreeMap::new()));
    hosts.processes = Mutex::new(processes::Probe::fixed(Some(HashMap::new())));
    (temp, hosts)
}
/// Treat the fixture service as current so rules are eligible for rewriting.
fn use_current_service(hosts: &Hosts) {
    let site = hosts
        .context
        .home
        .join(".local/share/uv/tools/agentnave/lib/python3.12/site-packages");
    fs::remove_dir_all(site.join("agentnave-0.22.0.dist-info")).unwrap();
    save(
        &site.join(format!("agentnave-{VERSION}.dist-info/entry_points.txt")),
        "[console_scripts]\nagentnave-mcp = agentnave.relay:main\n",
    );
}

/// Where uv puts a console script in a tool environment.
fn launcher_in(tools: &Path) -> PathBuf {
    if cfg!(windows) {
        tools.join("agentnave/Scripts/agentnave-mcp.exe")
    } else {
        tools.join("agentnave/bin/agentnave-mcp")
    }
}
/// A fake CLI under the name this platform looks for; only POSIX tests ever run its script.
pub(crate) fn executable_file(path: &Path, text: &str) {
    let launcher = path.ends_with("agentnave/bin/agentnave-mcp");
    let path = &if !cfg!(windows) {
        path.to_owned()
    } else if launcher {
        launcher_in(path.parent().unwrap().parent().unwrap().parent().unwrap())
    } else {
        path.with_extension("exe")
    };
    save(path, text);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(path, fs::Permissions::from_mode(0o700)).unwrap();
    }
}
fn host(hosts: &Hosts, id: &str) -> Host {
    hosts.registry().into_iter().find(|h| h.id == id).unwrap()
}
fn save(path: &Path, text: &str) {
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, text).unwrap();
}
fn seed(host: &Host) -> String {
    match host.format {
        Format::Zcode => "{\n\"unknown\":true,\"mcp\":{\"servers\":{\"other\":{\"command\":\"keep\"}}}}".into(),
        Format::Json => format!("{{\n// keep comment\n\"unknown\": {{\"a\": [1,2]}},\n\"{}\": {{\"other\": {{\"command\": \"keep\"}}}}}}", host.key),
        Format::Toml => "# keep comment\nunknown = { a = [1, 2] }\n[mcp_servers.other]\ncommand = 'keep'\n".into(),
        Format::Yaml => "# keep comment\nunknown:\n  - untouched\nmcp_servers:\n  other:\n    command: keep\ntail: 'exact' # keep\n".into(),
        Format::DshPatch => "# keep comment\n- id: it's opaque\n- id: agent-default-model # keep\n  config:\n    model: keep\n- id: plugin-manager\n  disabled: !!js '!ctx.get(''profileContext'')'\n- insert:\n    - id: other\n      config:\n        command: keep\n".into(),
    }
}

#[test]
fn rules_sync_removes_blocks_for_an_uninstalled_cli() {
    let (_temp, hosts) = fixture();
    let h = host(&hosts, "zcode");
    assert!(!hosts.detect(&h).0);
    let path = h.root.path.join("AGENTS.md");
    save(
        &path,
        "保留\n<!-- AGENTNAVE:START -->\n旧规则\n<!-- AGENTNAVE:END -->\n",
    );
    assert!(
        hosts
            .sync_rules(&json!({"preset":"off"}), None, &[])
            .is_empty()
    );
    let text = fs::read_to_string(path).unwrap();
    assert!(text.contains("保留"));
    assert!(!text.contains("AGENTNAVE:START"));
}

#[test]
fn removing_antigravity_also_removes_its_global_hook() {
    let (_temp, mut hosts) = fixture();
    let path = hosts.context.home.join(".gemini/config/hooks.json");
    save(&path, r#"{"agentnave-interactive":{},"other":1}"#);
    let result = hosts
        .action("remove", &json!({"id":"antigravity"}))
        .unwrap();
    assert_eq!(result["ok"], true);
    let hooks: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
    assert_eq!(hooks, json!({"other":1}));
}
#[test]
fn revision_concurrent_unrelated_change_is_preserved_and_edit_rebased() {
    let (_temp, hosts) = fixture();
    let h = host(&hosts, "workbuddy");
    save(
        &h.config,
        r#"{"unknown":"before","mcpServers":{"agentnave":{"command":"/old","env":{}}}}"#,
    );
    let before = h.read().unwrap();
    let mut desired = before.entry.clone().unwrap();
    desired["env"]["AGENTNAVE_HOST"] = json!("workbuddy");
    save(
        &h.config,
        r#"{"unknown":"concurrent","mcpServers":{"agentnave":{"command":"/old","env":{"NEW":"keep"}}}}"#,
    );
    assert!(hosts.write(&h, &before, Some(&desired)).is_ok());
    let after = h.read().unwrap();
    assert_eq!(after.rest["unknown"], "concurrent");
    assert_eq!(after.entry.unwrap()["env"]["NEW"], "keep");
}

#[test]
#[cfg(unix)]
fn revision_parent_symlink_is_rejected_without_touching_target() {
    let (_temp, hosts) = fixture();
    let h = host(&hosts, "workbuddy");
    executable_file(
        &hosts.context.search[0].join(h.binary),
        "#!/bin/sh\nexit 99\n",
    );
    let before = h.read().unwrap();
    let outside = hosts.context.home.join("outside");
    fs::create_dir_all(&outside).unwrap();
    std::os::unix::fs::symlink(&outside, h.config.parent().unwrap()).unwrap();
    assert!(
        hosts
            .write(&h, &before, Some(&json!({"command":"/x"})))
            .is_err()
    );
    assert!(!outside.join("mcp.json").exists());
    assert_eq!(hosts.state(&h)["attention"]["code"], "symlink_path");
    let home_link = hosts.context.home.parent().unwrap().join("home-link");
    std::os::unix::fs::symlink(&hosts.context.home, &home_link).unwrap();
    assert!(
        crate::config_paths::safe_path(&home_link.join("ordinary/config.json"), &home_link).is_ok()
    );
}

#[test]
fn revision_bare_command_uses_entry_path_without_replacement() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "workbuddy");
    executable_file(
        &hosts.context.search[0].join(h.binary),
        "#!/bin/sh\nexit 99\n",
    );
    let private = hosts.context.home.join("private-bin");
    executable_file(&private.join("agentnave-mcp"), "#!/bin/sh\nexit 99\n");
    save(
        &h.config,
        &json!({"mcpServers":{"agentnave":{"command":"agentnave-mcp","env":{"PATH":private}}}})
            .to_string(),
    );
    hosts.refresh();
    assert_eq!(h.read().unwrap().entry.unwrap()["command"], "agentnave-mcp");
    let mut entry = h.read().unwrap().entry.unwrap();
    entry["env"]["PATH"] = json!("${UNRESOLVED_PATH}");
    save(
        &h.config,
        &json!({"mcpServers":{"agentnave":entry}}).to_string(),
    );
    hosts.refresh();
    assert_eq!(hosts.state(&h)["command_state"], "unknown");
    assert_eq!(hosts.state(&h)["status"], "connected");
    assert_eq!(h.read().unwrap().entry.unwrap()["command"], "agentnave-mcp");
}

#[test]
#[cfg(unix)]
fn revision_unrelated_change_does_not_retry_failed_takeover() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "workbuddy");
    executable_file(
        &hosts.context.search[0].join(h.binary),
        "#!/bin/sh\nexit 99\n",
    );
    save(
        &h.config,
        &json!({"unknown":1,"mcpServers":{"agentnave":{"command":hosts.launcher(),"env":{}}}})
            .to_string(),
    );
    // Fail at the backup boundary, then remove that obstacle. An unwanted retry would now
    // succeed and visibly add AGENTNAVE_HOST, even when last_action timestamps are identical.
    let backups = hosts.context.app.join("backups");
    save(&backups, "not a directory");
    hosts.refresh();
    let first = hosts.state(&h)["last_action"].clone();
    assert_eq!(first["ok"], false);
    fs::remove_file(&backups).unwrap();
    let mut raw: Value = serde_json::from_slice(&fs::read(&h.config).unwrap()).unwrap();
    raw["unknown"] = json!(2);
    save(&h.config, &raw.to_string());
    hosts.refresh();
    assert_eq!(fs::read_to_string(&h.config).unwrap(), raw.to_string());
    assert_eq!(hosts.state(&h)["has_host_env"], false);
    assert!(!backups.exists());
    assert_eq!(hosts.state(&h)["last_action"], first);
    assert_eq!(
        hosts.action("connect", &json!({"id":h.id})).unwrap()["ok"],
        true
    );
    assert_eq!(hosts.state(&h)["has_host_env"], true);
}

#[test]
#[cfg(unix)]
fn skill_links_are_replaced_and_linked_folders_left_without_blocking_mcp_actions() {
    for linked_parent in [false, true] {
        let (_temp, mut hosts) = fixture();
        let h = host(&hosts, "workbuddy");
        executable_file(
            &hosts.context.search[0].join(h.binary),
            "#!/bin/sh\nexit 99\n",
        );
        save(
            &h.config,
            &json!({"mcpServers":{"agentnave":{"command":hosts.launcher()}}}).to_string(),
        );
        let skill = h.skill.as_ref().unwrap();
        let link = if linked_parent {
            skill.parent().unwrap()
        } else {
            skill.as_path()
        };
        let outside = hosts.context.home.join("external-skills");
        save(&outside.join("SKILL.md"), "externally managed");
        fs::create_dir_all(link.parent().unwrap()).unwrap();
        std::os::unix::fs::symlink(&outside, link).unwrap();
        let expected = if linked_parent { "blocked" } else { "external" };
        assert_eq!(hosts.state(&h)["skill"]["state"], expected);
        assert_eq!(hosts.state(&h)["status"], "connected");
        assert!(hosts.state(&h)["attention"].is_null());
        hosts.refresh();
        assert_eq!(hosts.state(&h)["has_host_env"], true);
        assert_eq!(hosts.state(&h)["status"], "connected");
        assert_eq!(
            hosts.action("remove", &json!({"id":h.id})).unwrap()["ok"],
            true
        );
        assert!(h.read().unwrap().entry.is_none());
        assert_eq!(
            hosts.action("connect", &json!({"id":h.id})).unwrap()["ok"],
            true
        );
        assert!(h.read().unwrap().entry.is_some());
        // A linked Skill becomes the App's copy; a linked folder is never written through.
        assert_eq!(link.is_symlink(), linked_parent);
        let expected = if linked_parent { "blocked" } else { "app" };
        assert_eq!(hosts.state(&h)["skill"]["state"], expected);
        assert_eq!(
            fs::read_to_string(outside.join("SKILL.md")).unwrap(),
            "externally managed"
        );
    }
}

#[test]
fn service_detection_and_connect_share_shell_tool_directory_resolution() {
    let vars: &[&str] = if cfg!(windows) {
        &["UV_TOOL_DIR"]
    } else {
        &["UV_TOOL_DIR", "XDG_DATA_HOME"]
    };
    for &var in vars {
        let (_temp, mut hosts) = fixture();
        let root = hosts.context.home.join("shell-data");
        let tools = if var == "UV_TOOL_DIR" {
            root.clone()
        } else {
            root.join("uv/tools")
        };
        fs::create_dir_all(tools.parent().unwrap()).unwrap();
        fs::rename(hosts.context.home.join(".local/share/uv/tools"), &tools).unwrap();
        hosts.shell = Some(Ok(BTreeMap::from([(
            var.into(),
            root.display().to_string(),
        )])));
        executable_file(&hosts.context.search[0].join("pi"), "#!/bin/sh\nexit 99\n");
        assert_eq!(hosts.service()["installed"], true);
        let result = hosts.action("connect", &json!({"id":"pi"})).unwrap();
        assert_eq!(result["ok"], true);
        assert_eq!(result["host"]["command"], json!(launcher_in(&tools)));
        let env_root = hosts.context.home.join("env-data");
        let env_tools = if var == "UV_TOOL_DIR" {
            env_root.clone()
        } else {
            env_root.join("uv/tools")
        };
        fs::create_dir_all(env_tools.parent().unwrap()).unwrap();
        fs::rename(&tools, &env_tools).unwrap();
        hosts
            .context
            .env
            .insert(var.into(), env_root.display().to_string());
        assert_eq!(hosts.service()["installed"], true);
        let result = hosts.action("connect", &json!({"id":"pi"})).unwrap();
        assert_eq!(result["host"]["command"], json!(launcher_in(&env_tools)));
    }
}

#[test]
fn index_environment_names_follow_the_platform_case_rules() {
    let (_temp, mut hosts) = fixture();
    hosts.context.env.insert(
        "uv_default_index".into(),
        "https://packages.example/simple".into(),
    );
    let dirs = ToolDirs::resolve(&hosts.context, &Ok(BTreeMap::new()));
    let expected = if cfg!(windows) {
        Some("https://packages.example/simple")
    } else {
        None
    };
    assert_eq!(
        dirs.network.get("UV_DEFAULT_INDEX").map(String::as_str),
        expected
    );
}

#[test]
#[cfg(unix)]
fn upgrade_directory_snapshot_is_available_while_host_configuration_blocks() {
    use std::os::unix::fs::OpenOptionsExt;
    use std::sync::{Arc, mpsc};
    use std::time::{Duration, Instant};
    let (_temp, hosts) = fixture();
    let reader = Arc::new(Reader::new(hosts.context.project.clone()));
    let shell = reader.probe_tools(&hosts.context);
    let tools = reader.tool_dirs().unwrap().tools;
    fs::create_dir_all(
        tools.join("agentnave/lib/python3.12/site-packages/agentnave-0.1.0.dist-info"),
    )
    .unwrap();
    let fifo = hosts.context.app.join("hosts.json");
    fs::create_dir_all(fifo.parent().unwrap()).unwrap();
    let name = std::ffi::CString::new(fifo.as_os_str().as_encoded_bytes()).unwrap();
    assert_eq!(unsafe { libc::mkfifo(name.as_ptr(), 0o600) }, 0);
    let background = reader.clone();
    let worker = std::thread::spawn(move || {
        background.configure_hosts(hosts.context, shell);
        background.refresh_hosts();
    });
    // Opening this writer succeeds only once the background reader has reached the FIFO.
    // Keep it open without bytes so configuration loading stays blocked, including its lock.
    let started = Instant::now();
    let mut writer = loop {
        match fs::OpenOptions::new()
            .write(true)
            .custom_flags(libc::O_NONBLOCK)
            .open(&fifo)
        {
            Ok(file) => break file,
            Err(_) if started.elapsed() < Duration::from_secs(2) => std::thread::yield_now(),
            Err(e) => panic!("configuration did not reach FIFO: {e}"),
        }
    };
    let (tx, rx) = mpsc::channel();
    let lookup = std::thread::spawn(move || {
        let dirs = reader.tool_dirs().unwrap();
        tx.send(crate::update::service(&Some(dirs.tools))).unwrap();
    });
    let status = rx.recv_timeout(Duration::from_millis(500));
    writer.write_all(b"{}").unwrap();
    drop(writer);
    worker.join().unwrap();
    lookup.join().unwrap();
    assert_eq!(
        status.expect("upgrade must not wait for host configuration")["version"],
        "0.1.0"
    );
}

#[test]
#[cfg(unix)]
fn service_installer_passes_cached_shell_directories_to_uv_and_version_checks() {
    let (_temp, mut hosts) = fixture();
    hosts.shell = None;
    assert!(hosts.tool_dirs().is_none());
    let tools = hosts.context.home.join("shell-tools");
    let bin = hosts.context.home.join("shell-bin");
    hosts.shell = Some(Ok(BTreeMap::from([
        ("UV_TOOL_DIR".into(), tools.display().to_string()),
        ("UV_TOOL_BIN_DIR".into(), bin.display().to_string()),
        (
            "UV_DEFAULT_INDEX".into(),
            "https://pypi.tuna.tsinghua.edu.cn/simple".into(),
        ),
        ("HTTPS_PROXY".into(), "http://127.0.0.1:7890".into()),
    ])));
    let dirs = hosts.tool_dirs().unwrap();
    let site = tools.join("agentnave/lib/python3.12/site-packages");
    fs::create_dir_all(site.join("agentnave-0.1.0.dist-info")).unwrap();
    assert_eq!(
        crate::update::service(&Some(dirs.tools.clone()))["version"],
        "0.1.0"
    );
    let uv = hosts.context.home.join("fake-uv");
    save(&uv.with_extension("tools"), tools.to_str().unwrap());
    save(&uv.with_extension("bin"), bin.to_str().unwrap());
    executable_file(
        &uv,
        &r#"#!/bin/sh
tools=$(cat "$0.tools")
bin=$(cat "$0.bin")
[ "$UV_TOOL_DIR" = "$tools" ] && [ "$UV_TOOL_BIN_DIR" = "$bin" ] || exit 7
[ "$UV_DEFAULT_INDEX" = "https://pypi.tuna.tsinghua.edu.cn/simple" ] || exit 11
[ "$HTTPS_PROXY" = "http://127.0.0.1:7890" ] || exit 12
[ -f "$6" ] || exit 13
printf '%s\n' "$UV_TOOL_DIR" "$UV_TOOL_BIN_DIR" "$HOME" "$1 $2" >> "$0.calls"
if [ "$2" = install ]; then
  site="$tools/agentnave/lib/python3.12/site-packages"
  rmdir "$site/agentnave-0.1.0.dist-info" || exit 8
  mkdir -p "$site/agentnave-@VERSION@.dist-info" "$tools/agentnave/bin" "$bin" || exit 9
  printf '[console_scripts]\nagentnave-mcp = agentnave.relay:main\n' > "$site/agentnave-@VERSION@.dist-info/entry_points.txt"
  for entry in agentnave-mcp; do
    printf '#!/bin/sh\nexit 99\n' > "$tools/agentnave/bin/$entry"
    chmod 700 "$tools/agentnave/bin/$entry" || exit 10
  done
fi
"#
        .replace("@VERSION@", VERSION),
    );
    crate::update::install_service(&uv, &dirs).unwrap();
    let expected = format!(
        "{}\n{}\n{}\ntool install\n",
        tools.display(),
        bin.display(),
        hosts.context.home.display()
    );
    assert_eq!(
        fs::read_to_string(uv.with_extension("calls")).unwrap(),
        expected
    );
    assert_eq!(hosts.service()["installed"], true);
    assert!(crate::update::service(&Some(hosts.tool_dirs().unwrap().tools)).is_null());
}

#[test]
#[cfg(unix)]
fn settings_path_errors_preserve_code_without_prefixing_the_message() {
    let (_temp, hosts) = fixture();
    executable_file(&hosts.context.search[0].join("pi"), "#!/bin/sh\nexit 99\n");
    let target = hosts.context.home.join("external-settings.json");
    save(&target, "{}");
    fs::create_dir_all(&hosts.context.app).unwrap();
    std::os::unix::fs::symlink(&target, hosts.context.app.join("hosts.json")).unwrap();
    let hosts = Hosts::new(hosts.context);
    let state = hosts.state(&host(&hosts, "pi"));
    assert_eq!(state["attention"]["code"], "symlink_path");
    assert_eq!(
        state["attention"]["message"],
        "配置路径经过符号链接，请手动处理"
    );
    assert_eq!(fs::read_to_string(target).unwrap(), "{}");
}

#[test]
fn removal_leaves_project_configuration_untouched() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "pi");
    executable_file(
        &hosts.context.search[0].join(h.binary),
        "#!/bin/sh\nexit 99\n",
    );
    let missing = hosts.context.home.join("old-bin/agentnave-mcp");
    save(
        &h.config,
        &json!({"mcpServers":{"agentnave":{"command":missing,"args":[]}}}).to_string(),
    );
    let project = hosts.context.project.join(".pi/mcp.json");
    save(
        &project,
        r#"{"mcpServers":{"agentnave":{"command":"project"}}}"#,
    );
    let project_bytes = fs::read(&project).unwrap();
    hosts.refresh();
    assert_eq!(fs::read(&project).unwrap(), project_bytes);
    let result = hosts.action("remove", &json!({"id":"pi"})).unwrap();
    assert_eq!(result["ok"], true, "{result}");
    assert!(h.read().unwrap().entry.is_none());
    assert_eq!(fs::read(&project).unwrap(), project_bytes);
}

#[test]
fn all_host_formats_connect_refresh_and_remove_without_running_host_clis() {
    for id in IDS {
        let (_temp, mut hosts) = fixture();
        let h = host(&hosts, id);
        let marker = hosts.context.home.join("CLI_WAS_RUN");
        executable_file(
            &hosts.context.search[0].join(h.binary),
            &format!("#!/bin/sh\ntouch '{}'\nexit 99\n", marker.display()),
        );
        save(&h.config, &seed(&h));
        let original = h.read().unwrap();
        let result = hosts.action("connect", &json!({"id":id})).unwrap();
        assert_eq!(result["ok"], true, "{id}: {result}");
        let env = h.read().unwrap().entry.unwrap()[h.env_key()].clone();
        assert_eq!(env["AGENTNAVE_HOST_APP"], id, "{id}");
        if id == "deepseek" {
            // dsh would otherwise cut `wait` off after 60 s.
            assert_eq!(
                h.read().unwrap().entry.unwrap()["toolCallTimeoutMs"],
                360_000
            );
        }
        assert_eq!(
            result["host"]["tested"],
            [
                "codex",
                "claude",
                "codebuddy",
                "workbuddy",
                "grok",
                "antigravity",
                "pi",
                "deepseek",
                "hermes"
            ]
            .contains(&id)
        );
        assert_eq!(result["host"]["status"], "connected");
        assert_eq!(result["host"]["skill"]["state"], "app");
        assert!(
            result["host"]["reload_hint"]
                .as_str()
                .unwrap()
                .contains("重启")
        );
        assert!(result["host"]["attention"].is_null());
        let before = fs::read(&h.config).unwrap();
        hosts.refresh();
        assert_eq!(fs::read(&h.config).unwrap(), before);
        assert_eq!(
            hosts.action("remove", &json!({"id":id})).unwrap()["ok"],
            true
        );
        assert!(h.read().unwrap().entry.is_none());
        if !matches!(h.format, Format::Yaml) {
            assert_eq!(h.read().unwrap().rest, original.rest);
        } else {
            let raw = fs::read_to_string(&h.config).unwrap();
            assert!(raw.contains("    command: keep"));
            assert!(raw.ends_with("tail: 'exact' # keep\n"));
        }
        assert!(!marker.exists());
    }
}

#[test]
fn retired_devin_config_root_uses_absolute_environment_paths_only() {
    let (_temp, mut hosts) = fixture();
    let variable = if cfg!(windows) {
        "APPDATA"
    } else {
        "XDG_CONFIG_HOME"
    };
    let fallback = if cfg!(windows) {
        "AppData/Roaming"
    } else {
        ".config"
    };
    for value in ["", "relative"] {
        hosts.context.env.insert(variable.into(), value.into());
        assert_eq!(
            hosts.retired_devin().config,
            hosts
                .context
                .home
                .join(fallback)
                .join("devin/mcp_config.json")
        );
    }
    // A relative value does not hide an absolute one the login shell reports.
    if !cfg!(windows) {
        let reported = hosts.context.home.join("shell-config");
        hosts.shell = Some(Ok(BTreeMap::from([(
            variable.to_owned(),
            reported.display().to_string(),
        )])));
        assert_eq!(
            hosts.retired_devin().config,
            reported.join("devin/mcp_config.json")
        );
        hosts.shell = Some(Ok(BTreeMap::new()));
    }
    let configured = hosts.context.home.join("custom-config");
    hosts
        .context
        .env
        .insert(variable.into(), configured.display().to_string());
    assert_eq!(
        hosts.retired_devin().config,
        configured.join("devin/mcp_config.json")
    );
}

#[test]
fn desktop_roots_follow_their_own_environment_and_active_profile() {
    let (_temp, mut hosts) = fixture();
    let codebuddy = hosts.context.home.join("codebuddy-custom");
    hosts.context.env.insert(
        "CODEBUDDY_CONFIG_DIR".into(),
        codebuddy.display().to_string(),
    );
    assert_eq!(host(&hosts, "codebuddy").root.path, codebuddy);
    assert_eq!(
        host(&hosts, "workbuddy").root.path,
        hosts.context.home.join(".workbuddy")
    );
    let workbuddy = hosts.context.home.join("workbuddy-custom");
    hosts.context.env.insert(
        "WORKBUDDY_CONFIG_DIR".into(),
        workbuddy.display().to_string(),
    );
    assert_eq!(host(&hosts, "workbuddy").root.path, workbuddy);
    // An empty variable sets nothing.
    hosts
        .context
        .env
        .insert("WORKBUDDY_CONFIG_DIR".into(), String::new());
    assert_eq!(
        host(&hosts, "workbuddy").root.path,
        hosts.context.home.join(".workbuddy")
    );

    let root = hosts.context.home.join(".hermes");
    save(&root.join("active_profile"), "work\n");
    fs::create_dir_all(root.join("profiles/work")).unwrap();
    assert_eq!(
        host(&hosts, "hermes").config,
        root.join("profiles/work/config.yaml")
    );
    save(&root.join("active_profile"), "2026\n");
    fs::create_dir_all(root.join("profiles/2026")).unwrap();
    assert_eq!(
        host(&hosts, "hermes").config,
        root.join("profiles/2026/config.yaml")
    );
    save(&root.join("active_profile"), "../elsewhere");
    assert_eq!(host(&hosts, "hermes").config, root.join("config.yaml"));
}

#[test]
fn host_routes_confirm_members_only_after_a_successful_connection() {
    let (_temp, hosts) = fixture();
    let h = host(&hosts, "codex");
    executable_file(
        &hosts.context.search[0].join(h.binary),
        "#!/bin/sh\nexit 99\n",
    );
    let directory = tempfile::tempdir().unwrap();
    let reader = Reader::new(directory.path().to_path_buf());
    reader.use_hosts(hosts);
    let failed = reader.request(
        "POST",
        "/app/hosts/connect",
        Some("1"),
        br#"{"id":"unknown"}"#,
    );
    assert_eq!(failed.status, 400);
    assert!(!directory.path().join("members.json").exists());
    let connected = reader.request(
        "POST",
        "/app/hosts/connect",
        Some("1"),
        br#"{"id":"codex"}"#,
    );
    assert_eq!(connected.status, 200);
    let result: Value = serde_json::from_slice(&connected.body).unwrap();
    assert_eq!(result["ok"], true, "{result}");
    let members = crate::members::read(directory.path()).unwrap().unwrap();
    for mode in ["task", "discussion"] {
        assert_eq!(
            members["modes"][mode],
            json!({"codex": {"models": [], "overrides": {}}})
        );
    }
    let removed = reader.request("POST", "/app/hosts/remove", Some("1"), br#"{"id":"codex"}"#);
    assert_eq!(removed.status, 200);
    assert_eq!(
        crate::members::read(directory.path()).unwrap().unwrap(),
        members
    );
}

#[test]
fn first_connection_detects_running_hosts_without_mcp_receipts() {
    let (_temp, mut hosts) = fixture();
    for id in IDS {
        let h = host(&hosts, id);
        executable_file(
            &hosts.context.search[0].join(h.binary),
            "#!/bin/sh\nexit 99\n",
        );
        hosts.processes = Mutex::new(processes::Probe::fixed(Some(HashMap::from([(id, 1)]))));
        let connected = hosts.action("connect", &json!({"id":id})).unwrap();
        assert_eq!(connected["ok"], true, "{id}: {connected}");
        assert_eq!(connected["host"]["reload"]["state"], "required", "{id}");
        assert_eq!(connected["host"]["reload"]["reason"], "host_running");
        assert!(connected["message"].as_str().unwrap().contains("重启"));
        let changed = hosts.settings[id]["reload_changed"].clone();
        hosts.refresh();
        assert_eq!(hosts.settings[id]["reload_changed"], changed);
        assert_eq!(hosts.state(&h)["reload"]["state"], "required");
        // The old process reconnected its MCP after the change, so it runs the new entry; an old
        // relay still running beside it, unreconnected, keeps the reload.
        let at = changed["at_ms"].as_u64().unwrap();
        let receipt = |started: u64| {
            json!({"version":1,"host":id,"started_ms":started,"runtime_version":"0.22.0",
                "runtime_tools_hash":"a".repeat(64),"host_tools_hash":"a".repeat(64)})
            .to_string()
        };
        let connections = hosts.context.home.join(".agentnave/connections");
        let (new, old) = (connections.join("new.json"), connections.join("old.json"));
        save(&new, &receipt(at + 1));
        assert_eq!(hosts.state(&h)["reload"]["state"], "current", "{id}");
        save(&old, &receipt(at));
        assert_eq!(hosts.state(&h)["reload"]["state"], "required", "{id}");
        fs::remove_file(&old).unwrap();
        fs::remove_file(&new).unwrap();
        assert_eq!(hosts.state(&h)["reload"]["reason"], "host_running");
        let repeated = hosts.action("connect", &json!({"id":id})).unwrap();
        assert!(!repeated["message"].as_str().unwrap().contains("后生效"));
        hosts.processes = Mutex::new(processes::Probe::fixed(None));
        assert_eq!(hosts.state(&h)["reload"]["state"], "unverified");
        hosts.processes = Mutex::new(processes::Probe::fixed(Some(HashMap::new())));
        assert_eq!(hosts.state(&h)["reload"]["state"], "idle");
        let after_change = changed["at_ms"].as_u64().unwrap() / 1000 + 1;
        hosts.processes = Mutex::new(processes::Probe::fixed(Some(HashMap::from([(
            id,
            after_change,
        )]))));
        assert_eq!(hosts.state(&h)["reload"]["state"], "unverified");
        let dir = hosts.context.home.join(".agentnave/connections");
        save(
            &dir.join(format!("{id}.json")),
            &json!({
                "version":1,"host":id,"started_ms":(after_change + 1) * 1000,
                "runtime_tools_hash":"a".repeat(64),"host_tools_hash":"a".repeat(64),
                "runtime_version":"0.22.0"
            })
            .to_string(),
        );
        assert_eq!(hosts.state(&h)["reload"]["state"], "current");
        // The proof outlives the connection while the host stays open.
        hosts.remember_reloads();
        fs::remove_file(dir.join(format!("{id}.json"))).unwrap();
        assert_eq!(hosts.state(&h)["reload"]["state"], "idle");
    }
}

#[test]
fn reload_confirmation_is_per_host_persistent_and_invalidated_by_changes() {
    let (_temp, mut hosts) = fixture();
    for id in ["codex", "pi"] {
        let h = host(&hosts, id);
        executable_file(
            &hosts.context.search[0].join(h.binary),
            "#!/bin/sh\nexit 99\n",
        );
        assert_eq!(hosts.state(&h)["reload"]["state"], "not_connected");
        assert_eq!(
            hosts.action("connect", &json!({"id":id})).unwrap()["ok"],
            true
        );
    }
    // Without a live connection nothing holds the old configuration: the next one loads it.
    let h = host(&hosts, "codex");
    assert_eq!(hosts.state(&h)["reload"]["state"], "idle");
    // A relay that reports no interface, live since before the change, needs a manual reload.
    let dir = hosts.context.home.join(".agentnave/connections");
    for id in ["codex", "pi"] {
        save(
            &dir.join(format!("{id}.json")),
            &json!({"version":1,"host":id,"started_ms":1,"runtime_version":"0.22.0"}).to_string(),
        );
    }
    let pending = hosts.state(&h)["reload"].clone();
    assert_eq!(pending["state"], "required");
    // A relay swapping to a new install pauses its receipt; only a longer silence clears it.
    let age = |seconds: u64| {
        fs::File::options()
            .write(true)
            .open(dir.join("codex.json"))
            .unwrap()
            .set_modified(SystemTime::now() - std::time::Duration::from_secs(seconds))
            .unwrap();
    };
    age(100);
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    age(200);
    assert_eq!(hosts.state(&h)["reload"]["state"], "idle");
    age(0);
    hosts
        .action(
            "confirm-reload",
            &json!({"id":"codex","token":pending["token"]}),
        )
        .unwrap();
    assert_eq!(hosts.state(&h)["reload"]["state"], "confirmed");
    assert_eq!(
        hosts.state(&host(&hosts, "pi"))["reload"]["state"],
        "required"
    );

    let shell = hosts.shell.clone();
    let tools = hosts.tools.clone();
    hosts = Hosts::from_probe(hosts.context, shell, tools);
    assert_eq!(hosts.state(&h)["reload"]["state"], "confirmed");
    let preferences = fs::read(hosts.context.app.join("hosts.json")).unwrap();
    hosts.snapshot();
    assert_eq!(
        fs::read(hosts.context.app.join("hosts.json")).unwrap(),
        preferences
    );

    // Even unchanged tools/config require a reconnect after the installed version changes.
    let site = hosts
        .tool_dirs()
        .unwrap()
        .tools
        .join("agentnave/lib/python3.12/site-packages");
    fs::rename(
        site.join("agentnave-0.22.0.dist-info"),
        site.join("agentnave-0.23.0.dist-info"),
    )
    .unwrap();
    let next = hosts.state(&h)["reload"].clone();
    assert_eq!(next["state"], "required");
    hosts
        .action(
            "confirm-reload",
            &json!({"id":"codex","token":next["token"]}),
        )
        .unwrap();

    // An unrelated preference does not affect activation; the MCP entry does.
    let raw = fs::read_to_string(&h.config).unwrap();
    save(&h.config, &format!("{raw}\n[unrelated]\nflag = true\n"));
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    let before = h.read().unwrap();
    let mut entry = before.entry.clone().unwrap();
    entry["args"] = json!(["changed"]);
    hosts.write(&h, &before, Some(&entry)).unwrap();
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    assert!(
        hosts
            .action(
                "confirm-reload",
                &json!({"id":"codex","token":pending["token"]})
            )
            .is_err()
    );
    let token = hosts.state(&h)["reload"]["token"].clone();
    hosts
        .action("confirm-reload", &json!({"id":"codex","token":token}))
        .unwrap();
    assert_eq!(
        hosts.action("remove", &json!({"id":"codex"})).unwrap()["ok"],
        true
    );
    assert_eq!(hosts.state(&h)["reload"]["state"], "not_connected");
    assert_eq!(
        hosts.action("connect", &json!({"id":"codex"})).unwrap()["ok"],
        true
    );
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    let token = hosts.state(&h)["reload"]["token"].clone();
    hosts
        .action("confirm-reload", &json!({"id":"codex","token":token}))
        .unwrap();
    save(
        &h.skill.as_ref().unwrap().join("SKILL.md"),
        "externally changed",
    );
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
}

#[test]
fn connection_receipts_confirm_interfaces_and_fresh_sessions_without_hiding_stale_peers() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "codex");
    executable_file(
        &hosts.context.search[0].join(h.binary),
        "#!/bin/sh\nexit 99\n",
    );
    hosts.action("connect", &json!({"id":"codex"})).unwrap();
    let dir = hosts.context.home.join(".agentnave/connections");
    let since = hosts.settings["codex"]["reload_changed"]["at_ms"]
        .as_u64()
        .unwrap();
    let mut receipt = json!({"version":1,"host":"codex","started_ms":since+1,"runtime_version":"0.22.0","runtime_tools_hash":"a".repeat(64),"host_tools_hash":"a".repeat(64)});
    save(&dir.join("new.json"), &receipt.to_string());
    // A session started after the Skill was installed has loaded it.
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    // Unless an older one is only paused while its relay swaps installs.
    let mut paused = receipt.clone();
    paused["started_ms"] = json!(1);
    save(&dir.join("paused.json"), &paused.to_string());
    fs::File::options()
        .write(true)
        .open(dir.join("paused.json"))
        .unwrap()
        .set_modified(SystemTime::now() - std::time::Duration::from_secs(100))
        .unwrap();
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    fs::remove_file(dir.join("paused.json")).unwrap();
    let before = h.read().unwrap();
    let mut entry = before.entry.clone().unwrap();
    entry["args"] = json!(["first-config-change"]);
    hosts.write(&h, &before, Some(&entry)).unwrap();
    hosts.refresh_probed();
    receipt["started_ms"] = json!(
        hosts.settings["codex"]["reload_changed"]["at_ms"]
            .as_u64()
            .unwrap()
            + 1
    );
    save(&dir.join("new.json"), &receipt.to_string());
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    receipt["host_tools_hash"] = json!("b".repeat(64));
    save(&dir.join("old.json"), &receipt.to_string());
    assert_eq!(hosts.state(&h)["reload"]["reason"], "tools");
    let token = hosts.state(&h)["reload"]["token"].clone();
    hosts
        .action("confirm-reload", &json!({"id":"codex","token":token}))
        .unwrap();
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    fs::remove_file(dir.join("old.json")).unwrap();
    receipt["host_tools_hash"] = json!("a".repeat(64));
    receipt["runtime_version"] = json!("0.21.0");
    save(&dir.join("new.json"), &receipt.to_string());
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    assert_eq!(hosts.state(&h)["reload"]["reason"], "stale");
    let tools = hosts.context.home.join(".local/share/uv/tools");
    let site = tools.join("agentnave/lib/python3.12/site-packages");
    fs::rename(
        site.join("agentnave-0.22.0.dist-info"),
        site.join("agentnave-0.22.0+tnew.dist-info"),
    )
    .unwrap();
    receipt["runtime_version"] = json!("0.22.0+told");
    save(&dir.join("new.json"), &receipt.to_string());
    assert_eq!(hosts.state(&h)["reload"]["reason"], "stale");
    // A relay that switches versions by itself only needs the user once that has failed.
    receipt["follows_active"] = json!(true);
    save(&dir.join("new.json"), &receipt.to_string());
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    receipt["update_failed"] = json!(true);
    save(&dir.join("new.json"), &receipt.to_string());
    assert_eq!(hosts.state(&h)["reload"]["reason"], "stale");
    let record = receipt.as_object_mut().unwrap();
    record.remove("follows_active");
    record.remove("update_failed");
    receipt["runtime_version"] = json!("0.22.0+tnew");
    save(&dir.join("new.json"), &receipt.to_string());
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    fs::rename(
        site.join("agentnave-0.22.0+tnew.dist-info"),
        site.join("agentnave-0.22.0.dist-info"),
    )
    .unwrap();
    let started = receipt["started_ms"].clone();
    // Missing versions are behind regardless of start time or tool-delivery evidence.
    for start in [json!(1), json!(u64::MAX), Value::Null] {
        receipt["runtime_version"] = Value::Null;
        receipt["started_ms"] = start;
        receipt["runtime_tools_hash"] = Value::Null;
        save(&dir.join("new.json"), &receipt.to_string());
        assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    }
    receipt["runtime_tools_hash"] = json!("a".repeat(64));
    receipt["started_ms"] = started;
    receipt["runtime_version"] = json!("0.22.0");
    save(&dir.join("new.json"), &receipt.to_string());
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");

    // Agents read the Skill from disk on use; no part of it, front matter included, needs a
    // reload.
    let skill = h.skill.as_ref().unwrap().join("SKILL.md");
    let text = fs::read_to_string(&skill).unwrap();
    save(&skill, &format!("{text}\nchanged instructions\n"));
    hosts.refresh_probed();
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    save(
        &skill,
        &text.replacen("description:", "description: changed", 1),
    );
    hosts.refresh_probed();
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    // The session from before a config change is stale; a new one started after it clears the
    // reload without a manual confirmation.
    let before = h.read().unwrap();
    let mut entry = before.entry.clone().unwrap();
    entry["args"] = json!(["changed"]);
    hosts.write(&h, &before, Some(&entry)).unwrap();
    hosts.refresh_probed();
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    receipt["started_ms"] = json!(
        hosts.settings["codex"]["reload_changed"]["at_ms"]
            .as_u64()
            .unwrap()
            + 1
    );
    save(&dir.join("new.json"), &receipt.to_string());
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    let token = hosts.state(&h)["reload"]["token"].clone();
    hosts
        .action("confirm-reload", &json!({"id":"codex","token":token}))
        .unwrap();
    let alternate = hosts.context.home.join("alternate-codex");
    fs::rename(h.config.parent().unwrap(), &alternate).unwrap();
    hosts
        .action("root", &json!({"id":"codex","path":alternate}))
        .unwrap();
    let h = host(&hosts, "codex");
    receipt["started_ms"] = json!(
        hosts.settings["codex"]["reload_changed"]["at_ms"]
            .as_u64()
            .unwrap()
            + 1
    );
    save(&dir.join("new.json"), &receipt.to_string());
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    fs::write(dir.join("new.json"), "invalid").unwrap();
    // Records from older token formats, including a pending Skill change, are ignored.
    hosts.settings["codex"] = json!({
        "reload_confirmed":{"token":"legacy-version-fingerprint","at":"old"},
        "reload_observed":{"token":"whole-skill-tree","skill":{}},
        "reload_changed":{"v":2,"token":"whole-skill-tree","at_ms":0,"skill":true},
    });
    assert_eq!(hosts.state(&h)["reload"]["state"], "idle");
    save(&dir.join("new.json"), &receipt.to_string());
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    let file = fs::OpenOptions::new()
        .write(true)
        .open(dir.join("new.json"))
        .unwrap();
    file.set_times(fs::FileTimes::new().set_modified(UNIX_EPOCH))
        .unwrap();
    assert_eq!(hosts.state(&h)["reload"]["state"], "idle");
}

#[test]
fn lingering_receipts_started_after_a_change_do_not_block_auto_confirmation() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "codex");
    executable_file(
        &hosts.context.search[0].join(h.binary),
        "#!/bin/sh\nexit 99\n",
    );
    hosts.action("connect", &json!({"id":"codex"})).unwrap();
    let dir = hosts.context.home.join(".agentnave/connections");
    let since = hosts.settings["codex"]["reload_changed"]["at_ms"]
        .as_u64()
        .unwrap();
    let receipt = |started: Value| {
        json!({"version":1,"host":"codex","started_ms":started,"runtime_version":"0.22.0",
            "runtime_tools_hash":"a".repeat(64),"host_tools_hash":"a".repeat(64)})
    };
    let pause = |name: &str| {
        fs::File::options()
            .write(true)
            .open(dir.join(name))
            .unwrap()
            .set_modified(SystemTime::now() - std::time::Duration::from_secs(100))
            .unwrap();
    };
    save(
        &dir.join("live.json"),
        &receipt(json!(since + 1)).to_string(),
    );
    // A relay that swapped to the new install may pause its receipt after the change; it still
    // proves the current entry loaded.
    save(
        &dir.join("swapped.json"),
        &receipt(json!(since + 2)).to_string(),
    );
    pause("swapped.json");
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    // A paused receipt started before the change, or at an unknown time, still blocks it.
    save(&dir.join("old.json"), &receipt(json!(1)).to_string());
    pause("old.json");
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    fs::remove_file(dir.join("old.json")).unwrap();
    save(&dir.join("unknown.json"), &receipt(Value::Null).to_string());
    pause("unknown.json");
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    fs::remove_file(dir.join("unknown.json")).unwrap();
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    // remember_reloads keeps that proof once the connections close.
    let token = hosts.state(&h)["reload"]["token"].clone();
    hosts.remember_reloads();
    let shell = hosts.shell.clone();
    let tools = hosts.tools.clone();
    hosts = Hosts::from_probe(hosts.context, shell, tools);
    assert_eq!(hosts.settings["codex"]["reload_confirmed"]["token"], token);
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    fs::remove_file(dir.join("live.json")).unwrap();
    fs::remove_file(dir.join("swapped.json")).unwrap();
    assert_eq!(hosts.state(&h)["reload"]["state"], "idle");
    // A proof of the entry seen now survives; one of another entry is void, so coming back to
    // that entry later needs a new one.
    hosts.settings["codex"]["reload_observed"]["token"] = json!("other");
    let mut settings = hosts.settings.clone();
    hosts.note_reload_change(&h, &Value::Null, &mut settings);
    assert_eq!(settings["codex"]["reload_confirmed"]["token"], token);
    hosts.settings["codex"]["reload_confirmed"]["token"] = json!("other");
    let mut settings = hosts.settings.clone();
    hosts.note_reload_change(&h, &Value::Null, &mut settings);
    assert!(settings["codex"].get("reload_confirmed").is_none());
}

#[test]
fn ended_receipts_confirm_short_connections_without_hiding_old_ones() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "codex");
    executable_file(
        &hosts.context.search[0].join(h.binary),
        "#!/bin/sh\nexit 99\n",
    );
    hosts.action("connect", &json!({"id":"codex"})).unwrap();
    // The host may be open, but nothing shows it loaded the change.
    hosts.processes = Mutex::new(processes::Probe::fixed(None));
    assert_eq!(hosts.state(&h)["reload"]["state"], "unverified");
    let dir = hosts.context.home.join(".agentnave/connections");
    let since = hosts.settings["codex"]["reload_changed"]["at_ms"]
        .as_u64()
        .unwrap();
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_millis() as u64;
    let ended = json!({"version":1,"host":"codex","started_ms":since + 1,"ended_ms":now,
        "runtime_version":"0.22.0","runtime_tools_hash":"a".repeat(64),"host_tools_hash":"a".repeat(64)});
    let aged = |name: &str, seconds: u64| {
        fs::File::options()
            .write(true)
            .open(dir.join(name))
            .unwrap()
            .set_modified(SystemTime::now() - std::time::Duration::from_secs(seconds))
            .unwrap();
    };
    // A probe that loaded the tools and closed between two polls still proves the reload, and
    // is not a running connection.
    save(&dir.join("ended.json"), &ended.to_string());
    aged("ended.json", 1800);
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    assert_eq!(hosts.state(&h)["reload"]["connections"], 0);
    // Not while an old connection still runs, live or paused, or a live one lacks the tools.
    let old = json!({"version":1,"host":"codex","started_ms":1,"runtime_version":"0.22.0",
        "runtime_tools_hash":"a".repeat(64),"host_tools_hash":"a".repeat(64)});
    save(&dir.join("old.json"), &old.to_string());
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    aged("old.json", 100);
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    let mut mismatch = old.clone();
    mismatch["started_ms"] = json!(since + 1);
    mismatch["host_tools_hash"] = json!("b".repeat(64));
    save(&dir.join("old.json"), &mismatch.to_string());
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    fs::remove_file(dir.join("old.json")).unwrap();
    // Nor is an expired, early, unknown, impossible, mismatched or outdated one any proof.
    aged("ended.json", 7200);
    assert_eq!(hosts.state(&h)["reload"]["state"], "unverified");
    for (key, value) in [
        ("started_ms", json!(since)),
        ("started_ms", Value::Null),
        ("ended_ms", json!(since)),
        ("ended_ms", json!(now + 60_000)),
        ("host_tools_hash", json!("b".repeat(64))),
        ("runtime_version", json!("0.21.0")),
    ] {
        let mut bad = ended.clone();
        bad[key] = value;
        save(&dir.join("ended.json"), &bad.to_string());
        assert_eq!(hosts.state(&h)["reload"]["state"], "unverified", "{key}");
    }
    // remember_reloads keeps the proof after the receipt is pruned.
    save(&dir.join("ended.json"), &ended.to_string());
    let token = hosts.state(&h)["reload"]["token"].clone();
    hosts.remember_reloads();
    let shell = hosts.shell.clone();
    let tools = hosts.tools.clone();
    hosts = Hosts::from_probe(hosts.context, shell, tools);
    assert_eq!(hosts.settings["codex"]["reload_confirmed"]["token"], token);
    fs::remove_file(dir.join("ended.json")).unwrap();
    assert_eq!(hosts.state(&h)["reload"]["state"], "idle");
}

#[test]
fn exited_receipt_processes_do_not_delay_reload_confirmation() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "codex");
    executable_file(&hosts.context.search[0].join(h.binary), "cli");
    hosts.action("connect", &json!({"id":"codex"})).unwrap();
    let dir = hosts.context.home.join(".agentnave/connections");
    let since = hosts.settings["codex"]["reload_changed"]["at_ms"]
        .as_u64()
        .unwrap()
        .saturating_sub(1000);
    hosts.settings["codex"]["reload_changed"]["at_ms"] = json!(since);
    let receipt = |start| {
        json!({"version":1,"host":"codex","started_ms":start,
            "runtime_version":"0.22.0","runtime_tools_hash":"a".repeat(64),
            "host_tools_hash":"a".repeat(64)})
    };
    save(&dir.join("new.json"), &receipt(since + 1).to_string());
    let old = dir.join("17-0123456789abcdef0123456789abcdef.json");
    save(&old, &receipt(1000).to_string());
    // A dead relay must not block either while its receipt is fresh or while it lingers.
    hosts.processes =
        Mutex::new(processes::Probe::fixed(None).with_receipt_processes(Some(HashMap::new())));
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    fs::File::options()
        .write(true)
        .open(&old)
        .unwrap()
        .set_modified(SystemTime::now() - std::time::Duration::from_secs(100))
        .unwrap();
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    assert!(old.exists(), "observation must not delete a receipt");
    // A live old relay or an unavailable process observation still blocks confirmation.
    hosts.processes = Mutex::new(
        processes::Probe::fixed(None).with_receipt_processes(Some(HashMap::from([(17, 1)]))),
    );
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    hosts.processes = Mutex::new(processes::Probe::fixed(None));
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    // An ended successful connection also confirms once the dead old relay is excluded.
    let mut ended = receipt(since + 1);
    ended["ended_ms"] = json!(since + 1);
    save(&dir.join("new.json"), &ended.to_string());
    hosts.processes =
        Mutex::new(processes::Probe::fixed(None).with_receipt_processes(Some(HashMap::new())));
    assert_eq!(hosts.state(&h)["reload"]["state"], "current");
    let unrecognized = dir.join("17-unrecognized.json");
    fs::rename(&old, &unrecognized).unwrap();
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
    fs::rename(&unrecognized, &old).unwrap();
    hosts.remember_reloads();
    assert_eq!(
        hosts.settings["codex"]["reload_confirmed"]["token"],
        hosts.settings["codex"]["reload_changed"]["token"]
    );
}

#[test]
fn missing_commands_are_repaired_across_formats_without_changing_host_policy() {
    for id in IDS {
        let (_temp, mut hosts) = fixture();
        let h = host(&hosts, id);
        executable_file(
            &hosts.context.search[0].join(h.binary),
            "#!/bin/sh\nexit 99\n",
        );
        save(&h.config, &seed(&h));
        assert_eq!(
            hosts.action("connect", &json!({"id":id})).unwrap()["ok"],
            true
        );
        let before = h.read().unwrap();
        let mut entry = before.entry.clone().unwrap();
        let old = hosts
            .context
            .home
            .join(".local/bin")
            .join(if cfg!(windows) {
                "agentnave-mcp.exe"
            } else {
                "agentnave-mcp"
            });
        h.set_command(&mut entry, &old);
        assert!(!hosts.own_launcher(h.command(&entry).unwrap()));
        assert_eq!(hosts.command_state(&h, &entry), "missing");
        let env_key = h.env_key();
        if h.boss != "opencode" {
            entry["args"] = json!(["--keep"]);
        }
        entry[env_key]["CUSTOM"] = json!("preserve");
        // The manual setup excluded the host's own CLI; only the other providers stay.
        let own = crate::providers::own_provider(h.boss).to_uppercase();
        let other = if own == "PI" { "zcode" } else { "pi" };
        entry[env_key]["AGENTNAVE_EXCLUDED_PROVIDERS"] = json!(format!(" {own} ,{other}"));
        // A connection made before rows were named lacks the row; refreshing adds it back.
        entry[env_key]
            .as_object_mut()
            .unwrap()
            .remove("AGENTNAVE_HOST_APP");
        entry["disabled"] = json!(true);
        entry["allowedTools"] = json!(["wait_agent"]);
        save(&h.config, &before.render(Some(&entry)).unwrap());
        assert_eq!(hosts.state(&h)["has_host_env"], false, "{id}");
        let mut expected = entry;
        expected[env_key]["AGENTNAVE_HOST_APP"] = json!(id);
        expected[env_key]["AGENTNAVE_EXCLUDED_PROVIDERS"] = json!(other);
        h.set_command(&mut expected, &hosts.launcher().unwrap());
        hosts.refresh();
        let after = h.read().unwrap();
        assert_eq!(after.entry, Some(expected.clone()), "{id}");
        assert_eq!(after.rest, before.rest, "{id}");
        let bytes = fs::read(&h.config).unwrap();
        let backups = backup_paths(&hosts.context.app, CONFIG_BACKUP).len();
        hosts.refresh();
        assert_eq!(fs::read(&h.config).unwrap(), bytes);
        assert_eq!(
            backup_paths(&hosts.context.app, CONFIG_BACKUP).len(),
            backups
        );
        // A fully taken-over entry whose only leftover is the self-exclusion is still repaired.
        let mut leftover = expected.clone();
        leftover[env_key]["AGENTNAVE_EXCLUDED_PROVIDERS"] = json!(own.to_lowercase());
        save(&h.config, &after.render(Some(&leftover)).unwrap());
        hosts.refresh();
        expected[env_key]
            .as_object_mut()
            .unwrap()
            .remove("AGENTNAVE_EXCLUDED_PROVIDERS");
        assert_eq!(h.read().unwrap().entry, Some(expected), "{id}");
        assert_eq!(
            backup_paths(&hosts.context.app, CONFIG_BACKUP).len(),
            backups + 1,
            "{id}"
        );
    }
}

#[test]
fn optimistic_conflicts_rebase_then_stop_and_conditional_rollback_preserves_new_writes() {
    use transaction::{Phase, Target, edit_observed, rollback_if_ours};
    let (_temp, hosts) = fixture();
    let h = host(&hosts, "workbuddy");
    save(&h.config, r#"{"counter":0}"#);
    let mut times = 0;
    let target = || Target {
        path: &h.config,
        home: &hosts.context.home,
        app: &hosts.context.app,
        id: h.id,
        format: h.format,
        key: h.key,
    };
    let result = edit_observed(
        target(),
        |entry| {
            *entry = Some(json!({"command":"/x"}));
            Ok(())
        },
        |phase, path| {
            if matches!(phase, Phase::Prepared) {
                times += 1;
                save(path, &json!({"counter":times}).to_string());
            }
        },
    );
    assert!(result.unwrap_err().starts_with("conflict:"));
    assert_eq!(times, 3);
    assert_eq!(
        serde_json::from_slice::<Value>(&fs::read(&h.config).unwrap()).unwrap()["counter"],
        3
    );
    let result = edit_observed(
        target(),
        |entry| {
            *entry = Some(json!({"command":"/x"}));
            Ok(())
        },
        |phase, path| {
            if matches!(phase, Phase::Written) {
                save(path, r#"{"external":"new"}"#);
            }
        },
    );
    assert!(result.unwrap_err().starts_with("conflict:"));
    assert!(rollback_if_ours(&h.config, &hosts.context.home, b"ours", Some(b"old")).is_err());
    assert_eq!(
        fs::read_to_string(&h.config).unwrap(),
        r#"{"external":"new"}"#
    );
    save(&h.config, "ours");
    rollback_if_ours(&h.config, &hosts.context.home, b"ours", Some(b"old")).unwrap();
    assert_eq!(fs::read_to_string(&h.config).unwrap(), "old");
}

#[test]
fn roots_follow_user_env_shell_default_and_persist_first_seen_only_on_actions() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "pi");
    executable_file(&hosts.context.search[0].join("pi"), "#!/bin/sh\nexit 99\n");
    assert_eq!(h.root.source, "default");
    assert!(!hosts.context.app.exists());
    let shellroot = hosts.context.home.join("from-shell");
    hosts.shell = Some(Ok(BTreeMap::from([(
        "PI_CODING_AGENT_DIR".into(),
        shellroot.display().to_string(),
    )])));
    assert_eq!(host(&hosts, "pi").root.source, "shell");
    let envroot = hosts.context.home.join("from-env");
    hosts
        .context
        .env
        .insert("PI_CODING_AGENT_DIR".into(), envroot.display().to_string());
    assert_eq!(host(&hosts, "pi").root.path, envroot);
    let userroot = hosts.context.home.join("from-user");
    let result = hosts
        .action("root", &json!({"id":"pi","path":userroot}))
        .unwrap();
    assert_eq!(result["host"]["root"]["source"], "user");
    hosts.refresh();
    let path = hosts.context.app.join("hosts.json");
    let saved: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    assert!(saved["pi"]["first_seen"].as_str().unwrap().ends_with('Z'));
    let restart = Hosts::new(Context {
        home: hosts.context.home.clone(),
        app: hosts.context.app.clone(),
        data: hosts.context.data.clone(),
        project: hosts.context.project.clone(),
        env: hosts.context.env.clone(),
        search: hosts.context.search.clone(),
        applications: hosts.context.applications.clone(),
    });
    assert_eq!(host(&restart, "pi").root.source, "user");
    hosts
        .action("root", &json!({"id":"pi","path":null}))
        .unwrap();
    assert_eq!(host(&hosts, "pi").root.source, "env");
    assert!(
        hosts
            .action("root", &json!({"id":"pi","path":"relative"}))
            .is_err()
    );
}

#[test]
#[cfg(windows)]
fn windows_has_no_login_shell_and_finds_uv_tools_under_appdata() {
    let (_temp, mut hosts) = fixture();
    hosts.context.env.remove("SHELL");
    let appdata = hosts.context.home.join("Roaming");
    hosts
        .context
        .env
        .insert("APPDATA".into(), appdata.display().to_string());
    let (shell, dirs) = probe_tools(&hosts.context);
    assert_eq!(shell, Ok(BTreeMap::new()));
    assert_eq!(dirs.tools, appdata.join("uv").join("tools"));
    fs::create_dir_all(appdata.join("uv").join("data")).unwrap();
    let (_, dirs) = probe_tools(&hosts.context);
    assert_eq!(dirs.tools, appdata.join("uv").join("data").join("tools"));
}

#[test]
#[cfg(unix)]
fn shell_probe_is_whitelisted_cached_and_failed_probe_blocks_only_automatic_writes() {
    let (_temp, mut hosts) = fixture();
    let script = hosts.context.home.join("fake-shell");
    let root = hosts.context.home.join("shell-root");
    let marker = hosts.context.home.join("executed");
    let mut output = String::from("#!/bin/sh\n");
    for name in roots::VARIABLES {
        let value = if *name == "CODEX_HOME" {
            root.to_str().unwrap()
        } else if *name == "GROK_HOME" {
            "relative-path"
        } else {
            ""
        };
        output.push_str(&format!("printf '{name}\\0{value}\\0'\n"));
    }
    output.push_str("printf 'HTTPS_PROXY\\0http://127.0.0.1:7890\\0'\n");
    output.push_str(&format!(
        "printf 'BAD\\0$(touch {})\\0'\n",
        marker.display()
    ));
    executable_file(&script, &output);
    hosts
        .context
        .env
        .insert("SHELL".into(), script.display().to_string());
    let values = roots::probe(&hosts.context).unwrap();
    assert_eq!(values.len(), 2);
    assert_eq!(values["CODEX_HOME"], root.to_str().unwrap());
    assert_eq!(values["HTTPS_PROXY"], "http://127.0.0.1:7890");
    assert!(!marker.exists());
    executable_file(&script, "#!/bin/sh\nexit 0\n");
    assert!(roots::probe(&hosts.context).is_err());
    executable_file(&script, "#!/bin/sh\nexit 1\n");
    let h = host(&hosts, "workbuddy");
    executable_file(
        &hosts.context.search[0].join(h.binary),
        "#!/bin/sh\nexit 99\n",
    );
    save(
        &h.config,
        &json!({"mcpServers":{"agentnave":{"command":hosts.launcher()}}}).to_string(),
    );
    let before = fs::read(&h.config).unwrap();
    hosts.refresh();
    assert_eq!(fs::read(&h.config).unwrap(), before);
    assert_eq!(
        hosts.state(&host(&hosts, "workbuddy"))["attention"]["code"],
        "root_unconfirmed"
    );
    hosts.context.env.insert(
        "CODEBUDDY_CONFIG_DIR".into(),
        h.root.path.display().to_string(),
    );
    hosts.refresh();
    assert_eq!(fs::read(&h.config).unwrap(), before);
    assert_eq!(
        hosts.state(&host(&hosts, "workbuddy"))["attention"]["code"],
        "root_unconfirmed"
    );
    assert_eq!(
        hosts.action("connect", &json!({"id":"workbuddy"})).unwrap()["ok"],
        true
    );
    assert!(!marker.exists());
}

#[test]
fn optional_skill_switch_installs_when_on_and_removes_any_copy_when_off() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "pi");
    let review = h.optional("agn-review").unwrap();
    let state = |hosts: &Hosts| skill::state(&review, &hosts.context.home, skill::OPTIONAL[0].1);
    let switch = |enabled: bool| json!({"id":"pi","skill":"agn-review","enabled":enabled});
    executable_file(&hosts.context.search[0].join("pi"), "#!/bin/sh\nexit 99\n");
    save(
        &h.config,
        &json!({"mcpServers":{"agentnave":{
            "command":hosts.launcher(),
            "env":{"AGENTNAVE_HOST":"pi"}
        }}})
        .to_string(),
    );
    hosts.refresh();
    assert_eq!(state(&hosts)["state"], "missing");
    assert_eq!(hosts.state(&h)["skills"]["agn-review"]["enabled"], false);

    let on = hosts.action("skill", &switch(true)).unwrap();
    assert_eq!(on["ok"], true);
    assert_eq!(state(&hosts)["state"], "app");
    assert_eq!(on["host"]["skills"]["agn-review"]["enabled"], true);
    for (rel, _) in skill::OPTIONAL[0].1 {
        assert!(review.join(rel).is_file(), "missing embedded file {rel}");
    }

    hosts.action("skill", &switch(false)).unwrap();
    assert_eq!(state(&hosts)["state"], "missing");

    save(&review.join("SKILL.md"), "mine");
    assert_eq!(state(&hosts)["state"], "external");
    let off = hosts.action("skill", &switch(false)).unwrap();
    assert_eq!(off["ok"], true);
    assert_eq!(state(&hosts)["state"], "missing");
    save(&review.join("SKILL.md"), "mine");
    hosts.action("skill", &switch(true)).unwrap();
    assert_eq!(state(&hosts)["state"], "app");
    let unknown = hosts
        .action("skill", &json!({"id":"pi","skill":"nope","enabled":true}))
        .unwrap();
    assert_eq!(unknown["ok"], false);

    let catalog = skill_catalog();
    assert_eq!(catalog["skills"][0]["name"], "agn-review");
    assert!(
        catalog["skills"][0]["description"]
            .as_str()
            .unwrap()
            .contains("评审")
    );
}

#[test]
fn review_skill_update_waits_while_service_is_behind() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "pi");
    let review = h.optional("agn-review").unwrap();
    executable_file(&hosts.context.search[0].join("pi"), "#!/bin/sh\nexit 99\n");
    save(
        &h.config,
        &json!({"mcpServers":{"agentnave":{
            "command":hosts.launcher(),
            "env":{"AGENTNAVE_HOST":"pi"}
        }}})
        .to_string(),
    );
    // Install the skill explicitly first (user toggle is unaffected by service_behind),
    // then downgrade its version marker to simulate an older app-managed copy on disk.
    let on = hosts
        .action(
            "skill",
            &json!({"id":"pi","skill":"agn-review","enabled":true}),
        )
        .unwrap();
    assert_eq!(on["ok"], true);
    save(&review.join(".agentnave-app"), "0.1.0\n");
    let manifest_path = review.join(".agentnave-app-manifest.json");
    let mut manifest: Value = serde_json::from_slice(&fs::read(&manifest_path).unwrap()).unwrap();
    manifest["version"] = json!("0.1.0");
    save(&manifest_path, &manifest.to_string());
    let state = |hosts: &Hosts| skill::state(&review, &hosts.context.home, skill::OPTIONAL[0].1);
    assert_eq!(state(&hosts)["state"], "app");
    assert_eq!(state(&hosts)["version"], "0.1.0");

    assert!(hosts.service_behind());
    hosts.refresh();
    assert_eq!(
        state(&hosts)["version"],
        "0.1.0",
        "auto refresh must defer overwriting outdated agn-review while service is behind"
    );

    // Once the service catches up, refresh updates the outdated copy.
    let site = hosts
        .context
        .home
        .join(".local/share/uv/tools/agentnave/lib/python3.12/site-packages");
    fs::remove_dir_all(site.join("agentnave-0.22.0.dist-info")).unwrap();
    save(
        &site.join(format!("agentnave-{VERSION}.dist-info/entry_points.txt")),
        "[console_scripts]\nagentnave-mcp = agentnave.relay:main\n",
    );
    assert!(!hosts.service_behind());
    hosts.refresh();
    assert_eq!(state(&hosts)["version"], VERSION);
}

#[test]
fn optional_skill_off_keeps_a_copy_another_host_shares_and_wants() {
    let (temp, mut hosts) = fixture();
    let shared = temp.path().canonicalize().unwrap().join("buddy");
    hosts
        .context
        .env
        .insert("CODEBUDDY_CONFIG_DIR".into(), shared.display().to_string());
    hosts
        .context
        .env
        .insert("WORKBUDDY_CONFIG_DIR".into(), shared.display().to_string());
    let path = host(&hosts, "codebuddy").optional("agn-review").unwrap();
    assert_eq!(
        host(&hosts, "workbuddy").optional("agn-review"),
        Some(path.clone())
    );
    let switch = |id: &str, enabled: bool| json!({"id":id,"skill":"agn-review","enabled":enabled});
    hosts.action("skill", &switch("codebuddy", true)).unwrap();
    hosts.action("skill", &switch("workbuddy", true)).unwrap();
    let embedded = skill::OPTIONAL[0].1;
    skill::install(
        &path,
        &hosts.context.app,
        "codebuddy",
        &hosts.context.home,
        embedded,
    )
    .unwrap();

    let off = hosts.action("skill", &switch("workbuddy", false)).unwrap();
    assert!(off["message"].as_str().unwrap().contains("共用"));
    hosts.action("remove", &json!({"id":"workbuddy"})).unwrap();
    assert_eq!(
        skill::state(&path, &hosts.context.home, embedded)["state"],
        "app"
    );
    hosts.action("skill", &switch("codebuddy", false)).unwrap();
    assert_eq!(
        skill::state(&path, &hosts.context.home, embedded)["state"],
        "missing"
    );
}

#[test]
fn refresh_installs_missing_skill_only_for_managed_host_entry() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "pi");
    let path = h.skill.as_ref().unwrap();
    executable_file(&hosts.context.search[0].join("pi"), "#!/bin/sh\nexit 99\n");

    hosts.refresh();
    assert_eq!(
        skill::state(path, &hosts.context.home, skill::MANAGER)["state"],
        "missing"
    );

    save(
        &h.config,
        &json!({"mcpServers":{"agentnave":{
            "command":hosts.launcher(),
            "env":{"AGENTNAVE_HOST":"pi"}
        }}})
        .to_string(),
    );
    hosts.refresh();
    assert_eq!(
        skill::state(path, &hosts.context.home, skill::MANAGER)["state"],
        "app"
    );
    assert_eq!(
        skill::state(path, &hosts.context.home, skill::MANAGER)["version"],
        VERSION
    );
    assert_eq!(hosts.state(&h)["status"], "connected");
}

#[test]
fn refresh_adds_a_required_skill_to_a_host_connected_before_it_existed() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "pi");
    let (name, embedded) = skill::REQUIRED[0];
    let required = h.optional(name).unwrap();
    let state =
        |hosts: &Hosts| skill::state(&required, &hosts.context.home, embedded)["state"].clone();
    executable_file(&hosts.context.search[0].join("pi"), "#!/bin/sh\nexit 99\n");

    // The manager is an App copy but the host entry is not the App's, as after an update.
    skill::install(
        h.skill.as_ref().unwrap(),
        &hosts.context.app,
        "pi",
        &hosts.context.home,
        skill::MANAGER,
    )
    .unwrap();
    assert_eq!(state(&hosts), "missing");
    hosts.refresh();
    assert_eq!(state(&hosts), "app");
}

/// Puts an App copy of a Skill as the release before the rename left it at `path`.
fn former_copy(hosts: &Hosts, path: &Path, embedded: skill::Files) {
    skill::install(
        path,
        &hosts.context.app,
        "pi",
        &hosts.context.home,
        embedded,
    )
    .unwrap();
    save(&path.join(".agentnave-app"), "0.1.0");
    let manifest = path.join(".agentnave-app-manifest.json");
    let mut value: Value = serde_json::from_str(&fs::read_to_string(&manifest).unwrap()).unwrap();
    value["version"] = json!("0.1.0");
    save(&manifest, &value.to_string());
}

#[test]
fn skills_under_former_names_take_the_current_ones() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "pi");
    let at = |name: &str| h.optional(name).unwrap();
    executable_file(&hosts.context.search[0].join("pi"), "#!/bin/sh\nexit 99\n");
    save(&at("agentnave-handover").join("SKILL.md"), "former copy");
    save(&at("agentnave-review").join("SKILL.md"), "mine");
    save(&at("agentnave-score").join("SKILL.md"), "mine");
    // A host this App never connected keeps its folders as they are.
    hosts.refresh();
    assert!(at("agentnave-handover").is_dir());

    // An App copy is what tells a host was connected, under its former name too.
    former_copy(&hosts, &at("agentnave-manager"), skill::MANAGER);
    former_copy(&hosts, &at("agentnave-fleet"), skill::SWARM.1);
    hosts.refresh();
    for name in ["agn-manager", "agn-swarm", "agn-handoff"] {
        let copy = skill::state(&at(name), &hosts.context.home, &[]);
        assert_eq!(copy["version"], VERSION, "{name}");
    }
    for name in ["agentnave-manager", "agentnave-fleet", "agentnave-handover"] {
        assert!(!at(name).exists(), "{name}");
    }
    // Copies the user wrote stay where the App does not install its own over them.
    assert!(at("agentnave-review").is_dir() && !at("agn-review").exists());
    assert!(at("agentnave-score").is_dir());
    let kept = fs::read_dir(hosts.context.app.join("backups"))
        .unwrap()
        .filter_map(|entry| {
            fs::read(entry.unwrap().path().join("agentnave-handover/SKILL.md")).ok()
        })
        .any(|text| text == b"former copy");
    assert!(kept, "the former copy is kept in backups");
}

#[test]
fn former_copies_of_the_same_version_are_still_the_apps() {
    let (_temp, hosts) = fixture();
    let h = host(&hosts, "pi");
    let at = |name: &str| h.optional(name).unwrap();
    // An install of a merged commit keeps the version of the release before the rename.
    for (former, _, embedded) in skill::RENAMED {
        let (app, home) = (&hosts.context.app, &hosts.context.home);
        skill::install(&at(former), app, "pi", home, embedded).unwrap();
    }
    // An earlier refresh may have installed the current one beside it.
    let (app, home) = (&hosts.context.app, &hosts.context.home);
    skill::install(&at("agn-score"), app, "pi", home, skill::SCORE.1).unwrap();
    // With scoring enabled, an unreadable model key must preserve the current copy.
    crate::settings::save(
        &hosts.context.data,
        &json!({"version":1,"extensions":{"score":true}}),
    )
    .unwrap();
    save(&hosts.context.data.join("decision-keys.json"), "{");
    hosts.ensure_skill(&h, true).unwrap();
    for (former, name, _) in skill::RENAMED {
        assert!(!at(former).exists(), "{former}");
        assert_eq!(at(name).exists(), *name != "agn-meeting", "{name}");
    }
    assert!(!hosts.ensure_skill(&h, true).unwrap());
}

#[test]
fn an_edited_former_copy_stays_until_the_current_one_replaces_it() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "pi");
    let at = |name: &str| h.optional(name).unwrap();
    let orchestration = hosts.context.data.join("orchestration.json");
    let edited = ["agentnave-manager", "agentnave-meeting", "agentnave-fleet"];
    for name in edited {
        save(&at(name).join("SKILL.md"), "mine");
    }
    // An unreadable orchestration file installs no main Skill, so none is taken away either.
    save(&orchestration, "{");
    hosts.ensure_skill(&h, true).unwrap();
    for name in edited {
        assert!(at(name).is_dir(), "{name}");
    }
    // Meetings only: the two main Skills give way, the shortcut it does not install stays.
    save(
        &orchestration,
        &json!({"version":1,"preset":"meetings","effective_apps":{"pi":"meetings"}}).to_string(),
    );
    hosts.ensure_skill(&h, true).unwrap();
    assert!(at("agn-meeting").is_dir() && !at("agn-manager").exists());
    assert!(!at("agentnave-manager").exists() && !at("agentnave-meeting").exists());
    assert!(at("agentnave-fleet").is_dir());
    // A disconnected host installs no review Skill, so the edited one stays.
    hosts.settings["pi"]["skills"] = json!({"agentnave-review": true});
    save(&at("agentnave-review").join("SKILL.md"), "mine");
    hosts.ensure_skill(&h, false).unwrap();
    assert!(at("agentnave-review").is_dir());
    hosts.ensure_skill(&h, true).unwrap();
    assert!(at("agn-review").is_dir() && !at("agentnave-review").exists());
}

#[test]
fn a_review_switch_saved_under_the_former_name_still_holds() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "pi");
    let (former, review) = (
        h.optional("agentnave-review").unwrap(),
        h.optional("agn-review").unwrap(),
    );
    executable_file(&hosts.context.search[0].join("pi"), "#!/bin/sh\nexit 99\n");
    hosts.action("connect", &json!({"id":"pi"})).unwrap();
    hosts.settings["pi"]["skills"] = json!({"agentnave-review": true});
    save(&former.join("SKILL.md"), "edited");
    hosts.refresh();
    assert_eq!(hosts.state(&h)["skills"]["agn-review"]["enabled"], true);
    assert!(review.join("SKILL.md").is_file() && !former.exists());

    // Turning it off under the current name wins over the former choice.
    hosts
        .action(
            "skill",
            &json!({"id":"pi","skill":"agn-review","enabled":false}),
        )
        .unwrap();
    hosts.refresh();
    assert_eq!(hosts.state(&h)["skills"]["agn-review"]["enabled"], false);
    assert!(!review.exists());

    // Removing the host takes what is left under former names with it.
    former_copy(&hosts, &former, skill::OPTIONAL[0].1);
    hosts.action("remove", &json!({"id":"pi"})).unwrap();
    assert!(!former.exists() && !h.skill.as_ref().unwrap().exists());
}

#[test]
#[cfg(unix)]
fn connect_skill_failure_keeps_manual_root_for_refresh_retry() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "pi");
    let path = h.skill.as_ref().unwrap();
    executable_file(&hosts.context.search[0].join("pi"), "#!/bin/sh\nexit 99\n");
    hosts.shell = Some(Err("shell probe failed".into()));
    save(path.parent().unwrap(), "not a directory");

    let result = hosts.action("connect", &json!({"id":"pi"})).unwrap();
    assert_eq!(result["ok"], false);
    assert!(h.read().unwrap().entry.is_some());
    assert!(hosts.manual_roots.contains("pi"));

    fs::remove_file(path.parent().unwrap()).unwrap();
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    hosts.refresh_probed();
    let state = hosts.state(&h);
    assert_eq!(
        skill::state(path, &hosts.context.home, skill::MANAGER)["state"],
        "app",
        "{state}"
    );
}

#[test]
fn skill_ownership_links_and_refresh_replace_other_copies_after_a_backup() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "pi");
    let path = h.skill.as_ref().unwrap();
    executable_file(&hosts.context.search[0].join("pi"), "#!/bin/sh\nexit 99\n");
    hosts.action("connect", &json!({"id":"pi"})).unwrap();
    let manifest = path.join(".agentnave-app-manifest.json");
    let mark = |version: &str| {
        save(&path.join(".agentnave-app"), version);
        let mut value: Value = serde_json::from_slice(&fs::read(&manifest).unwrap()).unwrap();
        value["version"] = json!(version);
        save(&manifest, &value.to_string());
    };
    // A copy marked newer than this App stays only while the installed service is that new;
    // otherwise it is replaced after a backup like any outdated copy.
    let skill_backups = |hosts: &Hosts| hosts.snapshot()["backups"]["skill"].as_u64().unwrap();
    let backed_up = skill_backups(&hosts);
    mark("99.0.0");
    hosts.refresh();
    assert_eq!(
        skill::state(path, &hosts.context.home, skill::MANAGER)["version"],
        VERSION
    );
    assert!(skill_backups(&hosts) > backed_up);
    // Same numeric release with a local suffix must also be replaced so the UI never sticks on
    // a string mismatch.
    mark(&format!("{VERSION}+t42"));
    hosts.refresh();
    assert_eq!(
        skill::state(path, &hosts.context.home, skill::MANAGER)["version"],
        VERSION
    );
    let site = hosts
        .context
        .home
        .join(".local/share/uv/tools/agentnave/lib/python3.12/site-packages");
    let (current, newer) = (
        site.join("agentnave-0.22.0.dist-info"),
        site.join("agentnave-99.0.0.dist-info"),
    );
    fs::rename(&current, &newer).unwrap();
    mark("99.0.0");
    hosts.refresh();
    let shown = hosts.state(&h)["skill"].clone();
    assert_eq!(
        (&shown["version"], &shown["newer"]),
        (&json!("99.0.0"), &json!(true))
    );
    // If the login-shell probe fails and no active versioned install is present, a missing uv tool
    // dir cannot prove the service is older; keep the newer copy instead of downgrading it.
    let hidden = site.join("agentnave-hidden");
    fs::rename(&newer, &hidden).unwrap();
    hosts.shell = Some(Err("shell probe timed out".into()));
    hosts.manual_roots.insert("pi".into());
    hosts.refresh_probed();
    let shown = hosts.state(&h)["skill"].clone();
    assert_eq!(
        (&shown["version"], &shown["newer"]),
        (&json!("99.0.0"), &json!(true))
    );
    hosts.manual_roots.remove("pi");
    hosts.shell = None;
    fs::rename(&hidden, &current).unwrap();
    for keep_entry in [true, false] {
        if !keep_entry {
            fs::remove_file(&h.config).unwrap();
        }
        mark("old");
        hosts.refresh();
        assert_eq!(
            skill::state(path, &hosts.context.home, skill::MANAGER)["version"],
            VERSION
        );
        assert_eq!(h.config.exists(), keep_entry);
    }
    save(&path.join("SKILL.md"), "external");
    assert_eq!(
        skill::state(path, &hosts.context.home, skill::MANAGER)["state"],
        "external"
    );
    // More files than the backup budget: the whole copy is moved, so none is dropped.
    for n in 0..40 {
        save(&path.join(format!("notes/{n}.md")), "mine");
    }
    let backups_dir = hosts.context.app.join("backups");
    let backups = || {
        fs::read_dir(&backups_dir)
            .unwrap()
            .flatten()
            .map(|e| e.path())
            .filter(|p| p.to_string_lossy().contains("-skill-pi-agn-manager"))
            .any(|p| {
                let p = p.join("agn-manager");
                fs::read_to_string(p.join("SKILL.md")).ok().as_deref() == Some("external")
                    && (0..40).all(|n| p.join(format!("notes/{n}.md")).is_file())
            })
    };
    hosts.action("connect", &json!({"id":"pi"})).unwrap();
    assert_eq!(
        skill::state(path, &hosts.context.home, skill::MANAGER)["state"],
        "app"
    );
    assert!(backups());
    save(&path.join("SKILL.md"), "external");
    hosts.action("remove", &json!({"id":"pi"})).unwrap();
    assert!(!path.exists());
    #[cfg(unix)]
    {
        let other = host(&hosts, "claude");
        let link = other.skill.unwrap();
        let outside = hosts.context.home.join("elsewhere");
        save(&outside.join("SKILL.md"), "elsewhere");
        fs::create_dir_all(link.parent().unwrap()).unwrap();
        std::os::unix::fs::symlink(&outside, &link).unwrap();
        skill::install(
            &link,
            &hosts.context.app,
            "claude",
            &hosts.context.home,
            skill::MANAGER,
        )
        .unwrap();
        assert!(!link.is_symlink());
        assert_eq!(
            skill::state(&link, &hosts.context.home, skill::MANAGER)["state"],
            "app"
        );
        skill::remove(
            &link,
            &hosts.context.app,
            "claude",
            &hosts.context.home,
            skill::MANAGER,
        )
        .unwrap();
        assert!(!link.exists());
        assert_eq!(
            fs::read_to_string(outside.join("SKILL.md")).unwrap(),
            "elsewhere"
        );
    }
}

#[test]
fn get_hosts_is_read_only_and_post_routes_require_action_header() {
    let (_temp, hosts) = fixture();
    let app = hosts.context.app.clone();
    let root = hosts.context.home.join("data");
    let reader = Reader::new(root.clone());
    reader.configure_hosts(hosts.context, hosts.shell.unwrap());
    assert_eq!(reader.request("GET", "/app/hosts", None, b"").status, 200);
    assert!(!app.exists());
    assert!(!root.exists());
    for path in [
        "/app/hosts/refresh",
        "/app/hosts/root",
        "/app/hosts/confirm-reload",
        "/app/hosts/reveal-backups",
    ] {
        assert_eq!(reader.request("GET", path, None, b"").status, 405);
        assert_eq!(reader.request("POST", path, None, b"{}").status, 403);
    }
}

#[test]
fn config_and_skill_backups_are_each_bounded_at_thirty() {
    let (_temp, hosts) = fixture();
    let (app, home) = (&hosts.context.app, &hosts.context.home);
    let path = home.join("config");
    backup_bytes(
        app,
        CONFIG_BACKUP,
        "codex@/profiles\\work/side",
        &path,
        b"nested",
        home,
    )
    .unwrap();
    // A file from before the split counts as a config backup.
    fs::create_dir_all(app.join("backups")).unwrap();
    fs::write(
        app.join("backups/00000000000000000001-pi-config-legacy"),
        "legacy",
    )
    .unwrap();
    for n in 0..5 {
        backup_bytes(
            app,
            CONFIG_BACKUP,
            "pi",
            &path,
            n.to_string().as_bytes(),
            home,
        )
        .unwrap();
    }
    for n in 0..35 {
        save(&path, &n.to_string());
        backup(app, "pi", &path, home).unwrap();
    }
    let skills = backup_paths(app, SKILL_BACKUP);
    assert_eq!(skills.len(), 30);
    assert_eq!(fs::read_to_string(&skills[0]).unwrap(), "5");
    let configs = backup_paths(app, CONFIG_BACKUP);
    assert_eq!(configs.len(), 7);
    assert_eq!(fs::read_to_string(&configs[0]).unwrap(), "legacy");
}

#[test]
fn json_takeover_preserves_nested_indentation_order_and_untouched_lines() {
    let raw = "{\n    \"theme\": \"dark\",\n    \"mcpServers\": {\n        \"other\": {\"command\": \"keep\"},\n        \"agentnave\": {\n            \"command\": \"/old\",\n            \"print\": true,\n            \"args\": [],\n            \"env\": {\n                \"Z_LAST\": \"keep\",\n                \"A_FIRST\": \"keep too\"\n            },\n            \"disabled\": false\n        }\n    },\n    \"tail\": [1, 2]\n}\n";
    let expected = raw.replace(
        "                \"Z_LAST\"",
        "                \"AGENTNAVE_HOST\": \"workbuddy\",\n                \"Z_LAST\"",
    );
    assert_scoped_takeover(raw, &expected, Format::Json, "mcpServers", "workbuddy");
    let doc = Document::parse(
        "{\n    \"mcpServers\": {\n        \"other\": {}\n    }\n}\n",
        Format::Json,
        "mcpServers",
    )
    .unwrap();
    let entry = json!({"command":"/new","args":[],"env":{"AGENTNAVE_HOST":"workbuddy"}});
    let written = doc.render(Some(&entry)).unwrap();
    doc.verify(&written, Some(&entry)).unwrap();
    assert!(
        written.contains("        \"agentnave\": {\n            \"args\": []"),
        "{written}"
    );
    assert!(written.contains("            \"env\": {\n                \"AGENTNAVE_HOST\": \"workbuddy\"\n            }"), "{written}");
}

#[test]
fn json_removing_the_only_entry_and_reconnecting_restores_the_file() {
    let raw = "{\n  \"mcpServers\": {\n    \"agentnave\": {\n      \"args\": [],\n      \"command\": \"/new\",\n      \"env\": {\n        \"AGENTNAVE_HOST\": \"pi\"\n      }\n    }\n  }\n}";
    let removed = Document::parse(raw, Format::Json, "mcpServers")
        .unwrap()
        .render(None)
        .unwrap();
    assert_eq!(removed, "{\n  \"mcpServers\": {\n  }\n}");
    let entry = json!({"args":[],"command":"/new","env":{"AGENTNAVE_HOST":"pi"}});
    let restored = Document::parse(&removed, Format::Json, "mcpServers")
        .unwrap()
        .render(Some(&entry))
        .unwrap();
    assert_eq!(restored, raw);
    let inline = Document::parse(
        "{\"mcpServers\": {\"agentnave\": {\"command\": \"/x\"}}}",
        Format::Json,
        "mcpServers",
    )
    .unwrap();
    assert_eq!(inline.render(None).unwrap(), "{\"mcpServers\": {}}");
}

#[test]
fn toml_takeover_preserves_table_positions_key_order_and_comments() {
    let raw = "# global\nmodel = 'keep'\n\n[marketplaces.openai-bundled]\nsource = 'keep'\n\n[mcp_servers.other]\ncommand = 'keep'\n\n# user registration\n[mcp_servers.agentnave]\ncommand = \"/old\" # launcher\nargs = []\nenabled = true\n\n[mcp_servers.agentnave.env]\nZ_LAST = 'keep'\nA_FIRST = 'keep too'\n\n[plugins.example]\nenabled = true\n";
    let expected = raw.replace(
        "A_FIRST = 'keep too'\n",
        "A_FIRST = 'keep too'\nAGENTNAVE_HOST = \"codex\"\n",
    );
    assert_scoped_takeover(raw, &expected, Format::Toml, "mcp_servers", "codex");
    let doc = Document::parse(
        "[marketplaces.example]\nsource = 'keep'\n",
        Format::Toml,
        "mcp_servers",
    )
    .unwrap();
    let entry = json!({"command":"/new","args":[],"env":{"AGENTNAVE_HOST":"codex"}});
    let written = doc.render(Some(&entry)).unwrap();
    doc.verify(&written, Some(&entry)).unwrap();
    assert!(written.starts_with(&doc.raw));
    assert!(
        written.contains("[mcp_servers.agentnave.env]\nAGENTNAVE_HOST = \"codex\"\n"),
        "{written}"
    );
}

#[test]
fn yaml_takeover_preserves_block_env_indentation_and_comments() {
    let raw = "model: keep\ntoolsets:\n- all\n- D:\\hermes\n  nested: true\nmcp_servers: # registrations\n  other:\n    command: keep\n  agentnave: # managed entry\n    command: \"/old\" # launcher\n    args:\n    - --flag=http://127.0.0.1:8080\n    env: # preserve block\n      Z_LAST: 'keep'\n      A_FIRST: \"keep too\"\n    enabled: true\ncommand_allowlist:\n- git status\ntail: 'keep'\n";
    let expected = raw.replace(
        "      A_FIRST: \"keep too\"\n",
        "      A_FIRST: \"keep too\"\n      AGENTNAVE_HOST: \"hermes\"\n",
    );
    assert_scoped_takeover(raw, &expected, Format::Yaml, "mcp_servers", "hermes");
    assert_scoped_takeover(
        &raw.replace("  ", "    "),
        &expected.replace("  ", "    "),
        Format::Yaml,
        "mcp_servers",
        "hermes",
    );
    let doc = Document::parse(
        "dots:\n- all\nmcp_servers:\n  other:\n    command: keep\nallow:\n- D:\\x\n",
        Format::Yaml,
        "mcp_servers",
    )
    .unwrap();
    let entry = json!({"command":"/new","args":[],"env":{"AGENTNAVE_HOST":"hermes"}});
    let written = doc.render(Some(&entry)).unwrap();
    doc.verify(&written, Some(&entry)).unwrap();
    assert!(
        written.contains("    env:\n      AGENTNAVE_HOST: \"hermes\"\n"),
        "{written}"
    );
    assert!(written.contains("\nallow:\n- D:\\x\n"), "{written}");
}

fn assert_scoped_takeover(raw: &str, expected: &str, format: Format, key: &'static str, id: &str) {
    for eol in ["\n", "\r\n"] {
        let raw = raw.replace('\n', eol);
        let expected = expected.replace('\n', eol);
        assert_scoped_takeover_bytes(&raw, &expected, format, key, id);
    }
}

#[test]
fn dsh_patch_list_round_trips_and_stays_a_list_dsh_can_boot() {
    let entry =
        json!({"serverName":"agentnave","transport":"stdio","command":"/old","env":{"KEEP":"x"}});
    for raw in [
        "",
        "# mine\n[]\n",
        "[] # 暂无补丁\n",
        "- id: hmr\n  disabled: true",
    ] {
        let doc = Document::parse(raw, Format::DshPatch, "insert").unwrap();
        assert!(doc.entry.is_none());
        let written = doc.render(Some(&entry)).unwrap();
        doc.verify(&written, Some(&entry)).unwrap();
        assert!(
            written.contains("- insert:\n    - id: agentnave\n      name: \"@deepseek-ai/dsh-mcp-client\"\n      config:\n        command: \"/old\"\n"),
            "{written}"
        );
        let expected = written.replace(
            "          KEEP: \"x\"\n",
            "          KEEP: \"x\"\n          AGENTNAVE_HOST: \"deepseek\"\n",
        );
        assert_scoped_takeover(&written, &expected, Format::DshPatch, "insert", "deepseek");
        // An empty file does not boot dsh, so removing the last item leaves an empty list.
        let after = Document::parse(&written, Format::DshPatch, "insert").unwrap();
        let removed = after.render(None).unwrap();
        after.verify(&removed, None).unwrap();
        let restored = match raw {
            "" => "[]\n",
            "[] # 暂无补丁\n" => "# 暂无补丁\n[]\n",
            "- id: hmr\n  disabled: true" => "- id: hmr\n  disabled: true\n",
            _ => raw,
        };
        assert_eq!(removed, restored);
    }
    for raw in [
        "- insert:\n    - id: agentnave\n      config: {}\n    - id: other\n",
        "[{id: hmr}]\n",
        // A whole-list indent is valid YAML, but appending a column-0 item would add a root.
        "  - id: hmr\n    disabled: true\n",
        "\u{feff}- id: hmr\n",
        "---\n- id: hmr\n",
        // Another plugin's row named agentnave is not AgentNave's.
        "- insert:\n    - id: agentnave\n      name: other\n      config:\n        command: x\n",
    ] {
        assert!(
            Document::parse(raw, Format::DshPatch, "insert").is_err(),
            "{raw}"
        );
    }
}

#[test]
fn yaml_empty_env_without_final_newline_gets_a_separate_host_line() {
    let raw = "mcp_servers:\n  agentnave:\n    command: \"/old\"\n    env:";
    let expected = format!("{raw}\n      AGENTNAVE_HOST: \"hermes\"\n");
    assert_scoped_takeover(raw, &expected, Format::Yaml, "mcp_servers", "hermes");
}

fn assert_scoped_takeover_bytes(
    raw: &str,
    expected: &str,
    format: Format,
    key: &'static str,
    id: &str,
) {
    let doc = Document::parse(raw, format, key).unwrap();
    let mut entry = doc.entry.clone().unwrap();
    entry["env"]["AGENTNAVE_HOST"] = json!(id);
    let written = doc.render(Some(&entry)).unwrap();
    doc.verify(&written, Some(&entry)).unwrap();
    assert_eq!(written, expected);
    let after = Document::parse(&written, format, key).unwrap();
    assert_eq!(after.render(Some(&entry)).unwrap(), written);
    entry["command"] = json!("/new");
    let changed = after.render(Some(&entry)).unwrap();
    after.verify(&changed, Some(&entry)).unwrap();
    assert_eq!(changed, written.replace("\"/old\"", "\"/new\""));
}

#[test]
fn jsonc_and_quoted_yaml_values_survive_and_ambiguous_yaml_is_rejected() {
    let (_temp, hosts) = fixture();
    let h = host(&hosts, "pi");
    let raw = "{\n// keep\n\"mcpServers\": { /* preserve */ \"other\": {\"type\":\"remote\",}, },\n\"future\": [1,2,],\n}";
    let doc = Document::parse(raw, h.format, h.key).unwrap();
    let entry = json!({"command":"/x","args":[],"env":{"AGENTNAVE_HOST":"pi"}});
    let changed = doc.render(Some(&entry)).unwrap();
    doc.verify(&changed, Some(&entry)).unwrap();
    assert!(changed.contains("// keep"));
    assert!(changed.contains("/* preserve */"));
    assert!(changed.contains("\"future\": [1,2,]"));
    let after = Document::parse(&changed, h.format, h.key).unwrap();
    after.verify(&after.render(None).unwrap(), None).unwrap();
    let raw = "mcp_servers:\n  agentnave:\n    command: '/path # literal' # comment\n    env:\n      QUOTED: 'a # b'\n      DOUBLE: \"x # y\"\n";
    let doc = Document::parse(raw, Format::Yaml, "mcp_servers").unwrap();
    let mut entry = doc.entry.clone().unwrap();
    entry["env"]["AGENTNAVE_HOST"] = json!("hermes");
    let changed = doc.render(Some(&entry)).unwrap();
    doc.verify(&changed, Some(&entry)).unwrap();
    assert_eq!(
        Document::parse(&changed, Format::Yaml, "mcp_servers")
            .unwrap()
            .entry
            .unwrap()["env"]["QUOTED"],
        "a # b"
    );
    for raw in [
        "mcp_servers: {agentnave: {command: x}}",
        "mcp_servers:\n  agentnave: &shared\n    command: x\n",
        "mcp_servers:\n  agentnave:\n    env: *shared\n",
        "- top_level_list_item\n",
        "scalar: value\n- stray_item\n",
        "nested:\n  child: 1\n- mixed_item\n",
        "mcp_servers:\n- agentnave\n",
        "mcp_servers:\n  agentnave:\n  - item\n",
        "mcp_servers:\n  agentnave:\n    command: x\n    env:\n    - KEY=1\n",
    ] {
        assert!(Document::parse(raw, Format::Yaml, "mcp_servers").is_err());
    }
}

#[test]
fn inline_toml_and_commented_yaml_maps_are_updated_without_losing_siblings() {
    let raw = "# keep\nmcp_servers = { other = { command = 'keep' }, agentnave = { command = '/old', env = { KEEP = 'yes' } } }\n";
    let doc = Document::parse(raw, Format::Toml, "mcp_servers").unwrap();
    let mut entry = doc.entry.clone().unwrap();
    entry["env"]["AGENTNAVE_HOST"] = json!("codex");
    let changed = doc.render(Some(&entry)).unwrap();
    doc.verify(&changed, Some(&entry)).unwrap();
    let after = Document::parse(&changed, Format::Toml, "mcp_servers").unwrap();
    after.verify(&after.render(None).unwrap(), None).unwrap();
    let raw = "mcp_servers: # keep header\n  agentnave: # target\n    command: /old\n    env: # keep values\n      KEEP: yes-string\n";
    let doc = Document::parse(raw, Format::Yaml, "mcp_servers").unwrap();
    let mut entry = doc.entry.clone().unwrap();
    entry["env"]["AGENTNAVE_HOST"] = json!("hermes");
    doc.verify(&doc.render(Some(&entry)).unwrap(), Some(&entry))
        .unwrap();
}

#[test]
fn duplicate_json_target_keys_and_truncated_strings_are_rejected() {
    for raw in [
        r#"{"mcpServers":{},"mcpServers":{}}"#,
        r#"{"mcpServers":{"agentnave":{},"agentnave":{}}}"#,
        r#"{"mcpServers":{"agentnave":{"command":"x","command":"y"}}}"#,
        r#"{"mcpServers":{"agentnave":{"env":{"KEY":"a","KEY":"b"}}}}"#,
        "{\"truncated\\",
    ] {
        assert!(Document::parse(raw, Format::Json, "mcpServers").is_err());
    }
}

#[test]
fn an_equivalent_root_after_upgrade_records_no_reload() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "codex");
    executable_file(
        &hosts.context.search[0].join(h.binary),
        "#!/bin/sh\nexit 99\n",
    );
    hosts.action("connect", &json!({"id":"codex"})).unwrap();
    // Only records from before the MCP-only token, and a session that was already running.
    hosts.settings["codex"] = json!({
        "reload_observed":{"v":3,"token":"old"},
        "reload_changed":{"v":3,"token":"old","at_ms":0},
    });
    save(
        &hosts.context.home.join(".agentnave/connections/old.json"),
        &json!({"version":1,"host":"codex","started_ms":1}).to_string(),
    );
    hosts
        .action("root", &json!({"id":"codex","path":null}))
        .unwrap();
    assert_eq!(hosts.state(&h)["reload"]["state"], "required");
}

#[test]
fn zcode_nested_mcp_preserves_siblings_and_rejects_ambiguous_maps() {
    let raw = "{\n  \"other\": true,\n  \"mcp\": {\"policy\": \"keep\", \"servers\": {\"other\": {\"command\": \"keep\"}}}\n}";
    let document = Document::parse(raw, Format::Zcode, "servers").unwrap();
    let entry = json!({"type":"stdio","command":"/new","env":{"AGENTNAVE_HOST":"zcode"}});
    let changed = document.render(Some(&entry)).unwrap();
    document.verify(&changed, Some(&entry)).unwrap();
    assert!(changed.contains("\"policy\": \"keep\""));
    let next = Document::parse(&changed, Format::Zcode, "servers").unwrap();
    let removed = next.render(None).unwrap();
    next.verify(&removed, None).unwrap();
    for bad in [
        "{\"mcp\":null}",
        "{\"mcp\":{\"servers\":[]}}",
        "{\"mcp\":{},\"mcp\":{}}",
        "{\"mcp\":{\"servers\":{},\"servers\":{}}}",
    ] {
        assert!(
            Document::parse(bad, Format::Zcode, "servers").is_err(),
            "{bad}"
        );
    }
}

#[test]
fn zcode_first_entry_creates_nested_servers_and_keeps_comments() {
    let entry = json!({"type":"stdio","command":"/new","args":[],"env":{"AGENTNAVE_HOST":"zcode"}});
    for raw in [
        "",
        "{\n  // keep comment\n  \"hooks\": {}\n}",
        "{\"mcp\": {\"policy\": \"keep\"}}",
    ] {
        let document = Document::parse(raw, Format::Zcode, "servers").unwrap();
        let changed = document.render(Some(&entry)).unwrap();
        document.verify(&changed, Some(&entry)).unwrap();
        let next = Document::parse(&changed, Format::Zcode, "servers").unwrap();
        assert_eq!(next.entry.as_ref(), Some(&entry), "{changed}");
        for kept in ["// keep comment", "\"policy\": \"keep\""] {
            assert!(!raw.contains(kept) || changed.contains(kept), "{changed}");
        }
        let removed = next.render(None).unwrap();
        next.verify(&removed, None).unwrap();
    }
}

#[test]
fn zcode_fallback_servers_block_only_a_first_server() {
    let temp = tempfile::tempdir().unwrap();
    let home = temp.path();
    let fallback = home.join(".agents/mcp.json");
    let empty = Document::parse("{}", Format::Zcode, "servers").unwrap();
    assert_eq!(zcode_fallback(home, &empty), None);
    save(&fallback, "{\"mcpServers\": {}}");
    assert_eq!(zcode_fallback(home, &empty), None);
    save(
        &fallback,
        "{\"mcpServers\": {\"agentnave\": {\"command\": \"old\"}}}",
    );
    assert_eq!(zcode_fallback(home, &empty), None);
    save(
        &fallback,
        "{\n  // JSONC\n  \"mcpServers\": {\"other\": {\"command\": \"keep\"}}\n}",
    );
    assert_eq!(zcode_fallback(home, &empty), Some(fallback.clone()));
    // Once ZCode's own config names a server the fallback is already ignored.
    let own = Document::parse(
        "{\"mcp\": {\"servers\": {\"mine\": {\"command\": \"x\"}}}}",
        Format::Zcode,
        "servers",
    )
    .unwrap();
    assert_eq!(zcode_fallback(home, &own), None);
}

/// Leaves what each platform's Claude Desktop discovery looks for.
fn install_claude_desktop(hosts: &Hosts) {
    if cfg!(windows) {
        save(
            &hosts
                .context
                .home
                .join("AppData/Local/AnthropicClaude/claude.exe"),
            "",
        );
    } else if cfg!(target_os = "macos") {
        fs::create_dir_all(hosts.context.applications[0].join("Claude.app")).unwrap();
    } else {
        fs::create_dir_all(hosts.context.home.join(".config/Claude")).unwrap();
    }
}

#[test]
fn an_entry_on_another_folder_than_its_cli_gets_its_own_row() {
    let (_temp, mut hosts) = fixture();
    let home = hosts.context.home.clone();
    install_claude_desktop(&hosts);
    executable_file(
        &hosts.context.search[0].join("codex"),
        "#!/bin/sh\nexit 99\n",
    );
    save(&home.join(".codex/auth.json"), "{}");
    hosts.codex_homes = hosts.other_codex_homes();
    assert_eq!(hosts.registry().len(), IDS.len());

    let elsewhere = home.join("claude-work");
    hosts.shell = Some(Ok(BTreeMap::from([(
        "CLAUDE_CONFIG_DIR".into(),
        elsewhere.display().to_string(),
    )])));
    save(&home.join(".codex-work/auth.json"), "{}");
    save(&home.join(".codex-profiles/side/sessions/x"), "");
    save(&home.join(".codex-backups/old/archive.tar.gz"), "");
    hosts.codex_homes = hosts.other_codex_homes();
    assert_eq!(hosts.registry().len(), IDS.len() + 3);
    assert_eq!(
        host(&hosts, "claude").config,
        elsewhere.join(".claude.json")
    );

    let nested_id = format!(
        "codex@{}",
        Path::new(".codex-profiles").join("side").display()
    );
    for (id, boss, config) in [
        ("claude-desktop", "claude", home.join(".claude.json")),
        (
            "codex@.codex-work",
            "codex",
            home.join(".codex-work/config.toml"),
        ),
        (
            nested_id.as_str(),
            "codex",
            home.join(".codex-profiles/side/config.toml"),
        ),
    ] {
        if id.starts_with("codex@") {
            save(&config, "model = 'keep'\n");
        }
        let row = host(&hosts, id);
        assert_eq!(row.config, config);
        let result = hosts.action("connect", &json!({"id":id})).unwrap();
        assert_eq!(result["ok"], true, "{id}: {result}");
        assert_eq!(result["host"]["has_host_env"], true, "{id}: {result}");
        assert_eq!(result["host"]["boss"], boss);
        let entry = row.read().unwrap().entry.unwrap();
        assert_eq!(entry["env"]["AGENTNAVE_HOST"], boss);
        assert_eq!(entry["env"]["AGENTNAVE_HOST_APP"], id);
    }
    assert!(host(&hosts, "claude").read().unwrap().entry.is_none());
    // The server reads each row's mode under the row, not the CLI it runs as.
    let effective = hosts.effective_apps(&json!({"version": 1, "preset": "split"}));
    assert_eq!(effective["claude-desktop"], "split");
    assert_eq!(effective["codex@.codex-work"], "split");
    assert_eq!(effective[nested_id.as_str()], "split");
    assert!(effective.get("claude").is_none());

    let homes = hosts.boss_homes();
    assert!(homes.claude.contains(&elsewhere) && homes.claude.contains(&home.join(".claude")));
    assert_eq!(homes.codex.len(), 3);
    assert!(
        homes
            .other
            .iter()
            .any(|(h, p)| h == "antigravity" && p == &home.join(".gemini/antigravity-cli"))
    );
}

#[test]
fn connection_receipts_belong_to_the_config_row_that_started_them() {
    let (_temp, mut hosts) = fixture();
    executable_file(
        &hosts.context.search[0].join("codex"),
        "#!/bin/sh\nexit 99\n",
    );
    save(&hosts.context.home.join(".codex-work/auth.json"), "{}");
    hosts.codex_homes = hosts.other_codex_homes();
    let extra = "codex@.codex-work";
    for id in ["codex", extra] {
        assert_eq!(
            hosts.action("connect", &json!({"id":id})).unwrap()["ok"],
            true
        );
    }
    let old_token = hosts.reload_token(&host(&hosts, extra)).unwrap();
    hosts.settings[extra]["reload_confirmed"] =
        json!({"v":4,"token":old_token,"at":"before-row-receipts"});
    assert_ne!(
        hosts.state(&host(&hosts, extra))["reload"]["state"],
        "confirmed"
    );
    let started = ["codex", extra]
        .into_iter()
        .map(|id| {
            hosts.settings[id]["reload_changed"]["at_ms"]
                .as_u64()
                .unwrap()
        })
        .max()
        .unwrap()
        + 1;
    let dir = hosts.context.home.join(".agentnave/connections");
    let mut receipt = json!({"version":1,"host":"codex","started_ms":started,
        "runtime_version":"0.22.0","runtime_tools_hash":"a".repeat(64),"host_tools_hash":"a".repeat(64)});
    save(&dir.join("legacy.json"), &receipt.to_string());
    assert_ne!(
        hosts.state(&host(&hosts, "codex"))["reload"]["state"],
        "current"
    );
    assert_ne!(
        hosts.state(&host(&hosts, extra))["reload"]["state"],
        "current"
    );
    fs::remove_file(dir.join("legacy.json")).unwrap();
    receipt["host_app"] = json!(extra);
    save(&dir.join("extra.json"), &receipt.to_string());
    assert_eq!(
        hosts.state(&host(&hosts, extra))["reload"]["state"],
        "current"
    );
    assert_ne!(
        hosts.state(&host(&hosts, "codex"))["reload"]["state"],
        "current"
    );
    hosts.remember_reloads();
    assert!(hosts.settings[extra]["reload_confirmed"]["token"].is_string());
    assert!(hosts.settings["codex"]["reload_confirmed"].is_null());
}

#[test]
fn claude_desktop_gets_a_row_only_for_a_file_of_its_own() {
    let (_temp, mut hosts) = fixture();
    install_claude_desktop(&hosts);
    let desktop_row = |hosts: &Hosts| hosts.registry().iter().any(|h| h.id == "claude-desktop");
    assert!(!desktop_row(&hosts));

    let elsewhere = hosts.context.home.join("claude-work");
    hosts.shell = Some(Ok(BTreeMap::from([(
        "CLAUDE_CONFIG_DIR".into(),
        elsewhere.display().to_string(),
    )])));
    assert_eq!(host(&hosts, "claude").label, "Claude");
    assert_eq!(host(&hosts, "claude-desktop").label, "Claude 桌面");

    // Naming the default folder still moves Claude Code's file away from the desktop's.
    let named = hosts.context.home.join(".claude");
    hosts.shell = Some(Ok(BTreeMap::from([(
        "CLAUDE_CONFIG_DIR".into(),
        named.display().to_string(),
    )])));
    assert_eq!(host(&hosts, "claude").config, named.join(".claude.json"));
    assert_eq!(host(&hosts, "claude").label, "Claude");
    assert_eq!(
        host(&hosts, "claude-desktop").config,
        hosts.context.home.join(".claude.json")
    );
}

#[cfg(not(windows))]
#[test]
fn claude_desktop_is_found_by_its_folder_without_the_app() {
    let (_temp, mut hosts) = fixture();
    let home = hosts.context.home.clone();
    hosts.shell = Some(Ok(BTreeMap::from([(
        "CLAUDE_CONFIG_DIR".into(),
        home.join("claude-work").display().to_string(),
    )])));
    assert_eq!(hosts.registry().len(), IDS.len());
    let config = if cfg!(target_os = "macos") {
        "Library/Application Support"
    } else {
        ".config"
    };
    fs::create_dir_all(home.join(config).join("Claude-3p")).unwrap();
    assert_eq!(hosts.registry().len(), IDS.len() + 1);
}

#[cfg(target_os = "macos")]
#[test]
fn a_separate_claude_desktop_row_owns_its_installation() {
    let (_temp, mut hosts) = fixture();
    let home = hosts.context.home.clone();
    hosts.shell = Some(Ok(BTreeMap::from([(
        "CLAUDE_CONFIG_DIR".into(),
        home.join("claude-work").display().to_string(),
    )])));
    executable_file(&hosts.context.search[0].join("claude"), "fake");
    install_claude_desktop(&hosts);
    let main = hosts.state(&host(&hosts, "claude"));
    let desktop = hosts.state(&host(&hosts, "claude-desktop"));
    assert_eq!(main["clients"][0]["kind"], "cli");
    assert_eq!(main["clients"].as_array().unwrap().len(), 1);
    assert_eq!(desktop["clients"][0]["kind"], "desktop");
    assert_eq!(desktop["clients"].as_array().unwrap().len(), 1);
}

#[cfg(unix)]
#[test]
fn codex_folders_beside_codex_home_count_once_each() {
    let (temp, _hosts) = fixture();
    let base = temp.path().canonicalize().unwrap();
    let (home, data) = (base.join("home"), base.join("data"));
    save(&data.join("main/auth.json"), "{}");
    save(&data.join("codex-work/auth.json"), "{}");
    save(&data.join("other/auth.json"), "{}");
    save(&home.join(".codex/auth.json"), "{}");
    std::os::unix::fs::symlink(data.join("codex-work"), home.join("codex-link")).unwrap();
    std::os::unix::fs::symlink(data.join("main"), home.join("codex-main")).unwrap();
    assert_eq!(
        split::codex_homes(&home, &data.join("main")),
        [home.join(".codex"), data.join("codex-work")]
    );
}

#[test]
fn saving_orchestration_works_out_each_rows_mode_and_drops_the_pages_copy() {
    let (_temp, mut hosts) = fixture();
    for id in ["claude", "grok", "codex", "antigravity"] {
        let h = host(&hosts, id);
        assert_eq!(
            hosts.state(&h)["default_host_cli"],
            if id == "antigravity" {
                "launch"
            } else {
                "subagent"
            }
        );
        executable_file(
            &hosts.context.search[0].join(h.binary),
            "#!/bin/sh\nexit 99\n",
        );
        assert_eq!(
            hosts.action("connect", &json!({"id":id})).unwrap()["ok"],
            true
        );
    }
    let directory = tempfile::tempdir().unwrap();
    let reader = crate::data::Reader::new(directory.path().to_path_buf());
    reader.use_hosts(hosts);
    assert_eq!(
        reader
            .request("POST", "/app/hosts/refresh", Some("1"), b"")
            .status,
        200
    );
    assert!(!directory.path().join("orchestration.json").exists());
    // Grok reads Claude's rules, so both run on Grok's mode; Codex follows the default.
    let document = json!({"version": 1, "preset": "off", "apps": {"grok": "split"},
        "host_cli": {"grok": "launch"},
        "effective_apps": {"codex": "parallel", "gone": "custom"}});
    let body = serde_json::to_vec(&document).unwrap();
    let saved = reader.request("POST", "/app/orchestration", Some("1"), &body);
    assert_eq!(saved.status, 200);
    let read = reader.request("GET", "/app/orchestration", None, b"");
    let read: Value = serde_json::from_slice(&read.body).unwrap();
    assert_eq!(
        read["document"]["effective_apps"],
        json!({"claude": "split", "grok": "split", "codex": "off", "antigravity": "off"})
    );
    assert!(read["document"].get("host_cli").is_none());
    // The boss page saves one boss's choice alone; a choice equal to that boss's default leaves
    // the file, while an explicit non-default choice (such as "subagent" on antigravity) stays.
    let choose =
        |body: &[u8]| reader.request("POST", "/app/orchestration/host-cli", Some("1"), body);
    assert_eq!(
        choose(br#"{"keys":["grok"],"choice":"launch"}"#).status,
        200
    );
    assert_eq!(choose(br#"{"keys":["codex"],"choice":"skip"}"#).status, 200);
    assert_eq!(
        choose(br#"{"keys":["grok"],"choice":"subagent"}"#).status,
        200
    );
    assert_eq!(
        choose(br#"{"keys":["antigravity"],"choice":"subagent"}"#).status,
        200
    );
    assert_eq!(
        choose(br#"{"keys":["codex"],"choice":"later"}"#).status,
        400
    );
    let read = reader.request("GET", "/app/orchestration", None, b"");
    let read: Value = serde_json::from_slice(&read.body).unwrap();
    assert_eq!(
        read["document"]["host_cli"],
        json!({"codex": "skip", "antigravity": "subagent"})
    );
    assert_eq!(
        choose(br#"{"keys":["antigravity"],"choice":"launch"}"#).status,
        200
    );
    let read = reader.request("GET", "/app/orchestration", None, b"");
    let read: Value = serde_json::from_slice(&read.body).unwrap();
    assert_eq!(read["document"]["host_cli"], json!({"codex": "skip"}));
    assert_eq!(read["document"]["apps"], json!({"grok": "split"}));
    // A row that leaves takes its mode with it.
    let removed = reader.request("POST", "/app/hosts/remove", Some("1"), br#"{"id":"codex"}"#);
    assert_eq!(removed.status, 200);
    let read = reader.request("GET", "/app/orchestration", None, b"");
    let read: Value = serde_json::from_slice(&read.body).unwrap();
    assert_eq!(
        read["document"]["effective_apps"],
        json!({"claude": "split", "grok": "split", "antigravity": "off"})
    );
    // Custom text with retired generated wording is read back as it is written to the rules;
    // host_cli stays the value saved on disk rather than what the page sent.
    let document = json!({"version": 1, "preset": "off", "host_cli": {"claude": "launch"},
        "custom": "用户正文，每次最多等十分钟"});
    let body = serde_json::to_vec(&document).unwrap();
    let saved = reader.request("POST", "/app/orchestration", Some("1"), &body);
    assert_eq!(saved.status, 200);
    let read = reader.request("GET", "/app/orchestration", None, b"");
    let read: Value = serde_json::from_slice(&read.body).unwrap();
    assert_eq!(read["document"]["custom"], "用户正文，每次最多等 270 秒");
    assert_eq!(read["document"]["host_cli"], json!({"codex": "skip"}));
}

#[cfg(target_os = "macos")]
#[test]
fn a_cli_inside_the_desktop_app_is_not_a_reader_of_its_own() {
    let (_temp, hosts) = fixture();
    let app = hosts.context.applications[0].join("DeepSeek Harness.app");
    let bundled = app.join("Contents/Resources/dsh");
    executable_file(&bundled, "fake");
    std::os::unix::fs::symlink(&bundled, hosts.context.search[0].join("dsh")).unwrap();
    let clients = hosts.state(&host(&hosts, "deepseek"))["clients"].clone();
    assert_eq!(clients.as_array().unwrap().len(), 1);
    assert_eq!(clients[0]["kind"], "desktop");
}

#[cfg(target_os = "macos")]
#[test]
fn codex_host_lists_cli_and_desktop_under_one_config() {
    let (_temp, hosts) = fixture();
    executable_file(&hosts.context.search[0].join("codex"), "fake");
    assert_eq!(host(&hosts, "codex").label, "Codex");
    let desktop =
        hosts.context.applications[0].join("ChatGPT.app/Contents/Resources/codex-cli/bin/codex");
    executable_file(&desktop, "fake");
    let info = hosts.context.applications[0].join("ChatGPT.app/Contents/Info.plist");
    save(
        &info,
        "<plist version=\"1.0\"><dict><key>CFBundleIdentifier</key><string>com.openai.codex</string></dict></plist>",
    );
    let codex = host(&hosts, "codex");
    assert_eq!(codex.id, "codex");
    assert_eq!(codex.boss, "codex");
    assert_eq!(codex.label, "Codex");
    assert_eq!(hosts.state(&codex)["clients"].as_array().unwrap().len(), 2);
    save(
        &info,
        "<plist version=\"1.0\"><dict><key>CFBundleIdentifier</key><string>com.openai.chat</string></dict></plist>",
    );
    assert_eq!(hosts.state(&codex)["clients"].as_array().unwrap().len(), 1);
}

#[cfg(target_os = "macos")]
#[test]
fn codex_host_execution_keeps_codex_app_ahead_of_chatgpt() {
    let (_temp, hosts) = fixture();
    let codex = hosts.context.applications[0].join("Codex.app/Contents/Resources/codex");
    let chatgpt =
        hosts.context.applications[0].join("ChatGPT.app/Contents/Resources/codex-cli/bin/codex");
    executable_file(&codex, "fake");
    executable_file(&chatgpt, "fake");
    executable_file(&hosts.context.search[0].join("codex"), "fake");
    assert_eq!(hosts.context.find("codex"), Some(codex.clone()));
    assert_eq!(host(&hosts, "codex").label, "Codex");
    fs::remove_file(codex).unwrap();
    assert_eq!(hosts.context.find("codex"), Some(chatgpt));
    assert_eq!(host(&hosts, "codex").label, "Codex");
}

#[cfg(unix)]
#[test]
fn roots_probe_sanitizes_parent_session_and_broken_tmpdir_in_context_env() {
    let (_temp, mut hosts) = fixture();
    let script = hosts.context.home.join("fake-shell-env");
    let dumped = hosts.context.home.join("env-dump.txt");
    let mut body = format!(
        "#!/bin/sh\nprintf 'TMPDIR=%s\\nCLAUDECODE=%s\\nT3_ACP_MCP_NODE=%s\\nT3CODE_HOME=%s\\n' \"${{TMPDIR-}}\" \"${{CLAUDECODE-}}\" \"${{T3_ACP_MCP_NODE-}}\" \"${{T3CODE_HOME-}}\" > \"{}\"\n",
        dumped.display()
    );
    for name in roots::VARIABLES {
        body.push_str(&format!("printf '{name}\\0\\0'\n"));
    }
    executable_file(&script, &body);
    let missing_tmp = hosts.context.home.join("vanished-tmpdir");
    hosts
        .context
        .env
        .insert("SHELL".into(), script.display().to_string());
    hosts
        .context
        .env
        .insert("TMPDIR".into(), missing_tmp.display().to_string());
    hosts.context.env.insert("CLAUDECODE".into(), "1".into());
    hosts
        .context
        .env
        .insert("T3_ACP_MCP_NODE".into(), "/node".into());
    hosts
        .context
        .env
        .insert("T3CODE_HOME".into(), "/keep/t3".into());

    let values = roots::probe(&hosts.context).unwrap();
    assert!(values.is_empty());
    let text = fs::read_to_string(&dumped).unwrap();
    let tmp_line = text
        .lines()
        .find_map(|line| line.strip_prefix("TMPDIR="))
        .unwrap();
    assert!(
        Path::new(tmp_line).is_dir(),
        "TMPDIR should be repaired to an existing dir, got {tmp_line:?}"
    );
    assert!(
        text.contains("CLAUDECODE=\n"),
        "CLAUDECODE must be stripped"
    );
    assert!(
        text.contains("T3_ACP_MCP_NODE=\n"),
        "T3_ACP_MCP_NODE must be stripped"
    );
    assert!(
        text.contains("T3CODE_HOME=/keep/t3\n"),
        "T3CODE_HOME must be preserved"
    );
}

#[test]
fn opencode_connect_writes_official_local_schema_preserves_jsonc_and_uninstalls() {
    let (_temp, mut hosts) = fixture();
    let home = hosts.context.home.clone();
    executable_file(
        &hosts.context.search[0].join("opencode"),
        "#!/bin/sh\nexit 0\n",
    );
    // When opencode.jsonc exists and opencode.json does not, OpenCode prefers opencode.jsonc.
    let jsonc = home.join(".config/opencode/opencode.jsonc");
    save(
        &jsonc,
        "{\n  // user comment preserved\n  \"theme\": \"dark\",\n  \"mcp\": {\n    \"servers\": {\n      \"other\": { \"type\": \"local\", \"command\": [\"other-mcp\"] }\n    }\n  }\n}\n",
    );

    let row = host(&hosts, "opencode");
    assert_eq!(row.config, jsonc);

    let connected = hosts.action("connect", &json!({"id": "opencode"})).unwrap();
    assert_eq!(connected["ok"], true, "{connected}");
    assert_eq!(connected["host"]["has_host_env"], true);
    assert_eq!(connected["host"]["status"], "connected");

    let raw = fs::read_to_string(&jsonc).unwrap();
    assert!(
        raw.contains("// user comment preserved"),
        "JSONC comment lost: {raw}"
    );

    let doc = row.read().unwrap();
    let entry = doc.entry.expect("agentnave entry written");
    assert_eq!(entry["type"], "local");
    assert!(entry["command"].is_array());
    assert_eq!(entry["command"].as_array().unwrap().len(), 1);
    assert_eq!(entry["environment"]["AGENTNAVE_HOST"], "opencode");
    assert_eq!(entry["environment"]["AGENTNAVE_HOST_APP"], "opencode");
    assert_eq!(entry["timeout"], 360_000);
    // Strict Mcp.LocalConfigEncoded schema (additionalProperties: false): forbidden keys!
    assert!(
        entry.get("enabled").is_none(),
        "enabled must not be written: {entry}"
    );
    assert!(
        entry.get("args").is_none(),
        "args must not be written: {entry}"
    );
    assert!(
        entry.get("env").is_none(),
        "env must not be written: {entry}"
    );
    // Sibling MCP server preserved.
    assert_eq!(doc.rest["mcp"]["servers"]["other"]["type"], "local");
    // Skill installed in <opencode_root>/skills/agn-manager.
    assert!(
        home.join(".config/opencode/skills/agn-manager/SKILL.md")
            .is_file()
    );

    // Disconnect cleanly removes only agentnave and keeps comments + sibling.
    let removed = hosts.action("remove", &json!({"id": "opencode"})).unwrap();
    assert_eq!(removed["ok"], true, "{removed}");
    let after_raw = fs::read_to_string(&jsonc).unwrap();
    assert!(after_raw.contains("// user comment preserved"));
    let after_doc = row.read().unwrap();
    assert!(after_doc.entry.is_none());
    assert_eq!(after_doc.rest["mcp"]["servers"]["other"]["type"], "local");

    // Takeover of a legacy entry strips forbidden keys (`enabled`, `args`, `env`) and migrates custom env vars.
    save(
        &jsonc,
        "{\n  \"mcp\": {\n    \"servers\": {\n      \"agentnave\": {\n        \"command\": [\"/old/agentnave-mcp\", \"--stale\"],\n        \"args\": [\"--bad\"],\n        \"enabled\": true,\n        \"env\": { \"USER_KEEP\": \"1\" }\n      }\n    }\n  }\n}\n",
    );
    let takeover = hosts.action("connect", &json!({"id": "opencode"})).unwrap();
    assert_eq!(takeover["ok"], true, "{takeover}");
    let taken = row.read().unwrap().entry.expect("entry after takeover");
    assert_eq!(taken["type"], "local");
    assert_eq!(taken["command"].as_array().unwrap().len(), 1);
    assert_eq!(taken["environment"]["USER_KEEP"], "1");
    assert_eq!(taken["environment"]["AGENTNAVE_HOST"], "opencode");
    assert!(taken.get("enabled").is_none());
    assert!(taken.get("args").is_none());
    assert!(taken.get("env").is_none());
}
