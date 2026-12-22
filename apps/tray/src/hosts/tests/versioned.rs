use super::*;

#[test]
fn existing_versioned_launchers_follow_active_manifest_across_host_formats() {
    let (_temp, mut hosts) = fixture();
    let app = hosts.context.app.clone();
    let install = |version: &str| {
        let root = app.join("service").join(version);
        let bin = root.join(if cfg!(windows) {
            "bin/agentnave-mcp.exe"
        } else {
            "bin/agentnave-mcp"
        });
        save(&bin, &format!("launcher {version}"));
        save(
            &root
                .join("tools/agentnave/Lib/site-packages")
                .join(format!("agentnave-{version}.dist-info/entry_points.txt")),
            "[console_scripts]\nagentnave-mcp = agentnave.relay:main\n",
        );
        bin
    };
    let old = install("0.57.0");
    let new = install("0.58.0");
    for id in ["deepseek", "codex", "claude"] {
        let h = host(&hosts, id);
        executable_file(&hosts.context.search[0].join(h.binary), "cli");
        let document = Document::parse(&seed(&h), h.format, h.key).unwrap();
        let entry =
            json!({"command":old,"args":[],"env":{"AGENTNAVE_HOST":h.boss},"keep":"unchanged"});
        save(&h.config, &document.render(Some(&entry)).unwrap());
    }
    save(
        &hosts.context.app.join("service/active.json"),
        &json!({"version":"0.58.0","bin":new}).to_string(),
    );
    hosts.refresh_probed();
    let expected = hosts.context.app.join(if cfg!(windows) {
        "service/bin/agentnave-mcp.exe"
    } else {
        "service/bin/agentnave-mcp"
    });
    assert!(old.is_file(), "old launcher stays valid during migration");
    for id in ["deepseek", "codex", "claude"] {
        let h = host(&hosts, id);
        let entry = h.read().unwrap().entry.unwrap();
        assert!(
            same_path(h.command(&entry).unwrap(), &expected),
            "{id}: {entry}"
        );
        assert_eq!(entry["keep"], "unchanged");
        assert_eq!(entry["args"], json!([]));
        assert_eq!(entry["env"]["AGENTNAVE_HOST"], h.boss);
    }
    let configs: Vec<_> = ["deepseek", "codex", "claude"]
        .into_iter()
        .map(|id| {
            (
                host(&hosts, id).config.clone(),
                fs::read(host(&hosts, id).config).unwrap(),
            )
        })
        .collect();
    let next = install("0.59.0");
    crate::update::write_active_manifest(
        &hosts.context.app.join("service"),
        &json!({"version":"0.59.0","bin":next}),
    )
    .unwrap();
    hosts.refresh_probed();
    for (path, before) in configs {
        assert_eq!(fs::read(path).unwrap(), before);
    }
    assert!(fs::read_to_string(&expected).unwrap().contains("0.59.0"));
    // An older app that only rewrites the manifest must not leave the launcher behind.
    save(
        &hosts.context.app.join("service/active.json"),
        &json!({"version":"0.58.0","bin":new}).to_string(),
    );
    hosts.refresh_probed();
    assert!(fs::read_to_string(&expected).unwrap().contains("0.58.0"));
}

/// Something else holding `service/bin` must not keep hosts from starting the new version.
#[cfg(windows)]
#[test]
fn a_fixed_launcher_that_cannot_be_written_leaves_hosts_on_the_versioned_one() {
    let (_temp, mut hosts) = fixture();
    let service = hosts.context.app.join("service");
    let bin = service.join("0.58.0/bin/agentnave-mcp.exe");
    save(&bin, "launcher");
    save(
        &service.join(
            "0.58.0/tools/agentnave/Lib/site-packages/agentnave-0.58.0.dist-info/entry_points.txt",
        ),
        "[console_scripts]\nagentnave-mcp = agentnave.relay:main\n",
    );
    save(
        &service.join("active.json"),
        &json!({"version":"0.58.0","bin":bin}).to_string(),
    );
    save(&service.join("bin"), "in the way");
    let h = host(&hosts, "codex");
    executable_file(&hosts.context.search[0].join(h.binary), "cli");
    hosts.action("connect", &json!({"id":"codex"})).unwrap();
    let command = |h: &Host| {
        let entry = h.read().unwrap().entry.unwrap();
        PathBuf::from(h.command(&entry).unwrap())
    };
    assert_eq!(command(&h), bin);
    fs::remove_file(service.join("bin")).unwrap();
    hosts.refresh_probed();
    assert_eq!(command(&h), service.join("bin/agentnave-mcp.exe"));
}

#[cfg(unix)]
#[test]
fn existing_hand_edited_launchers_are_not_repointed() {
    let (_temp, mut hosts) = fixture();
    let h = host(&hosts, "codex");
    executable_file(
        &hosts.context.search[0].join("codex"),
        "#!/bin/sh\nexit 99\n",
    );
    let document = Document::parse(&seed(&h), h.format, h.key).unwrap();
    for relative in [
        "custom/service/1.0.0/bin/agentnave-mcp",
        "custom/agentnave-mcp",
    ] {
        let command = hosts.context.home.join(relative);
        executable_file(&command, "#!/bin/sh\nexit 99\n");
        let entry = json!({"command":command,"args":[],"env":host_env(&h)});
        assert_eq!(hosts.command_state(&h, &entry), "present");
        save(&h.config, &document.render(Some(&entry)).unwrap());
        hosts.refresh_probed();
        assert_eq!(h.read().unwrap().entry.unwrap()["command"], json!(command));
    }
}
