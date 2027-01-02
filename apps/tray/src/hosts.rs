//! App-owned host integration: scoped optimistic edits, no host CLI writes.
mod accounts;
mod actions;
mod request;
mod uninstall;
pub(crate) use accounts::{default_claude_dir, resync_after_unbind, sync_account, unsync_account};
pub(crate) use request::{
    orchestration_request, request, rule_files, skill_request, sync_orchestration,
};
mod config;
mod decision;
mod faults;
mod hooks;
pub(crate) use decision::decision_request;
mod permissions;
mod t3;
pub(crate) use t3::t3_request;
mod installed;
#[cfg(all(test, windows, feature = "windows-live-tests"))]
mod live_tests;
mod orchestration;
mod processes;
mod refresh;
mod registry;
mod reload;
mod reopen;
mod retention;
mod retired;
mod roots;
mod skill;
pub(crate) use skill::RENAMED as RENAMED_SKILLS;
mod snapshot;
mod split;
#[cfg(test)]
pub(crate) mod tests;
mod timeouts;
mod transaction;

use crate::detect::executable;
use crate::preferences::general::text;
use crate::tool_dirs::ToolDirs;
use config::{Document, Format};
use orchestration::{host_env, set_host_env};
use roots::Root;
pub(crate) use roots::Shell;
use serde_json::{Value, json};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};
const VERSION: &str = env!("CARGO_PKG_VERSION");
/// Format of stored reload records; v4 could confirm another row's connection.
const RELOAD_FORMAT: u64 = 5;
use crate::config_paths::{error_parts, message, safe_path};
fn effective_env<'a>(
    context: &'a Context,
    shell: Option<&'a Shell>,
    var: &str,
) -> Option<(&'a str, &'static str)> {
    roots::env_value(&context.env, var)
        .filter(|p| Path::new(p).is_absolute())
        .map(|v| (v.as_str(), "env"))
        .or_else(|| {
            shell
                .and_then(|s| s.as_ref().ok())
                .and_then(|s| s.get(var))
                .map(|v| (v.as_str(), "shell"))
        })
}
pub(crate) fn probe_tools(context: &Context) -> (Shell, ToolDirs) {
    let shell = roots::probe(context);
    let dirs = ToolDirs::resolve(context, &shell);
    (shell, dirs)
}
impl ToolDirs {
    fn resolve(context: &Context, shell: &Shell) -> Self {
        let value = |var| effective_env(context, Some(shell), var);
        let tools = value("UV_TOOL_DIR")
            .map(|(p, _)| PathBuf::from(p))
            .or_else(|| {
                // On Windows uv ignores XDG and only keeps using `uv\data` where it already exists.
                if cfg!(windows) {
                    return context.env.get("APPDATA").map(|p| {
                        let uv = PathBuf::from(p).join("uv");
                        let legacy = uv.join("data");
                        if legacy.exists() { legacy } else { uv }.join("tools")
                    });
                }
                value("XDG_DATA_HOME").map(|(p, _)| PathBuf::from(p).join("uv/tools"))
            })
            .unwrap_or_else(|| context.home.join(".local/share/uv/tools"));
        let bin = value("UV_TOOL_BIN_DIR")
            .or_else(|| value("XDG_BIN_HOME"))
            .map(|(p, _)| PathBuf::from(p))
            .or_else(|| {
                value("XDG_DATA_HOME").map(|(p, _)| {
                    let data = Path::new(p);
                    data.parent().unwrap_or(data).join("bin")
                })
            })
            .unwrap_or_else(|| context.home.join(".local/bin"));
        let mut network = BTreeMap::new();
        for &var in roots::NETWORK_VARIABLES {
            let found = roots::env_value(&context.env, var)
                .filter(|v| !v.is_empty() && !v.contains('\n'))
                .or_else(|| {
                    shell
                        .as_ref()
                        .ok()
                        .and_then(|s| s.get(var))
                        .filter(|v| !v.is_empty() && !v.contains('\n'))
                });
            if let Some(val) = found {
                network.insert(var.into(), val.clone());
            }
        }
        Self {
            home: context.home.clone(),
            tools,
            bin,
            network,
        }
    }
}
pub struct Context {
    pub home: PathBuf,
    pub app: PathBuf,
    /// The data root the service and App share (`orchestration.json` lives here).
    pub data: PathBuf,
    pub project: PathBuf,
    pub env: BTreeMap<String, String>,
    pub search: Vec<PathBuf>,
    pub applications: Vec<PathBuf>,
}

/// Where Hermes keeps `config.yaml`. Its Windows installer uses `%LOCALAPPDATA%\hermes` unless
/// `HERMES_HOME` says otherwise; a redirected home keeps its own `.hermes`, so a caller that
/// points at another profile never reads or writes this machine's real configuration.
fn hermes_default(home: &Path) -> PathBuf {
    #[cfg(windows)]
    if dirs::home_dir().as_deref() == Some(home) {
        let installed = dirs::data_local_dir().map(|local| local.join("hermes"));
        if let Some(dir) = installed.filter(|dir| dir.is_dir()) {
            return dir;
        }
    }
    home.join(".hermes")
}
/// Where an installed desktop app lives: `/Applications` and `~/Applications` on macOS, the
/// per-user program directory and the shared ones on Windows.
#[cfg(target_os = "macos")]
fn applications(home: &Path) -> Vec<PathBuf> {
    vec![PathBuf::from("/Applications"), home.join("Applications")]
}
#[cfg(windows)]
fn applications(_home: &Path) -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    if let Some(local) = dirs::data_local_dir() {
        dirs.push(local.join("Programs"));
    }
    for name in ["ProgramFiles", "ProgramFiles(x86)"] {
        if let Some(path) = std::env::var_os(name) {
            dirs.push(PathBuf::from(path));
        }
    }
    dirs
}
#[cfg(not(any(target_os = "macos", windows)))]
fn applications(_home: &Path) -> Vec<PathBuf> {
    Vec::new()
}

impl Context {
    pub fn live(app: PathBuf) -> Self {
        let home = dirs::home_dir().unwrap_or_default();
        let env: BTreeMap<String, String> = std::env::vars().collect();
        let mut search: Vec<_> =
            std::env::split_paths(&std::env::var_os("PATH").unwrap_or_default()).collect();
        search.extend([
            home.join(".local/bin"),
            home.join(".grok/bin"),
            PathBuf::from("/opt/homebrew/bin"),
            PathBuf::from("/usr/local/bin"),
            home.join(".bun/bin"),
            home.join(".npm-global/bin"),
            home.join(".volta/bin"),
        ]);
        Self {
            applications: applications(&home),
            project: std::env::current_dir().unwrap_or_else(|_| home.clone()),
            home,
            app,
            data: crate::data_files::data_root(),
            env,
            search,
        }
    }

    fn find(&self, name: &str) -> Option<PathBuf> {
        let names = if cfg!(windows) {
            vec![
                format!("{name}.exe"),
                format!("{name}.cmd"),
                format!("{name}.bat"),
            ]
        } else {
            vec![name.into()]
        };
        let bundled = if name == "codex" {
            self.applications
                .iter()
                .flat_map(|base| {
                    [
                        base.join("Codex.app/Contents/Resources/codex"),
                        base.join("ChatGPT.app/Contents/Resources/codex-cli/bin/codex"),
                    ]
                })
                .collect::<Vec<_>>()
        } else {
            vec![]
        };
        bundled
            .into_iter()
            .chain(
                self.search
                    .iter()
                    .flat_map(|dir| names.iter().map(move |name| dir.join(name))),
            )
            .find(|p| executable(p))
    }
}

/// The optional Skills the 评审设置 page offers, with each SKILL.md.
pub fn skill_catalog() -> Value {
    skill::catalog()
}

#[derive(Clone)]
struct Host {
    home: PathBuf,
    id: &'static str,
    /// The host its connections run as: `id`, except for a row of `split`.
    boss: &'static str,
    label: &'static str,
    binary: &'static str,
    root: Root,
    config: PathBuf,
    skill: Option<PathBuf>,
    format: Format,
    key: &'static str,
    user_layers: Vec<PathBuf>,
}
impl Host {
    /// Optional Skills sit beside the manager Skill in the same skills folder.
    fn optional(&self, name: &str) -> Option<PathBuf> {
        Some(self.skill.as_ref()?.parent()?.join(name))
    }
    fn read(&self) -> Result<Document, String> {
        self.read_at(&self.config)
    }
    fn read_at(&self, path: &Path) -> Result<Document, String> {
        safe_path(path, &self.home)?;
        let raw = match read_regular(path) {
            Ok(v) => v,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => String::new(),
            Err(_) => {
                return Err(text("无法读取宿主配置", "Cannot read the host configuration").into());
            }
        };
        Document::parse(&raw, self.format, self.key)
    }
    pub(super) fn env_key(&self) -> &'static str {
        if self.boss == "opencode" {
            "environment"
        } else {
            "env"
        }
    }
    fn command<'a>(&self, entry: &'a Value) -> Option<&'a str> {
        if self.boss == "opencode" {
            entry["command"]
                .as_array()
                .and_then(|items| items.first())
                .and_then(Value::as_str)
        } else {
            entry["command"].as_str()
        }
    }
    pub(super) fn normalize_entry(&self, entry: &mut Value) {
        if self.boss != "opencode" {
            return;
        }
        entry["type"] = json!("local");
        // Strict Mcp.LocalConfigEncoded (additionalProperties: false): migrate any legacy
        // `env` entries into `environment` and strip forbidden keys (`enabled`, `args`, `env`).
        if let Some(obj) = entry.as_object_mut() {
            obj.remove("enabled");
            obj.remove("args");
            if let Some(Value::Object(legacy_env)) = obj.remove("env") {
                let target = obj
                    .entry("environment")
                    .or_insert_with(|| Value::Object(serde_json::Map::new()));
                if let Some(env_map) = target.as_object_mut() {
                    for (k, v) in legacy_env {
                        env_map.entry(k).or_insert(v);
                    }
                }
            }
        }
    }
    fn set_command(&self, entry: &mut Value, path: &Path) {
        if self.boss == "opencode" {
            entry["command"] = json!([path]);
            self.normalize_entry(entry);
        } else {
            entry["command"] = json!(path);
        }
    }
}
type Spec = (
    &'static str,
    &'static str,
    &'static str,
    Option<&'static str>,
    PathBuf,
    &'static str,
    Format,
    &'static str,
);
const IDS: [&str; 11] = [
    "codex",
    "claude",
    "codebuddy",
    "workbuddy",
    "grok",
    "antigravity",
    "pi",
    "deepseek",
    "hermes",
    "opencode",
    "zcode",
];

pub struct Hosts {
    uninstalling: bool,
    pub context: Context,
    settings: Value,
    settings_error: Option<String>,
    shell: Option<Shell>,
    tools: Arc<Mutex<Option<ToolDirs>>>,
    actions: HashMap<String, Value>,
    failures: HashMap<String, Value>,
    failed: HashMap<String, String>,
    manual_roots: HashSet<String>,
    codex_homes: Vec<PathBuf>,
    t3_antigravity_homes: Vec<PathBuf>,
    detected_at: String,
    cached: Value,
    processes: Mutex<processes::Probe>,
}
impl Hosts {
    #[cfg(test)]
    pub fn new(context: Context) -> Self {
        Self::from_probe(context, None, Arc::default())
    }
    pub(crate) fn from_probe(
        context: Context,
        shell: Option<Shell>,
        tools: Arc<Mutex<Option<ToolDirs>>>,
    ) -> Self {
        let loaded = roots::load(&context);
        let settings_error = loaded.as_ref().err().cloned();
        let mut hosts = Self {
            uninstalling: false,
            context,
            settings: loaded.unwrap_or_else(|_| json!({})),
            settings_error,
            shell,
            tools,
            actions: HashMap::new(),
            failures: HashMap::new(),
            failed: HashMap::new(),
            manual_roots: HashSet::new(),
            codex_homes: Vec::new(),
            t3_antigravity_homes: Vec::new(),
            detected_at: timestamp(),
            cached: Value::Null,
            processes: Mutex::default(),
        };
        hosts.codex_homes = hosts.other_codex_homes();
        hosts.t3_antigravity_homes = hosts.other_t3_antigravity_homes();
        hosts.cached = hosts.snapshot();
        hosts
    }
    fn other_codex_homes(&self) -> Vec<PathBuf> {
        let main = self.registry().into_iter().find(|host| host.id == "codex");
        main.map_or_else(Vec::new, |host| {
            split::codex_homes(&self.context.home, &host.root.path)
        })
    }
    fn other_t3_antigravity_homes(&self) -> Vec<PathBuf> {
        let main = self
            .registry()
            .into_iter()
            .find(|host| host.id == "antigravity");
        let main_root = main
            .map(|host| host.root.path)
            .unwrap_or_else(|| self.context.home.join(".gemini/config"));
        split::t3_antigravity_homes(&self.context, self.shell.as_ref(), &main_root)
    }
    fn launcher(&self) -> Option<PathBuf> {
        // The fixed launcher, whose path survives upgrades.
        if let Some(path) = crate::update::active_launcher(&self.context.app) {
            return Some(path);
        }
        let name = "agentnave-mcp";
        let tools = self.tool_dirs()?.tools;
        if !crate::update::unified_service(&tools) {
            return None;
        }
        #[cfg(windows)]
        let candidate = tools.join("agentnave/Scripts").join(format!("{name}.exe"));
        #[cfg(not(windows))]
        let candidate = tools.join("agentnave/bin").join(name);
        executable(&candidate).then_some(candidate)
    }
    fn own_launcher(&self, command: &str) -> bool {
        let path = PathBuf::from(command.replace('\\', "/"));
        let name = if cfg!(windows) {
            "agentnave-mcp.exe"
        } else {
            "agentnave-mcp"
        };
        let service = self.context.app.join("service");
        if same_path(command, &service.join("bin").join(name)) {
            return true;
        }
        if let Some(version) = path
            .parent()
            .and_then(Path::parent)
            .and_then(Path::file_name)
            && same_path(command, &service.join(version).join("bin").join(name))
        {
            return true;
        }
        self.tool_dirs().is_some_and(|dirs| {
            let bin = if cfg!(windows) { "Scripts" } else { "bin" };
            same_path(command, &dirs.tools.join("agentnave").join(bin).join(name))
        })
    }
    /// Reuse the last probe, including a failed probe's explicit/default fallback. Before the
    /// first probe there is no confirmed snapshot: installation must not guess another root.
    pub(crate) fn tool_dirs(&self) -> Option<ToolDirs> {
        self.shell
            .as_ref()
            .map(|shell| ToolDirs::resolve(&self.context, shell))
    }
    /// What a connected host's entry points at, when a versioned install expects another
    /// launcher. Rewriting someone else's hand-edited entry is worse than saying so.
    fn launcher_note_from(&self, host: &Host, layer_docs: &[Result<Document, String>]) -> Value {
        let Some(expected) = crate::update::active_launcher(&self.context.app) else {
            return Value::Null;
        };
        let current = layer_docs.iter().find_map(|doc| {
            let entry = doc.as_ref().ok()?.entry.as_ref()?;
            host.command(entry).map(str::to_owned)
        });
        let Some(current) = current else {
            return Value::Null;
        };
        let stale = !same_path(&current, &expected);
        json!({"stale":stale,"expected":expected.to_string_lossy(),"current":current})
    }
    /// Where this machine's CLIs keep their sessions, every row's folder included.
    pub(crate) fn boss_homes(&self) -> crate::data::boss_app::Homes {
        let mut homes = crate::data::boss_app::Homes::desktop_data();
        for host in self.registry() {
            match host.boss {
                "claude" => homes.claude.push(host.root.path),
                "codex" => homes.codex.push(host.root.path),
                "antigravity" => {
                    if split::is_t3_antigravity_row(host.id) {
                        if let Some(acp_home) = host
                            .root
                            .path
                            .parent()
                            .map(|parent| parent.join("antigravity-acp"))
                        {
                            homes.other.push(("antigravity-acp".to_owned(), acp_home));
                        }
                    } else {
                        let cli_home = host
                            .root
                            .path
                            .parent()
                            .map(|parent| parent.join("antigravity-cli"))
                            .unwrap_or_else(|| self.context.home.join(".gemini/antigravity-cli"));
                        homes.other.push(("antigravity".to_owned(), cli_home));
                    }
                }
                "codebuddy" | "workbuddy" | "grok" | "pi" | "deepseek" => {
                    homes.other.push((host.boss.to_owned(), host.root.path));
                }
                _ => {}
            }
        }
        homes
    }
    /// The boss apps installed here with their resolved roots, for the global rules list.
    pub fn rule_apps(&self) -> Vec<crate::rules::App> {
        self.rule_apps_where(|rows, host| self.detect_in(rows, host).0)
    }
    /// Include removed CLIs when removing stale managed blocks from their rules files.
    fn all_rule_apps(&self) -> Vec<crate::rules::App> {
        self.rule_apps_where(|_, _| true)
    }
    fn rule_apps_where(&self, keep: impl Fn(&[Host], &Host) -> bool) -> Vec<crate::rules::App> {
        let hosts = self.registry();
        let kept: Vec<bool> = hosts.iter().map(|host| keep(&hosts, host)).collect();
        let mut apps: Vec<_> = hosts.into_iter().map(Self::rule_app).collect();
        crate::rules::share_linked(&mut apps, &self.context.home);
        let apps = apps.into_iter().zip(kept);
        apps.filter_map(|(app, kept)| kept.then_some(app)).collect()
    }
    fn rule_app(host: Host) -> crate::rules::App {
        // T3 Code symlinks its Antigravity profile's GEMINI.md / AGENTS.md to `~/.gemini/`;
        // share the real `~/.gemini/config` root so rules stay unified without hitting symlinks.
        let root = if split::is_t3_antigravity_row(host.id) {
            host.home.join(".gemini/config")
        } else {
            host.root.path
        };
        crate::rules::App {
            key: host.id,
            id: host.boss,
            label: host.label,
            root,
        }
    }
    /// The installed boss apps that are connected, which alone get the orchestration block.
    pub fn connected_rule_apps(&self) -> Vec<crate::rules::App> {
        self.rule_apps_where(|rows, host| self.is_connected(rows, host))
    }
    /// The language of the rules blocks. While the saved choice cannot be read, the one the
    /// files are in already stays.
    pub(crate) fn rules_language(&self) -> &'static str {
        crate::rules::language::resolve(&self.context.data)
            .unwrap_or_else(|_| crate::rules::language::written_in(&self.rule_paths()))
    }
    /// `rules::rules_document` in the language of this machine's rules.
    pub(crate) fn rules_document(&self, document: &Value) -> Value {
        let mut document = crate::rules::rules_document(document, &self.context.data);
        document["rules_language"] = json!(self.rules_language());
        document
    }
    /// Write the orchestration block into the connected apps' rules and take it out of the rest,
    /// backing up each file first. Returns the files that could not be written.
    pub fn sync_rules(&self, document: &Value, t3: Option<&Value>, also: &[PathBuf]) -> Vec<Value> {
        let home = &self.context.home;
        let connected = if self.uninstalling {
            Vec::new()
        } else {
            self.connected_rule_apps()
        };
        let document = self.rules_document(document);
        let language = crate::rules::language::of(&document);
        let memory_root = crate::memory::effective_root(&self.context.data, &self.context.home);
        let saved_apps = crate::memory::saved_apps(&self.context.data);
        let saved_apps = self.memory_switches(&connected, &saved_apps);
        let l0 = (!self.uninstalling)
            .then(|| crate::memory::current_l0(&self.context.data, home, language))
            .flatten();
        let memory_l0 = match l0.as_deref() {
            Some(text) => crate::rules::MemoryL0::Ready(text),
            None => crate::rules::MemoryL0::Unavailable(&memory_root),
        };
        crate::rules::sync_with_memory(
            &self.all_rule_apps(),
            &connected,
            home,
            &document,
            t3,
            also,
            &self.rules_backup(),
            self.service_behind(),
            saved_apps.as_ref().map(|apps| (apps, memory_l0)),
        )
    }
    /// The boss rows that carry general memory: `saved` as chosen, every connected row off with
    /// the extension, and None to leave the files alone while that is not known (ADR-0181).
    pub(crate) fn memory_switches(
        &self,
        connected: &[crate::rules::App],
        saved: &Value,
    ) -> Option<Value> {
        if self.uninstalling {
            return Some(json!({}));
        }
        if crate::settings::extension(&self.context.data, "memory_dream")? {
            return Some(saved.clone());
        }
        Some(
            connected
                .iter()
                .map(|app| (app.key.to_owned(), json!(false)))
                .collect(),
        )
    }
    pub fn is_uninstalling(&self) -> bool {
        self.uninstalling
    }
    pub fn sync_memory_rules_with(&self, saved_apps: &Value) -> Vec<Value> {
        if crate::PREVIEW {
            return Vec::new();
        }
        let home = &self.context.home;
        let connected = if self.uninstalling {
            Vec::new()
        } else {
            self.connected_rule_apps()
        };
        let Some(saved_apps) = self.memory_switches(&connected, saved_apps) else {
            return Vec::new();
        };
        let memory_root = crate::memory::effective_root(&self.context.data, &self.context.home);
        let l0 = crate::memory::current_l0(&self.context.data, home, self.rules_language());
        let memory_l0 = match l0.as_deref() {
            Some(text) => crate::rules::MemoryL0::Ready(text),
            None => crate::rules::MemoryL0::Unavailable(&memory_root),
        };
        crate::rules::sync_memory(
            &self.all_rule_apps(),
            &connected,
            home,
            &saved_apps,
            memory_l0,
            &[],
            &self.rules_backup(),
        )
    }
    pub fn sync_memory_rules(&self) -> Vec<Value> {
        let saved_apps = crate::memory::saved_apps(&self.context.data);
        self.sync_memory_rules_with(&saved_apps)
    }
    fn rules_backup(&self) -> impl Fn(&Path, &[u8]) -> Result<(), String> + '_ {
        let (app, home) = (&self.context.app, &self.context.home);
        // Named by the folder under home, so `AGENTS.md` copies of different apps stay apart.
        move |path, bytes| {
            let folder = path.parent().and_then(|dir| dir.strip_prefix(home).ok());
            let folder = folder.map(|dir| dir.to_string_lossy().replace(['/', '\\'], "_"));
            let id = folder.as_deref().unwrap_or("rules").trim_start_matches('.');
            backup_bytes(app, RULES_BACKUP, id, path, bytes, home)
                .map_err(|error| message(&error).to_owned())
        }
    }
    /// Whether the service is older than this App. The block tells bosses to use tool arguments
    /// of this App's release, which an older service rejects, so it waits for the upgrade; the
    /// upgrade refreshes the hosts, and that syncs the rules again.
    fn service_behind(&self) -> bool {
        self.service_version().is_some_and(|installed| {
            crate::update::parse(&installed) < crate::update::parse(VERSION)
        })
    }
    /// The version of the installed local service: the active versioned install, else the
    /// shell's uv tool environment.
    fn service_version(&self) -> Option<String> {
        let env = crate::update::active_tools(&self.context.app)
            .or_else(|| self.tool_dirs().map(|dirs| dirs.tools.join("agentnave")));
        env.as_deref().and_then(crate::update::installed_version)
    }
    /// The rules files the installed apps could read now, kept across a root change so the
    /// files left behind lose their block too.
    pub fn rule_paths(&self) -> Vec<PathBuf> {
        crate::rules::existing(&self.rule_apps(), &self.context.home)
    }
}
fn attention(code: &str, message: &str) -> Value {
    json!({"code":code,"message":message})
}
/// Hosts that ask the user to trust an MCP entry again after its config changes.
fn trust_hint(id: &str) -> &'static str {
    match id {
        "workbuddy" => text(
            "；WorkBuddy 会把改动后的条目停用，请到“自定义连接器 › MCP 服务管理”点“信任”",
            ". WorkBuddy disables modified entries. Click Trust under Custom connectors > MCP service management",
        ),
        _ => "",
    }
}
fn reload_hint(id: &str) -> &'static str {
    if split::is_t3_antigravity_row(id) {
        return text(
            "在 T3 Code 新建线程或重启 T3 Code",
            "Start a new thread in T3 Code or restart T3 Code",
        );
    }
    match id.split('@').next().unwrap_or(id) {
        "codex" => text(
            "重启 Codex（桌面版需完整退出）",
            "Restart Codex (quit the desktop app completely first)",
        ),
        "claude" => text("重启 Claude Code", "Restart Claude Code"),
        "claude-desktop" => text("重启 Claude 桌面", "Restart Claude Desktop"),
        "codebuddy" => text("重启 CodeBuddy Code", "Restart CodeBuddy Code"),
        "workbuddy" => text(
            "完整退出并重启 WorkBuddy",
            "Quit WorkBuddy completely and restart it",
        ),
        "grok" => text("重启 Grok CLI", "Restart Grok CLI"),
        "antigravity" => text(
            "重启 Antigravity（桌面版需完整退出）",
            "Restart Antigravity (quit the desktop app completely first)",
        ),
        "pi" => text("重启 Pi", "Restart Pi"),
        "deepseek" => text(
            "重启 DeepSeek Harness（桌面版需完整退出）",
            "Restart DeepSeek Harness (quit the desktop app completely first)",
        ),
        "hermes" => text("重启 Hermes 网关", "Restart the Hermes gateway"),
        "opencode" => text("重启 OpenCode", "Restart OpenCode"),
        "zcode" => text(
            "在 ZCode 新建会话或重启 ZCode",
            "Start a new session in ZCode or restart ZCode",
        ),
        _ => text("重启宿主应用", "Restart the host app"),
    }
}
/// ZCode falls back to `~/.agents/mcp.json` only while its own user config names no MCP server,
/// so a first entry there would silently hide every other server kept in the fallback. An
/// `agentnave` server there is the one being connected, so it alone does not block.
fn zcode_fallback(home: &Path, before: &Document) -> Option<PathBuf> {
    if before.rest["mcp"]["servers"]
        .as_object()
        .is_some_and(|servers| !servers.is_empty())
    {
        return None;
    }
    let path = home.join(".agents/mcp.json");
    let fallback = Document::parse(&read_regular(&path).ok()?, Format::Json, "mcpServers").ok()?;
    fallback.rest["mcpServers"]
        .as_object()
        .is_some_and(|servers| !servers.is_empty())
        .then_some(path)
}
/// Compare two launcher paths the way the platform does: Windows paths differ in case and
/// separator spelling but name the same file, so a case-only mismatch must not read as "stale".
fn same_path(left: &str, right: &Path) -> bool {
    let normalize = |value: &str| {
        let value = value.replace('\\', "/");
        let value = value.strip_prefix("//?/").unwrap_or(&value).to_owned();
        let value = if cfg!(windows) {
            value.to_lowercase()
        } else {
            value
        };
        // `\\?\UNC\srv\share` names the same place as `\\srv\share`; lower-casing comes first so
        // the prefix matches whatever case the caller used.
        value
            .strip_prefix("unc/")
            .map_or(value.clone(), |rest| format!("//{rest}"))
    };
    normalize(left) == normalize(&right.to_string_lossy())
}
fn managed_entry(host: &Host, entry: &Value) -> bool {
    host.command(entry)
        .is_some_and(|command| entry_kind(command) == "agentnave")
}
fn error_attention(error: &str, fallback: &str) -> Value {
    let (code, text) = error_parts(error, fallback);
    attention(code, text)
}
/// Apply only the requested delta to a freshly read entry, preserving concurrent unknown fields.
fn patch(latest: &mut Value, before: Option<&Value>, desired: &Value) {
    if before == Some(desired) {
        return;
    }
    if let Some(wanted) = desired.as_object() {
        if !latest.is_object() {
            *latest = json!({});
        }
        if let Some(old) = before.and_then(Value::as_object) {
            for key in old.keys() {
                if !wanted.contains_key(key) {
                    latest.as_object_mut().unwrap().remove(key);
                }
            }
        }
        for (key, value) in wanted {
            let old = before.and_then(|v| v.get(key));
            if old != Some(value) {
                if latest.get(key).is_none() {
                    latest[key] = Value::Null;
                }
                patch(&mut latest[key], old, value);
            }
        }
    } else if let (Some(old), Some(wanted), Some(current)) = (
        before.and_then(Value::as_array),
        desired.as_array(),
        latest.as_array_mut(),
    ) {
        if old.len() == wanted.len() && current.len() >= wanted.len() {
            for (i, value) in wanted.iter().enumerate() {
                if old[i] != *value {
                    current[i] = value.clone();
                }
            }
        } else {
            *latest = desired.clone();
        }
    } else {
        *latest = desired.clone();
    }
}
fn entry_kind(command: &str) -> &'static str {
    let name = Path::new(command)
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("")
        .trim_end_matches(".exe");
    match name {
        "agentnave-mcp" => "agentnave",
        _ => "other",
    }
}
fn timestamp() -> String {
    crate::update::rfc3339(SystemTime::now())
}
pub(crate) fn atomic(path: &Path, bytes: &[u8]) -> Result<(), String> {
    let parent = path.parent().ok_or(text(
        "配置路径无父目录",
        "The configuration path has no parent directory",
    ))?;
    fs::create_dir_all(parent).map_err(|_| {
        text(
            "无法创建配置目录",
            "Cannot create the configuration directory",
        )
    })?;
    let mut tmp = tempfile::NamedTempFile::new_in(parent).map_err(|_| {
        text(
            "无法创建临时配置",
            "Cannot create a temporary configuration file",
        )
    })?;
    if let Ok(meta) = fs::metadata(path) {
        tmp.as_file()
            .set_permissions(meta.permissions())
            .map_err(|_| text("无法保留文件权限", "Cannot preserve file permissions"))?;
    }
    tmp.write_all(bytes)
        .and_then(|_| tmp.as_file().sync_all())
        .map_err(|_| {
            text(
                "无法写入临时配置",
                "Cannot write the temporary configuration file",
            )
        })?;
    tmp.persist(path).map_err(|_| {
        text(
            "无法原子替换配置",
            "Cannot replace the configuration file atomically",
        )
    })?;
    Ok(())
}
/// Host config, Skill and global rules backups are kept apart, so one kind never evicts another.
/// Files written before the split carry no kind and count as config backups.
pub(super) const CONFIG_BACKUP: &str = "config";
const SKILL_BACKUP: &str = "skill";
const RULES_BACKUP: &str = "rules";
const KEEP_BACKUPS: usize = 30;
fn backup_paths(app: &Path, kind: &str) -> Vec<PathBuf> {
    let mut paths: Vec<_> = fs::read_dir(app.join("backups"))
        .into_iter()
        .flatten()
        .flatten()
        .map(|e| e.path())
        .filter(|p| p.is_file() && !p.is_symlink())
        .filter(|p| {
            let name = p.file_name().unwrap_or_default().to_string_lossy();
            let rest = name.get(21..).unwrap_or_default();
            let own = [SKILL_BACKUP, RULES_BACKUP]
                .into_iter()
                .find(|other| rest.starts_with(&format!("{other}-")))
                .unwrap_or(CONFIG_BACKUP);
            own == kind
        })
        .collect();
    paths.sort();
    paths
}
/// Backs up one Skill file; host config writes go through `backup_bytes` directly.
fn backup(app: &Path, id: &str, path: &Path, home: &Path) -> Result<(), String> {
    safe_path(path, home)?;
    if !path.exists() {
        return Ok(());
    }
    let bytes = fs::read(path).map_err(|_| {
        text(
            "write_failed:无法读取备份源",
            "write_failed:Cannot read the file to back up",
        )
    })?;
    backup_bytes(app, SKILL_BACKUP, id, path, &bytes, home)
}
pub(super) fn backup_bytes(
    app: &Path,
    kind: &str,
    id: &str,
    path: &Path,
    bytes: &[u8],
    home: &Path,
) -> Result<(), String> {
    safe_path(path, home)?;
    let dir = app.join("backups");
    safe_path(&dir, home)?;
    fs::create_dir_all(&dir)
        .map_err(|_| text("无法创建备份目录", "Cannot create the backup directory"))?;
    let id = id.replace(['/', '\\', ':'], "_");
    let prefix = format!(
        "{:020}-{kind}-{id}-{}-",
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos(),
        path.file_name().unwrap_or_default().to_string_lossy()
    );
    let mut file = tempfile::Builder::new()
        .prefix(&prefix)
        .tempfile_in(&dir)
        .map_err(|_| text("无法创建备份", "Cannot create the backup"))?;
    file.write_all(bytes)
        .and_then(|_| file.as_file().sync_all())
        .map_err(|_| text("无法保存备份", "Cannot save the backup"))?;
    file.keep()
        .map_err(|_| text("无法保留备份", "Cannot keep the backup file"))?;
    let paths = backup_paths(app, kind);
    for old in paths.iter().take(paths.len().saturating_sub(KEEP_BACKUPS)) {
        fs::remove_file(old).map_err(|_| text("无法清理旧备份", "Cannot remove old backups"))?;
    }
    Ok(())
}

pub(crate) struct DefaultHostServers {
    pub host_id: String,
    pub servers: Vec<(String, Value)>,
    /// The CLI's user-wide skills folder; it may not exist.
    pub skills: PathBuf,
    /// The config file the servers are read from; it may not exist.
    pub config: PathBuf,
}

/// Read-only scan of the MCP servers and skills folder of each default CLI config, installed or
/// not. Never spawns CLI processes or writes any file.
pub(crate) fn read_default_host_mcps(home: &Path, data_root: &Path) -> Vec<DefaultHostServers> {
    let env = if dirs::home_dir().as_deref() == Some(home) {
        std::env::vars().collect()
    } else {
        BTreeMap::new()
    };
    let context = Context {
        home: home.to_path_buf(),
        app: data_root.to_path_buf(),
        data: data_root.to_path_buf(),
        project: PathBuf::new(),
        env,
        search: Vec::new(),
        applications: Vec::new(),
    };
    let settings = roots::load(&context).unwrap_or_else(|_| json!({}));
    scan_places(context, settings, None, None)
}

/// A file's text. A FIFO or other special file is not opened: reading it would wait forever,
/// and the host probe with it.
fn read_regular(path: &Path) -> std::io::Result<String> {
    if !fs::metadata(path)?.is_file() {
        return Err(std::io::Error::other("not a regular file"));
    }
    fs::read_to_string(path)
}

/// What these rows resolve the CLIs' folders from (the App's environment, the login shell's
/// answer and the folders the user chose), copied so a scan runs without holding the rows.
pub(crate) struct HostRoots {
    home: PathBuf,
    app: PathBuf,
    data: PathBuf,
    env: BTreeMap<String, String>,
    settings: Value,
    shell: Option<Shell>,
}

impl Hosts {
    pub(crate) fn roots(&self) -> HostRoots {
        HostRoots {
            home: self.context.home.clone(),
            app: self.context.app.clone(),
            data: self.context.data.clone(),
            env: self.context.env.clone(),
            settings: self.settings.clone(),
            shell: self.shell.clone(),
        }
    }

    #[cfg(test)]
    pub(crate) fn places(&self, account: Option<(&str, &Path)>) -> Vec<DefaultHostServers> {
        self.roots().places(account)
    }
}

impl HostRoots {
    /// The same scan of the CLIs as the rows see them, or of one CLI run from an account folder:
    /// the variable that CLI reads its folder from (`CODEX_HOME`, `CLAUDE_CONFIG_DIR`), or `HOME`
    /// for Antigravity.
    pub(crate) fn places(&self, account: Option<(&str, &Path)>) -> Vec<DefaultHostServers> {
        let mut context = Context {
            home: self.home.clone(),
            app: self.app.clone(),
            data: self.data.clone(),
            project: PathBuf::new(),
            env: self.env.clone(),
            search: Vec::new(),
            applications: Vec::new(),
        };
        let mut settings = self.settings.clone();
        if let Some((provider, dir)) = account {
            // An account's folder is the CLI's root whatever the user chose for the default one.
            settings = json!({});
            let dir = dir.display().to_string();
            match provider {
                "claude" => drop(context.env.insert("CLAUDE_CONFIG_DIR".into(), dir)),
                "codex" => drop(context.env.insert("CODEX_HOME".into(), dir)),
                "antigravity" => context.home = PathBuf::from(dir),
                _ => return Vec::new(),
            }
        }
        scan_places(context, settings, self.shell.clone(), account)
    }
}

fn scan_places(
    context: Context,
    settings: Value,
    shell: Option<Shell>,
    account: Option<(&str, &Path)>,
) -> Vec<DefaultHostServers> {
    let home = context.home.clone();
    let home = home.as_path();
    let hosts = Hosts {
        uninstalling: false,
        context,
        settings,
        settings_error: None,
        shell,
        tools: Arc::default(),
        actions: HashMap::new(),
        failures: HashMap::new(),
        failed: HashMap::new(),
        manual_roots: HashSet::new(),
        codex_homes: Vec::new(),
        t3_antigravity_homes: Vec::new(),
        detected_at: String::new(),
        cached: Value::Null,
        processes: Mutex::default(),
    };
    let mut out = Vec::new();
    for host in hosts.registry() {
        if !IDS.contains(&host.id) || account.is_some_and(|(provider, _)| provider != host.id) {
            continue;
        }
        let servers = safe_path(&host.config, home)
            .ok()
            .and_then(|()| read_regular(&host.config).ok())
            .and_then(|raw| Document::list_all_servers(&raw, host.format, host.key).ok())
            .unwrap_or_default();
        let skills = host
            .skill
            .as_ref()
            .and_then(|skill| skill.parent())
            .map_or_else(|| host.root.path.join("skills"), Path::to_path_buf);
        out.push(DefaultHostServers {
            host_id: host.id.to_owned(),
            servers,
            skills,
            config: host.config.clone(),
        });
    }
    out
}
