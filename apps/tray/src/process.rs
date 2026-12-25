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
fn create_kill_on_close_job() -> io::Result<WinJobHandle> {
    use ::windows::Win32::System::JobObjects::{
        CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JobObjectExtendedLimitInformation, SetInformationJobObject,
    };
    use ::windows::core::PCWSTR;
    use std::ffi::c_void;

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

    Ok(job)
}

/// Best-effort attachment of an already-spawned Windows child (e.g. from `portable-pty`, which
/// does not expose `CREATE_SUSPENDED`) to a kill-on-close Job Object.
#[cfg(windows)]
pub(crate) fn attach_windows_job_tree(
    raw_handle: std::os::windows::io::RawHandle,
) -> Option<ProcessTreeGuard> {
    use ::windows::Win32::Foundation::HANDLE;
    use ::windows::Win32::System::JobObjects::AssignProcessToJobObject;

    let job = create_kill_on_close_job().ok()?;
    // SAFETY: `job.0` is an owned Job Object handle and `raw_handle` is a live child process handle.
    unsafe { AssignProcessToJobObject(job.0, HANDLE(raw_handle)) }.ok()?;
    Some(ProcessTreeGuard { job: Some(job) })
}

#[cfg(windows)]
fn spawn_windows_job_tree(command: &mut Command) -> io::Result<(Child, ProcessTreeGuard)> {
    use ::windows::Win32::Foundation::{CloseHandle, HANDLE};
    use ::windows::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, TH32CS_SNAPTHREAD, THREADENTRY32, Thread32First, Thread32Next,
    };
    use ::windows::Win32::System::JobObjects::AssignProcessToJobObject;
    use ::windows::Win32::System::Threading::{OpenThread, ResumeThread, THREAD_SUSPEND_RESUME};
    use std::os::windows::io::AsRawHandle;
    use std::os::windows::process::CommandExt;

    let job = create_kill_on_close_job()?;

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

pub(crate) fn kill_tree(id: u32) {
    #[cfg(unix)]
    kill_posix_group(id);
    #[cfg(windows)]
    {
        let mut command = Command::new("taskkill");
        command
            .args(["/PID", &id.to_string(), "/T", "/F"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .current_dir(crate::temp_dir::usable());
        hide_window(&mut command);
        crate::temp_dir::apply_to_command(&mut command);
        let _ = command.status();
    }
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
}
