use super::super::account;

#[cfg(unix)]
fn active(dir: &str) -> account::Active {
    account::Active {
        id: "a1".to_owned(),
        label: "工作".to_owned(),
        dir: std::path::PathBuf::from(dir),
    }
}

#[test]
fn a_chat_runs_as_its_account_and_a_removed_or_foreign_one_is_refused() {
    let root = tempfile::tempdir().unwrap();
    let home = tempfile::tempdir().unwrap();
    let made = crate::accounts::create(root.path(), home.path(), "工作").unwrap();
    let found = account::resolve_in(root.path(), "claude", Some("a1"))
        .unwrap()
        .unwrap();
    assert_eq!((found.id.as_str(), found.dir), ("a1", made.dir));
    // No account named, or an empty name, is the default account.
    assert_eq!(account::resolve_in(root.path(), "claude", None), Ok(None));
    assert_eq!(
        account::resolve_in(root.path(), "claude", Some("")),
        Ok(None)
    );
    assert!(account::resolve_in(root.path(), "claude", Some("a9")).is_err());
    assert!(account::resolve_in(root.path(), "codex", Some("a1")).is_err());
    // A clean account is no account a terminal runs as.
    crate::accounts::create_clean(root.path(), home.path(), "claude", "干净", None).unwrap();
    assert!(account::resolve_in(root.path(), "claude", Some("a2")).is_err());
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
fn a_named_account_starts_through_env_so_a_login_shell_cannot_overwrite_it() {
    use portable_pty::CommandBuilder;
    use std::path::PathBuf;

    let (program, args, env) = account::launch_as(
        &active("/accounts/work"),
        PathBuf::from("/bin/sh"),
        vec![
            "-c".to_owned(),
            "printf 'dir:%s token:%s.' \"$CLAUDE_CONFIG_DIR\" \"$CLAUDE_CODE_OAUTH_TOKEN\""
                .to_owned(),
        ],
    );
    assert_eq!(program, PathBuf::from("/usr/bin/env"));
    let at = args.iter().position(|arg| arg == "/bin/sh").unwrap();
    assert_eq!(args[at - 1], "CLAUDE_CONFIG_DIR=/accounts/work");
    let mut command = CommandBuilder::new(program);
    command.args(args);
    command.cwd(std::env::temp_dir());
    // What a shell startup file would have exported before the CLI runs.
    command.env("CLAUDE_CONFIG_DIR", "/from/rc");
    command.env("CLAUDE_CODE_OAUTH_TOKEN", "from-rc");
    for (name, value) in env {
        command.env(name, value);
    }
    let session = super::Session::start(command, 80, 24).unwrap();
    let (text, _) = super::output_until(&session, "dir:/accounts/work token:.");
    assert!(text.contains("dir:/accounts/work token:."), "{text:?}");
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

#[test]
fn the_workspace_owner_account_is_read_once_the_history_has_the_column() {
    let root = tempfile::tempdir().unwrap();
    let db = crate::db::create(root.path());
    db.execute(
        "INSERT INTO workspaces (id, owner, owner_host) VALUES ('s-a', 's-a', 'claude'), \
         ('s-b', 's-b', 'claude')",
        [],
    )
    .unwrap();
    // A history from before schema 5 names no account.
    let column: bool = db
        .query_row(
            "SELECT EXISTS (SELECT 1 FROM pragma_table_info('workspaces') WHERE name = 'owner_account')",
            [],
            |row| row.get(0),
        )
        .unwrap();
    if !column {
        assert_eq!(super::super::links::owner_account(root.path(), "s-a"), None);
        db.execute("ALTER TABLE workspaces ADD COLUMN owner_account TEXT", [])
            .unwrap();
    }
    db.execute(
        "UPDATE workspaces SET owner_account = 'a1' WHERE id = 's-a'",
        [],
    )
    .unwrap();
    let owner = |workspace| super::super::links::owner_account(root.path(), workspace);
    assert_eq!(owner("s-a").as_deref(), Some("a1"));
    assert_eq!(owner("s-b"), None);
    assert_eq!(owner("s-missing"), None);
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

#[cfg(unix)]
#[test]
fn bot_launch_injects_clean_account_env_while_normal_resolve_excludes_clean_accounts() {
    let root = tempfile::tempdir().unwrap();
    let clean_claude = root.path().join("clean-claude");
    let clean_codex = root.path().join("clean-codex");
    let clean_agy = root.path().join("clean-agy");
    let bot_dir = root.path().join("bot-home");
    for d in [&clean_claude, &clean_codex, &clean_agy, &bot_dir] {
        std::fs::create_dir_all(d).unwrap();
    }
    std::fs::write(
        root.path().join("accounts.json"),
        serde_json::json!({
            "version": 1,
            "accounts": [
                {"id": "c1", "provider": "claude", "label": "C1", "dir": clean_claude, "managed": true, "kind": "clean"},
                {"id": "c2", "provider": "codex", "label": "C2", "dir": clean_codex, "managed": true, "kind": "clean"},
                {"id": "c3", "provider": "antigravity", "label": "C3", "dir": clean_agy, "managed": true, "kind": "clean"}
            ]
        })
        .to_string(),
    )
    .unwrap();
    // Normal terminal resolution still rejects clean accounts.
    assert!(account::resolve_in(root.path(), "claude", Some("c1")).is_err());

    // Claude clean bot launch
    let (program, args, _) = account::bot_launch(
        "claude",
        &clean_claude,
        std::path::PathBuf::from("/bin/sh"),
        vec!["-c".into(), "true".into()],
    );
    assert_eq!(program, std::path::PathBuf::from("/usr/bin/env"));
    assert!(args.contains(&format!("CLAUDE_CONFIG_DIR={}", clean_claude.display())));

    // Codex clean bot launch
    let (_, args, _) = account::bot_launch(
        "codex",
        &clean_codex,
        std::path::PathBuf::from("/bin/sh"),
        vec!["-c".into(), "true".into()],
    );
    assert!(args.contains(&format!("CODEX_HOME={}", clean_codex.display())));

    // Antigravity clean bot launch sets HOME + AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1 and unsets GEMINI_HOME.
    let (_, args, _) = account::bot_launch(
        "antigravity",
        &clean_agy,
        std::path::PathBuf::from("/bin/sh"),
        vec!["-c".into(), "true".into()],
    );
    assert!(args.contains(&format!("HOME={}", clean_agy.display())));
    assert!(args.contains(&"AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1".to_owned()));
    assert!(args.windows(2).any(|w| w == ["-u", "GEMINI_HOME"]));

    // start_bot rejects unknown bot or non-clean account.
    let terminals = super::super::Terminals::default();
    assert_eq!(
        terminals
            .start_bot(root.path(), "missing", None, None, false)
            .status,
        404
    );
    std::fs::write(
        root.path().join("bots.json"),
        serde_json::json!({
            "version": 1,
            "bots": [{
                "id": "b1",
                "description": "Bot",
                "provider": "claude",
                "account": "missing-acc",
                "model": "sonnet",
                "dir": bot_dir
            }]
        })
        .to_string(),
    )
    .unwrap();
    assert_eq!(
        terminals
            .start_bot(root.path(), "b1", None, None, false)
            .status,
        409
    );

    // Restarting an exited Bot terminal re-enters `start_bot` (never falling back to `clean: false`).
    let exited = super::Session::start(super::shell("true"), 80, 24).unwrap();
    assert!(super::exit_of(&exited).is_some());
    terminals.lock().open.push(super::Running {
        id: 77,
        provider: "codex".to_owned(),
        cwd: bot_dir.clone(),
        session: exited,
        workspaces: Vec::new(),
        native: None,
        title_located: false,
        title_searched: None,
        started: std::time::SystemTime::now(),
        pending: 0,
        account: Some(active(clean_codex.to_str().unwrap())),
        bot: Some((root.path().to_path_buf(), "b1".to_owned())),
    });
    let attach = super::super::Attach::of("cols=80&rows=24");
    // Because b1's clean account is missing, restart must refuse with 409 via `start_bot`
    // instead of relaunching with `clean: false`.
    let restarted = terminals.restart(Some(77), &attach);
    assert_eq!(restarted.status, 409);
}
