//! Whether hosts still run an MCP entry from before its last change (ADR-0022).
use super::*;

/// A receipt this old with no refresh belongs to a relay that exited without removing it.
const LINGER_SECONDS: u64 = 150;
/// Relays prune receipts, ended ones included, after an hour without a write.
const ENDED_SECONDS: u64 = 3600;

#[derive(Default)]
struct Receipts {
    live: Vec<Value>,
    live_pids: Vec<Option<u32>>,
    lingering: bool,
    lingering_before_change: bool,
    ended: Vec<Value>,
}
struct Install {
    version: Option<String>,
}

impl Hosts {
    /// Only the MCP entries a relay starts from matter. Agents read the Skill from disk on use,
    /// and release numbers do not change what a connection runs.
    pub(super) fn reload_token(&self, host: &Host) -> Option<String> {
        let summaries: Vec<_> = host
            .user_layers
            .iter()
            .map(|path| self.read_path_summary(path, host.format, host.key))
            .collect();
        self.reload_token_from(host, &summaries)
    }
    pub(super) fn reload_token_from(
        &self,
        host: &Host,
        layer_summaries: &[Result<read_cache::ReadSummary, String>],
    ) -> Option<String> {
        let mut entries = Vec::new();
        for (path, summary) in host.user_layers.iter().zip(layer_summaries.iter()) {
            let summary = summary.as_ref().ok()?;
            if let Some(entry) = &summary.entry {
                if !managed_entry(host, entry) {
                    return None;
                }
                entries.push(json!({"path":path,"entry":entry}));
            }
        }
        if entries.is_empty() {
            return None;
        }
        Some(skill::hash(
            &serde_json::to_vec(&json!({"entries":entries})).ok()?,
        ))
    }
    pub(super) fn reload_state(&self, host: &Host, token: &str) -> Value {
        let rows = self.registry();
        let summary = self.read_host_summary(host).ok();
        self.reload_state_in(
            &rows,
            host,
            summary.as_ref().and_then(|s| s.entry.as_ref()),
            token,
        )
    }
    pub(super) fn reload_state_in(
        &self,
        rows: &[Host],
        host: &Host,
        entry: Option<&Value>,
        token: &str,
    ) -> Value {
        let install = self.install();
        self.reload_state_with(rows, host, entry, token, &install)
    }
    fn reload_state_with(
        &self,
        rows: &[Host],
        host: &Host,
        entry: Option<&Value>,
        token: &str,
        install: &Install,
    ) -> Value {
        // Records from before the MCP-only token (v4) describe another token format.
        let record = |name: &str| {
            let value = &self.settings[host.id][name];
            if value["v"] == RELOAD_FORMAT {
                value
            } else {
                &Value::Null
            }
        };
        let (confirmed, changed, observed) = (
            record("reload_confirmed"),
            record("reload_changed"),
            record("reload_observed"),
        );
        let manual = confirmed["token"] == token;
        let pending = !manual
            && ((changed["token"] == token)
                || (confirmed["token"].is_string() && confirmed["token"] != token)
                || (observed["token"].is_string() && observed["token"] != token));
        let now = SystemTime::now();
        let changed_at = changed["at_ms"]
            .as_u64()
            .filter(|_| changed["token"] == token);
        let sole = Self::sole_row_in(rows, host);
        let upgrade_at = self.tools_upgrade(host, install, sole);
        let proof_at = if pending && changed_at.is_none() {
            None
        } else {
            (if pending { changed_at } else { None })
                .into_iter()
                .chain(upgrade_at)
                .max()
        };
        let receipts = self.owned_receipts(host, entry, now, proof_at.or(changed_at), sole);
        let base = if pending {
            ("required", "config")
        } else if manual {
            ("confirmed", "connection")
        } else {
            ("unknown", "connection")
        };
        let (state, reason) = if !receipts.live.is_empty() {
            let newly_connected = !receipts.lingering_before_change
                && changed_at.is_some_and(|at| {
                    receipts
                        .live
                        .iter()
                        .all(|c| c["started_ms"].as_u64().is_some_and(|start| start > at))
                });
            live_state(&receipts.live, install, !pending || newly_connected, base)
        } else if receipts.proves_reload(proof_at.or(changed_at), install, now) {
            ("current", "connection")
        } else if receipts.lingering {
            base
        } else {
            self.idle_state(host, sole, pending, changed, upgrade_at)
        };
        let copies: Vec<_> = self
            // The last recorded change, as idle_state judges an old process by it too.
            .reload_copies(
                host,
                reason,
                &receipts,
                install,
                if reason == "tools_upgrade" {
                    upgrade_at
                } else {
                    changed["at_ms"].as_u64()
                },
            )
            .into_iter()
            .map(processes::Copy::into_json)
            .collect();
        json!({"state":state,"reason":reason,"token":token,"connections":receipts.live.len(),"confirmed_at":confirmed["at"],"copies":copies})
    }
    fn reload_copies(
        &self,
        host: &Host,
        reason: &str,
        receipts: &Receipts,
        install: &Install,
        changed_at: Option<u64>,
    ) -> Vec<processes::Copy> {
        let mut probe = self.processes.lock().unwrap_or_else(|p| p.into_inner());
        if matches!(reason, "host_running" | "tools_upgrade") {
            return probe.old_copies(&self.context, host.boss, changed_at.unwrap_or(0));
        }
        if matches!(reason, "stale" | "tools" | "config") {
            let mut copies = processes::CopyCollector::default();
            for (receipt, pid) in receipts.live.iter().zip(&receipts.live_pids) {
                // A connection that started before the config change still runs the old entry.
                let old_config = reason == "config"
                    && changed_at.is_some_and(|at| {
                        receipt["started_ms"]
                            .as_u64()
                            .is_some_and(|start| start <= at)
                    });
                if !old_config && !stale(receipt, install) && !mismatched_tools(receipt) {
                    continue;
                }
                if let Some(pid) = pid
                    && let Some(copy) = probe.receipt_copy(&self.context, host.boss, *pid)
                {
                    copies.push(copy);
                }
            }
            return copies.finish();
        }
        Vec::new()
    }
    /// Live receipts refresh every five seconds; a relay swapping to a new install may pause
    /// that for up to 105 seconds. A relay whose host closed normally marks its receipt ended and
    /// keeps it as proof; one silent for longer, or known to have exited, is treated as ended at
    /// its last write (ADR-0097).
    fn owned_receipts(
        &self,
        host: &Host,
        entry: Option<&Value>,
        now: SystemTime,
        changed_at: Option<u64>,
        legacy_unambiguous: bool,
    ) -> Receipts {
        let mut receipts = Receipts::default();
        let root = self.connection_root_from(entry);
        let faults = root
            .as_ref()
            .map(|root| root.join("connection-faults"))
            .filter(|dir| !dir.is_symlink());
        let dir = root.map(|root| root.join("connections"));
        for entry in dir
            .into_iter()
            .flat_map(|dir| fs::read_dir(dir).into_iter().flatten().flatten())
        {
            let Some((age, modified, value)) =
                read_receipt(&entry, now, host, legacy_unambiguous, ENDED_SECONDS)
            else {
                continue;
            };
            if !value["ended_ms"].is_null() {
                receipts.ended.push(value);
            } else if age > LINGER_SECONDS
                || self.receipt_process_exited(&entry.path(), &value, modified)
            {
                // A relay killed outright could not mark its end; its last write stands in for
                // it unless the server's death under it was recorded (ADR-0097).
                let faulted = faults
                    .as_ref()
                    .is_some_and(|dir| dir.join(entry.file_name()).exists());
                if !faulted {
                    receipts.ended.push(ended_at(value, modified));
                }
            } else if age <= 20 {
                receipts.live_pids.push(receipt_pid(&entry.path()));
                receipts.live.push(value);
            } else {
                receipts.lingering = true;
                // A paused receipt that started after the change still runs the current entry;
                // one paused since before it, or with an unreadable start time, may not.
                receipts.lingering_before_change |= !value["started_ms"]
                    .as_u64()
                    .is_some_and(|start| changed_at.is_some_and(|at| start > at));
            }
        }
        receipts
    }
    /// The latest start of this row's connections that loaded their tools: one running now, or
    /// one that ended, marked or not, with the tools it was given (ADR-0096, ADR-0097).
    /// Ownership follows the fault records': a labelled row does not count unlabelled receipts.
    pub(super) fn healthy_since_in(
        &self,
        rows: &[Host],
        host: &Host,
        entry: Option<&Value>,
    ) -> Option<u64> {
        let unambiguous = Self::sole_row_in(rows, host) && !Self::labelled_from(entry);
        let receipts = self.owned_receipts(host, entry, SystemTime::now(), None, unambiguous);
        let closed = receipts.ended.iter().filter(|c| {
            valid_hash(&c["runtime_tools_hash"]) && c["runtime_tools_hash"] == c["host_tools_hash"]
        });
        receipts
            .live
            .iter()
            .chain(closed)
            .filter_map(|c| c["started_ms"].as_u64())
            .max()
    }
    /// Whether the relay has exited: its PID is gone or now belongs to another process. Such a
    /// receipt is ended at its last write and counts as proof of its tools, unless a fault
    /// record names it (ADR-0097).
    fn receipt_process_exited(&self, path: &Path, value: &Value, modified: SystemTime) -> bool {
        let Some(pid) = receipt_pid(path) else {
            return false;
        };
        matches!(
            self.processes
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .receipt_process(&self.context, pid, value["started_ms"].as_u64(), modified),
            processes::State::Stopped
        )
    }
    fn install(&self) -> Install {
        Install {
            version: self.service_version(),
        }
    }
    /// A running host can still hold the configuration from before its first MCP connection.
    fn idle_state(
        &self,
        host: &Host,
        sole: bool,
        pending: bool,
        changed: &Value,
        upgrade_at: Option<u64>,
    ) -> (&'static str, &'static str) {
        let process = if pending {
            self.processes
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .state(&self.context, host.boss)
        } else {
            processes::State::Unknown
        };
        let old_process = sole
            && matches!(process, processes::State::Running(started)
            if started > 0 && changed["at_ms"].as_u64().is_some_and(|at| started.saturating_mul(1000) <= at));
        if old_process {
            ("required", "host_running")
        } else if pending
            && !matches!(process, processes::State::Stopped)
            // A running CLI cannot be told apart by account or T3 profile, so it says nothing
            // about this row (ADR-0118).
            && !split::is_account_row(host.id)
            && !split::is_t3_antigravity_row(host.id)
        {
            ("unverified", "unverified")
        } else if !pending && upgrade_at.is_some() {
            ("required", "tools_upgrade")
        } else {
            ("idle", "no_connection")
        }
    }
    /// A new connection proves the current entry loaded; keep that proof once it closes.
    pub(crate) fn remember_reloads(&mut self) {
        let mut settings = self.settings.clone();
        let mut proved = false;
        let rows = self.registry();
        let install = self.install();
        for host in &rows {
            let layer_summaries: Vec<_> = host
                .user_layers
                .iter()
                .map(|path| self.read_path_summary(path, host.format, host.key))
                .collect();
            let entry = host
                .user_layers
                .iter()
                .position(|path| path == &host.config)
                .and_then(|idx| layer_summaries[idx].as_ref().ok()?.entry.as_ref());
            let sole = Self::sole_row_in(&rows, host);
            if let Some(at) = self.tools_upgrade(host, &install, sole)
                && {
                    let receipts =
                        self.owned_receipts(host, entry, SystemTime::now(), Some(at), sole);
                    receipts.live.is_empty()
                        && receipts.proves_reload(Some(at), &install, SystemTime::now())
                }
            {
                settings[host.id]["reload_tools_confirmed"] = json!(at);
                proved = true;
            }
            let Some(token) = self.reload_token_from(host, &layer_summaries) else {
                continue;
            };
            let record = &self.settings[host.id];
            if record["reload_changed"]["v"] != RELOAD_FORMAT
                || record["reload_changed"]["token"] != token.as_str()
                || record["reload_confirmed"]["token"] == token.as_str()
                || self.reload_state_with(&rows, host, entry, &token, &install)["state"]
                    != "current"
            {
                continue;
            }
            settings[host.id]["reload_confirmed"] =
                json!({"v":RELOAD_FORMAT,"token":token,"at":timestamp()});
            proved = true;
        }
        if proved && roots::save(&self.context, &settings).is_ok() {
            self.settings = settings;
        }
    }
    fn tools_upgrade(&self, host: &Host, install: &Install, sole: bool) -> Option<u64> {
        if !crate::update::has_tool_history(&self.context.app) || !sole {
            return None;
        }
        let processes::State::Running(started) = self
            .processes
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .state(&self.context, host.boss)
        else {
            return None;
        };
        crate::update::tool_change(
            &self.context.app,
            install.version.as_deref(),
            started,
            self.settings[host.id]["reload_tools_confirmed"].as_u64(),
        )
    }
    /// Whether no other row runs as this host's boss, so an unlabelled receipt can only be its own.
    pub(super) fn sole_row_in(rows: &[Host], host: &Host) -> bool {
        rows.iter().filter(|row| row.boss == host.boss).count() == 1
    }
    pub(super) fn connection_root_from(&self, entry: Option<&Value>) -> Option<PathBuf> {
        let entry = entry?;
        let explicit = entry["env"]["AGENTNAVE_DATA_DIR"]
            .as_str()
            .map(str::to_owned)
            .or_else(|| self.context.env.get("AGENTNAVE_DATA_DIR").cloned());
        let root = explicit
            .filter(|value| !value.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| self.context.home.join(".agentnave"));
        (root.is_absolute() && !root.is_symlink() && !root.join("connections").is_symlink())
            .then_some(root)
    }
    pub(super) fn note_reload_change(&self, host: &Host, before: &Value, settings: &mut Value) {
        let current = self.reload_token(host);
        if let Some(token) = current {
            let observed = &self.settings[host.id]["reload_observed"];
            let changed = if observed["v"] == RELOAD_FORMAT && observed["token"].is_string() {
                observed["token"] != token
            } else {
                *before != token
            };
            if !settings[host.id].is_object() {
                settings[host.id] = json!({});
            }
            settings[host.id]["reload_observed"] = json!({"v":RELOAD_FORMAT,"token":token});
            if changed {
                self.processes
                    .lock()
                    .unwrap_or_else(|p| p.into_inner())
                    .invalidate();
                // A proof belongs to the entry it saw; returning to that entry later needs a new one.
                if settings[host.id]["reload_confirmed"]["token"] != token.as_str()
                    && let Some(record) = settings[host.id].as_object_mut()
                {
                    record.remove("reload_confirmed");
                }
                settings[host.id]["reload_changed"] = json!({"v":RELOAD_FORMAT,"token":token,"at_ms":SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis() as u64});
            }
        }
    }
}

impl Receipts {
    /// With no connection running, one that started after the change and closed after loading
    /// the current install's tools still proves the change loaded.
    fn proves_reload(&self, changed_at: Option<u64>, install: &Install, now: SystemTime) -> bool {
        let now_ms = now
            .duration_since(UNIX_EPOCH)
            .map_or(0, |at| at.as_millis() as u64);
        let (Some(at), Some(installed)) = (changed_at, install.version.as_deref()) else {
            return false;
        };
        !self.lingering_before_change
            && self.ended.iter().any(|c| {
                let (Some(start), Some(end)) = (c["started_ms"].as_u64(), c["ended_ms"].as_u64())
                else {
                    return false;
                };
                start > at
                    && start <= end
                    && end <= now_ms
                    && now_ms - end <= ENDED_SECONDS * 1000
                    && valid_hash(&c["runtime_tools_hash"])
                    && c["runtime_tools_hash"] == c["host_tools_hash"]
                    && c["runtime_version"].as_str() == Some(installed)
            })
    }
}

/// A private, size-limited record of this host's relays no older than `max_age` seconds, with
/// its age in seconds.
pub(super) fn read_receipt(
    entry: &fs::DirEntry,
    now: SystemTime,
    host: &Host,
    legacy_unambiguous: bool,
    max_age: u64,
) -> Option<(u64, SystemTime, Value)> {
    read_record(entry, now, max_age).filter(|(_, _, value)| owns(value, host, legacy_unambiguous))
}

/// A private, size-limited relay record no older than `max_age` seconds, whoever wrote it.
pub(super) fn read_record(
    entry: &fs::DirEntry,
    now: SystemTime,
    max_age: u64,
) -> Option<(u64, SystemTime, Value)> {
    let path = entry.path();
    if path.is_symlink() || path.extension().is_none_or(|ext| ext != "json") {
        return None;
    }
    let meta = entry.metadata().ok()?;
    let modified = meta.modified().ok()?;
    let age = now.duration_since(modified).ok()?.as_secs();
    if !meta.is_file() || meta.len() > 16_384 || age > max_age {
        return None;
    }
    let value: Value = serde_json::from_slice(&fs::read(path).ok()?).ok()?;
    (value["version"] == 1 && value["dispatched"] != true).then_some((age, modified, value))
}

/// Whether a boss's relay wrote this record for this row; an unlabelled one can only belong to
/// the boss's sole row.
pub(super) fn owns(value: &Value, host: &Host, legacy_unambiguous: bool) -> bool {
    let matching_row = match value["host_app"].as_str() {
        Some(id) => id == host.id,
        None => legacy_unambiguous && host.id == host.boss,
    };
    value["host"] == host.boss && matching_row
}

/// A receipt whose relay died unmarked, ended at its last write and never before it started.
fn ended_at(mut value: Value, modified: SystemTime) -> Value {
    let wrote = modified
        .duration_since(UNIX_EPOCH)
        .map_or(0, |at| at.as_millis() as u64);
    let started = value["started_ms"].as_u64().unwrap_or_default();
    value["ended_ms"] = json!(wrote.max(started));
    value
}

fn receipt_pid(path: &Path) -> Option<u32> {
    let (pid, identity) = path.file_stem()?.to_str()?.split_once('-')?;
    if pid.is_empty()
        || !pid.bytes().all(|byte| byte.is_ascii_digit())
        || identity.len() != 32
        || !identity.bytes().all(|byte| byte.is_ascii_hexdigit())
    {
        return None;
    }
    pid.parse::<u32>().ok().filter(|pid| *pid > 0)
}

fn valid_hash(value: &Value) -> bool {
    value
        .as_str()
        .is_some_and(|s| s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit()))
}

/// Live connections that all run the delivered tools clear a reload when each one started after
/// the change, so each relay runs the current entry (ADR-0022).
fn live_state(
    connections: &[Value],
    install: &Install,
    reloaded: bool,
    base: (&'static str, &'static str),
) -> (&'static str, &'static str) {
    if connections.iter().any(|c| stale(c, install)) {
        return ("required", "stale");
    }
    if connections.iter().any(mismatched_tools) {
        return ("required", "tools");
    }
    let delivered = connections.iter().all(|c| {
        valid_hash(&c["runtime_tools_hash"]) && c["runtime_tools_hash"] == c["host_tools_hash"]
    });
    if !delivered || !reloaded {
        return base;
    }
    if install.version.is_none() {
        ("unknown", "connection")
    } else {
        ("current", "connection")
    }
}

fn stale(receipt: &Value, install: &Install) -> bool {
    // A relay that follows the active version switches by itself once idle; only one that could
    // not needs the user (ADR-0164).
    if receipt["follows_active"] == true && receipt["update_failed"] != true {
        return false;
    }
    install
        .version
        .as_deref()
        .is_some_and(|v| receipt["runtime_version"].as_str() != Some(v))
}

fn mismatched_tools(receipt: &Value) -> bool {
    valid_hash(&receipt["runtime_tools_hash"])
        && valid_hash(&receipt["host_tools_hash"])
        && receipt["runtime_tools_hash"] != receipt["host_tools_hash"]
}
