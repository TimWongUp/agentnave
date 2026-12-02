//! Connection faults a relay recorded when its server died under an open host (ADR-0088).
//! A newer healthy connection of the same row, or the faulted host exiting, answers a fault (ADR-0096).
use super::*;

/// The relay clears records older than this when it writes one; the tray ignores them too.
const FAULT_SECONDS: u64 = 86_400;

/// This row's fresh records: still open newest first, or answered by a newer connection / exit.
#[derive(Default)]
struct Faults {
    open: Vec<(PathBuf, SystemTime, Value)>,
    recovered: Vec<PathBuf>,
}

fn fault_parent_pid(value: &Value) -> Option<u32> {
    value["parent_pid"]
        .as_u64()
        .and_then(|pid| u32::try_from(pid).ok())
        .filter(|pid| *pid > 1)
}

impl Hosts {
    /// Fresh fault records under this row's data root, whoever wrote them.
    fn fault_records(&self, host: &Host) -> Vec<(PathBuf, SystemTime, Value)> {
        let Some(dir) = self
            .connection_root(host)
            .map(|root| root.join("connection-faults"))
            .filter(|dir| !dir.is_symlink())
        else {
            return Vec::new();
        };
        let now = SystemTime::now();
        fs::read_dir(dir)
            .into_iter()
            .flatten()
            .flatten()
            .filter_map(|entry| {
                let (_, modified, value) = reload::read_record(&entry, now, FAULT_SECONDS)?;
                value["fault_ms"].as_u64()?;
                Some((entry.path(), modified, value))
            })
            .collect()
    }
    /// Whether this row's entry names the row its relays write, as the App's takeover does.
    pub(super) fn labelled(&self, host: &Host) -> bool {
        host.read()
            .ok()
            .and_then(|document| document.entry)
            .is_some_and(|entry| entry["env"]["AGENTNAVE_HOST_APP"].is_string())
    }
    fn faults(&self, host: &Host) -> Faults {
        // A labelled row's relays label their records, so an unlabelled one is not its own.
        let unambiguous = self.sole_row(host) && !self.labelled(host);
        let healthy = self.healthy_since(host);
        let records = self.fault_records(host);
        let mut probe = self.processes.lock().unwrap_or_else(|p| p.into_inner());
        let mut faults = Faults::default();
        for (path, modified, value) in records {
            if !reload::owns(&value, host, unambiguous) {
                continue;
            }
            let at = value["fault_ms"].as_u64().unwrap_or_default();
            if healthy.is_some_and(|started| started > at) {
                faults.recovered.push(path);
                continue;
            }
            let exited = if let Some(pid) = fault_parent_pid(&value) {
                matches!(
                    probe.receipt_process(
                        &self.context,
                        pid,
                        value["started_ms"].as_u64(),
                        modified,
                    ),
                    processes::State::Stopped
                )
            } else {
                matches!(
                    probe.state_after(&self.context, host.boss, modified),
                    processes::State::Stopped
                )
            };
            if exited {
                faults.recovered.push(path);
            } else {
                faults.open.push((path, modified, value));
            }
        }
        faults
            .open
            .sort_by_key(|(_, _, value)| std::cmp::Reverse(value["fault_ms"].as_u64()));
        faults
    }
    pub(super) fn fault_state(&self, host: &Host) -> Value {
        let faults = self.faults(host);
        let Some((_, _, latest)) = faults.open.first() else {
            return Value::Null;
        };
        #[cfg(unix)]
        let mut state = json!({"count":faults.open.len(),"at_ms":latest["fault_ms"]});
        #[cfg(not(unix))]
        let state = json!({"count":faults.open.len(),"at_ms":latest["fault_ms"]});
        #[cfg(unix)]
        {
            let mut probe = self.processes.lock().unwrap_or_else(|p| p.into_inner());
            let mut collector = processes::CopyCollector::default();
            for (_, modified, value) in &faults.open {
                if let Some(pid) = fault_parent_pid(value)
                    && matches!(
                        probe.receipt_process(
                            &self.context,
                            pid,
                            value["started_ms"].as_u64(),
                            *modified,
                        ),
                        processes::State::Running(_)
                    )
                    && let Some(copy) = probe.host_copy(&self.context, host.boss, pid)
                {
                    collector.push(copy);
                }
            }
            let copies: Vec<_> = collector
                .finish()
                .into_iter()
                .map(processes::Copy::into_json)
                .collect();
            if !copies.is_empty() {
                state["copies"] = json!(copies);
            }
        }
        state
    }
    /// The user has seen the notice; only records this host's relays wrote are removed.
    pub(super) fn dismiss_faults(&mut self, host: &Host) -> Result<Value, String> {
        let faults = self.faults(host);
        let paths = faults.open.into_iter().map(|(path, _, _)| path);
        for path in paths.chain(faults.recovered) {
            match fs::remove_file(path) {
                Ok(()) => {}
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
                Err(error) => return Err(format!("无法清除连接中断提示：{error}")),
            }
        }
        self.cached = self.snapshot();
        Ok(json!({"host":self.state(host),"ok":true,"message":"已清除连接中断提示"}))
    }
    /// On a background refresh, never a GET: remove records a newer connection or host exit
    /// answered, and unlabelled ones once every connected row of their boss labels its own.
    pub(super) fn prune_faults(&self) {
        let rows = self.registry();
        for host in &rows {
            let mut stale = self.faults(host).recovered;
            let connected = |row: &&Host| {
                row.boss == host.boss && row.read().ok().and_then(|d| d.entry).is_some()
            };
            if self.labelled(host) && rows.iter().filter(connected).all(|row| self.labelled(row)) {
                stale.extend(
                    self.fault_records(host)
                        .into_iter()
                        .filter(|(_, _, value)| {
                            value["host"] == host.boss && value["host_app"].is_null()
                        })
                        .map(|(path, _, _)| path),
                );
            }
            for path in stale {
                let _ = fs::remove_file(path);
            }
        }
    }
}
