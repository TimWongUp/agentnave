use super::*;

impl Hosts {
    pub fn action(&mut self, operation: &str, payload: &Value) -> Result<Value, String> {
        let id = payload["id"]
            .as_str()
            .filter(|id| self.registry().iter().any(|host| host.id == *id))
            .ok_or(text("未知宿主 id", "Unknown host ID"))?;
        if operation == "root" {
            return self.set_root(id, payload);
        }
        let host = self.registry().into_iter().find(|h| h.id == id).unwrap();
        #[cfg(unix)]
        if operation == "reload-copy" {
            return self.reload_copy(&host, payload);
        }
        #[cfg(unix)]
        if operation == "stop-copy" {
            return self.stop_copy(&host, payload);
        }
        if operation == "skill" {
            return self.change_skill(id, &host, payload);
        }
        if operation == "confirm-reload" {
            return self.confirm_reload(id, &host, payload);
        }
        if operation == "dismiss-fault" {
            return self.dismiss_faults(&host);
        }
        if !matches!(operation, "connect" | "remove") {
            return Err("Unknown host action".into());
        }
        let before_reload = self.state(&host)["reload"]["token"].clone();
        let result: Result<String, String> = (|| {
            if operation == "remove" {
                return self.remove_host(id, &host);
            }
            self.connect_host(id, &host, operation)
        })();
        let ok = result.is_ok();
        if operation == "connect" {
            let mut settings = self.settings.clone();
            self.note_reload_change(&host, &before_reload, &mut settings);
            if settings != self.settings && self.settings_error.is_none() {
                roots::save(&self.context, &settings)?;
                self.settings = settings;
            }
        }
        let mut notice = result
            .as_ref()
            .cloned()
            .unwrap_or_else(|e| message(e).into());
        if ok
            && operation == "connect"
            && self
                .reload_token(&host)
                .is_some_and(|token| json!(token) != before_reload)
        {
            let reload = self.state(&host)["reload"].clone();
            match reload["state"].as_str() {
                Some("required") => notice.push_str(text(
                    &format!("；{}后生效", reload_hint(id)),
                    &format!(". To apply the changes: {}", reload_hint(id)),
                )),
                Some("unverified") => notice.push_str(text(
                    &format!("；待确认生效，{}后再使用", reload_hint(id)),
                    &format!(
                        ". Changes are unconfirmed. Before using this host: {}",
                        reload_hint(id)
                    ),
                )),
                Some("idle") => notice.push_str(text(
                    "；下次启动宿主时生效",
                    ". Changes take effect the next time you start the host",
                )),
                _ => {}
            }
        }
        self.failed.remove(id);
        self.record(id, result.map(|_| ()), &notice);
        if ok {
            self.manual_roots.insert(id.into());
        }
        let current = self.registry().into_iter().find(|h| h.id == id).unwrap();
        self.cached = self.snapshot();
        Ok(json!({"host":self.state(&current),"ok":ok,"message":notice}))
    }
    pub(super) fn record(&mut self, id: &str, result: Result<(), String>, success: &str) {
        let ok = result.is_ok();
        let text = result.err().unwrap_or_else(|| success.into());
        if ok {
            self.failures.remove(id);
        } else {
            self.failures
                .insert(id.into(), error_attention(&text, "takeover_failed"));
        }
        self.actions.insert(
            id.into(),
            json!({"ok":ok,"message":message(&text),"at":timestamp()}),
        );
    }
    pub(super) fn write(
        &self,
        host: &Host,
        before: &Document,
        desired: Option<&Value>,
    ) -> Result<bool, String> {
        transaction::edit(
            transaction::Target {
                path: &host.config,
                home: &self.context.home,
                app: &self.context.app,
                id: host.id,
                format: host.format,
                key: host.key,
            },
            |latest| {
                if let Some(desired) = desired {
                    if latest.is_none() && before.entry.is_some() {
                        return Err(text(
                            "conflict:条目已被其他进程移除，请刷新",
                            "conflict:Another process removed this entry. Refresh the list",
                        )
                        .into());
                    }
                    if latest.is_none() {
                        *latest = Some(json!({}));
                    }
                    patch(latest.as_mut().unwrap(), before.entry.as_ref(), desired);
                    let entry = latest.as_mut().unwrap();
                    timeouts::ensure(entry, host)
                        .map_err(|error| format!("write_failed:{error}"))?;
                } else {
                    *latest = None;
                }
                Ok(())
            },
        )
    }
    /// Installs the manager Skill and those required beside it, and each optional Skill the user
    /// switched on; App copies of all of them are updated to this release.
    pub(super) fn ensure_skill(&self, host: &Host, install_missing: bool) -> Result<bool, String> {
        let Some(path) = &host.skill else {
            return Ok(false);
        };
        // A detected but disconnected host must not change another host's shared Skill set.
        if !install_missing && self.shares_managed_skills(host) {
            return Ok(false);
        }
        // First, so an App copy under a former name counts as the installed one below.
        let mut changed = false;
        for (former, name, _) in skill::RENAMED {
            if let (Some(former), Some(path)) = (host.optional(former), host.optional(name)) {
                changed |= skill::adopt(&former, &path, &self.context.home)?;
            }
        }
        let meeting_path = host.optional("agn-meeting").unwrap();
        let manager_app = skill::state(path, &self.context.home, skill::MANAGER)["state"] == "app";
        let meeting_app =
            skill::state(&meeting_path, &self.context.home, skill::MEETING)["state"] == "app";
        let connected = manager_app || meeting_app;
        // An unreadable orchestration file decides nothing: only an App copy already there is kept
        // up to date, and nothing is installed or removed on a guess.
        let decided = self.main_skill_is_meeting(host);
        let meeting = decided.unwrap_or(meeting_app);
        let (wanted_path, wanted, other_path, other) = if meeting {
            (&meeting_path, skill::MEETING, path, skill::MANAGER)
        } else {
            (path, skill::MANAGER, &meeting_path, skill::MEETING)
        };
        let active = install_missing || connected;
        if decided.is_some() || connected {
            changed |= self.ensure_one(host, wanted_path, wanted, active)?;
        }
        if active
            && decided.is_some()
            && !matches!(
                skill::state(other_path, &self.context.home, other)["state"].as_str(),
                Some("missing" | "blocked")
            )
        {
            skill::remove(
                other_path,
                &self.context.app,
                host.id,
                &self.context.home,
                other,
            )?;
            changed = true;
        }
        let (name, embedded) = skill::SWARM;
        let swarm = host.optional(name).unwrap();
        if !meeting && (decided.is_some() || manager_app) {
            changed |= self.ensure_one(host, &swarm, embedded, active && decided.is_some())?;
        } else if meeting
            && active
            && decided.is_some()
            && skill::state(&swarm, &self.context.home, embedded)["state"] == "app"
        {
            skill::remove_with(
                &swarm,
                &self.context.app,
                host.id,
                &self.context.home,
                embedded,
                true,
            )?;
            changed = true;
        }
        for (name, embedded) in skill::REQUIRED {
            if let Some(path) = host.optional(name) {
                changed |= self.ensure_one(host, &path, embedded, install_missing || connected)?;
            }
        }
        if let Some(path) = host.optional(skill::SCORE.0) {
            changed |= self.ensure_score(host, &path, install_missing || connected)?;
        }
        for (name, embedded) in skill::OPTIONAL {
            if let Some(path) = host.optional(name) {
                let wanted = install_missing && self.skill_wanted(host.id, name);
                let defer_update = *name == "agn-review" && self.service_behind();
                changed |= self.ensure_one_with(host, &path, embedded, wanted, defer_update)?;
            }
        }
        if active {
            for renamed in skill::RENAMED {
                changed |= self.remove_former(host, renamed, decided.is_some())?;
            }
        }
        Ok(changed)
    }
    /// Clears what is left under a former name once the App's copy took its place under the current
    /// one; for the two main Skills either of them does, so a known choice (`decided`) is enough. A
    /// former agn-score copy the user wrote always stays, like one under the current name.
    fn remove_former(
        &self,
        host: &Host,
        (former, name, embedded): &(&str, &str, skill::Files),
        decided: bool,
    ) -> Result<bool, String> {
        let (Some(path), Some(current)) = (host.optional(former), host.optional(name)) else {
            return Ok(false);
        };
        let (app, home) = (&self.context.app, &self.context.home);
        let left = skill::state(&path, home, &[])["state"].clone();
        let main = Some(&current) == host.skill.as_ref() || *name == "agn-meeting";
        let replaced = if main {
            decided
        } else {
            skill::state(&current, home, embedded)["state"] == "app"
        };
        if left == "missing"
            || left == "blocked"
            || !replaced
            || (left == "external" && *name == skill::SCORE.0)
        {
            return Ok(false);
        }
        skill::remove(&path, app, host.id, home, &[])?;
        Ok(true)
    }
    /// agn-score follows the extension and model: installed while both are ready, the App's own copy
    /// removed once it is not (a copy the user wrote stays), and while that cannot be told only an
    /// App copy already there is kept up to date. A preview build never reads the keys.
    fn ensure_score(&self, host: &Host, path: &Path, active: bool) -> Result<bool, String> {
        if crate::PREVIEW {
            return Ok(false);
        }
        let (_, embedded) = skill::SCORE;
        let (app, home) = (&self.context.app, &self.context.home);
        // An unedited App copy, whichever build wrote it.
        let current = skill::state(path, home, &[]);
        match crate::settings::score_skill_ready(&self.context.data) {
            Some(true) => {
                // Keep a copy the user wrote or edited instead of moving it to backups.
                if current["state"] == "external" {
                    return Ok(false);
                }
                let version = current["version"].as_str().unwrap_or_default();
                let owned = current["state"] == "app";
                // Installs of merged commits share a version while the contents move on.
                let rebuilt = owned
                    && version == VERSION
                    && skill::state(path, home, embedded)["state"] != "app";
                let outdated = owned && version != VERSION && !self.keeps_newer_skill(version);
                if (current["state"] == "missing" && active) || outdated || rebuilt {
                    skill::install_with(path, app, host.id, home, embedded, !rebuilt)?;
                    Ok(true)
                } else {
                    Ok(false)
                }
            }
            Some(false) => {
                // There is no replacement under the current name for remove_former to detect.
                let mut changed = false;
                for (former, name, _) in skill::RENAMED {
                    if *name == skill::SCORE.0
                        && let Some(old) = host.optional(former)
                        && skill::state(&old, home, &[])["state"] == "app"
                    {
                        skill::remove_with(&old, app, host.id, home, &[], true)?;
                        changed = true;
                    }
                }
                if current["state"] == "app" {
                    skill::remove_with(path, app, host.id, home, &[], true)?;
                    changed = true;
                }
                Ok(changed)
            }
            None => self.ensure_one(host, path, embedded, false),
        }
    }
    /// After the decision model or a key changes: each connected host's agn-score follows.
    pub(crate) fn sync_score_skills(&self) -> Vec<Value> {
        let mut failures = Vec::new();
        for host in self.registry() {
            if let Some(path) = host.optional(skill::SCORE.0)
                && self.has_managed_entry(&host).unwrap_or(false)
                && let Err(error) = self.ensure_score(&host, &path, true)
            {
                failures.push(json!({"path": path, "error": error}));
            }
        }
        failures
    }
    fn shares_managed_skills(&self, host: &Host) -> bool {
        self.registry().iter().any(|other| {
            other.id != host.id
                && other.skill == host.skill
                && self.has_managed_entry(other).unwrap_or(false)
        })
    }

    /// Shared directories take manager if any connected row using them is not meetings-only.
    /// None when the orchestration file cannot be read, so nothing is switched on a guess.
    pub(super) fn main_skill_is_meeting(&self, host: &Host) -> Option<bool> {
        self.main_skill_is_meeting_in(&self.registry(), None, host)
    }

    /// Reuses already-parsed per-row documents within a single snapshot request.
    pub(super) fn main_skill_is_meeting_in(
        &self,
        rows: &[Host],
        all_layer_docs: Option<&[Vec<Result<Document, String>>]>,
        host: &Host,
    ) -> Option<bool> {
        let document = crate::members::read_orchestration(&self.context.data).ok()?;
        let modes = &document["effective_apps"];
        if modes[host.id] != "meetings" {
            return Some(false);
        }
        Some(!rows.iter().enumerate().any(|(idx, other)| {
            other.id != host.id
                && other.skill == host.skill
                && modes[other.id] != "meetings"
                && match all_layer_docs {
                    Some(docs) => docs[idx].iter().any(|doc| {
                        doc.as_ref()
                            .ok()
                            .and_then(|d| d.entry.as_ref())
                            .is_some_and(|entry| managed_entry(other, entry))
                    }),
                    None => self.has_managed_entry(other).unwrap_or(false),
                }
        }))
    }

    pub(super) fn sync_main_skills(&self) -> Vec<Value> {
        let mut failures = Vec::new();
        for host in self.registry() {
            if self.has_managed_entry(&host).unwrap_or(false)
                && let Err(error) = self.ensure_skill(&host, true)
            {
                failures.push(json!({"path": host.skill, "error": error}));
            }
        }
        failures
    }
    pub(super) fn ensure_one(
        &self,
        host: &Host,
        path: &Path,
        embedded: skill::Files,
        install_missing: bool,
    ) -> Result<bool, String> {
        self.ensure_one_with(host, path, embedded, install_missing, false)
    }
    fn ensure_one_with(
        &self,
        host: &Host,
        path: &Path,
        embedded: skill::Files,
        install_missing: bool,
        defer_update: bool,
    ) -> Result<bool, String> {
        let state = skill::state(path, &self.context.home, embedded);
        // Another copy is the App's to replace, like a missing one.
        let missing = state["state"] == "missing" || state["state"] == "external";
        // Another release's copy is replaced, unless it is newer and kept by keeps_newer_skill.
        let version = state["version"].as_str().unwrap_or_default();
        let outdated =
            state["state"] == "app" && version != VERSION && !self.keeps_newer_skill(version);
        if (missing && install_missing) || (outdated && !defer_update) {
            skill::install(
                path,
                &self.context.app,
                host.id,
                &self.context.home,
                embedded,
            )?;
            Ok(true)
        } else {
            Ok(false)
        }
    }
    /// Whether an App copy newer than this App stays: an App installed over a newer one must not
    /// push the hosts back to its own Skill while the installed service is at least that new.
    /// A marker no installed service reaches is an outdated copy, except when a failed shell probe
    /// leaves the fallback uv tool directory unknown.
    pub(super) fn keeps_newer_skill(&self, version: &str) -> bool {
        let copy = crate::update::parse(version);
        if copy <= crate::update::parse(VERSION) {
            return false;
        }
        match self.service_version() {
            Some(installed) => crate::update::parse(&installed) >= copy,
            None => {
                crate::update::active_tools(&self.context.app).is_none()
                    && self.shell.as_ref().is_some_and(Result::is_err)
            }
        }
    }
    pub(super) fn skill_wanted(&self, id: &str, name: &str) -> bool {
        let saved = &self.settings[id]["skills"];
        // A choice saved under the former name holds until the switch is used again.
        let former = skill::RENAMED
            .iter()
            .find(|(_, current, _)| *current == name);
        match (&saved[name], former) {
            (Value::Null, Some((former, ..))) => saved[*former] == true,
            (choice, _) => *choice == true,
        }
    }
    /// Hosts can share one folder (CODEBUDDY_CONFIG_DIR); the copy stays while another wants it.
    pub(super) fn shared_wanted(&self, host: &Host, name: &str, path: &Path) -> bool {
        // Uninstall removes every host, so no other host keeps wanting it.
        !self.uninstalling
            && self.registry().iter().any(|other| {
                other.id != host.id
                    && other.optional(name).as_deref() == Some(path)
                    && self.skill_wanted(other.id, name)
            })
    }
    /// Switches one optional Skill: on installs it now if the host is connected (otherwise on the
    /// next connect), off removes only the App's own copy.
    pub(super) fn set_optional_skill(
        &mut self,
        host: &Host,
        name: &str,
        enabled: bool,
    ) -> Result<String, String> {
        let (name, embedded) = *skill::OPTIONAL
            .iter()
            .find(|(known, _)| *known == name)
            .ok_or(text("未知 Skill", "Unknown Skill"))?;
        if let Some(error) = &self.settings_error {
            return Err(error.clone());
        }
        let path = host.optional(name).ok_or(text(
            "此宿主不支持安装 Skill",
            "This host does not support installing Skills",
        ))?;
        let shared = !enabled && self.shared_wanted(host, name, &path);
        // Off removes before recording, so a failed removal leaves the switch on.
        if !enabled && !shared {
            skill::remove(
                &path,
                &self.context.app,
                host.id,
                &self.context.home,
                embedded,
            )?;
        }
        let mut settings = self.settings.clone();
        if !settings[host.id].is_object() {
            settings[host.id] = json!({});
        }
        if !settings[host.id]["skills"].is_object() {
            settings[host.id]["skills"] = json!({});
        }
        settings[host.id]["skills"][name] = json!(enabled);
        roots::save(&self.context, &settings)?;
        self.settings = settings;
        if shared {
            return Ok(text(
                "已停用；另一宿主共用此目录且仍启用，副本保留",
                "Disabled. The copy was kept because another host still uses it in this shared directory",
            ).into());
        }
        if !enabled {
            return Ok(text("已停用并移除", "Disabled and removed").into());
        }
        if !self.has_managed_entry(host)? {
            return Ok(text(
                "已启用；接入此宿主时自动安装",
                "Enabled. The Skill will be installed when this host connects",
            )
            .into());
        }
        self.ensure_one(host, &path, embedded, true)?;
        Ok(text("已安装", "Installed").into())
    }
    pub(super) fn has_managed_entry(&self, host: &Host) -> Result<bool, String> {
        for path in &host.user_layers {
            if host
                .read_at(path)?
                .entry
                .as_ref()
                .is_some_and(|entry| managed_entry(host, entry))
            {
                return Ok(true);
            }
        }
        Ok(false)
    }

    fn set_root(&mut self, id: &str, payload: &Value) -> Result<Value, String> {
        let path = payload.get("path").ok_or("Missing path")?;
        if !path.is_null()
            && !path.as_str().is_some_and(|p| {
                Path::new(p).is_absolute()
                    && !Path::new(p)
                        .components()
                        .any(|c| matches!(c, std::path::Component::ParentDir))
            })
        {
            return Err(text(
                "根目录必须为绝对路径或 null",
                "The root directory must be an absolute path or null",
            )
            .into());
        }
        if let Some(error) = &self.settings_error {
            return Err(error.clone());
        }
        // Compare against the entry before the move, so an equivalent root records no change.
        let before = self
            .registry()
            .into_iter()
            .find(|h| h.id == id)
            .and_then(|h| self.reload_token(&h))
            .map_or(Value::Null, Value::from);
        let mut settings = self.settings.clone();
        if !settings[id].is_object() {
            settings[id] = json!({});
        }
        if path.is_null() {
            settings[id].as_object_mut().unwrap().remove("root");
        } else {
            settings[id]["root"] = path.clone();
        }
        roots::save(&self.context, &settings)?;
        self.settings = settings;
        self.codex_homes = self.other_codex_homes();
        self.manual_roots.remove(id);
        if !path.is_null() {
            self.manual_roots.insert(id.into());
        }
        self.failed.remove(id);
        self.failures.remove(id);
        self.record(
            id,
            Ok(()),
            text("已更新配置根目录", "Configuration root updated"),
        );
        let host = self.registry().into_iter().find(|h| h.id == id).unwrap();
        let mut settings = self.settings.clone();
        self.note_reload_change(&host, &before, &mut settings);
        if settings != self.settings {
            roots::save(&self.context, &settings)?;
            self.settings = settings;
        }
        self.cached = self.snapshot();
        Ok(
            json!({"host":self.state(&host),"ok":true,"message":text("已更新配置根目录", "Configuration root updated")}),
        )
    }
    fn change_skill(&mut self, id: &str, host: &Host, payload: &Value) -> Result<Value, String> {
        let name = payload["skill"].as_str().ok_or("Missing skill")?;
        let enabled = payload["enabled"].as_bool().ok_or("Missing enabled")?;
        let result = self.set_optional_skill(host, name, enabled);
        let ok = result.is_ok();
        let text = result.unwrap_or_else(|e| message(&e).into());
        self.actions
            .insert(id.into(), json!({"ok":ok,"message":text,"at":timestamp()}));
        self.cached = self.snapshot();
        Ok(json!({"host":self.state(host),"ok":ok,"message":text}))
    }
    fn confirm_reload(&mut self, id: &str, host: &Host, payload: &Value) -> Result<Value, String> {
        if let Some(error) = &self.settings_error {
            return Err(error.clone());
        }
        let current = self.state(host);
        if current["status"] != "connected" {
            return Err(text(
                "请先修复宿主接入，再确认重启",
                "Repair the host connection before confirming the restart",
            )
            .into());
        }
        let token = current["reload"]["token"].as_str().ok_or(text(
            "无法确认此宿主，请先修复接入并刷新检测",
            "Cannot verify this host. Repair the connection and refresh detection first",
        ))?;
        if payload["token"].as_str() != Some(token) {
            return Err(text(
                "服务或接入配置已变化，请刷新并重新启动宿主后再确认",
                "The service or connection settings have changed. Refresh and restart the host before confirming",
            ).into());
        }
        let mut settings = self.settings.clone();
        if !settings[id].is_object() {
            settings[id] = json!({});
        }
        settings[id]["reload_confirmed"] =
            json!({"v":RELOAD_FORMAT,"token":token,"at":timestamp()});
        roots::save(&self.context, &settings)?;
        self.settings = settings;
        self.cached = self.snapshot();
        Ok(
            json!({"host":self.state(host),"ok":true,"message":text("已记录你已重启或重连；未自动验证宿主接口", "Restart or reconnection recorded. The host interface was not verified automatically")}),
        )
    }
    pub(super) fn remove_host(&mut self, id: &str, host: &Host) -> Result<String, String> {
        // Preflight all layers; each subsequent replacement is independently checked.
        for path in &host.user_layers {
            safe_path(path, &self.context.home)?;
            host.read_at(path)
                .map_err(|e| format!("parse_failed:{e}"))?;
        }
        // Uninstall removes the hook once on its own, so a bad hooks file cannot block MCP cleanup.
        if id == "antigravity" && !self.uninstalling {
            hooks::remove_interactive(&self.context.home)?;
        }
        let mut removed = Vec::new();
        // Clear before the first mutation: a later partial removal may fail.
        if self.settings[id].get("reload_confirmed").is_some() {
            let mut settings = self.settings.clone();
            settings[id]
                .as_object_mut()
                .unwrap()
                .remove("reload_confirmed");
            roots::save(&self.context, &settings)?;
            self.settings = settings;
        }
        for path in &host.user_layers {
            let mut layer = host.clone();
            layer.config = path.clone();
            let before = layer.read().map_err(|e| format!("parse_failed:{e}"))?;
            if self.write(&layer, &before, None)? {
                removed.push(path.display().to_string());
            }
        }
        if !self.shares_managed_skills(host) {
            if let Some(path) = &host.skill {
                self.remove_skill(path, id, skill::MANAGER)?;
            }
            if let Some(path) = host.optional(skill::SWARM.0) {
                self.remove_skill(&path, id, skill::SWARM.1)?;
            }
            if let Some(path) = host.optional("agn-meeting") {
                self.remove_skill(&path, id, skill::MEETING)?;
            }
            for (name, embedded) in skill::REQUIRED {
                if let Some(path) = host.optional(name) {
                    self.remove_skill(&path, id, embedded)?;
                }
            }
            if let Some(path) = host.optional(skill::SCORE.0) {
                let (app, home) = (&self.context.app, &self.context.home);
                skill::remove_with(&path, app, id, home, skill::SCORE.1, true)?;
            }
        }
        for (name, embedded) in skill::OPTIONAL {
            if let Some(path) = host.optional(name)
                && !self.shared_wanted(host, name, &path)
            {
                self.remove_skill(&path, id, embedded)?;
            }
        }
        for (former, name, _) in skill::RENAMED {
            let (Some(former), Some(path)) = (host.optional(former), host.optional(name)) else {
                continue;
            };
            let kept = if skill::OPTIONAL.iter().any(|(known, _)| known == name) {
                self.shared_wanted(host, name, &path)
            } else {
                self.shares_managed_skills(host)
            };
            if !kept {
                let (app, home) = (&self.context.app, &self.context.home);
                let keep_foreign = self.uninstalling || *name == skill::SCORE.0;
                skill::remove_with(&former, app, id, home, &[], keep_foreign)?;
            }
        }
        Ok(if removed.is_empty() {
            text("没有用户级条目需要移除", "No user-level entries to remove").into()
        } else {
            format!(
                "{}{}",
                text("已移除：", "Removed: "),
                removed.join(text("、", ", "))
            )
        })
    }
    /// Uninstall deletes the App's backups too, so it removes only the App's own unmodified
    /// copy; a Skill the user wrote or edited stays where it is.
    fn remove_skill(&self, path: &Path, id: &str, embedded: skill::Files) -> Result<(), String> {
        let (app, home) = (&self.context.app, &self.context.home);
        skill::remove_with(path, app, id, home, embedded, self.uninstalling)
    }
    fn connect_host(&mut self, id: &str, host: &Host, operation: &str) -> Result<String, String> {
        if !self.detect(host).0 {
            return Err(text(
                "write_failed:宿主未安装",
                "write_failed:Host is not installed",
            )
            .into());
        }
        let before = host.read().map_err(|e| format!("parse_failed:{e}"))?;
        crate::update::ensure_active_launcher(&self.context.app)
            .map_err(|error| format!("write_failed:{error}"))?;
        let path = self.launcher().ok_or(text(
            "write_failed:请先安装或更新本机服务",
            "write_failed:Install or update the local service first",
        ))?;
        let mut desired = before.entry.clone();
        match operation {
            "connect" => {
                if let Some(value) = desired.as_mut() {
                    host.set_command(value, &path);
                    set_host_env(value, host, "write_failed")?;
                } else {
                    if id == "zcode"
                        && let Some(fallback) = zcode_fallback(&self.context.home, &before)
                    {
                        return Err(text(
                            &format!(
                                "write_failed:ZCode 只在 ~/.zcode/cli/config.json 没有 MCP 服务时读取 {}，接入后其中的服务将不再加载；请先把它们移到 ~/.zcode/cli/config.json 的 mcp.servers 再接入",
                                fallback.display()
                            ),
                            &format!(
                                "write_failed:ZCode only reads {} when ~/.zcode/cli/config.json has no MCP servers. To keep those servers available, move them to mcp.servers in ~/.zcode/cli/config.json before connecting",
                                fallback.display()
                            ),
                        ).to_owned());
                    }
                    desired = Some(if id == "deepseek" {
                        json!({"serverName":"agentnave","transport":"stdio","command":path,"env":host_env(host)})
                    } else if id == "zcode" {
                        json!({"type":"stdio","command":path,"args":[],"env":host_env(host)})
                    } else if id == "hermes" {
                        json!({"command":path,"args":[],"env":host_env(host),"enabled":true})
                    } else if id == "opencode" {
                        json!({"type":"local","command":[path],"environment":host_env(host)})
                    } else {
                        json!({"command":path,"args":[],"env":host_env(host)})
                    });
                }
            }
            _ => return Err("Unknown host action".into()),
        }
        self.write(host, &before, desired.as_ref())?;
        // The MCP entry is already connected even if the following Skill write fails.
        self.manual_roots.insert(id.into());
        let skill_changed = operation == "connect" && self.ensure_skill(host, true)?;
        let done = if skill_changed {
            text(
                "已接入并安装或更新 Skill",
                "Connected and installed or updated the Skill",
            )
        } else {
            text(
                "已接入；Skill 已是最新",
                "Connected. The Skill is up to date",
            )
        };
        Ok(format!("{done}{}", trust_hint(id)))
    }
}
