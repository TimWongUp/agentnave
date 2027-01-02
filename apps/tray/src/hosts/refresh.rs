use super::*;

impl Hosts {
    pub fn refresh(&mut self) -> Value {
        let (shell, dirs) = probe_tools(&self.context);
        crate::proxy::cache_network(&dirs.network);
        self.shell = Some(shell);
        *self.tools.lock().unwrap_or_else(|p| p.into_inner()) = Some(dirs);
        self.refresh_probed()
    }
    pub(crate) fn refresh_probed(&mut self) -> Value {
        if self.uninstalling {
            return self.snapshot();
        }
        // Re-check hosts.json on refresh so fixing/removing a broken file or a transient write
        // error recovers immediately without restarting the App.
        if self.settings_error.is_some() {
            match roots::load(&self.context) {
                Ok(loaded) => {
                    self.settings = loaded;
                    self.settings_error = None;
                }
                Err(error) => self.settings_error = Some(error),
            }
        }
        let launcher_error = crate::update::ensure_active_launcher(&self.context.app).err();
        self.codex_homes = self.other_codex_homes();
        self.t3_antigravity_homes = self.other_t3_antigravity_homes();
        self.remember_reloads();
        let mut settings = self.settings.clone();
        for host in self.registry() {
            let state = self.state(&host);
            if state["status"] != "absent" && settings[host.id].get("first_seen").is_none() {
                if !settings[host.id].is_object() {
                    settings[host.id] = json!({});
                }
                settings[host.id]["first_seen"] = json!(&self.detected_at);
            }
            if !self.detect(&host).0
                || !host.root.confirmed
                || self.settings_error.is_some()
                || (self.shell.as_ref().is_some_and(Result::is_err)
                    && !self.manual_roots.contains(host.id)
                    && !split::is_account_row(host.id)
                    && !split::is_t3_antigravity_row(host.id))
            {
                continue;
            }
            if let Some(error) = &launcher_error {
                self.record(
                    host.id,
                    Err(format!(
                        "{}{error}",
                        text(
                            "write_failed:无法准备固定启动器：",
                            "write_failed:Cannot prepare the pinned launcher: "
                        )
                    )),
                    "",
                );
                continue;
            }
            // Preflight every user layer before changing any of them. Project layers stay read-only.
            let layers = host
                .user_layers
                .iter()
                .map(|path| host.read_at(path).map(|document| (path, document.entry)))
                .collect::<Result<Vec<_>, _>>();
            let layers = match layers {
                Ok(layers) => layers,
                Err(error) => {
                    let (code, text) = error_parts(&error, "parse_failed");
                    self.record(host.id, Err(format!("{code}:{text}")), "");
                    continue;
                }
            };
            let signature = serde_json::to_string(&(host.id, &layers, "takeover")).unwrap();
            if self.failed.get(host.id) == Some(&signature) {
                continue;
            }
            let managed_before = layers.iter().any(|(_, entry)| {
                entry
                    .as_ref()
                    .is_some_and(|entry| managed_entry(&host, entry))
            });
            let result = self.refresh_layers(&host, &layers, managed_before);
            match result {
                Ok((changed, managed_entry)) => match self.ensure_skill(&host, managed_entry) {
                    Ok(skill_changed) if changed || skill_changed => {
                        let text = format!(
                            "{}{}",
                            text(
                                "已接管条目或更新 Skill",
                                "Managed the entry or updated the Skill"
                            ),
                            trust_hint(host.boss)
                        );
                        self.record(host.id, Ok(()), &text)
                    }
                    Ok(_) => {
                        self.failed.remove(host.id);
                        self.failures.remove(host.id);
                    }
                    Err(error) => {
                        // Retry Skill failures on every refresh; unlike a config conflict, a transient
                        // filesystem problem must not disable automatic repair for this host.
                        self.failed.remove(host.id);
                        self.record(host.id, Err(error), "");
                    }
                },
                Err(error) => {
                    self.failed.insert(host.id.into(), signature);
                    self.record(host.id, Err(error), "");
                }
            }
            self.note_reload_change(&host, &state["reload"]["token"], &mut settings);
        }
        if settings != self.settings && self.settings_error.is_none() {
            match roots::save(&self.context, &settings) {
                Ok(()) => self.settings = settings,
                Err(e) => self.settings_error = Some(e),
            }
        }
        // Answered faults go with the refresh, so a GET only ever filters them (ADR-0096).
        if !crate::PREVIEW {
            self.prune_faults();
        }
        self.cached = self.snapshot();
        self.prune_service_versions();
        self.cached.clone()
    }

    fn refresh_layers(
        &self,
        host: &Host,
        layers: &[(&PathBuf, Option<Value>)],
        managed_before: bool,
    ) -> Result<(bool, bool), String> {
        let mut changed = false;
        for (path, _) in layers {
            let mut layer = host.clone();
            layer.config = (*path).clone();
            changed |= transaction::edit(
                transaction::Target {
                    path,
                    home: &self.context.home,
                    app: &self.context.app,
                    id: host.id,
                    format: host.format,
                    key: host.key,
                },
                |latest| {
                    let Some(desired) = latest.as_mut() else {
                        return Ok(());
                    };
                    layer.normalize_entry(desired);
                    set_host_env(desired, host, "takeover_failed")?;
                    timeouts::ensure(desired, host)
                        .map_err(|error| format!("takeover_failed:{error}"))?;
                    // Repair missing commands, or migrate our existing launchers once.
                    if let Some(path) = self.launcher()
                        && let Some(command) = layer.command(desired)
                        && entry_kind(command) == "agentnave"
                        && (self.command_state(&layer, desired) == "missing"
                            || (self.own_launcher(command) && !same_path(command, &path)))
                    {
                        layer.set_command(desired, &path);
                    }
                    Ok(())
                },
            )?;
        }
        // Require an AgentNave entry both before and after the transaction; the
        // post-transaction check prevents a concurrently removed entry from being revived.
        Ok((changed, managed_before && self.has_managed_entry(host)?))
    }
}
