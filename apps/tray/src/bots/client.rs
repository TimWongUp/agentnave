use crate::process::hide_window;
use crate::tool_dirs::ToolDirs;
use serde::Serialize;
use serde_json::{Map, Value, json};
use std::collections::{HashMap, HashSet};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::thread;
use std::time::{Duration, Instant, SystemTime};
use tauri::{AppHandle, Manager};

const INITIALIZE_TIMEOUT: Duration = Duration::from_secs(30);
const CALL_TIMEOUT: Duration = Duration::from_secs(60);
const WAIT_TIMEOUT: Duration = Duration::from_secs(330);
// Exceeds the MCP server's 2s graceful shutdown window so `relay` + inner server exit cleanly.
const SHUTDOWN_GRACE: Duration = Duration::from_secs(4);
const MAX_WAIT_PAGES: usize = 64;

#[derive(Clone, Debug, Serialize)]
pub(crate) struct QueuedMessage {
    #[serde(rename = "id")]
    pub queue_id: String,
    #[serde(rename = "text")]
    pub prompt: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mentions: Option<Vec<String>>,
    pub all_members: bool,
    pub is_winding_down: bool,
    pub created_at: String,
}

#[derive(Clone, Debug, Serialize)]
pub(crate) struct PendingPrompt {
    pub invocation_id: String,
    pub prompt_id: String,
    pub seat_id: String,
    pub kind: String,
    pub tool_name: String,
    pub tool_input: String,
    pub questions: Vec<Value>,
}

#[derive(Clone, Debug, Serialize)]
pub(crate) struct RoomRuntime {
    pub room_id: String,
    pub conversation_id: Option<String>,
    pub active_round_id: Option<String>,
    pub running: bool,
    pub starting: bool,
    pub seat_stages: HashMap<String, String>,
    pub queued_messages: Vec<QueuedMessage>,
    pub pending_prompts: Vec<PendingPrompt>,
    pub last_error: Option<String>,
    #[serde(skip)]
    committed_seats: HashSet<String>,
    #[serde(skip)]
    cancel_pending: bool,
    #[serde(skip)]
    cancel_epoch: u64,
}

impl RoomRuntime {
    pub(crate) fn new(room_id: &str) -> Self {
        Self {
            room_id: room_id.to_owned(),
            conversation_id: None,
            active_round_id: None,
            running: false,
            seat_stages: HashMap::new(),
            queued_messages: Vec::new(),
            pending_prompts: Vec::new(),
            last_error: None,
            committed_seats: HashSet::new(),
            starting: false,
            cancel_pending: false,
            cancel_epoch: 0,
        }
    }
}

#[derive(Clone, Debug, Serialize)]
pub(crate) struct ImportJob {
    pub bot: String,
    pub invocation_id: String,
    pub status: String,
    pub error: Option<String>,
    pub updated_at: String,
}

pub(crate) struct SendOutcome {
    pub queued: bool,
    pub queue_id: Option<String>,
    pub group_id: Option<String>,
    pub round_id: Option<String>,
    pub runtime: RoomRuntime,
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
                in_flight_spawns: Mutex::new(Vec::new()),
                rooms: Mutex::new(HashMap::new()),
                import_jobs: Mutex::new(HashMap::new()),
                stopping: AtomicBool::new(false),
                next_queue_id: AtomicU64::new(1),
                launcher_override: Mutex::new(None),
            }),
        }
    }
}

struct BotRuntimeInner {
    client: Mutex<Option<Arc<McpClient>>>,
    spawn_lock: Mutex<()>,
    in_flight_spawns: Mutex<Vec<Arc<McpClient>>>,
    rooms: Mutex<HashMap<String, RoomRuntime>>,
    import_jobs: Mutex<HashMap<String, ImportJob>>,
    stopping: AtomicBool,
    next_queue_id: AtomicU64,
    launcher_override: Mutex<Option<PathBuf>>,
}

type PendingReplies = Arc<Mutex<HashMap<u64, mpsc::Sender<Result<Value, String>>>>>;

pub(crate) struct SendRoomParams<'a> {
    pub root: &'a Path,
    pub app_data: Option<PathBuf>,
    pub tool_dirs: Option<ToolDirs>,
    pub room_id: &'a str,
    pub prompt: &'a str,
    pub mentions: Option<Vec<String>>,
    pub all_members: bool,
    pub is_winding_down: bool,
    pub conversation_id: Option<String>,
}

pub(crate) struct AnswerPromptParams<'a> {
    pub root: &'a Path,
    pub app_data: Option<&'a Path>,
    pub tool_dirs: Option<&'a ToolDirs>,
    pub room_id: &'a str,
    pub invocation_id: &'a str,
    pub prompt_id: &'a str,
    pub decision: Option<&'a str>,
    pub reason: Option<&'a str>,
    pub answers: Option<&'a Value>,
}

struct McpClient {
    next_id: AtomicU64,
    writer: Mutex<Option<ChildStdin>>,
    pending: PendingReplies,
    child: Mutex<Option<Child>>,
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
        hide_window(&mut cmd);
        cmd.env("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1");
        if is_non_default_data_root(data_root) {
            cmd.env("AGENTNAVE_DATA_DIR", data_root);
        }
        let mut child = cmd
            .spawn()
            .map_err(|err| format!("无法启动本地服务通道：{err}"))?;
        let stdin = child
            .stdin
            .take()
            .ok_or_else(|| "无法打开本地服务标准输入".to_owned())?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| "无法打开本地服务标准输出".to_owned())?;

        let pending: PendingReplies = Arc::new(Mutex::new(HashMap::new()));
        let client = Arc::new(Self {
            next_id: AtomicU64::new(1),
            writer: Mutex::new(Some(stdin)),
            pending: Arc::clone(&pending),
            child: Mutex::new(Some(child)),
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
                let _ = tx.send(Err("本地服务连接已断开".to_owned()));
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
        let mut line =
            serde_json::to_string(payload).map_err(|err| format!("序列化 MCP 请求失败：{err}"))?;
        line.push('\n');
        let mut guard = self.writer.lock().unwrap_or_else(|p| p.into_inner());
        let Some(stdin) = guard.as_mut() else {
            return Err("本地服务输入通道已关闭".to_owned());
        };
        if let Err(err) = stdin
            .write_all(line.as_bytes())
            .and_then(|()| stdin.flush())
        {
            self.alive.store(false, Ordering::SeqCst);
            *guard = None;
            return Err(format!("发送 MCP 请求失败：{err}"));
        }
        Ok(())
    }

    fn request(&self, method: &str, params: Value, timeout: Duration) -> Result<Value, String> {
        let id = self.next_id.fetch_add(1, Ordering::SeqCst);
        let (tx, rx) = mpsc::channel();
        {
            let mut pending = self.pending.lock().unwrap_or_else(|p| p.into_inner());
            if !self.alive.load(Ordering::SeqCst) {
                return Err("本地服务连接已断开".to_owned());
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
                return Err(format!("本地服务调用超时（{} 秒）", timeout.as_secs()));
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                return Err("本地服务连接已断开".to_owned());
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
        let params = json!({
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {
                "name": "agentnave-tray",
                "version": env!("CARGO_PKG_VERSION"),
            }
        });
        let result = self.request("initialize", params, INITIALIZE_TIMEOUT)?;
        if result.is_null() {
            return Err("本地服务 initialize 未返回结果".to_owned());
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
            let _ = tx.send(Err("本地服务正在关闭".to_owned()));
        }
        let mut guard = self.child.lock().unwrap_or_else(|p| p.into_inner());
        if let Some(mut child) = guard.take() {
            let deadline = Instant::now() + SHUTDOWN_GRACE;
            loop {
                match child.try_wait() {
                    Ok(Some(_)) => return,
                    Ok(None) if Instant::now() < deadline => {
                        thread::sleep(Duration::from_millis(50));
                    }
                    _ => {
                        let _ = child.kill();
                        let _ = child.wait();
                        return;
                    }
                }
            }
        }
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
        "本地服务调用失败".to_owned()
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
        return Err("预览版只读：不会启动本地服务通道".into());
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
    Err("未找到本机 AgentNave 服务（agentnave-mcp），请先在设置中安装或修复本机服务".into())
}

pub fn shutdown(app: &AppHandle) {
    app.state::<BotRuntime>().shutdown_now();
}

impl BotRuntime {
    #[cfg(test)]
    pub(crate) fn with_launcher(launcher: PathBuf) -> Self {
        let rt = Self::default();
        *rt.inner
            .launcher_override
            .lock()
            .unwrap_or_else(|p| p.into_inner()) = Some(launcher);
        rt
    }

    #[cfg(test)]
    pub(crate) fn drain_once_for_test(&self, root: &Path, room_id: &str) -> Option<String> {
        self.inner.drain_until_running(root, None, None, room_id)
    }

    #[cfg(test)]
    pub(crate) fn insert_room_for_test(&self, room_id: &str, room: RoomRuntime) {
        self.inner
            .rooms
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .insert(room_id.to_owned(), room);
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
        let mut blockers = Vec::new();
        {
            let rooms = self.inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
            for room in rooms.values() {
                if !room.pending_prompts.is_empty() {
                    blockers.push(crate::update::Blocker {
                        kind: "room_prompt".to_owned(),
                        source: format!("room:{}", room.room_id),
                        summary: format!(
                            "Bot 房间 {} 有 {} 条待答审批或提问",
                            room.room_id,
                            room.pending_prompts.len()
                        ),
                        action: "请在房间中先答复审批或提问，或点击取消".to_owned(),
                    });
                }
                if !room.queued_messages.is_empty() {
                    blockers.push(crate::update::Blocker {
                        kind: "room_queue".to_owned(),
                        source: format!("room:{}", room.room_id),
                        summary: format!(
                            "Bot 房间 {} 有 {} 条排队消息",
                            room.room_id,
                            room.queued_messages.len()
                        ),
                        action: "请等待排队消息处理完成，或点击取消队列".to_owned(),
                    });
                }
                if room.running || room.starting || room.active_round_id.is_some() {
                    blockers.push(crate::update::Blocker {
                        kind: "room_running".to_owned(),
                        source: format!("room:{}", room.room_id),
                        summary: format!("Bot 房间 {} 正在运行中", room.room_id),
                        action: "请等待本轮回答完成，或点击取消".to_owned(),
                    });
                }
            }
        }
        {
            let jobs = self
                .inner
                .import_jobs
                .lock()
                .unwrap_or_else(|p| p.into_inner());
            for job in jobs.values() {
                if !matches!(job.status.as_str(), "completed" | "failed" | "cancelled") {
                    blockers.push(crate::update::Blocker {
                        kind: "bot_import".to_owned(),
                        source: format!("bot:{}", job.bot),
                        summary: format!("Bot {} 正在导入记忆", job.bot),
                        action: "请等待记忆导入完成，或取消导入任务".to_owned(),
                    });
                }
            }
        }
        let spawning = !self
            .inner
            .in_flight_spawns
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .is_empty();
        if spawning {
            blockers.push(crate::update::Blocker {
                kind: "tray_service_unverified".to_owned(),
                source: "tray-private-service".to_owned(),
                summary: "托盘本地私有服务通道正在启动，状态尚未确认".to_owned(),
                action: "请稍候片刻确认无未结任务后再重试更新".to_owned(),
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
        let Some(client) = live_client else {
            return blockers;
        };
        match client.call_tool("list_invocations", json!({}), Duration::from_secs(5)) {
            Ok(listed) => {
                let safe = listed["restart_safe"].as_bool().unwrap_or(false);
                let unsettled = listed["invocations"].as_array().is_some_and(|items| {
                    items.iter().any(|item| {
                        item["status"].as_str() == Some("running")
                            || item["result_read"].as_bool() != Some(true)
                    })
                });
                if !safe || unsettled {
                    let reported = listed["blockers"].as_array().cloned().unwrap_or_default();
                    if reported.is_empty() {
                        blockers.push(crate::update::Blocker {
                            kind: "tray_service_busy".to_owned(),
                            source: "tray-private-service".to_owned(),
                            summary: "托盘私有服务通道仍有未结任务或未收结果".to_owned(),
                            action: "请在房间或记忆页等待结束、收取结果或取消后再重试更新"
                                .to_owned(),
                        });
                    } else if blockers.is_empty() {
                        for item in reported {
                            blockers.push(crate::update::Blocker {
                                kind: item["kind"]
                                    .as_str()
                                    .unwrap_or("tray_service_busy")
                                    .to_owned(),
                                source: "tray-private-service".to_owned(),
                                summary: item["summary"]
                                    .as_str()
                                    .unwrap_or("托盘私有服务仍有未结工作")
                                    .to_owned(),
                                action: item["action"]
                                    .as_str()
                                    .unwrap_or("请先完成答复、收取或取消后再重试更新")
                                    .to_owned(),
                            });
                        }
                    }
                }
            }
            Err(_) => {
                blockers.push(crate::update::Blocker {
                    kind: "tray_service_unverified".to_owned(),
                    source: "tray-private-service".to_owned(),
                    summary: "无法核实托盘私有服务通道的当前状态".to_owned(),
                    action: "请确认房间与导入任务已收尾或取消后再重试更新".to_owned(),
                });
            }
        }
        blockers
    }

    pub(crate) fn clear_import_job(&self, bot: &str) {
        self.inner
            .import_jobs
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .remove(bot);
    }

    pub(crate) fn clear_room_conversation(&self, room_id: &str) {
        let mut rooms = self.inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
        if let Some(room) = rooms.get_mut(room_id)
            && !room.running
            && !room.starting
        {
            room.conversation_id = None;
        }
    }

    pub(crate) fn clear_all_idle_room_conversations(&self) {
        let mut rooms = self.inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
        for room in rooms.values_mut() {
            if !room.running && !room.starting {
                room.conversation_id = None;
            }
        }
    }

    pub(crate) fn snapshot_rooms_with_live(
        &self,
        live_seats: &HashMap<String, (Option<String>, HashMap<String, Value>)>,
    ) -> Value {
        let mut rooms = self.inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
        for room in rooms.values_mut() {
            if !room.running {
                continue;
            }
            let Some(cid) = room.conversation_id.as_deref() else {
                continue;
            };
            let Some((live_round_id, seats)) = live_seats.get(cid) else {
                continue;
            };
            if room.active_round_id.is_some()
                && live_round_id.as_deref() != room.active_round_id.as_deref()
            {
                continue;
            }
            for (seat_id, tail) in seats {
                let active_output = tail["output"]
                    .as_str()
                    .is_some_and(|s| !s.trim().is_empty())
                    || tail["output_at"]
                        .as_str()
                        .is_some_and(|s| !s.trim().is_empty())
                    || tail["tools"].as_array().is_some_and(|arr| !arr.is_empty())
                    || tail["doing"]
                        .as_str()
                        .is_some_and(|d| !d.trim().is_empty() && d != "reading");
                if active_output {
                    let current = room.seat_stages.get(seat_id).map(String::as_str);
                    if matches!(current, None | Some("reading" | "idle")) {
                        room.committed_seats.insert(seat_id.clone());
                        room.seat_stages
                            .insert(seat_id.clone(), "working".to_owned());
                    }
                }
            }
        }
        let snapshot = rooms.clone();
        drop(rooms);
        json!({
            "preview": crate::PREVIEW,
            "rooms": snapshot,
        })
    }

    pub(crate) fn send_room_message(
        &self,
        params: SendRoomParams<'_>,
    ) -> Result<SendOutcome, String> {
        let SendRoomParams {
            root,
            app_data,
            tool_dirs,
            room_id,
            prompt,
            mentions,
            all_members,
            is_winding_down,
            conversation_id,
        } = params;
        if crate::PREVIEW {
            return Err("预览版只读：不会启动本地服务通道".into());
        }
        {
            let mut rooms = self.inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
            let room = rooms
                .entry(room_id.to_owned())
                .or_insert_with(|| RoomRuntime::new(room_id));
            if room.conversation_id.is_none()
                && let Some(cid) = conversation_id.as_ref().filter(|s| !s.trim().is_empty())
            {
                room.conversation_id = Some(cid.clone());
            }
            if room.active_round_id.is_some() || room.starting || !room.queued_messages.is_empty() {
                let seq = self.inner.next_queue_id.fetch_add(1, Ordering::SeqCst);
                let queue_id = format!("q-{seq}");
                room.queued_messages.push(QueuedMessage {
                    queue_id: queue_id.clone(),
                    prompt: prompt.to_owned(),
                    mentions,
                    all_members,
                    is_winding_down,
                    created_at: crate::update::rfc3339(SystemTime::now()),
                });
                let runtime_snapshot = room.clone();
                let need_drain = room.active_round_id.is_none() && !room.starting;
                drop(rooms);
                if need_drain {
                    BotRuntimeInner::maybe_drain_queue(
                        Arc::clone(&self.inner),
                        root.to_path_buf(),
                        app_data,
                        tool_dirs,
                        room_id.to_owned(),
                    );
                }
                return Ok(SendOutcome {
                    queued: true,
                    queue_id: Some(queue_id),
                    group_id: runtime_snapshot.conversation_id.clone(),
                    round_id: runtime_snapshot.active_round_id.clone(),
                    runtime: runtime_snapshot,
                });
            }
            room.starting = true;
            room.cancel_pending = false;
            room.last_error = None;
        }

        let started = self.inner.start_round(
            root,
            app_data.as_deref(),
            tool_dirs.as_ref(),
            room_id,
            prompt,
            mentions,
            all_members,
            is_winding_down,
            conversation_id.as_deref(),
        );
        match started {
            Ok((group_id, round_id, runtime)) => {
                if runtime.running {
                    BotRuntimeInner::spawn_wait_loop(
                        Arc::clone(&self.inner),
                        root.to_path_buf(),
                        app_data,
                        tool_dirs,
                        room_id.to_owned(),
                        round_id.clone().unwrap_or_default(),
                    );
                } else {
                    BotRuntimeInner::maybe_drain_queue(
                        Arc::clone(&self.inner),
                        root.to_path_buf(),
                        app_data,
                        tool_dirs,
                        room_id.to_owned(),
                    );
                }
                Ok(SendOutcome {
                    queued: false,
                    queue_id: None,
                    group_id,
                    round_id,
                    runtime,
                })
            }
            Err(err) => {
                BotRuntimeInner::maybe_drain_queue(
                    Arc::clone(&self.inner),
                    root.to_path_buf(),
                    app_data,
                    tool_dirs,
                    room_id.to_owned(),
                );
                Err(err)
            }
        }
    }

    pub(crate) fn cancel_room(
        &self,
        root: &Path,
        app_data: Option<&Path>,
        tool_dirs: Option<&ToolDirs>,
        room_id: &str,
        queue_id: Option<&str>,
    ) -> Result<RoomRuntime, String> {
        if crate::PREVIEW {
            return Err("预览版只读：不会启动本地服务通道".into());
        }
        if let Some(qid) = queue_id.filter(|s| !s.trim().is_empty()) {
            let mut rooms = self.inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
            let room = rooms
                .entry(room_id.to_owned())
                .or_insert_with(|| RoomRuntime::new(room_id));
            let before = room.queued_messages.len();
            room.queued_messages.retain(|msg| msg.queue_id != qid);
            if room.queued_messages.len() == before {
                return Err("该排队消息已开始发送或不存在，如需中止请点击停止当前轮次".into());
            }
            return Ok(room.clone());
        }

        let (active_round_id, was_starting) = {
            let mut rooms = self.inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
            let room = rooms
                .entry(room_id.to_owned())
                .or_insert_with(|| RoomRuntime::new(room_id));
            room.queued_messages.clear();
            room.cancel_epoch = room.cancel_epoch.wrapping_add(1);
            let starting = room.starting;
            if starting && room.active_round_id.is_none() {
                room.cancel_pending = true;
            }
            (room.active_round_id.clone(), starting)
        };

        if let Some(round_id) = active_round_id {
            let res = self.inner.call_tool(
                root,
                app_data,
                tool_dirs,
                "cancel",
                json!({ "id": round_id }),
                CALL_TIMEOUT,
            )?;
            let mut rooms = self.inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
            let room = rooms
                .entry(room_id.to_owned())
                .or_insert_with(|| RoomRuntime::new(room_id));
            if room.active_round_id.as_deref() == Some(&round_id) {
                if res["round"].is_object() {
                    apply_round_update(room, &res["round"]);
                }
                for stage in room.seat_stages.values_mut() {
                    if matches!(stage.as_str(), "reading" | "working") {
                        *stage = "failed".to_owned();
                    }
                }
                room.active_round_id = None;
                room.running = false;
                room.cancel_pending = false;
                room.pending_prompts.clear();
                room.committed_seats.clear();
            }
            return Ok(room.clone());
        }

        let mut rooms = self.inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
        let room = rooms
            .entry(room_id.to_owned())
            .or_insert_with(|| RoomRuntime::new(room_id));
        if was_starting && room.starting {
            room.running = false;
        }
        Ok(room.clone())
    }

    pub(crate) fn answer_room_prompt(
        &self,
        params: AnswerPromptParams<'_>,
    ) -> Result<RoomRuntime, String> {
        let AnswerPromptParams {
            root,
            app_data,
            tool_dirs,
            room_id,
            invocation_id,
            prompt_id,
            decision,
            reason,
            answers,
        } = params;
        if crate::PREVIEW {
            return Err("预览版只读：不会启动本地服务通道".into());
        }
        let mut args = Map::new();
        args.insert("invocation_id".into(), json!(invocation_id));
        args.insert("prompt_id".into(), json!(prompt_id));
        args.insert(
            "manager_session_id".into(),
            json!(format!("tray-bot-room:{room_id}")),
        );
        if let Some(d) = decision.filter(|s| !s.trim().is_empty()) {
            args.insert("decision".into(), json!(d));
        }
        if let Some(r) = reason.filter(|s| !s.trim().is_empty()) {
            args.insert("reason".into(), json!(r));
        }
        if let Some(a) = answers.filter(|v| !v.is_null()) {
            args.insert("answers".into(), a.clone());
        }
        self.inner.call_tool(
            root,
            app_data,
            tool_dirs,
            "answer_prompt",
            Value::Object(args),
            CALL_TIMEOUT,
        )?;
        let mut rooms = self.inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
        let room = rooms
            .entry(room_id.to_owned())
            .or_insert_with(|| RoomRuntime::new(room_id));
        room.pending_prompts
            .retain(|p| !(p.invocation_id == invocation_id && p.prompt_id == prompt_id));
        Ok(room.clone())
    }
}

impl BotRuntimeInner {
    fn get_client(
        &self,
        root: &Path,
        app_data: Option<&Path>,
        tool_dirs: Option<&ToolDirs>,
    ) -> Result<Arc<McpClient>, String> {
        if crate::PREVIEW {
            return Err("预览版只读：不会启动本地服务通道".into());
        }
        {
            let guard = self.client.lock().unwrap_or_else(|p| p.into_inner());
            if self.stopping.load(Ordering::SeqCst) {
                return Err("应用正在退出".into());
            }
            if let Some(existing) = guard.as_ref()
                && existing.is_alive()
            {
                return Ok(Arc::clone(existing));
            }
        }

        // Serialize cold starts without blocking `shutdown_now()` (which never locks `spawn_lock`).
        let _spawn_guard = self.spawn_lock.lock().unwrap_or_else(|p| p.into_inner());
        let dead_client = {
            let mut guard = self.client.lock().unwrap_or_else(|p| p.into_inner());
            if self.stopping.load(Ordering::SeqCst) {
                return Err("应用正在退出".into());
            }
            if let Some(existing) = guard.as_ref()
                && existing.is_alive()
            {
                return Ok(Arc::clone(existing));
            }
            guard.take()
        };
        if let Some(dead) = dead_client {
            dead.shutdown();
        }

        let override_path = self
            .launcher_override
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .clone();
        let launcher = match override_path {
            Some(path) => path,
            None => resolve_launcher(app_data, tool_dirs)?,
        };
        let spawned = McpClient::spawn_process(&launcher, root)?;
        {
            let mut in_flight = self
                .in_flight_spawns
                .lock()
                .unwrap_or_else(|p| p.into_inner());
            if self.stopping.load(Ordering::SeqCst) {
                drop(in_flight);
                spawned.shutdown();
                return Err("应用正在退出".into());
            }
            in_flight.push(Arc::clone(&spawned));
        }
        let init_res = spawned.initialize();
        {
            let mut in_flight = self
                .in_flight_spawns
                .lock()
                .unwrap_or_else(|p| p.into_inner());
            in_flight.retain(|c| !Arc::ptr_eq(c, &spawned));
        }
        if let Err(err) = init_res {
            spawned.shutdown();
            return Err(err);
        }

        let mut guard = self.client.lock().unwrap_or_else(|p| p.into_inner());
        if self.stopping.load(Ordering::SeqCst) {
            drop(guard);
            spawned.shutdown();
            return Err("应用正在退出".into());
        }
        let replaced = guard.replace(Arc::clone(&spawned));
        drop(guard);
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
        let client = self.get_client(root, app_data, tool_dirs)?;
        let result = client.call_tool(name, arguments, timeout);
        if result.is_err() && !client.is_alive() {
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
        result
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
        if let Some(client) = client {
            client.shutdown();
        }
        for pending in initializing {
            pending.shutdown();
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn start_round(
        &self,
        root: &Path,
        app_data: Option<&Path>,
        tool_dirs: Option<&ToolDirs>,
        room_id: &str,
        prompt: &str,
        mentions: Option<Vec<String>>,
        all_members: bool,
        is_winding_down: bool,
        conversation_id: Option<&str>,
    ) -> Result<(Option<String>, Option<String>, RoomRuntime), String> {
        let effective_cid = {
            let rooms = self.rooms.lock().unwrap_or_else(|p| p.into_inner());
            conversation_id
                .filter(|s| !s.trim().is_empty())
                .map(str::to_owned)
                .or_else(|| {
                    rooms
                        .get(room_id)
                        .and_then(|room| room.conversation_id.clone())
                })
        };
        let build_args = |cid: Option<&str>| {
            let mut args = Map::new();
            args.insert("room_id".into(), json!(room_id));
            args.insert("prompt".into(), json!(prompt));
            if let Some(list) = mentions.as_ref().filter(|m| !m.is_empty()) {
                args.insert("mentions".into(), json!(list));
            }
            args.insert("all_members".into(), json!(all_members));
            args.insert("is_winding_down".into(), json!(is_winding_down));
            if let Some(cid) = cid {
                args.insert("conversation_id".into(), json!(cid));
            }
            args.insert("wait".into(), json!(false));
            args.insert(
                "manager_session_id".into(),
                json!(format!("tray-bot-room:{room_id}")),
            );
            Value::Object(args)
        };

        let first_attempt = self.call_tool(
            root,
            app_data,
            tool_dirs,
            "run_bot_room",
            build_args(effective_cid.as_deref()),
            CALL_TIMEOUT,
        );
        let res = match first_attempt {
            Ok(val) => val,
            Err(err)
                if effective_cid.is_some()
                    && err.to_ascii_lowercase().contains("configuration changed") =>
            {
                // Room or Bot config changed since the previous conversation; open a fresh one
                // so updated read-only permissions, members, cwd, or accounts take effect cleanly.
                {
                    let mut rooms = self.rooms.lock().unwrap_or_else(|p| p.into_inner());
                    if let Some(room) = rooms.get_mut(room_id) {
                        room.conversation_id = None;
                    }
                }
                match self.call_tool(
                    root,
                    app_data,
                    tool_dirs,
                    "run_bot_room",
                    build_args(None),
                    CALL_TIMEOUT,
                ) {
                    Ok(val) => val,
                    Err(retry_err) => {
                        let mut rooms = self.rooms.lock().unwrap_or_else(|p| p.into_inner());
                        let room = rooms
                            .entry(room_id.to_owned())
                            .or_insert_with(|| RoomRuntime::new(room_id));
                        room.starting = false;
                        room.running = false;
                        room.cancel_pending = false;
                        room.active_round_id = None;
                        room.last_error = Some(retry_err.clone());
                        return Err(retry_err);
                    }
                }
            }
            Err(err) => {
                let mut rooms = self.rooms.lock().unwrap_or_else(|p| p.into_inner());
                let room = rooms
                    .entry(room_id.to_owned())
                    .or_insert_with(|| RoomRuntime::new(room_id));
                room.starting = false;
                room.running = false;
                room.cancel_pending = false;
                room.active_round_id = None;
                room.last_error = Some(err.clone());
                return Err(err);
            }
        };

        let group_id = res["group_id"].as_str().map(str::to_owned);
        let round = &res["round"];
        let round_id = round["round_id"].as_str().map(str::to_owned);
        let finished = is_round_finished(round);

        let (cancel_now, snapshot) = {
            let mut rooms = self.rooms.lock().unwrap_or_else(|p| p.into_inner());
            let room = rooms
                .entry(room_id.to_owned())
                .or_insert_with(|| RoomRuntime::new(room_id));
            room.starting = false;
            if let Some(gid) = &group_id {
                room.conversation_id = Some(gid.clone());
            }
            room.committed_seats.clear();
            room.pending_prompts.clear();
            room.seat_stages.clear();
            room.last_error = None;
            if round.is_object() {
                apply_round_update(room, round);
            }
            let cancel_requested = room.cancel_pending;
            room.cancel_pending = false;
            if cancel_requested
                && !finished
                && let Some(rid) = &round_id
            {
                // Keep the round active until the server actually confirms cancellation.
                room.active_round_id = Some(rid.clone());
                room.running = true;
                (Some(rid.clone()), room.clone())
            } else if cancel_requested {
                room.active_round_id = None;
                room.running = false;
                room.pending_prompts.clear();
                room.committed_seats.clear();
                (None, room.clone())
            } else if !finished && let Some(rid) = &round_id {
                room.active_round_id = Some(rid.clone());
                room.running = true;
                (None, room.clone())
            } else {
                room.active_round_id = None;
                room.running = false;
                room.pending_prompts.clear();
                room.committed_seats.clear();
                (None, room.clone())
            }
        };
        if let Some(rid) = cancel_now {
            match self.call_tool(
                root,
                app_data,
                tool_dirs,
                "cancel",
                json!({ "id": rid }),
                CALL_TIMEOUT,
            ) {
                Ok(res) => {
                    let mut rooms = self.rooms.lock().unwrap_or_else(|p| p.into_inner());
                    let room = rooms
                        .entry(room_id.to_owned())
                        .or_insert_with(|| RoomRuntime::new(room_id));
                    if room.active_round_id.as_deref() == Some(rid.as_str()) {
                        if res["round"].is_object() {
                            apply_round_update(room, &res["round"]);
                        }
                        for stage in room.seat_stages.values_mut() {
                            if matches!(stage.as_str(), "reading" | "working") {
                                *stage = "failed".to_owned();
                            }
                        }
                        room.active_round_id = None;
                        room.running = false;
                        room.pending_prompts.clear();
                        room.committed_seats.clear();
                    }
                    return Ok((group_id, round_id, room.clone()));
                }
                Err(err) => {
                    let mut rooms = self.rooms.lock().unwrap_or_else(|p| p.into_inner());
                    let room = rooms
                        .entry(room_id.to_owned())
                        .or_insert_with(|| RoomRuntime::new(room_id));
                    room.last_error = Some(format!("取消启动中的轮次失败：{err}"));
                    return Ok((group_id, round_id, room.clone()));
                }
            }
        }
        Ok((group_id, round_id, snapshot))
    }

    fn take_next_queued(
        &self,
        root: &Path,
        room_id: &str,
    ) -> Option<(QueuedMessage, Option<String>, u64)> {
        let mut rooms = self.rooms.lock().unwrap_or_else(|p| p.into_inner());
        let room = rooms.get_mut(room_id)?;
        if room.active_round_id.is_some() || room.starting || room.queued_messages.is_empty() {
            return None;
        }
        if crate::update::is_service_upgraded(root) {
            room.last_error = Some(
                "本机服务已升级但 App 尚未完成更新，已暂停继续发送排队消息；请完成更新或取消队列"
                    .to_owned(),
            );
            return None;
        }
        room.starting = true;
        room.cancel_pending = false;
        Some((
            room.queued_messages.remove(0),
            room.conversation_id.clone(),
            room.cancel_epoch,
        ))
    }

    fn drain_until_running(
        &self,
        root: &Path,
        app_data: Option<&Path>,
        tool_dirs: Option<&ToolDirs>,
        room_id: &str,
    ) -> Option<String> {
        while !self.stopping.load(Ordering::SeqCst) {
            let (msg, cid, epoch) = self.take_next_queued(root, room_id)?;
            match self.start_round(
                root,
                app_data,
                tool_dirs,
                room_id,
                &msg.prompt,
                msg.mentions.clone(),
                msg.all_members,
                msg.is_winding_down,
                cid.as_deref(),
            ) {
                Ok((_, Some(rid), runtime)) if runtime.running => return Some(rid),
                Ok(_) => {}
                Err(err) => {
                    let cancelled = {
                        let rooms = self.rooms.lock().unwrap_or_else(|p| p.into_inner());
                        rooms
                            .get(room_id)
                            .is_some_and(|room| room.cancel_epoch != epoch)
                    };
                    if cancelled {
                        return None;
                    }
                    if err.contains("本机服务已升级") {
                        let mut rooms = self.rooms.lock().unwrap_or_else(|p| p.into_inner());
                        if let Some(room) = rooms.get_mut(room_id)
                            && room.cancel_epoch == epoch
                        {
                            room.queued_messages.insert(0, msg);
                        }
                        return None;
                    }
                    // Timeout or disconnect has unknown server outcome: never re-enqueue to avoid
                    // duplicate execution, and stop draining for now while keeping later queued items.
                    if err.contains("超时")
                        || err.contains("连接已断开")
                        || err.contains("输入通道已关闭")
                    {
                        return None;
                    }
                    // Permanent error is visible on `room.last_error`; do not re-enqueue so later
                    // valid queued messages and updates are never wedged.
                }
            }
        }
        None
    }

    fn maybe_drain_queue(
        inner: Arc<BotRuntimeInner>,
        root: PathBuf,
        app_data: Option<PathBuf>,
        tool_dirs: Option<ToolDirs>,
        room_id: String,
    ) {
        let has_work = {
            let rooms = inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
            rooms.get(&room_id).is_some_and(|room| {
                room.active_round_id.is_none() && !room.starting && !room.queued_messages.is_empty()
            })
        };
        if !has_work {
            return;
        }
        thread::spawn(move || {
            if let Some(rid) =
                inner.drain_until_running(&root, app_data.as_deref(), tool_dirs.as_ref(), &room_id)
            {
                Self::spawn_wait_loop(inner, root, app_data, tool_dirs, room_id, rid);
            }
        });
    }

    fn spawn_wait_loop(
        inner: Arc<BotRuntimeInner>,
        root: PathBuf,
        app_data: Option<PathBuf>,
        tool_dirs: Option<ToolDirs>,
        room_id: String,
        mut round_id: String,
    ) {
        thread::spawn(move || {
            let manager_session_id = format!("tray-bot-room:{room_id}");
            loop {
                if inner.stopping.load(Ordering::SeqCst) {
                    break;
                }
                {
                    let rooms = inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
                    if rooms
                        .get(&room_id)
                        .and_then(|r| r.active_round_id.as_deref())
                        != Some(&round_id)
                    {
                        break;
                    }
                }
                let waited = wait_and_collect_pages(
                    &inner,
                    &root,
                    app_data.as_deref(),
                    tool_dirs.as_ref(),
                    json!({
                        "ids": [round_id],
                        "wait_seconds": 270,
                        "manager_session_id": manager_session_id,
                    }),
                    &manager_session_id,
                );
                let val = match waited {
                    Ok(v) => v,
                    Err(err) => {
                        if inner.stopping.load(Ordering::SeqCst) {
                            break;
                        }
                        let mut rooms = inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
                        if let Some(room) = rooms.get_mut(&room_id)
                            && room.active_round_id.as_deref() == Some(&round_id)
                        {
                            room.last_error = Some(err);
                            room.active_round_id = None;
                            room.running = false;
                            room.pending_prompts.clear();
                            room.committed_seats.clear();
                            for stage in room.seat_stages.values_mut() {
                                if matches!(stage.as_str(), "reading" | "working") {
                                    *stage = "failed".to_owned();
                                }
                            }
                        }
                        drop(rooms);
                        if let Some(new_rid) = inner.drain_until_running(
                            &root,
                            app_data.as_deref(),
                            tool_dirs.as_ref(),
                            &room_id,
                        ) {
                            round_id = new_rid;
                            continue;
                        }
                        break;
                    }
                };

                let finished = {
                    let mut rooms = inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
                    let Some(room) = rooms.get_mut(&room_id) else {
                        break;
                    };
                    if room.active_round_id.as_deref() != Some(&round_id) {
                        break;
                    }
                    let round_obj = val["rounds"]
                        .as_array()
                        .and_then(|arr| arr.first())
                        .unwrap_or(&Value::Null);
                    if round_obj.is_object() {
                        apply_round_update(room, round_obj);
                    }
                    let done = is_round_finished(round_obj) || val["all_finished"] == true;
                    if done {
                        room.active_round_id = None;
                        room.running = false;
                        room.pending_prompts.clear();
                        room.committed_seats.clear();
                    }
                    done
                };

                if !finished {
                    continue;
                }
                match inner.drain_until_running(
                    &root,
                    app_data.as_deref(),
                    tool_dirs.as_ref(),
                    &room_id,
                ) {
                    Some(new_round_id) => round_id = new_round_id,
                    None => break,
                }
            }
        });
    }
}

fn is_round_finished(round: &Value) -> bool {
    matches!(
        round["status"].as_str(),
        Some("finished" | "failed" | "cancelled")
    )
}

pub(crate) fn apply_round_update(room: &mut RoomRuntime, round: &Value) {
    let mut prompts_out = Vec::new();
    let round_done = is_round_finished(round);
    let round_status = round["status"].as_str().unwrap_or("running");
    if round_status == "failed"
        && let Some(err) = round["error"].as_str().filter(|s| !s.is_empty())
    {
        room.last_error = Some(err.to_owned());
    }

    for seat in round["seats"].as_array().into_iter().flatten() {
        let Some(seat_id) = seat["seat_id"].as_str() else {
            continue;
        };
        let status = seat["status"].as_str().unwrap_or("running");
        let skipped = seat["skipped"].as_bool() == Some(true);
        let seat_invocation = seat["invocation_id"].as_str().unwrap_or_default();

        let mut seat_prompts = Vec::new();
        for prompt in seat["prompts"].as_array().into_iter().flatten() {
            let is_pending = prompt
                .get("status")
                .and_then(Value::as_str)
                .is_none_or(|s| s == "pending");
            if !is_pending {
                continue;
            }
            let Some(prompt_id) = prompt["prompt_id"].as_str() else {
                continue;
            };
            let inv_id = prompt
                .get("invocation_id")
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
                .unwrap_or(seat_invocation);
            seat_prompts.push(PendingPrompt {
                invocation_id: inv_id.to_owned(),
                prompt_id: prompt_id.to_owned(),
                seat_id: seat_id.to_owned(),
                kind: prompt["kind"].as_str().unwrap_or("permission").to_owned(),
                tool_name: prompt["tool_name"].as_str().unwrap_or_default().to_owned(),
                tool_input: prompt["tool_input"].as_str().unwrap_or_default().to_owned(),
                questions: prompt["questions"].as_array().cloned().unwrap_or_default(),
            });
        }

        let has_output = seat["output"]
            .as_str()
            .is_some_and(|s| !s.trim().is_empty())
            || seat["output_returned"] == true
            || seat["progress_heads"]
                .as_array()
                .is_some_and(|arr| !arr.is_empty())
            || matches!(seat["activity"]["kind"].as_str(), Some("tool" | "message"));

        let stage = if skipped {
            "skipped"
        } else {
            match status {
                "succeeded" => "done",
                "failed" | "blocked" | "cancelled" | "not_started" => {
                    if room.last_error.is_none()
                        && let Some(msg) = seat["error"]["message"].as_str()
                    {
                        room.last_error = Some(msg.to_owned());
                    }
                    "failed"
                }
                "pending_review" => {
                    room.committed_seats.insert(seat_id.to_owned());
                    "working"
                }
                "private" => "done",
                _ => {
                    if round_done {
                        if round_status == "finished" {
                            "done"
                        } else {
                            "failed"
                        }
                    } else if room.committed_seats.contains(seat_id)
                        || !seat_prompts.is_empty()
                        || has_output
                    {
                        room.committed_seats.insert(seat_id.to_owned());
                        "working"
                    } else {
                        "reading"
                    }
                }
            }
        };

        room.seat_stages
            .insert(seat_id.to_owned(), stage.to_owned());
        if !round_done {
            prompts_out.extend(seat_prompts);
        }
    }
    room.pending_prompts = prompts_out;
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
            return Err("应用正在退出".into());
        }
        if pages >= MAX_WAIT_PAGES {
            return Err(format!(
                "服务返回分页超过上限（{MAX_WAIT_PAGES} 页），结果未完整收齐"
            ));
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
        return Err("附件结果文件不存在或不可安全读取".into());
    }
    let attach_root = root.join("attachments");
    if !super::store::plain_dir(&attach_root) {
        return Err("附件根目录不可用".into());
    }
    let base_real = std::fs::canonicalize(&attach_root).unwrap_or(attach_root);
    let file_real = std::fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    if !file_real.starts_with(&base_real) {
        return Err("附件结果路径越界".into());
    }
    std::fs::read_to_string(path).map_err(|err| format!("无法读取附件结果：{err}"))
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
            return Err("应用正在退出".into());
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
            return Err("任务已完成，但未能读取返回结果".into());
        }
        if matches!(status, "failed" | "cancelled" | "blocked") {
            let reason = update["error"]["message"]
                .as_str()
                .filter(|s| !s.trim().is_empty())
                .unwrap_or(status);
            return Err(format!("后台任务失败：{reason}"));
        }
        if val["all_finished"] == true {
            return Err("后台任务已结束但未返回成功状态".into());
        }
    }
}
