use super::*;

fn host_display(host: &Host) -> Value {
    if host.id == "workbuddy" {
        return json!({"kind": "desktop", "base": "WorkBuddy"});
    }
    if host.id == "claude-desktop" {
        return json!({"kind": "desktop", "base": "Claude"});
    }
    if let Some(folder) = host.id.strip_prefix("codex@") {
        return json!({"kind": "folder", "base": "Codex", "detail": folder});
    }
    if split::is_t3_antigravity_row(host.id) {
        let detail = host
            .label
            .split_once("\u{00b7} ")
            .and_then(|(_, rest)| rest.strip_suffix('\u{ff09}'));
        return json!({"kind": "t3", "base": "Antigravity", "detail": detail});
    }
    if split::is_account_row(host.id) {
        let detail = host
            .label
            .split_once('\u{ff08}')
            .and_then(|(_, rest)| rest.strip_suffix('\u{ff09}'));
        return json!({"kind": "account", "base": "Claude", "detail": detail});
    }
    json!({"kind": "plain", "base": host.label})
}

pub(super) fn read_user_layers(host: &Host) -> Vec<Result<Document, String>> {
    host.user_layers.iter().map(|p| host.read_at(p)).collect()
}

pub(super) fn config_doc<'a>(
    host: &Host,
    layer_docs: &'a [Result<Document, String>],
) -> Option<&'a Result<Document, String>> {
    host.user_layers
        .iter()
        .position(|p| p == &host.config)
        .map(|idx| &layer_docs[idx])
}

impl Hosts {
    fn clients_in(&self, rows: &[Host], host: &Host) -> Vec<Value> {
        let mut clients = Vec::new();
        // An extra Codex home or T3 Antigravity profile is read by that specific runtime,
        // not the generic desktop app or PATH CLI.
        if host.id.starts_with("codex@") || split::is_t3_antigravity_row(host.id) {
            return clients;
        }
        // A named Claude account is read by the CLI alone; the desktop app keeps its own folder.
        let desktop_reads = !split::is_account_row(host.id);
        let live_profile = dirs::home_dir().as_deref() == Some(&self.context.home);
        let separate_desktop =
            host.id == "claude" && rows.iter().any(|row| row.id == "claude-desktop");
        let desktop = if separate_desktop || !desktop_reads {
            None
        } else {
            installed::desktop(&self.context, host.boss)
        };
        if host.id != "claude-desktop" {
            let cli = if host.boss == "codex" {
                let names: &[&str] = if cfg!(windows) {
                    &["codex.exe", "codex.cmd", "codex.bat"]
                } else {
                    &["codex"]
                };
                self.context
                    .search
                    .iter()
                    .flat_map(|dir| names.iter().map(move |name| dir.join(name)))
                    .find(|path| {
                        executable(path) && crate::detect::codex_desktop_app(path).is_none()
                    })
                    .or_else(|| live_profile.then(crate::detect::standalone_codex).flatten())
            } else {
                self.context.find(host.binary).or_else(|| {
                    live_profile
                        .then(|| crate::detect::locate(host.binary))
                        .flatten()
                })
            };
            // A CLI shipped inside the desktop app (DeepSeek Harness's dsh) is that app.
            let app = desktop.as_ref().and_then(|(_, path)| path.as_deref());
            if let Some(path) = cli
                && !app.is_some_and(|app| inside(&path, app))
            {
                clients.push(json!({"kind":"cli","source":"path","path":path}));
            }
        }
        if let Some((source, path)) = desktop {
            clients.push(json!({"kind":"desktop","source":source,"path":path}));
        }
        clients
    }
    pub(super) fn detect(&self, host: &Host) -> (bool, &'static str, Option<PathBuf>) {
        self.detect_in(&self.registry(), host)
    }
    pub(super) fn detect_in(
        &self,
        rows: &[Host],
        host: &Host,
    ) -> (bool, &'static str, Option<PathBuf>) {
        if host.id == "claude-desktop" {
            if let Some((source, path)) = installed::desktop(&self.context, "claude") {
                return (true, source, path);
            }
            return (false, "config", None);
        }
        if split::is_t3_antigravity_row(host.id) {
            let exists = host
                .root
                .path
                .parent()
                .is_some_and(|dir| dir.join("antigravity-acp").is_dir());
            return if exists {
                (true, "t3", None)
            } else {
                (false, "config", None)
            };
        }
        let separate_desktop =
            host.id == "claude" && rows.iter().any(|row| row.id == "claude-desktop");
        // An extra Codex home is read by the CLI alone; desktop apps keep the default one.
        if !separate_desktop
            && !host.id.starts_with("codex@")
            && !split::is_account_row(host.id)
            && let Some((source, path)) = installed::desktop(&self.context, host.boss)
        {
            return (true, source, path);
        }
        let live_profile = dirs::home_dir().as_deref() == Some(&self.context.home);
        if self.context.find(host.binary).is_some()
            || (live_profile && crate::detect::locate(host.binary).is_some())
        {
            return (true, "path", None);
        }
        (false, "config", None)
    }
    pub(super) fn command_state(&self, host: &Host, entry: &Value) -> &'static str {
        let Some(command) = host.command(entry) else {
            return "missing";
        };
        if let Some(rest) = command.strip_prefix("~/") {
            return if executable(&self.context.home.join(rest)) {
                "present"
            } else {
                "missing"
            };
        }
        let path = Path::new(command);
        if path.is_absolute() {
            return match fs::metadata(path) {
                Ok(_) => {
                    if executable(path) {
                        "present"
                    } else {
                        "missing"
                    }
                }
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => "missing",
                Err(_) => "unknown",
            };
        }
        if path.components().count() != 1 {
            return "unknown";
        }
        let env = entry.get(host.env_key());
        let effective = if env.is_some_and(|e| e.get("PATH").is_some()) {
            env.and_then(|e| e["PATH"].as_str())
        } else {
            self.context.env.get("PATH").map(String::as_str)
        };
        let Some(effective) = effective else {
            return "unknown";
        };
        let mut unknown = false;
        for dir in std::env::split_paths(effective) {
            if !dir.is_absolute() || dir.to_string_lossy().contains('$') {
                unknown = true;
                continue;
            }
            if executable(&dir.join(command))
                || (cfg!(windows)
                    && ["exe", "cmd", "bat"]
                        .iter()
                        .any(|ext| executable(&dir.join(format!("{command}.{ext}")))))
            {
                return "present";
            }
        }
        if unknown { "unknown" } else { "missing" }
    }
    pub(super) fn layers(&self, host: &Host) -> Vec<Value> {
        let layer_docs = read_user_layers(host);
        let extra;
        let document = match config_doc(host, &layer_docs) {
            Some(doc) => doc,
            None => {
                extra = host.read();
                &extra
            }
        };
        self.layers_with(host, &layer_docs, document)
    }
    fn layers_with(
        &self,
        host: &Host,
        layer_docs: &[Result<Document, String>],
        document: &Result<Document, String>,
    ) -> Vec<Value> {
        let mut layers: Vec<_> = host
            .user_layers
            .iter()
            .zip(layer_docs.iter())
            .enumerate()
            .map(|(i, (p, doc))| {
                json!({
                    "path": p,
                    "scope": if i == 0 { "user" } else { "override" },
                    "has_entry": doc.as_ref().is_ok_and(|d| d.entry.is_some())
                })
            })
            .collect();
        for dir in self.context.project.ancestors() {
            let relative: &[&str] = match host.boss {
                "codex" => &[".codex/config.toml"],
                "claude" | "codebuddy" | "workbuddy" => &[".mcp.json"],
                "grok" => &[".grok/config.toml"],
                "pi" => &[".pi/mcp.json"],
                "opencode" => &["opencode.json", "opencode.jsonc"],
                "zcode" => &["zcode.json", ".zcode/config.json"],
                _ => &[],
            };
            for relative in relative {
                let p = dir.join(relative);
                if !host.user_layers.contains(&p) && p.exists() {
                    layers.push(json!({
                        "path": p,
                        "scope": "project",
                        "has_entry": host.read_at(&p).is_ok_and(|d| d.entry.is_some())
                    }));
                }
            }
            if dir.join(".git").exists() {
                break;
            }
        }
        if host.boss == "claude" {
            let project_key = self.context.project.to_string_lossy();
            let project_has_entry = match document {
                Ok(doc) => doc.rest["projects"][project_key.as_ref()]["mcpServers"]
                    .get("agentnave")
                    .is_some(),
                Err(_) => {
                    safe_path(&host.config, &self.context.home).is_ok()
                        && read_regular(&host.config).ok().is_some_and(|raw| {
                            serde_json::from_str::<Value>(&raw)
                                .ok()
                                .is_some_and(|value| {
                                    value["projects"][project_key.as_ref()]["mcpServers"]
                                        .get("agentnave")
                                        .is_some()
                                })
                        })
                }
            };
            if project_has_entry {
                layers.push(json!({"path":host.config,"scope":"project","has_entry":true}));
            }
        }
        layers
    }
    fn pre_read_attention(&self, host: &Host) -> Option<Value> {
        let unsafe_path = host
            .user_layers
            .iter()
            .find_map(|p| safe_path(p, &self.context.home).err());
        if let Some(error) = unsafe_path {
            Some(error_attention(&error, "write_failed"))
        } else if let Some(error) = &self.settings_error {
            Some(error_attention(error, "root_unconfirmed"))
        } else if !host.root.confirmed
            || (self.shell.as_ref().is_some_and(Result::is_err)
                && !self.manual_roots.contains(host.id)
                && !split::is_account_row(host.id)
                && !split::is_t3_antigravity_row(host.id))
        {
            Some(attention(
                "root_unconfirmed",
                text(
                    "还没确认配置目录，暂不自动接入。点「刷新检测」重试，或在「更多信息」里指定根目录",
                    "Automatic connection is paused until the configuration directory is confirmed. Click Refresh to retry or set the root directory under More info",
                ),
            ))
        } else {
            None
        }
    }
    pub(super) fn is_connected(&self, rows: &[Host], host: &Host) -> bool {
        if !self.detect_in(rows, host).0
            || self.pre_read_attention(host).is_some()
            || self.failures.contains_key(host.id)
        {
            return false;
        }
        let layer_docs = read_user_layers(host);
        let extra;
        let document = match config_doc(host, &layer_docs) {
            Some(doc) => doc,
            None => {
                extra = host.read();
                &extra
            }
        };
        let Ok(doc) = document else {
            return false;
        };
        let entry = doc.entry.as_ref();
        if entry.is_some_and(|e| self.command_state(host, e) == "missing") {
            return false;
        }
        entry.is_some()
            || layer_docs
                .iter()
                .any(|d| d.as_ref().is_ok_and(|d| d.entry.is_some()))
    }
    pub(super) fn state(&self, host: &Host) -> Value {
        let rows = self.registry();
        let layer_docs = read_user_layers(host);
        self.state_with_docs(&rows, None, host, &layer_docs)
    }
    fn state_with_docs(
        &self,
        rows: &[Host],
        all_layer_docs: Option<&[Vec<Result<Document, String>>]>,
        host: &Host,
        layer_docs: &[Result<Document, String>],
    ) -> Value {
        let (installed, source, app_path) = self.detect_in(rows, host);
        let clients = self.clients_in(rows, host);
        let extra;
        let document = match config_doc(host, layer_docs) {
            Some(doc) => doc,
            None => {
                extra = host.read();
                &extra
            }
        };
        let entry = document.as_ref().ok().and_then(|d| d.entry.as_ref());
        let command = entry.and_then(|e| host.command(e));
        let kind = command.map(entry_kind);
        let command_state = entry.map(|e| self.command_state(host, e));
        let env_key = host.env_key();
        let has_env = entry.is_some_and(|e| {
            e[env_key]["AGENTNAVE_HOST"] == host.boss && e[env_key]["AGENTNAVE_HOST_APP"] == host.id
        });
        let layers = self.layers_with(host, layer_docs, document);
        let has_entry = entry.is_some()
            || layer_docs
                .iter()
                .any(|doc| doc.as_ref().is_ok_and(|d| d.entry.is_some()));
        let attention = self
            .pre_read_attention(host)
            .or_else(|| {
                document
                    .as_ref()
                    .err()
                    .map(|error| error_attention(error, "parse_failed"))
            })
            .or_else(|| self.failures.get(host.id).cloned())
            .or_else(|| {
                (command_state == Some("missing")).then(|| {
                    attention(
                        "command_missing",
                        text(
                            "配置里的 agentnave 启动命令不存在或不可执行，点「重试接入」可自动修复",
                            "The configured agentnave command is missing or cannot run. Click Retry connection to repair it",
                        ),
                    )
                })
            });
        let has_config = host
            .user_layers
            .iter()
            .any(|p| p.exists() || p.is_symlink());
        let status = if attention.is_some() && (installed || has_entry || has_config) {
            "needs_attention"
        } else if has_entry && !installed {
            "orphaned"
        } else if has_entry {
            "connected"
        } else if installed {
            "available"
        } else {
            "absent"
        };
        let shadowed = layers
            .iter()
            .find(|l| l["scope"] == "project" && l["has_entry"] == true)
            .map(|l| l["path"].clone());
        let meeting = self
            .main_skill_is_meeting_in(rows, all_layer_docs, host)
            .unwrap_or_else(|| {
                host.optional("agn-meeting").is_some_and(|p| {
                    skill::state(&p, &self.context.home, skill::MEETING)["state"] == "app"
                })
            });
        let path = if meeting {
            host.optional("agn-meeting")
        } else {
            host.skill.clone()
        };
        let mut skill = path
            .as_ref()
            .map(|p| {
                skill::state(
                    p,
                    &self.context.home,
                    if meeting {
                        skill::MEETING
                    } else {
                        skill::MANAGER
                    },
                )
            })
            .unwrap_or_else(|| json!({"state":"manual","path":null,"version":null}));
        if skill["state"] == "app"
            && self.keeps_newer_skill(skill["version"].as_str().unwrap_or_default())
        {
            skill["newer"] = json!(true);
        }
        let mut skills = serde_json::Map::new();
        for (name, embedded) in skill::OPTIONAL {
            let mut state = host
                .optional(name)
                .map(|p| skill::state(&p, &self.context.home, embedded))
                .unwrap_or_else(|| json!({"state":"manual","path":null,"version":null}));
            state["enabled"] = json!(self.skill_wanted(host.id, name));
            skills.insert((*name).into(), state);
        }
        let reload = if !has_entry || !installed {
            json!({"state":"not_connected","copies":[]})
        } else if let Some(token) = self.reload_token_from(host, layer_docs) {
            self.reload_state_in(rows, host, entry, &token)
        } else {
            json!({"state":"unknown","copies":[]})
        };
        json!({"id":host.id,"boss":host.boss,"default_host_cli":crate::providers::default_host_cli(host.id),"mark":host.id.split('@').next(),"label":host.label,"display":host_display(host),"installed":installed,"detect_source":source,"app_path":app_path,"clients":clients,"status":status,
            "entry":kind,"command":command,"command_state":command_state,"has_host_env":has_env,"config_path":host.config,"root":{"path":host.root.path,"source":host.root.source},
            "layers":layers,"shadowed_by":shadowed,"tested":matches!(host.boss, "codex" | "claude" | "codebuddy" | "workbuddy" | "grok" | "antigravity" | "pi" | "deepseek" | "hermes"),"skill":skill,"skills":skills,"reload":reload,"fault":self.fault_state_in(rows, host, entry),
            "reload_hint":reload_hint(host.id),"reopen":reopen::instructions(host),"reopen_codes":reopen::instruction_codes(host),"copy_actions":reopen::copy_actions(host),"cli_copy_stop":cfg!(unix),"trust":trust_hint(host.boss).trim_start_matches(text("；", ". ")),"launcher":self.launcher_note_from(host, layer_docs),"attention":attention,"last_action":self.actions.get(host.id),"first_seen":self.settings[host.id]["first_seen"].as_str().unwrap_or(&self.detected_at)})
    }
    pub fn cached_snapshot(&self) -> &Value {
        &self.cached
    }
    pub fn snapshot(&self) -> Value {
        let rows = self.registry();
        let all_docs: Vec<_> = rows.iter().map(read_user_layers).collect();
        self.snapshot_with(&rows, &all_docs)
    }
    pub(crate) fn remember_reloads_and_snapshot(&mut self) -> Value {
        let rows = self.registry();
        let all_docs: Vec<_> = rows.iter().map(read_user_layers).collect();
        self.remember_reloads_with(&rows, &all_docs);
        self.snapshot_with(&rows, &all_docs)
    }
    fn snapshot_with(&self, rows: &[Host], all_docs: &[Vec<Result<Document, String>>]) -> Value {
        let states: Vec<_> = rows
            .iter()
            .zip(all_docs.iter())
            .map(|(h, docs)| self.state_with_docs(rows, Some(all_docs), h, docs))
            .collect();
        // Supported bosses not found on this machine: the page lists them by name only.
        let mut absent: Vec<Value> = Vec::new();
        for state in states.iter().filter(|h| h["status"] == "absent") {
            let shown = states
                .iter()
                .any(|h| h["status"] != "absent" && h["mark"] == state["mark"]);
            if !shown && !absent.iter().any(|h| h["mark"] == state["mark"]) {
                absent.push(
                    json!({"mark":state["mark"],"label":state["label"],"display":state["display"]}),
                );
            }
        }
        let hosts: Vec<_> = states
            .into_iter()
            .filter(|h| h["status"] != "absent")
            .collect();
        json!({"service":self.service(),"hosts":hosts,"absent":absent,"backups":{"dir":self.context.app.join("backups"),"config":backup_paths(&self.context.app, CONFIG_BACKUP).len(),"skill":backup_paths(&self.context.app, SKILL_BACKUP).len()}})
    }
    pub fn reveal_backups(&self) -> Result<Value, String> {
        let path = self.context.app.join("backups");
        safe_path(&path, &self.context.home)?;
        fs::create_dir_all(&path)
            .map_err(|_| text("无法创建备份目录", "Cannot create the backup directory"))?;
        #[cfg(target_os = "macos")]
        let program = "/usr/bin/open";
        #[cfg(target_os = "windows")]
        let program = "explorer.exe";
        #[cfg(not(any(target_os = "macos", target_os = "windows")))]
        let program = "xdg-open";
        let mut command = std::process::Command::new(program);
        command
            .arg(&path)
            .current_dir(crate::temp_dir::usable())
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
        crate::temp_dir::apply_to_command(&mut command);
        command
            .spawn()
            .map_err(|_| text("无法打开备份目录", "Cannot open the backup directory"))?;
        Ok(json!({"ok":true,"message":text("已打开备份目录", "Backup directory opened")}))
    }
    pub fn service(&self) -> Value {
        let env = crate::update::active_tools(&self.context.app)
            .or_else(|| self.tool_dirs().map(|dirs| dirs.tools.join("agentnave")));
        let version = env.as_deref().and_then(crate::update::installed_version);
        // The service package carries the Skills; an agent connecting itself copies them from here.
        let skills = env
            .as_deref()
            .and_then(crate::update::installed_metadata)
            .and_then(|meta| Some(meta.parent()?.join("agentnave/skills")))
            .filter(|dir| dir.join("agn-manager/SKILL.md").is_file());
        let launcher = self.launcher();
        json!({"installed":launcher.is_some(),"launcher":launcher,"skills":skills,"version":version,"command":crate::update::service_command()})
    }
}

/// Whether `path` lies within an app folder, or the folder of an app's executable.
fn inside(path: &Path, app: &Path) -> bool {
    let dir = if app.is_file() {
        app.parent().unwrap_or(app)
    } else {
        app
    };
    let real = |p: &Path| fs::canonicalize(p).unwrap_or_else(|_| p.to_owned());
    real(path).starts_with(real(dir))
}
