//! Cross-process update guard and preflight check (ADR-0153 Phase 1).
//!
//! Writes `<data_root>/update-guard.json` atomically while preparing or applying an update so
//! service processes and the tray block starting new work while keeping reply/wait/cancel paths
//! open. Preview builds never write or delete this file.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sysinfo::{Pid, ProcessRefreshKind, ProcessesToUpdate, System};
use tauri::{AppHandle, Manager};

use crate::preferences::general::text;

pub(crate) const GUARD_FILENAME: &str = "update-guard.json";
const GUARD_VERSION: u64 = 1;
/// Must match `DRAINING_STALE_MS` in `src/agentnave/update_guard.py`.
const DRAINING_STALE_MS: u64 = 120_000;
/// Connections older than this without a heartbeat are treated as stale (aligned with `reload.rs`).
const CONNECTION_STALE_SECONDS: u64 = 120;
pub(crate) const PREFLIGHT_WAIT: Duration = Duration::from_millis(2500);
const PREFLIGHT_POLL: Duration = Duration::from_millis(150);
const HEARTBEAT_INTERVAL: Duration = Duration::from_secs(30);

/// Serializes all read-modify-write and clear operations on `update-guard.json` within this
/// process so heartbeat touches can never overwrite `advance_epoch`, `mark_service_upgraded`,
/// or `clear`.
static GUARD_IO_LOCK: Mutex<()> = Mutex::new(());
static STAGING_SEQ: AtomicU64 = AtomicU64::new(1);
static LEASE_SEQ: AtomicU64 = AtomicU64::new(1);

fn next_lease_id() -> String {
    format!(
        "{}-{}",
        std::process::id(),
        LEASE_SEQ.fetch_add(1, Ordering::Relaxed)
    )
}

/// Keeps `update-guard.json` fresh while a long download or service install runs so the 120s
/// stale window never expires mid-operation; stops and joins its thread before returning.
pub(crate) struct GuardHeartbeat {
    stop: Arc<(Mutex<bool>, Condvar)>,
    handle: Option<thread::JoinHandle<()>>,
}

impl GuardHeartbeat {
    pub(crate) fn start_with_lease(root: PathBuf, lease_id: Option<String>) -> Self {
        Self::start_owned(root, lease_id, HEARTBEAT_INTERVAL)
    }

    #[cfg(test)]
    pub(crate) fn start_with_interval(root: PathBuf, interval: Duration) -> Self {
        Self::start_owned(root, None, interval)
    }

    fn start_owned(root: PathBuf, lease_id: Option<String>, interval: Duration) -> Self {
        let stop = Arc::new((Mutex::new(false), Condvar::new()));
        let signal = Arc::clone(&stop);
        let handle = thread::spawn(move || {
            let (lock, cvar) = &*signal;
            let mut stopped = lock.lock().unwrap_or_else(|p| p.into_inner());
            while !*stopped {
                let (guard, _) = cvar
                    .wait_timeout(stopped, interval)
                    .unwrap_or_else(|p| p.into_inner());
                stopped = guard;
                if *stopped {
                    break;
                }
                drop(stopped);
                let _io = GUARD_IO_LOCK.lock().unwrap_or_else(|p| p.into_inner());
                if *lock.lock().unwrap_or_else(|p| p.into_inner()) {
                    break;
                }
                touch_locked(&root, lease_id.as_deref());
                drop(_io);
                stopped = lock.lock().unwrap_or_else(|p| p.into_inner());
            }
        });
        Self {
            stop,
            handle: Some(handle),
        }
    }

    pub(crate) fn stop(&mut self) {
        {
            let (lock, cvar) = &*self.stop;
            *lock.lock().unwrap_or_else(|p| p.into_inner()) = true;
            cvar.notify_all();
        }
        if let Some(handle) = self.handle.take() {
            let _ = handle.join();
        }
    }
}

impl Drop for GuardHeartbeat {
    fn drop(&mut self) {
        self.stop();
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub(crate) struct Blocker {
    pub kind: String,
    pub source: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub count: Option<u64>,
    pub summary: String,
    pub action: String,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub(crate) struct UpdateGuard {
    pub version: u64,
    pub state: String, // "draining" | "service_upgraded"
    pub target_version: String,
    pub app_version: String,
    pub pid: Option<u32>,
    pub started_ms: u64,
    pub updated_ms: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub owner: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub lease_id: Option<String>,
}

impl UpdateGuard {
    pub(crate) fn is_service_upgraded(&self) -> bool {
        self.state == "service_upgraded"
    }

    pub(crate) fn blocking_message(&self) -> String {
        if self.is_service_upgraded() {
            text(
                &format!(
                    "本机服务已升级至 v{}，但当前 App（v{}）尚未完成升级，已暂停发起新工作；请重试更新以完成版本匹配。已有任务仍可答复、收取或取消。",
                    self.target_version, self.app_version
                ),
                &format!(
                    "The local service has upgraded to v{}, but this app (v{}) has not finished upgrading yet. Starting new work is paused; retry the update to match versions. Existing tasks can still be replied to, collected, or cancelled.",
                    self.target_version, self.app_version
                ),
            )
            .to_owned()
        } else if self.owner.as_deref() == Some("bots_format_upgrade") {
            text(
                "正在升级专业员工配置或切换员工根目录，已暂停发起新工作与更新；请稍候完成，或先完成已有任务的答复、收取或取消。",
                "Upgrading Specialist configuration or switching the Specialist root directory. Starting new work and updates is paused; wait for it to finish, or reply to, collect, or cancel existing tasks.",
            )
            .to_owned()
        } else {
            text(
                &format!(
                    "正在准备更新至 v{}，已暂停发起新工作；请等待更新完成，或先完成已有任务的答复、收取或取消。",
                    self.target_version
                ),
                &format!(
                    "Preparing to update to v{}. Starting new work is paused; wait for the update to finish, or reply to, collect, or cancel existing tasks.",
                    self.target_version
                ),
            )
            .to_owned()
        }
    }

    pub(crate) fn to_status_value(&self) -> Value {
        json!({
            "state": self.state,
            "target_version": self.target_version,
            "app_version": self.app_version,
            "message": self.blocking_message(),
        })
    }
}

pub(crate) fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_millis() as u64)
}

pub(crate) fn pid_alive(pid: u32) -> Option<bool> {
    if pid == 0 {
        return Some(false);
    }
    if !sysinfo::IS_SUPPORTED_SYSTEM {
        return None;
    }
    let mut sys = System::new();
    let target = Pid::from_u32(pid);
    sys.refresh_processes_specifics(
        ProcessesToUpdate::Some(&[target]),
        true,
        ProcessRefreshKind::nothing(),
    );
    Some(sys.process(target).is_some())
}

fn guard_path(root: &Path) -> Option<PathBuf> {
    if root.is_symlink() {
        return None;
    }
    let path = root.join(GUARD_FILENAME);
    if path.is_symlink() {
        return None;
    }
    Some(path)
}

pub(crate) fn read_active(root: &Path) -> Option<UpdateGuard> {
    read_active_at(root, now_ms())
}

pub(crate) fn read_active_at(root: &Path, now: u64) -> Option<UpdateGuard> {
    let path = guard_path(root)?;
    let raw = fs::read_to_string(&path).ok()?;
    let guard: UpdateGuard = serde_json::from_str(&raw).ok()?;
    if guard.version != GUARD_VERSION
        || !matches!(guard.state.as_str(), "draining" | "service_upgraded")
        || guard.target_version.trim().is_empty()
        || guard.app_version.trim().is_empty()
    {
        return None;
    }
    if guard.state == "draining" {
        if now.saturating_sub(guard.updated_ms) > DRAINING_STALE_MS {
            return None;
        }
        if let Some(pid) = guard.pid
            && pid_alive(pid) == Some(false)
        {
            return None;
        }
    }
    Some(guard)
}

pub(crate) fn blocking_message(root: &Path) -> Option<String> {
    read_active(root).map(|guard| guard.blocking_message())
}

fn symlink_error() -> String {
    text(
        "数据目录或更新保护文件为符号链接，已拒绝越界读写；请将 AGENTNAVE_DATA_DIR 指向真实目录（非符号链接）后再更新",
        "The data directory or update guard file is a symlink, so out-of-bounds access was refused. Point AGENTNAVE_DATA_DIR to a real directory (not a symlink) and retry the update.",
    )
    .into()
}

fn write_guard_locked(root: &Path, guard: &UpdateGuard) -> Result<(), String> {
    if crate::PREVIEW {
        return Err(text(
            "预览版只读：不会写入更新保护状态",
            "Preview builds are read-only and do not write update guard state",
        )
        .into());
    }
    let Some(path) = guard_path(root) else {
        return Err(symlink_error());
    };
    fs::create_dir_all(root).map_err(|e| {
        format!(
            "{}{e}",
            text("无法创建数据目录：", "Failed to create data directory: ")
        )
    })?;
    let seq = STAGING_SEQ.fetch_add(1, Ordering::Relaxed);
    let staging = root.join(format!(
        ".{GUARD_FILENAME}.{}.{seq}.tmp",
        std::process::id()
    ));
    let body = serde_json::to_vec(guard).map_err(|e| e.to_string())?;
    fs::write(&staging, body).map_err(|e| {
        format!(
            "{}{e}",
            text(
                "无法写入更新保护状态：",
                "Failed to write update guard state: "
            )
        )
    })?;
    let mut last = None;
    for attempt in 0..3 {
        match fs::rename(&staging, &path) {
            Ok(()) => return Ok(()),
            Err(err) => {
                last = Some(err);
                if attempt < 2 {
                    thread::sleep(Duration::from_millis(60));
                }
            }
        }
    }
    let _ = fs::remove_file(&staging);
    Err(last.map_or_else(
        || text("无法保存更新保护状态", "Failed to save update guard state").into(),
        |err| {
            format!(
                "{}{err}",
                text(
                    "无法保存更新保护状态：",
                    "Failed to save update guard state: "
                )
            )
        },
    ))
}

#[cfg(test)]
pub(crate) fn clear(root: &Path) {
    if crate::PREVIEW {
        return;
    }
    let _io = GUARD_IO_LOCK.lock().unwrap_or_else(|p| p.into_inner());
    clear_locked(root);
}

/// Remove `update-guard.json` ONLY when it is still a `draining` guard carrying `expected_lease`.
/// Never clears another holder's guard or a persisted `service_upgraded` guard.
pub(crate) fn clear_owned(root: &Path, expected_lease: Option<&str>) -> bool {
    if crate::PREVIEW {
        return false;
    }
    let Some(lease) = expected_lease else {
        return false;
    };
    let _io = GUARD_IO_LOCK.lock().unwrap_or_else(|p| p.into_inner());
    let Some(path) = guard_path(root) else {
        return false;
    };
    let Ok(raw) = fs::read_to_string(&path) else {
        return false;
    };
    let Ok(current) = serde_json::from_str::<UpdateGuard>(&raw) else {
        return false;
    };
    if current.state == "draining" && current.lease_id.as_deref() == Some(lease) {
        clear_locked(root);
        return true;
    }
    false
}

fn clear_locked(root: &Path) {
    if let Some(path) = guard_path(root) {
        let _ = fs::remove_file(path);
    }
}

/// Enter a temporary `draining` window for a config format upgrade (ADR-0153 Phase 2).
///
/// Mutually exclusive with any active `draining` or `service_upgraded` guard so a config
/// migration never overwrites or clears an in-progress update guard.
pub(crate) fn enter_format_upgrade(root: &Path, app_version: &str) -> Result<UpdateGuard, String> {
    let _io = GUARD_IO_LOCK.lock().unwrap_or_else(|p| p.into_inner());
    if let Some(active) = read_active(root) {
        return Err(active.blocking_message());
    }
    let ts = now_ms();
    let guard = UpdateGuard {
        version: GUARD_VERSION,
        state: "draining".to_owned(),
        target_version: app_version.to_owned(),
        app_version: app_version.to_owned(),
        pid: Some(std::process::id()),
        started_ms: ts,
        updated_ms: ts,
        owner: Some("bots_format_upgrade".to_owned()),
        lease_id: Some(next_lease_id()),
    };
    write_guard_locked(root, &guard)?;
    Ok(guard)
}

/// Enter draining (or refresh an existing `service_upgraded` guard with a fresh `started_ms` for
/// preflight synchronization without weakening protection). Returns `(guard, was_service_upgraded)`.
///
/// Refuses if another active `draining` guard (such as a concurrent `bots.json` v2 upgrade or
/// another update) already holds the window.
pub(crate) fn enter_preflight(
    root: &Path,
    target_version: &str,
    app_version: &str,
) -> Result<(UpdateGuard, bool), String> {
    let _io = GUARD_IO_LOCK.lock().unwrap_or_else(|p| p.into_inner());
    let existing = read_active(root);
    if let Some(active) = existing.as_ref()
        && !active.is_service_upgraded()
    {
        return Err(active.blocking_message());
    }
    let was_upgraded = existing
        .as_ref()
        .is_some_and(UpdateGuard::is_service_upgraded);
    let ts = now_ms();
    let guard = UpdateGuard {
        version: GUARD_VERSION,
        state: if was_upgraded {
            "service_upgraded".to_owned()
        } else {
            "draining".to_owned()
        },
        target_version: if was_upgraded {
            existing
                .as_ref()
                .map(|g| g.target_version.clone())
                .filter(|v| super::parse(v) >= super::parse(target_version))
                .unwrap_or_else(|| target_version.to_owned())
        } else {
            target_version.to_owned()
        },
        app_version: app_version.to_owned(),
        pid: Some(std::process::id()),
        started_ms: ts,
        updated_ms: ts,
        owner: Some("update".to_owned()),
        lease_id: Some(next_lease_id()),
    };
    write_guard_locked(root, &guard)?;
    Ok((guard, was_upgraded))
}

pub(crate) fn mark_service_upgraded(
    root: &Path,
    target_version: &str,
    app_version: &str,
) -> Result<UpdateGuard, String> {
    let _io = GUARD_IO_LOCK.lock().unwrap_or_else(|p| p.into_inner());
    let ts = now_ms();
    let guard = UpdateGuard {
        version: GUARD_VERSION,
        state: "service_upgraded".to_owned(),
        target_version: target_version.to_owned(),
        app_version: app_version.to_owned(),
        pid: Some(std::process::id()),
        started_ms: ts,
        updated_ms: ts,
        owner: Some("update".to_owned()),
        lease_id: Some(next_lease_id()),
    };
    write_guard_locked(root, &guard)?;
    Ok(guard)
}

fn touch_locked(root: &Path, expected_lease: Option<&str>) {
    if crate::PREVIEW {
        return;
    }
    if let Some(mut guard) = read_active(root) {
        if let Some(lease) = expected_lease
            && guard.lease_id.as_deref() != Some(lease)
        {
            return;
        }
        guard.updated_ms = now_ms().max(guard.updated_ms);
        guard.pid = Some(std::process::id());
        let _ = write_guard_locked(root, &guard);
    }
}

/// Advance `started_ms` and `updated_ms` so relays detect a fresh guard write and run a new
/// post-download activity probe before service replacement.
#[cfg(test)]
pub(crate) fn advance_epoch(root: &Path) -> Result<u64, String> {
    advance_epoch_owned(root, None)
}

pub(crate) fn advance_epoch_owned(
    root: &Path,
    expected_lease: Option<&str>,
) -> Result<u64, String> {
    let _io = GUARD_IO_LOCK.lock().unwrap_or_else(|p| p.into_inner());
    let mut guard = read_active(root).ok_or_else(|| {
        text(
            "更新保护状态已失效，请重试更新",
            "Update guard state has expired; please retry the update",
        )
        .to_owned()
    })?;
    if let Some(lease) = expected_lease
        && guard.lease_id.as_deref() != Some(lease)
    {
        return Err(text(
            "更新保护状态已被其他操作接管或变更，请重试更新",
            "Update guard state was taken over or changed by another operation; please retry the update",
        )
        .to_owned());
    }
    let ts = now_ms().max(guard.started_ms.saturating_add(1));
    guard.started_ms = ts;
    guard.updated_ms = ts;
    guard.pid = Some(std::process::id());
    write_guard_locked(root, &guard)?;
    Ok(ts)
}

/// Reconcile a persisted guard when the tray starts.
///
/// - Stale `draining` guards are always cleaned up so crashes never lock the app permanently.
/// - `service_upgraded` guards are cleared once the tray version catches up to `target_version`,
///   or if the active service is no longer newer than the running tray (e.g. manual rollback).
/// - Otherwise `service_upgraded` stays active across restarts until the App upgrade succeeds.
pub(crate) fn reconcile_on_startup(
    root: &Path,
    app_version: &str,
    active_service_version: Option<&str>,
) -> Option<UpdateGuard> {
    if crate::PREVIEW {
        return read_active(root);
    }
    let _io = GUARD_IO_LOCK.lock().unwrap_or_else(|p| p.into_inner());
    let path = guard_path(root)?;
    if !path.is_file() {
        return None;
    }
    let Some(mut guard) = read_active(root) else {
        clear_locked(root);
        return None;
    };
    if guard.state == "draining" {
        clear_locked(root);
        return None;
    }
    // `service_upgraded`: clear if the app caught up or if the service is no longer ahead.
    let app_matched = super::parse(app_version) >= super::parse(&guard.target_version);
    let service_still_ahead =
        active_service_version.is_some_and(|svc| super::parse(svc) > super::parse(app_version));
    if app_matched || !service_still_ahead {
        clear_locked(root);
        return None;
    }
    guard.app_version = app_version.to_owned();
    guard.pid = Some(std::process::id());
    guard.updated_ms = now_ms();
    let _ = write_guard_locked(root, &guard);
    Some(guard)
}

fn receipt_pid(path: &Path) -> Option<u32> {
    path.file_name()?.to_str()?.split_once('-')?.0.parse().ok()
}

fn read_live_connections(root: &Path, now: SystemTime) -> Vec<(PathBuf, Value)> {
    let dir = root.join("connections");
    if root.is_symlink() || dir.is_symlink() || !dir.is_dir() {
        return Vec::new();
    }
    let mut live = Vec::new();
    let Ok(entries) = fs::read_dir(&dir) else {
        return Vec::new();
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.extension().and_then(|s| s.to_str()) != Some("json") {
            continue;
        }
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if !meta.file_type().is_file() {
            continue;
        }
        let age = meta
            .modified()
            .ok()
            .and_then(|m| now.duration_since(m).ok())
            .map_or(0, |d| d.as_secs());
        if age > CONNECTION_STALE_SECONDS {
            continue;
        }
        if let Some(pid) = receipt_pid(&path)
            && pid_alive(pid) == Some(false)
        {
            continue;
        }
        let Ok(raw) = fs::read_to_string(&path) else {
            continue;
        };
        let Ok(value) = serde_json::from_str::<Value>(&raw) else {
            continue;
        };
        if !value["ended_ms"].is_null() {
            continue;
        }
        live.push((path, value));
    }
    live
}

fn connection_checked_after(value: &Value, guard_started_ms: u64) -> bool {
    value["activity"]["checked_ms"]
        .as_u64()
        .is_some_and(|checked| checked >= guard_started_ms)
}

fn host_label(value: &Value) -> String {
    value["host_app"]
        .as_str()
        .or_else(|| value["host"].as_str())
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| text("未知宿主", "Unknown host"))
        .to_owned()
}

pub(crate) fn preflight_connections(
    root: &Path,
    guard_started_ms: u64,
    wait_budget: Duration,
) -> Vec<Blocker> {
    preflight_connections_inner(root, guard_started_ms, wait_budget, None)
}

/// Preflight connections before upgrading `bots.json` or switching the specialist root
/// (ADR-0153). In addition to quiescence (`verified && restart_safe`), every live connection must
/// report the exact integer `activity.bots_version` this tray writes, so old or unknown services
/// are rejected even when idle.
pub(crate) fn preflight_connections_for_bots_format(
    root: &Path,
    guard_started_ms: u64,
    wait_budget: Duration,
) -> Vec<Blocker> {
    preflight_connections_inner(
        root,
        guard_started_ms,
        wait_budget,
        Some(u64::from(crate::bots::roots::BOTS_VERSION)),
    )
}

fn preflight_connections_inner(
    root: &Path,
    guard_started_ms: u64,
    wait_budget: Duration,
    min_bots_version: Option<u64>,
) -> Vec<Blocker> {
    let conn_dir = root.join("connections");
    if root.is_symlink() || conn_dir.is_symlink() {
        return vec![Blocker {
            kind: "invalid_data_root".to_owned(),
            source: "data-root".to_owned(),
            count: None,
            summary: text(
                "数据目录或其 connections 目录为符号链接，已拒绝越界读取",
                "The data directory or its connections directory is a symlink, so out-of-bounds reads were refused",
            )
            .to_owned(),
            action: text(
                "请将 AGENTNAVE_DATA_DIR 指向真实目录（非符号链接）后再重试更新",
                "Point AGENTNAVE_DATA_DIR to a real directory (not a symlink) and retry the update",
            )
            .to_owned(),
        }];
    }
    let deadline = Instant::now() + wait_budget;
    let mut live = read_live_connections(root, SystemTime::now());
    while !live.is_empty()
        && live
            .iter()
            .any(|(_, v)| !connection_checked_after(v, guard_started_ms))
        && Instant::now() < deadline
    {
        thread::sleep(PREFLIGHT_POLL);
        live = read_live_connections(root, SystemTime::now());
    }

    let mut blockers = Vec::new();
    for (_, value) in live {
        let host = host_label(&value);
        if !connection_checked_after(&value, guard_started_ms) {
            blockers.push(Blocker {
                kind: "unverified_host".to_owned(),
                source: host.clone(),
                count: None,
                summary: text(
                    &format!("检测到未升级或状态不明的宿主连接（{host}）"),
                    &format!("Detected an unupgraded or unverified host connection ({host})"),
                )
                .to_owned(),
                action: text(
                    &format!(
                        "请先在 {host} 中确认没有进行中的任务或未收结果，然后重连或关闭该宿主，再重试更新"
                    ),
                    &format!(
                        "Confirm there are no active tasks or uncollected results in {host}, then reconnect or close the host and retry the update"
                    ),
                )
                .to_owned(),
            });
            continue;
        }
        let activity = &value["activity"];
        let verified = activity["verified"].as_bool().unwrap_or(false);
        let safe = activity["restart_safe"].as_bool().unwrap_or(false);
        if verified && safe {
            if let Some(required) = min_bots_version
                && activity["bots_version"].as_u64() != Some(required)
            {
                blockers.push(Blocker {
                    kind: "unsupported_bots_format".to_owned(),
                    source: host.clone(),
                    count: None,
                    summary: text(
                        &format!(
                            "宿主 {host} 当前连接的是不支持 bots.json v{required} 的旧版或未知版本服务"
                        ),
                        &format!(
                            "Host {host} is connected to an older or unknown service that does not support bots.json v{required}"
                        ),
                    )
                    .to_owned(),
                    action: text(
                        &format!(
                            "请先升级本机服务并在 {host} 重新连接（或关闭该宿主连接）后再试"
                        ),
                        &format!(
                            "Upgrade the local service first, then reconnect in {host} (or close that host connection) and try again"
                        ),
                    )
                    .to_owned(),
                });
            }
            continue;
        }
        let reported = activity["blockers"].as_array().cloned().unwrap_or_default();
        if reported.is_empty() {
            blockers.push(Blocker {
                kind: if verified {
                    "host_busy".to_owned()
                } else {
                    "unverified_host".to_owned()
                },
                source: host.clone(),
                count: None,
                summary: text(
                    &format!("宿主 {host} 仍有未结工作或状态未确认"),
                    &format!("Host {host} still has unfinished work or an unverified status"),
                )
                .to_owned(),
                action: text(
                    &format!("请先在 {host} 完成答复、收取或取消后再重试更新"),
                    &format!(
                        "Reply to, collect, or cancel pending work in {host}, then retry the update"
                    ),
                )
                .to_owned(),
            });
            continue;
        }
        for item in reported {
            let detail = item["summary"]
                .as_str()
                .unwrap_or_else(|| text("存在未结工作", "Unfinished work in progress"));
            blockers.push(Blocker {
                kind: item["kind"].as_str().unwrap_or("host_busy").to_owned(),
                source: host.clone(),
                count: item["count"].as_u64(),
                summary: text(&format!("{host}：{detail}"), &format!("{host}: {detail}"))
                    .to_owned(),
                action: item["action"]
                    .as_str()
                    .unwrap_or_else(|| {
                        text(
                            "请先完成答复、收取或取消后再重试更新",
                            "Reply to, collect, or cancel pending work, then retry the update",
                        )
                    })
                    .to_owned(),
            });
        }
    }
    blockers
}

pub(crate) fn preflight_error_blocker(error: &str) -> Blocker {
    Blocker {
        kind: "preflight_error".to_owned(),
        source: "tray-preflight".to_owned(),
        count: None,
        summary: format!(
            "{}{error}",
            text("更新前状态核验异常：", "Pre-update status check failed: ")
        ),
        action: text(
            "请确认所有任务、房间与终端已收尾后重试更新",
            "Make sure all tasks, meetings, and terminals have finished, then retry the update",
        )
        .to_owned(),
    }
}

pub(crate) fn preflight(app: &AppHandle, root: &Path, guard_started_ms: u64) -> Vec<Blocker> {
    let mut blockers = Vec::new();
    // An unfinished specialist-root move keeps blocking until the tray has verified it.
    if let Some(message) = crate::bots::roots::blocking_message(root) {
        blockers.push(Blocker {
            kind: "bots_migration".to_owned(),
            source: "tray".to_owned(),
            count: None,
            summary: message,
            action: text(
                "请重启托盘完成核验后再更新",
                "Restart the tray app to finish verification before updating",
            )
            .to_owned(),
        });
    }
    if let Some(bots) = app.try_state::<crate::bots::BotRuntime>() {
        blockers.extend(bots.update_preflight_blockers());
    }
    if let Some(terminals) = app.try_state::<crate::terminal::Terminals>() {
        blockers.extend(terminals.update_preflight_blockers());
    }
    blockers.extend(preflight_connections(
        root,
        guard_started_ms,
        PREFLIGHT_WAIT,
    ));
    blockers
}

pub(crate) async fn run_preflight(
    app: &AppHandle,
    root: &Path,
    guard_started_ms: u64,
) -> Vec<Blocker> {
    let app = app.clone();
    let root = root.to_path_buf();
    match tauri::async_runtime::spawn_blocking(move || preflight(&app, &root, guard_started_ms))
        .await
    {
        Ok(blockers) => blockers,
        Err(error) => vec![preflight_error_blocker(&error.to_string())],
    }
}

pub(crate) fn blockers_summary(blockers: &[Blocker]) -> String {
    if blockers.is_empty() {
        return String::new();
    }
    let first = &blockers[0];
    if blockers.len() == 1 {
        text(
            &format!("更新已暂缓：{}。{}", first.summary, first.action),
            &format!("Update paused: {}. {}", first.summary, first.action),
        )
        .to_owned()
    } else {
        text(
            &format!(
                "更新已暂缓：有 {} 项未结工作（如：{}）。请先完成答复、收取、取消或关闭终端后重试。",
                blockers.len(),
                first.summary
            ),
            &format!(
                "Update paused: {} unfinished items (for example: {}). Finish replying, collecting, cancelling, or closing terminals, then try again.",
                blockers.len(),
                first.summary
            ),
        )
        .to_owned()
    }
}
