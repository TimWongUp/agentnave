use super::*;

impl Reader {
    pub(crate) fn video_packs_request(
        &self,
        app: Option<&tauri::AppHandle>,
        method: &str,
        path: &str,
        action: Option<&str>,
        body: &[u8],
    ) -> Response {
        crate::video_packs::request(&self.root, app, method, path, action, body)
    }

    pub(crate) fn video_asset(&self, path: &str, range: Option<&str>) -> Response {
        path.strip_prefix("/art/video/")
            .and_then(|rest| crate::video_packs::asset(&self.root, rest, range))
            .unwrap_or_else(Response::not_found)
    }

    pub(crate) fn accounts_request(
        &self,
        app: Option<&tauri::AppHandle>,
        method: &str,
        path: &str,
        action: Option<&str>,
        body: &[u8],
    ) -> Response {
        let idle = || self.tasks_idle();
        let ctx = crate::accounts::Context {
            root: &self.root,
            home: dirs::home_dir().unwrap_or_default(),
            hosts: &self.hosts,
            idle: &idle,
        };
        let response = crate::accounts::request(&ctx, app, method, path, action, body);
        if method == "POST" {
            // The account's folder joins or leaves the places chats are looked for.
            let hosts = self.hosts.lock().unwrap_or_else(|p| p.into_inner());
            if let Some(hosts) = hosts.as_ref() {
                self.update_boss_homes(hosts);
            }
        }
        response
    }

    /// Whether no task or meeting runs, or why one does.
    fn tasks_idle(&self) -> Result<(), String> {
        let overview = self.overview();
        if overview.count("running") + overview.count("review") > 0 {
            return Err(crate::preferences::general::text(
                "还有任务在跑，结束之后才能删除账号目录",
                "Tasks are still running; wait for them to finish before deleting the account directory",
            )
            .into());
        }
        if overview.running_uncertain() {
            return Err(crate::preferences::general::text(
                "无法确认运行状态，请恢复数据读取后重试",
                "Unable to verify running status; restore data access and try again",
            )
            .into());
        }
        Ok(())
    }

    pub(crate) fn projects_request(
        &self,
        app: Option<&tauri::AppHandle>,
        method: &str,
        path: &str,
        action: Option<&str>,
        body: &[u8],
    ) -> Response {
        match (method, path) {
            ("GET", "/app/projects") => Response::json(&json!({
                "projects": crate::projects::manual::values(&crate::projects::manual::list(&self.projects_dir))
            })),
            (_, "/app/projects/pick") => crate::response::action(method, action, || {
                let Some(app) = app else {
                    return Response::error(
                        500,
                        crate::preferences::general::text(
                            "无法打开文件夹选择器",
                            "Failed to open folder picker",
                        ),
                    );
                };
                match crate::video_packs::picker::choose(app, true) {
                    Ok(cwd) => {
                        Response::json(&json!({"cwd": cwd.map(|cwd| cwd.display().to_string())}))
                    }
                    Err(error) => Response::error(500, &error),
                }
            }),
            (_, "/app/projects/add") => {
                crate::response::post(method, action, body, |payload| self.add_project(&payload))
            }
            (_, "/app/projects/remove") => crate::response::post(method, action, body, |payload| {
                self.remove_project(&payload)
            }),
            (_, "/app/projects/rename") => crate::response::post(method, action, body, |payload| {
                self.rename_project(&payload)
            }),
            (_, "/app/projects/pin") => {
                crate::response::post(method, action, body, |payload| self.pin_project(&payload))
            }
            (_, "/app/projects/order") => crate::response::post(method, action, body, |payload| {
                self.order_projects(&payload)
            }),
            _ => Response::not_found(),
        }
    }

    fn add_project(&self, payload: &Value) -> Response {
        let cwd = payload["cwd"]
            .as_str()
            .or_else(|| payload["path"].as_str())
            .unwrap_or_default()
            .trim();
        let dir = Path::new(cwd);
        if !dir.is_absolute() || !dir.is_dir() {
            return Response::error(
                400,
                crate::preferences::general::text("文件夹不存在", "Folder does not exist"),
            );
        }
        let project = crate::projects::classify_dir(dir);
        let database = crate::db::read(&self.root);
        let (_, snapshots) = self.scan_with(&database);
        let handoffs = database
            .as_ref()
            .ok()
            .and_then(Option::as_ref)
            .and_then(handoffs)
            .unwrap_or_default()
            .into_iter()
            .collect();
        let cwds: Vec<String> = self
            .workspace_origins(&database, &snapshots, &handoffs)
            .into_values()
            .collect();
        let existing = crate::projects::resolve_all(cwds);
        match crate::projects::manual::add(&self.projects_dir, project, &existing) {
            Ok((entry, added, projects)) => {
                self.routes
                    .lock()
                    .unwrap_or_else(|p| p.into_inner())
                    .remove("/app/chats");
                Response::json(&json!({
                    "project": entry.value(),
                    "added": added,
                    "projects": crate::projects::manual::values(&projects)
                }))
            }
            Err((status, message)) => Response::error(status, &message),
        }
    }

    fn remove_project(&self, payload: &Value) -> Response {
        let key = payload["key"].as_str().unwrap_or_default().trim();
        match crate::projects::manual::remove(&self.projects_dir, key) {
            Ok((removed, projects)) => {
                self.routes
                    .lock()
                    .unwrap_or_else(|p| p.into_inner())
                    .remove("/app/chats");
                Response::json(&json!({
                    "removed": removed,
                    "projects": crate::projects::manual::values(&projects)
                }))
            }
            Err((status, message)) => Response::error(status, &message),
        }
    }

    fn update_sidebar(
        &self,
        result: Result<crate::projects::SidebarState, (u16, String)>,
    ) -> Response {
        match result {
            Ok(sidebar) => {
                self.routes
                    .lock()
                    .unwrap_or_else(|p| p.into_inner())
                    .remove("/app/chats");
                Response::json(&json!({ "sidebar": sidebar.value() }))
            }
            Err((status, message)) => Response::error(status, &message),
        }
    }

    fn rename_project(&self, payload: &Value) -> Response {
        let key = payload["key"].as_str().unwrap_or_default();
        let alias = match payload.get("alias") {
            None | Some(Value::Null) => "",
            Some(value) => match value.as_str() {
                Some(text) => text,
                None => {
                    return Response::error(
                        400,
                        crate::preferences::general::text(
                            "项目别名必须为字符串",
                            "Project alias must be a string",
                        ),
                    );
                }
            },
        };
        self.update_sidebar(crate::projects::sidebar::rename(
            &self.projects_dir,
            key,
            alias,
        ))
    }

    fn pin_project(&self, payload: &Value) -> Response {
        let key = payload["key"].as_str().unwrap_or_default();
        let Some(pinned) = payload["pinned"].as_bool() else {
            return Response::error(
                400,
                crate::preferences::general::text(
                    "pinned 必须为布尔值",
                    "pinned must be a boolean",
                ),
            );
        };
        self.update_sidebar(crate::projects::sidebar::pin_project(
            &self.projects_dir,
            key,
            pinned,
        ))
    }

    fn order_projects(&self, payload: &Value) -> Response {
        let Some(items) = payload.get("order").and_then(Value::as_array) else {
            return Response::error(
                400,
                crate::preferences::general::text("order 必须为数组", "order must be an array"),
            );
        };
        let order: Vec<&str> = items.iter().filter_map(Value::as_str).collect();
        self.update_sidebar(crate::projects::sidebar::set_order(
            &self.projects_dir,
            &order,
        ))
    }

    fn pin_chat(&self, payload: &Value) -> Response {
        let group = payload["group"].as_str().unwrap_or_default();
        let Some(pinned) = payload["pinned"].as_bool() else {
            return Response::error(
                400,
                crate::preferences::general::text(
                    "pinned 必须为布尔值",
                    "pinned must be a boolean",
                ),
            );
        };
        self.update_sidebar(crate::projects::sidebar::pin_group(
            &self.projects_dir,
            group,
            pinned,
        ))
    }

    /// Writes require an explicit POST and action header; navigation cannot mutate files.
    pub fn request(&self, method: &str, path: &str, action: Option<&str>, body: &[u8]) -> Response {
        if self.uninstalling() && method != "GET" {
            return Response::error(
                409,
                crate::preferences::general::text(
                    "卸载已开始，请完成卸载或重新打开 App",
                    "Uninstall has started; finish uninstalling or reopen the app",
                ),
            );
        }
        // Live protocol requests pass `Some(app)` for the native picker; headless callers reach here.
        if path == "/api/acp-profiles" || path.starts_with("/api/acp-profiles/") {
            return crate::acp_profiles::request(&self.root, method, path, action, body);
        }
        if path == "/app/video-packs" || path.starts_with("/app/video-packs/") {
            return self.video_packs_request(None, method, path, action, body);
        }
        if path == "/app/projects" || path.starts_with("/app/projects/") {
            return self.projects_request(None, method, path, action, body);
        }
        if path == "/app/voice" || path.starts_with("/app/voice/") {
            return crate::voice::request(&self.root, path, method, action, body);
        }
        if path == "/app/hosts" || path.starts_with("/app/hosts/") {
            let response =
                crate::hosts::request(&self.root, &self.hosts, method, path, action, body);
            if method == "POST" && matches!(path, "/app/hosts/root" | "/app/hosts/refresh") {
                let hosts = self.hosts.lock().unwrap_or_else(|p| p.into_inner());
                if let Some(hosts) = hosts.as_ref() {
                    self.update_boss_homes(hosts);
                }
            }
            return response;
        }
        if path == "/app/accounts" || path.starts_with("/app/accounts/") {
            return self.accounts_request(None, method, path, action, body);
        }
        if path == "/app/skills" {
            return crate::hosts::skill_request(method);
        }
        if let Some(family) = path.strip_prefix("/app/characters/") {
            return crate::characters::request(&self.root, family, method, action, body);
        }
        if matches!(
            path,
            "/app/cli-updates" | "/app/cli-updates/update" | "/app/cli-install-commands"
        ) {
            return crate::detect::update::request(
                method,
                path,
                action,
                body,
                &crate::members::codex_source,
            );
        }
        if matches!(
            path,
            "/app/review" | "/app/permissions" | "/app/members" | "/app/members/toggle"
        ) {
            return crate::members::request(&self.root, method, path, action, body);
        }
        if path == "/app/provider-health" {
            return if method == "GET" {
                // The names the page shows beside each account's cooldown.
                let names: serde_json::Map<String, Value> = crate::accounts::read(&self.root)
                    .unwrap_or_default()
                    .into_iter()
                    .map(|account| (account.id, json!(account.label)))
                    .collect();
                Response::json(&json!({
                    "providers": crate::provider_health::active(&self.root),
                    "accounts": names,
                }))
            } else {
                Response::error(
                    405,
                    crate::preferences::general::text(
                        "此路由只接受 GET",
                        "This route only accepts GET",
                    ),
                )
            };
        }
        if path == "/app/provider-health/clear" {
            return crate::provider_health::request(&self.root, method, action, body);
        }
        if path == "/app/storage" || path.starts_with("/app/storage/") {
            return crate::storage::request(&self.root, method, path, action);
        }
        if path == "/app/memory" || path.starts_with("/app/memory/") {
            return crate::memory::request(&self.root, &self.hosts, method, path, action, body);
        }
        if path == "/app/settings" {
            let home = {
                let guard = self.hosts.lock().unwrap_or_else(|p| p.into_inner());
                guard
                    .as_ref()
                    .map(|hosts| hosts.context.home.clone())
                    .unwrap_or_else(|| dirs::home_dir().unwrap_or_default())
            };
            if method != "POST" {
                return crate::settings::request_with_home(
                    &self.root,
                    method,
                    action,
                    body,
                    Some(&home),
                );
            }
            let old_root = crate::memory::effective_root(&self.root, &home);
            let had_memory = crate::memory::enabled(&self.root);
            let mut changes_extensions = false;
            let body_to_save = if let Ok(mut payload) = serde_json::from_slice::<Value>(body) {
                changes_extensions = payload.get("extensions").is_some();
                crate::memory::normalize_incoming_settings_payload(&mut payload, &self.hosts);
                serde_json::to_vec(&payload).unwrap_or_else(|_| body.to_vec())
            } else {
                body.to_vec()
            };
            let response = crate::settings::request_with_home(
                &self.root,
                method,
                action,
                &body_to_save,
                Some(&home),
            );
            if response.status == 200 && !crate::PREVIEW {
                let mut failures = crate::memory::sync_after_settings_save(
                    &self.root,
                    &home,
                    &old_root,
                    had_memory,
                    &self.hosts,
                );
                if changes_extensions
                    && let Some(hosts) = self
                        .hosts
                        .lock()
                        .unwrap_or_else(|p| p.into_inner())
                        .as_ref()
                {
                    failures.extend(crate::hosts::sync_orchestration(&self.root, hosts, &[]));
                    crate::library::inventory::nudge();
                }
                if !failures.is_empty() {
                    return Response::json(&json!({"saved": true, "failures": failures}));
                }
            }
            return response;
        }
        if matches!(
            path,
            "/app/orchestration"
                | "/app/orchestration/host-cli"
                | "/app/orchestration/language"
                | "/app/rules"
                | "/app/rules/open"
        ) {
            return crate::hosts::orchestration_request(
                &self.root,
                &self.hosts,
                method,
                path,
                action,
                body,
            );
        }
        if matches!(
            path.split('?').next().unwrap_or(path),
            "/app/seats" | "/app/decision-key" | "/app/decision-models"
        ) {
            return crate::hosts::decision_request(
                &self.root,
                &self.hosts,
                method,
                path,
                action,
                body,
            );
        }
        if path == "/app/t3-seats" {
            return crate::hosts::t3_request(&self.root, &self.hosts, method, path, action, body);
        }
        if path == "/app/review-settings" {
            return crate::review_settings::request(&self.root, method, action, body);
        }
        if path == "/app/review-slots" {
            return crate::review_slots::request(&self.root, &self.hosts, method, action, body);
        }
        if matches!(
            path,
            "/app/conversations/rename"
                | "/app/conversations/delete"
                | "/app/workspaces/handoff"
                | "/app/workspaces/cancel-handoff"
                | "/app/workspaces/mark-taken-over"
                | "/app/workspaces/forget"
        ) {
            return crate::manage::request(
                &self.root,
                &self.projects_dir,
                method,
                path,
                action,
                body,
            );
        }
        if matches!(path, "/app/isolated/inspect" | "/app/isolated/delete") {
            return crate::isolated::request(&self.root, method, path, action, body);
        }
        if path == "/app/chats/pin" {
            return crate::response::post(method, action, body, |payload| self.pin_chat(&payload));
        }
        if method != "GET" {
            return Response::error(
                405,
                crate::preferences::general::text(
                    "此路由只接受 GET",
                    "This route only accepts GET",
                ),
            );
        }
        self.respond(path)
    }
    /// This phase only runs the bounded shell probe, never reads host configuration.
    pub(crate) fn probe_tools(&self, context: &crate::hosts::Context) -> crate::hosts::Shell {
        let (shell, dirs) = crate::hosts::probe_tools(context);
        crate::proxy::cache_network(&dirs.network);
        *self.tools.lock().unwrap_or_else(|p| p.into_inner()) = Some(dirs);
        shell
    }
    #[cfg(test)]
    pub(crate) fn use_hosts(&self, hosts: crate::hosts::Hosts) {
        self.update_boss_homes(&hosts);
        *self.hosts.lock().unwrap() = Some(hosts);
    }
    pub fn configure_hosts(&self, context: crate::hosts::Context, shell: crate::hosts::Shell) {
        let mut guard = self.hosts.lock().unwrap_or_else(|p| p.into_inner());
        let hosts = crate::hosts::Hosts::from_probe(context, Some(shell), self.tools.clone());
        self.update_boss_homes(&hosts);
        *guard = Some(hosts);
    }
    /// Runs `read` on the host rows once they are probed; None before that or while a refresh
    /// holds them.
    pub(crate) fn with_hosts<T>(&self, read: impl FnOnce(&crate::hosts::Hosts) -> T) -> Option<T> {
        let guard = match self.hosts.try_lock() {
            Ok(guard) => guard,
            Err(std::sync::TryLockError::Poisoned(poisoned)) => poisoned.into_inner(),
            Err(std::sync::TryLockError::WouldBlock) => return None,
        };
        guard.as_ref().map(read)
    }
    pub fn prepare_members(&self) {
        // Probe before taking the lock: probing runs every CLI and would hold up the host page.
        let detected = crate::detect::detected(false, crate::members::codex_source);
        let guard = self.hosts.lock().unwrap_or_else(|p| p.into_inner());
        if let Some(hosts) = guard.as_ref() {
            crate::members::prepare(&self.root, hosts.cached_snapshot(), &detected);
        }
        crate::members::mark_prepared();
    }
    pub(crate) fn boss_homes(&self) -> boss_app::Homes {
        // A host refresh holds the lock for seconds; only then does the last snapshot stand in
        // for the registry, which can change on its own (Claude Desktop installed or removed).
        let free = match self.hosts.try_lock() {
            Ok(hosts) => Some(hosts),
            Err(std::sync::TryLockError::Poisoned(poisoned)) => Some(poisoned.into_inner()),
            Err(std::sync::TryLockError::WouldBlock) => None,
        };
        if let Some(hosts) = free.as_ref().and_then(|hosts| hosts.as_ref()) {
            self.update_boss_homes(hosts);
        }
        self.boss_homes
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .clone()
    }
    fn update_boss_homes(&self, hosts: &crate::hosts::Hosts) {
        let homes = hosts.boss_homes();
        *self.boss_homes.lock().unwrap_or_else(|p| p.into_inner()) = homes;
    }
    pub fn refresh_hosts(&self) {
        if let Some(hosts) = self
            .hosts
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .as_mut()
        {
            if self.uninstalling() {
                return;
            }
            for failure in hosts.remove_retired() {
                eprintln!("Failed to remove retired CLI connection: {failure}");
            }
            hosts.refresh_probed();
            crate::hosts::sync_orchestration(&self.root, hosts, &[]);
            self.update_boss_homes(hosts);
        }
    }
    pub(crate) fn sync_specialist_rules(&self) -> Vec<Value> {
        if crate::PREVIEW || self.uninstalling() {
            return Vec::new();
        }
        let guard = self.hosts.lock().unwrap_or_else(|p| p.into_inner());
        let failures = guard
            .as_ref()
            .map(|hosts| crate::hosts::sync_orchestration(&self.root, hosts, &[]))
            .unwrap_or_default();
        for failure in &failures {
            eprintln!("Failed to sync Specialist rules: {failure}");
        }
        failures
    }

    pub(crate) fn sync_memory_rules(&self) {
        if crate::PREVIEW || self.uninstalling() {
            return;
        }
        let guard = self.hosts.lock().unwrap_or_else(|p| p.into_inner());
        if let Some(hosts) = guard.as_ref() {
            for failure in hosts.sync_memory_rules() {
                eprintln!("Failed to sync General memory rule block: {failure}");
            }
        }
        drop(guard);
        let home = dirs::home_dir().unwrap_or_default();
        for failure in crate::memory::clean::sync(&self.root, &home, &[]) {
            eprintln!("Failed to sync isolated environment memory block: {failure}");
        }
    }
    pub(crate) fn tool_dirs(&self) -> Option<crate::tool_dirs::ToolDirs> {
        self.tools.lock().unwrap_or_else(|p| p.into_inner()).clone()
    }
    /// `GET /settings/members`, re-probing the CLIs when `refresh` is set.
    pub fn members(&self, refresh: bool) -> Response {
        Response::json(&crate::members::state(&self.root, refresh))
    }
}
