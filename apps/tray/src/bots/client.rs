use crate::dream::CallFailure;
use crate::preferences::general::text;
use crate::process::{ProcessTreeGuard, spawn_process_tree};
use crate::tool_dirs::ToolDirs;
use serde::Serialize;
use serde_json::{Map, Value, json};
use std::collections::HashMap;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::thread;
use std::time::{Duration, Instant, SystemTime};
use tauri::{AppHandle, Manager};

const INITIALIZE_TIMEOUT: Duration = Duration::from_secs(30);
const CALL_TIMEOUT: Duration = Duration::from_secs(60);
const WAIT_TIMEOUT: Duration = Duration::from_secs(330);
const PREFLIGHT_PROBE_TIMEOUT: Duration = Duration::from_secs(5);
// Exceeds the MCP server's 2s graceful shutdown window so `relay` + inner server exit cleanly.
const SHUTDOWN_GRACE: Duration = Duration::from_secs(4);
const MAX_WAIT_PAGES: usize = 64;

#[derive(Clone, Debug, Serialize)]
pub(crate) struct ImportJob {
    pub bot: String,
    pub invocation_id: String,
    pub status: String,
    pub error: Option<String>,
    pub updated_at: String,
}

#[derive(Clone)]
pub struct BotRuntime {
    inner: Arc<BotRuntimeInner>,
}

impl Default for BotRuntime {
    fn default() -> Self {
        Self {
            inner: Arc::new(BotRuntimeInner {
                client: Mutex::new(None),
                spawn_lock: Mutex::new(()),
                starting_spawns: AtomicUsize::new(0),
                in_flight_spawns: Mutex::new(Vec::new()),
                active_probes: Mutex::new(Vec::new()),
                import_jobs: Mutex::new(HashMap::new()),
                dreaming: Arc::new(AtomicBool::new(false)),
                stopping: AtomicBool::new(false),
                launcher_override: Mutex::new(None),
                probe_timeout: Mutex::new(PREFLIGHT_PROBE_TIMEOUT),
            }),
        }
    }
}

struct BotRuntimeInner {
    client: Mutex<Option<Arc<McpClient>>>,
    spawn_lock: Mutex<()>,
    /// Count of `get_client` cold starts from before `resolve_launcher` through `self.client`
    /// publication, closing the window before `in_flight_spawns` is populated.
    starting_spawns: AtomicUsize,
    in_flight_spawns: Mutex<Vec<Arc<McpClient>>>,
    /// Ephemeral capability-probe clients owned exclusively by `bots_format_preflight_blockers`.
    /// Never stored in `client`, never serve business RPCs, counted in `update_preflight_blockers`
    /// (`restart_safe`), and torn down on drop or `shutdown_now`.
    active_probes: Mutex<Vec<Arc<McpClient>>>,
    import_jobs: Mutex<HashMap<String, ImportJob>>,
    /// A tray dream run (`crate::dream`) holds this across and between its RPCs; it blocks
    /// updates and client recycling like an import job (ADR-0153 phase 5).
    dreaming: Arc<AtomicBool>,
    stopping: AtomicBool,
    launcher_override: Mutex<Option<PathBuf>>,
    probe_timeout: Mutex<Duration>,
}

struct StartingSpawnGuard<'a>(&'a AtomicUsize);

impl Drop for StartingSpawnGuard<'_> {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::SeqCst);
    }
}

/// RAII owner for an ephemeral capability-probe MCP client: shuts down and reaps the child
/// process FIRST (without holding `active_probes`), and only then removes it from `active_probes`
/// so concurrent preflight / `shutdown_now` never observe an empty probe list while a child is
/// still exiting.
struct EphemeralProbe<'a> {
    inner: &'a BotRuntimeInner,
    client: Arc<McpClient>,
}

impl Drop for EphemeralProbe<'_> {
    fn drop(&mut self) {
        self.client.shutdown();
        self.inner
            .active_probes
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .retain(|c| !Arc::ptr_eq(c, &self.client));
    }
}

/// The single tray dream slot; dropping it frees the slot.
pub(crate) struct DreamHold(Arc<AtomicBool>);

impl Drop for DreamHold {
    fn drop(&mut self) {
        self.0.store(false, Ordering::SeqCst);
    }
}

type PendingReplies = Arc<Mutex<HashMap<u64, mpsc::Sender<Result<Value, String>>>>>;

struct McpClient {
    launcher: PathBuf,
    next_id: AtomicU64,
    writer: Mutex<Option<ChildStdin>>,
    pending: PendingReplies,
    child: Mutex<Option<Child>>,
    tree: Mutex<Option<ProcessTreeGuard>>,
    alive: AtomicBool,
}

impl McpClient {
    fn spawn_process(launcher: &Path, data_root: &Path) -> Result<Arc<Self>, String> {
        let mut cmd = Command::new(launcher);
        cmd.stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .current_dir(crate::temp_dir::usable());
        crate::temp_dir::strip_child_env(&mut cmd);
        cmd.env("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1");
        if is_non_default_data_root(data_root) {
            cmd.env("AGENTNAVE_DATA_DIR", data_root);
        }
        let (mut child, tree) = spawn_process_tree(&mut cmd).map_err(|err| {
            format!(
                "{}{err}",
                text(
                    "无法启动本地服务通道：",
                    "Failed to start the local service: "
                )
            )
        })?;
        let stdin = child.stdin.take().ok_or_else(|| {
            text(
                "无法打开本地服务标准输入",
                "Cannot open the local service's standard input",
            )
            .to_owned()
        })?;
        let stdout = child.stdout.take().ok_or_else(|| {
            text(
                "无法打开本地服务标准输出",
                "Cannot open the local service's standard output",
            )
            .to_owned()
        })?;

        let pending: PendingReplies = Arc::new(Mutex::new(HashMap::new()));
        let client = Arc::new(Self {
            launcher: launcher.to_path_buf(),
            next_id: AtomicU64::new(1),
            writer: Mutex::new(Some(stdin)),
            pending: Arc::clone(&pending),
            child: Mutex::new(Some(child)),
            tree: Mutex::new(Some(tree)),
            alive: AtomicBool::new(true),
        });

        let reader_client = Arc::downgrade(&client);
        thread::spawn(move || {
            let mut lines = BufReader::new(stdout).lines();
            while let Some(Ok(line)) = lines.next() {
                let trimmed = line.trim();
                if trimmed.is_empty() {
                    continue;
                }
                let Ok(value) = serde_json::from_str::<Value>(trimmed) else {
                    continue;
                };
                if value.get("method").is_none()
                    && let Some(id) = value.get("id").and_then(Value::as_u64)
                    && let Some(tx) = pending
                        .lock()
                        .unwrap_or_else(|p| p.into_inner())
                        .remove(&id)
                {
                    let _ = tx.send(Ok(value));
                }
            }
            if let Some(client) = reader_client.upgrade() {
                client.alive.store(false, Ordering::SeqCst);
            }
            let waiting: Vec<_> = pending
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .drain()
                .map(|(_, tx)| tx)
                .collect();
            for tx in waiting {
                let _ = tx.send(Err(text(
                    "本地服务连接已断开",
                    "The local service disconnected",
                )
                .to_owned()));
            }
        });

        Ok(client)
    }

    fn is_alive(&self) -> bool {
        if !self.alive.load(Ordering::SeqCst) {
            return false;
        }
        let mut guard = self.child.lock().unwrap_or_else(|p| p.into_inner());
        match guard.as_mut() {
            Some(child) => match child.try_wait() {
                Ok(None) => true,
                _ => {
                    self.alive.store(false, Ordering::SeqCst);
                    false
                }
            },
            None => false,
        }
    }

    fn send_line(&self, payload: &Value) -> Result<(), String> {
        let mut line = serde_json::to_string(payload)
            .map_err(|err| format!("Failed to serialize MCP request: {err}"))?;
        line.push('\n');
        let mut guard = self.writer.lock().unwrap_or_else(|p| p.into_inner());
        let Some(stdin) = guard.as_mut() else {
            return Err(text(
                "本地服务输入通道已关闭",
                "The local service's input stream is closed",
            )
            .to_owned());
        };
        if let Err(err) = stdin
            .write_all(line.as_bytes())
            .and_then(|()| stdin.flush())
        {
            self.alive.store(false, Ordering::SeqCst);
            *guard = None;
            return Err(format!("Failed to send MCP request: {err}"));
        }
        Ok(())
    }

    fn request(&self, method: &str, params: Value, timeout: Duration) -> Result<Value, String> {
        let id = self.next_id.fetch_add(1, Ordering::SeqCst);
        let (tx, rx) = mpsc::channel();
        {
            let mut pending = self.pending.lock().unwrap_or_else(|p| p.into_inner());
            if !self.alive.load(Ordering::SeqCst) {
                return Err(text("本地服务连接已断开", "The local service disconnected").to_owned());
            }
            pending.insert(id, tx);
        }
        let payload = json!({
            "jsonrpc": "2.0",
            "id": id,
            "method": method,
            "params": params,
        });
        if let Err(err) = self.send_line(&payload) {
            self.pending
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .remove(&id);
            return Err(err);
        }
        let response = match rx.recv_timeout(timeout) {
            Ok(result) => result?,
            Err(mpsc::RecvTimeoutError::Timeout) => {
                self.pending
                    .lock()
                    .unwrap_or_else(|p| p.into_inner())
                    .remove(&id);
                return Err(text(
                    &format!("本地服务调用超时（{} 秒）", timeout.as_secs()),
                    &format!(
                        "Local service request timed out after {} seconds",
                        timeout.as_secs()
                    ),
                )
                .to_owned());
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                return Err(text("本地服务连接已断开", "The local service disconnected").to_owned());
            }
        };
        if let Some(error) = response.get("error").filter(|v| !v.is_null()) {
            let msg = error["message"]
                .as_str()
                .map(str::to_owned)
                .unwrap_or_else(|| error.to_string());
            return Err(msg);
        }
        Ok(response["result"].clone())
    }

    fn initialize(&self) -> Result<(), String> {
        self.initialize_with_timeout(INITIALIZE_TIMEOUT)
    }

    fn initialize_with_timeout(&self, timeout: Duration) -> Result<(), String> {
        let params = json!({
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {
                "name": "agentnave-tray",
                "version": env!("CARGO_PKG_VERSION"),
            }
        });
        let result = self.request("initialize", params, timeout)?;
        if result.is_null() {
            return Err("Local service returned no initialize result".to_owned());
        }
        self.send_line(&json!({
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        }))
    }

    fn call_tool(&self, name: &str, arguments: Value, timeout: Duration) -> Result<Value, String> {
        let result = self.request(
            "tools/call",
            json!({
                "name": name,
                "arguments": arguments,
            }),
            timeout,
        )?;
        if result["isError"] == true {
            return Err(extract_tool_error(&result));
        }
        if let Some(structured) = result.get("structuredContent")
            && structured.is_object()
        {
            return Ok(structured.clone());
        }
        if let Some(text) = result["content"]
            .as_array()
            .and_then(|items| items.first())
            .and_then(|item| item["text"].as_str())
            && let Ok(parsed) = serde_json::from_str::<Value>(text)
        {
            return Ok(parsed);
        }
        Ok(result)
    }

    fn shutdown(&self) {
        self.alive.store(false, Ordering::SeqCst);
        // Closing stdin lets `agentnave-mcp` / `relay` exit cleanly via host EOF.
        *self.writer.lock().unwrap_or_else(|p| p.into_inner()) = None;
        let waiting: Vec<_> = self
            .pending
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .drain()
            .map(|(_, tx)| tx)
            .collect();
        for tx in waiting {
            let _ = tx.send(Err(text(
                "本地服务正在关闭",
                "The local service is shutting down",
            )
            .to_owned()));
        }
        let mut guard = self.child.lock().unwrap_or_else(|p| p.into_inner());
        if let Some(mut child) = guard.take() {
            let deadline = Instant::now() + SHUTDOWN_GRACE;
            loop {
                match child.try_wait() {
                    Ok(Some(_)) => break,
                    Ok(None) if Instant::now() < deadline => {
                        thread::sleep(Duration::from_millis(50));
                    }
                    _ => {
                        if let Some(mut tree) =
                            self.tree.lock().unwrap_or_else(|p| p.into_inner()).take()
                        {
                            tree.terminate();
                        }
                        crate::process::stop(&mut child, true);
                        break;
                    }
                }
            }
        }
        // Always release the Job Object handle once the child is reaped.
        let _ = self.tree.lock().unwrap_or_else(|p| p.into_inner()).take();
    }
}

impl Drop for McpClient {
    fn drop(&mut self) {
        self.shutdown();
    }
}

fn extract_tool_error(result: &Value) -> String {
    let joined: Vec<&str> = result["content"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|item| item["text"].as_str())
        .filter(|text| !text.trim().is_empty())
        .collect();
    if joined.is_empty() {
        text("本地服务调用失败", "Local service request failed").to_owned()
    } else {
        joined.join("\n")
    }
}

fn is_non_default_data_root(root: &Path) -> bool {
    if std::env::var_os("AGENTNAVE_DATA_DIR").is_some_and(|v| !v.is_empty()) {
        return true;
    }
    let default = dirs::home_dir().unwrap_or_default().join(".agentnave");
    root != default
}

fn default_uv_tools_dir() -> Option<PathBuf> {
    if let Some(dir) = std::env::var_os("UV_TOOL_DIR").filter(|v| !v.is_empty()) {
        return Some(PathBuf::from(dir));
    }
    #[cfg(windows)]
    {
        if let Some(appdata) = std::env::var_os("APPDATA").filter(|v| !v.is_empty()) {
            let uv = PathBuf::from(appdata).join("uv");
            let legacy = uv.join("data");
            return Some(if legacy.exists() { legacy } else { uv }.join("tools"));
        }
    }
    if let Some(xdg) = std::env::var_os("XDG_DATA_HOME").filter(|v| !v.is_empty()) {
        return Some(PathBuf::from(xdg).join("uv/tools"));
    }
    dirs::home_dir().map(|home| home.join(".local/share/uv/tools"))
}

fn uv_launcher(tools: &Path) -> Option<PathBuf> {
    if !crate::update::unified_service(tools) {
        return None;
    }
    let name = "agentnave-mcp";
    #[cfg(windows)]
    let candidate = tools.join("agentnave/Scripts").join(format!("{name}.exe"));
    #[cfg(not(windows))]
    let candidate = tools.join("agentnave/bin").join(name);
    crate::detect::executable(&candidate).then_some(candidate)
}

pub(crate) fn resolve_launcher(
    app_data: Option<&Path>,
    tool_dirs: Option<&ToolDirs>,
) -> Result<PathBuf, String> {
    if crate::PREVIEW {
        return Err(text(
            "预览版只读：不会启动本地服务通道",
            "Preview is read-only: the local service will not start",
        )
        .into());
    }
    if let Some(dir) = app_data
        && let Some(path) = crate::update::active_launcher(dir)
    {
        return Ok(path);
    }
    if let Some(tools) = tool_dirs.map(|d| d.tools.as_path())
        && let Some(path) = uv_launcher(tools)
    {
        return Ok(path);
    }
    if let Some(tools) = default_uv_tools_dir()
        && let Some(path) = uv_launcher(&tools)
    {
        return Ok(path);
    }
    Err(text(
        "未找到本机 AgentNave 服务（agentnave-mcp），请先在设置中安装或修复本机服务",
        "Local AgentNave service (agentnave-mcp) not found. Install or repair it in Settings",
    )
    .into())
}

pub fn shutdown(app: &AppHandle) {
    app.state::<BotRuntime>().shutdown_now();
}

impl BotRuntime {
    #[cfg(all(test, unix))]
    pub(crate) fn with_launcher(launcher: PathBuf) -> Self {
        let rt = Self::default();
        *rt.inner
            .launcher_override
            .lock()
            .unwrap_or_else(|p| p.into_inner()) = Some(launcher);
        rt
    }

    #[cfg(all(test, unix))]
    pub(crate) fn set_launcher(&self, launcher: PathBuf) {
        *self
            .inner
            .launcher_override
            .lock()
            .unwrap_or_else(|p| p.into_inner()) = Some(launcher);
    }

    #[cfg(all(test, unix))]
    pub(crate) fn set_probe_timeout(&self, timeout: Duration) {
        *self
            .inner
            .probe_timeout
            .lock()
            .unwrap_or_else(|p| p.into_inner()) = timeout;
    }

    #[cfg(all(test, unix))]
    pub(crate) fn has_live_shared_client(&self) -> bool {
        self.inner
            .client
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .as_ref()
            .is_some_and(|c| c.is_alive())
    }

    #[cfg(all(test, unix))]
    pub(crate) fn active_probe_count(&self) -> usize {
        self.inner
            .active_probes
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .len()
    }

    /// Reclaim the cached shared private client ONLY when it is completely idle (no running
    /// import jobs, no concurrent cold starts, and no in-flight RPCs). Called after an in-place
    /// service upgrade writes `active.json` so subsequent calls connect to the newly installed
    /// service without setting `stopping` or interrupting active work.
    pub(crate) fn recycle_idle_client(&self) -> bool {
        if self.inner.starting_spawns.load(Ordering::SeqCst) > 0
            || self.inner.dreaming.load(Ordering::SeqCst)
        {
            return false;
        }
        if !self
            .inner
            .in_flight_spawns
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .is_empty()
        {
            return false;
        }
        let has_active_job = self
            .inner
            .import_jobs
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .values()
            .any(|job| {
                !matches!(
                    job.status.as_str(),
                    "done" | "completed" | "failed" | "cancelled"
                )
            });
        if has_active_job {
            return false;
        }
        let recycled = {
            let mut guard = self.inner.client.lock().unwrap_or_else(|p| p.into_inner());
            let idle = guard.as_ref().is_some_and(|client| {
                client
                    .pending
                    .lock()
                    .unwrap_or_else(|p| p.into_inner())
                    .is_empty()
            });
            if idle { guard.take() } else { None }
        };
        if let Some(old) = recycled {
            old.shutdown();
            return true;
        }
        false
    }

    pub(crate) fn shutdown_now(&self) {
        self.inner.shutdown_now();
    }

    pub(crate) fn call_tool(
        &self,
        root: &Path,
        app_data: Option<&Path>,
        tool_dirs: Option<&ToolDirs>,
        name: &str,
        arguments: Value,
    ) -> Result<Value, String> {
        self.inner
            .call_tool(root, app_data, tool_dirs, name, arguments, CALL_TIMEOUT)
    }

    /// Take the single tray dream slot, or `None` while another dream run holds it.
    pub(crate) fn hold_dream(&self) -> Option<DreamHold> {
        self.inner
            .dreaming
            .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
            .is_ok()
            .then(|| DreamHold(Arc::clone(&self.inner.dreaming)))
    }

    pub(crate) fn dreaming(&self) -> bool {
        self.inner.dreaming.load(Ordering::SeqCst)
    }

    /// A private call with its own timeout that tells a rejection from an unknown outcome.
    pub(crate) fn call_tool_waiting(
        &self,
        root: &Path,
        app_data: Option<&Path>,
        tool_dirs: Option<&ToolDirs>,
        name: &str,
        arguments: Value,
        timeout: Duration,
    ) -> Result<Value, CallFailure> {
        self.inner
            .call_tool_classified(root, app_data, tool_dirs, name, arguments, timeout)
    }

    pub(crate) fn spawn_import_wait(
        &self,
        root: PathBuf,
        app_data: Option<PathBuf>,
        tool_dirs: Option<ToolDirs>,
        bot_id: String,
        invocation_id: String,
    ) {
        if crate::PREVIEW || invocation_id.trim().is_empty() {
            return;
        }
        {
            let mut jobs = self
                .inner
                .import_jobs
                .lock()
                .unwrap_or_else(|p| p.into_inner());
            jobs.insert(
                bot_id.clone(),
                ImportJob {
                    bot: bot_id.clone(),
                    invocation_id: invocation_id.clone(),
                    status: "running".to_owned(),
                    error: None,
                    updated_at: crate::update::rfc3339(SystemTime::now()),
                },
            );
        }
        let inner = Arc::clone(&self.inner);
        thread::spawn(move || {
            let manager_session_id = format!("tray-bot-memory:{bot_id}");
            let outcome = wait_for_task_output(
                &inner,
                &root,
                app_data.as_deref(),
                tool_dirs.as_ref(),
                &invocation_id,
                &manager_session_id,
            );
            let mut jobs = inner.import_jobs.lock().unwrap_or_else(|p| p.into_inner());
            if let Some(job) = jobs.get_mut(&bot_id)
                && job.invocation_id == invocation_id
            {
                match outcome {
                    Ok(_) => {
                        job.status = "done".to_owned();
                        job.error = None;
                    }
                    Err(err) => {
                        job.status = "failed".to_owned();
                        job.error = Some(err);
                    }
                }
                job.updated_at = crate::update::rfc3339(SystemTime::now());
            }
        });
    }

    pub(crate) fn import_job(&self, bot: &str) -> Option<ImportJob> {
        self.inner
            .import_jobs
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get(bot)
            .cloned()
    }

    pub(crate) fn update_preflight_blockers(&self) -> Vec<crate::update::Blocker> {
        self.preflight_blockers_inner(None, None)
    }

    /// Preflight the tray's private service before writing `bots.json` in the current format or
    /// switching the specialist root (ADR-0153).
    ///
    /// - When a shared private client is already running, inspects it **read-only**: timeouts,
    ///   errors, busy state, or unsupported `bots_version` only defer the upgrade and NEVER shut
    ///   down or evict the shared client (preserving in-flight imports and unread results).
    /// - When no shared client is running (`live_client` is `None`), spawns a short-lived,
    ///   isolated `EphemeralProbe` process that never enters the shared cache and is always shut
    ///   down and reaped before returning.
    pub(crate) fn bots_format_preflight_blockers(
        &self,
        root: &Path,
        app_data: Option<&Path>,
        tool_dirs: Option<&ToolDirs>,
    ) -> Vec<crate::update::Blocker> {
        self.preflight_blockers_inner(
            Some((root, app_data, tool_dirs)),
            Some(u64::from(super::roots::BOTS_VERSION)),
        )
    }

    fn preflight_blockers_inner(
        &self,
        cold_probe: Option<(&Path, Option<&Path>, Option<&ToolDirs>)>,
        min_bots_version: Option<u64>,
    ) -> Vec<crate::update::Blocker> {
        let mut blockers = Vec::new();
        {
            let jobs = self
                .inner
                .import_jobs
                .lock()
                .unwrap_or_else(|p| p.into_inner());
            if self.inner.dreaming.load(Ordering::SeqCst) {
                blockers.push(crate::update::Blocker {
                    kind: "memory_dream".to_owned(),
                    source: "tray-dream".to_owned(),
                    count: Some(1),
                    summary: text(
                        "记忆页的做梦正在运行",
                        "Memory organization (dream) is running",
                    )
                    .to_owned(),
                    action: text(
                        "请等待做梦结束后再重试",
                        "Wait for memory organization to finish and try again",
                    )
                    .to_owned(),
                });
            }
            for job in jobs.values() {
                if !matches!(
                    job.status.as_str(),
                    "done" | "completed" | "failed" | "cancelled"
                ) {
                    blockers.push(crate::update::Blocker {
                        kind: "bot_import".to_owned(),
                        source: format!("bot:{}", job.bot),
                        count: Some(1),
                        summary: text(
                            &format!("Bot {} 正在导入记忆", job.bot),
                            &format!("Specialist {} is importing memories", job.bot),
                        )
                        .to_owned(),
                        action: text(
                            "请等待记忆导入完成，或取消导入任务",
                            "Wait for the import to finish or cancel it",
                        )
                        .to_owned(),
                    });
                }
            }
        }
        let spawning = self.inner.starting_spawns.load(Ordering::SeqCst) > 0
            || !self
                .inner
                .in_flight_spawns
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .is_empty();
        if spawning {
            blockers.push(crate::update::Blocker {
                kind: "tray_service_unverified".to_owned(),
                source: "tray-private-service".to_owned(),
                count: None,
                summary: text(
                    "托盘本地私有服务通道正在启动，状态尚未确认",
                    "The tray app is starting its private service connection. Status is still unknown",
                ).to_owned(),
                action: text("请稍候片刻确认无未结任务后再重试", "Wait a moment, then check for unfinished tasks and try again").to_owned(),
            });
            return blockers;
        }
        let probing = !self
            .inner
            .active_probes
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .is_empty();
        if probing {
            blockers.push(crate::update::Blocker {
                kind: "tray_service_probing".to_owned(),
                source: "tray-private-service".to_owned(),
                count: None,
                summary: text(
                    "正在探测本机 AgentNave 服务的协议能力",
                    "Checking which protocol features the local AgentNave service supports",
                )
                .to_owned(),
                action: text(
                    "请等待当前探测完成后再重试",
                    "Wait for the check to finish and try again",
                )
                .to_owned(),
            });
            return blockers;
        }
        let live_client = self
            .inner
            .client
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .as_ref()
            .filter(|client| client.is_alive())
            .cloned();
        let probe_timeout = *self
            .inner
            .probe_timeout
            .lock()
            .unwrap_or_else(|p| p.into_inner());

        match live_client {
            Some(shared_client) => {
                // Strictly read-only inspection of the existing shared channel: never shut down
                // or evict it on error/timeout/version mismatch.
                inspect_client_for_preflight(
                    &shared_client,
                    min_bots_version,
                    probe_timeout,
                    &mut blockers,
                );
            }
            None => {
                if let Some((root, app_data, tool_dirs)) = cold_probe {
                    self.probe_ephemeral_on_disk(
                        root,
                        app_data,
                        tool_dirs,
                        min_bots_version,
                        probe_timeout,
                        &mut blockers,
                    );
                }
                // Re-check for BOTH update preflight and cold probe: if a shared client started
                // or appeared between the initial check and `live_client == None`, defer instead
                // of assuming quiescence.
                if blockers.is_empty() && self.shared_channel_active() {
                    blockers.push(crate::update::Blocker {
                        kind: "tray_service_busy".to_owned(),
                        source: "tray-private-service".to_owned(),
                        count: None,
                        summary: text(
                            "探测期间托盘私有服务通道已启动或有新任务进入",
                            "The tray app opened a private service connection or received new tasks during the check",
                        ).to_owned(),
                        action: text("请等待当前任务完成后再重试", "Wait for the current tasks to finish and try again").to_owned(),
                    });
                }
            }
        }
        blockers
    }

    fn shared_channel_active(&self) -> bool {
        if self.inner.starting_spawns.load(Ordering::SeqCst) > 0
            || self.inner.dreaming.load(Ordering::SeqCst)
        {
            return true;
        }
        if !self
            .inner
            .in_flight_spawns
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .is_empty()
        {
            return true;
        }
        if self
            .inner
            .client
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .as_ref()
            .is_some_and(|c| c.is_alive())
        {
            return true;
        }
        self.inner
            .import_jobs
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .values()
            .any(|job| {
                !matches!(
                    job.status.as_str(),
                    "done" | "completed" | "failed" | "cancelled"
                )
            })
    }

    /// Spawn a short-lived, private, non-shared MCP process solely to verify on-disk service
    /// capability (`list_invocations` + `bots_version`). The process is never cached in `client`,
    /// never accepts business calls, and is unconditionally shut down and reaped on drop.
    fn probe_ephemeral_on_disk(
        &self,
        root: &Path,
        app_data: Option<&Path>,
        tool_dirs: Option<&ToolDirs>,
        min_bots_version: Option<u64>,
        probe_timeout: Duration,
        blockers: &mut Vec<crate::update::Blocker>,
    ) {
        if crate::PREVIEW {
            blockers.push(crate::update::Blocker {
                kind: "tray_service_unverified".to_owned(),
                source: "tray-private-service".to_owned(),
                count: None,
                summary: text(
                    "预览版只读：不会启动本地服务探测或升级 bots.json",
                    "Preview is read-only: the local service check and bots.json upgrade are disabled",
                ).to_owned(),
                action: text("请在正式版中进行该操作", "Use the installed app for this operation").to_owned(),
            });
            return;
        }
        if self.inner.stopping.load(Ordering::SeqCst) {
            blockers.push(crate::update::Blocker {
                kind: "tray_service_unverified".to_owned(),
                source: "tray-private-service".to_owned(),
                count: None,
                summary: text(
                    "应用正在退出，已取消本机服务能力探测",
                    "The app is quitting. The local service check was canceled",
                )
                .to_owned(),
                action: text("请重新打开应用后再试", "Reopen the app and try again").to_owned(),
            });
            return;
        }
        let override_path = self
            .inner
            .launcher_override
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .clone();
        let launcher = match override_path {
            Some(path) => path,
            None => match resolve_launcher(app_data, tool_dirs) {
                Ok(path) => path,
                Err(err) => {
                    blockers.push(crate::update::Blocker {
                        kind: "tray_service_unverified".to_owned(),
                        source: "tray-private-service".to_owned(),
                        count: None,
                        summary: format!("{}{err}", text(
                            "无法启动或核实本机 AgentNave 服务的员工配置版本：",
                            "Failed to start the local AgentNave service or verify its Specialist configuration version: ",
                        )),
                        action: text(
                            "请先在设置中安装或升级本机 AgentNave 服务后再试（无需绑定客户端或登录账号）",
                            "Install or update the local AgentNave service in Settings and try again. No client setup or sign-in is required",
                        )
                            .to_owned(),
                    });
                    return;
                }
            },
        };
        let spawned = match McpClient::spawn_process(&launcher, root) {
            Ok(client) => client,
            Err(err) => {
                blockers.push(crate::update::Blocker {
                    kind: "tray_service_unverified".to_owned(),
                    source: "tray-private-service".to_owned(),
                    count: None,
                    summary: format!("{}{err}", text(
                        "无法启动或核实本机 AgentNave 服务的员工配置版本：",
                        "Failed to start the local AgentNave service or verify its Specialist configuration version: ",
                    )),
                    action: text(
                        "请先在设置中安装或升级本机 AgentNave 服务后再试（无需绑定客户端或登录账号）",
                        "Install or update the local AgentNave service in Settings and try again. No client setup or sign-in is required",
                    )
                        .to_owned(),
                });
                return;
            }
        };
        {
            let mut active = self
                .inner
                .active_probes
                .lock()
                .unwrap_or_else(|p| p.into_inner());
            if self.inner.stopping.load(Ordering::SeqCst) {
                drop(active);
                spawned.shutdown();
                blockers.push(crate::update::Blocker {
                    kind: "tray_service_unverified".to_owned(),
                    source: "tray-private-service".to_owned(),
                    count: None,
                    summary: text(
                        "应用正在退出，已取消本机服务能力探测",
                        "The app is quitting. The local service check was canceled",
                    )
                    .to_owned(),
                    action: text("请重新打开应用后再试", "Reopen the app and try again").to_owned(),
                });
                return;
            }
            active.push(Arc::clone(&spawned));
        }
        let probe = EphemeralProbe {
            inner: &self.inner,
            client: spawned,
        };
        if let Err(err) = probe.client.initialize_with_timeout(probe_timeout) {
            blockers.push(crate::update::Blocker {
                kind: "tray_service_unverified".to_owned(),
                source: "tray-private-service".to_owned(),
                count: None,
                summary: format!("{}{err}", text(
                    "无法初始化本机 AgentNave 服务探测通道：",
                    "Failed to initialize the local AgentNave service check: ",
                )),
                action:
                    text(
                        "请先在设置中安装或升级本机 AgentNave 服务后再试（无需绑定客户端或登录账号）",
                        "Install or update the local AgentNave service in Settings and try again. No client setup or sign-in is required",
                    )
                        .to_owned(),
            });
            return;
        }
        inspect_client_for_preflight(&probe.client, min_bots_version, probe_timeout, blockers);
    }

    pub(crate) fn clear_import_job(&self, bot: &str) {
        self.inner
            .import_jobs
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .remove(bot);
    }
}

impl BotRuntimeInner {
    fn desired_launcher(
        &self,
        app_data: Option<&Path>,
        tool_dirs: Option<&ToolDirs>,
    ) -> Result<PathBuf, String> {
        let override_path = self
            .launcher_override
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .clone();
        match override_path {
            Some(path) => Ok(path),
            None => resolve_launcher(app_data, tool_dirs),
        }
    }

    fn has_active_import_job(&self) -> bool {
        self.import_jobs
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .values()
            .any(|job| {
                !matches!(
                    job.status.as_str(),
                    "done" | "completed" | "failed" | "cancelled"
                )
            })
    }

    fn is_client_stale_and_idle(&self, client: &McpClient, wanted: Option<&Path>) -> bool {
        wanted.is_some_and(|path| client.launcher != path)
            && !self.has_active_import_job()
            && !self.dreaming.load(Ordering::SeqCst)
            && client
                .pending
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .is_empty()
    }

    fn get_client(
        &self,
        root: &Path,
        app_data: Option<&Path>,
        tool_dirs: Option<&ToolDirs>,
    ) -> Result<Arc<McpClient>, String> {
        if crate::PREVIEW {
            return Err(text(
                "预览版只读：不会启动本地服务通道",
                "Preview is read-only: the local service will not start",
            )
            .into());
        }
        let wanted = self.desired_launcher(app_data, tool_dirs).ok();
        {
            let guard = self.client.lock().unwrap_or_else(|p| p.into_inner());
            if self.stopping.load(Ordering::SeqCst) {
                return Err(text("应用正在退出", "The app is quitting").into());
            }
            if let Some(existing) = guard.as_ref()
                && existing.is_alive()
                && !self.is_client_stale_and_idle(existing, wanted.as_deref())
            {
                return Ok(Arc::clone(existing));
            }
        }

        // Serialize cold starts without blocking `shutdown_now()` (which never locks `spawn_lock`).
        let _spawn_guard = self.spawn_lock.lock().unwrap_or_else(|p| p.into_inner());
        let wanted = self.desired_launcher(app_data, tool_dirs).ok();
        let dead_or_stale = {
            let mut guard = self.client.lock().unwrap_or_else(|p| p.into_inner());
            if self.stopping.load(Ordering::SeqCst) {
                return Err(text("应用正在退出", "The app is quitting").into());
            }
            if let Some(existing) = guard.as_ref()
                && existing.is_alive()
                && !self.is_client_stale_and_idle(existing, wanted.as_deref())
            {
                return Ok(Arc::clone(existing));
            }
            guard.take()
        };
        if let Some(old) = dead_or_stale {
            old.shutdown();
        }

        // Register cold-start activity BEFORE `resolve_launcher` / `spawn_process` so preflight
        // never observes an unregistered startup window.
        self.starting_spawns.fetch_add(1, Ordering::SeqCst);
        let _starting = StartingSpawnGuard(&self.starting_spawns);

        let launcher = self.desired_launcher(app_data, tool_dirs)?;
        let spawned = McpClient::spawn_process(&launcher, root)?;
        {
            let mut in_flight = self
                .in_flight_spawns
                .lock()
                .unwrap_or_else(|p| p.into_inner());
            if self.stopping.load(Ordering::SeqCst) {
                drop(in_flight);
                spawned.shutdown();
                return Err(text("应用正在退出", "The app is quitting").into());
            }
            in_flight.push(Arc::clone(&spawned));
        }
        let init_res = spawned.initialize();
        if let Err(err) = init_res {
            self.in_flight_spawns
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .retain(|c| !Arc::ptr_eq(c, &spawned));
            spawned.shutdown();
            return Err(err);
        }

        // Publish `self.client` BEFORE removing from `in_flight_spawns` so preflight has zero
        // handoff gap between `in_flight_spawns` and `self.client`.
        let mut guard = self.client.lock().unwrap_or_else(|p| p.into_inner());
        if self.stopping.load(Ordering::SeqCst) {
            drop(guard);
            self.in_flight_spawns
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .retain(|c| !Arc::ptr_eq(c, &spawned));
            spawned.shutdown();
            return Err(text("应用正在退出", "The app is quitting").into());
        }
        let replaced = guard.replace(Arc::clone(&spawned));
        drop(guard);
        self.in_flight_spawns
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .retain(|c| !Arc::ptr_eq(c, &spawned));
        if let Some(old) = replaced {
            old.shutdown();
        }
        Ok(spawned)
    }

    fn call_tool(
        &self,
        root: &Path,
        app_data: Option<&Path>,
        tool_dirs: Option<&ToolDirs>,
        name: &str,
        arguments: Value,
        timeout: Duration,
    ) -> Result<Value, String> {
        self.call_tool_classified(root, app_data, tool_dirs, name, arguments, timeout)
            .map_err(|(CallFailure::Rejected(err) | CallFailure::Unknown(err))| err)
    }

    fn call_tool_classified(
        &self,
        root: &Path,
        app_data: Option<&Path>,
        tool_dirs: Option<&ToolDirs>,
        name: &str,
        arguments: Value,
        timeout: Duration,
    ) -> Result<Value, CallFailure> {
        let client = self
            .get_client(root, app_data, tool_dirs)
            .map_err(CallFailure::Rejected)?;
        let started = Instant::now();
        let result = client.call_tool(name, arguments, timeout);
        let alive = client.is_alive();
        if result.is_err() && !alive {
            let removed = {
                let mut guard = self.client.lock().unwrap_or_else(|p| p.into_inner());
                if guard
                    .as_ref()
                    .is_some_and(|current| Arc::ptr_eq(current, &client))
                {
                    guard.take()
                } else {
                    None
                }
            };
            if let Some(dead) = removed {
                dead.shutdown();
            }
        }
        result.map_err(|err| {
            if !alive || started.elapsed() >= timeout {
                CallFailure::Unknown(err)
            } else {
                CallFailure::Rejected(err)
            }
        })
    }

    fn shutdown_now(&self) {
        self.stopping.store(true, Ordering::SeqCst);
        let client = self.client.lock().unwrap_or_else(|p| p.into_inner()).take();
        let initializing: Vec<Arc<McpClient>> = self
            .in_flight_spawns
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .drain(..)
            .collect();
        let probes: Vec<Arc<McpClient>> = self
            .active_probes
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .drain(..)
            .collect();
        if let Some(client) = client {
            client.shutdown();
        }
        for pending in initializing {
            pending.shutdown();
        }
        for probe in probes {
            probe.shutdown();
        }
    }
}

fn inspect_client_for_preflight(
    client: &McpClient,
    min_bots_version: Option<u64>,
    timeout: Duration,
    blockers: &mut Vec<crate::update::Blocker>,
) {
    let before_pending = client
        .pending
        .lock()
        .unwrap_or_else(|p| p.into_inner())
        .len();
    if before_pending > 0 {
        blockers.push(crate::update::Blocker {
            kind: "tray_service_busy".to_owned(),
            source: "tray-private-service".to_owned(),
            count: Some(before_pending as u64),
            summary: text(
                &format!(
                    "托盘私有服务通道仍有 {before_pending} 个在途请求正在处理"
                ),
                &format!(
                    "Requests still in progress on the tray app's private connection: {before_pending}"
                ),
            ).to_owned(),
            action: text(
                "请等待当前记忆保存或导入请求返回后再重试",
                "Wait for the current memory save or import request to finish and try again",
            ).to_owned(),
        });
        return;
    }
    let before_next_id = client.next_id.load(Ordering::SeqCst);
    match client.call_tool("list_invocations", json!({}), timeout) {
        Ok(listed) => {
            let after_pending = client
                .pending
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .len();
            let after_next_id = client.next_id.load(Ordering::SeqCst);
            let rpc_traffic = after_pending > 0 || after_next_id != before_next_id + 1;
            let safe = listed["restart_safe"].as_bool().unwrap_or(false);
            let unsettled = listed["invocations"].as_array().is_some_and(|items| {
                items.iter().any(|item| {
                    item["status"].as_str() == Some("running")
                        || item["result_read"].as_bool() != Some(true)
                })
            });
            if !safe || unsettled || rpc_traffic {
                let reported = listed["blockers"].as_array().cloned().unwrap_or_default();
                if rpc_traffic || reported.is_empty() {
                    blockers.push(crate::update::Blocker {
                        kind: "tray_service_busy".to_owned(),
                        source: "tray-private-service".to_owned(),
                        count: None,
                        summary: if rpc_traffic {
                            text(
                                "探测期间托盘私有服务通道有新的在途请求往来",
                                "New requests passed through the tray app's private connection during the check",
                            ).to_owned()
                        } else {
                            text(
                                "托盘私有服务通道仍有未结任务或未收结果",
                                "The tray app's private connection still has unfinished tasks or uncollected results",
                            ).to_owned()
                        },
                        action: text(
                            "请在记忆页等待导入或保存结束、收取结果或取消后再重试",
                            "On the Memory page, wait for imports or saves to finish, collect the results or cancel the task, then try again",
                        ).to_owned(),
                    });
                } else if blockers.is_empty() {
                    for item in reported {
                        blockers.push(crate::update::Blocker {
                            kind: item["kind"]
                                .as_str()
                                .unwrap_or("tray_service_busy")
                                .to_owned(),
                            source: "tray-private-service".to_owned(),
                            count: item["count"].as_u64(),
                            summary: item["summary"]
                                .as_str()
                                .unwrap_or(text("托盘私有服务仍有未结工作", "The tray app's private service still has unfinished work"))
                                .to_owned(),
                            action: item["action"]
                                .as_str()
                                .unwrap_or(text(
                                    "请先完成答复、收取或取消后再重试",
                                    "Reply, collect the results or cancel the task before trying again",
                                ))
                                .to_owned(),
                        });
                    }
                }
            } else if let Some(required) = min_bots_version
                && listed["bots_version"].as_u64() != Some(required)
            {
                blockers.push(crate::update::Blocker {
                    kind: "tray_service_unsupported_bots_format".to_owned(),
                    source: "tray-private-service".to_owned(),
                    count: None,
                    summary: text(
                        &format!(
                            "托盘私有服务通道不支持 bots.json v{required}（缺少或不满足整数 bots_version == {required}）"
                        ),
                        &format!(
                            "The tray app's private service does not support bots.json v{required} (bots_version must be the integer {required})"
                        ),
                    ).to_owned(),
                    action: text(
                        "请先升级并重启本机服务后再试（无需绑定客户端或登录账号）",
                        "Update and restart the local service and try again. No client setup or sign-in is required",
                    ).to_owned(),
                });
            }
        }
        Err(_) => {
            blockers.push(crate::update::Blocker {
                kind: "tray_service_unverified".to_owned(),
                source: "tray-private-service".to_owned(),
                count: None,
                summary: text(
                    "无法核实托盘私有服务通道的当前状态",
                    "Cannot verify the status of the tray app's private service connection",
                ).to_owned(),
                action: text(
                    "请确认本机 AgentNave 服务已正常安装、且记忆导入已收尾或取消后再重试",
                    "Check that the local AgentNave service is installed and memory imports have finished or been canceled, then try again",
                )
                    .to_owned(),
            });
        }
    }
}

fn merge_object_fields(target: &mut Map<String, Value>, source: &Map<String, Value>) {
    for (key, value) in source {
        if matches!(
            key.as_str(),
            "round_id" | "seat_id" | "invocation_id" | "field"
        ) {
            continue;
        }
        if matches!(
            key.as_str(),
            "prompts" | "worker_asks" | "follow_up" | "file_conflicts" | "warnings"
        ) && let Some(src_arr) = value.as_array()
        {
            let entry = target
                .entry(key.clone())
                .or_insert_with(|| Value::Array(Vec::new()));
            if let Some(dst_arr) = entry.as_array_mut() {
                dst_arr.extend(src_arr.iter().cloned());
                continue;
            }
        }
        target.insert(key.clone(), value.clone());
    }
}

pub(crate) fn merge_wait_overflow(first: &mut Value, raw_items: Vec<Value>) {
    let mut fragments: HashMap<u64, Vec<(u64, String)>> = HashMap::new();
    let mut items: Vec<Value> = Vec::new();
    for item in raw_items {
        if let Some(item_no) = item.get("item").and_then(Value::as_u64)
            && let Some(part_no) = item.get("part").and_then(Value::as_u64)
            && let Some(chunk) = item.get("json_fragment").and_then(Value::as_str)
        {
            fragments
                .entry(item_no)
                .or_default()
                .push((part_no, chunk.to_owned()));
        } else {
            items.push(item);
        }
    }
    let mut ordered_frags: Vec<(u64, Vec<(u64, String)>)> = fragments.into_iter().collect();
    ordered_frags.sort_by_key(|(no, _)| *no);
    for (_, mut parts) in ordered_frags {
        parts.sort_by_key(|(part, _)| *part);
        let joined: String = parts.into_iter().map(|(_, s)| s).collect();
        if let Ok(parsed) = serde_json::from_str::<Value>(&joined) {
            items.push(parsed);
        }
    }

    for item in items {
        let Some(obj) = item.as_object() else {
            continue;
        };
        if let Some(extra_updates) = obj.get("updates").and_then(Value::as_array) {
            if let Some(dst) = first.get_mut("updates").and_then(Value::as_array_mut) {
                dst.extend(extra_updates.iter().cloned());
            }
            continue;
        }
        if let Some(extra_rounds) = obj.get("rounds").and_then(Value::as_array) {
            if let Some(dst) = first.get_mut("rounds").and_then(Value::as_array_mut) {
                dst.extend(extra_rounds.iter().cloned());
            }
            continue;
        }
        if let Some(round_id) = obj.get("round_id").and_then(Value::as_str) {
            if let Some(rounds) = first.get_mut("rounds").and_then(Value::as_array_mut)
                && let Some(round) = rounds
                    .iter_mut()
                    .find(|r| r["round_id"].as_str() == Some(round_id))
            {
                if let Some(seat_id) = obj.get("seat_id").and_then(Value::as_str) {
                    if let Some(seats) = round.get_mut("seats").and_then(Value::as_array_mut)
                        && let Some(seat) = seats
                            .iter_mut()
                            .find(|s| s["seat_id"].as_str() == Some(seat_id))
                        && let Some(seat_map) = seat.as_object_mut()
                    {
                        merge_object_fields(seat_map, obj);
                    }
                } else if let Some(round_map) = round.as_object_mut() {
                    merge_object_fields(round_map, obj);
                }
            }
            continue;
        }
        if let Some(inv_id) = obj.get("invocation_id").and_then(Value::as_str)
            && let Some(updates) = first.get_mut("updates").and_then(Value::as_array_mut)
            && let Some(update) = updates
                .iter_mut()
                .find(|u| u["invocation_id"].as_str() == Some(inv_id))
            && let Some(update_map) = update.as_object_mut()
        {
            merge_object_fields(update_map, obj);
        }
    }
}

fn wait_and_collect_pages(
    inner: &BotRuntimeInner,
    root: &Path,
    app_data: Option<&Path>,
    tool_dirs: Option<&ToolDirs>,
    first_args: Value,
    manager_session_id: &str,
) -> Result<Value, String> {
    let mut first = inner.call_tool(root, app_data, tool_dirs, "wait", first_args, WAIT_TIMEOUT)?;
    let mut cursor = first["cursor"]
        .as_str()
        .filter(|s| !s.is_empty())
        .map(str::to_owned);
    let mut overflow = Vec::new();
    let mut pages = 0usize;
    while let Some(cur) = cursor {
        if inner.stopping.load(Ordering::SeqCst) {
            return Err(text("应用正在退出", "The app is quitting").into());
        }
        if pages >= MAX_WAIT_PAGES {
            return Err(text(
                &format!(
                    "服务返回分页超过上限（{MAX_WAIT_PAGES} 页），结果未完整收齐"
                ),
                &format!(
                    "The service exceeded the limit of {MAX_WAIT_PAGES} pages. Some results are missing"
                ),
            ).to_owned());
        }
        pages += 1;
        let page = inner.call_tool(
            root,
            app_data,
            tool_dirs,
            "wait",
            json!({
                "cursor": cur,
                "manager_session_id": manager_session_id,
            }),
            CALL_TIMEOUT,
        )?;
        if let Some(items) = page["transport_items"].as_array() {
            overflow.extend(items.iter().cloned());
        }
        cursor = page["cursor"]
            .as_str()
            .filter(|s| !s.is_empty())
            .map(str::to_owned);
    }
    if !overflow.is_empty() {
        merge_wait_overflow(&mut first, overflow);
    }
    Ok(first)
}

fn read_attachment_output(root: &Path, attachment_path: &str) -> Result<String, String> {
    let path = Path::new(attachment_path);
    if !path.is_absolute() || !super::store::plain_file(path) {
        return Err(text(
            "附件结果文件不存在或不可安全读取",
            "The result attachment is missing or cannot be read safely",
        )
        .into());
    }
    let attach_root = root.join("attachments");
    if !super::store::plain_dir(&attach_root) {
        return Err(text(
            "附件根目录不可用",
            "The attachments directory is unavailable",
        )
        .into());
    }
    let base_real = std::fs::canonicalize(&attach_root).unwrap_or(attach_root);
    let file_real = std::fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    if !file_real.starts_with(&base_real) {
        return Err(text(
            "附件结果路径越界",
            "The result path is outside the attachments directory",
        )
        .into());
    }
    std::fs::read_to_string(path).map_err(|err| {
        format!(
            "{}{err}",
            text("无法读取附件结果：", "Cannot read the result attachment: ")
        )
    })
}

fn wait_for_task_output(
    inner: &BotRuntimeInner,
    root: &Path,
    app_data: Option<&Path>,
    tool_dirs: Option<&ToolDirs>,
    invocation_id: &str,
    manager_session_id: &str,
) -> Result<String, String> {
    loop {
        if inner.stopping.load(Ordering::SeqCst) {
            return Err(text("应用正在退出", "The app is quitting").into());
        }
        let val = wait_and_collect_pages(
            inner,
            root,
            app_data,
            tool_dirs,
            json!({
                "ids": [invocation_id],
                "wait_seconds": 270,
                "manager_session_id": manager_session_id,
            }),
            manager_session_id,
        )?;
        let update = val["updates"]
            .as_array()
            .and_then(|items| {
                items
                    .iter()
                    .find(|u| u["invocation_id"].as_str() == Some(invocation_id))
                    .or_else(|| items.first())
            })
            .unwrap_or(&Value::Null);
        let status = update["status"].as_str().unwrap_or("");
        if status == "succeeded" {
            if let Some(text) = update["output"].as_str().filter(|s| !s.trim().is_empty()) {
                return Ok(text.to_owned());
            }
            if let Some(attach) = update["attachment_path"]
                .as_str()
                .filter(|s| !s.trim().is_empty())
            {
                return read_attachment_output(root, attach);
            }
            return Err(text(
                "任务已完成，但未能读取返回结果",
                "The task finished, but its result could not be read",
            )
            .into());
        }
        if matches!(status, "failed" | "cancelled" | "blocked") {
            let reason = update["error"]["message"]
                .as_str()
                .filter(|s| !s.trim().is_empty())
                .unwrap_or(status);
            return Err(format!(
                "{}{reason}",
                text("后台任务失败：", "Background task failed: ")
            ));
        }
        if val["all_finished"] == true {
            return Err(text(
                "后台任务已结束但未返回成功状态",
                "The background task ended without reporting success",
            )
            .into());
        }
    }
}
