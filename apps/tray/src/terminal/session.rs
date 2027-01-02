//! One CLI running in a pseudo-terminal, and the recent output a page replays when it attaches.

use std::collections::VecDeque;
use std::ffi::{OsStr, OsString};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread;
use std::time::{Duration, Instant};

use portable_pty::{ChildKiller, CommandBuilder, MasterPty, PtySize, native_pty_system};

use super::{modes, status};

/// The output kept for a page that attaches later: enough for a full screen and some scrollback.
pub(super) const KEPT: usize = 1 << 20;
const READ_CHUNK: usize = 16 * 1024;

/// What to start: the CLI's executable, its arguments, where, and the page's size in cells.
pub(crate) struct Launch {
    pub program: PathBuf,
    pub args: Vec<String>,
    pub env: Vec<(String, String)>,
    pub cwd: PathBuf,
    pub cols: u16,
    pub rows: u16,
}

/// Output from `from` on: the bytes start at `start`, which is later than `from` when older
/// output was already dropped, and `end` is where the next read continues.
pub(crate) struct Chunk {
    pub start: u64,
    pub end: u64,
    pub bytes: Vec<u8>,
    pub exit: Option<u32>,
    /// The bytes were already delivered to a page before, so a page replaying them must not
    /// answer the terminal queries in them. A replay ends at the watermark, never past it.
    pub replay: bool,
    /// Whether the CLI currently subscribes to appearance changes (mode 2031).
    pub appearance: bool,
}

/// Maximum number of distinct view IDs remembered per session.
const MAX_VIEWS: usize = 64;

#[derive(Default)]
pub(super) struct Output {
    kept: VecDeque<u8>,
    /// The offset of the first kept byte in everything the CLI wrote.
    pub(super) start: u64,
    exit: Option<u32>,
    /// Where the output handed to a page so far ends: the watermark between replay and new.
    delivered: u64,
    /// Ordered view IDs seen so far; only the back (latest) advances `delivered`.
    views: VecDeque<String>,
    modes: modes::Tracker,
    status: status::Tracker,
}

impl Output {
    pub(super) fn end(&self) -> u64 {
        self.start + self.kept.len() as u64
    }

    pub(super) fn push(&mut self, bytes: &[u8]) {
        self.modes.feed(bytes);
        self.kept.extend(bytes);
        let over = self.kept.len().saturating_sub(KEPT);
        self.kept.drain(..over);
        self.start += over as u64;
    }

    pub(super) fn register_view(&mut self, view: Option<&str>) {
        let Some(id) = view.filter(|v| !v.is_empty()) else {
            return;
        };
        if self.views.iter().any(|seen| seen == id) {
            return;
        }
        if self.views.len() >= MAX_VIEWS {
            self.views.pop_front();
        }
        self.views.push_back(id.to_owned());
    }

    fn is_current(&self, view: Option<&str>) -> bool {
        match (view.filter(|v| !v.is_empty()), self.views.back()) {
            (Some(id), Some(latest)) => id == latest,
            (None, None) => true,
            _ => false,
        }
    }

    /// Output after `from`. What lies before the watermark was delivered already and comes back
    /// as a replay that stops at it; anything after is new, and handing it over to the current
    /// view moves the watermark.
    pub(super) fn take_for(&mut self, from: u64, view: Option<&str>) -> Chunk {
        let start = from.clamp(self.start, self.end());
        let replay = start < self.delivered;
        let end = if replay { self.delivered } else { self.end() };
        let skip = usize::try_from(start - self.start).unwrap_or(usize::MAX);
        let len = usize::try_from(end - start).unwrap_or(usize::MAX);
        if self.is_current(view) {
            self.delivered = self.delivered.max(end);
        }
        Chunk {
            start,
            end,
            bytes: self.kept.iter().skip(skip).take(len).copied().collect(),
            exit: self.exit,
            replay,
            appearance: self.modes.appearance(),
        }
    }

    #[cfg(test)]
    pub(super) fn take(&mut self, from: u64) -> Chunk {
        self.take_for(from, None)
    }
}

pub(crate) struct Session {
    master: Mutex<Option<Box<dyn MasterPty + Send>>>,
    writer: Mutex<Option<Box<dyn Write + Send>>>,
    killer: Mutex<Box<dyn ChildKiller + Send + Sync>>,
    #[cfg(any(unix, windows))]
    pid: Option<u32>,
    output: Mutex<Output>,
    changed: Condvar,
}

/// Completes `libsystem_notify`'s lazy `_os_alloc_once` initialization before the first `fork()`.
///
/// `portable-pty` registers a `pre_exec` hook (`setsid`, `TIOCSCTTY`, fd cleanup), which forces
/// `std::process::Command` down the `fork` + `exec` path. On macOS, `libSystem_atfork_child` calls
/// `_notify_fork_child` without a matching `atfork_prepare` hook; if another thread is inside
/// `libsystem_notify`'s first `_os_alloc_once` at the moment of `fork()`, the child aborts
/// pre-exec (`BUG IN CLIENT OF LIBPLATFORM: os_once_t is corrupt` / `SIGKILL`), closing the
/// error pipe with EOF so `spawn_command` mistakenly reports success.
///
/// `notify_is_valid_token` is a public `<notify.h>` API exported by `libSystem` with no IPC or
/// side effects that enters the exact same `_os_alloc_once` slot as `_notify_fork_child`.
#[cfg(target_os = "macos")]
pub(super) fn ensure_libnotify_initialized() {
    use std::sync::Once;

    unsafe extern "C" {
        fn notify_is_valid_token(val: libc::c_int) -> bool;
    }

    static INIT: Once = Once::new();
    INIT.call_once(|| {
        // SAFETY: `notify_is_valid_token` is a thread-safe public C function in `<notify.h>`
        // (`libSystem`) that accepts any integer token and allocates no caller-owned resources.
        let _ = unsafe { notify_is_valid_token(0) };
    });
}

impl Session {
    pub(crate) fn spawn(launch: &Launch) -> Result<Arc<Self>, String> {
        let mut command = command(&launch.program, &launch.args, &launch.cwd);
        for (name, value) in &launch.env {
            command.env(name, value);
        }
        Self::start(command, launch.cols, launch.rows)
    }

    pub(super) fn start(
        command: CommandBuilder,
        cols: u16,
        rows: u16,
    ) -> Result<Arc<Self>, String> {
        #[cfg(target_os = "macos")]
        ensure_libnotify_initialized();

        let pair = native_pty_system()
            .openpty(size(cols, rows))
            .map_err(|error| {
                format!(
                    "{}{error}",
                    crate::preferences::general::text(
                        "无法创建终端：",
                        "Failed to create terminal: "
                    )
                )
            })?;
        let child = pair.slave.spawn_command(command).map_err(|error| {
            format!(
                "{}{error}",
                crate::preferences::general::text("无法启动 CLI：", "Failed to start CLI: ")
            )
        })?;
        // Only the CLI holds the terminal's other end, so reading ends once it and its children exit.
        drop(pair.slave);
        let reader = pair
            .master
            .try_clone_reader()
            .map_err(|error| error.to_string())?;
        let writer = pair.master.take_writer().map_err(|e| e.to_string())?;
        let session = Arc::new(Self {
            killer: Mutex::new(child.clone_killer()),
            #[cfg(any(unix, windows))]
            pid: child.process_id(),
            master: Mutex::new(Some(pair.master)),
            writer: Mutex::new(Some(writer)),
            output: Mutex::default(),
            changed: Condvar::new(),
        });
        let pump = session.clone();
        thread::spawn(move || pump.pump(reader, child));
        Ok(session)
    }

    /// Keeps what the CLI writes until it closes the terminal, then records how it exited.
    fn pump(&self, mut reader: Box<dyn Read + Send>, mut child: Box<dyn portable_pty::Child>) {
        let mut buffer = vec![0; READ_CHUNK];
        // macOS reports the closed terminal as an error rather than end of file.
        while let Ok(read @ 1..) = reader.read(&mut buffer) {
            let mut output = self.output();
            let queries = output.status.feed(&buffer[..read]);
            output.push(&buffer[..read]);
            drop(output);
            for _ in 0..queries {
                let _ = self.write(status::REPLY);
            }
            self.changed.notify_all();
        }
        let code = child.wait().map_or(1, |status| status.exit_code());
        self.output().exit = Some(code);
        self.changed.notify_all();
    }

    fn output(&self) -> MutexGuard<'_, Output> {
        self.output
            .lock()
            .unwrap_or_else(|poison| poison.into_inner())
    }

    /// Output after `from` for a specific page `view`; only the latest view advances the watermark.
    pub(crate) fn read_view(&self, from: u64, wait: Duration, view: Option<&str>) -> Chunk {
        let deadline = Instant::now() + wait;
        let mut output = self.output();
        output.register_view(view);
        while output.end() <= from && output.exit.is_none() {
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                break;
            }
            output = self
                .changed
                .wait_timeout(output, left)
                .unwrap_or_else(|poison| poison.into_inner())
                .0;
        }
        output.take_for(from, view)
    }

    pub(crate) fn exit(&self) -> Option<u32> {
        self.output().exit
    }

    pub(crate) fn write(&self, bytes: &[u8]) -> Result<(), String> {
        let mut writer = self.writer.lock().unwrap_or_else(|p| p.into_inner());
        let Some(writer) = writer.as_mut() else {
            return Err(
                crate::preferences::general::text("终端已关闭", "Terminal is closed").into(),
            );
        };
        writer
            .write_all(bytes)
            .and_then(|()| writer.flush())
            .map_err(|error| {
                format!(
                    "{}{error}",
                    crate::preferences::general::text(
                        "无法写入终端：",
                        "Failed to write to terminal: "
                    )
                )
            })?;
        Ok(())
    }

    pub(crate) fn resize(&self, cols: u16, rows: u16) -> Result<(), String> {
        let master = self.master.lock().unwrap_or_else(|p| p.into_inner());
        let Some(master) = master.as_ref() else {
            return Ok(());
        };
        master
            .resize(size(cols, rows))
            .map_err(|error| error.to_string())
    }

    /// Ends the CLI with its whole process group or tree:
    /// - Unix: hang up first, as closing a terminal would, then follow with SIGTERM so CLIs that
    ///   ignore SIGHUP (such as `agy`) still exit.
    /// - Windows: terminate the process tree with `process::kill_tree` before falling back to
    ///   `ChildKiller::kill()` (which only kills the direct child `cmd.exe` and leaves descendants
    ///   such as `claude.exe` alive), then unblock any pending ConPTY cursor-position query
    ///   (`\x1b[6n` from `PSEUDOCONSOLE_INHERIT_CURSOR`) by writing `\x1b[1;1R` and closing the
    ///   input pipe before dropping `master` (`ClosePseudoConsole`) on a helper thread so `stop()`
    ///   never stalls UI close or tray `shutdown()`. Avoid a `KILL_ON_JOB_CLOSE` Job Object here:
    ///   OAuth login CLIs may launch the user's browser, which would inherit the Job and be killed
    ///   when the login session ends.
    pub(crate) fn stop(&self) {
        if self.exit().is_some() {
            return;
        }
        #[cfg(unix)]
        if let Some(pid) = self
            .pid
            .and_then(|pid| libc::pid_t::try_from(pid).ok())
            .filter(|&pid| pid > 0)
        {
            // The CLI leads its own session and process group; the negative pid names the group.
            unsafe {
                libc::kill(-pid, libc::SIGHUP);
                libc::kill(-pid, libc::SIGTERM);
            }
            return;
        }
        #[cfg(windows)]
        {
            if let Some(pid) = self.pid.filter(|&pid| pid > 0) {
                // `self.killer` holds an open process handle for `Session`'s lifetime so `pid` cannot
                // be reused here; walk the tree before killing the direct child so descendants are found.
                crate::process::kill_tree(pid);
            }
            let _ = self.killer.lock().unwrap_or_else(|p| p.into_inner()).kill();
            // Answer any pending `\x1b[6n` and close the input pipe without blocking on a stalled
            // writer thread.
            let writer = match self.writer.try_lock() {
                Ok(mut guard) => guard.take(),
                Err(std::sync::TryLockError::Poisoned(poison)) => poison.into_inner().take(),
                Err(std::sync::TryLockError::WouldBlock) => None,
            };
            if let Some(mut writer) = writer {
                let _ = writer.write_all(b"\x1b[1;1R");
                let _ = writer.flush();
                drop(writer);
            }
            if let Some(master) = self.master.lock().unwrap_or_else(|p| p.into_inner()).take() {
                let _ = thread::Builder::new()
                    .name("pty-close".into())
                    .spawn(move || drop(master));
            }
        }
        #[cfg(not(windows))]
        let _ = self.killer.lock().unwrap_or_else(|p| p.into_inner()).kill();
    }
}

fn size(cols: u16, rows: u16) -> PtySize {
    PtySize {
        rows: rows.clamp(2, 1000),
        cols: cols.clamp(2, 1000),
        pixel_width: 0,
        pixel_height: 0,
    }
}

/// What a parent session leaves in the App's environment when the App was started from it, such
/// as a terminal or an agent running the preview script. A CLI that inherits these takes itself for
/// that session's child (Claude Code then stops saving its transcript) or for one AgentNave
/// dispatched. The terminal starts a session of its own, like a new terminal window; the login
/// shell sets the user's own variables again.
///
/// Shares the canonical value-aware startup filter in [`crate::temp_dir`] and additionally strips
/// `CLAUDE_CODE_*` and `T3CODE_HOME` for isolated interactive terminals.
fn parent_session(name: &str, value: &OsStr, parent: &crate::temp_dir::ParentEnv) -> bool {
    // Windows environment names are case-insensitive.
    let upper = name.to_ascii_uppercase();
    parent.is_parent_session(name, value)
        || upper.starts_with("CLAUDE_CODE_")
        || upper == "T3CODE_HOME"
}

/// The names among `vars` that a CLI started from the App must not inherit.
pub(crate) fn parent_session_names(
    vars: impl IntoIterator<Item = (OsString, OsString)>,
) -> Vec<OsString> {
    let vars: Vec<_> = vars.into_iter().collect();
    let parent = crate::temp_dir::ParentEnv::new(vars.iter().map(|(name, value)| (name, value)));
    vars.into_iter()
        .filter(|(name, value)| {
            name.to_str()
                .is_some_and(|text| parent_session(text, value, &parent))
        })
        .map(|(name, _)| name)
        .collect()
}

pub(super) fn strip_parent_session(
    command: &mut CommandBuilder,
    vars: impl IntoIterator<Item = (OsString, OsString)>,
) {
    for name in parent_session_names(vars) {
        command.env_remove(name);
    }
}

/// An empty zsh startup directory shared by every terminal a test starts.
#[cfg(test)]
fn test_zdotdir() -> PathBuf {
    let dir = crate::temp_dir::usable().join("agentnave-test-zdotdir");
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

/// The CLI started through the user's login shell, as in their own terminal, so it sees the PATH
/// and keys set in shell startup files that an app started from the Dock lacks.
pub(super) fn command(program: &Path, args: &[String], cwd: &Path) -> CommandBuilder {
    let shell = std::env::var_os("SHELL")
        .map(PathBuf::from)
        .filter(|shell| cfg!(unix) && shell.is_absolute());
    let login = shell.and_then(|shell| crate::detect::login_exec(&shell).map(|s| (shell, s)));
    let mut command = match login {
        Some((shell, script)) => {
            let mut command = CommandBuilder::new(shell);
            command.args(["-l", "-i", "-c", script]);
            command.arg(program);
            command
        }
        None => CommandBuilder::new(program),
    };
    command.args(args);
    command.cwd(cwd);
    strip_parent_session(&mut command, std::env::vars_os());
    // Tests must not run the developer's zsh startup files; over SSH they may start tmux.
    #[cfg(test)]
    command.env("ZDOTDIR", test_zdotdir());
    crate::temp_dir::apply_to_pty(&mut command);
    if let Some(path) = crate::detect::search_path(program) {
        command.env("PATH", path);
    }
    command.env("TERM", "xterm-256color");
    command.env("AGENTNAVE_TRAY_TERMINAL", "1");
    command.env("COLORTERM", "truecolor");
    if std::env::var_os("LANG").is_none() && std::env::var_os("LC_ALL").is_none() {
        command.env("LANG", "en_US.UTF-8");
    }
    command
}
