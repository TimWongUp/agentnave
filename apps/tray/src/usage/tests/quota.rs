use crate::usage::quota;
use serde_json::json;

const RESET: &str = "2026-12-05T20:20:00.213748+00:00";
const RESET_MS: i64 = 1_796_502_000_213;

#[test]
fn claude_reads_its_limits_and_leaves_out_unknown_kinds_and_broken_percentages() {
    let reply = json!({"subtype": "success", "request_id": "2", "response": {
        "rate_limits_available": true,
        "rate_limits": {"limits": [
            {"kind": "session", "percent": 85, "percent_precise": 84.3, "resets_at": RESET},
            {"kind": "weekly_all", "percent": 76, "resets_at": null},
            {"kind": "weekly_scoped", "percent": 12, "resets_at": RESET,
                "scope": {"model": {"display_name": "Fable"}}},
            {"kind": "weekly_all", "percent": 1_796_502_000, "resets_at": RESET},
            {"kind": "spend", "percent": 5, "resets_at": RESET},
        ]},
    }});
    let groups = quota::claude_groups(&reply).unwrap();
    assert_eq!(
        groups,
        vec![json!({"name": null, "windows": [
            {"minutes": 300, "model": null, "used_percent": 84.3, "resets_at": RESET_MS},
            {"minutes": 10080, "model": null, "used_percent": 76.0, "resets_at": null},
            {"minutes": 10080, "model": "Fable", "used_percent": 12.0, "resets_at": RESET_MS},
        ]})]
    );
    let api_key = json!({"subtype": "success", "response": {"rate_limits_available": false}});
    assert_eq!(
        quota::claude_groups(&api_key).unwrap_err(),
        "This account has no subscription quota"
    );
    assert!(quota::claude_groups(&json!({"subtype": "error", "error": "x"})).is_err());
}

#[test]
fn codex_puts_the_main_limit_first_and_converts_seconds() {
    let window = |used: i64, minutes: i64| json!({"usedPercent": used, "windowDurationMins": minutes, "resetsAt": 1_796_503_428});
    let reply = json!({"id": 2, "result": {
        "rateLimits": {"limitId": "codex", "primary": window(0, 300), "secondary": window(25, 10080)},
        "rateLimitsByLimitId": {
            "a-model": {"limitId": "a-model", "limitName": "GPT Fast", "primary": window(40, 300),
                "secondary": null},
            "codex": {"limitId": "codex", "limitName": null, "primary": window(0, 300),
                "secondary": window(25, 10080)},
        },
    }});
    let groups = quota::codex_groups(&reply).unwrap();
    let at = 1_796_503_428_000_i64;
    assert_eq!(
        groups,
        vec![
            json!({"name": null, "windows": [
                {"minutes": 300, "model": null, "used_percent": 0.0, "resets_at": at},
                {"minutes": 10080, "model": null, "used_percent": 25.0, "resets_at": at},
            ]}),
            json!({"name": "GPT Fast", "windows": [
                {"minutes": 300, "model": null, "used_percent": 40.0, "resets_at": at},
            ]}),
        ]
    );
    let only_main = json!({"id": 2, "result": {"rateLimits": {"primary": window(7, 300)}}});
    assert_eq!(quota::codex_groups(&only_main).unwrap().len(), 1);
    assert!(quota::codex_groups(&json!({"id": 2, "error": {"message": "no"}})).is_err());
}

#[test]
fn antigravity_turns_what_is_left_into_what_is_used_and_drops_the_epoch() {
    let reply = json!({"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
        {"name": "Gemini Models", "buckets": [
            {"window": "weekly", "remaining_fraction": 0.25, "reset_time": "2026-12-08T07:03:33Z"},
            {"window": "5h", "remaining_fraction": 1, "reset_time": "1970-01-01T00:00:00Z"},
        ]},
    ]}}});
    assert_eq!(
        quota::antigravity_groups(&reply).unwrap(),
        vec![json!({"name": "Gemini Models", "windows": [
            {"minutes": 10080, "model": null, "used_percent": 75.0, "resets_at": 1_796_713_413_000_i64},
            {"minutes": 300, "model": null, "used_percent": 0.0, "resets_at": null},
        ]})]
    );
    assert!(quota::antigravity_groups(&json!({"status": "ERROR"})).is_err());
}

#[cfg(unix)]
fn fake(dir: &std::path::Path, name: &str, script: &str) -> std::path::PathBuf {
    use std::os::unix::fs::PermissionsExt;
    let path = dir.join(name);
    std::fs::write(&path, format!("#!/bin/sh\n{script}")).unwrap();
    std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o700)).unwrap();
    path
}

fn target(provider: &'static str, program: std::path::PathBuf, dir: Option<&str>) -> quota::Target {
    quota::Target {
        provider,
        account: "default".to_owned(),
        label: None,
        dir: dir.map(std::path::PathBuf::from),
        program,
        spends: Vec::new(),
    }
}

#[cfg(windows)]
fn fake_cmd(dir: &std::path::Path, name: &str, script: &str) -> std::path::PathBuf {
    let path = dir.join(format!("{name}.cmd"));
    std::fs::write(&path, format!("@echo off\r\n{script}")).unwrap();
    path
}

#[cfg(unix)]
fn assert_processes_exited(pid_file: &std::path::Path, expected: usize) {
    let text = std::fs::read_to_string(pid_file)
        .unwrap_or_else(|err| panic!("expected pid file {}: {err}", pid_file.display()));
    let pids: Vec<libc::pid_t> = text
        .lines()
        .filter(|line| !line.trim().is_empty())
        .map(|line| {
            line.trim()
                .parse::<libc::pid_t>()
                .unwrap_or_else(|err| panic!("invalid pid {line:?}: {err}"))
        })
        .collect();
    assert!(
        pids.len() >= expected,
        "expected at least {expected} recorded PIDs, got {pids:?}"
    );
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
    loop {
        // SAFETY: kill(pid, 0) only checks process existence without sending a signal.
        let alive: Vec<_> = pids
            .iter()
            .copied()
            .filter(|&pid| unsafe { libc::kill(pid, 0) == 0 })
            .collect();
        if alive.is_empty() {
            return;
        }
        assert!(
            std::time::Instant::now() < deadline,
            "child processes {alive:?} should have been terminated"
        );
        std::thread::sleep(std::time::Duration::from_millis(20));
    }
}

/// The fake CLIs answer and then keep running, as the real ones do while stdin is open: the
/// query must return on the answer, not on the process ending.
#[cfg(unix)]
#[test]
fn claude_and_codex_are_asked_over_stdin_and_stopped_once_they_answer() {
    let temp = tempfile::tempdir().unwrap();
    let claude = fake(
        temp.path(),
        "claude",
        "case \"$*\" in *--strict-mcp-config*disableAllHooks*) ;; *) exit 9;; esac\n\
         read init; read usage\n\
         case \"$usage\" in *get_usage*) ;; *) exit 9;; esac\n\
         echo '{\"type\":\"system\",\"subtype\":\"init\"}'\n\
         printf '{\"type\":\"control_response\",\"response\":{\"subtype\":\"success\",\
         \"request_id\":\"2\",\"response\":{\"rate_limits_available\":true,\"rate_limits\":\
         {\"limits\":[{\"kind\":\"session\",\"percent\":%s,\"resets_at\":null}]}}}}\\n' \
         \"$([ \"$CLAUDE_CONFIG_DIR\" = /named ] && echo 9 || echo 1)\"\n\
         sleep 60\n",
    );
    let started = std::time::Instant::now();
    let named = quota::query(&target("claude", claude.clone(), Some("/named"))).unwrap();
    assert_eq!(named[0]["windows"][0]["used_percent"], 9.0);
    let default = quota::query(&target("claude", claude, None)).unwrap();
    assert_eq!(default[0]["windows"][0]["used_percent"], 1.0);

    let codex = fake(
        temp.path(),
        "codex",
        "[ \"$1\" = app-server ] || exit 9\n\
         read a; read b; read c\n\
         case \"$c\" in *rateLimits/read*) ;; *) exit 9;; esac\n\
         echo '{\"id\":1,\"result\":{}}'\n\
         echo '{\"id\":2,\"result\":{\"rateLimits\":{\"primary\":{\"usedPercent\":30,\
         \"windowDurationMins\":300,\"resetsAt\":null}}}}'\n\
         sleep 60\n",
    );
    let groups = quota::query(&target("codex", codex, None)).unwrap();
    assert_eq!(groups[0]["windows"][0]["used_percent"], 30.0);
    assert!(started.elapsed() < std::time::Duration::from_secs(20));

    let silent = fake(temp.path(), "quiet", "exit 0\n");
    assert_eq!(
        quota::query(&target("codex", silent, None)).unwrap_err(),
        "CLI returned no quota data"
    );
}

#[cfg(any(unix, windows))]
#[test]
fn antigravity_streams_without_trailing_newline_and_stops_process_tree() {
    let temp = tempfile::tempdir().unwrap();
    #[cfg(unix)]
    let pid_file = temp.path().join("agy.pids");
    #[cfg(unix)]
    let agy = fake(
        temp.path(),
        "agy",
        &format!(
            "[ \"$*\" = 'usage --json' ] && [ \"$AGY_CLI_DISABLE_AUTO_UPDATE\" = true ] || exit 9\n\
             sleep 60 &\n\
             desc=$!\n\
             printf '%s\\n%s\\n' \"$$\" \"$desc\" > '{}'\n\
             printf '%s' '{{\"status\":\"SUCCESS\",\"command\":{{\"data\":{{\"groups\":[{{\"name\":\"G\",\
             \"buckets\":[{{\"window\":\"5h\",\"remaining_fraction\":0.5,\"reset_time\":null}}]}}]}}}}}}'\n\
             wait\n",
            pid_file.display()
        ),
    );
    #[cfg(windows)]
    let agy = fake_cmd(
        temp.path(),
        "agy",
        "if not \"%*\"==\"usage --json\" exit /b 9\r\n\
         if not \"%AGY_CLI_DISABLE_AUTO_UPDATE%\"==\"true\" exit /b 9\r\n\
         <nul set /p ={\"status\":\"SUCCESS\",\"command\":{\"data\":{\"groups\":[{\"name\":\"G\",\"buckets\":[{\"window\":\"5h\",\"remaining_fraction\":0.5,\"reset_time\":null}]}]}}}\r\n\
         ping -n 30 127.0.0.1 >nul\r\n",
    );

    let started = std::time::Instant::now();
    let groups = quota::query(&target("antigravity", agy, None)).unwrap();
    assert_eq!(groups[0]["name"], "G");
    assert_eq!(groups[0]["windows"][0]["used_percent"], 50.0);
    assert!(
        started.elapsed() < std::time::Duration::from_secs(5),
        "should return immediately after JSON without waiting for newline or exit"
    );
    #[cfg(unix)]
    assert_processes_exited(&pid_file, 2);
}

#[cfg(any(unix, windows))]
#[test]
fn antigravity_reads_multiline_json_after_leading_noise_and_reports_invalid_output() {
    let temp = tempfile::tempdir().unwrap();
    #[cfg(unix)]
    let pid_file = temp.path().join("agy-pretty.pids");
    #[cfg(unix)]
    let multiline = fake(
        temp.path(),
        "agy-pretty",
        &format!(
            "echo $$ > '{}'\n\
             echo 'warning: startup {{broken}}'\n\
             cat <<'EOF'\n\
             {{\n\
               \"status\": \"SUCCESS\",\n\
               \"command\": {{\n\
                 \"data\": {{\n\
                   \"groups\": [\n\
                     {{\n\
                       \"name\": \"Pretty\",\n\
                       \"buckets\": [\n\
                         {{ \"window\": \"weekly\", \"remaining_fraction\": 0.25, \"reset_time\": null }}\n\
                       ]\n\
                     }}\n\
                   ]\n\
                 }}\n\
               }}\n\
             }}\n\
             EOF\n\
             sleep 60\n",
            pid_file.display()
        ),
    );
    #[cfg(windows)]
    let multiline = fake_cmd(
        temp.path(),
        "agy-pretty",
        "echo warning: startup {broken}\r\n\
         echo {\r\n\
         echo   \"status\": \"SUCCESS\",\r\n\
         echo   \"command\": {\r\n\
         echo     \"data\": {\r\n\
         echo       \"groups\": [\r\n\
         echo         {\r\n\
         echo           \"name\": \"Pretty\",\r\n\
         echo           \"buckets\": [\r\n\
         echo             { \"window\": \"weekly\", \"remaining_fraction\": 0.25, \"reset_time\": null }\r\n\
         echo           ]\r\n\
         echo         }\r\n\
         echo       ]\r\n\
         echo     }\r\n\
         echo   }\r\n\
         echo }\r\n\
         ping -n 30 127.0.0.1 >nul\r\n",
    );
    let started = std::time::Instant::now();
    let groups = quota::query(&target("antigravity", multiline, None)).unwrap();
    assert_eq!(groups[0]["name"], "Pretty");
    assert_eq!(groups[0]["windows"][0]["used_percent"], 75.0);
    assert!(
        started.elapsed() < std::time::Duration::from_secs(5),
        "should return immediately after multiline JSON without waiting for exit"
    );
    #[cfg(unix)]
    assert_processes_exited(&pid_file, 1);

    #[cfg(unix)]
    let old = fake(temp.path(), "old-agy", "echo 'unknown command'\n");
    #[cfg(windows)]
    let old = fake_cmd(temp.path(), "old-agy", "echo unknown command\r\n");
    assert_eq!(
        quota::query(&target("antigravity", old, None)).unwrap_err(),
        "CLI returned no quota data (requires agy 1.5.22 or later)"
    );
}

#[cfg(any(unix, windows))]
#[test]
fn antigravity_times_out_and_terminates_hanging_process_tree() {
    let temp = tempfile::tempdir().unwrap();
    #[cfg(unix)]
    let pid_file = temp.path().join("hang.pids");
    #[cfg(unix)]
    let hanging = fake(
        temp.path(),
        "hang-agy",
        &format!(
            "sleep 60 &\n\
             desc=$!\n\
             printf '%s\\n%s\\n' \"$$\" \"$desc\" > '{}'\n\
             wait\n",
            pid_file.display()
        ),
    );
    #[cfg(windows)]
    let hanging = fake_cmd(temp.path(), "hang-agy", "ping -n 30 127.0.0.1 >nul\r\n");

    let started = std::time::Instant::now();
    let err = quota::antigravity_with_limit(&hanging, std::time::Duration::from_millis(1200))
        .unwrap_err();
    assert_eq!(err, "Quota check timed out");
    assert!(
        started.elapsed() < std::time::Duration::from_secs(5),
        "timeout should abort promptly"
    );
    #[cfg(unix)]
    assert_processes_exited(&pid_file, 2);
}

#[test]
fn grok_uses_the_xai_sign_in_and_waits_for_the_cli_to_renew_an_expiring_one() {
    let now = 1_796_502_000_000_i64;
    let auth = json!({
        "cursor::session": {"key": "cursor-token"},
        "https://auth.x.ai::client": {"key": "xai-token", "user_id": "u1",
            "expires_at": "2026-12-05T21:20:00Z"},
    });
    assert_eq!(
        quota::grok_session(&auth, now).unwrap(),
        ("xai-token".to_owned(), Some("u1".to_owned()))
    );
    let cursor_only = json!({"cursor::session": {"key": "cursor-token"}});
    assert_eq!(
        quota::grok_session(&cursor_only, now).unwrap_err(),
        "Not signed in to Grok"
    );
    let expiring = json!({"https://auth.x.ai": {"key": "k", "expires_at": "2026-12-05T20:22:00Z"}});
    assert!(
        quota::grok_session(&expiring, now)
            .unwrap_err()
            .contains("expired")
    );
}

#[test]
fn grok_reads_the_period_credits_or_else_the_monthly_budget() {
    let weekly = json!({"config": {
        "currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY", "end": RESET},
        "creditUsagePercent": 89.0, "onDemandCap": {"val": 0},
        "billingPeriodEnd": "2026-12-07T04:30:25.708941+00:00",
    }});
    assert_eq!(
        quota::grok_groups(&weekly).unwrap(),
        vec![json!({"name": null, "windows": [
            {"minutes": 10080, "model": null, "used_percent": 89.0, "resets_at": RESET_MS},
        ]})]
    );
    let monthly =
        json!({"monthlyLimit": {"val": "40"}, "used": {"val": 10}, "billingPeriodEnd": RESET});
    assert_eq!(
        quota::grok_groups(&monthly).unwrap()[0]["windows"][0],
        json!({"minutes": 43200, "model": null, "used_percent": 25.0, "resets_at": RESET_MS})
    );
    let nothing = json!({"config": {"onDemandCap": {"val": 0}, "monthlyLimit": {"val": 0}}});
    assert_eq!(
        quota::grok_groups(&nothing).unwrap_err(),
        "Grok returned no quota data"
    );
}

/// The period counts what each account's own sessions spent since its week began: a clean
/// account's sessions count toward the account it shares, and so do the Claude Desktop sessions
/// of the account its folder signs in to; other accounts' and routed models' do not.
#[test]
fn a_period_counts_the_sessions_and_models_the_account_pays_for() {
    use crate::usage::{Event, db, period};
    let temp = tempfile::tempdir().unwrap();
    let conn = db::open_at_time(&temp.path().join("usage.db"), RESET_MS).unwrap();
    let now = RESET_MS;
    let from = now - 2 * 24 * 60 * 60_000;
    // The default folder signs in through the file beside it, whatever `.claude.json` it holds.
    let me = temp.path().join(".claude");
    let desktop = temp.path().join("desktop");
    std::fs::create_dir_all(&me).unwrap();
    std::fs::write(me.join(".claude.json"), r#"{"firstStartTime":"x"}"#).unwrap();
    std::fs::write(
        temp.path().join(".claude.json"),
        r#"{"oauthAccount":{"accountUuid":"acct-me"}}"#,
    )
    .unwrap();
    // "lent" logs to my folder, as Desktop's sessions do, but Desktop ran it as another account.
    for (account, file, session) in [
        ("acct-me", "local_1.json", "desk"),
        ("acct-other", "local_1.json", "desk-other"),
        ("acct-other", "local_2.json", "lent"),
    ] {
        let org = desktop
            .join("claude-code-sessions")
            .join(account)
            .join("org");
        std::fs::create_dir_all(&org).unwrap();
        std::fs::write(org.join(file), format!(r#"{{"cliSessionId":"{session}"}}"#)).unwrap();
    }
    // Saved as the scan saves them: native paths, with `\\` on Windows.
    let native = |parts: &str| {
        parts
            .split('/')
            .fold(temp.path().to_path_buf(), |path, part| path.join(part))
            .to_string_lossy()
            .into_owned()
    };
    for (path, provider) in [
        (native(".claude/projects/-p/own.jsonl"), "claude"),
        (native(".claude/projects/-p/lent.jsonl"), "claude"),
        (
            native("clean/projects/-p/side/subagents/agent-1.jsonl"),
            "claude",
        ),
        (native("other/projects/-p/theirs.jsonl"), "claude"),
        (
            native(
                "desktop/local-agent-mode-sessions/acct-me/org/local_9/.claude/projects/-p/agent.jsonl",
            ),
            "claude-desktop",
        ),
    ] {
        conn.execute(
            "INSERT INTO source_cursors VALUES (?1, ?2, 0, 0, 0, '', '')",
            rusqlite::params![path, provider],
        )
        .unwrap();
    }
    let event = |key: &str, provider: &str, root: &str, model: &str, ts: i64| Event {
        key: key.into(),
        provider: provider.into(),
        session: root.into(),
        root: root.into(),
        ts,
        model: model.into(),
        fresh: 100,
        output: 10,
        calls: 1,
        ..Event::default()
    };
    for e in [
        event("a", "claude", "own", "claude-opus-5-5", from + 1),
        event("b", "claude", "side", "claude-opus-5-5", from + 2),
        event("c", "claude", "theirs", "claude-opus-5-5", from + 3),
        event("d", "claude", "own", "claude-opus-5-5", from - 1),
        event("j", "claude", "lent", "claude-opus-5-5", from + 7),
        event("g", "claude-desktop", "desk", "claude-opus-5-5", from + 4),
        event("h", "claude-desktop", "agent", "claude-opus-5-5", from + 5),
        event(
            "i",
            "claude-desktop",
            "desk-other",
            "claude-opus-5-5",
            from + 6,
        ),
        event("e", "codex", "x", "gpt-6.2-sol", from + 1),
        event(
            "f",
            "codex",
            "x",
            "google/models/gemini-4-hydrogen",
            from + 1,
        ),
    ] {
        db::save(&conn, &e).unwrap();
    }
    let end = from + 7 * 24 * 60 * 60_000;
    let week = |name: Option<&str>, used: f64| {
        json!({"name": name, "windows": [
            {"minutes": 300, "model": null, "used_percent": 1.0, "resets_at": now},
            {"minutes": 10080, "model": null, "used_percent": used, "resets_at": end},
        ]})
    };
    let folders = [me, temp.path().join("clean")];
    let mut claude = vec![week(None, 40.0)];
    period::add(
        &conn,
        &period::Spender {
            provider: "claude",
            account: "personal",
            folders: &folders,
            desktop: std::slice::from_ref(&desktop),
        },
        &mut claude,
        now,
    );
    assert_eq!(claude[0]["period"]["from"], from);
    assert_eq!(claude[0]["period"]["tokens"], 440);
    // 40% used for 440 tokens: the whole week holds about 1,100, and the estimate is kept.
    assert_eq!(claude[0]["period"]["estimate"]["tokens"], 1100);
    let kept: (String, i64, i64) = conn
        .query_row(
            "SELECT account, period_end, estimate_tokens FROM quota_periods WHERE provider = 'claude'",
            [],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .unwrap();
    assert_eq!(
        kept,
        (
            "personal".to_owned(),
            (end + 30_000) / 60_000 * 60_000,
            1100
        )
    );
    // The same reset read a moment earlier is the same period.
    let mut again = vec![week(None, 40.0)];
    again[0]["windows"][1]["resets_at"] = json!(end - 400);
    period::add(
        &conn,
        &period::Spender {
            provider: "claude",
            account: "personal",
            folders: &folders,
            desktop: std::slice::from_ref(&desktop),
        },
        &mut again,
        now,
    );
    let rows: i64 = conn
        .query_row("SELECT COUNT(*) FROM quota_periods", [], |row| row.get(0))
        .unwrap();
    assert_eq!(rows, 1);
    let mut codex = vec![week(None, 5.0), week(Some("GPT Fast"), 5.0)];
    period::add(
        &conn,
        &period::Spender {
            provider: "codex",
            account: "default",
            folders: &[],
            desktop: &[],
        },
        &mut codex,
        now,
    );
    assert_eq!(codex[0]["period"]["tokens"], 110);
    assert!(
        codex[0]["period"]["estimate"].is_null(),
        "5% used is too little to tell"
    );
    assert!(codex[1].get("period").is_none());
}

#[test]
fn an_answer_without_any_window_is_a_failure() {
    let empty = vec![json!({"name": "Gemini", "windows": []})];
    assert_eq!(
        quota::with_windows(empty).unwrap_err(),
        "CLI returned no quota data"
    );
    assert!(quota::with_windows(vec![]).is_err());
    let some = vec![json!({"name": null, "windows": [{"minutes": 300}]})];
    assert!(quota::with_windows(some).is_ok());
}

#[test]
fn the_page_gets_the_address_masked() {
    assert_eq!(
        quota::masked("alice@example.com").as_deref(),
        Some("al***@example.com")
    );
    assert_eq!(quota::masked("a@b.c").as_deref(), Some("a***@b.c"));
    assert_eq!(quota::masked("no-at"), None);
    assert_eq!(quota::masked("@b.c"), None);
}

#[test]
fn the_snapshot_keeps_answered_accounts_and_names_codex_model_limits() {
    let claude = vec![json!({"name": null, "period": {"spent": 3}, "windows": [
        {"minutes": 10080, "model": "Opus", "used_percent": 100.0, "resets_at": RESET_MS},
    ]})];
    let codex = vec![
        json!({"name": null, "windows": [
            {"minutes": 300, "model": null, "used_percent": 100.0, "resets_at": RESET_MS},
        ]}),
        json!({"name": "GPT Fast", "windows": [
            {"minutes": 300, "model": null, "used_percent": 100.0, "resets_at": RESET_MS},
        ]}),
        json!({"name": null, "windows": [
            {"minutes": 300, "model": null, "used_percent": 100.0, "resets_at": RESET_MS},
        ]}),
    ];
    let document = quota::snapshot([
        ("claude", "work", 7, claude.as_slice()),
        ("codex", "default", 9, codex.as_slice()),
    ]);
    assert_eq!(
        document,
        json!({"version": 1, "accounts": [
            {"provider": "claude", "account": "work", "checked_at": 7, "groups": [
                {"name": null, "windows": [
                    {"minutes": 10080, "model": "Opus", "used_percent": 100.0, "resets_at": RESET_MS},
                ]},
            ]},
            {"provider": "codex", "account": null, "checked_at": 9, "groups": [
                {"name": null, "windows": [
                    {"minutes": 300, "model": null, "used_percent": 100.0, "resets_at": RESET_MS},
                ]},
                {"name": "GPT Fast", "windows": [
                    {"minutes": 300, "model": "GPT Fast", "used_percent": 100.0, "resets_at": RESET_MS},
                ]},
                {"name": null, "windows": []},
            ]},
        ]})
    );
}

#[test]
fn the_snapshot_replaces_the_whole_file() {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("quota.json");
    std::fs::write(&path, b"{\"version\": 1, \"accounts\": [{\"old\": true}]}").unwrap();
    let groups = vec![json!({"name": null, "windows": []})];
    let document = quota::snapshot([("codex", "default", 5, groups.as_slice())]);
    quota::write_snapshot(root.path(), &document).unwrap();
    let written: serde_json::Value =
        serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    assert_eq!(written, document);
    // Only quota.json is left: the temporary sibling was renamed over it.
    let names: Vec<_> = std::fs::read_dir(root.path())
        .unwrap()
        .map(|entry| entry.unwrap().file_name())
        .collect();
    assert_eq!(names, vec![std::ffi::OsString::from("quota.json")]);
}

#[test]
fn a_claude_model_window_without_its_model_name_is_left_out() {
    let reply = json!({"subtype": "success", "response": {
        "rate_limits_available": true,
        "rate_limits": {"limits": [
            {"kind": "weekly_all", "percent": 20, "resets_at": RESET},
            {"kind": "weekly_scoped", "percent": 100, "resets_at": RESET, "scope": {}},
        ]},
    }});
    assert_eq!(
        quota::claude_groups(&reply).unwrap(),
        vec![json!({"name": null, "windows": [
            {"minutes": 10080, "model": null, "used_percent": 20.0, "resets_at": RESET_MS},
        ]})]
    );
}

#[test]
fn claude_reads_the_newer_usage_windows_and_their_model_scoped_ones() {
    let reply = json!({"subtype": "success", "response": {
        "rate_limits_available": true,
        "rate_limits": {
            "five_hour": {"utilization": 41.5, "resets_at": RESET},
            "seven_day": {"utilization": 12, "resets_at": null},
            "model_scoped": [
                {"display_name": "Opus", "utilization": 100, "resets_at": RESET},
                {"display_name": "", "utilization": 3, "resets_at": RESET},
                {"display_name": "Sonnet", "utilization": null, "resets_at": RESET},
            ],
            "extra_usage": {"is_enabled": true, "utilization": 80},
        },
    }});
    assert_eq!(
        quota::claude_groups(&reply).unwrap(),
        vec![json!({"name": null, "windows": [
            {"minutes": 300, "model": null, "used_percent": 41.5, "resets_at": RESET_MS},
            {"minutes": 10080, "model": null, "used_percent": 12.0, "resets_at": null},
            {"minutes": 10080, "model": "Opus", "used_percent": 100.0, "resets_at": RESET_MS},
        ]})]
    );
}

#[test]
fn claude_tells_no_subscription_apart_from_a_failed_answer() {
    let none = json!({"subtype": "success", "response": {"rate_limits_available": false}});
    assert_eq!(
        quota::claude_groups(&none).unwrap_err(),
        quota::NO_SUBSCRIPTION
    );
    // Available, but nothing readable: a failure, which keeps the last answer.
    let empty = json!({"subtype": "success", "response": {"rate_limits_available": true}});
    let groups = quota::claude_groups(&empty).unwrap();
    assert_eq!(
        quota::with_windows(groups).unwrap_err(),
        "CLI returned no quota data"
    );
}

#[test]
fn codex_falls_back_on_the_plan_for_window_lengths_and_reads_the_individual_limit() {
    let at = 1_796_503_428_i64;
    let reply = |plan: &str| {
        json!({"id": 2, "result": {"rateLimits": {
            "limitId": "codex", "planType": plan,
            "primary": {"usedPercent": 10, "resetsAt": at},
            "secondary": {"usedPercent": 20, "resetsAt": at},
            "individualLimit": {"remainingPercent": 35, "resetsAt": at},
        }}})
    };
    let ms = at * 1000;
    assert_eq!(
        quota::codex_groups(&reply("plus")).unwrap(),
        vec![json!({"name": null, "windows": [
            {"minutes": 300, "model": null, "used_percent": 10.0, "resets_at": ms},
            {"minutes": 10080, "model": null, "used_percent": 20.0, "resets_at": ms},
            {"minutes": 43200, "model": null, "used_percent": 65.0, "resets_at": ms},
        ]})]
    );
    let free = quota::codex_groups(&reply("free")).unwrap();
    assert_eq!(free[0]["windows"][0]["minutes"], 43200);
    assert_eq!(free[0]["windows"][1]["minutes"], 10080);
    let go = quota::codex_groups(&reply("go")).unwrap();
    assert_eq!(go[0]["windows"][0]["minutes"], 43200);
}

fn entry(groups: Vec<serde_json::Value>, at: i64) -> quota::Entry {
    quota::Entry {
        checked_at: at,
        answered_at: at,
        groups,
        ..quota::Entry::default()
    }
}

#[test]
fn a_failed_look_keeps_the_last_answer_and_its_time() {
    let now = RESET_MS - 60_000;
    let groups = vec![json!({"name": null, "windows": [
        {"minutes": 300, "model": null, "used_percent": 40.0, "resets_at": RESET_MS},
        {"minutes": 10080, "model": null, "used_percent": 30.0, "resets_at": now - 1},
    ]})];
    let before = entry(groups, now - 600_000);
    let after = quota::settle(&before, Err("Quota check timed out".to_owned()), now);
    assert_eq!(after.checked_at, now);
    assert_eq!(after.answered_at, now - 600_000);
    assert_eq!(after.error.as_deref(), Some("Quota check timed out"));
    assert_eq!(after.error_code.as_deref(), Some("quota.timeout"));
    assert!(!after.unsupported);
    // The window whose reset has passed no longer says anything and goes.
    assert_eq!(
        after.groups,
        vec![json!({"name": null, "windows": [
            {"minutes": 300, "model": null, "used_percent": 40.0, "resets_at": RESET_MS},
        ]})]
    );
    // The snapshot keeps the kept answer, at the time it was answered.
    let document = quota::snapshot([(
        "claude",
        "default",
        after.answered_at,
        after.groups.as_slice(),
    )]);
    assert_eq!(document["accounts"][0]["checked_at"], now - 600_000);

    // Nothing to keep: a plain failure.
    let empty = quota::settle(&quota::Entry::default(), Err("查询超时".to_owned()), now);
    assert_eq!((empty.answered_at, empty.groups.len()), (0, 0));
    // No subscription keeps nothing, and says so apart.
    let none = quota::settle(&before, Err(quota::NO_SUBSCRIPTION.to_owned()), now);
    assert!(none.unsupported && none.groups.is_empty() && none.answered_at == 0);
    // An answer replaces everything.
    let fresh = vec![json!({"name": null, "windows": [{"minutes": 300}]})];
    let answered = quota::settle(&after, Ok(fresh.clone()), now + 1);
    assert_eq!(answered, entry(fresh, now + 1));
}

#[test]
fn the_cache_starts_from_the_last_snapshot() {
    let now = RESET_MS - 60_000;
    let claude = vec![json!({"name": null, "windows": [
        {"minutes": 300, "model": null, "used_percent": 100.0, "resets_at": RESET_MS},
        {"minutes": 10080, "model": null, "used_percent": 50.0, "resets_at": now - 1},
    ]})];
    let codex = vec![
        json!({"name": null, "windows": [
            {"minutes": 300, "model": null, "used_percent": 5.0, "resets_at": RESET_MS},
        ]}),
        json!({"name": "GPT Fast", "windows": [
            {"minutes": 300, "model": null, "used_percent": 7.0, "resets_at": RESET_MS},
        ]}),
    ];
    let expired = vec![json!({"name": null, "windows": [
        {"minutes": 300, "model": null, "used_percent": 100.0, "resets_at": now - 1},
    ]})];
    let document = quota::snapshot([
        ("claude", "work", now - 120_000, claude.as_slice()),
        ("codex", "default", now + 5_000, codex.as_slice()),
        ("grok", "default", now - 1, expired.as_slice()),
    ]);
    let warmed = quota::warmed(&document, now);
    assert_eq!(
        warmed.keys().collect::<Vec<_>>(),
        vec!["claude:work", "codex:default"],
        "an account whose every window has reset is not kept"
    );
    assert_eq!(
        warmed["claude:work"],
        entry(
            vec![json!({"name": null, "windows": [
                {"minutes": 300, "model": null, "used_percent": 100.0, "resets_at": RESET_MS},
            ]})],
            now - 120_000
        )
    );
    // The Codex limit's name is its model only in the snapshot; a time ahead is taken as now.
    assert_eq!(warmed["codex:default"], entry(codex.clone(), now));
    // Written back, it is the same snapshot.
    let again = quota::snapshot([(
        "codex",
        "default",
        now,
        warmed["codex:default"].groups.as_slice(),
    )]);
    assert_eq!(
        again["accounts"][0]["groups"],
        document["accounts"][1]["groups"]
    );
    assert!(quota::warmed(&json!({"version": 2, "accounts": []}), now).is_empty());
    assert!(quota::warmed(&json!({"accounts": "x"}), now).is_empty());
}

#[test]
fn a_preview_build_never_reads_the_data_roots_snapshot() {
    let root = tempfile::tempdir().unwrap();
    let groups = vec![json!({"name": null, "windows": [{"minutes": 300, "used_percent": 1.0}]})];
    let document = quota::snapshot([("codex", "default", 5, groups.as_slice())]);
    quota::write_snapshot(root.path(), &document).unwrap();
    assert_eq!(quota::load_snapshot(root.path(), false), Some(document));
    assert_eq!(quota::load_snapshot(root.path(), true), None);
    let missing = tempfile::tempdir().unwrap();
    assert_eq!(quota::load_snapshot(missing.path(), false), None);
}
