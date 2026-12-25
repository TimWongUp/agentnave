#[cfg(any(unix, windows))]
use std::time::{Duration, Instant};

#[cfg(any(unix, windows))]
use portable_pty::CommandBuilder;

#[cfg(unix)]
use super::Terminals;
#[cfg(unix)]
use super::account::Login;
#[cfg(any(unix, windows))]
use super::session::Session;
use super::session::{KEPT, Output, parent_session_names};

/// Reads until `wanted` shows up in the output or the CLI exits, within a few seconds.
#[cfg(unix)]
fn output_until(session: &Session, wanted: &str) -> (String, Option<u32>) {
    let deadline = Instant::now() + Duration::from_secs(10);
    let (mut text, mut from) = (String::new(), 0);
    while Instant::now() < deadline {
        let chunk = session.read_view(from, Duration::from_millis(200), None);
        text.push_str(&String::from_utf8_lossy(&chunk.bytes));
        from = chunk.end;
        if text.contains(wanted) || chunk.exit.is_some() {
            return (text, chunk.exit);
        }
    }
    (text, session.exit())
}

fn parent_session(name: &str) -> bool {
    !parent_session_names([(name.into(), "1".into())]).is_empty()
}

/// Waits for the CLI to exit, reading whatever it still writes.
#[cfg(unix)]
fn exit_of(session: &Session) -> Option<u32> {
    output_until(session, "\u{0}").1
}

/// Waits up to `limit` for the CLI to exit, draining any remaining output.
#[cfg(any(unix, windows))]
fn wait_exit(session: &Session, limit: Duration) -> Option<u32> {
    let deadline = Instant::now() + limit;
    let mut from = 0;
    while Instant::now() < deadline {
        let left = deadline.saturating_duration_since(Instant::now());
        let chunk = session.read_view(from, left.min(Duration::from_millis(100)), None);
        from = chunk.end;
        if chunk.exit.is_some() {
            return chunk.exit;
        }
    }
    session.exit()
}

#[cfg(unix)]
fn shell(script: &str) -> CommandBuilder {
    let mut command = CommandBuilder::new("/bin/sh");
    command.args(["-c", script]);
    command.cwd(std::env::temp_dir());
    command
}

#[cfg(unix)]
#[test]
fn a_started_session_leads_its_own_session_and_has_a_controlling_terminal() {
    let session = Session::start(
        shell(
            "printf 'ids:%s:%s:%s:' \"$$\" \"$(ps -o pgid= -p $$ | tr -d ' ')\" \"$(ps -o stat= -p $$ | tr -d ' ')\"; tty; [ -r /dev/tty ] && printf 'ctty:ok\\n'",
        ),
        80,
        24,
    )
    .unwrap();
    let (text, exit) = output_until(&session, "ctty:ok");
    assert!(text.contains("ctty:ok"), "{text:?}");
    let line = text
        .split("ids:")
        .nth(1)
        .unwrap_or_else(|| panic!("missing ids in {text:?}"));
    let mut parts = line.split(':');
    let pid = parts.next().unwrap();
    let pgid = parts.next().unwrap();
    let stat = parts.next().unwrap();
    assert_eq!(pid, pgid, "child must lead its own process group: {text:?}");
    assert!(
        stat.contains('s'),
        "child must be a session leader (stat={stat:?}): {text:?}"
    );
    assert!(text.contains("/dev/"), "missing controlling tty: {text:?}");
    assert_eq!(exit.or_else(|| exit_of(&session)), Some(0));
}

#[cfg(target_os = "macos")]
#[test]
fn ensure_libnotify_initialized_is_idempotent() {
    super::session::ensure_libnotify_initialized();
    super::session::ensure_libnotify_initialized();
}

#[cfg(unix)]
#[test]
fn a_cli_reads_keys_and_its_output_and_exit_are_kept() {
    let session = Session::start(shell("printf ready; read line; echo got:$line"), 80, 24).unwrap();
    assert!(output_until(&session, "ready").0.contains("ready"));
    session.write(b"keys\r").unwrap();
    let (text, _) = output_until(&session, "got:keys");
    assert!(text.contains("got:keys"), "{text:?}");
    assert_eq!(exit_of(&session), Some(0));
    // A page that attaches later replays from the start.
    let replay = session.read_view(0, Duration::ZERO, None);
    assert_eq!(replay.start, 0);
    assert!(String::from_utf8_lossy(&replay.bytes).contains("got:keys"));
}

#[cfg(unix)]
#[test]
fn stop_hangs_up_the_cli_with_its_children() {
    let session = Session::start(shell("sleep 60 & printf started; wait"), 80, 24).unwrap();
    assert!(output_until(&session, "started").0.contains("started"));
    session.resize(100, 30).unwrap();
    session.stop();
    assert!(
        exit_of(&session).is_some(),
        "the CLI and the sleep holding the terminal must both end"
    );
}

#[cfg(unix)]
#[test]
fn stop_terminates_a_cli_and_children_that_ignore_sighup() {
    struct KillGroupOnDrop(Option<libc::pid_t>);
    impl Drop for KillGroupOnDrop {
        fn drop(&mut self) {
            if let Some(pgid) = self.0.filter(|&pid| pid > 0) {
                unsafe {
                    libc::kill(-pgid, libc::SIGKILL);
                }
            }
        }
    }

    let session = Session::start(
        shell("trap '' HUP; sleep 30 & printf 'started:%s:end\\n' \"$$\"; wait"),
        80,
        24,
    )
    .unwrap();
    let (text, _) = output_until(&session, ":end");
    let pgid: libc::pid_t = text
        .split("started:")
        .nth(1)
        .and_then(|rest| rest.split(":end").next())
        .and_then(|raw| raw.trim().parse().ok())
        .unwrap_or_else(|| panic!("missing shell pid in {text:?}"));
    let mut cleanup = KillGroupOnDrop(Some(pgid));

    session.stop();
    let exit = wait_exit(&session, Duration::from_secs(3));
    if exit.is_some() {
        // Already reaped by `Session::pump`; disarm the fallback killer.
        cleanup.0 = None;
    }
    assert!(
        exit.is_some(),
        "a CLI and child ignoring SIGHUP must still exit after stop()"
    );
}

#[cfg(windows)]
fn output_until_answering_dsr(session: &Session, wanted: &str) -> (String, Option<u32>) {
    let deadline = Instant::now() + Duration::from_secs(10);
    let (mut text, mut from, mut replied) = (String::new(), 0, 0usize);
    while Instant::now() < deadline {
        let chunk = session.read_view(from, Duration::from_millis(200), None);
        text.push_str(&String::from_utf8_lossy(&chunk.bytes));
        from = chunk.end;
        // ConPTY with PSEUDOCONSOLE_INHERIT_CURSOR asks for cursor position (`\x1b[6n`) and waits
        // for a reply before flushing child output; xterm.js answers this in the real UI.
        let queries = text.matches("\x1b[6n").count();
        while replied < queries {
            let _ = session.write(b"\x1b[1;1R");
            replied += 1;
        }
        if text.contains(wanted) || chunk.exit.is_some() {
            return (text, chunk.exit);
        }
    }
    (text, session.exit())
}

#[cfg(windows)]
#[test]
fn stop_terminates_a_cmd_shell_and_its_child_process() {
    use std::sync::Arc;
    use windows::Win32::Foundation::{CloseHandle, HANDLE, STILL_ACTIVE};
    use windows::Win32::System::Threading::{
        GetExitCodeProcess, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_TERMINATE,
        TerminateProcess,
    };

    struct StopSessionOnDrop(Arc<Session>);
    impl Drop for StopSessionOnDrop {
        fn drop(&mut self) {
            self.0.stop();
        }
    }

    struct ChildHandleGuard {
        handle: HANDLE,
        terminate_on_drop: bool,
    }

    impl ChildHandleGuard {
        fn open(pid: u32) -> Self {
            let handle = unsafe {
                OpenProcess(
                    PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE,
                    false,
                    pid,
                )
            }
            .unwrap_or_else(|err| panic!("failed to open child process {pid}: {err}"));
            Self {
                handle,
                terminate_on_drop: true,
            }
        }

        fn is_alive(&self) -> bool {
            let mut code = 0u32;
            let ok = unsafe { GetExitCodeProcess(self.handle, &mut code) }.is_ok();
            ok && code == STILL_ACTIVE.0.cast_unsigned()
        }
    }

    impl Drop for ChildHandleGuard {
        fn drop(&mut self) {
            if self.terminate_on_drop {
                unsafe {
                    let _ = TerminateProcess(self.handle, 1);
                }
            }
            unsafe {
                let _ = CloseHandle(self.handle);
            }
        }
    }

    let mut command = CommandBuilder::new("cmd.exe");
    command.args([
        "/c",
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "Write-Output ('ch' + 'ild:' + $PID + ':e' + 'nd'); Start-Sleep -Seconds 30",
    ]);
    command.cwd(std::env::temp_dir());

    let session = Session::start(command, 80, 24).unwrap();
    // Armed immediately on start so an early panic before reading child_pid still stops cmd.exe.
    let _session_guard = StopSessionOnDrop(session.clone());
    let (text, _) = output_until_answering_dsr(&session, ":end");
    let child_pid: u32 = text
        .split("child:")
        .nth(1)
        .and_then(|rest| rest.split(":end").next())
        .and_then(|raw| raw.trim().parse().ok())
        .unwrap_or_else(|| panic!("missing child pid in {text:?}"));
    // Hold an open handle before stop() so Windows cannot reuse child_pid while we inspect/clean it.
    let mut child_guard = ChildHandleGuard::open(child_pid);

    session.stop();
    let exit = wait_exit(&session, Duration::from_secs(4));
    let alive = child_guard.is_alive();
    if !alive {
        child_guard.terminate_on_drop = false;
    }
    assert!(
        exit.is_some(),
        "the cmd shell and its child holding ConPTY must both exit after stop()"
    );
    assert!(!alive, "child process {child_pid} must not survive stop()");
}

#[cfg(windows)]
#[test]
fn stop_returns_promptly_without_cursor_reply() {
    use std::sync::mpsc;

    let mut command = CommandBuilder::new("cmd.exe");
    command.args([
        "/c",
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "Start-Sleep -Seconds 30",
    ]);
    command.cwd(std::env::temp_dir());

    let session = Session::start(command, 80, 24).unwrap();
    // Do NOT answer ConPTY's initial `\x1b[6n` cursor-position query before stopping.
    let (done_tx, done_rx) = mpsc::channel();
    let stopper = session.clone();
    std::thread::spawn(move || {
        stopper.stop();
        let _ = done_tx.send(());
    });
    assert!(
        done_rx.recv_timeout(Duration::from_secs(5)).is_ok(),
        "stop() must return promptly even when \\x1b[6n was never answered"
    );
    let exit = wait_exit(&session, Duration::from_secs(5));
    assert!(
        exit.is_some(),
        "session must record exit even when stop() runs before \\x1b[6n is answered"
    );
}

#[test]
fn old_output_is_dropped_past_the_limit() {
    let mut output = Output::default();
    output.push(&vec![b'a'; KEPT]);
    output.push(b"tail");
    assert_eq!(output.start, 4);
    assert_eq!(output.end(), KEPT as u64 + 4);
}

fn text(chunk: &super::session::Chunk) -> String {
    String::from_utf8_lossy(&chunk.bytes).into_owned()
}

/// What a page has been handed is replay when it asks for it again, and it stops at the mark:
/// output that arrived while no page read is new, however early in the stream the page starts.
#[test]
fn a_replay_stops_at_the_watermark_and_later_output_is_new() {
    let mut output = Output::default();
    output.push(b"screen ");
    let first = output.take(0);
    assert!(!first.replay);
    assert_eq!((text(&first).as_str(), first.end), ("screen ", 7));

    // The page went away and the CLI asked a question meanwhile.
    output.push(b"query");
    let again = output.take(0);
    assert!(again.replay);
    assert_eq!((text(&again).as_str(), again.end), ("screen ", 7));
    let fresh = output.take(again.end);
    assert!(!fresh.replay);
    assert_eq!(text(&fresh), "query");

    // Everything handed out so far replays from the start, and nothing new follows.
    let all = output.take(0);
    assert!(all.replay);
    assert_eq!(text(&all), "screen query");
    assert!(output.take(all.end).bytes.is_empty());
}

/// Dropping old output keeps the mark where it was: the kept part of what was delivered replays,
/// what came after is new, and a mark that fell off the start leaves nothing to replay.
#[test]
fn the_watermark_survives_old_output_being_dropped() {
    let mut output = Output::default();
    output.push(&vec![b'a'; KEPT]);
    assert!(!output.take(0).replay);
    output.push(&[b'b'; 100]);
    let replay = output.take(0);
    assert!(replay.replay);
    assert_eq!((replay.start, replay.end), (100, KEPT as u64));
    assert_eq!(replay.bytes.len(), KEPT - 100);
    let fresh = output.take(replay.end);
    assert!(!fresh.replay);
    assert_eq!(fresh.bytes, vec![b'b'; 100]);

    // More output than is kept arrives before anyone reads: all of it is new.
    output.push(&vec![b'c'; KEPT + 10]);
    let all_new = output.take(0);
    assert!(!all_new.replay);
    assert_eq!(all_new.start, output.start);
}

/// The latest DECSET/DECRST 2031 counts, whether it comes alone or among other modes, and
/// however the output is cut into reads or trimmed afterwards.
#[test]
fn the_appearance_subscription_follows_the_latest_mode_2031() {
    let mut output = Output::default();
    let subscribed = |output: &mut Output| output.take(0).appearance;
    assert!(!subscribed(&mut output));
    output.push(b"\x1b[?2004;2031h");
    assert!(subscribed(&mut output));
    output.push(b"\x1b[?2031l");
    assert!(!subscribed(&mut output));
    // Cut anywhere in the sequence, including inside the number.
    for cut in 1..b"\x1b[?25;2031h".len() {
        let sequence = b"\x1b[?25;2031h";
        let mut split = Output::default();
        split.push(&sequence[..cut]);
        split.push(&sequence[cut..]);
        assert!(subscribed(&mut split), "cut at {cut}");
    }
    // Other numbers, other sequences and text that merely looks alike do not count.
    for ignored in [
        &b"\x1b[?12031h"[..],
        b"\x1b[?20310h",
        b"\x1b[2031h",
        b"\x1b[?2031$p",
        b"\x1b[?2031 h",
        b"2031h",
    ] {
        let mut other = Output::default();
        other.push(ignored);
        assert!(!subscribed(&mut other), "{ignored:?}");
    }
    // Subscribed, then far more output than is kept: the state stays.
    output.push(b"\x1b[?2031h");
    output.push(&vec![b'x'; KEPT * 2]);
    assert!(subscribed(&mut output));
}

/// The output route says whether the bytes are a replay and whether the CLI subscribes to
/// appearance changes, in headers that never touch the byte stream.
#[cfg(unix)]
#[test]
fn the_output_route_marks_replays_and_the_appearance_subscription() {
    let session =
        Session::start(shell("printf '\\033[?2004;2031hready'; sleep 30"), 80, 24).unwrap();
    assert!(output_until(&session, "ready").0.contains("ready"));
    let terminals = Terminals::default();
    terminals.lock().logins.push(Login {
        id: 1,
        account: "a1".to_owned(),
        session: session.clone(),
    });
    let header = |reply: &crate::response::Response, name: &str| {
        reply
            .headers
            .iter()
            .find(|(key, _)| *key == name)
            .map(|(_, value)| value.clone())
    };
    // output_until read it all, so the page asking from the start is a replay that ends there.
    let replay = terminals.output(Some(1), Some(0), Some("v1"));
    assert_eq!(header(&replay, "X-Terminal-Replay").as_deref(), Some("1"));
    assert_eq!(
        header(&replay, "X-Terminal-Appearance").as_deref(),
        Some("1")
    );
    let end = header(&replay, "X-Terminal-End").unwrap();

    // Whatever the CLI writes after that point is new, not a replay.
    session.stop();
    while session.exit().is_none() {
        std::thread::sleep(Duration::from_millis(20));
    }
    let live = terminals.output(Some(1), Some(end.parse().unwrap()), Some("v1"));
    assert_eq!(header(&live, "X-Terminal-Replay"), None);
}

#[test]
fn a_parent_session_is_not_passed_on_but_the_users_settings_are() {
    for name in [
        "CLAUDECODE",
        "CLAUDE_CODE_CHILD_SESSION",
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_SDK_HAS_HOST_AUTH_REFRESH",
        "CLAUDE_CODE_ACCOUNT_UUID",
        "CODEX_THREAD_ID",
        "GROK_SESSION_ID",
        "GROK_SANDBOX",
        "ANTIGRAVITY_CONVERSATION_ID",
        "ANTIGRAVITY_LS_ADDRESS",
        "ANTIGRAVITY_CSRF_TOKEN",
        "AGENTNAVE_HOST_SESSION_ID",
        "HERDR_PANE_ID",
        "HERDR_SESSION",
        "HERDR_SOCKET",
        "Herdr_Pane_Id",
        "T3CODE_THREAD_ID",
        "T3CODE_HOME",
        "T3code_Thread_Id",
        "T3_ACP_MCP_NODE",
        "T3_ACP_MCP_ENTRYPOINT",
        "ELECTRON_RUN_AS_NODE",
        "PWD",
        "OLDPWD",
        "TERM_PROGRAM",
    ] {
        assert!(parent_session(name), "{name}");
    }
    for name in [
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "CODEBUDDY_CONFIG_DIR",
        "ANTIGRAVITY_CLI_HOME",
        "HERDR",
        "MY_HERDR_FLAG",
        "T3CODE",
        "MY_T3CODE_FLAG",
        "HOME",
        "PATH",
    ] {
        assert!(!parent_session(name), "{name}");
    }

    let mut cmd = portable_pty::CommandBuilder::new("/bin/sh");
    cmd.env("HERDR_PANE_ID", "pane-1");
    cmd.env("HERDR_SESSION", "sess-1");
    cmd.env("T3CODE_THREAD_ID", "thread-1");
    cmd.env("T3CODE_HOME", "/tmp/t3");
    cmd.env("KEEP_ME", "ok");
    super::session::strip_parent_session(
        &mut cmd,
        [
            "HERDR_PANE_ID",
            "HERDR_SESSION",
            "T3CODE_THREAD_ID",
            "T3CODE_HOME",
            "KEEP_ME",
        ]
        .into_iter()
        .map(|name| (name.into(), "1".into())),
    );
    assert_eq!(cmd.get_env("HERDR_PANE_ID"), None);
    assert_eq!(cmd.get_env("HERDR_SESSION"), None);
    assert_eq!(cmd.get_env("T3CODE_THREAD_ID"), None);
    assert_eq!(cmd.get_env("T3CODE_HOME"), None);
    assert_eq!(cmd.get_env("KEEP_ME").and_then(|v| v.to_str()), Some("ok"));
}

#[test]
fn only_the_current_view_advances_the_replay_watermark() {
    let mut output = Output::default();
    output.push(b"screen ");
    output.register_view(Some("v1"));
    let initial = output.take_for(0, Some("v1"));
    assert!(!initial.replay);
    assert_eq!(initial.end, 7);

    // Page reloads: v2 becomes current and replays up to 7.
    output.register_view(Some("v2"));
    let replay = output.take_for(0, Some("v2"));
    assert!(replay.replay);
    assert_eq!(replay.end, 7);

    // New output arrives while v1's stale poll wakes up first: v1 gets bytes without moving watermark.
    output.push(b"\x1b[?996n");
    let stale = output.take_for(7, Some("v1"));
    assert!(!stale.replay);
    assert_eq!(text(&stale), "\x1b[?996n");

    // v2 reads from 7 and must still see it as new (not replay), advancing the watermark.
    let current = output.take_for(7, Some("v2"));
    assert!(!current.replay);
    assert_eq!(text(&current), "\x1b[?996n");

    // Even if v1 polls again later, it cannot reclaim currency or advance the watermark.
    output.push(b"tail");
    let stale_again = output.take_for(14, Some("v1"));
    assert_eq!(text(&stale_again), "tail");
    let current_tail = output.take_for(14, Some("v2"));
    assert!(!current_tail.replay);
    assert_eq!(text(&current_tail), "tail");
}

#[cfg(unix)]
#[test]
fn status_probe_is_answered_once_even_when_output_is_replayed() {
    let script = format!(
        "stty -echo -icanon min 1 time 0; printf '\\033]7501;?\\033\\\\'; dd bs=1 count={} 2>/dev/null | wc -c; printf ready; dd bs=1 count=1 2>/dev/null | od -An -t u1; printf done",
        super::status::REPLY.len()
    );
    let session = Session::start(shell(&script), 80, 24).unwrap();
    let (first, _) = output_until(&session, "ready");
    assert!(
        first.contains(&super::status::REPLY.len().to_string()),
        "{first:?}"
    );
    let replay = session.read_view(0, Duration::ZERO, None);
    assert!(replay.replay);
    session.write(b"z").unwrap();
    let (text, _) = output_until(&session, "done");
    assert!(text.contains("122"), "{text:?}");
}

#[test]
fn cleanup_legacy_artifacts_removes_derived_launches_and_push_without_following_symlinks() {
    let temp = tempfile::tempdir().unwrap();
    let config = temp.path().join("config");
    let root = temp.path().join("data");
    let target = temp.path().join("outside-target");
    std::fs::create_dir_all(&config).unwrap();
    std::fs::create_dir_all(root.join("push")).unwrap();
    std::fs::create_dir_all(&target).unwrap();
    std::fs::write(config.join("derived-launches.json"), "{}").unwrap();
    std::fs::write(config.join("keep.json"), "{}").unwrap();
    std::fs::write(root.join("push").join("123.json"), "{}").unwrap();
    std::fs::write(target.join("keep.txt"), "safe").unwrap();

    super::cleanup_legacy_artifacts_in(&config, &root, true);
    assert!(root.join("push").join("123.json").exists());

    super::cleanup_legacy_artifacts_in(&config, &root, false);
    assert!(!config.join("derived-launches.json").exists());
    assert!(config.join("keep.json").exists());
    assert!(!root.join("push").exists());

    #[cfg(unix)]
    {
        std::os::unix::fs::symlink(&target, root.join("push")).unwrap();
        super::cleanup_legacy_artifacts_in(&config, &root, false);
        assert!(std::fs::symlink_metadata(root.join("push")).is_err());
        assert!(target.join("keep.txt").exists());
    }
}

mod accounts;
