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
const SHUTDOWN_GRACE: Duration = Duration::from_millis(1500);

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
    pub seat_stages: HashMap<String, String>,
    pub queued_messages: Vec<QueuedMessage>,
    pub pending_prompts: Vec<PendingPrompt>,
    pub last_error: Option<String>,
    #[serde(skip)]
    committed_seats: HashSet<String>,
    #[serde(skip)]
    starting: bool,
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
        }
    }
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
                rooms: Mutex::new(HashMap::new()),
                stopping: AtomicBool::new(false),
                next_queue_id: AtomicU64::new(1),
                launcher_override: Mutex::new(None),
            }),
        }
    }
}

struct BotRuntimeInner {
    client: Mutex<Option<Arc<McpClient>>>,
    rooms: Mutex<HashMap<String, RoomRuntime>>,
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
    fn spawn(launcher: &Path, data_root: &Path) -> Result<Arc<Self>, String> {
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

        if let Err(err) = client.initialize() {
            client.shutdown();
            return Err(err);
        }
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
        if !self.alive.load(Ordering::SeqCst) {
            return Err("本地服务连接已断开".to_owned());
        }
        let id = self.next_id.fetch_add(1, Ordering::SeqCst);
        let (tx, rx) = mpsc::channel();
        self.pending
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .insert(id, tx);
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
        let inner = Arc::clone(&self.inner);
        thread::spawn(move || {
            let manager_session_id = format!("tray-bot-memory:{bot_id}");
            let _ = wait_for_task_output(
                &inner,
                &root,
                app_data.as_deref(),
                tool_dirs.as_ref(),
                &invocation_id,
                &manager_session_id,
            );
        });
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn spawn_dream_wait(
        &self,
        root: PathBuf,
        app_data: Option<PathBuf>,
        tool_dirs: Option<ToolDirs>,
        bot_id: String,
        scope: String,
        invocation_id: String,
        dream_id: Option<String>,
        base_profile_sha: Option<String>,
    ) {
        if crate::PREVIEW || invocation_id.trim().is_empty() {
            return;
        }
        let inner = Arc::clone(&self.inner);
        thread::spawn(move || {
            let manager_session_id = format!("tray-bot-memory:{bot_id}");
            let Some(output) = wait_for_task_output(
                &inner,
                &root,
                app_data.as_deref(),
                tool_dirs.as_ref(),
                &invocation_id,
                &manager_session_id,
            ) else {
                return;
            };
            let Some(parsed) = parse_dream_output(&output) else {
                return;
            };
            let mut args = Map::new();
            args.insert("action".into(), json!("apply_dream"));
            args.insert("scope".into(), json!(scope));
            args.insert("bot".into(), json!(bot_id));
            if let Some(profile) = parsed.new_profile {
                args.insert("new_profile".into(), json!(profile));
            }
            if !parsed.forget_fact_ids.is_empty() {
                args.insert("fact_ids".into(), json!(parsed.forget_fact_ids));
            }
            if let Some(summary) = parsed.summary_text {
                args.insert("summary_text".into(), json!(summary));
            }
            if let Some(sha) = base_profile_sha.filter(|s| !s.trim().is_empty()) {
                args.insert("expected_profile_sha".into(), json!(sha));
            }
            if let Some(did) = dream_id.filter(|s| !s.trim().is_empty()) {
                args.insert("dream_id".into(), json!(did));
            }
            let _ = inner.call_tool(
                &root,
                app_data.as_deref(),
                tool_dirs.as_ref(),
                "bot_memory_action",
                Value::Object(args),
                CALL_TIMEOUT,
            );
        });
    }

    pub(crate) fn snapshot_rooms(&self) -> Value {
        let rooms = self
            .inner
            .rooms
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .clone();
        json!({
            "preview": crate::PREVIEW,
            "rooms": rooms,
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
            if room.active_round_id.is_some() || room.starting {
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
                return Ok(SendOutcome {
                    queued: true,
                    queue_id: Some(queue_id),
                    group_id: room.conversation_id.clone(),
                    round_id: room.active_round_id.clone(),
                    runtime: room.clone(),
                });
            }
            room.starting = true;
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
            Err(err) => Err(err),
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
            room.queued_messages.retain(|msg| msg.queue_id != qid);
            return Ok(room.clone());
        }

        let active_round_id = {
            let mut rooms = self.inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
            let room = rooms
                .entry(room_id.to_owned())
                .or_insert_with(|| RoomRuntime::new(room_id));
            room.queued_messages.clear();
            room.active_round_id.clone()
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
                room.pending_prompts.clear();
                room.committed_seats.clear();
            }
            return Ok(room.clone());
        }

        let mut rooms = self.inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
        let room = rooms
            .entry(room_id.to_owned())
            .or_insert_with(|| RoomRuntime::new(room_id));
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
        if self.stopping.load(Ordering::SeqCst) {
            return Err("应用正在退出".into());
        }
        let mut guard = self.client.lock().unwrap_or_else(|p| p.into_inner());
        if let Some(existing) = guard.as_ref()
            && existing.is_alive()
        {
            return Ok(Arc::clone(existing));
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
        let spawned = McpClient::spawn(&launcher, root)?;
        *guard = Some(Arc::clone(&spawned));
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
            let mut guard = self.client.lock().unwrap_or_else(|p| p.into_inner());
            if guard
                .as_ref()
                .is_some_and(|current| Arc::ptr_eq(current, &client))
            {
                *guard = None;
            }
        }
        result
    }

    fn shutdown_now(&self) {
        self.stopping.store(true, Ordering::SeqCst);
        let client = self.client.lock().unwrap_or_else(|p| p.into_inner()).take();
        if let Some(client) = client {
            client.shutdown();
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
        let mut args = Map::new();
        args.insert("room_id".into(), json!(room_id));
        args.insert("prompt".into(), json!(prompt));
        if let Some(list) = mentions.filter(|m| !m.is_empty()) {
            args.insert("mentions".into(), json!(list));
        }
        args.insert("all_members".into(), json!(all_members));
        args.insert("is_winding_down".into(), json!(is_winding_down));
        if let Some(cid) = effective_cid {
            args.insert("conversation_id".into(), json!(cid));
        }
        args.insert("wait".into(), json!(false));
        args.insert(
            "manager_session_id".into(),
            json!(format!("tray-bot-room:{room_id}")),
        );

        let res = match self.call_tool(
            root,
            app_data,
            tool_dirs,
            "run_bot_room",
            Value::Object(args),
            CALL_TIMEOUT,
        ) {
            Ok(val) => val,
            Err(err) => {
                let mut rooms = self.rooms.lock().unwrap_or_else(|p| p.into_inner());
                let room = rooms
                    .entry(room_id.to_owned())
                    .or_insert_with(|| RoomRuntime::new(room_id));
                room.starting = false;
                room.running = false;
                room.active_round_id = None;
                room.last_error = Some(err.clone());
                return Err(err);
            }
        };

        let group_id = res["group_id"].as_str().map(str::to_owned);
        let round = &res["round"];
        let round_id = round["round_id"].as_str().map(str::to_owned);
        let finished = is_round_finished(round);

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
        if !finished && let Some(rid) = &round_id {
            room.active_round_id = Some(rid.clone());
            room.running = true;
        } else {
            room.active_round_id = None;
            room.running = false;
            room.pending_prompts.clear();
            room.committed_seats.clear();
        }
        Ok((group_id, round_id, room.clone()))
    }

    fn maybe_drain_queue(
        inner: Arc<BotRuntimeInner>,
        root: PathBuf,
        app_data: Option<PathBuf>,
        tool_dirs: Option<ToolDirs>,
        room_id: String,
    ) {
        let next = {
            let mut rooms = inner.rooms.lock().unwrap_or_else(|p| p.into_inner());
            let Some(room) = rooms.get_mut(&room_id) else {
                return;
            };
            if room.active_round_id.is_some() || room.starting || room.queued_messages.is_empty() {
                return;
            }
            room.starting = true;
            Some((room.queued_messages.remove(0), room.conversation_id.clone()))
        };
        if let Some((msg, cid)) = next {
            thread::spawn(move || {
                if let Ok((_, Some(rid), runtime)) = inner.start_round(
                    &root,
                    app_data.as_deref(),
                    tool_dirs.as_ref(),
                    &room_id,
                    &msg.prompt,
                    msg.mentions,
                    msg.all_members,
                    msg.is_winding_down,
                    cid.as_deref(),
                ) && runtime.running
                {
                    Self::spawn_wait_loop(inner, root, app_data, tool_dirs, room_id, rid);
                }
            });
        }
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
                let waited = inner.call_tool(
                    &root,
                    app_data.as_deref(),
                    tool_dirs.as_ref(),
                    "wait",
                    json!({
                        "ids": [round_id],
                        "wait_seconds": 270,
                        "manager_session_id": manager_session_id,
                    }),
                    WAIT_TIMEOUT,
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
                        break;
                    }
                };

                let next_queued = {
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
                    let finished = is_round_finished(round_obj) || val["all_finished"] == true;
                    if !finished {
                        continue;
                    }
                    room.active_round_id = None;
                    room.running = false;
                    room.pending_prompts.clear();
                    room.committed_seats.clear();
                    if room.queued_messages.is_empty() {
                        None
                    } else {
                        room.starting = true;
                        Some((room.queued_messages.remove(0), room.conversation_id.clone()))
                    }
                };

                let Some((next_msg, cid)) = next_queued else {
                    break;
                };
                match inner.start_round(
                    &root,
                    app_data.as_deref(),
                    tool_dirs.as_ref(),
                    &room_id,
                    &next_msg.prompt,
                    next_msg.mentions,
                    next_msg.all_members,
                    next_msg.is_winding_down,
                    cid.as_deref(),
                ) {
                    Ok((_, Some(new_round_id), runtime)) if runtime.running => {
                        round_id = new_round_id;
                    }
                    Ok(_) => break,
                    Err(_) => break,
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

#[derive(Debug, PartialEq, Eq)]
pub(crate) struct ParsedDream {
    pub new_profile: Option<String>,
    pub forget_fact_ids: Vec<String>,
    pub summary_text: Option<String>,
}

fn wait_for_task_output(
    inner: &BotRuntimeInner,
    root: &Path,
    app_data: Option<&Path>,
    tool_dirs: Option<&ToolDirs>,
    invocation_id: &str,
    manager_session_id: &str,
) -> Option<String> {
    loop {
        if inner.stopping.load(Ordering::SeqCst) {
            return None;
        }
        let val = inner
            .call_tool(
                root,
                app_data,
                tool_dirs,
                "wait",
                json!({
                    "ids": [invocation_id],
                    "wait_seconds": 270,
                    "manager_session_id": manager_session_id,
                }),
                WAIT_TIMEOUT,
            )
            .ok()?;
        let update = val["updates"]
            .as_array()
            .and_then(|items| items.first())
            .unwrap_or(&Value::Null);
        let status = update["status"].as_str().unwrap_or("");
        if status == "succeeded" {
            return update["output"].as_str().map(str::to_owned);
        }
        if matches!(status, "failed" | "cancelled" | "blocked") || val["all_finished"] == true {
            return None;
        }
    }
}

fn extract_json_object(raw: &str) -> Option<Value> {
    let trimmed = raw.trim();
    if let Ok(val) = serde_json::from_str::<Value>(trimmed)
        && val.is_object()
    {
        return Some(val);
    }
    for fence in ["```json", "```JSON", "```"] {
        let mut rest = trimmed;
        while let Some(pos) = rest.find(fence) {
            let after = &rest[pos + fence.len()..];
            let body = after.split_once('\n').map(|(_, b)| b).unwrap_or(after);
            if let Some(end) = body.find("```") {
                let candidate = body[..end].trim();
                if let Ok(val) = serde_json::from_str::<Value>(candidate)
                    && val.is_object()
                {
                    return Some(val);
                }
                rest = &body[end + 3..];
            } else {
                break;
            }
        }
    }
    let start = trimmed.find('{')?;
    let end = trimmed.rfind('}')?;
    if end > start
        && let Ok(val) = serde_json::from_str::<Value>(&trimmed[start..=end])
        && val.is_object()
    {
        return Some(val);
    }
    None
}

pub(crate) fn parse_dream_output(raw: &str) -> Option<ParsedDream> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return None;
    }
    if let Some(obj) = extract_json_object(trimmed) {
        let new_profile = obj
            .get("new_profile")
            .and_then(Value::as_str)
            .map(str::to_owned);
        let forget_fact_ids = obj
            .get("forget_fact_ids")
            .or_else(|| obj.get("fact_ids"))
            .and_then(Value::as_array)
            .map(|items| {
                items
                    .iter()
                    .filter_map(Value::as_str)
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .map(str::to_owned)
                    .collect::<Vec<_>>()
            })
            .unwrap_or_default();
        let summary_text = obj
            .get("summary_text")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(str::to_owned);
        if new_profile.is_some() || !forget_fact_ids.is_empty() || summary_text.is_some() {
            return Some(ParsedDream {
                new_profile,
                forget_fact_ids,
                summary_text,
            });
        }
    }
    Some(ParsedDream {
        new_profile: Some(trimmed.to_owned()),
        forget_fact_ids: Vec::new(),
        summary_text: Some("完成长期记忆整理".to_owned()),
    })
}
