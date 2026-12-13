use super::super::account;

#[cfg(unix)]
fn active(dir: &str) -> account::Active {
    account::Active {
        id: "a1".to_owned(),
        label: "工作".to_owned(),
        dir: std::path::PathBuf::from(dir),
    }
}

#[cfg(unix)]
#[test]
fn each_cli_signs_in_with_its_own_folder_variable() {
    use std::path::{Path, PathBuf};
    let dir = Path::new("/accounts/clean");
    for (provider, variable, args) in [
        ("claude", "CLAUDE_CONFIG_DIR", vec!["auth", "login"]),
        ("codex", "CODEX_HOME", vec!["login"]),
        ("antigravity", "HOME", vec!["acp", "--login"]),
    ] {
        let (program, launched, _) =
            account::login_launch(provider, Some(dir), Path::new("/bin/cli"));
        assert_eq!(program, PathBuf::from("/usr/bin/env"));
        let at = launched.iter().position(|arg| arg == "/bin/cli").unwrap();
        assert!(
            launched[..at].contains(&format!("{variable}=/accounts/clean")),
            "{provider}: {launched:?}"
        );
        assert_eq!(launched[at + 1..], args, "{provider}");
    }
    // The default account keeps the environment as it is.
    let (program, launched, env) = account::login_launch("claude", None, Path::new("/bin/cli"));
    assert_eq!(program, PathBuf::from("/bin/cli"));
    assert_eq!(launched, ["auth", "login"]);
    assert!(env.is_empty());
}

#[cfg(unix)]
#[test]
fn an_antigravity_sign_in_keeps_its_login_in_a_file_and_ignores_the_legacy_home() {
    use std::path::Path;
    let (_, launched, _) = account::login_launch(
        "antigravity",
        Some(Path::new("/accounts/clean")),
        Path::new("/bin/cli"),
    );
    let at = launched.iter().position(|arg| arg == "/bin/cli").unwrap();
    assert!(launched[..at].contains(&"AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1".to_owned()));
    let unset = launched
        .iter()
        .position(|arg| arg == "GEMINI_HOME")
        .unwrap();
    assert_eq!(launched[unset - 1], "-u");
    // The other CLIs keep their environment otherwise as it was.
    let (_, launched, _) = account::login_launch(
        "codex",
        Some(Path::new("/accounts/clean")),
        Path::new("/bin/cli"),
    );
    assert!(
        !launched
            .iter()
            .any(|arg| arg.contains("AGY_") || arg == "GEMINI_HOME")
    );
}

#[cfg(unix)]
#[test]
fn the_sign_in_names_the_folder_exactly_as_accounts_json_keeps_it() {
    use std::path::Path;
    let (root, temp) = (tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap());
    // A home reached through a symbolic link: the folder must be saved as the real path.
    let real = std::fs::canonicalize(temp.path()).unwrap().join("real");
    std::fs::create_dir(&real).unwrap();
    std::os::unix::fs::symlink(&real, temp.path().join("link")).unwrap();
    let home = temp.path().join("link");
    crate::accounts::create_clean(root.path(), &home, "claude", "干净", None).unwrap();
    let saved: serde_json::Value =
        serde_json::from_slice(&std::fs::read(root.path().join("accounts.json")).unwrap()).unwrap();
    let stored = saved["accounts"][0]["dir"].as_str().unwrap().to_owned();
    assert!(!stored.contains("/link/"), "{stored}");
    let registered = crate::accounts::read(root.path()).unwrap().remove(0);
    let (_, launched, _) =
        account::login_launch("claude", Some(&registered.dir), Path::new("/bin/cli"));
    // This is the string the service puts in CLAUDE_CONFIG_DIR for a dispatch: the file's `dir`.
    assert!(
        launched.contains(&format!("CLAUDE_CONFIG_DIR={stored}")),
        "{launched:?}"
    );
}

#[cfg(unix)]
#[test]
fn a_sign_in_terminal_is_no_agent_of_the_office() {
    use std::os::unix::fs::PermissionsExt;

    let temp = tempfile::tempdir().unwrap();
    let cli = temp.path().join("claude");
    std::fs::write(
        &cli,
        "#!/bin/sh\nprintf 'login:%s:%s' \"$*\" \"$CLAUDE_CONFIG_DIR\"; sleep 30\n",
    )
    .unwrap();
    std::fs::set_permissions(&cli, std::fs::Permissions::from_mode(0o700)).unwrap();
    let dir = temp.path().join("work");
    std::fs::create_dir_all(&dir).unwrap();
    let terminals = super::super::Terminals::default();
    let id = terminals
        .login(
            &super::super::LoginTarget {
                account: "a1",
                provider: "claude",
                dir: Some(&dir),
                cwd: temp.path(),
            },
            &cli,
            (100, 30),
        )
        .unwrap();
    let session = terminals.session(Some(id)).unwrap();
    let wanted = format!("login:auth login:{}", dir.display());
    let (text, _) = super::output_until(&session, &wanted);
    assert!(text.contains(&wanted), "{text:?}");
    // Nothing that lists or wakes agents knows it, and it ends when its page closes it.
    assert!(terminals.lock().open.is_empty());
    assert_eq!(terminals.lock().logins.len(), 1);
    assert_eq!(terminals.close(Some(id)).status, 200);
    assert!(terminals.session(Some(id)).is_none());

    // The default account runs `claude auth login` in the default environment and also stays out
    // of the office.
    let default_id = terminals
        .login(
            &super::super::LoginTarget {
                account: "default",
                provider: "claude",
                dir: None,
                cwd: temp.path(),
            },
            &cli,
            (100, 30),
        )
        .unwrap();
    let default_session = terminals.session(Some(default_id)).unwrap();
    let (default_text, _) = super::output_until(&default_session, "login:auth login:");
    assert!(
        default_text.contains("login:auth login:"),
        "{default_text:?}"
    );
    assert!(terminals.lock().open.is_empty());
    assert_eq!(terminals.lock().logins.len(), 1);
    assert_eq!(terminals.close(Some(default_id)).status, 200);
}

#[cfg(unix)]
#[test]
fn a_named_accounts_terminal_reports_only_its_own_default_model() {
    let root = tempfile::tempdir().unwrap();
    let named = root.path().join("named");
    let bare = root.path().join("bare");
    std::fs::create_dir_all(&named).unwrap();
    std::fs::create_dir_all(&bare).unwrap();
    std::fs::write(named.join("settings.json"), r#"{"model":"opus"}"#).unwrap();
    // The data root's published default must not stand in for an account that names none.
    std::fs::write(
        root.path().join(crate::detect::NATIVE_FILE),
        r#"{"version":1,"clis":{"claude":{"model":"sonnet"}}}"#,
    )
    .unwrap();
    let session = super::Session::start(super::shell("sleep 30"), 80, 24).unwrap();
    let terminals = super::super::Terminals::default();
    for (id, dir) in [(1, &named), (2, &bare)] {
        terminals.lock().open.push(super::Running {
            id,
            provider: "claude".to_owned(),
            cwd: std::env::temp_dir(),
            session: session.clone(),
            workspaces: Vec::new(),
            native: None,
            title_located: false,
            title_searched: None,
            started: std::time::SystemTime::now(),
            pending: 0,
            account: Some(active(dir.to_str().unwrap())),
            bot: None,
        });
    }
    let (_, open) = terminals.snapshot(root.path());
    assert_eq!(open[0].2["art_model"], "opus");
    assert!(open[1].2["art_model"].is_null());
    session.stop();
}
