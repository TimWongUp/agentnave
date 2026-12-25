//! Shared bounded waits. Callers retain command setup, pipe readers and error messages.
use std::io;
use std::process::{Child, Command, ExitStatus, Output, Stdio};
use std::thread;
use std::time::Duration;

/// Poll without changing the caller's deadline, polling interval or error cleanup policy.
pub(crate) fn wait(
    child: &mut Child,
    pending: impl Fn() -> bool,
    interval: Duration,
) -> io::Result<Option<ExitStatus>> {
    loop {
        match child.try_wait()? {
            Some(status) => return Ok(Some(status)),
            None if pending() => thread::sleep(interval),
            None => return Ok(None),
        }
    }
}

#[cfg(unix)]
fn kill_posix_group(id: u32) {
    if let Ok(group) = libc::pid_t::try_from(id) {
        // SAFETY: kill(2) only sends a signal; a negative ID names the probe's process group.
        unsafe {
            libc::kill(-group, libc::SIGKILL);
        }
    }
}

pub(crate) fn kill_group(child: &mut Child) {
    #[cfg(unix)]
    kill_posix_group(child.id());
    #[cfg(windows)]
    {
        kill_tree(child.id());
        let _ = child.kill();
    }
    #[cfg(not(any(unix, windows)))]
    let _ = child.kill();
}

/// Stop a timed-out probe and reap its leader. Shell probes also kill the child directly.
pub(crate) fn stop(child: &mut Child, direct: bool) {
    kill_group(child);
    #[cfg(unix)]
    if direct {
        let _ = child.kill();
    }
    #[cfg(not(unix))]
    let _ = direct;
    let _ = child.wait();
}

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;
#[cfg(windows)]
const CREATE_SUSPENDED: u32 = 0x0000_0004;

/// Suppress console window creation for headless child processes on Windows.
pub(crate) fn hide_window(command: &mut Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    #[cfg(not(windows))]
    let _ = command;
}

/// Owns a platform process-tree handle (a kill-on-close Job Object on Windows; no-op on Unix
/// where process-group `kill(-pgid, SIGKILL)` is used).
pub(crate) struct ProcessTreeGuard {
    #[cfg(windows)]
    job: Option<WinJobHandle>,
}

#[cfg(windows)]
struct WinJobHandle(::windows::Win32::Foundation::HANDLE);

#[cfg(windows)]
// SAFETY: Win32 Job Object handles are kernel handles safe to transfer or share across threads
// when serialized by `Mutex` and closed once on drop.
unsafe impl Send for WinJobHandle {}
#[cfg(windows)]
unsafe impl Sync for WinJobHandle {}

#[cfg(windows)]
impl Drop for WinJobHandle {
    fn drop(&mut self) {
        if !self.0.is_invalid() {
            // SAFETY: `self.0` is an owned Job Object handle created by `CreateJobObjectW`.
            unsafe {
                let _ = ::windows::Win32::Foundation::CloseHandle(self.0);
            }
        }
    }
}

impl ProcessTreeGuard {
    /// Forcefully terminate the entire process tree and release the handle.
    pub(crate) fn terminate(&mut self) {
        #[cfg(windows)]
        if let Some(job) = self.job.take() {
            // SAFETY: `job.0` is an owned Job Object handle; terminating it stops every process
            // in the tree (including shims, relay, and inner server), and dropping `job` closes it.
            unsafe {
                let _ = ::windows::Win32::System::JobObjects::TerminateJobObject(job.0, 1);
            }
        }
    }
}

/// Spawn a headless child process in its own managed process tree:
/// - Unix: places the child in a new process group (`process_group(0)`) so `stop()` kills the
///   entire group on timeout.
/// - Windows: spawns the child **suspended** (`CREATE_NO_WINDOW | CREATE_SUSPENDED`), assigns it
///   to a `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` Job Object, and only then resumes its primary
///   thread (per AGENTS.md Windows supervisor constraint).
pub(crate) fn spawn_process_tree(command: &mut Command) -> io::Result<(Child, ProcessTreeGuard)> {
    #[cfg(unix)]
    {
        std::os::unix::process::CommandExt::process_group(command, 0);
        let child = command.spawn()?;
        Ok((child, ProcessTreeGuard {}))
    }
    #[cfg(windows)]
    {
        spawn_windows_job_tree(command)
    }
    #[cfg(not(any(unix, windows)))]
    {
        let child = command.spawn()?;
        Ok((child, ProcessTreeGuard {}))
    }
}

#[cfg(windows)]
fn spawn_windows_job_tree(command: &mut Command) -> io::Result<(Child, ProcessTreeGuard)> {
    use ::windows::Win32::Foundation::{CloseHandle, HANDLE};
    use ::windows::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, TH32CS_SNAPTHREAD, THREADENTRY32, Thread32First, Thread32Next,
    };
    use ::windows::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
        SetInformationJobObject,
    };
    use ::windows::Win32::System::Threading::{OpenThread, ResumeThread, THREAD_SUSPEND_RESUME};
    use ::windows::core::PCWSTR;
    use std::ffi::c_void;
    use std::os::windows::io::AsRawHandle;
    use std::os::windows::process::CommandExt;

    // SAFETY: Creating an unnamed Job Object and setting KILL_ON_JOB_CLOSE is a standard Win32 call.
    let job = unsafe { CreateJobObjectW(None, PCWSTR::null()) }
        .map_err(|err| io::Error::other(format!("CreateJobObjectW failed: {err}")))?;
    let job = WinJobHandle(job);

    let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    // SAFETY: `info` is properly initialized and its exact byte size is passed.
    unsafe {
        SetInformationJobObject(
            job.0,
            JobObjectExtendedLimitInformation,
            (&raw const info).cast::<c_void>(),
            std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        )
    }
    .map_err(|err| io::Error::other(format!("SetInformationJobObject failed: {err}")))?;

    command.creation_flags(CREATE_NO_WINDOW | CREATE_SUSPENDED);
    let mut child = command.spawn()?;
    let pid = child.id();

    // SAFETY: `job.0` and `child.as_raw_handle()` are valid handles for the lifetime of this call.
    if let Err(err) = unsafe { AssignProcessToJobObject(job.0, HANDLE(child.as_raw_handle())) } {
        let _ = child.kill();
        let _ = child.wait();
        return Err(io::Error::other(format!(
            "AssignProcessToJobObject failed: {err}"
        )));
    }

    // Resume the suspended process's primary thread(s) now that it is inside the kill-on-close Job.
    let resume_res = (|| -> io::Result<()> {
        // SAFETY: Snapshot handle is closed before returning.
        let snap = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0) }
            .map_err(|err| io::Error::other(format!("CreateToolhelp32Snapshot failed: {err}")))?;
        let mut entry = THREADENTRY32 {
            dwSize: std::mem::size_of::<THREADENTRY32>() as u32,
            ..Default::default()
        };
        let mut resumed = 0usize;
        // SAFETY: `snap` is valid and `entry.dwSize` is initialized.
        let mut ok = unsafe { Thread32First(snap, &mut entry) }.is_ok();
        while ok {
            if entry.th32OwnerProcessID == pid {
                // SAFETY: Opening and resuming the suspended child's own thread, then closing handle.
                if let Ok(thread_handle) =
                    unsafe { OpenThread(THREAD_SUSPEND_RESUME, false, entry.th32ThreadID) }
                {
                    let prev = unsafe { ResumeThread(thread_handle) };
                    unsafe {
                        let _ = CloseHandle(thread_handle);
                    }
                    if prev != u32::MAX {
                        resumed += 1;
                    }
                }
            }
            entry.dwSize = std::mem::size_of::<THREADENTRY32>() as u32;
            ok = unsafe { Thread32Next(snap, &mut entry) }.is_ok();
        }
        unsafe {
            let _ = CloseHandle(snap);
        }
        if resumed == 0 {
            return Err(io::Error::other("ResumeThread found no resumable thread"));
        }
        Ok(())
    })();

    if let Err(err) = resume_res {
        let mut guard = ProcessTreeGuard { job: Some(job) };
        guard.terminate();
        let _ = child.wait();
        return Err(err);
    }

    Ok((child, ProcessTreeGuard { job: Some(job) }))
}

#[cfg(windows)]
const MAX_KILL_TREE_ROUNDS: usize = 8;
#[cfg(windows)]
const KILL_TREE_WAIT_BUDGET: Duration = Duration::from_millis(500);

#[cfg(any(windows, test))]
fn is_protected_pid(pid: u32, self_pid: u32) -> bool {
    pid == 0 || pid == 4 || pid == self_pid
}

/// A child process is only considered part of its parent's tree when both creation timestamps
/// are readable and the child was not created before the parent (guards against PID reuse).
#[cfg(any(windows, test))]
fn is_valid_child_creation(parent_created: Option<u64>, child_created: Option<u64>) -> bool {
    matches!((parent_created, child_created), (Some(p), Some(c)) if c >= p)
}

#[cfg(windows)]
struct WinProcessHandle(::windows::Win32::Foundation::HANDLE);

#[cfg(windows)]
impl Drop for WinProcessHandle {
    fn drop(&mut self) {
        if !self.0.is_invalid() {
            // SAFETY: `self.0` is an owned process handle returned by `OpenProcess`.
            unsafe {
                let _ = ::windows::Win32::Foundation::CloseHandle(self.0);
            }
        }
    }
}

#[cfg(windows)]
fn process_creation_time(handle: ::windows::Win32::Foundation::HANDLE) -> Option<u64> {
    use ::windows::Win32::Foundation::FILETIME;
    use ::windows::Win32::System::Threading::GetProcessTimes;

    let mut created = FILETIME::default();
    let mut exited = FILETIME::default();
    let mut kernel = FILETIME::default();
    let mut user = FILETIME::default();
    // SAFETY: `handle` is open with `PROCESS_QUERY_LIMITED_INFORMATION` and all pointers are valid.
    unsafe { GetProcessTimes(handle, &mut created, &mut exited, &mut kernel, &mut user) }.ok()?;
    Some((u64::from(created.dwHighDateTime) << 32) | u64::from(created.dwLowDateTime))
}

#[cfg(windows)]
fn snapshot_children_by_parent() -> Option<std::collections::HashMap<u32, Vec<u32>>> {
    use ::windows::Win32::Foundation::CloseHandle;
    use ::windows::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, PROCESSENTRY32W, Process32FirstW, Process32NextW,
        TH32CS_SNAPPROCESS,
    };

    // SAFETY: Snapshot handle is always closed before returning.
    let snap = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) }.ok()?;
    let mut children: std::collections::HashMap<u32, Vec<u32>> = std::collections::HashMap::new();
    let mut entry = PROCESSENTRY32W {
        dwSize: std::mem::size_of::<PROCESSENTRY32W>() as u32,
        ..Default::default()
    };
    // SAFETY: `snap` is valid and `entry.dwSize` is initialized.
    let mut ok = unsafe { Process32FirstW(snap, &mut entry) }.is_ok();
    while ok {
        let pid = entry.th32ProcessID;
        let ppid = entry.th32ParentProcessID;
        if pid != ppid {
            children.entry(ppid).or_default().push(pid);
        }
        entry.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
        ok = unsafe { Process32NextW(snap, &mut entry) }.is_ok();
    }
    unsafe {
        let _ = CloseHandle(snap);
    }
    Some(children)
}

#[cfg(windows)]
fn kill_tree_windows(root_pid: u32) {
    use ::windows::Win32::System::Threading::{
        OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE, PROCESS_TERMINATE,
        TerminateProcess, WaitForSingleObject,
    };
    use std::collections::{HashMap, VecDeque};
    use std::time::Instant;

    let self_pid = std::process::id();
    if is_protected_pid(root_pid, self_pid) {
        return;
    }

    let access = PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE | PROCESS_SYNCHRONIZE;
    // SAFETY: Standard Win32 call; handle is immediately wrapped in `WinProcessHandle`.
    let Ok(raw_root) = (unsafe { OpenProcess(access, false, root_pid) }) else {
        return;
    };
    let root_handle = WinProcessHandle(raw_root);
    // Match `taskkill /T /F`: if the root process has already exited (even while a caller still
    // holds a handle, such as `Session::killer` before ConPTY EOF), do not kill its descendants
    // (for example, a browser launched directly by a login CLI).
    // SAFETY: `root_handle.0` is an owned handle opened with `PROCESS_SYNCHRONIZE`.
    if unsafe { WaitForSingleObject(root_handle.0, 0) }
        == ::windows::Win32::Foundation::WAIT_OBJECT_0
    {
        return;
    }
    let Some(root_created) = process_creation_time(root_handle.0) else {
        return;
    };

    // Terminate the root first so it stops spawning new children before we snapshot.
    // Keep its handle open for the entire call so Windows cannot reuse `root_pid`.
    // SAFETY: `root_handle.0` is an owned handle opened with `PROCESS_TERMINATE`.
    unsafe {
        let _ = TerminateProcess(root_handle.0, 1);
    }

    let mut known: HashMap<u32, u64> = HashMap::new();
    known.insert(root_pid, root_created);
    let mut held_handles: Vec<WinProcessHandle> = vec![root_handle];

    for _round in 0..MAX_KILL_TREE_ROUNDS {
        let Some(children_by_parent) = snapshot_children_by_parent() else {
            break;
        };
        let mut queue: VecDeque<(u32, u64)> = known
            .iter()
            .map(|(&pid, &created)| (pid, created))
            .collect();
        let mut killed_any = false;

        while let Some((parent_pid, parent_created)) = queue.pop_front() {
            let Some(children) = children_by_parent.get(&parent_pid) else {
                continue;
            };
            for &child_pid in children {
                if is_protected_pid(child_pid, self_pid) || known.contains_key(&child_pid) {
                    continue;
                }
                // SAFETY: Handle is immediately wrapped in `WinProcessHandle` and verified before
                // calling `TerminateProcess` on that exact same handle.
                let Ok(raw_child) = (unsafe { OpenProcess(access, false, child_pid) }) else {
                    continue;
                };
                let child_handle = WinProcessHandle(raw_child);
                let child_created = process_creation_time(child_handle.0);
                if !is_valid_child_creation(Some(parent_created), child_created) {
                    continue;
                }
                let created = child_created.expect("validated Some above");
                // SAFETY: `child_handle.0` is the verified handle opened with `PROCESS_TERMINATE`.
                unsafe {
                    let _ = TerminateProcess(child_handle.0, 1);
                }
                known.insert(child_pid, created);
                held_handles.push(child_handle);
                queue.push_back((child_pid, created));
                killed_any = true;
            }
        }

        if !killed_any {
            break;
        }
    }

    // Bounded wait so terminated processes finish exiting before we return, without hanging.
    let deadline = Instant::now() + KILL_TREE_WAIT_BUDGET;
    for handle in &held_handles {
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            break;
        }
        let timeout_ms = u32::try_from(remaining.as_millis()).unwrap_or(u32::MAX);
        // SAFETY: `handle.0` is an owned handle opened with `SYNCHRONIZE`.
        unsafe {
            let _ = WaitForSingleObject(handle.0, timeout_ms);
        }
    }
}

pub(crate) fn kill_tree(id: u32) {
    #[cfg(unix)]
    kill_posix_group(id);
    #[cfg(windows)]
    kill_tree_windows(id);
}

#[derive(Debug)]
pub(crate) enum OutputError {
    Io(io::Error),
    Timeout,
    Reader,
}

/// Bound wait_with_output, including its pipe readers, and stop the tree before joining.
pub(crate) fn output(mut command: Command, limit: Duration) -> Result<Output, OutputError> {
    #[cfg(unix)]
    std::os::unix::process::CommandExt::process_group(&mut command, 0);
    hide_window(&mut command);
    let child = command
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(OutputError::Io)?;
    let id = child.id();
    let (done, finished) = std::sync::mpsc::channel();
    let waiter = thread::spawn(move || {
        let output = child.wait_with_output();
        let _ = done.send(());
        output
    });
    if finished.recv_timeout(limit).is_err() {
        kill_tree(id);
        let _ = waiter.join();
        return Err(OutputError::Timeout);
    }
    waiter
        .join()
        .map_err(|_| OutputError::Reader)?
        .map_err(OutputError::Io)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn output_runs_hidden_headless_command_within_timeout() {
        #[cfg(windows)]
        let mut command = {
            let mut cmd = Command::new("cmd");
            cmd.args(["/C", "echo", "ok"]);
            cmd
        };
        #[cfg(not(windows))]
        let mut command = {
            let mut cmd = Command::new("sh");
            cmd.args(["-c", "echo ok"]);
            cmd
        };
        command.stdin(Stdio::null());
        let out = output(command, Duration::from_secs(5)).expect("command should succeed");
        assert!(out.status.success());
        assert_eq!(String::from_utf8_lossy(&out.stdout).trim(), "ok");
    }

    #[test]
    fn protected_pids_and_child_creation_time_validation() {
        assert!(is_protected_pid(0, 1234));
        assert!(is_protected_pid(4, 1234));
        assert!(is_protected_pid(1234, 1234));
        assert!(!is_protected_pid(1235, 1234));

        assert!(is_valid_child_creation(Some(100), Some(100)));
        assert!(is_valid_child_creation(Some(100), Some(101)));
        assert!(!is_valid_child_creation(Some(100), Some(99)));
        assert!(!is_valid_child_creation(None, Some(100)));
        assert!(!is_valid_child_creation(Some(100), None));
        assert!(!is_valid_child_creation(None, None));
    }

    #[cfg(windows)]
    mod windows_kill_tree {
        use super::*;
        use ::windows::Win32::Foundation::STILL_ACTIVE;
        use ::windows::Win32::System::Threading::{
            GetExitCodeProcess, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION,
            PROCESS_SYNCHRONIZE, PROCESS_TERMINATE, TerminateProcess, WaitForSingleObject,
        };
        use std::path::Path;
        use std::time::Instant;

        struct PidGuard {
            handle: WinProcessHandle,
            active: bool,
        }

        impl PidGuard {
            fn open(pid: u32) -> Self {
                let access =
                    PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE | PROCESS_SYNCHRONIZE;
                let raw = unsafe { OpenProcess(access, false, pid) }
                    .unwrap_or_else(|err| panic!("failed to open test pid {pid}: {err}"));
                Self {
                    handle: WinProcessHandle(raw),
                    active: true,
                }
            }

            fn is_alive(&self) -> bool {
                let mut code = 0u32;
                let ok = unsafe { GetExitCodeProcess(self.handle.0, &mut code) }.is_ok();
                ok && code == STILL_ACTIVE.0.cast_unsigned()
            }

            fn wait_exit(&self, limit: Duration) -> bool {
                let ms = u32::try_from(limit.as_millis()).unwrap_or(u32::MAX);
                let res = unsafe { WaitForSingleObject(self.handle.0, ms) };
                res.0 == 0
            }

            fn disarm(&mut self) {
                self.active = false;
            }
        }

        impl Drop for PidGuard {
            fn drop(&mut self) {
                if self.active && self.is_alive() {
                    unsafe {
                        let _ = TerminateProcess(self.handle.0, 1);
                        let _ = WaitForSingleObject(self.handle.0, 1000);
                    }
                }
            }
        }

        fn wait_pid_file(path: &Path, limit: Duration) -> u32 {
            let deadline = Instant::now() + limit;
            while Instant::now() < deadline {
                if let Ok(text) = std::fs::read_to_string(path)
                    && let Ok(pid) = text.trim().parse::<u32>()
                    && pid > 0
                {
                    return pid;
                }
                thread::sleep(Duration::from_millis(20));
            }
            panic!("timed out waiting for pid file {}", path.display());
        }

        fn spawn_ps_file(script: &Path) -> Child {
            let mut cmd = Command::new("powershell.exe");
            cmd.args([
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
            ])
            .arg(script)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
            hide_window(&mut cmd);
            cmd.spawn().expect("spawn powershell helper")
        }

        fn ps_path(path: &Path) -> String {
            path.to_string_lossy().replace('\'', "''")
        }

        #[test]
        fn kill_tree_terminates_three_layer_tree_and_preserves_sibling() {
            let dir = tempfile::tempdir().expect("tempdir");
            let root_file = dir.path().join("root.pid");
            let mid_file = dir.path().join("mid.pid");
            let gc_file = dir.path().join("gc.pid");
            let sibling_file = dir.path().join("sibling.pid");

            let sibling_ps = dir.path().join("sibling.ps1");
            let gc_ps = dir.path().join("gc.ps1");
            let mid_ps = dir.path().join("mid.ps1");
            let root_ps = dir.path().join("root.ps1");

            std::fs::write(
                &sibling_ps,
                format!(
                    "Set-Content -Path '{}' -Value $PID\nStart-Sleep -Seconds 60\n",
                    ps_path(&sibling_file)
                ),
            )
            .expect("write sibling script");
            std::fs::write(
                &gc_ps,
                format!(
                    "Set-Content -Path '{}' -Value $PID\nStart-Sleep -Seconds 60\n",
                    ps_path(&gc_file)
                ),
            )
            .expect("write gc script");
            std::fs::write(
                &mid_ps,
                format!(
                    "Set-Content -Path '{}' -Value $PID\n\
                     Start-Process powershell.exe -ArgumentList '-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File','{}' -WindowStyle Hidden | Out-Null\n\
                     Start-Sleep -Seconds 60\n",
                    ps_path(&mid_file),
                    ps_path(&gc_ps)
                ),
            )
            .expect("write mid script");
            std::fs::write(
                &root_ps,
                format!(
                    "Set-Content -Path '{}' -Value $PID\n\
                     Start-Process powershell.exe -ArgumentList '-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File','{}' -WindowStyle Hidden | Out-Null\n\
                     Start-Sleep -Seconds 60\n",
                    ps_path(&root_file),
                    ps_path(&mid_ps)
                ),
            )
            .expect("write root script");

            let mut sibling = spawn_ps_file(&sibling_ps);
            let sibling_guard = PidGuard::open(sibling.id());
            let sibling_pid = wait_pid_file(&sibling_file, Duration::from_secs(8));
            assert_eq!(sibling_pid, sibling.id());

            let mut root = spawn_ps_file(&root_ps);
            let mut root_guard = PidGuard::open(root.id());
            let root_pid = wait_pid_file(&root_file, Duration::from_secs(8));
            assert_eq!(root_pid, root.id());
            let mid_pid = wait_pid_file(&mid_file, Duration::from_secs(8));
            let mut mid_guard = PidGuard::open(mid_pid);
            let gc_pid = wait_pid_file(&gc_file, Duration::from_secs(8));
            let mut gc_guard = PidGuard::open(gc_pid);

            kill_tree(root.id());

            assert!(
                root_guard.wait_exit(Duration::from_secs(3)),
                "root survived"
            );
            assert!(mid_guard.wait_exit(Duration::from_secs(3)), "mid survived");
            assert!(
                gc_guard.wait_exit(Duration::from_secs(3)),
                "grandchild survived"
            );
            let _ = root.wait();
            root_guard.disarm();
            mid_guard.disarm();
            gc_guard.disarm();

            assert!(
                sibling_guard.is_alive(),
                "unrelated sibling {sibling_pid} must not be killed"
            );
            // Clean up sibling explicitly.
            unsafe {
                let _ = TerminateProcess(sibling_guard.handle.0, 1);
            }
            let _ = sibling.wait();
        }

        #[test]
        fn kill_tree_skips_orphaned_grandchild_when_intermediate_parent_exited() {
            let dir = tempfile::tempdir().expect("tempdir");
            let mid_file = dir.path().join("mid.pid");
            let gc_file = dir.path().join("gc.pid");

            let gc_ps = dir.path().join("gc.ps1");
            let mid_ps = dir.path().join("mid.ps1");
            let root_ps = dir.path().join("root.ps1");

            std::fs::write(
                &gc_ps,
                format!(
                    "Set-Content -Path '{}' -Value $PID\nStart-Sleep -Seconds 60\n",
                    ps_path(&gc_file)
                ),
            )
            .expect("write gc script");
            std::fs::write(
                &mid_ps,
                format!(
                    "Set-Content -Path '{}' -Value $PID\n\
                     Start-Process powershell.exe -ArgumentList '-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File','{}' -WindowStyle Hidden | Out-Null\n",
                    ps_path(&mid_file),
                    ps_path(&gc_ps)
                ),
            )
            .expect("write mid script");
            std::fs::write(
                &root_ps,
                format!(
                    "Start-Process powershell.exe -ArgumentList '-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File','{}' -WindowStyle Hidden | Out-Null\n\
                     Start-Sleep -Seconds 60\n",
                    ps_path(&mid_ps)
                ),
            )
            .expect("write root script");

            let mut root = spawn_ps_file(&root_ps);
            let mut root_guard = PidGuard::open(root.id());
            let mid_pid = wait_pid_file(&mid_file, Duration::from_secs(8));
            let gc_pid = wait_pid_file(&gc_file, Duration::from_secs(8));
            let gc_guard = PidGuard::open(gc_pid);

            // If `mid` has already exited and its handle was released, opening it fails; that also
            // satisfies the precondition that the intermediate parent is gone.
            let access =
                PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE | PROCESS_SYNCHRONIZE;
            if let Ok(raw_mid) = unsafe { OpenProcess(access, false, mid_pid) } {
                let mid_guard = PidGuard {
                    handle: WinProcessHandle(raw_mid),
                    active: true,
                };
                assert!(
                    mid_guard.wait_exit(Duration::from_secs(5)),
                    "intermediate parent should have exited before kill_tree"
                );
            }
            assert!(gc_guard.is_alive(), "detached grandchild should be alive");

            kill_tree(root.id());
            assert!(
                root_guard.wait_exit(Duration::from_secs(3)),
                "root should exit promptly after kill_tree"
            );
            let _ = root.wait();
            root_guard.disarm();

            assert!(
                gc_guard.is_alive(),
                "detached grandchild {gc_pid} whose parent already exited must survive (browser case)"
            );
            // Drop of `gc_guard` terminates and waits for our test grandchild.
        }

        #[test]
        fn kill_tree_skips_surviving_child_when_root_exited_with_held_handle() {
            let dir = tempfile::tempdir().expect("tempdir");
            let child_file = dir.path().join("child.pid");
            let child_ps = dir.path().join("child.ps1");
            let root_ps = dir.path().join("root.ps1");

            std::fs::write(
                &child_ps,
                format!(
                    "Set-Content -Path '{}' -Value $PID\nStart-Sleep -Seconds 60\n",
                    ps_path(&child_file)
                ),
            )
            .expect("write child script");
            std::fs::write(
                &root_ps,
                format!(
                    "Start-Process powershell.exe -ArgumentList '-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File','{}' -WindowStyle Hidden | Out-Null\n",
                    ps_path(&child_ps)
                ),
            )
            .expect("write root script");

            // Keep `root` alive as an open handle even after the process exits (matches
            // `kill_group(&mut child)` and `Session::stop()` before ConPTY EOF).
            let mut root = spawn_ps_file(&root_ps);
            let root_guard = PidGuard::open(root.id());
            let child_pid = wait_pid_file(&child_file, Duration::from_secs(8));
            let child_guard = PidGuard::open(child_pid);

            assert!(
                root_guard.wait_exit(Duration::from_secs(5)),
                "root should have exited before kill_tree"
            );
            assert!(child_guard.is_alive(), "child should still be alive");

            kill_tree(root.id());
            let _ = root.wait();

            assert!(
                child_guard.is_alive(),
                "surviving child {child_pid} of already-exited root must survive (matches taskkill rc=128 and browser case)"
            );
            // Drop of `child_guard` terminates and waits for our test child.

            // Protected PIDs must be ignored without panic or self-termination.
            kill_tree(0);
            kill_tree(4);
            kill_tree(std::process::id());
        }
    }
}
